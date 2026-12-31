"""Round-trip byte-identity, surgical mutation, and safety guard tests for writer.py & patcher.py.

Operates strictly read-only on `data/test-saves/latest.sav` and writes all test
outputs exclusively into pytest `tmp_path`.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest

from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    DockingRuleSetData,
    TrainData,
    TrainPlatformData,
    extract_timetables,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
)
from app.parser.patcher import (
    FG_NONE_DESCRIPTOR_PATH,
    MAX_STOPS,
    PatchBlockedError,
    PatchVerificationError,
    export_patched_save,
    preview_patches,
)
from app.parser.reader import read_fstring, read_ftext, read_sav_bytes, read_sav_file
from app.parser.save_model import SaveWorld
from app.parser.writer import (
    STATION_NAME_FTEXT_FLAGS,
    TRAIN_NAME_FTEXT_FLAGS,
    serialize_save_header,
    stream_serialize_body,
    write_fstring,
    write_ftext,
    write_mstops_property,
    write_patched_sav_file,
)
from app.schemas import (
    DockingRuleSetSchema,
    PatchExportRequest,
    PatchOpCloneTimetable,
    PatchOpFlipPlatformMode,
    PatchOpRenameStation,
    PatchOpRenameTrain,
    PatchOpSetSelfDriving,
    PatchOpSetTimetable,
    PatchPreviewRequest,
    PatchVerificationCheck,
    TimetableStopDetail,
)


@pytest.fixture(scope="module")
def world_latest(latest_sav_path: Path) -> SaveWorld:
    return SaveWorld.from_file(latest_sav_path, use_cache=False)


@pytest.fixture(scope="module")
def catalog_1_2() -> GameCatalog:
    return GameCatalog.load()


def _docked_train_ids(world: SaveWorld) -> set[str]:
    stations = extract_train_stations(world)
    platforms = extract_train_platforms(world, include_inventories=False)
    trains = extract_trains(world, include_inventories=False)
    veh_to_train = {v.actor_id: t.actor_id for t in trains for v in t.vehicles}
    docked: set[str] = set()
    for st in stations:
        if st.docking_locomotive and st.docking_locomotive in veh_to_train:
            docked.add(veh_to_train[st.docking_locomotive])
    for pl in platforms:
        if (pl.has_docked_actor or pl.is_load_unloading) and pl.docked_railroad_vehicle:
            if pl.docked_railroad_vehicle in veh_to_train:
                docked.add(veh_to_train[pl.docked_railroad_vehicle])
    return docked


def _to_stop_schema(
    idx: int,
    ident_path: str,
    rule: DockingRuleSetData,
    *,
    station_id: str = "",
    station_name: str = "",
) -> TimetableStopDetail:
    short_def = rule.docking_definition.replace("ETrainDockingDefinition::", "")
    return TimetableStopDetail(
        stop_index=idx,
        station_id=station_id or ident_path,
        station_identifier_path=ident_path,
        station_name=station_name,
        docking_rule_set=DockingRuleSetSchema(
            docking_definition=short_def,  # type: ignore[arg-type]
            dock_for_duration=rule.dock_for_duration,
            is_duration_and_rule=rule.is_duration_and_rule,
            ignore_if_blocked_by_filters=rule.ignore_if_blocked_by_filters,
            load_filter_descriptors=list(rule.load_filter_descriptors),
            unload_filter_descriptors=list(rule.unload_filter_descriptors),
        ),
    )


# ---------------------------------------------------------------------------
# 1. Primitive & Zero-Edit Byte-Identity Tests
# ---------------------------------------------------------------------------


def test_fstring_and_ftext_roundtrip_ascii_and_utf16() -> None:
    for sample in ("", "Iron Factory Main", "Alpha -> Beta", "Express \u2192 North \u2605"):
        raw = write_fstring(sample)
        decoded, end = read_fstring(raw, 0)
        assert decoded == sample
        assert end == len(raw)

    # Non-ASCII must use negative length (UTF-16LE)
    non_ascii_raw = write_fstring("Caf\u00e9 \u2192 Hub")
    assert int.from_bytes(non_ascii_raw[:4], "little", signed=True) < 0

    for flags in (TRAIN_NAME_FTEXT_FLAGS, STATION_NAME_FTEXT_FLAGS):
        ft_raw = write_ftext("Steel \u2192 Hub", flags=flags, history_type=255)
        ft = read_ftext(ft_raw, 0, len(ft_raw))
        assert ft.flags == flags
        assert ft.history_type == 255
        assert ft.text == "Steel \u2192 Hub"


def test_exact_serializer_matches_existing_save_bytes(
    latest_sav_path: Path, world_latest: SaveWorld
) -> None:
    # Header v14 re-serialization with unchanged name matches original header byte-for-byte
    raw_file = latest_sav_path.read_bytes()
    orig_header_bytes = raw_file[: world_latest.header.header_end]
    reserialized_header = serialize_save_header(world_latest.header)
    assert reserialized_header == orig_header_bytes

    # FText re-serialization matches existing train & station FText bytes verbatim
    trains = extract_trains(world_latest, include_inventories=False)
    for tr in trains:
        if tr.train_name_ftext is not None:
            ft = tr.train_name_ftext
            assert ft.flags == TRAIN_NAME_FTEXT_FLAGS
            assert write_ftext(
                ft.text,
                flags=ft.flags,
                history_type=ft.history_type,
                has_culture_invariant=ft.has_culture_invariant or 0,
            ) == ft.raw_bytes

    stations = extract_train_stations(world_latest)
    for st in stations:
        if st.station_name_ftext is not None:
            ft = st.station_name_ftext
            assert ft.flags == STATION_NAME_FTEXT_FLAGS
            assert write_ftext(
                ft.text,
                flags=ft.flags,
                history_type=ft.history_type,
                has_culture_invariant=ft.has_culture_invariant or 0,
            ) == ft.raw_bytes

    # mStops re-serialization matches existing FGRailroadTimeTable mStops bytes verbatim
    timetables = extract_timetables(world_latest)
    for tt_id, tt in timetables.items():
        dec = world_latest.decode_object(tt_id, cache=False)
        mstops_prop = dec.properties.get("mStops")
        if mstops_prop is None:
            continue
        orig_prop_bytes = world_latest.body[mstops_prop.prop_start : mstops_prop.prop_end]
        stop_pairs = []
        for s in tt.stops:
            span = world_latest.get_span(s.station_identifier_path)
            assert span is not None
            from app.parser.reader import ObjRef

            stop_pairs.append(
                (ObjRef(level=span.root_object, path=s.station_identifier_path), s.docking_rule_set)
            )
        rebuilt_prop_bytes = write_mstops_property(stop_pairs)
        assert rebuilt_prop_bytes == orig_prop_bytes


def test_mandatory_zero_edit_byte_identity(
    world_latest: SaveWorld, tmp_path: Path
) -> None:
    """MANDATORY ZERO-EDIT BYTE-IDENTITY TEST (C10):
    Stream-write latest.sav with zero edits, decompress result, and assert
    re_decompressed_body == original_decompressed_body byte-for-byte.
    """
    out_file = tmp_path / "zero_edit_roundtrip.sav"
    written = write_patched_sav_file(out_file, world_latest, modified_payloads={})
    assert written == out_file.stat().st_size

    # Also check direct streaming body matches byte-for-byte
    re_body_direct = stream_serialize_body(world_latest, {})
    assert re_body_direct == world_latest.body

    # Re-read compressed file from disk and decompress all 49-byte v2 chunks
    re_decompressed = read_sav_file(out_file)
    assert re_decompressed.eof_aligned is True
    assert re_decompressed.header.save_name == world_latest.header.save_name
    assert re_decompressed.header.save_data_hash_bytes == world_latest.header.save_data_hash_bytes
    assert re_decompressed.body == world_latest.body

    # Verify full body walk also succeeds identically to exact EOF
    re_world = SaveWorld.from_file(out_file, use_cache=False)
    assert re_world.index.eof_exact is True
    assert re_world.index.persistent_object_count == world_latest.index.persistent_object_count
    assert re_world.index.persistent_header_len == world_latest.index.persistent_header_len
    assert re_world.index.persistent_data_len == world_latest.index.persistent_data_len


# ---------------------------------------------------------------------------
# 2. Full Mutation Round-Trip Test
# ---------------------------------------------------------------------------


def test_full_mutation_roundtrip(
    latest_sav_path: Path,
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    tmp_path: Path,
) -> None:
    """End-to-end surgical patch test covering every operation type & verification invariant."""
    trains = extract_trains(world_latest, include_inventories=False)
    stations = extract_train_stations(world_latest)
    platforms = extract_train_platforms(world_latest, include_inventories=False)
    docked_trains = _docked_train_ids(world_latest)

    # Pick a non-docked train with >= 3 distinct stops and omitted mCurrentStop (= 0)
    # so reordering proves mCurrentStop insertion + remapping!
    target_reorder_train: TrainData | None = None
    for tr in trains:
        if tr.actor_id in docked_trains or tr.timetable is None:
            continue
        tt = tr.timetable
        distinct = {s.station_identifier_path for s in tt.stops}
        if len(tt.stops) >= 3 and len(distinct) >= 3 and not tt.has_explicit_current_stop:
            target_reorder_train = tr
            break
    if target_reorder_train is None:
        # Fallback: any non-docked train with >= 3 distinct stops
        for tr in trains:
            if tr.actor_id in docked_trains or tr.timetable is None:
                continue
            if len({s.station_identifier_path for s in tr.timetable.stops}) >= 3:
                target_reorder_train = tr
                break
    assert target_reorder_train is not None
    assert target_reorder_train.timetable is not None

    orig_tt = target_reorder_train.timetable
    old_target_station = orig_tt.stops[orig_tt.current_stop].station_identifier_path

    # Rotate stops by +1 so old stop[current_stop] moves to a different index!
    n_stops = len(orig_tt.stops)
    rotated_indices = [(i - 1) % n_stops for i in range(n_stops)]
    expected_new_current_stop = rotated_indices.index(orig_tt.current_stop)
    assert expected_new_current_stop != orig_tt.current_stop

    reordered_stops: list[TimetableStopDetail] = []
    for new_idx, old_idx in enumerate(rotated_indices):
        src_stop = orig_tt.stops[old_idx]
        rule = DockingRuleSetData(
            docking_definition=src_stop.docking_rule_set.docking_definition,
            dock_for_duration=src_stop.docking_rule_set.dock_for_duration,
            is_duration_and_rule=src_stop.docking_rule_set.is_duration_and_rule,
            ignore_if_blocked_by_filters=src_stop.docking_rule_set.ignore_if_blocked_by_filters,
            load_filter_descriptors=list(src_stop.docking_rule_set.load_filter_descriptors),
            unload_filter_descriptors=list(src_stop.docking_rule_set.unload_filter_descriptors),
        )
        if new_idx == 0:
            # Set FGNoneDescriptor filter + change wait rule (all 6 fields exercised)
            rule.docking_definition = "ETrainDockingDefinition::TDD_FullyLoadUnload"
            rule.dock_for_duration = 42.5
            rule.is_duration_and_rule = True
            rule.ignore_if_blocked_by_filters = True
            rule.load_filter_descriptors = [
                "/Game/FactoryGame/Resource/Parts/IronIngot/Desc_IronIngot.Desc_IronIngot_C"
            ]
            rule.unload_filter_descriptors = [FG_NONE_DESCRIPTOR_PATH]
        reordered_stops.append(
            _to_stop_schema(new_idx, src_stop.station_identifier_path, rule)
        )

    # Pick a second non-docked train to receive a cloned timetable
    clone_target_train = next(
        tr
        for tr in trains
        if tr.actor_id not in docked_trains
        and tr.actor_id != target_reorder_train.actor_id
        and tr.timetable is not None
        and tr.has_explicit_name
    )

    # Find the unnamed train in latest.sav (BP_Train_C_2147303103) to test mTrainName insertion
    unnamed_train = next(
        tr for tr in trains if not tr.has_explicit_name and tr.actor_id not in docked_trains
    )

    # Pick a non-docked LOAD platform (omitted mIsInLoadMode) and a non-docked UNLOAD platform
    load_platform = next(
        p
        for p in platforms
        if p.platform_kind == "freight"
        and p.is_in_load_mode is True
        and not p.is_in_load_mode_stored
        and not p.has_docked_actor
        and not p.is_load_unloading
    )
    unload_platform = next(
        p
        for p in platforms
        if p.platform_kind == "freight"
        and p.is_in_load_mode is False
        and p.is_in_load_mode_stored
        and not p.has_docked_actor
        and not p.is_load_unloading
    )

    # Pick a non-docked station to rename
    rename_station_target = next(
        st for st in stations if st.identifier_path and not st.docking_locomotive
    )

    # Pick a non-docked train to toggle self-driving OFF
    self_driving_train = next(
        tr
        for tr in trains
        if tr.actor_id not in docked_trains
        and tr.is_self_driving_enabled
        and tr.actor_id not in {target_reorder_train.actor_id, clone_target_train.actor_id}
    )

    new_unnamed_train_name = "Pioneer Express \u2192 Main"
    new_station_name = "Central Depot \u2190 Iron"
    new_export_save_name = "Grassy Boi_patched_test"

    ops = [
        PatchOpSetTimetable(
            train_id=target_reorder_train.actor_id,
            stops=reordered_stops,
        ),
        PatchOpCloneTimetable(
            source_train_id=target_reorder_train.actor_id,
            target_train_id=clone_target_train.actor_id,
        ),
        PatchOpFlipPlatformMode(
            platform_actor_id=load_platform.actor_id,
            target_is_load_mode=False,  # LOAD -> UNLOAD
        ),
        PatchOpFlipPlatformMode(
            platform_actor_id=unload_platform.actor_id,
            target_is_load_mode=True,  # UNLOAD -> LOAD
        ),
        PatchOpRenameTrain(
            train_id=unnamed_train.actor_id,
            new_name=new_unnamed_train_name,
        ),
        PatchOpRenameStation(
            station_id=rename_station_target.actor_id,
            new_name=new_station_name,
        ),
        PatchOpSetSelfDriving(
            train_id=self_driving_train.actor_id,
            enabled=False,
        ),
    ]

    # Preview first
    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=7, operations=ops),
        latest_snapshot_id=7,
    )
    assert preview.can_export is True
    assert preview.blocking_errors == []
    assert preview.snapshot_drifted is False
    assert len(preview.diffs) >= 7

    # Export into pytest tmp_path
    exports_dir = tmp_path / "exports"
    export_resp = export_patched_save(
        world_latest,
        catalog_1_2,
        PatchExportRequest(
            source_snapshot_id=7,
            output_save_name=new_export_save_name,
            operations=ops,
        ),
        exports_dir=exports_dir,
        source_save_path=latest_sav_path,
        latest_snapshot_id=7,
    )

    assert export_resp.verified is True
    assert all(c.passed for c in export_resp.verification_checks)

    patched_path = Path(export_resp.output_path)
    backup_path = Path(export_resp.backup_path)
    manifest_path = patched_path.parent / "diff_manifest.json"
    assert patched_path.is_file()
    assert backup_path.is_file()
    assert manifest_path.is_file()
    assert backup_path.name == "original_backup.sav"
    assert patched_path.name.startswith("patched_") and patched_path.name.endswith(".sav")
    assert backup_path.read_bytes() == latest_sav_path.read_bytes()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["verified"] is True
    assert manifest["output_save_name"] == new_export_save_name

    # Independent re-parse from disk to verify every single invariant
    re_world = SaveWorld.from_file(patched_path, use_cache=False)
    assert re_world.eof_aligned is True
    assert re_world.index.eof_exact is True

    # Header invariants: SaveName updated, SaveDataHash UNMODIFIED (Option A)
    assert re_world.header.save_name == new_export_save_name
    assert re_world.header.save_data_hash_bytes == world_latest.header.save_data_hash_bytes
    assert re_world.header.save_data_hash_hex == world_latest.header.save_data_hash_hex

    # Structural invariants: headersLen and persistent object count untouched
    assert re_world.index.persistent_object_count == world_latest.index.persistent_object_count
    assert re_world.index.persistent_header_len == world_latest.index.persistent_header_len

    # SHA-256 byte-for-byte identity on 100% of untouched persistent objects
    expected_mutated_ids = {
        target_reorder_train.timetable_id,
        clone_target_train.timetable_id,
        load_platform.actor_id,
        unload_platform.actor_id,
        unnamed_train.actor_id,
        rename_station_target.identifier_path,
        self_driving_train.actor_id,
    }
    mutated_indices = {
        world_latest.get_span(aid).index  # type: ignore[union-attr]
        for aid in expected_mutated_ids
        if aid is not None
    }
    assert set(manifest["modified_object_indices"]) == mutated_indices

    orig_mv = memoryview(world_latest.body)
    new_mv = memoryview(re_world.body)
    for idx in range(world_latest.index.persistent_object_count):
        if idx in mutated_indices:
            continue
        o_sp = world_latest.index.objects[idx]
        n_sp = re_world.index.objects[idx]
        assert (
            hashlib.sha256(orig_mv[o_sp.obj_record_start : o_sp.obj_record_end]).digest()
            == hashlib.sha256(new_mv[n_sp.obj_record_start : n_sp.obj_record_end]).digest()
        ), f"Untouched object {idx} ({o_sp.instance_name}) changed!"

    # Verify all mutated values read back identically
    re_timetables = extract_timetables(re_world)
    re_trains = {t.actor_id: t for t in extract_trains(re_world, include_inventories=False)}
    re_platforms = {
        p.actor_id: p for p in extract_train_platforms(re_world, include_inventories=False)
    }
    re_stations = {s.actor_id: s for s in extract_train_stations(re_world)}

    # (a) Reordered timetable + FGNoneDescriptor + wait rule + mCurrentStop remapping
    re_tt = re_timetables[target_reorder_train.timetable_id]  # type: ignore[index]
    assert re_tt.current_stop == expected_new_current_stop
    assert re_tt.has_explicit_current_stop == (expected_new_current_stop != 0)
    assert re_tt.stops[re_tt.current_stop].station_identifier_path == old_target_station
    stop0 = re_tt.stops[0]
    assert stop0.docking_rule_set.docking_definition == "ETrainDockingDefinition::TDD_FullyLoadUnload"
    assert math.isclose(stop0.docking_rule_set.dock_for_duration, 42.5, abs_tol=1e-5)
    assert stop0.docking_rule_set.is_duration_and_rule is True
    assert stop0.docking_rule_set.ignore_if_blocked_by_filters is True
    assert stop0.docking_rule_set.load_filter_descriptors == [
        "/Game/FactoryGame/Resource/Parts/IronIngot/Desc_IronIngot.Desc_IronIngot_C"
    ]
    assert stop0.docking_rule_set.unload_filter_descriptors == [FG_NONE_DESCRIPTOR_PATH]

    # (b) Cloned timetable matches source train's updated stops
    re_cloned_tt = re_timetables[clone_target_train.timetable_id]  # type: ignore[index]
    assert len(re_cloned_tt.stops) == len(re_tt.stops)
    assert [s.station_identifier_path for s in re_cloned_tt.stops] == [
        s.station_identifier_path for s in re_tt.stops
    ]
    assert re_cloned_tt.stops[0].docking_rule_set.unload_filter_descriptors == [
        FG_NONE_DESCRIPTOR_PATH
    ]

    # (c) Freight platform flips: LOAD -> UNLOAD (stored 0x10 clear) and UNLOAD -> LOAD (omitted)
    re_load_to_unload = re_platforms[load_platform.actor_id]
    assert re_load_to_unload.is_in_load_mode is False
    assert re_load_to_unload.is_in_load_mode_stored is True

    re_unload_to_load = re_platforms[unload_platform.actor_id]
    assert re_unload_to_load.is_in_load_mode is True
    assert re_unload_to_load.is_in_load_mode_stored is False

    # (d) Unnamed train renamed (mTrainName inserted, flags=2, UTF-16LE round-trip)
    re_unnamed = re_trains[unnamed_train.actor_id]
    assert re_unnamed.has_explicit_name is True
    assert re_unnamed.name == new_unnamed_train_name
    assert re_unnamed.train_name_ftext is not None
    assert re_unnamed.train_name_ftext.flags == TRAIN_NAME_FTEXT_FLAGS
    assert re_unnamed.train_name_ftext.history_type == 255

    # (e) Station renamed (flags=18, UTF-16LE round-trip)
    re_station = re_stations[rename_station_target.actor_id]
    assert re_station.name == new_station_name
    assert re_station.station_name_ftext is not None
    assert re_station.station_name_ftext.flags == STATION_NAME_FTEXT_FLAGS
    assert re_station.station_name_ftext.history_type == 255

    # (f) Self-driving toggled OFF
    re_sd_train = re_trains[self_driving_train.actor_id]
    assert re_sd_train.is_self_driving_enabled is False


# ---------------------------------------------------------------------------
# 3. Safety Guard Tests
# ---------------------------------------------------------------------------


def test_guard_refuses_docked_train_without_override(
    latest_sav_path: Path,
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    tmp_path: Path,
) -> None:
    docked_ids = _docked_train_ids(world_latest)
    assert len(docked_ids) > 0
    docked_train_id = next(iter(docked_ids))

    op = PatchOpSetSelfDriving(train_id=docked_train_id, enabled=False)

    # Refused without override
    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=1, operations=[op], allow_docked_override=False),
    )
    assert preview.can_export is False
    assert any("docked" in err.lower() for err in preview.blocking_errors)

    with pytest.raises(PatchBlockedError):
        export_patched_save(
            world_latest,
            catalog_1_2,
            PatchExportRequest(
                source_snapshot_id=1,
                output_save_name="blocked_docked_train",
                operations=[op],
                allow_docked_override=False,
            ),
            exports_dir=tmp_path / "exports",
            source_save_path=latest_sav_path,
        )

    # Allowed with explicit override (produces warning)
    preview_override = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=1, operations=[op], allow_docked_override=True),
    )
    assert preview_override.can_export is True
    assert any("DOCKED OVERRIDE" in w for w in preview_override.warnings)


def test_guard_refuses_docked_platform_without_override(
    latest_sav_path: Path,
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    tmp_path: Path,
) -> None:
    platforms = extract_train_platforms(world_latest, include_inventories=False)
    docked_platform = next(
        p for p in platforms if p.platform_kind == "freight" and (p.has_docked_actor or p.is_load_unloading)
    )
    op = PatchOpFlipPlatformMode(
        platform_actor_id=docked_platform.actor_id,
        target_is_load_mode=not bool(docked_platform.is_in_load_mode),
    )

    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=1, operations=[op], allow_docked_override=False),
    )
    assert preview.can_export is False
    assert any("docked" in err.lower() for err in preview.blocking_errors)

    with pytest.raises(PatchBlockedError):
        export_patched_save(
            world_latest,
            catalog_1_2,
            PatchExportRequest(
                source_snapshot_id=1,
                output_save_name="blocked_docked_platform",
                operations=[op],
                allow_docked_override=False,
            ),
            exports_dir=tmp_path / "exports",
            source_save_path=latest_sav_path,
        )


def test_guard_blocks_liquid_platform_flip_even_with_override(
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Build_TrainDockingStationLiquid_C flips are HARD BLOCKED even if allow_docked_override=True."""
    real_extract = extract_train_platforms

    def _with_synthetic_liquid(world: SaveWorld, **kwargs: object) -> list[TrainPlatformData]:
        plats = real_extract(world, **kwargs)  # type: ignore[arg-type]
        plats.append(
            TrainPlatformData(
                actor_id="Persistent_Level:PersistentLevel.Build_TrainDockingStationLiquid_C_999999",
                class_path="/Game/FactoryGame/Buildable/Factory/Train/Station/Build_TrainDockingStationLiquid.Build_TrainDockingStationLiquid_C",
                platform_kind="liquid",
                pos_cm=(0.0, 0.0, 0.0),
                quat=(0.0, 0.0, 0.0, 1.0),
                is_in_load_mode=True,
                is_in_load_mode_stored=False,
                is_orientation_reversed=False,
                has_docked_actor=False,
                is_load_unloading=False,
                docked_railroad_vehicle=None,
                station_docking_master=None,
                saved_docking_status=None,
                smoothed_load_rate=None,
                smoothed_unload_rate=None,
                railroad_track=None,
                power_info=None,
                inventory_ref=None,
                inventory=[],
                platform_connection_0=None,
                platform_connection_1=None,
            )
        )
        return plats

    monkeypatch.setattr("app.parser.patcher.extract_train_platforms", _with_synthetic_liquid)

    op = PatchOpFlipPlatformMode(
        platform_actor_id="Persistent_Level:PersistentLevel.Build_TrainDockingStationLiquid_C_999999",
        target_is_load_mode=False,
    )
    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=1, operations=[op], allow_docked_override=True),
    )
    assert preview.can_export is False
    assert any("liquid" in err.lower() for err in preview.blocking_errors)


