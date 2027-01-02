"""Wave 4 regression tests for train push-pull mechanics, surgical patcher safety,
train API routes, and Antigravity MCP server hardening.
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.analysis.factories import FactoryAnalysisResult, analyze_factories
from app.analysis.rail_graph import RailGraph, build_rail_graph
from app.analysis.trains import (
    TrainAnalysisResult,
    _build_stop_sim_profiles,
    _classify_filter,
    _estimate_train_item_station_demands,
    _filter_allows_item,
    _infer_wagon_planned_item,
    analyze_trains,
)
from app.api.routes_trains import _get_simulation_clock
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.main import app
from app.parser.domain_extract import (
    DockingRuleSetData,
    InventoryItemData,
    TimetableData,
    TimetableStopData,
    TrainData,
    TrainVehicleData,
    extract_timetables,
    extract_trains,
)
from app.parser.patcher import (
    DESC_NONE_BLUEPRINT_PATH,
    FG_NONE_DESCRIPTOR_PATH,
    _CompiledPatchPlan,
    _GuardrailBayInfo,
    _WorldPatchContext,
    _extract_train_unload_deliveries,
    _filter_intact_seed_slot_items,
    _reachable_wagon_bay_indices,
    preview_patches,
    verify_patched_save_file,
)
from app.parser.save_model import SaveWorld
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    DockingRuleSetSchema,
    InventoryEntry,
    PatchOpFlipPlatformMode,
    PatchOpSetSelfDriving,
    PatchOpSetTimetable,
    PatchPreviewRequest,
    PatchPreviewResponse,
    PlatformBayDetail,
    StationDetail,
    TimetableStopDetail,
    TrainVehicleSlot,
    Vec3M,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MCP_SERVER_PATH = REPO_ROOT / "integrations" / "antigravity" / "mcp_server.py"
API_KEY = "wave4-audit-secret-key"


def _load_mcp_server() -> Any:
    spec = importlib.util.spec_from_file_location("wave4_mcp_server", MCP_SERVER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mcp_server = _load_mcp_server()


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@pytest.fixture(scope="module")
def latest_world(latest_sav_path: Path) -> SaveWorld:
    cache_dir = latest_sav_path.parents[1] / "cache"
    return SaveWorld.from_file(latest_sav_path, cache_dir=cache_dir, use_cache=True)


@pytest.fixture(scope="module")
def latest_rail_graph(latest_world: SaveWorld) -> RailGraph:
    return build_rail_graph(latest_world, snapshot_id=1)


@pytest.fixture(scope="module")
def latest_factories(latest_world: SaveWorld, catalog: GameCatalog) -> FactoryAnalysisResult:
    return analyze_factories(latest_world, catalog, hide_legacy=False)


@pytest.fixture(scope="module")
def latest_train_analysis(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_factories: FactoryAnalysisResult,
) -> TrainAnalysisResult:
    return analyze_trains(
        latest_world,
        catalog,
        latest_rail_graph,
        factories_result=latest_factories,
        snapshot_id=1,
    )


def _mk_vehicle(
    idx: int,
    kind: str,
    *,
    reversed_flag: bool = False,
    coupler_0: str | None = None,
    coupler_1: str | None = None,
    inv: list[InventoryItemData] | None = None,
) -> TrainVehicleData:
    return TrainVehicleData(
        actor_id=f"veh-{idx}",
        class_path="/Game/Loco" if kind == "locomotive" else "/Game/Wagon",
        vehicle_kind=kind,  # type: ignore[arg-type]
        pos_cm=(0.0, 0.0, 0.0),
        quat=(0.0, 0.0, 0.0, 1.0),
        is_orientation_reversed=reversed_flag,
        is_simulated=True,
        track_position=None,
        coupler_0=coupler_0,
        coupler_1=coupler_1,
        inventory=list(inv or []),
    )


def _mk_train(
    vehicles: list[TrainVehicleData],
    *,
    is_push_pull: bool,
    consist: str = "",
) -> TrainData:
    locos = [v for v in vehicles if v.vehicle_kind == "locomotive"]
    wagons = [v for v in vehicles if v.vehicle_kind == "freight_wagon"]
    return TrainData(
        actor_id="Persistent_Level:PersistentLevel.BP_Train_C_9001",
        name="Synthetic Train",
        has_explicit_name=True,
        train_name_ftext=None,
        is_self_driving_enabled=True,
        is_derailed=False,
        velocity=0.0,
        first_vehicle=vehicles[0].actor_id if vehicles else None,
        last_vehicle=vehicles[-1].actor_id if vehicles else None,
        timetable_id="tt-9001",
        timetable=None,
        vehicles=vehicles,
        consist=consist or "-".join(
            ("L" if v.vehicle_kind == "locomotive" else "W")
            + ("r" if v.is_orientation_reversed else "")
            for v in vehicles
        ),
        loco_count=len(locos),
        wagon_count=len(wagons),
        has_rear_loco=len(vehicles) > 1 and vehicles[-1].vehicle_kind == "locomotive",
        is_push_pull=is_push_pull,
    )


# ---------------------------------------------------------------------------
# 1. domain_extract.py: strict end-locomotive push-pull detection
# ---------------------------------------------------------------------------


def test_domain_extract_is_push_pull_requires_opposing_end_locomotives(
    latest_world: SaveWorld,
) -> None:
    # Real save: verify extracted trains satisfy strict end-loco push-pull invariant
    trains = extract_trains(latest_world, include_inventories=False)
    for tr in trains:
        if tr.is_push_pull:
            assert len(tr.vehicles) >= 2
            assert tr.vehicles[0].vehicle_kind == "locomotive"
            assert tr.vehicles[-1].vehicle_kind == "locomotive"
            assert tr.vehicles[0].is_orientation_reversed != tr.vehicles[-1].is_orientation_reversed

    # Synthetic consist check through extract_trains with patched vehicles: L-Lr-W-W must NOT be push-pull
    v0 = _mk_vehicle(0, "locomotive", reversed_flag=False, coupler_1="veh-1")
    v1 = _mk_vehicle(1, "locomotive", reversed_flag=True, coupler_0="veh-0", coupler_1="veh-2")
    v2 = _mk_vehicle(2, "freight_wagon", reversed_flag=False, coupler_0="veh-1", coupler_1="veh-3")
    v3 = _mk_vehicle(3, "freight_wagon", reversed_flag=False, coupler_0="veh-2")
    vehicles_map = {v.actor_id: v for v in (v0, v1, v2, v3)}

    sample_train = next(t for t in trains if t.vehicles)
    fake_dec = SimpleNamespace(
        instance_name=sample_train.actor_id,
        properties={},
    )
    with (
        patch.object(latest_world, "decode_class", return_value=[fake_dec]),
        patch("app.parser.domain_extract.extract_timetables", return_value={}),
        patch("app.parser.domain_extract.extract_railroad_vehicles", return_value=vehicles_map),
        patch("app.parser.domain_extract.prop_ftext", return_value=None),
        patch(
            "app.parser.domain_extract.prop_obj_ref_path",
            side_effect=[v0.actor_id, v3.actor_id, None],
        ),
        patch("app.parser.domain_extract.prop_bool", return_value=False),
    ):
        extracted = extract_trains(latest_world, include_inventories=False)
        assert len(extracted) == 1
        assert extracted[0].consist == "L-Lr-W-W"
        assert extracted[0].is_push_pull is False
        assert extracted[0].has_rear_loco is False


# ---------------------------------------------------------------------------
# 2. trains.py: MISSING_NONE_FILTER gating, push-pull alignment, wildcard filter
# ---------------------------------------------------------------------------


def test_missing_none_filter_gated_on_opposite_mode_platforms(
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    station_by_id = {s.station_id: s for s in latest_train_analysis.stations}
    mnf_diags = [
        (tr.name, d)
        for tr in latest_train_analysis.trains
        for d in tr.diagnostics
        if d.code == "MISSING_NONE_FILTER"
    ]
    # All 6 single-mode false warnings on latest.sav are gone; 4 mixed-mode stations remain
    assert len(mnf_diags) == 4
    for _, diag in mnf_diags:
        st = station_by_id.get(diag.station_id or "")
        assert st is not None
        want_load = "leaves Load filter empty" in diag.message
        assert any(
            p.platform_kind in ("freight", "fluid") and p.is_load_mode is want_load
            for p in st.platforms
        )


def test_push_pull_reversed_docking_alignment_and_sim_profiles(
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    pp = next(t for t in latest_train_analysis.trains if "2147303103" in t.train_id)
    assert pp.consist == "L-Wr-W-Lr"
    assert pp.is_push_pull is True

    # Stop 0 (Space Elevator Transfer, 1-bay UNLOAD Rubber): slot 2 must align to bay 1
    stop0_align = pp.bay_alignments[0]
    slot2_s0 = next(s for s in stop0_align.slots if s.slot_index == 2)
    assert slot2_s0.bay_index == 1
    assert slot2_s0.platform_kind == "freight"
    assert slot2_s0.platform_mode == "unload"

    # Stop 1 (Copper Products, 1-bay LOAD): slot 2 aligns to bay 1 via reversed docking
    stop1_align = pp.bay_alignments[1]
    slot2_s1 = next(s for s in stop1_align.slots if s.slot_index == 2)
    assert slot2_s1.bay_index == 1
    assert slot2_s1.platform_kind == "freight"
    assert slot2_s1.platform_mode == "load"

    # _build_stop_sim_profiles selects reversed docking at Space Elevator Transfer for slot 2
    station_by_id = {s.station_id: s for s in latest_train_analysis.stations}
    profiles = _build_stop_sim_profiles(
        pp.stops, pp.vehicles, station_by_id, is_push_pull=True
    )
    assert 2 in profiles[0].slot_actions
    assert profiles[0].slot_actions[2].mode == "unload"
    assert profiles[0].slot_actions[2].item_class == "Desc_Rubber_C"
    # Slot 2 does NOT double-load at Copper Products (stop 1) when slot 1 docks forward
    assert 2 not in profiles[1].slot_actions

    # _infer_wagon_planned_item infers reversed bay item for empty wagon on push-pull consist
    empty_slot2 = _mk_vehicle(2, "freight_wagon")
    st_load = StationDetail(
        station_id="st-load",
        actor_id="st-load",
        identifier_path="id-load",
        name="Single Bay Load",
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        heading_deg=0.0,
        platforms=[
            PlatformBayDetail(
                bay_index=1,
                actor_id="p-1",
                class_name="Build_TrainDockingStation_C",
                platform_kind="freight",
                is_load_mode=True,
                inventory=[
                    InventoryEntry(
                        item_class="Desc_Rubber_C",
                        display_name="Rubber",
                        quantity=200.0,
                        unit="items",
                    )
                ],
            )
        ],
    )
    stop_load = TimetableStopDetail(
        stop_index=0,
        station_id="st-load",
        station_identifier_path="id-load",
        station_name="Single Bay Load",
        docking_rule_set=DockingRuleSetSchema(),
    )
    inferred_cls, inferred_role = _infer_wagon_planned_item(
        2,
        empty_slot2,
        [stop_load],
        {"st-load": st_load},
        n_vehicles=4,
        is_push_pull=True,
    )
    assert inferred_cls == "Desc_Rubber_C"
    assert inferred_role == "solid"

    # _estimate_train_item_station_demands matches reversed slot 2 -> bay 1 unload demand
    st_unload = StationDetail(
        station_id="st-unload",
        actor_id="st-unload",
        identifier_path="id-unload",
        name="Single Bay Unload",
        pos_m=Vec3M(x=100.0, y=0.0, z=0.0),
        heading_deg=0.0,
        platforms=[
            PlatformBayDetail(
                bay_index=1,
                actor_id="p-u1",
                class_name="Build_TrainDockingStation_C",
                platform_kind="freight",
                is_load_mode=False,
                inventory=[],
            )
        ],
    )
    stop_unload = TimetableStopDetail(
        stop_index=1,
        station_id="st-unload",
        station_identifier_path="id-unload",
        station_name="Single Bay Unload",
        docking_rule_set=DockingRuleSetSchema(),
    )
    demands = _estimate_train_item_station_demands(
        item_cls="Desc_Rubber_C",
        cargo_role="solid",
        item_slots={2},
        n_vehicles=4,
        is_push_pull=True,
        stop_details=[stop_load, stop_unload],
        station_detail_by_id={"st-load": st_load, "st-unload": st_unload},
        factory_demand_by_station={"st-unload": {"Desc_Rubber_C": 120.0}},
    )
    assert demands == {"st-unload": 120.0}


def test_classify_filter_treats_wildcard_as_all() -> None:
    for wildcard in (
        "/Script/FactoryGame.FGWildCardDescriptor",
        "FGWildCardDescriptor",
        "/Game/FactoryGame/Resource/FilteringRules/Desc_Wildcard.Desc_Wildcard_C",
        "Desc_Wildcard_C",
    ):
        assert _classify_filter([wildcard]) == ("all", [])
        assert _filter_allows_item([wildcard], "Desc_IronIngot_C") is True


# ---------------------------------------------------------------------------
# 3. patcher.py: strict filters, flip_platform_mode guardrails, push-pull, scoped verify
# ---------------------------------------------------------------------------


def test_patcher_strict_filter_validation_and_mixed_none_rejection(
    latest_world: SaveWorld,
    catalog: GameCatalog,
) -> None:
    ctx = _WorldPatchContext(latest_world, catalog)

    # Canonicalizes special descriptors even if wrapped in a bogus path
    assert (
        ctx.resolve_filter_descriptor("/Game/DoesNotExist/Typo.Desc_None_C")
        == DESC_NONE_BLUEPRINT_PATH
    )
    assert ctx.resolve_filter_descriptor("FGNoneDescriptor") == FG_NONE_DESCRIPTOR_PATH

    # Rejects forged full UE item paths
    with pytest.raises(ValueError, match="Invalid UE asset path"):
        ctx.resolve_filter_descriptor("/Game/DoesNotExist/Typo.Desc_IronIngot_C")

    # Rejects non-catalog Blueprint classes (802-Blueprint fallback removed)
    with pytest.raises(ValueError, match="not in 1.2.6 catalog"):
        ctx.resolve_filter_descriptor(
            "/Game/FactoryGame/Buildable/Factory/TradingPost/Build_TradingPost.Build_TradingPost_C"
        )

    # Valid catalog UE path succeeds
    valid_iron = "/Game/FactoryGame/Resource/Parts/IronIngot/Desc_IronIngot.Desc_IronIngot_C"
    assert ctx.resolve_filter_descriptor(valid_iron) == valid_iron

    # Rejects mixed [FGNoneDescriptor, RealItem] filter list in preview_patches
    tr = next(t for t in ctx.trains if t.timetable is not None and len(t.timetable.stops) >= 2)
    bad_stops = [
        TimetableStopDetail(
            stop_index=idx,
            station_id=s.station_identifier_path,
            station_identifier_path=s.station_identifier_path,
            station_name=f"S{idx}",
            docking_rule_set=DockingRuleSetSchema(
                load_filter_descriptors=[FG_NONE_DESCRIPTOR_PATH, valid_iron] if idx == 0 else [],
                unload_filter_descriptors=[],
            ),
        )
        for idx, s in enumerate(tr.timetable.stops)
    ]
    prev = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[PatchOpSetTimetable(train_id=tr.actor_id, stops=bad_stops)],
            allow_docked_override=True,
        ),
    )
    assert prev.can_export is False
    assert any("cannot mix FGNoneDescriptor" in err for err in prev.blocking_errors)


def test_patcher_flip_platform_mode_guardrails_standalone_and_combined(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
    latest_factories: FactoryAnalysisResult,
) -> None:
    # Standalone flip: Adaptive Control Unit UNLOAD -> LOAD destroys Automated Wiring delivery
    acu_plat = "Persistent_Level:PersistentLevel.Build_TrainDockingStation_C_2146869772"
    prev_acu = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[
                PatchOpFlipPlatformMode(platform_actor_id=acu_plat, target_is_load_mode=True)
            ],
        ),
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
        factories_result=latest_factories,
    )
    aw_imp = next(
        (i for i in prev_acu.item_throughput_impacts if i.item_class == "Desc_SpaceElevatorPart_3_C"),
        None,
    )
    assert aw_imp is not None
    assert aw_imp.before_capacity_per_min == pytest.approx(337.55, abs=1.0)
    assert aw_imp.after_capacity_per_min == 0.0
    assert aw_imp.required_per_min == pytest.approx(25.0, abs=0.5)
    assert aw_imp.is_shortfall is True

    # Combined flip + no-op set_self_driving: Computer Factory Bay 2 LOAD -> UNLOAD
    # Must preserve unmutated BEFORE=1295.55 (never double to 2591.09) and drop AFTER to 0.0
    cf_st = next(s for s in latest_train_analysis.stations if s.name == "Computer Factory")
    cf_bay2 = next(p for p in cf_st.platforms if p.bay_index == 2)
    pp = next(t for t in latest_train_analysis.trains if "2147303103" in t.train_id)
    prev_cf = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[
                PatchOpFlipPlatformMode(
                    platform_actor_id=cf_bay2.actor_id, target_is_load_mode=False
                ),
                PatchOpSetSelfDriving(
                    train_id=pp.train_id, enabled=pp.self_driving_enabled
                ),
            ],
            allow_docked_override=True,
        ),
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
        factories_result=latest_factories,
    )
    rub_imp = next(
        (i for i in prev_cf.item_throughput_impacts if i.item_class == "Desc_Rubber_C"),
        None,
    )
    assert rub_imp is not None
    assert rub_imp.before_capacity_per_min == pytest.approx(1295.55, abs=1.0)
    assert rub_imp.after_capacity_per_min == 0.0


def test_patcher_push_pull_asymmetric_cap_and_symmetric_seed_slot_items() -> None:
    # 1. L-Lr-W-W has wagon at chain[-1]: must NOT allow reversed bay docking
    non_pp = _mk_train(
        [
            _mk_vehicle(0, "locomotive", reversed_flag=False),
            _mk_vehicle(1, "locomotive", reversed_flag=True),
            _mk_vehicle(2, "freight_wagon"),
            _mk_vehicle(3, "freight_wagon"),
        ],
        is_push_pull=True,  # even if flag were stale, end-loco gate rejects reverse docking
    )
    assert _reachable_wagon_bay_indices(non_pp) == {2, 3}

    # 2. Asymmetric L-L-W-Lr (1 wagon at slot 2): reachable bays {1, 2} but cars_for_item capped at 1
    asym = _mk_train(
        [
            _mk_vehicle(0, "locomotive", reversed_flag=False),
            _mk_vehicle(1, "locomotive", reversed_flag=False),
            _mk_vehicle(2, "freight_wagon"),
            _mk_vehicle(3, "locomotive", reversed_flag=True),
        ],
        is_push_pull=True,
    )
    assert _reachable_wagon_bay_indices(asym) == {1, 2}
    stops = [
        TimetableStopData(0, "id-load", DockingRuleSetData()),
        TimetableStopData(1, "id-unload", DockingRuleSetData()),
    ]
    bays = {
        "id-load": [
            _GuardrailBayInfo(1, "p1", "freight", "load", "Desc_IronIngot_C", "Iron Ingot"),
            _GuardrailBayInfo(2, "p2", "freight", "load", "Desc_IronIngot_C", "Iron Ingot"),
        ],
        "id-unload": [
            _GuardrailBayInfo(1, "p3", "freight", "unload", "Desc_IronIngot_C", "Iron Ingot"),
            _GuardrailBayInfo(2, "p4", "freight", "unload", "Desc_IronIngot_C", "Iron Ingot"),
        ],
    }
    sid_names = {"id-load": ("st-load", "Load"), "id-unload": ("st-unload", "Unload")}
    deliv_asym = _extract_train_unload_deliveries(
        asym, stops, bays, sid_names, require_load_source=True
    )
    assert deliv_asym == {"Desc_IronIngot_C": (1, {"st-unload"})}

    # 3. Symmetric L-Wr-W-Lr: load Bay 2, unload empty Bay 1 -> mirrored lookup delivers 1 car
    sym = _mk_train(
        [
            _mk_vehicle(0, "locomotive", reversed_flag=False),
            _mk_vehicle(1, "freight_wagon", reversed_flag=True),
            _mk_vehicle(2, "freight_wagon", reversed_flag=False),
            _mk_vehicle(3, "locomotive", reversed_flag=True),
        ],
        is_push_pull=True,
    )
    bays_mirror = {
        "id-load": [
            _GuardrailBayInfo(2, "p2", "freight", "load", "Desc_Rubber_C", "Rubber"),
        ],
        "id-unload": [
            _GuardrailBayInfo(1, "p3", "freight", "unload", None, None),
        ],
    }
    deliv_sym = _extract_train_unload_deliveries(
        sym, stops, bays_mirror, sid_names, require_load_source=True
    )
    assert deliv_sym == {"Desc_Rubber_C": (1, {"st-unload"})}

    # 4. No-op set_timetable with empty load/unload bay buffers keeps seed_slot_items symmetrically
    bays_empty = {
        "id-load": [_GuardrailBayInfo(1, "p1", "freight", "load", None, None)],
        "id-unload": [_GuardrailBayInfo(1, "p2", "freight", "unload", None, None)],
    }
    seed = {1: {"Desc_IronPlate_C"}}
    kept_noop = _filter_intact_seed_slot_items(
        sym, stops, stops, bays_empty, bays_empty, sid_names, seed
    )
    assert kept_noop == {1: {"Desc_IronPlate_C"}}
    deliv_noop = _extract_train_unload_deliveries(
        sym, stops, bays_empty, sid_names, seed_slot_items=kept_noop, require_load_source=True
    )
    assert deliv_noop == {"Desc_IronPlate_C": (1, {"st-unload"})}

    # Blocking Load filter with FGNoneDescriptor drops the seeded item -> no false credit
    blocked_stops = [
        TimetableStopData(
            0,
            "id-load",
            DockingRuleSetData(load_filter_descriptors=[FG_NONE_DESCRIPTOR_PATH]),
        ),
        TimetableStopData(1, "id-unload", DockingRuleSetData()),
    ]
    kept_blocked = _filter_intact_seed_slot_items(
        sym, stops, blocked_stops, bays_empty, bays_empty, sid_names, seed
    )
    assert kept_blocked == {}


def test_verify_patched_save_scopes_current_stop_to_mutated_timetables(
    latest_sav_path: Path,
    latest_world: SaveWorld,
    catalog: GameCatalog,
) -> None:
    real_tts = extract_timetables(latest_world)
    untouched_id, untouched_tt = next(iter(real_tts.items()))
    corrupted_untouched = TimetableData(
        actor_id=untouched_tt.actor_id,
        current_stop=999,  # stale out-of-bounds mCurrentStop on an UNTOUCHED train
        has_explicit_current_stop=True,
        stops=list(untouched_tt.stops),
    )
    patched_tts = dict(real_tts)
    patched_tts[untouched_id] = corrupted_untouched

    plan = _CompiledPatchPlan(
        preview=PatchPreviewResponse(
            source_snapshot_id=1,
            source_save_hash=latest_world.md5_hex,
            latest_snapshot_id=1,
            can_export=True,
        ),
        modified_payloads={},
        expected_timetables={},  # untouched_id is NOT in expected_timetables
        expected_platforms={},
        expected_train_names={},
        expected_station_names={},
        expected_self_driving={},
    )
    with patch("app.parser.patcher.extract_timetables", return_value=patched_tts):
        checks = verify_patched_save_file(
            latest_world,
            latest_sav_path,
            catalog,
            plan,
            expected_save_name=latest_world.header.save_name,
        )
    sem_check = next(c for c in checks if c.name == "semantic_validation")
    assert sem_check.passed is True, sem_check.detail

    # Conversely, a forged full UE item path on a MUTATED timetable MUST fail semantic_validation
    forged_stops = list(untouched_tt.stops)
    forged_stops[0] = TimetableStopData(
        stop_index=0,
        station_identifier_path=forged_stops[0].station_identifier_path,
        docking_rule_set=DockingRuleSetData(
            load_filter_descriptors=["/Game/DoesNotExist/Typo.Desc_IronIngot_C"],
            unload_filter_descriptors=[],
        ),
    )
    forged_tts = dict(real_tts)
    forged_tts[untouched_id] = TimetableData(
        actor_id=untouched_tt.actor_id,
        current_stop=0,
        has_explicit_current_stop=False,
        stops=forged_stops,
    )
    from app.parser.patcher import _ExpectedTimetableMutation

    plan_forged = _CompiledPatchPlan(
        preview=plan.preview,
        modified_payloads={},
        expected_timetables={
            untouched_id: _ExpectedTimetableMutation(
                timetable_actor_id=untouched_id,
                train_actor_id="tr-x",
                expected_current_stop=0,
                expected_stops=[
                    (s.station_identifier_path, s.docking_rule_set) for s in forged_stops
                ],
            )
        },
        expected_platforms={},
        expected_train_names={},
        expected_station_names={},
        expected_self_driving={},
    )
    with patch("app.parser.patcher.extract_timetables", return_value=forged_tts):
        forged_checks = verify_patched_save_file(
            latest_world,
            latest_sav_path,
            catalog,
            plan_forged,
            expected_save_name=latest_world.header.save_name,
        )
    forged_sem = next(c for c in forged_checks if c.name == "semantic_validation")
    assert forged_sem.passed is False
    assert "Invalid UE asset path" in forged_sem.detail


# ---------------------------------------------------------------------------
# 4. routes_trains.py: drift export integrity, hide_legacy/plan_only, active-relative clock
# ---------------------------------------------------------------------------


@dataclass
class _TwoSnapEnv:
    client: TestClient
    runtime: AppRuntime
    older_id: int
    latest_id: int


@pytest.fixture(scope="module")
def two_snap_env(
    older_sav_path: Path,
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> _TwoSnapEnv:
    data_dir = tmp_path_factory.mktemp("wave4_routes_data")
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=data_dir,
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=API_KEY,
    )
    rt = AppRuntime(settings=settings)
    older_id = rt.ingest_save(older_sav_path, filename="older.sav")
    latest_id = rt.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(rt)

    mp = pytest.MonkeyPatch()
    mp.setenv("MAPPER_API_KEY", API_KEY)
    reset_settings_cache()

    client = TestClient(app)
    try:
        yield _TwoSnapEnv(client=client, runtime=rt, older_id=older_id, latest_id=latest_id)
    finally:
        client.close()
        mp.undo()
        reset_runtime()
        reset_settings_cache()


def test_patch_export_drift_integrity_nonexistent_404_and_manifest_guardrails(
    two_snap_env: _TwoSnapEnv,
) -> None:
    client = two_snap_env.client
    headers = {"X-API-Key": API_KEY}
    acu_plat = "Persistent_Level:PersistentLevel.Build_TrainDockingStation_C_2146869772"
    ops = [{"op": "flip_platform_mode", "platform_actor_id": acu_plat, "target_is_load_mode": True}]

    # 1. Nonexistent source_snapshot_id is rejected with 404 on both preview and export
    r_prev_404 = client.post(
        "/api/patch/preview",
        json={"source_snapshot_id": 999999, "operations": ops},
    )
    assert r_prev_404.status_code == 404

    r_exp_404 = client.post(
        "/api/patch/export",
        headers=headers,
        json={
            "source_snapshot_id": 999999,
            "output_save_name": "should_fail_404",
            "acknowledge_snapshot_drift": True,
            "operations": ops,
        },
    )
    assert r_exp_404.status_code == 404

    # 2. Export with stale source_snapshot_id=older_id and acknowledge_snapshot_drift=True
    r_exp = client.post(
        "/api/patch/export",
        headers=headers,
        json={
            "source_snapshot_id": two_snap_env.older_id,
            "output_save_name": "wave4_drift_audit_test",
            "acknowledge_snapshot_drift": True,
            "operations": ops,
        },
    )
    assert r_exp.status_code == 200, r_exp.text
    exp_body = r_exp.json()
    # Response records active_snapshot_id (latest_id), NOT stale older_id
    assert exp_body["source_snapshot_id"] == two_snap_env.latest_id

    # diff_manifest.json records active_snapshot_id and includes guardrail warnings
    manifest_path = Path(exp_body["output_path"]).parent / "diff_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["source_snapshot_id"] == two_snap_env.latest_id
    assert manifest["requested_source_snapshot_id"] == two_snap_env.older_id
    assert any("Automated Wiring" in w for w in manifest["warnings"])
    assert any(
        imp["item_class"] == "Desc_SpaceElevatorPart_3_C" and imp["is_shortfall"]
        for imp in manifest["item_throughput_impacts"]
    )

    # export_audit_log records active_snapshot_id alongside active latest.sav file
    exports = client.get("/api/patch/exports").json()["exports"]
    rec = next(e for e in exports if e["id"] == exp_body["export_id"])
    assert rec["source_snapshot_id"] == two_snap_env.latest_id
    assert rec["source_save"] == Path(two_snap_env.runtime.source_save_path).name
    assert manifest["source_save_hash"] == two_snap_env.runtime.world.md5_hex

    # rollback_window_sec was computed from active latest.sav (NOT 7-day-older older.sav)
    r_prev_latest = client.post(
        "/api/patch/preview",
        json={"source_snapshot_id": two_snap_env.latest_id, "operations": ops},
    ).json()
    assert abs(exp_body["rollback_window_sec"] - r_prev_latest["rollback_window_sec"]) < 30


def test_trains_and_stations_hide_legacy_and_plan_only_filtering(
    two_snap_env: _TwoSnapEnv,
) -> None:
    client = two_snap_env.client

    all_trains = client.get("/api/trains").json()["trains"]
    active_trains = client.get("/api/trains", params={"hide_legacy": "true"}).json()["trains"]
    assert any(t["name"] == "Obsolete" for t in all_trains)
    assert all(t["name"] != "Obsolete" for t in active_trains)
    assert len(active_trains) < len(all_trains)

    all_stations = client.get("/api/stations").json()["stations"]
    active_stations = client.get("/api/stations", params={"hide_legacy": "true"}).json()["stations"]
    assert any("Legacy" in s["name"] for s in all_stations)
    assert all("Legacy" not in s["name"] for s in active_stations)
    assert len(active_stations) < len(all_stations)

    # plan_only=true returns valid subset (empty when no plan is linked)
    plan_stations = client.get("/api/stations", params={"plan_only": "true"}).json()["stations"]
    assert isinstance(plan_stations, list)
    assert len(plan_stations) <= len(all_stations)


def test_simulation_clock_resolves_predecessor_relative_to_active_snapshot_id() -> None:
    snaps = [
        {"id": 3, "play_duration_sec": 500},
        {"id": 2, "play_duration_sec": 250},
        {"id": 1, "play_duration_sec": 100},
    ]
    fake_db = SimpleNamespace(list_snapshots=lambda limit=500: snaps)
    fake_world = SimpleNamespace(header=SimpleNamespace(play_duration_seconds=250))

    # Active snapshot #2 -> predecessor is #1 (delta = 250 - 100 = 150, NOT #3 - #2 = 250)
    rt_mid = SimpleNamespace(active_snapshot_id=2, db=fake_db)
    play, delta, paused = _get_simulation_clock(rt_mid, fake_world)
    assert (play, delta, paused) == (250, 150, False)

    # Active snapshot #1 (earliest) -> no predecessor (delta = None)
    rt_first = SimpleNamespace(active_snapshot_id=1, db=fake_db)
    play1, delta1, paused1 = _get_simulation_clock(
        rt_first, SimpleNamespace(header=SimpleNamespace(play_duration_seconds=100))
    )
    assert (play1, delta1, paused1) == (100, None, False)


# ---------------------------------------------------------------------------
# 5. mcp_server.py: strict parsing, ambiguity errors, stdio resilience, parity
# ---------------------------------------------------------------------------


class _FakeHTTPResponse:
    def __init__(self, body: Any) -> None:
        self._bytes = (
            body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
        )

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


def test_mcp_strict_bool_int_and_finite_float_parsing() -> None:
    assert mcp_server._parse_bool("false") is False
    assert mcp_server._parse_bool("0") is False
    assert mcp_server._parse_bool("no") is False
    assert mcp_server._parse_bool("true") is True
    assert mcp_server._parse_bool("1") is True
    with pytest.raises(ValueError):
        mcp_server._parse_bool("maybe")

    assert mcp_server._parse_int(7) == 7
    assert mcp_server._parse_int("42") == 42
    with pytest.raises(ValueError):
        mcp_server._parse_int(True)
    with pytest.raises(ValueError):
        mcp_server._parse_int(False)

    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    # simulate_route rejects NaN/Inf and bool wagon_count
    text_nan, err_nan = mcp_server.execute_tool(
        "simulate_route",
        {"station_ids": ["A", "B"], "load_cycle_sec": float("nan")},
        client,
    )
    assert err_nan is True
    assert "finite" in text_nan.lower() or "load_cycle_sec" in text_nan

    text_bool_w, err_bool_w = mcp_server.execute_tool(
        "simulate_route",
        {"station_ids": ["A", "B"], "wagon_count": True},
        client,
    )
    assert err_bool_w is True

    # preview_patch rejects bool source_snapshot_id and parses allow_docked_override="false" -> False
    text_bool_s, err_bool_s = mcp_server.execute_tool(
        "preview_patch",
        {"source_snapshot_id": True, "operations": [{"op": "rename_train"}]},
        client,
    )
    assert err_bool_s is True

    captured_bodies: list[dict[str, Any]] = []

    def fake_urlopen(req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
        if req.data:
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
        return _FakeHTTPResponse({"can_export": True, "diffs": []})

    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=fake_urlopen):
        _, is_err = mcp_server.execute_tool(
            "preview_patch",
            {
                "source_snapshot_id": 2,
                "operations": [{"op": "rename_train", "train_id": "tr-1", "new_name": "X"}],
                "allow_docked_override": "false",
            },
            client,
        )
    assert is_err is False
    assert captured_bodies[0]["allow_docked_override"] is False

    # _build_factory_override_body: clear_linked_plan="false" must NOT set clear_linked_plan
    body = mcp_server._build_factory_override_body(
        {"is_legacy": "false", "clear_linked_plan": "false", "linked_plan_id": "plan-1"}
    )
    assert body == {"is_legacy": False, "linked_plan_id": "plan-1"}


def test_mcp_duplicate_exact_names_raise_value_error_listing_candidates() -> None:
    # Duplicate factory exact names
    with pytest.raises(ValueError, match="fac-1.*fac-2"):
        mcp_server._resolve_factory_id_from_list(
            [
                {"factory_id": "fac-1", "name": "Power Plant"},
                {"factory_id": "fac-2", "name": "power plant"},
            ],
            "Power Plant",
        )

    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    # Duplicate station exact names
    with patch.object(
        client,
        "request_json",
        return_value={
            "stations": [
                {"station_id": "st-1", "name": "Plastic Out"},
                {"station_id": "st-2", "name": "Plastic Out"},
            ]
        },
    ):
        with pytest.raises(ValueError, match="st-1.*st-2"):
            mcp_server._resolve_station_id(client, "Plastic Out")

    # Duplicate train exact names
    with patch.object(
        client,
        "request_json",
        return_value={
            "trains": [
                {"train_id": "tr-1", "name": "Iron Express"},
                {"train_id": "tr-2", "name": "Iron Express"},
            ]
        },
    ):
        with pytest.raises(ValueError, match="tr-1.*tr-2"):
            mcp_server._resolve_train_id(client, "Iron Express")


def test_mcp_upload_plan_binary_error_and_stdio_resilience(tmp_path: Path) -> None:
    bad_file = tmp_path / "binary.json"
    bad_file.write_bytes(b"\xff\xfe\x80\x81invalid-utf8")
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    text, is_err = mcp_server.execute_tool(
        "upload_plan",
        {"plan_json_path": str(bad_file)},
        client,
    )
    assert is_err is True
    assert "Failed to read plan file" in text

    # run_stdio_server catches unexpected exceptions and returns -32603 without crashing
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "boom"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n"
    )
    stdout = io.StringIO()
    orig_handle = mcp_server.handle_jsonrpc_message

    def flaky_handle(msg: dict[str, Any], api: Any) -> dict[str, Any] | None:
        if msg.get("method") == "boom":
            raise RuntimeError("simulated unexpected crash")
        return orig_handle(msg, api)

    with patch.object(mcp_server, "handle_jsonrpc_message", side_effect=flaky_handle):
        mcp_server.run_stdio_server(stdin=stdin, stdout=stdout, client=client)

    lines = [json.loads(ln) for ln in stdout.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 2
    assert lines[0]["id"] == 1
    assert lines[0]["error"]["code"] == -32603
    assert "simulated unexpected crash" in lines[0]["error"]["message"]
    assert lines[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_mcp_balance_exact_match_before_substring_and_optimize_train_name() -> None:
    calls: list[tuple[str, str, Any]] = []
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    def fake_request_json(
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
    ) -> Any:
        calls.append((method, path, params))
        if path == "/api/balance":
            return {
                "snapshot_id": 1,
                "items": [
                    {"item_class": "Desc_Wire_C", "display_name": "Wire", "net_live": -20.0},
                    {"item_class": "Desc_HighSpeedWire_C", "display_name": "Quickwire", "net_live": 50.0},
                ],
            }
        if path == "/api/balance/Desc_Wire_C/locations":
            return {"item_class": "Desc_Wire_C", "locations": [{"entity_name": "Wire Works"}]}
        if path == "/api/trains":
            return {"trains": [{"train_id": "BP_Train_C_42", "name": "Rubber Express"}]}
        if path == "/api/trains/BP_Train_C_42/optimize-loop":
            return {"train_id": "BP_Train_C_42", "feasible": True}
        raise AssertionError(f"Unexpected call: {method} {path}")

    with patch.object(client, "request_json", side_effect=fake_request_json):
        # Exact display_name "Wire" must NOT collide with substring "Quickwire" and MUST fetch /locations
        bal_text, bal_err = mcp_server.execute_tool(
            "get_item_balance",
            {"item_query": "Wire", "plan_only": True},
            client,
        )
        assert bal_err is False
        bal_data = json.loads(bal_text)
        assert len(bal_data["items"]) == 1
        assert bal_data["items"][0]["item_class"] == "Desc_Wire_C"
        assert "locations" in bal_data
        assert ("GET", "/api/balance/Desc_Wire_C/locations", {"hide_legacy": True, "plan_only": True}) in calls

        # optimize_train_loop resolves train display name via _resolve_train_id
        opt_text, opt_err = mcp_server.execute_tool(
            "optimize_train_loop",
            {"train_id": "Rubber Express"},
            client,
        )
        assert opt_err is False
        assert json.loads(opt_text)["train_id"] == "BP_Train_C_42"
        assert any(p == "/api/trains/BP_Train_C_42/optimize-loop" for _, p, _ in calls)
