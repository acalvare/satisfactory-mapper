"""Tests for exact directed rail graph, train analysis, loop optimizer, and train routes.

Runs against read-only local fixture `data/test-saves/latest.sav` plus targeted
synthetic unit tests for signal direction/pairing, car contamination/overflow
simulation, Held-Karp <=12 cap vs. 2-opt/SA >12 heuristic, and FastAPI routes.
"""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.rail_graph import (
    RailGraph,
    build_rail_graph,
    compute_track_hermite_length_m,
)
from app.analysis.trains import (
    EXACT_HELD_KARP_MAX_STOPS,
    FLUID_CAR_CAPACITY_M3,
    TrainAnalysisResult,
    _StopSimProfile,
    _StopSlotAction,
    analyze_trains,
    optimize_stop_instances,
    optimize_train_loop,
    simulate_stop_order,
)
from app.api.routes_trains import router as trains_router
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.parser.domain_extract import (
    RailSignalData,
    RailTrackConnectionData,
    RailTrackData,
    SplinePointData,
    TrainStationData,
)
from app.parser.save_model import SaveWorld
from app.schemas import OptimizeLoopRequest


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
def latest_train_analysis(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
) -> TrainAnalysisResult:
    return analyze_trains(latest_world, catalog, latest_rail_graph, snapshot_id=1)


# ---------------------------------------------------------------------------
# 1. Real Save Rail Graph & Header Signal Semantics (C9, M6)
# ---------------------------------------------------------------------------


def test_real_save_rail_graph_counts_and_hermite_lengths(
    latest_rail_graph: RailGraph,
) -> None:
    rg = latest_rail_graph
    assert len(rg.station_orientations) == 78
    assert sum(1 for o in rg.station_orientations.values() if o.direction_ambiguous) == 0

    diag = rg.get_diagnostics()
    assert diag.stations_count == 78
    assert diag.block_signals == 439
    assert diag.path_signals == 0
    assert diag.total_tracks == len(rg.tracks)
    assert diag.total_length_m > 10_000.0

    # Verify Hermite arc length strictly exceeds straight chord length on curved tracks
    curved_checked = 0
    for tr in rg.tracks.values():
        if len(tr.spline_data) < 2:
            continue
        p0 = tr.spline_data[0].location
        p1 = tr.spline_data[-1].location
        chord_m = math.dist(p0, p1) / 100.0
        arc_m = rg.track_lengths_m[tr.actor_id]
        assert arc_m + 1e-3 >= chord_m
        if arc_m > chord_m + 0.5:
            curved_checked += 1
    assert curved_checked > 100, "Expected many curved tracks with Hermite length > chord length"


def test_real_save_signal_direction_allows_forward_and_blocks_reverse(
    latest_rail_graph: RailGraph,
) -> None:
    rg = latest_rail_graph
    checked = 0
    for sig in rg.signals:
        if sig.is_bidirectional:
            continue
        for g in sig.guarded_connections:
            for o in sig.observed_connections:
                # Legal forward travel: guarded -> observed
                assert rg.is_transition_legal(g, o) is True
                # Illegal reverse travel: observed -> guarded (unpaired)
                if (o, g) not in rg.allowed_signal_transitions:
                    assert rg.is_transition_legal(o, g) is False
                checked += 1
    assert checked >= 400