def test_guard_refuses_max_stops_over_100(
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
) -> None:
    trains = extract_trains(world_latest, include_inventories=False)
    docked_ids = _docked_train_ids(world_latest)
    target_train = next(
        tr for tr in trains if tr.actor_id not in docked_ids and tr.timetable is not None
    )
    valid_ident = target_train.timetable.stops[0].station_identifier_path  # type: ignore[union-attr]
    too_many_stops = [
        _to_stop_schema(i, valid_ident, DockingRuleSetData()) for i in range(MAX_STOPS + 1)
    ]

    # Bypass Pydantic max_length via model_construct to verify patcher-level MAX_STOPS enforcement
    op = PatchOpSetTimetable.model_construct(
        op="set_timetable",
        train_id=target_train.actor_id,
        stops=too_many_stops,
    )
    req = PatchPreviewRequest.model_construct(
        source_snapshot_id=1,
        operations=[op],
        allow_docked_override=False,
    )
    preview = preview_patches(world_latest, catalog_1_2, req)
    assert preview.can_export is False
    assert any("MAX_STOPS" in err for err in preview.blocking_errors)


def test_guard_refuses_invalid_station_ref(
    latest_sav_path: Path,
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    tmp_path: Path,
) -> None:
    trains = extract_trains(world_latest, include_inventories=False)
    docked_ids = _docked_train_ids(world_latest)
    target_train = next(
        tr for tr in trains if tr.actor_id not in docked_ids and tr.timetable is not None
    )
    bad_stop = _to_stop_schema(
        0,
        "Persistent_Level:PersistentLevel.FGTrainStationIdentifier_DOES_NOT_EXIST",
        DockingRuleSetData(),
    )
    op = PatchOpSetTimetable(train_id=target_train.actor_id, stops=[bad_stop])

    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=1, operations=[op]),
    )
    assert preview.can_export is False
    assert any("invalid" in err.lower() for err in preview.blocking_errors)

    with pytest.raises(PatchBlockedError):
        export_patched_save(
            world_latest,
            catalog_1_2,
            PatchExportRequest(
                source_snapshot_id=1,
                output_save_name="invalid_station_ref",
                operations=[op],
            ),
            exports_dir=tmp_path / "exports",
            source_save_path=latest_sav_path,
        )


