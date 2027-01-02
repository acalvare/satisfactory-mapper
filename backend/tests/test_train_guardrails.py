"""Tests for MCP train guardrails, route simulator, bay balance, stall gate, and polyline trimming.

Validates against real `data/test-saves/latest.sav` plus targeted unit tests:
- Item #1: `route_metrics` and full vehicle-slot `consist_alignment_warnings` in `preview_patches`
- Item #2: Fleet-wide `item_throughput_impacts` in `preview_patches`
- Item #3: `MAINLINE_OBSTRUCTION_RISK` on `set_self_driving: false` (shared block vs isolated siding)
- Item #4: Pre-build route simulator (`simulate_route` + `POST /api/rail/simulate-route`)
- Item #5: `play_duration_sec` / `delta_play_sec` / `simulation_paused` + 180s `stalled_inferred` gate
- Item #6: `include_polylines=false` on `GET /api/trains/{train_id}` and `POST /api/trains/{train_id}/optimize-loop`
- Item #9: Per-bay `belt_count`, `connected_belt_cap_per_min`, and sibling `imbalance_warning`
- Item #10: Deterministic `StationDetail.region_label`
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.factories import FactoryAnalysisResult, analyze_factories
from app.analysis.rail_graph import RailGraph, build_rail_graph
from app.analysis.trains import (
    FLUID_CAR_CAPACITY_M3,
    STALLED_INFERRED_MIN_DT_SEC,
    TrainAnalysisResult,
    _annotate_sibling_bay_imbalances,
    _compute_car_capacities_and_shortfalls,
    analyze_trains,
    simulate_route,
)
from app.api.routes_trains import router as trains_router
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.parser.domain_extract import InventoryItemData, TrainVehicleData
from app.parser.patcher import preview_patches
from app.parser.save_model import SaveWorld
from app.schemas import (
    DockingRuleSetSchema,
    InventoryEntry,
    PatchOpCloneTimetable,
    PatchOpSetSelfDriving,
    PatchOpSetTimetable,
    PatchPreviewRequest,
    PlatformBayDetail,
    SimulateRouteRequest,
    StationBayChip,
    StationDetail,
    TimetableStopDetail,
    Vec3M,
)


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
def latest_factories(
    latest_world: SaveWorld,
    catalog: GameCatalog,
) -> FactoryAnalysisResult:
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


# ---------------------------------------------------------------------------
# Item #1: route_metrics + full vehicle-slot consist_alignment_warnings
# ---------------------------------------------------------------------------


def test_preview_patch_route_metrics_and_consist_alignment_on_clone(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
    latest_factories: FactoryAnalysisResult,
) -> None:
    frames1 = next(t for t in latest_train_analysis.trains if "Frames1" in t.name)
    copper3 = next(
        t for t in latest_train_analysis.trains if t.name == "Copper/Copper/Copper"
    )
    assert frames1.wagon_count == 4
    assert copper3.wagon_count == 3
    assert copper3.consist == "L-W-W-W-L"

    # Cloning 4-car Frames1 timetable (Stator in Bay 4) onto 3-car L-W-W-W-L train
    req = PatchPreviewRequest(
        source_snapshot_id=1,
        operations=[
            PatchOpCloneTimetable(
                source_train_id=frames1.train_id,
                target_train_id=copper3.train_id,
            )
        ],
    )
    preview = preview_patches(
        latest_world,
        catalog,
        req,
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
        factories_result=latest_factories,
    )

    assert len(preview.route_metrics) == 1
    rm = preview.route_metrics[0]
    assert rm.train_id == copper3.train_id
    assert rm.before_distance_m > 10_000.0
    assert rm.after_distance_m > 20_000.0
    assert rm.before_est_loop_min > 5.0
    assert rm.after_est_loop_min > 15.0
    assert rm.unreachable_legs == []

    # Must catch Bay 4 Stator mismatch because slot 4 is occupied by a rear locomotive!
    assert len(preview.consist_alignment_warnings) >= 1
    bay4_warns = [w for w in preview.consist_alignment_warnings if w.bay_index == 4]
    assert len(bay4_warns) >= 1
    assert any(
        w.item_class == "Desc_Stator_C" and "locomotive" in w.message.lower()
        for w in bay4_warns
    )
    assert any("Bay 4" in msg for msg in preview.warnings)

    # Cloning onto a 4-car train (Frames 2: L-W-W-W-W-L) must emit zero consist alignment warnings
    frames2 = next(t for t in latest_train_analysis.trains if "Frames 2" in t.name)
    assert frames2.wagon_count == 4
    preview_ok = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[
                PatchOpCloneTimetable(
                    source_train_id=frames1.train_id,
                    target_train_id=frames2.train_id,
                )
            ],
        ),
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
        factories_result=latest_factories,
    )
    assert len(preview_ok.route_metrics) == 1
    assert preview_ok.consist_alignment_warnings == []


# ---------------------------------------------------------------------------
# Item #2: Fleet-wide item_throughput_impacts in preview_patches
# ---------------------------------------------------------------------------


def test_preview_patch_item_throughput_shortfall_on_dropping_steel_pipe_stops(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
    latest_factories: FactoryAnalysisResult,
) -> None:
    frames1 = next(t for t in latest_train_analysis.trains if "Frames1" in t.name)
    # Trim Frames1 to only RIP + Stator + Motor + Automated Wiring + CO (dropping Steel Pipe & Steel Beam)
    trimmed_stops = [
        s.model_copy(update={"stop_index": idx})
        for idx, s in enumerate(
            s
            for s in frames1.stops
            if s.stop_index in (2, 6, 8, 9, 10)
        )
    ]
    assert len(trimmed_stops) == 5

    preview = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[
                PatchOpSetTimetable(
                    train_id=frames1.train_id,
                    stops=trimmed_stops,
                )
            ],
        ),
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
        factories_result=latest_factories,
    )

    # Route metrics populated with shorter after distance
    assert len(preview.route_metrics) == 1
    assert preview.route_metrics[0].after_distance_m < preview.route_metrics[0].before_distance_m

    # Steel Pipe fleet capacity drops from ~970/min (Frames1 + Steel Products 1 & 2) to ~682.7/min
    # vs 710.0/min consumer demand (Stator 360 + Rotor 190 + HMF 160) -> shortfall!
    sp_impacts = [
        imp for imp in preview.item_throughput_impacts if imp.item_class == "Desc_SteelPipe_C"
    ]
    assert len(sp_impacts) == 1
    sp = sp_impacts[0]
    assert sp.before_capacity_per_min > 900.0
    assert 650.0 < sp.after_capacity_per_min < 705.0
    assert sp.required_per_min == pytest.approx(710.0, abs=1.0)
    assert sp.is_shortfall is True
    assert sp.margin_pct is not None and sp.margin_pct < 0.0
    assert sp.warning is not None and "Steel Pipe" in sp.warning
    assert any("Steel Pipe" in w for w in preview.warnings)
    assert len(sp.serving_train_names) == 2


# ---------------------------------------------------------------------------
# Item #3: MAINLINE_OBSTRUCTION_RISK on set_self_driving: false
# ---------------------------------------------------------------------------


def test_preview_patch_mainline_obstruction_risk_shared_vs_isolated(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    obsolete = next(t for t in latest_train_analysis.trains if t.name == "Obsolete")
    # Obsolete sits on the shared west-coast mainline block traversed by many active trains
    preview_shared = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[
                PatchOpSetSelfDriving(train_id=obsolete.train_id, enabled=False),
            ],
        ),
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
    )
    assert len(preview_shared.mainline_obstruction_warnings) == 1
    warn = preview_shared.mainline_obstruction_warnings[0]
    assert warn.code == "MAINLINE_OBSTRUCTION_RISK"
    assert warn.train_id == obsolete.train_id
    assert len(warn.blocked_train_ids) >= 5
    assert len(warn.blocked_train_names) == len(warn.blocked_train_ids)
    assert "MAINLINE_OBSTRUCTION_RISK" in warn.message
    assert any("MAINLINE_OBSTRUCTION_RISK" in w for w in preview_shared.warnings)

    # Train on an isolated track / siding (no other active train traverses its signal block)
    isolated = next(
        t for t in latest_train_analysis.trains if t.name == "Quartz Crystal (QC)"
    )
    preview_isolated = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[
                PatchOpSetSelfDriving(train_id=isolated.train_id, enabled=False),
            ],
        ),
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
    )
    assert preview_isolated.mainline_obstruction_warnings == []

    # Enabling self-driving never triggers mainline obstruction risk
    preview_enable = preview_patches(
        latest_world,
        catalog,
        PatchPreviewRequest(
            source_snapshot_id=1,
            operations=[
                PatchOpSetSelfDriving(train_id=obsolete.train_id, enabled=True),
            ],
        ),
        rail_graph=latest_rail_graph,
        trains_analysis=latest_train_analysis,
    )
    assert preview_enable.mainline_obstruction_warnings == []


# ---------------------------------------------------------------------------
# Item #4: Pre-build route simulator (simulate_route + POST /api/rail/simulate-route)
# ---------------------------------------------------------------------------


def test_simulate_route_optimal_order_and_throughput_table(
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    frames1 = next(t for t in latest_train_analysis.trains if "Frames1" in t.name)
    # Mix station_id, identifier_path, and exact station name on 4 stops
    sample_stops = [frames1.stops[0], frames1.stops[7], frames1.stops[3], frames1.stops[4]]
    station_inputs = [
        sample_stops[0].station_id,
        sample_stops[1].station_identifier_path,
        sample_stops[2].station_name,
        sample_stops[3].station_id,
    ]

    resp_opt = simulate_route(
        latest_rail_graph,
        latest_train_analysis,
        SimulateRouteRequest(
            station_ids=station_inputs,
            wagon_count=4,
            optimize_order=True,
        ),
    )
    assert resp_opt.optimized is True
    assert resp_opt.wagon_count == 4
    assert len(resp_opt.ordered_station_ids) == 4
    assert len(resp_opt.ordered_station_names) == 4
    assert len(resp_opt.legs) == 4
    assert all(leg.reachable and (leg.distance_m or 0.0) > 0.0 for leg in resp_opt.legs)
    assert resp_opt.unreachable_legs == []
    assert resp_opt.total_distance_m > 0.0
    assert resp_opt.est_loop_min > 0.0
    assert resp_opt.original_distance_m is not None
    assert resp_opt.total_distance_m <= resp_opt.original_distance_m + 1e-2

    # Throughput table must cover stack sizes 50, 100, 200, 500, and fluid (50000 / 1600 m3)
    stack_sizes = [row.stack_size for row in resp_opt.throughput_by_stack_size]
    assert stack_sizes == [50, 100, 200, 500, 50000]
    tp_by_ss = {row.stack_size: row for row in resp_opt.throughput_by_stack_size}
    assert tp_by_ss[200].unit == "items/min"
    assert tp_by_ss[200].per_car_per_min == pytest.approx(
        (32 * 200) / resp_opt.est_loop_min, rel=1e-2
    )
    assert tp_by_ss[200].fleet_per_min == pytest.approx(
        (4 * 32 * 200) / resp_opt.est_loop_min, rel=1e-2
    )
    assert tp_by_ss[50000].unit == "m3/min"
    assert tp_by_ss[50000].per_car_per_min == pytest.approx(
        FLUID_CAR_CAPACITY_M3 / resp_opt.est_loop_min, rel=1e-2
    )

    # Without optimize_order, original order is preserved
    resp_unopt = simulate_route(
        latest_rail_graph,
        latest_train_analysis,
        SimulateRouteRequest(
            station_ids=station_inputs,
            wagon_count=4,
            optimize_order=False,
        ),
    )
    assert resp_unopt.optimized is False
    assert resp_unopt.ordered_station_ids == [s.station_id for s in sample_stops]
    assert resp_unopt.distance_saved_m == 0.0

    # Unknown station raises ValueError
    with pytest.raises(ValueError, match="Unknown station"):
        simulate_route(
            latest_rail_graph,
            latest_train_analysis,
            SimulateRouteRequest(
                station_ids=[sample_stops[0].station_id, "NonExistentStationXYZ"],
                wagon_count=2,
            ),
        )


# ---------------------------------------------------------------------------
# Item #5: 180s stalled_inferred gate
# ---------------------------------------------------------------------------


def test_stalled_inferred_180s_gate_blocks_paused_and_short_deltas(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    assert STALLED_INFERRED_MIN_DT_SEC == 180.0
    cur_play = int(latest_world.header.play_duration_seconds)

    def make_prev_snap(delta_sec: int) -> dict:
        return {
            "play_duration_sec": cur_play - delta_sec,
            "trains": {
                tr.train_id: {
                    "pos_m": [tr.pos_m.x, tr.pos_m.y, tr.pos_m.z],
                    "velocity": 0.0,
                    "current_stop_index": tr.current_stop_index,
                    "is_docked": tr.is_docked,
                }
                for tr in latest_train_analysis.trains
            },
            "platforms": {},
        }

    # Paused server: delta_play_sec == 0 -> NEVER stalled_inferred
    res_paused = analyze_trains(
        latest_world,
        catalog,
        latest_rail_graph,
        prev_train_snapshot=make_prev_snap(0),
        snapshot_id=2,
    )
    assert all(not tr.stalled_inferred for tr in res_paused.trains)
    assert all(tr.simulation_paused is True for tr in res_paused.trains)
    assert all(tr.delta_play_sec == 0 for tr in res_paused.trains)
    assert not any(d.code == "STALLED" for d in res_paused.diagnostics)

    # Short interval: delta_play_sec == 120 (< 180) -> NEVER stalled_inferred
    res_short = analyze_trains(
        latest_world,
        catalog,
        latest_rail_graph,
        prev_train_snapshot=make_prev_snap(120),
        snapshot_id=3,
    )
    assert all(not tr.stalled_inferred for tr in res_short.trains)
    assert all(tr.simulation_paused is False for tr in res_short.trains)
    assert not any(d.code == "STALLED" for d in res_short.diagnostics)

    # Threshold reached: delta_play_sec == 180 with zero movement -> triggers on stationary
    # non-docked self-driving trains, and stays False on docked trains
    res_180 = analyze_trains(
        latest_world,
        catalog,
        latest_rail_graph,
        prev_train_snapshot=make_prev_snap(180),
        snapshot_id=4,
    )
    stalled_trains = [tr for tr in res_180.trains if tr.stalled_inferred]
    assert len(stalled_trains) >= 1
    assert all(tr.self_driving_enabled and not tr.is_docked for tr in stalled_trains)
    assert all(not tr.stalled_inferred for tr in res_180.trains if tr.is_docked)


# ---------------------------------------------------------------------------
# Item #9 (bay balance) & Item #10 (StationDetail.region_label)
# ---------------------------------------------------------------------------


def test_station_region_labels_and_bay_belt_stats_on_real_save(
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    assert len(latest_train_analysis.stations) == 78
    for st in latest_train_analysis.stations:
        assert st.region_label is not None and len(st.region_label) > 3
        assert "(" in st.region_label and ")" in st.region_label

    freight_bays = [
        p
        for st in latest_train_analysis.stations
        for p in st.platforms
        if p.platform_kind == "freight"
    ]
    connected_bays = [p for p in freight_bays if p.belt_count > 0]
    assert len(connected_bays) > 50
    assert all(p.connected_belt_cap_per_min >= 60.0 for p in connected_bays)

    # Bay strip chips mirror belt_count and connected_belt_cap_per_min
    for st in latest_train_analysis.stations:
        for plat, chip in zip(st.platforms, st.bay_strip):
            assert chip.belt_count == plat.belt_count
            assert chip.connected_belt_cap_per_min == plat.connected_belt_cap_per_min
            assert chip.imbalance_warning == plat.imbalance_warning


def test_sibling_bay_imbalance_annotation_rules() -> None:
    # Case 1: Fill% diverges by >50 percentage points (100% vs 15%) for Aluminum Ingot
    details = [
        PlatformBayDetail(
            bay_index=1,
            actor_id="P1",
            class_name="Build_TrainDockingStation_C",
            platform_kind="freight",
            is_load_mode=True,
            fill_pct=100.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
        PlatformBayDetail(
            bay_index=2,
            actor_id="P2",
            class_name="Build_TrainDockingStation_C",
            platform_kind="freight",
            is_load_mode=True,
            fill_pct=15.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
    ]
    chips = [
        StationBayChip(
            bay_index=1,
            kind="freight",
            mode="load",
            item_class="Desc_AluminumIngot_C",
            item_name="Aluminum Ingot",
            fill_pct=100.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
        StationBayChip(
            bay_index=2,
            kind="freight",
            mode="load",
            item_class="Desc_AluminumIngot_C",
            item_name="Aluminum Ingot",
            fill_pct=15.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
    ]
    _annotate_sibling_bay_imbalances(details, chips)
    assert chips[0].imbalance_warning is not None
    assert chips[1].imbalance_warning == chips[0].imbalance_warning
    assert details[0].imbalance_warning == chips[0].imbalance_warning
    assert "Aluminum Ingot" in chips[0].imbalance_warning
    assert "100%" in chips[0].imbalance_warning and "15%" in chips[0].imbalance_warning

    # Case 2: Balanced sibling bays -> no warning
    bal_details = [
        PlatformBayDetail(
            bay_index=1,
            actor_id="P1",
            class_name="Build_TrainDockingStation_C",
            platform_kind="freight",
            is_load_mode=True,
            fill_pct=70.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
        PlatformBayDetail(
            bay_index=2,
            actor_id="P2",
            class_name="Build_TrainDockingStation_C",
            platform_kind="freight",
            is_load_mode=True,
            fill_pct=55.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
    ]
    bal_chips = [
        StationBayChip(
            bay_index=1,
            kind="freight",
            mode="load",
            item_class="Desc_AluminumIngot_C",
            item_name="Aluminum Ingot",
            fill_pct=70.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
        StationBayChip(
            bay_index=2,
            kind="freight",
            mode="load",
            item_class="Desc_AluminumIngot_C",
            item_name="Aluminum Ingot",
            fill_pct=55.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
    ]
    _annotate_sibling_bay_imbalances(bal_details, bal_chips)
    assert all(c.imbalance_warning is None for c in bal_chips)
    assert all(d.imbalance_warning is None for d in bal_details)

    # Case 3: Belt count imbalance (2 belts vs 1 belt, even with similar fill%) -> warning
    belt_details = [
        PlatformBayDetail(
            bay_index=1,
            actor_id="P1",
            class_name="Build_TrainDockingStation_C",
            platform_kind="freight",
            is_load_mode=False,
            fill_pct=50.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
        PlatformBayDetail(
            bay_index=2,
            actor_id="P2",
            class_name="Build_TrainDockingStation_C",
            platform_kind="freight",
            is_load_mode=False,
            fill_pct=45.0,
            belt_count=1,
            connected_belt_cap_per_min=780.0,
        ),
    ]
    belt_chips = [
        StationBayChip(
            bay_index=1,
            kind="freight",
            mode="unload",
            item_class="Desc_SteelPipe_C",
            item_name="Steel Pipe",
            fill_pct=50.0,
            belt_count=2,
            connected_belt_cap_per_min=1560.0,
        ),
        StationBayChip(
            bay_index=2,
            kind="freight",
            mode="unload",
            item_class="Desc_SteelPipe_C",
            item_name="Steel Pipe",
            fill_pct=45.0,
            belt_count=1,
            connected_belt_cap_per_min=780.0,
        ),
    ]
    _annotate_sibling_bay_imbalances(belt_details, belt_chips)
    assert belt_chips[0].imbalance_warning is not None
    assert "belt" in belt_chips[0].imbalance_warning.lower()


# ---------------------------------------------------------------------------
# Item #5 (API clock), Item #6 (include_polylines), & API endpoint integration
# ---------------------------------------------------------------------------


def test_routes_trains_clock_polylines_simulate_and_preview_guardrails(
    tmp_path: Path,
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
    latest_factories: FactoryAnalysisResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Database(tmp_path / "guardrails.db")
    cur_play = int(latest_world.header.play_duration_seconds)
    # Insert two snapshots with IDENTICAL play_duration_sec -> simulation_paused = True!
    db.insert_snapshot(
        filename="prev.sav",
        save_hash="prev_hash_001",
        save_timestamp="2026-12-31T00:00:00+00:00",
        build_version=latest_world.header.build_version,
        play_duration_sec=cur_play,
    )
    snap2_id, _ = db.insert_snapshot(
        filename="latest.sav",
        save_hash=latest_world.md5_hex,
        save_timestamp="2026-12-31T00:10:00+00:00",
        build_version=latest_world.header.build_version,
        play_duration_sec=cur_play,
    )

    fake_rt = SimpleNamespace(
        settings=Settings(data_dir=tmp_path),
        catalog=catalog,
        db=db,
        world=latest_world,
        active_snapshot_id=snap2_id,
        active_snapshot_meta={
            "save_hash": latest_world.md5_hex,
            "save_timestamp": "2026-12-31T00:10:00+00:00",
        },
        source_save_path=latest_world.path,
        rail_graph=latest_rail_graph,
        trains=latest_train_analysis,
        factories=latest_factories,
        plan=None,
        prev_train_snapshot=None,
    )

    app = FastAPI()
    app.include_router(trains_router)
    client = TestClient(app)

    monkeypatch.setenv("MAPPER_API_KEY", "guardrail-secret")
    reset_settings_cache()

    try:
        with patch("app.api.routes_trains._get_runtime", return_value=fake_rt):
            # 1. GET /api/trains reports play_duration_sec, delta_play_sec=0, simulation_paused=True
            r_list = client.get("/api/trains")
            assert r_list.status_code == 200
            list_data = r_list.json()
            assert list_data["play_duration_sec"] == cur_play
            assert list_data["delta_play_sec"] == 0
            assert list_data["simulation_paused"] is True

            # 2. GET /api/trains/{train_id} include_polylines=false vs default True
            frames1 = next(t for t in latest_train_analysis.trains if "Frames1" in t.name)
            r_no_poly = client.get(
                f"/api/trains/{frames1.train_id}", params={"include_polylines": "false"}
            )
            assert r_no_poly.status_code == 200
            d_no_poly = r_no_poly.json()
            assert d_no_poly["route_polyline"] == []
            assert d_no_poly["delta_play_sec"] == 0
            assert d_no_poly["simulation_paused"] is True

            r_with_poly = client.get(f"/api/trains/{frames1.train_id}")
            assert r_with_poly.status_code == 200
            assert len(r_with_poly.json()["route_polyline"]) > 20

            # 3. POST /api/trains/{train_id}/optimize-loop?include_polylines=false
            r_opt_no_poly = client.post(
                f"/api/trains/{frames1.train_id}/optimize-loop",
                params={"include_polylines": "false"},
                json={"mode": "cyclic"},
            )
            assert r_opt_no_poly.status_code == 200
            opt_np = r_opt_no_poly.json()
            assert opt_np["map_polyline_before"] == []
            assert opt_np["map_polyline_after"] == []

            # 4. POST /api/rail/simulate-route works WITHOUT API key (read-only compute route)
            st_ids = [s.station_id for s in frames1.stops[:4]]
            r_sim = client.post(
                "/api/rail/simulate-route",
                json={"station_ids": st_ids, "wagon_count": 3, "optimize_order": True},
            )
            assert r_sim.status_code == 200
            sim_data = r_sim.json()
            assert sim_data["wagon_count"] == 3
            assert len(sim_data["legs"]) == 4
            assert len(sim_data["throughput_by_stack_size"]) == 5

            r_sim_bad = client.post(
                "/api/rail/simulate-route",
                json={"station_ids": [st_ids[0], "DoesNotExist"], "wagon_count": 2},
            )
            assert r_sim_bad.status_code == 400

            # 5. POST /api/patch/preview surfaces all guardrails end-to-end
            obsolete = next(t for t in latest_train_analysis.trains if t.name == "Obsolete")
            copper3 = next(
                t for t in latest_train_analysis.trains if t.name == "Copper/Copper/Copper"
            )
            r_prev = client.post(
                "/api/patch/preview",
                json={
                    "source_snapshot_id": snap2_id,
                    "operations": [
                        {
                            "op": "clone_timetable",
                            "source_train_id": frames1.train_id,
                            "target_train_id": copper3.train_id,
                        },
                        {
                            "op": "set_self_driving",
                            "train_id": obsolete.train_id,
                            "enabled": False,
                        },
                    ],
                },
            )
            assert r_prev.status_code == 200
            prev_data = r_prev.json()
            assert len(prev_data["route_metrics"]) == 1
            assert len(prev_data["consist_alignment_warnings"]) >= 1
            assert len(prev_data["mainline_obstruction_warnings"]) == 1
            assert prev_data["mainline_obstruction_warnings"][0]["code"] == "MAINLINE_OBSTRUCTION_RISK"
    finally:
        monkeypatch.delenv("MAPPER_API_KEY", raising=False)
        reset_settings_cache()


# ---------------------------------------------------------------------------
# Multi-car THROUGHPUT_SHORTFALL aggregation & station demand deduplication
# ---------------------------------------------------------------------------


def test_multicar_throughput_no_false_shortfall_on_real_save(
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    # 0/Alum/Alum carries Aluminum Ingot in 2 cars (~673.7/min each = ~1,347.4/min combined)
    # against 690/min demand (345/min per car share) -> must emit ZERO THROUGHPUT_SHORTFALL
    alum = next(t for t in latest_train_analysis.trains if t.name == "0/Alum/Alum")
    alum_cars = [c for c in alum.car_capacities if c.item_class == "Desc_AluminumIngot_C"]
    assert len(alum_cars) == 2
    combined_tp = sum(c.max_throughput_per_min for c in alum_cars)
    assert combined_tp > 1300.0
    for c in alum_cars:
        assert c.max_throughput_per_min == pytest.approx(673.68, abs=5.0)
        assert c.estimated_demand_per_min == pytest.approx(345.0, abs=1.0)
        assert combined_tp > (c.estimated_demand_per_min or 0.0) * 2.0
    alum_shortfalls = [d for d in alum.diagnostics if d.code == "THROUGHPUT_SHORTFALL"]
    assert alum_shortfalls == []

    # Cat/Cat 1 (2 Caterium Ingot cars, ~588/min combined vs 501/min demand) -> ZERO shortfall
    cat1 = next(t for t in latest_train_analysis.trains if t.name == "Cat/Cat 1")
    cat_shortfalls = [d for d in cat1.diagnostics if d.code == "THROUGHPUT_SHORTFALL"]
    assert cat_shortfalls == []

    # Iron/Iron/Iron & Iron/Iron/Iron 2 share Iron Ingot unload stations across 4 active trains
    # (~4,113/min combined vs 1,980/min demand) -> ZERO false THROUGHPUT_SHORTFALL
    iron1 = next(t for t in latest_train_analysis.trains if t.name == "Iron/Iron/Iron")
    iron_shortfalls = [d for d in iron1.diagnostics if d.code == "THROUGHPUT_SHORTFALL"]
    assert iron_shortfalls == []
    iron_cars = [c for c in iron1.car_capacities if c.item_class == "Desc_IronIngot_C"]
    assert len(iron_cars) == 3
    assert all(c.fleet_train_count == 4 for c in iron_cars)
    assert sum(c.max_throughput_per_min for c in iron_cars) > sum(
        (c.estimated_demand_per_min or 0.0) for c in iron_cars
    )

    # Genuine single-train shortfall (Frames 2 for Modular Frame: 60.2/min vs 75/min) STILL fires
    frames2 = next(t for t in latest_train_analysis.trains if "Frames 2" in t.name)
    frames2_shortfalls = [d for d in frames2.diagnostics if d.code == "THROUGHPUT_SHORTFALL"]
    assert len(frames2_shortfalls) == 1
    assert "Modular Frame" in frames2_shortfalls[0].message


def test_multicar_throughput_synthetic_shortfall_and_station_dedup(
    catalog: GameCatalog,
) -> None:
    def make_veh(slot: int, is_loco: bool, item_cls: str | None = None) -> TrainVehicleData:
        inv: list[InventoryItemData] = []
        if item_cls is not None:
            inv.append(
                InventoryItemData(
                    slot_index=0,
                    item_class_path=f"/Game/FactoryGame/Resource/Parts/{item_cls}.{item_cls}",
                    item_short_class=item_cls,
                    raw_num_items=100,
                    is_fluid=False,
                    quantity=100.0,
                    unit="items",
                )
            )
        return TrainVehicleData(
            actor_id=f"veh_{slot}",
            class_path="BP_Locomotive_C" if is_loco else "BP_FreightWagon_C",
            vehicle_kind="locomotive" if is_loco else "freight_wagon",
            pos_cm=(0.0, 0.0, 0.0),
            quat=(0.0, 0.0, 0.0, 1.0),
            is_orientation_reversed=False,
            is_simulated=True,
            track_position=None,
            coupler_0=None,
            coupler_1=None,
            inventory=inv,
        )

    vehicles = [
        make_veh(0, is_loco=True),
        make_veh(1, is_loco=False, item_cls="Desc_AluminumIngot_C"),
        make_veh(2, is_loco=False, item_cls="Desc_AluminumIngot_C"),
    ]
    load_stop = TimetableStopDetail(
        stop_index=0,
        station_id="ST_LOAD",
        station_name="Alum Export",
        station_identifier_path="ST_LOAD",
        docking_rule_set=DockingRuleSetSchema(
            load_filter_descriptors=["Desc_AluminumIngot_C"],
            unload_filter_descriptors=["/Game/FactoryGame/Resource/FilteringRules/Desc_None.Desc_None_C"],
        ),
    )
    unload_stop_1 = TimetableStopDetail(
        stop_index=1,
        station_id="ST_UNLOAD",
        station_name="Alum Import",
        station_identifier_path="ST_UNLOAD",
        docking_rule_set=DockingRuleSetSchema(
            load_filter_descriptors=["/Game/FactoryGame/Resource/FilteringRules/Desc_None.Desc_None_C"],
            unload_filter_descriptors=["Desc_AluminumIngot_C"],
        ),
    )
    # Visiting the same unload station twice in timetable must NOT double-count demand
    unload_stop_dup = TimetableStopDetail(
        stop_index=2,
        station_id="ST_UNLOAD",
        station_name="Alum Import",
        station_identifier_path="ST_UNLOAD",
        docking_rule_set=DockingRuleSetSchema(
            load_filter_descriptors=["/Game/FactoryGame/Resource/FilteringRules/Desc_None.Desc_None_C"],
            unload_filter_descriptors=["Desc_AluminumIngot_C"],
        ),
    )
    stations = {
        "ST_LOAD": StationDetail(
            station_id="ST_LOAD",
            actor_id="ST_LOAD",
            identifier_path="ST_LOAD",
            name="Alum Export",
            pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
            heading_deg=0.0,
            platforms=[
                PlatformBayDetail(
                    bay_index=1,
                    actor_id="P_L1",
                    class_name="Build_TrainDockingStation_C",
                    platform_kind="freight",
                    is_load_mode=True,
                ),
                PlatformBayDetail(
                    bay_index=2,
                    actor_id="P_L2",
                    class_name="Build_TrainDockingStation_C",
                    platform_kind="freight",
                    is_load_mode=True,
                ),
            ],
        ),
        "ST_UNLOAD": StationDetail(
            station_id="ST_UNLOAD",
            actor_id="ST_UNLOAD",
            identifier_path="ST_UNLOAD",
            name="Alum Import",
            pos_m=Vec3M(x=100.0, y=0.0, z=0.0),
            heading_deg=0.0,
            platforms=[
                PlatformBayDetail(
                    bay_index=1,
                    actor_id="P_U1",
                    class_name="Build_TrainDockingStation_C",
                    platform_kind="freight",
                    is_load_mode=False,
                    inventory=[
                        InventoryEntry(
                            item_class="Desc_AluminumIngot_C",
                            display_name="Aluminum Ingot",
                            quantity=500.0,
                            unit="items",
                            is_fluid=False,
                        )
                    ],
                ),
                PlatformBayDetail(
                    bay_index=2,
                    actor_id="P_U2",
                    class_name="Build_TrainDockingStation_C",
                    platform_kind="freight",
                    is_load_mode=False,
                ),
            ],
        ),
    }

    # Case 1: Combined 2-car capacity (1347.4/min) exceeds 1000/min demand even when
    # station_id + station_name both exist, unload stop repeats, and load stop has demand.
    demand_ok = {
        "ST_LOAD": {"Desc_AluminumIngot_C": 999.0},
        "ST_UNLOAD": {"Desc_AluminumIngot_C": 1000.0},
        "Alum Import": {"Desc_AluminumIngot_C": 1000.0},
    }
    caps_ok, diags_ok = _compute_car_capacities_and_shortfalls(
        vehicles=vehicles,
        is_push_pull=False,
        catalog=catalog,
        est_loop_min=4.75,
        stop_details=[load_stop, unload_stop_1, unload_stop_dup],
        station_detail_by_id=stations,
        factory_demand_by_station=demand_ok,
    )
    assert len(caps_ok) == 2
    assert all(c.estimated_demand_per_min == pytest.approx(500.0, abs=0.01) for c in caps_ok)
    assert diags_ok == []

    # Case 2: Genuine 2-car shortfall (1500/min demand > 1347.4/min combined) -> ONE diagnostic
    demand_short = {
        "ST_UNLOAD": {"Desc_AluminumIngot_C": 1500.0},
        "Alum Import": {"Desc_AluminumIngot_C": 1500.0},
    }
    caps_short, diags_short = _compute_car_capacities_and_shortfalls(
        vehicles=vehicles,
        is_push_pull=False,
        catalog=catalog,
        est_loop_min=4.75,
        stop_details=[load_stop, unload_stop_1, unload_stop_dup],
        station_detail_by_id=stations,
        factory_demand_by_station=demand_short,
    )
    assert len(caps_short) == 2
    assert all(c.estimated_demand_per_min == pytest.approx(750.0, abs=0.01) for c in caps_short)
    assert len(diags_short) == 1
    assert diags_short[0].code == "THROUGHPUT_SHORTFALL"
    assert "2 cars (Aluminum Ingot) combined max rail throughput 1347.4/min" in diags_short[0].message
    assert "1500.0/min" in diags_short[0].message

    # Case 3: Safe fallback when no bay metadata exists (station_detail_by_id={})
    caps_fallback, diags_fallback = _compute_car_capacities_and_shortfalls(
        vehicles=vehicles,
        is_push_pull=False,
        catalog=catalog,
        est_loop_min=4.75,
        stop_details=[load_stop, unload_stop_1],
        station_detail_by_id={},
        factory_demand_by_station=demand_short,
    )
    assert len(diags_fallback) == 1
    assert all(c.estimated_demand_per_min == pytest.approx(750.0, abs=0.01) for c in caps_fallback)


def test_multi_train_fleet_throughput_allocation_and_shortfall(
    catalog: GameCatalog,
) -> None:
    """Multiple active trains serving the same unload station share its demand proportionally
    to capacity: sufficient combined fleet emits ZERO shortfalls, insufficient combined fleet
    emits a clear fleet-level THROUGHPUT_SHORTFALL."""
    from app.analysis.trains import (
        _extract_train_car_plan_context,
        _finalize_train_capacities_and_shortfalls,
    )

    def make_veh(slot: int, is_loco: bool, item_cls: str | None = None) -> TrainVehicleData:
        inv: list[InventoryItemData] = []
        if item_cls is not None:
            inv.append(
                InventoryItemData(
                    slot_index=0,
                    item_class_path=f"/Game/FactoryGame/Resource/Parts/{item_cls}.{item_cls}",
                    item_short_class=item_cls,
                    raw_num_items=100,
                    is_fluid=False,
                    quantity=100.0,
                    unit="items",
                )
            )
        return TrainVehicleData(
            actor_id=f"veh_{slot}",
            class_path="BP_Locomotive_C" if is_loco else "BP_FreightWagon_C",
            vehicle_kind="locomotive" if is_loco else "freight_wagon",
            pos_cm=(0.0, 0.0, 0.0),
            quat=(0.0, 0.0, 0.0, 1.0),
            is_orientation_reversed=False,
            is_simulated=True,
            track_position=None,
            coupler_0=None,
            coupler_1=None,
            inventory=inv,
        )

    # Each train has 1 Iron Ingot car (3,200 capacity).
    # Train A: 6.4 min loop -> 500/min. Train B: 6.4 min loop -> 500/min. Combined = 1,000/min.
    vehs = [make_veh(0, True), make_veh(1, False, "Desc_IronIngot_C")]
    unload_stop = TimetableStopDetail(
        stop_index=0,
        station_id="ST_IRON_IN",
        station_name="Steel Ingot",
        station_identifier_path="ST_IRON_IN",
        docking_rule_set=DockingRuleSetSchema(
            load_filter_descriptors=["FGNoneDescriptor"],
            unload_filter_descriptors=["Desc_IronIngot_C"],
        ),
    )

    # Case A: Shared demand 800/min <= combined 1,000/min (even though > single train 500/min) -> OK!
    dem_ok = {"ST_IRON_IN": {"Desc_IronIngot_C": 800.0}}
    ctx_a = _extract_train_car_plan_context(
        "T_A", True, vehs, False, catalog, 6.4, [unload_stop], {}, dem_ok
    )
    ctx_b = _extract_train_car_plan_context(
        "T_B", True, vehs, False, catalog, 6.4, [unload_stop], {}, dem_ok
    )
    station_tp = {("ST_IRON_IN", "Desc_IronIngot_C"): 1000.0}
    station_trains = {("ST_IRON_IN", "Desc_IronIngot_C"): {"T_A", "T_B"}}
    train_tp = {("T_A", "Desc_IronIngot_C"): 500.0, ("T_B", "Desc_IronIngot_C"): 500.0}

    caps_a, diags_a = _finalize_train_capacities_and_shortfalls(
        ctx_a,
        station_fleet_tp=station_tp,
        station_fleet_trains=station_trains,
        train_tp_by_id_item=train_tp,
    )
    assert diags_a == []
    assert caps_a[0].estimated_demand_per_min == pytest.approx(400.0, abs=0.1)
    assert caps_a[0].fleet_train_count == 2
    assert caps_a[0].fleet_max_throughput_per_min == pytest.approx(1000.0, abs=0.1)
    assert caps_a[0].fleet_demand_per_min == pytest.approx(800.0, abs=0.1)

    # Case B: Shared demand 1,400/min > combined 1,000/min -> fleet-aware THROUGHPUT_SHORTFALL
    dem_short = {"ST_IRON_IN": {"Desc_IronIngot_C": 1400.0}}
    ctx_a2 = _extract_train_car_plan_context(
        "T_A", True, vehs, False, catalog, 6.4, [unload_stop], {}, dem_short
    )
    caps_a2, diags_a2 = _finalize_train_capacities_and_shortfalls(
        ctx_a2,
        station_fleet_tp=station_tp,
        station_fleet_trains=station_trains,
        train_tp_by_id_item=train_tp,
    )
    assert len(diags_a2) == 1
    assert diags_a2[0].code == "THROUGHPUT_SHORTFALL"
    assert "Fleet (2 trains)" in diags_a2[0].message
    assert "1000.0/min" in diags_a2[0].message
    assert "1400.0/min" in diags_a2[0].message
    assert caps_a2[0].estimated_demand_per_min == pytest.approx(700.0, abs=0.1)
