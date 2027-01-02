"""Tests for MISSING_RAILROAD_SWITCH_CONTROL and TRAIN_LOOPING_WITHOUT_DOCKING diagnostics."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.analysis.alerts import analyze_alerts
from app.analysis.factories import analyze_factories
from app.analysis.power import analyze_power
from app.analysis.rail_graph import build_rail_graph
from app.analysis.trains import (
    analyze_trains,
    compute_train_cargo_signature,
    detect_looping_without_docking,
)
from app.analysis.triage import build_triage, render_triage_markdown
from app.config import Settings
from app.infra.catalog import get_catalog
from app.infra.db import Database
from app.main import create_app
from app.parser.domain_extract import (
    extract_controlled_rail_connections,
    extract_track_connections,
)
from app.parser.save_model import SaveWorld
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AlertItem,
    AlertListResponse,
    InventoryEntry,
    MissingSwitchBranchDetail,
    MissingSwitchControlDetail,
    TrainVehicleSlot,
    Vec3M,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LATEST_SAV = REPO_ROOT / "data" / "test-saves" / "latest.sav"


@pytest.fixture(scope="module")
def latest_world() -> SaveWorld:
    if not LATEST_SAV.is_file():
        pytest.skip(f"Real save fixture missing: {LATEST_SAV}")
    return SaveWorld.from_file(LATEST_SAV)


@pytest.fixture(scope="module")
def latest_runtime(tmp_path_factory: pytest.TempPathFactory):
    if not LATEST_SAV.is_file():
        pytest.skip(f"Real save fixture missing: {LATEST_SAV}")
    tmp = tmp_path_factory.mktemp("missing_rail_switch_rt")
    settings = Settings(
        data_dir=tmp / "data",
        cache_dir=tmp / "cache",
        exports_dir=tmp / "exports",
        db_path=tmp / "mapper.db",
        save_dir=None,
    )
    rt = AppRuntime(settings=settings)
    rt.ingest_save(LATEST_SAV)
    set_runtime(rt)
    try:
        yield rt
    finally:
        reset_runtime()


def test_extract_controlled_rail_connections_on_latest_sav(latest_world: SaveWorld) -> None:
    controlled = extract_controlled_rail_connections(latest_world)
    assert len(controlled) == 138

    conns = extract_track_connections(latest_world)
    multi = [c for c in conns if len(c.connected_components) >= 2]
    assert len(multi) == 143

    uncontrolled = [c for c in multi if c.component_id not in controlled]
    assert len(uncontrolled) == 5


def test_detect_exact_one_facing_missing_switch_and_zero_merge_false_positives(
    latest_world: SaveWorld,
) -> None:
    catalog = get_catalog()
    power_res = analyze_power(latest_world, catalog)
    fac_res = analyze_factories(
        latest_world,
        catalog,
        power_circuits={
            "unpowered_actor_ids": power_res.unpowered_actor_ids,
            "actor_to_circuit": power_res.actor_to_circuit,
            "machine_power_mw": power_res.machine_power_mw,
        },
    )
    rg = build_rail_graph(latest_world)
    trains_res = analyze_trains(latest_world, catalog, rg, factories_result=fac_res)

    switches = rg.detect_missing_switch_controls()
    assert len(switches) == 1

    by_id = {sw.switch_id: sw for sw in switches}
    assert "Build_RailroadTrack_C_2146579383:TrackConnection1" in by_id

    # Zero false positives on all 4 benign trailing-point merges:
    # VF south exit (2146745162) + 2147252833 + 2147441981 + 2147326588
    flagged_conn_ids = {sw.connection_id for sw in switches}
    for benign_num in ("2146745162", "2147252833", "2147441981", "2147326588"):
        assert not any(benign_num in cid for cid in flagged_conn_ids)

    # True Positive: Smart Plating facing diverging Y-split
    smp_sw = by_id["Build_RailroadTrack_C_2146579383:TrackConnection1"]
    assert smp_sw.severity == "critical"
    assert abs(smp_sw.pos_m.x - (-271.2)) < 0.3
    assert abs(smp_sw.pos_m.y - 2530.6) < 0.3
    assert any("2146579267" in sid for sid in smp_sw.nearby_signal_ids)
    assert len(smp_sw.branches) == 2
    assert smp_sw.branches[0].is_forced_default is True
    assert smp_sw.branches[0].is_blocked is False
    assert len(smp_sw.branches[0].polyline_m) >= 2
    assert smp_sw.branches[1].is_forced_default is False
    assert smp_sw.branches[1].is_blocked is True
    assert len(smp_sw.branches[1].polyline_m) >= 2
    assert any("<- Smp" in name for name in smp_sw.branches[0].sample_station_names)
    assert any("-> SmP" in name for name in smp_sw.cutoff_station_names)
    assert any("Frames1" in name for name in smp_sw.trapped_train_names)
    assert any("Frames 2" in name for name in smp_sw.trapped_train_names)
    assert len(smp_sw.actively_targeting_train_names) >= 2
    assert "Smart Plating" in smp_sw.starved_factory_names
    assert "Heavy Modular Frame (HMF)" in smp_sw.starved_factory_names
    assert "\u2014" not in smp_sw.summary

    # Trapped trains carry MISSING_RAILROAD_SWITCH_CONTROL directly on TrainDetail.diagnostics
    trapped_diag_names = [
        tr.name
        for tr in trains_res.trains
        if any(d.code == "MISSING_RAILROAD_SWITCH_CONTROL" for d in tr.diagnostics)
    ]
    assert len(trapped_diag_names) == 2
    assert any("Frames1" in n for n in trapped_diag_names)
    assert any("Frames 2" in n for n in trapped_diag_names)
    assert not any("Final 1" in n for n in trapped_diag_names)


def test_api_endpoints_and_triage_collapse_on_latest_sav(latest_runtime: AppRuntime) -> None:
    set_runtime(latest_runtime)
    client = TestClient(create_app())

    # GET /api/world/map
    r_map = client.get("/api/world/map")
    assert r_map.status_code == 200
    map_data = r_map.json()
    assert len(map_data["missing_switch_controls"]) == 1
    assert (
        map_data["missing_switch_controls"][0]["switch_id"]
        == "Build_RailroadTrack_C_2146579383:TrackConnection1"
    )

    # GET /api/rail/signals and GET /api/rails/diagnostics
    for url in ("/api/rail/signals", "/api/rails/diagnostics"):
        r_sig = client.get(url)
        assert r_sig.status_code == 200
        sig_data = r_sig.json()
        assert len(sig_data["missing_switch_controls"]) == 1

    # GET /api/trains
    r_trains = client.get("/api/trains")
    assert r_trains.status_code == 200
    trains_data = r_trains.json()["trains"]
    assert all("looping_without_docking" in tr for tr in trains_data)
    trapped_trains = [
        tr
        for tr in trains_data
        if any(d["code"] == "MISSING_RAILROAD_SWITCH_CONTROL" for d in tr["diagnostics"])
    ]
    assert len(trapped_trains) == 2

    # GET /api/alerts
    r_alerts = client.get("/api/alerts")
    assert r_alerts.status_code == 200
    sw_alerts = [
        a for a in r_alerts.json()["alerts"] if a["code"] == "MISSING_RAILROAD_SWITCH_CONTROL"
    ]
    assert len(sw_alerts) == 1
    sw_a = sw_alerts[0]
    assert sw_a["severity"] == "critical"
    assert len(sw_a["recommended_actions"]) == 4
    assert "\u2014" not in sw_a["title"]
    assert "\u2014" not in (sw_a["diagnosis"] or "")

    # GET /api/triage
    r_triage = client.get("/api/triage")
    assert r_triage.status_code == 200
    triage_data = r_triage.json()
    assert len(triage_data["missing_switch_controls"]) == 1
    sw_incidents = [
        inc
        for inc in triage_data["top_fixes"]
        if inc["alert"]["code"] == "MISSING_RAILROAD_SWITCH_CONTROL"
    ]
    assert len(sw_incidents) == 1
    inc = sw_incidents[0]
    assert 75 <= inc["priority_score"] <= 90
    assert inc["downstream_count"] >= 3

    # Verify downstream starved factories collapsed onto the missing switch root cause
    all_collapsed_names = {imp["entity_name"] for imp in inc["downstream_impacts"]}
    assert "Smart Plating" in all_collapsed_names
    assert "Heavy Modular Frame (HMF)" in all_collapsed_names
    assert "Versatile Framework" in all_collapsed_names

    # GET /api/triage/markdown
    r_md = client.get("/api/triage/markdown")
    assert r_md.status_code == 200
    md_text = r_md.text
    assert "Missing Railroad Switch Controls (1)" in md_text
    assert "\u2014" not in md_text


def test_looping_without_docking_fires_on_unpaused_play_duration_only() -> None:
    cargo = {"Desc_ModularFrame_C": 500.0}

    # Case 1: Fires when PlayDurationSeconds delta >= max(600, int(1.2 * est_loop_min * 60))
    # est_loop_min = 6.0 -> threshold = max(600, 432) = 600s
    is_loop, dt, moved = detect_looping_without_docking(
        is_self_driving=True,
        is_docked=False,
        stop_count=4,
        current_stop_index=2,
        pos_x_m=150.0,
        pos_y_m=200.0,
        velocity_m_s=25.0,
        est_loop_min=6.0,
        cargo_signature=cargo,
        current_play_sec=10650,
        history_rows=[
            {
                "snapshot_id": 1,
                "play_duration_sec": 10000,
                "save_timestamp": "2027-01-01T10:00:00+00:00",
                "current_stop_index": 2,
                "pos_x_m": 0.0,
                "pos_y_m": 0.0,
                "cargo_signature": {"Desc_ModularFrame_C": 500.0},
                "is_self_driving": True,
                "is_docked": False,
            }
        ],
    )
    assert is_loop is True
    assert dt == 650
    assert moved >= 20.0

    # Case 2: Dedicated Server Pause Guardrail!
    # PlayDurationSeconds delta is 0 even though wall-clock timestamps are 5 hours apart!
    is_loop_paused, dt_paused, _ = detect_looping_without_docking(
        is_self_driving=True,
        is_docked=False,
        stop_count=4,
        current_stop_index=2,
        pos_x_m=150.0,
        pos_y_m=200.0,
        velocity_m_s=25.0,
        est_loop_min=6.0,
        cargo_signature=cargo,
        current_play_sec=10000,
        history_rows=[
            {
                "snapshot_id": 1,
                "play_duration_sec": 10000,
                "save_timestamp": "2027-01-01T05:00:00+00:00",
                "current_stop_index": 2,
                "pos_x_m": 0.0,
                "pos_y_m": 0.0,
                "cargo_signature": {"Desc_ModularFrame_C": 500.0},
                "is_self_driving": True,
                "is_docked": False,
            }
        ],
    )
    assert is_loop_paused is False
    assert dt_paused is None

    # Case 3: Does NOT fire when delta_play_sec is below 1.2 * est_loop_min * 60
    # est_loop_min = 12.0 -> threshold = max(600, 864) = 864s
    is_loop_short, _, _ = detect_looping_without_docking(
        is_self_driving=True,
        is_docked=False,
        stop_count=4,
        current_stop_index=2,
        pos_x_m=150.0,
        pos_y_m=200.0,
        velocity_m_s=25.0,
        est_loop_min=12.0,
        cargo_signature=cargo,
        current_play_sec=10700,
        history_rows=[
            {
                "snapshot_id": 1,
                "play_duration_sec": 10000,
                "current_stop_index": 2,
                "pos_x_m": 0.0,
                "pos_y_m": 0.0,
                "cargo_signature": {"Desc_ModularFrame_C": 500.0},
                "is_self_driving": True,
                "is_docked": False,
            }
        ],
    )
    assert is_loop_short is False

    # Case 4: Does NOT fire when cargo changed (train docked and transferred cargo)
    is_loop_cargo_changed, _, _ = detect_looping_without_docking(
        is_self_driving=True,
        is_docked=False,
        stop_count=4,
        current_stop_index=2,
        pos_x_m=150.0,
        pos_y_m=200.0,
        velocity_m_s=25.0,
        est_loop_min=6.0,
        cargo_signature={"Desc_ModularFrame_C": 420.0},
        current_play_sec=10800,
        history_rows=[
            {
                "snapshot_id": 1,
                "play_duration_sec": 10000,
                "current_stop_index": 2,
                "pos_x_m": 0.0,
                "pos_y_m": 0.0,
                "cargo_signature": {"Desc_ModularFrame_C": 500.0},
                "is_self_driving": True,
                "is_docked": False,
            }
        ],
    )
    assert is_loop_cargo_changed is False

    # Case 5: Does NOT fire when stationary (dist < 20m AND velocity < 1.0 m/s -> STALLED, not looping)
    is_loop_stationary, _, _ = detect_looping_without_docking(
        is_self_driving=True,
        is_docked=False,
        stop_count=4,
        current_stop_index=2,
        pos_x_m=5.0,
        pos_y_m=5.0,
        velocity_m_s=0.0,
        est_loop_min=6.0,
        cargo_signature=cargo,
        current_play_sec=10800,
        history_rows=[
            {
                "snapshot_id": 1,
                "play_duration_sec": 10000,
                "current_stop_index": 2,
                "pos_x_m": 0.0,
                "pos_y_m": 0.0,
                "cargo_signature": {"Desc_ModularFrame_C": 500.0},
                "is_self_driving": True,
                "is_docked": False,
            }
        ],
    )
    assert is_loop_stationary is False

    # Case 6: Does NOT fire if an intermediate snapshot showed the train docked or at another stop
    is_loop_intermediate_dock, _, _ = detect_looping_without_docking(
        is_self_driving=True,
        is_docked=False,
        stop_count=4,
        current_stop_index=2,
        pos_x_m=150.0,
        pos_y_m=200.0,
        velocity_m_s=25.0,
        est_loop_min=6.0,
        cargo_signature=cargo,
        current_play_sec=10800,
        history_rows=[
            {
                "snapshot_id": 1,
                "play_duration_sec": 10000,
                "current_stop_index": 2,
                "pos_x_m": 0.0,
                "pos_y_m": 0.0,
                "cargo_signature": {"Desc_ModularFrame_C": 500.0},
                "is_self_driving": True,
                "is_docked": False,
            },
            {
                "snapshot_id": 2,
                "play_duration_sec": 10400,
                "current_stop_index": 3,
                "pos_x_m": 500.0,
                "pos_y_m": 500.0,
                "cargo_signature": {"Desc_ModularFrame_C": 500.0},
                "is_self_driving": True,
                "is_docked": False,
            },
        ],
    )
    assert is_loop_intermediate_dock is False


def test_db_migration_5_train_runtime_and_triage_looping_collapse(tmp_path: Path) -> None:
    db = Database(tmp_path / "test_m5.db")
    snap1, _ = db.insert_snapshot(
        filename="s1.sav",
        save_hash="hash_s1",
        save_timestamp="2027-01-01T10:00:00+00:00",
        play_duration_sec=20000,
    )
    snap2, _ = db.insert_snapshot(
        filename="s2.sav",
        save_hash="hash_s2",
        save_timestamp="2027-01-01T10:15:00+00:00",
        play_duration_sec=20900,
    )

    sig = compute_train_cargo_signature(
        [
            TrainVehicleSlot(
                slot_index=0,
                actor_id="loco1",
                vehicle_kind="locomotive",
                class_name="BP_Locomotive_C",
            ),
            TrainVehicleSlot(
                slot_index=1,
                actor_id="wagon1",
                vehicle_kind="freight_wagon",
                class_name="BP_FreightWagon_C",
                cargo_type="solid",
                inventory=[
                    InventoryEntry(
                        item_class="Desc_Rotor_C",
                        display_name="Rotor",
                        quantity=200.0,
                        unit="items",
                    )
                ],
            ),
        ]
    )
    assert sig == {"Desc_Rotor_C": 200.0}

    db.save_snapshot_train_runtime(
        snap1,
        [
            {
                "train_id": "BP_Train_C_1",
                "current_stop_index": 3,
                "pos_x_m": -100.0,
                "pos_y_m": 2000.0,
                "cargo_signature": sig,
                "is_self_driving": True,
                "is_docked": False,
            }
        ],
    )
    db.save_snapshot_train_runtime(
        snap2,
        [
            {
                "train_id": "BP_Train_C_1",
                "current_stop_index": 3,
                "pos_x_m": -350.0,
                "pos_y_m": 2400.0,
                "cargo_signature": sig,
                "is_self_driving": True,
                "is_docked": False,
            }
        ],
    )

    hist = db.get_train_runtime_history("BP_Train_C_1")
    assert len(hist) == 2
    assert hist[0]["play_duration_sec"] == 20000
    assert hist[1]["play_duration_sec"] == 20900
    assert hist[0]["cargo_signature"] == {"Desc_Rotor_C": 200.0}

    # Verify triage collapses TRAIN_LOOPING_WITHOUT_DOCKING onto MISSING_RAILROAD_SWITCH_CONTROL
    sw = MissingSwitchControlDetail(
        switch_id="Build_RailroadTrack_C_1:TrackConnection1",
        connection_id="Persistent_Level:PersistentLevel.Build_RailroadTrack_C_1.TrackConnection1",
        parent_track_id="Persistent_Level:PersistentLevel.Build_RailroadTrack_C_1",
        pos_m=Vec3M(x=-271.2, y=2530.6, z=-15.9),
        region_label="south (Grass Fields)",
        severity="critical",
        nearby_signal_ids=["Build_RailroadBlockSignal_C_99"],
        branches=[
            MissingSwitchBranchDetail(
                branch_index=0,
                track_actor_id="t0",
                connection_id="t0.c0",
                is_forced_default=True,
                is_blocked=False,
            ),
            MissingSwitchBranchDetail(
                branch_index=1,
                track_actor_id="t1",
                connection_id="t1.c0",
                is_forced_default=False,
                is_blocked=True,
            ),
        ],
        cutoff_station_ids=["st_smp"],
        cutoff_station_names=["-> SmP"],
        trapped_train_ids=["BP_Train_C_1"],
        trapped_train_names=["Frames 1"],
        starved_factory_ids=["fac-smp"],
        starved_factory_names=["Smart Plating"],
        summary="Broken switch blocking -> SmP.",
    )
    alerts_res = AlertListResponse(
        snapshot_id=snap2,
        save_hash="hash_s2",
        hide_legacy=True,
        include_muted=False,
        critical_count=3,
        warning_count=0,
        info_count=0,
        alerts=[
            AlertItem(
                fingerprint="rail:missing_railroad_switch_control:1",
                severity="critical",
                category="rail",
                code="MISSING_RAILROAD_SWITCH_CONTROL",
                title="Missing Railroad Switch Control near Smart Plating",
                detail=sw.summary,
                entity_type="rail_switch",
                entity_id=sw.switch_id,
                pos_m=sw.pos_m,
                related_factory_id="fac-smp",
                related_train_id="BP_Train_C_1",
            ),
            AlertItem(
                fingerprint="train:train_looping_without_docking:1",
                severity="critical",
                category="train",
                code="TRAIN_LOOPING_WITHOUT_DOCKING",
                title="Frames 1: Train Looping Without Docking",
                detail="Looping endlessly.",
                entity_type="train",
                entity_id="BP_Train_C_1",
                related_train_id="BP_Train_C_1",
            ),
            AlertItem(
                fingerprint="factory:factory_starving:1",
                severity="critical",
                category="factory",
                code="FACTORY_STARVING",
                title="Smart Plating: 20 machine(s) starving for inputs",
                detail="Starving.",
                entity_type="factory",
                entity_id="fac-smp",
                related_factory_id="fac-smp",
            ),
        ],
    )
    triage = build_triage(alerts_res, missing_switch_controls=[sw])
    assert triage.summary.action_required_count == 1
    assert triage.summary.collapsed_downstream_count == 2
    assert triage.top_fixes[0].alert.code == "MISSING_RAILROAD_SWITCH_CONTROL"
    collapsed_codes = {imp.code for imp in triage.top_fixes[0].downstream_impacts}
    assert collapsed_codes == {"TRAIN_LOOPING_WITHOUT_DOCKING", "FACTORY_STARVING"}

    md = render_triage_markdown(triage)
    assert "Missing Railroad Switch Controls (1)" in md
    assert "\u2014" not in md