def test_guard_snapshot_drift_and_verification_failure_cleanup(
    latest_sav_path: Path,
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trains = extract_trains(world_latest, include_inventories=False)
    docked_ids = _docked_train_ids(world_latest)
    target_train = next(tr for tr in trains if tr.actor_id not in docked_ids)
    op = PatchOpRenameTrain(train_id=target_train.actor_id, new_name="Drift Check Train")

    # Snapshot drift flagged in preview
    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=5, operations=[op]),
        latest_snapshot_id=6,
    )
    assert preview.snapshot_drifted is True
    assert preview.latest_snapshot_id == 6

    # Export blocked without acknowledge_snapshot_drift=True
    with pytest.raises(PatchBlockedError):
        export_patched_save(
            world_latest,
            catalog_1_2,
            PatchExportRequest(
                source_snapshot_id=5,
                output_save_name="drift_blocked",
                operations=[op],
                acknowledge_snapshot_drift=False,
            ),
            exports_dir=tmp_path / "exports_drift",
            source_save_path=latest_sav_path,
            latest_snapshot_id=6,
        )

    # Verification failure MUST delete the candidate patched .sav file
    def _failing_verify(*args: object, **kwargs: object) -> list[PatchVerificationCheck]:
        return [
            PatchVerificationCheck(
                name="untouched_objects_sha256",
                passed=False,
                detail="Simulated verification failure",
            )
        ]

    monkeypatch.setattr("app.parser.patcher.verify_patched_save_file", _failing_verify)
    fail_dir = tmp_path / "exports_fail"
    with pytest.raises(PatchVerificationError):
        export_patched_save(
            world_latest,
            catalog_1_2,
            PatchExportRequest(
                source_snapshot_id=6,
                output_save_name="should_be_deleted",
                operations=[op],
            ),
            exports_dir=fail_dir,
            source_save_path=latest_sav_path,
            latest_snapshot_id=6,
        )

    # Candidate patched_*.sav must not remain on disk, while manifest records failure
    leftover_patched = list(fail_dir.rglob("patched_*.sav"))
    assert leftover_patched == []
    manifests = list(fail_dir.rglob("diff_manifest.json"))
    assert len(manifests) == 1
    assert json.loads(manifests[0].read_text(encoding="utf-8"))["verified"] is False