def test_synthetic_signal_direction_path_and_bidirectional_pairing() -> None:
    """Verify guarded->observed legal, observed->guarded blocked unless paired or bidirectional."""
    def make_track(tid: str, x0: float, x1: float) -> RailTrackData:
        return RailTrackData(
            actor_id=tid,
            class_path="Build_RailroadTrack_C",
            is_integrated=False,
            pos_cm=(0.0, 0.0, 0.0),
            quat=(0.0, 0.0, 0.0, 1.0),
            track_graph_id=1,
            spline_data=[
                SplinePointData((x0, 0.0, 0.0), (1000.0, 0.0, 0.0), (1000.0, 0.0, 0.0)),
                SplinePointData((x1, 0.0, 0.0), (1000.0, 0.0, 0.0), (1000.0, 0.0, 0.0)),
            ],
            connection_0=f"{tid}.TrackConnection0",
            connection_1=f"{tid}.TrackConnection1",
        )

    t_a = make_track("T_A", 0.0, 10000.0)
    t_b = make_track("T_B", 10000.0, 20000.0)
    t_c = make_track("T_C", 20000.0, 30000.0)
    t_d = make_track("T_D", 30000.0, 40000.0)

    conns = [
        RailTrackConnectionData("T_A.TrackConnection0", "T_A", []),
        RailTrackConnectionData("T_A.TrackConnection1", "T_A", ["T_B.TrackConnection0"]),
        RailTrackConnectionData("T_B.TrackConnection0", "T_B", ["T_A.TrackConnection1"]),
        RailTrackConnectionData("T_B.TrackConnection1", "T_B", ["T_C.TrackConnection0"]),
        RailTrackConnectionData("T_C.TrackConnection0", "T_C", ["T_B.TrackConnection1"]),
        RailTrackConnectionData("T_C.TrackConnection1", "T_C", ["T_D.TrackConnection0"]),
        RailTrackConnectionData("T_D.TrackConnection0", "T_D", ["T_C.TrackConnection1"]),
        RailTrackConnectionData("T_D.TrackConnection1", "T_D", []),
    ]

    # One-way path signal between A -> B (guarded=A.c1, observed=B.c0)
    sig_one_way_path = RailSignalData(
        actor_id="PathSig1",
        class_path="Build_RailroadPathSignal_C",
        is_path_signal=True,
        pos_cm=(10000.0, 0.0, 0.0),
        quat=(0.0, 0.0, 0.0, 1.0),
        guarded_connections=["T_A.TrackConnection1"],
        observed_connections=["T_B.TrackConnection0"],
        is_bidirectional=False,
    )
    # Paired opposite block signals between B <-> C
    sig_pair_fwd = RailSignalData(
        actor_id="BlockPairFwd",
        class_path="Build_RailroadBlockSignal_C",
        is_path_signal=False,
        pos_cm=(20000.0, 0.0, 0.0),
        quat=(0.0, 0.0, 0.0, 1.0),
        guarded_connections=["T_B.TrackConnection1"],
        observed_connections=["T_C.TrackConnection0"],
        is_bidirectional=False,
    )
    sig_pair_rev = RailSignalData(
        actor_id="BlockPairRev",
        class_path="Build_RailroadBlockSignal_C",
        is_path_signal=False,
        pos_cm=(20000.0, 0.0, 0.0),
        quat=(0.0, 0.0, 1.0, 0.0),
        guarded_connections=["T_C.TrackConnection0"],
        observed_connections=["T_B.TrackConnection1"],
        is_bidirectional=False,
    )
    # Explicit mIsBiDirectional signal between C <-> D
    sig_bidir = RailSignalData(
        actor_id="BlockBidir",
        class_path="Build_RailroadBlockSignal_C",
        is_path_signal=False,
        pos_cm=(30000.0, 0.0, 0.0),
        quat=(0.0, 0.0, 0.0, 1.0),
        guarded_connections=["T_C.TrackConnection1"],
        observed_connections=["T_D.TrackConnection0"],
        is_bidirectional=True,
    )

    rg = RailGraph(
        snapshot_id=1,
        save_hash="synthetic",
        tracks=[t_a, t_b, t_c, t_d],
        connections=conns,
        signals=[sig_one_way_path, sig_pair_fwd, sig_pair_rev, sig_bidir],
        stations=[],
        platform_conns={},
    )

    # One-way path signal: forward legal, reverse blocked
    assert rg.is_transition_legal("T_A.TrackConnection1", "T_B.TrackConnection0") is True
    assert rg.is_transition_legal("T_B.TrackConnection0", "T_A.TrackConnection1") is False
    # Paired signals: both directions legal
    assert rg.is_transition_legal("T_B.TrackConnection1", "T_C.TrackConnection0") is True
    assert rg.is_transition_legal("T_C.TrackConnection0", "T_B.TrackConnection1") is True
    # Bidirectional flag: both directions legal
    assert rg.is_transition_legal("T_C.TrackConnection1", "T_D.TrackConnection0") is True
    assert rg.is_transition_legal("T_D.TrackConnection0", "T_C.TrackConnection1") is True

    diag = rg.get_diagnostics()
    assert diag.path_signals == 1
    assert diag.block_signals == 3
    assert diag.bidirectional_pairs == 2


