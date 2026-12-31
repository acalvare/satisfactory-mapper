"""Tests for cleaner factory auto-naming, factory-as-parent station grouping,
structured station metadata, and SQLite station overrides.

Runs against the real read-only local fixture `data/test-saves/latest.sav` and
never touches `/mnt/unraid/satisfactory/` or `/mnt/c/`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.analysis.factories import (
    FactoryAnalysisResult,
    analyze_factories,
    build_concise_station_label,
    compute_direction_mismatch,
    compute_physical_direction,
    normalize_station_base_name,
)
from app.analysis.rail_graph import RailGraph, build_rail_graph
from app.analysis.trains import TrainAnalysisResult, analyze_trains
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.main import app
from app.parser.save_model import SaveWorld
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    FactoryDetail,
    FactoryListResponse,
    StationBayChip,
    StationListResponse,
    StationOverrideResponse,
    TrainDetail,
    WorldMapResponse,
)


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@pytest.fixture(scope="module")
def latest_world(latest_sav_path: Path, tmp_path_factory: pytest.TempPathFactory) -> SaveWorld:
    cache_dir = tmp_path_factory.mktemp("station_grouping_cache")
    return SaveWorld.from_file(latest_sav_path, cache_dir=cache_dir)


@pytest.fixture(scope="module")
def rail_graph(latest_world: SaveWorld) -> RailGraph:
    return build_rail_graph(latest_world, snapshot_id=1)


@pytest.fixture(scope="module")
def factory_analysis(latest_world: SaveWorld, catalog: GameCatalog) -> FactoryAnalysisResult:
    return analyze_factories(latest_world, catalog, hide_legacy=False, station_overrides={})


@pytest.fixture(scope="module")
def train_analysis(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    rail_graph: RailGraph,
    factory_analysis: FactoryAnalysisResult,
) -> TrainAnalysisResult:
    return analyze_trains(
        latest_world,
        catalog,
        rail_graph,
        factories_result=factory_analysis,
        snapshot_id=1,
    )


# ---------------------------------------------------------------------------
# 1. Pure Helpers: Station Naming, Direction, Mismatch, Concise Labels
# ---------------------------------------------------------------------------


def test_normalize_station_base_name_strips_arrows_parens_and_role_suffixes() -> None:
    assert normalize_station_base_name("-> HSC (->Cable, ->Cable)") == "HSC"
    assert normalize_station_base_name("-> HSC (X, CB)") == "HSC"
    assert normalize_station_base_name("<- HSC (X, <- HSC)") == "HSC"
    assert normalize_station_base_name("-> Stator In (Cat/Cat)") == "Stator"
    assert normalize_station_base_name("Steel Export (<-Steel, <-Steel)") == "Steel"
    assert normalize_station_base_name("Computer Input (->Plastic, ->Plastic)") == "Computer"
    assert normalize_station_base_name("<- Alum Exports (<-AC, <-AS)") == "Alum"


def test_physical_direction_mismatch_and_concise_label_helpers() -> None:
    bays_in = [
        StationBayChip(bay_index=1, kind="freight", mode="unload", item_class="Desc_Cable_C", item_name="Cable"),
        StationBayChip(bay_index=2, kind="freight", mode="unload", item_class="Desc_Cable_C", item_name="Cable"),
    ]
    assert compute_physical_direction(bays_in) == "import"
    assert compute_direction_mismatch("-> HSC (->Cable, ->Cable)", "import") is False
    assert compute_direction_mismatch("<- Wrong Export Hint", "import") is True
    assert build_concise_station_label(bays_in, "import") == "IN: Cable x2"

    bays_out = [
        StationBayChip(bay_index=1, kind="empty", mode="empty"),
        StationBayChip(
            bay_index=2,
            kind="freight",
            mode="load",
            item_class="Desc_HighSpeedConnector_C",
            item_name="High-Speed Connector",
        ),
    ]
    assert compute_physical_direction(bays_out) == "export"
    assert compute_direction_mismatch("-> Wrong Import Hint", "export") is True
    assert compute_direction_mismatch("<- HSC (X, <- HSC)", "export") is False
    assert build_concise_station_label(bays_out, "export") == "OUT: High-Speed Connector"

    bays_mixed = [
        StationBayChip(bay_index=1, kind="freight", mode="unload", item_class="Desc_Rubber_C", item_name="Rubber"),
        StationBayChip(bay_index=2, kind="freight", mode="load", item_class="Desc_Plastic_C", item_name="Plastic"),
    ]
    assert compute_physical_direction(bays_mixed) == "mixed"
    assert compute_direction_mismatch("-> Mixed Hint", "mixed") is False
    assert build_concise_station_label(bays_mixed, "mixed") == "MIXED: Rubber, Plastic"

    bays_in_empty = [
        StationBayChip(bay_index=1, kind="freight", mode="unload"),
    ]
    assert compute_physical_direction(bays_in_empty) == "import"
    assert build_concise_station_label(bays_in_empty, "import") == "IN: Empty"

    assert compute_physical_direction([]) == "empty"
    assert build_concise_station_label([], "empty") == "Empty"


# ---------------------------------------------------------------------------
# 2. SQLite Station Overrides Repository
# ---------------------------------------------------------------------------


def test_sqlite_station_overrides_crud_and_explicit_detach(tmp_path: Path) -> None:
    db = Database(tmp_path / "station_ov.db")
    assert db.list_station_overrides() == {}

    # Explicit attach
    rec1 = db.upsert_station_override("Build_TrainStation_C_1", "fac-hsc", notes="Pin to HSC")
    assert rec1["station_id"] == "Build_TrainStation_C_1"
    assert rec1["factory_id"] == "fac-hsc"
    assert rec1["notes"] == "Pin to HSC"
    assert rec1["updated_at"]

    # Explicit detach (factory_id=None must persist as None, not keep previous factory_id)
    rec2 = db.upsert_station_override("Build_TrainStation_C_1", None, notes="Standalone hub")
    assert rec2["factory_id"] is None
    assert rec2["notes"] == "Standalone hub"

    listed = db.list_station_overrides()
    assert "Build_TrainStation_C_1" in listed
    assert listed["Build_TrainStation_C_1"]["factory_id"] is None

    # Delete restores auto-assignment
    assert db.delete_station_override("Build_TrainStation_C_1") is True
    assert db.delete_station_override("Build_TrainStation_C_1") is False
    assert db.list_station_overrides() == {}


# ---------------------------------------------------------------------------
# 3. Real latest.sav: Cleaner Factory Auto-Naming & HSC Station Grouping
# ---------------------------------------------------------------------------


def test_real_save_cleaner_factory_auto_names(factory_analysis: FactoryAnalysisResult) -> None:
    names = [f.name for f in factory_analysis.factories]
    assert len(names) == len(set(names)), "Disambiguated factory auto-names must be unique"

    # Must not inherit noisy raw station strings
    noisy_fragments = ("Cat/Cat", "Alum Exports", "->", "<-", "Rubber/Plastic/Plastic", "Quickwire/Quickwire")
    for fname in names:
        for frag in noisy_fragments:
            assert frag not in fname, f"Factory auto-name {fname!r} contains noisy fragment {frag!r}"

    # Expected clean catalog names
    assert any(n.startswith("Heavy Modular Frame") for n in names)
    assert "High-Speed Connector" in names
    assert "Automated Wiring" in names
    assert "Rubber & Plastic" in names
    assert "Caterium Ingot" in names


def test_real_save_hsc_stations_group_under_parent_factory(
    factory_analysis: FactoryAnalysisResult,
    train_analysis: TrainAnalysisResult,
) -> None:
    hsc_factory = next(
        (f for f in factory_analysis.factories if f.name == "High-Speed Connector"),
        None,
    )
    assert hsc_factory is not None
    assert hsc_factory.station_count == 4
    assert len(hsc_factory.attached_station_ids) == 4
    assert len(hsc_factory.attached_stations) == 4

    hsc_raw_names = {s.raw_name for s in hsc_factory.attached_stations}
    assert hsc_raw_names == {
        "<- HSC (X, <- HSC)",
        "-> HSC (->QW, ->QW)",
        "-> HSC (->Cable, ->Cable)",
        "-> HSC (X, CB)",
    }

    # Check structured terminal details on each HSC station
    by_raw = {s.raw_name: s for s in hsc_factory.attached_stations}
    assert by_raw["<- HSC (X, <- HSC)"].physical_direction == "export"
    assert by_raw["<- HSC (X, <- HSC)"].concise_label == "OUT: High-Speed Connector"
    assert by_raw["-> HSC (->Cable, ->Cable)"].physical_direction == "import"
    assert by_raw["-> HSC (->Cable, ->Cable)"].concise_label == "IN: Cable x2"
    assert by_raw["-> HSC (X, CB)"].physical_direction == "import"
    assert by_raw["-> HSC (X, CB)"].concise_label == "IN: Circuit Board"
    assert by_raw["-> HSC (->QW, ->QW)"].physical_direction == "import"
    assert by_raw["-> HSC (->QW, ->QW)"].concise_label == "IN: Quickwire x2"

    # TrainAnalysisResult stations agree on parent_factory_id & parent_factory_name
    hsc_train_stations = [s for s in train_analysis.stations if s.raw_name in hsc_raw_names]
    assert len(hsc_train_stations) == 4
    for st in hsc_train_stations:
        assert st.parent_factory_id == hsc_factory.factory_id
        assert st.parent_factory_name == "High-Speed Connector"
        assert st.station_id in hsc_factory.attached_station_ids
        assert factory_analysis.station_to_factory[st.actor_id] == hsc_factory.factory_id
        assert factory_analysis.station_to_factory[st.identifier_path] == hsc_factory.factory_id
        assert factory_analysis.station_to_factory[st.station_id] == hsc_factory.factory_id


def test_real_save_all_78_stations_have_structured_metadata(
    train_analysis: TrainAnalysisResult,
) -> None:
    assert len(train_analysis.stations) == 78

    linked_count = 0
    for st in train_analysis.stations:
        assert st.raw_name == st.name and len(st.raw_name) > 0
        assert len(st.concise_label) > 0
        assert st.physical_direction in ("import", "export", "mixed", "empty")
        assert isinstance(st.direction_mismatch, bool)
        assert len(st.bay_strip) == len(st.platforms)
        for chip, plat in zip(st.bay_strip, st.platforms):
            assert chip.bay_index == plat.bay_index
            assert chip.kind == plat.platform_kind
            assert chip.is_reversed == plat.is_orientation_reversed
            assert 0.0 <= chip.fill_pct <= 100.0
        assert [vt.train_id for vt in st.visiting_trains] == st.serving_train_ids
        assert [vt.train_name for vt in st.visiting_trains] == st.serving_train_names
        if st.parent_factory_id is not None:
            assert st.parent_factory_name is not None
            linked_count += 1

    # Nearly all stations in latest.sav belong to a parent factory (Novosibirsk is standalone >350m)
    assert linked_count >= 75

    # Verify TimetableStopDetail also carries structured station fields
    checked_stops = 0
    for tr in train_analysis.trains:
        for stop in tr.stops:
            assert stop.raw_name == stop.station_name
            assert len(stop.concise_label) > 0
            assert stop.physical_direction in ("import", "export", "mixed", "empty")
            checked_stops += 1
    assert checked_stops >= 80


def test_factory_custom_name_override_is_respected(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    factory_analysis: FactoryAnalysisResult,
) -> None:
    hsc = next(f for f in factory_analysis.factories if f.name == "High-Speed Connector")
    res = analyze_factories(
        latest_world,
        catalog,
        overrides={hsc.factory_id: {"custom_name": "North HSC Superhub"}},
        station_overrides={},
    )
    updated = res.get_factory(hsc.factory_id)
    assert updated is not None
    assert updated.name == "North HSC Superhub"
    assert updated.custom_name == "North HSC Superhub"


# ---------------------------------------------------------------------------
# 4. End-to-End API Integration: PATCH /api/stations/{id}/override + /api/world/map
# ---------------------------------------------------------------------------


def test_station_override_api_attach_detach_and_auth(
    latest_sav_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAPPER_API_KEY", "station-test-key")
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=tmp_path / "data",
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key="station-test-key",
    )
    runtime = AppRuntime(settings=settings)
    runtime.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(runtime)

    client = TestClient(app)
    try:
        # 1. Inspect initial stations, factories, and world map
        r_stations = client.get("/api/stations")
        assert r_stations.status_code == 200
        stations_resp = StationListResponse.model_validate(r_stations.json())
        assert len(stations_resp.stations) == 78

        hsc_st = next(s for s in stations_resp.stations if s.raw_name == "-> HSC (X, CB)")
        orig_parent_id = hsc_st.parent_factory_id
        assert orig_parent_id is not None
        assert hsc_st.parent_factory_name == "High-Speed Connector"
        assert hsc_st.station_override_active is False

        r_facs = client.get("/api/factories?hide_legacy=false")
        assert r_facs.status_code == 200
        facs_resp = FactoryListResponse.model_validate(r_facs.json())
        alt_factory = next(
            f for f in facs_resp.factories if f.factory_id != orig_parent_id and not f.is_legacy
        )

        # Verify /api/world/map includes structured station metadata and factory station counts
        r_map = client.get("/api/world/map?hide_legacy=false")
        assert r_map.status_code == 200
        wmap = WorldMapResponse.model_validate(r_map.json())
        map_hsc_st = next(s for s in wmap.stations if s.station_id == hsc_st.station_id)
        assert map_hsc_st.raw_name == "-> HSC (X, CB)"
        assert map_hsc_st.concise_label == "IN: Circuit Board"
        assert map_hsc_st.physical_direction == "import"
        assert map_hsc_st.parent_factory_id == orig_parent_id
        assert map_hsc_st.parent_factory_name == "High-Speed Connector"
        map_hsc_fac = next(f for f in wmap.factories if f.factory_id == orig_parent_id)
        assert map_hsc_fac.station_count == 4
        assert hsc_st.station_id in map_hsc_fac.attached_station_ids

        # 2. PATCH without API key must be rejected (401)
        r_unauth = client.patch(
            f"/api/stations/{hsc_st.station_id}/override",
            json={"factory_id": alt_factory.factory_id, "notes": "Unauthorized attempt"},
        )
        assert r_unauth.status_code == 401

        # 3. PATCH attach to a different factory with API key
        headers = {"X-API-Key": "station-test-key"}
        r_attach = client.patch(
            f"/api/stations/{hsc_st.station_id}/override",
            headers=headers,
            json={"factory_id": alt_factory.factory_id, "notes": "Reassigned in test"},
        )
        assert r_attach.status_code == 200, r_attach.text
        ov_attach = StationOverrideResponse.model_validate(r_attach.json())
        assert ov_attach.station_id == hsc_st.station_id
        assert ov_attach.factory_id == alt_factory.factory_id
        assert ov_attach.notes == "Reassigned in test"

        # Verify cache invalidated and /api/stations + /api/factories + /api/trains reflect reassignment
        st_after_attach = next(
            s
            for s in StationListResponse.model_validate(client.get("/api/stations").json()).stations
            if s.station_id == hsc_st.station_id
        )
        assert st_after_attach.parent_factory_id == alt_factory.factory_id
        assert st_after_attach.parent_factory_name == alt_factory.name
        assert st_after_attach.station_override_active is True

        orig_detail = FactoryDetail.model_validate(
            client.get(f"/api/factories/{orig_parent_id}").json()
        )
        assert orig_detail.station_count == 3
        assert hsc_st.station_id not in orig_detail.attached_station_ids

        alt_detail = FactoryDetail.model_validate(
            client.get(f"/api/factories/{alt_factory.factory_id}").json()
        )
        assert hsc_st.station_id in alt_detail.attached_station_ids
        attached_term = next(
            s for s in alt_detail.attached_stations if s.station_id == hsc_st.station_id
        )
        assert attached_term.station_override_active is True

        # Verify visiting train stop reflects the updated parent_factory_id too
        if st_after_attach.visiting_trains:
            vt_id = st_after_attach.visiting_trains[0].train_id
            tr_det = TrainDetail.model_validate(client.get(f"/api/trains/{vt_id}").json())
            matching_stop = next(s for s in tr_det.stops if s.station_id == hsc_st.station_id)
            assert matching_stop.parent_factory_id == alt_factory.factory_id
            assert matching_stop.station_override_active is True

        # 4. PATCH explicit detach (factory_id=None)
        r_detach = client.patch(
            f"/api/stations/{hsc_st.station_id}/override",
            headers=headers,
            json={"factory_id": None, "notes": "Detached standalone station"},
        )
        assert r_detach.status_code == 200, r_detach.text
        ov_detach = StationOverrideResponse.model_validate(r_detach.json())
        assert ov_detach.factory_id is None
        assert ov_detach.notes == "Detached standalone station"

        # Verify SQLite persisted explicit detach and station is unassigned everywhere
        db_row = runtime.db.get_station_override(hsc_st.station_id)
        assert db_row is not None
        assert db_row["factory_id"] is None

        st_after_detach = next(
            s
            for s in StationListResponse.model_validate(client.get("/api/stations").json()).stations
            if s.station_id == hsc_st.station_id
        )
        assert st_after_detach.parent_factory_id is None
        assert st_after_detach.parent_factory_name is None
        assert st_after_detach.station_override_active is True

        map_after_detach = WorldMapResponse.model_validate(
            client.get("/api/world/map?hide_legacy=false").json()
        )
        map_st_detached = next(
            s for s in map_after_detach.stations if s.station_id == hsc_st.station_id
        )
        assert map_st_detached.parent_factory_id is None
        assert map_st_detached.station_override_active is True
    finally:
        client.close()
        reset_runtime()
        monkeypatch.delenv("MAPPER_API_KEY", raising=False)
        reset_settings_cache()