def test_guard_clone_onto_train_without_timetable_and_forbidden_mounts(
    latest_sav_path: Path,
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trains = extract_trains(world_latest, include_inventories=False)
    docked_ids = _docked_train_ids(world_latest)
    src_train = next(
        tr for tr in trains if tr.actor_id not in docked_ids and tr.timetable is not None
    )

    real_extract_trains = extract_trains

    def _with_timetabless_train(world: SaveWorld, **kwargs: object) -> list[TrainData]:
        items = real_extract_trains(world, **kwargs)  # type: ignore[arg-type]
        items.append(
            TrainData(
                actor_id="Persistent_Level:PersistentLevel.BP_Train_C_999999",
                name="No Timetable Train",
                has_explicit_name=True,
                train_name_ftext=None,
                is_self_driving_enabled=False,
                is_derailed=False,
                velocity=0.0,
                first_vehicle=None,
                last_vehicle=None,
                timetable_id=None,
                timetable=None,
                vehicles=[],
                consist="",
                loco_count=0,
                wagon_count=0,
                has_rear_loco=False,
                is_push_pull=False,
            )
        )
        return items

    monkeypatch.setattr("app.parser.patcher.extract_trains", _with_timetabless_train)

    clone_op = PatchOpCloneTimetable(
        source_train_id=src_train.actor_id,
        target_train_id="Persistent_Level:PersistentLevel.BP_Train_C_999999",
    )
    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=1, operations=[clone_op]),
    )
    assert preview.can_export is False
    assert any("FGRailroadTimeTable" in err for err in preview.blocking_errors)

    # Hard safety guard: exporting into /mnt/unraid or /mnt/c must always be blocked
    rename_op = PatchOpRenameTrain(train_id=src_train.actor_id, new_name="Safe Name")
    for forbidden in (Path("/mnt/unraid/satisfactory/exports"), Path("/mnt/c/temp/exports")):
        with pytest.raises(PatchBlockedError):
            export_patched_save(
                world_latest,
                catalog_1_2,
                PatchExportRequest(
                    source_snapshot_id=1,
                    output_save_name="forbidden_mount_test",
                    operations=[rename_op],
                ),
                exports_dir=forbidden,
                source_save_path=latest_sav_path,
            )