def test_real_save_map_tracks_signals_and_corridor_heatmap(
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    heatmap = latest_rail_graph.compute_corridor_heatmap(latest_train_analysis)
    assert len(heatmap) > 200
    assert max(heatmap.values()) >= 2

    map_tracks = latest_rail_graph.get_map_tracks(heatmap)
    assert len(map_tracks) == len(latest_rail_graph.tracks)
    assert any(t["traffic_count"] > 0 for t in map_tracks)
    assert all("actor_id" in t and "points" in t and "length_m" in t for t in map_tracks)

    map_signals = latest_rail_graph.get_map_signals()
    assert len(map_signals) == 439
    assert all("pos_m" in s and "heading_deg" in s for s in map_signals)


# ---------------------------------------------------------------------------
# 2. Real Save Train & Station Analysis (C1, C5, C6, H8)
# ---------------------------------------------------------------------------


def test_real_save_station_and_train_counts_and_load_modes(
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    res = latest_train_analysis
    assert len(res.stations) == 78
    assert len(res.trains) == 34

    # Verify corrected mIsInLoadMode default TRUE on all 144 freight platforms
    freight_plats = [
        p for s in res.stations for p in s.platforms if p.platform_kind == "freight"
    ]
    assert len(freight_plats) == 144
    load_count = sum(1 for p in freight_plats if p.is_load_mode is True)
    unload_count = sum(1 for p in freight_plats if p.is_load_mode is False)
    assert load_count == 67
    assert unload_count == 77

    # With corrected default, zero platforms have physical belt vs mode contradictions in latest.sav!
    physical_flips = [
        d for d in res.diagnostics if d.code == "FLIPPED_PLATFORM_MODE" and not d.inferred
    ]
    assert len(physical_flips) == 0

    # Verify docked platforms & stations come from saved fields (7 stations, 15 platforms)
    docked_stations = [s for s in res.stations if s.is_docked]
    docked_trains = [t for t in res.trains if t.is_docked]
    docked_platforms = [p for p in freight_plats if p.has_docked_actor]
    assert len(docked_stations) == 7
    assert len(docked_trains) == 7
    assert len(docked_platforms) == 15
    assert all(not p.can_flip_safely and p.flip_block_reason for p in docked_platforms)

    # Verify smoothed load rate carries unit_unverified badge
    assert all(p.smoothed_load_rate_unit_unverified is True for p in freight_plats)


def test_real_save_rear_loco_slot_alignment_and_push_pull_handling(
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    res = latest_train_analysis

    rear_loco_trains = [t for t in res.trains if t.has_rear_loco]
    assert len(rear_loco_trains) == 15
    for tr in rear_loco_trains:
        assert tr.vehicles[0].vehicle_kind == "locomotive"
        assert tr.vehicles[-1].vehicle_kind == "locomotive"
        assert tr.vehicles[-1].slot_index == len(tr.vehicles) - 1
        # Verify bay alignments include the rear locomotive at its exact vehicle slot index
        for ba in tr.bay_alignments:
            assert len(ba.slots) == len(tr.vehicles)
            assert ba.slots[-1].slot_index == len(tr.vehicles) - 1
            assert ba.slots[-1].vehicle_kind == "locomotive"

    # Push-pull train: L-Wr-W-Lr
    push_pull_trains = [t for t in res.trains if t.is_push_pull]
    assert len(push_pull_trains) == 1
    pp = push_pull_trains[0]
    assert pp.consist == "L-Wr-W-Lr"
    assert pp.stop_count == 3
    # All 3 stops must be reachable when push-pull reverse departure is modeled!
    assert all(s.reachable_from_prev for s in pp.stops)
    assert pp.loop_distance_m > 0.0
    assert all(ba.reversed_approach_possible for ba in pp.bay_alignments)
    assert any(
        slot.notes and "Push-pull reversed docking" in slot.notes
        for ba in pp.bay_alignments
        for slot in ba.slots
    )

    # All 34 trains in latest.sav must have zero UNREACHABLE_STOP diagnostics
    unreachable = [d for d in res.diagnostics if d.code == "UNREACHABLE_STOP"]
    assert len(unreachable) == 0


def test_cross_save_stalled_inference_and_delta_throughput(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    # Construct a synthetic previous snapshot 300s earlier where a stationary non-docked train
    # has not moved and platform inventories changed
    prev_snap = {
        "play_duration_sec": int(latest_world.header.play_duration_seconds) - 300,
        "trains": {},
        "platforms": {},
    }
    for tr in latest_train_analysis.trains:
        prev_snap["trains"][tr.train_id] = {
            "pos_m": [tr.pos_m.x, tr.pos_m.y, tr.pos_m.z],
            "velocity": 0.0,
            "current_stop_index": tr.current_stop_index,
            "is_docked": tr.is_docked,
        }
    for st in latest_train_analysis.stations:
        for p in st.platforms:
            prev_snap["platforms"][p.actor_id] = {"total_qty": 0.0}

    res2 = analyze_trains(
        latest_world,
        catalog,
        latest_rail_graph,
        prev_train_snapshot=prev_snap,
        snapshot_id=2,
    )
    # Any non-docked, self-driving train with velocity ~ 0 should be flagged STALLED (inferred=True)
    stalled_diags = [d for d in res2.diagnostics if d.code == "STALLED"]
    assert all(d.inferred is True for d in stalled_diags)
    # At least some platforms with non-empty inventory should report positive delta_rate_per_min
    deltas = [
        p.delta_rate_per_min
        for s in res2.stations
        for p in s.platforms
        if p.delta_rate_per_min and p.delta_rate_per_min > 0
    ]
    assert len(deltas) > 0


# ---------------------------------------------------------------------------
# 3. Car-Simulated Stop-Instance Loop Optimizer (H11)
# ---------------------------------------------------------------------------


def test_real_save_optimizer_on_multi_stop_and_push_pull_trains(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
) -> None:
    # Test the largest train in latest.sav (11 stops <= 12 -> exact Held-Karp!)
    largest_train = max(latest_train_analysis.trains, key=lambda t: t.stop_count)
    assert 3 <= largest_train.stop_count <= EXACT_HELD_KARP_MAX_STOPS

    for mode in ("cyclic", "car_simulated"):
        resp = optimize_train_loop(
            latest_world,
            catalog,
            latest_rail_graph,
            largest_train.train_id,
            OptimizeLoopRequest(mode=mode),
            analysis_result=latest_train_analysis,
        )
        assert resp.algorithm_used == "held_karp_exact"
        assert resp.feasible is True
        assert sorted(resp.optimized_order) == list(range(largest_train.stop_count))
        assert resp.optimized_distance_m <= resp.current_distance_m + 1e-2
        assert len(resp.proposed_stops) == largest_train.stop_count
        assert len(resp.car_simulation_trace) == largest_train.stop_count
        assert len(resp.map_polyline_before) > 10
        assert len(resp.map_polyline_after) > 10

    # Test push-pull train optimization
    pp = next(t for t in latest_train_analysis.trains if t.is_push_pull)
    pp_resp = optimize_train_loop(
        latest_world,
        catalog,
        latest_rail_graph,
        pp.train_id,
        OptimizeLoopRequest(mode="car_simulated"),
        analysis_result=latest_train_analysis,
    )
    assert pp_resp.feasible is True
    assert pp_resp.optimized_distance_m > 0.0
    assert pp_resp.optimized_distance_m <= pp_resp.current_distance_m + 1e-2


def test_optimizer_respects_12_stop_exact_cap_and_handles_gt_12_stops() -> None:
    """Verify <=12 uses held_karp_exact and >12 switches to two_opt_annealing."""
    n = 14
    # Place 14 stops around a circle in scrambled order so heuristic can clearly improve
    angles = [(i * 2.0 * math.pi) / n for i in range(n)]
    order_scrambled = [0, 7, 1, 8, 2, 9, 3, 10, 4, 11, 5, 12, 6, 13]
    coords = [(1000.0 * math.cos(angles[idx]), 1000.0 * math.sin(angles[idx])) for idx in order_scrambled]
    dist = [
        [0.0 if i == j else math.dist(coords[i], coords[j]) for j in range(n)]
        for i in range(n)
    ]
    profiles = [
        _StopSimProfile(
            stop_index=i,
            station_id=f"st-{i % 10}",  # includes repeat station visits (stop instances!)
            station_name=f"Station {i}",
            slot_actions={},
        )
        for i in range(n)
    ]

    algo, opt_order, opt_dist, feasible, reason, trace = optimize_stop_instances(
        dist, profiles, wagon_slots=[1], mode="car_simulated"
    )
    assert algo == "two_opt_annealing"
    assert feasible is True
    assert reason is None
    assert sorted(opt_order) == list(range(n))
    cur_dist = sum(dist[i][(i + 1) % n] for i in range(n))
    assert opt_dist < cur_dist * 0.65
    assert len(trace) == n


def test_optimizer_car_simulation_prevents_contamination_and_overflow() -> None:
    """Verify car_simulated rejects a shorter tour that contaminates a freight wagon."""
    # 4 stop instances:
    #   0: Load Iron (car 1)
    #   1: Unload Iron (car 1)
    #   2: Load Copper (car 1)
    #   3: Unload Copper (car 1)
    # Shorter geometric tour: 0 -> 2 -> 1 -> 3 -> 0 (loads Copper onto Iron = CONTAMINATION!)
    # Valid non-contaminating tour: 0 -> 1 -> 2 -> 3 -> 0
    dist = [
        [0.0, 500.0, 100.0, 500.0],  # from 0 (Load Iron)
        [500.0, 0.0, 500.0, 100.0],  # from 1 (Unload Iron)
        [500.0, 100.0, 0.0, 500.0],  # from 2 (Load Copper)
        [100.0, 500.0, 500.0, 0.0],  # from 3 (Unload Copper)
    ]
    profiles = [
        _StopSimProfile(0, "st-iron-in", "Iron Load", {1: _StopSlotAction("load", "Desc_OreIron_C", 0.8)}),
        _StopSimProfile(1, "st-iron-out", "Iron Unload", {1: _StopSlotAction("unload", "Desc_OreIron_C", 1.0)}),
        _StopSimProfile(2, "st-copper-in", "Copper Load", {1: _StopSlotAction("load", "Desc_OreCopper_C", 0.8)}),
        _StopSimProfile(3, "st-copper-out", "Copper Unload", {1: _StopSlotAction("unload", "Desc_OreCopper_C", 1.0)}),
    ]

    # Unconstrained cyclic mode picks the shortest geometric loop 0 -> 2 -> 1 -> 3 (400m)
    algo_c, order_c, dist_c, _, _, _ = optimize_stop_instances(
        dist, profiles, wagon_slots=[1], mode="cyclic"
    )
    assert algo_c == "held_karp_exact"
    assert order_c == [0, 2, 1, 3]
    assert dist_c == pytest.approx(400.0)
    ok_c, _, trace_c = simulate_stop_order(order_c, profiles, [1])
    assert ok_c is False
    assert any(step.contamination_detected for step in trace_c)

    # Car-simulated mode MUST reject 0 -> 2 -> 1 -> 3 and select a contamination-free tour
    algo_s, order_s, dist_s, feasible_s, reason_s, trace_s = optimize_stop_instances(
        dist, profiles, wagon_slots=[1], mode="car_simulated"
    )
    assert algo_s == "held_karp_exact"
    assert feasible_s is True
    assert reason_s is None
    assert order_s != [0, 2, 1, 3]
    assert all(not step.contamination_detected and not step.overflow_detected for step in trace_s)
    assert dist_s > dist_c


def test_fluid_capacity_constant_matches_1_2_6_spec(catalog: GameCatalog) -> None:
    cap_m3, unit = catalog.get_freight_car_capacity("Desc_Water_C")
    assert cap_m3 == FLUID_CAR_CAPACITY_M3 == 1600.0
    assert unit == "m3"


# ---------------------------------------------------------------------------
# 4. FastAPI routes_trains.py Endpoint & Auth Tests
# ---------------------------------------------------------------------------


def test_routes_trains_endpoints_and_write_auth(
    tmp_path: Path,
    latest_world: SaveWorld,
    catalog: GameCatalog,
    latest_rail_graph: RailGraph,
    latest_train_analysis: TrainAnalysisResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Database(tmp_path / "test_trains.db")
    snap_id, _ = db.insert_snapshot(
        filename="latest.sav",
        save_hash=latest_world.md5_hex,
        save_timestamp=latest_world.header.save_timestamp_iso,
        build_version=latest_world.header.build_version,
        play_duration_sec=latest_world.header.play_duration_seconds,
    )
    export_id = db.record_export(
        source_snapshot_id=snap_id,
        source_save="latest.sav",
        output_save_name="test_patched_1",
        output_path=str(tmp_path / "test_patched_1.sav"),
        backup_path=str(tmp_path / "backup.sav"),
        verified=True,
    )

    fake_rt = SimpleNamespace(
        settings=Settings(data_dir=tmp_path),
        catalog=catalog,
        db=db,
        world=latest_world,
        active_snapshot_id=snap_id,
        active_snapshot_meta={"save_hash": latest_world.md5_hex, "save_timestamp": latest_world.header.save_timestamp_iso},
        source_save_path=latest_world.path,
        rail_graph=latest_rail_graph,
        trains=latest_train_analysis,
        factories=None,
        prev_train_snapshot=None,
    )

    app = FastAPI()
    app.include_router(trains_router)
    client = TestClient(app)

    monkeypatch.setenv("MAPPER_API_KEY", "test-secret-key")
    reset_settings_cache()

    try:
        with patch("app.api.routes_trains._get_runtime", return_value=fake_rt):
            # Read endpoints work without API key
            r_trains = client.get("/api/trains")
            assert r_trains.status_code == 200
            trains_payload = r_trains.json()
            assert len(trains_payload["trains"]) == 34

            first_tid = trains_payload["trains"][0]["train_id"]
            r_detail = client.get(f"/api/trains/{first_tid}")
            assert r_detail.status_code == 200
            assert r_detail.json()["train_id"] == first_tid

            r_404 = client.get("/api/trains/nonexistent-train")
            assert r_404.status_code == 404

            r_stations = client.get("/api/stations")
            assert r_stations.status_code == 200
            assert len(r_stations.json()["stations"]) == 78

            # Read-only compute route optimize-loop MUST succeed without API key even when MAPPER_API_KEY is set
            r_opt_noauth = client.post(
                f"/api/trains/{first_tid}/optimize-loop",
                json={"mode": "car_simulated"},
            )
            assert r_opt_noauth.status_code == 200
            assert r_opt_noauth.json()["train_id"] == first_tid

            # Mutating proposal route MUST enforce API key when MAPPER_API_KEY is set
            r_prop_unauth = client.post(
                "/api/patch/proposals",
                json={
                    "title": "Unauthorized proposal check",
                    "operations": [
                        {
                            "op": "rename_train",
                            "train_id": first_tid,
                            "new_name": "Should Fail Auth",
                        }
                    ],
                },
            )
            assert r_prop_unauth.status_code == 401

            r_opt = client.post(
                f"/api/trains/{first_tid}/optimize-loop",
                json={"mode": "car_simulated"},
                headers={"X-API-Key": "test-secret-key"},
            )
            assert r_opt.status_code == 200
            assert r_opt.json()["train_id"] == first_tid

            # Audit exports list & mark-tested route
            r_exports = client.get("/api/patch/exports")
            assert r_exports.status_code == 200
            assert len(r_exports.json()["exports"]) == 1

            r_mark_unauth = client.post(
                f"/api/patch/exports/{export_id}/mark-tested",
                json={"tested": True, "notes": "Loaded cleanly offline"},
            )
            assert r_mark_unauth.status_code == 401

            r_mark = client.post(
                f"/api/patch/exports/{export_id}/mark-tested",
                json={"tested": True, "notes": "Loaded cleanly offline"},
                headers={"Authorization": "Bearer test-secret-key"},
            )
            assert r_mark.status_code == 200
            assert r_mark.json()["local_client_tested"] is True

            # Verify POST /api/patch/preview works end-to-end with real patcher-core
            non_docked = next(t for t in latest_train_analysis.trains if not t.is_docked)
            r_prev = client.post(
                "/api/patch/preview",
                json={
                    "source_snapshot_id": snap_id,
                    "operations": [
                        {
                            "op": "rename_train",
                            "train_id": non_docked.train_id,
                            "new_name": "Preview Test Train",
                        }
                    ],
                },
                headers={"X-API-Key": "test-secret-key"},
            )
            assert r_prev.status_code == 200
            prev_data = r_prev.json()
            assert prev_data["can_export"] is True
            assert len(prev_data["diffs"]) == 1
    finally:
        monkeypatch.delenv("MAPPER_API_KEY", raising=False)
        reset_settings_cache()