def test_filter_catalog_resolution_and_current_stop_removal_clamp(
    latest_sav_path: Path,
    world_latest: SaveWorld,
    catalog_1_2: GameCatalog,
    tmp_path: Path,
) -> None:
    trains = extract_trains(world_latest, include_inventories=False)
    docked_ids = _docked_train_ids(world_latest)
    # Pick a non-docked train with >= 2 stops and explicit mCurrentStop > 0
    target_train = next(
        tr
        for tr in trains
        if tr.actor_id not in docked_ids
        and tr.timetable is not None
        and len(tr.timetable.stops) >= 2
        and tr.timetable.current_stop > 0
    )
    assert target_train.timetable is not None
    # Remove the current target station and use catalog short/display item names in filters
    remaining = [
        s
        for s in target_train.timetable.stops
        if s.station_identifier_path
        != target_train.timetable.stops[target_train.timetable.current_stop].station_identifier_path
    ]
    assert len(remaining) >= 1
    edited_stops = [
        TimetableStopDetail(
            stop_index=i,
            station_id=s.station_identifier_path,
            station_identifier_path=s.station_identifier_path,
            station_name="",
            docking_rule_set=DockingRuleSetSchema(
                docking_definition="TDD_LoadUnloadOnce",
                dock_for_duration=15.0,
                is_duration_and_rule=False,
                ignore_if_blocked_by_filters=False,
                load_filter_descriptors=["Heavy Modular Frame"] if i == 0 else [],
                unload_filter_descriptors=["FGNoneDescriptor"] if i == 0 else [],
            ),
        )
        for i, s in enumerate(remaining)
    ]

    op = PatchOpSetTimetable(train_id=target_train.actor_id, stops=edited_stops)
    preview = preview_patches(
        world_latest,
        catalog_1_2,
        PatchPreviewRequest(source_snapshot_id=2, operations=[op]),
        latest_snapshot_id=2,
    )
    assert preview.can_export is True
    assert any("clamped" in w.lower() for w in preview.warnings)

    resp = export_patched_save(
        world_latest,
        catalog_1_2,
        PatchExportRequest(
            source_snapshot_id=2,
            output_save_name="clamped_stop_and_display_filter",
            operations=[op],
        ),
        exports_dir=tmp_path / "exports_clamp",
        source_save_path=latest_sav_path,
        latest_snapshot_id=2,
    )
    assert resp.verified is True

    re_world = SaveWorld.from_file(resp.output_path, use_cache=False)
    re_tt = extract_timetables(re_world)[target_train.timetable_id]  # type: ignore[index]
    assert 0 <= re_tt.current_stop < len(edited_stops)
    assert re_tt.stops[0].docking_rule_set.load_filter_descriptors == [
        "/Game/FactoryGame/Resource/Parts/ModularFrameHeavy/Desc_ModularFrameHeavy.Desc_ModularFrameHeavy_C"
    ]
    assert re_tt.stops[0].docking_rule_set.unload_filter_descriptors == [FG_NONE_DESCRIPTOR_PATH]

