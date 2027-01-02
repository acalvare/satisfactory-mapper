"""End-to-end FastAPI integration tests against real local saves (no mocks).

Exercises the real integrated `app.main.app` against read-only copies of
`data/test-saves/older.sav` and `data/test-saves/latest.sav` using a temporary
DATA_DIR, SQLite database, cache directory, and exports directory.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import jsonschema
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.infra.plan_loader import parse_and_validate_plan
from app.main import app
from app.parser.domain_extract import extract_train_platforms, extract_trains
from app.parser.save_model import SaveWorld
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AlertListResponse,
    AlertMuteResponse,
    AppSettings,
    BalanceSheetResponse,
    ExportAuditListResponse,
    ExportAuditRecord,
    FactoryDetail,
    FactoryFlow2D,
    FactoryLayout3D,
    FactoryListResponse,
    FactoryOverrideResponse,
    HealthResponse,
    HistoryDiffResponse,
    HistoryTrendsResponse,
    ItemLocationsResponse,
    MacroGraphResponse,
    OptimizeLoopResponse,
    PatchExportResponse,
    PatchPreviewResponse,
    PlanCompareResponse,
    PowerGridResponse,
    RailDiagnosticsResponse,
    ResourcesAuditResponse,
    SnapshotListResponse,
    StationListResponse,
    TrainDetail,
    TrainListResponse,
    WorldMapResponse,
)


@dataclass
class IntegratedEnv:
    client: TestClient
    runtime: AppRuntime
    data_dir: Path
    older_snapshot_id: int
    latest_snapshot_id: int


@pytest.fixture(scope="module")
def integrated_env(
    older_sav_path: Path,
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> IntegratedEnv:
    """Ingest real older.sav and latest.sav into an isolated temp DATA_DIR."""
    data_dir = tmp_path_factory.mktemp("api_integration_data")
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=data_dir,
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=None,
    )
    runtime = AppRuntime(settings=settings)
    older_snap_id = runtime.ingest_save(older_sav_path, filename="older.sav")
    latest_snap_id = runtime.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(runtime)

    client = TestClient(app)
    env = IntegratedEnv(
        client=client,
        runtime=runtime,
        data_dir=data_dir,
        older_snapshot_id=older_snap_id,
        latest_snapshot_id=latest_snap_id,
    )
    try:
        yield env
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()


def test_health_snapshots_events_and_settings(integrated_env: IntegratedEnv) -> None:
    client = integrated_env.client

    # /api/health
    r_health = client.get("/api/health")
    assert r_health.status_code == 200, r_health.text
    health = HealthResponse.model_validate(r_health.json())
    assert health.status == "ok"
    assert health.game_version == "1.2.6"
    assert health.active_snapshot_id == integrated_env.latest_snapshot_id
    assert health.catalog_items_count >= 150
    assert health.catalog_recipes_count >= 500

    # /api/snapshots
    r_snaps = client.get("/api/snapshots")
    assert r_snaps.status_code == 200, r_snaps.text
    snaps = SnapshotListResponse.model_validate(r_snaps.json())
    assert snaps.active_snapshot_id == integrated_env.latest_snapshot_id
    assert len(snaps.snapshots) == 2
    snap_ids = {s.id for s in snaps.snapshots}
    assert integrated_env.older_snapshot_id in snap_ids
    assert integrated_env.latest_snapshot_id in snap_ids

    # /api/events?once=true (SSE)
    r_sse = client.get("/api/events?once=true")
    assert r_sse.status_code == 200, r_sse.text
    assert "event: heartbeat" in r_sse.text

    # /api/settings GET & PUT
    r_get_set = client.get("/api/settings")
    assert r_get_set.status_code == 200, r_get_set.text
    cfg_before = AppSettings.model_validate(r_get_set.json())
    assert cfg_before.poll_interval_sec >= 5

    r_put_set = client.put(
        "/api/settings",
        json={"poll_interval_sec": 25, "hide_legacy_default": False},
    )
    assert r_put_set.status_code == 200, r_put_set.text
    cfg_after = AppSettings.model_validate(r_put_set.json())
    assert cfg_after.poll_interval_sec == 25
    assert cfg_after.hide_legacy_default is False

    # Restore default
    r_restore = client.put(
        "/api/settings",
        json={
            "poll_interval_sec": cfg_before.poll_interval_sec,
            "hide_legacy_default": cfg_before.hide_legacy_default,
        },
    )
    assert r_restore.status_code == 200, r_restore.text


def test_world_map_hide_legacy_variants(integrated_env: IntegratedEnv) -> None:
    client = integrated_env.client

    r_true = client.get("/api/world/map?hide_legacy=true")
    assert r_true.status_code == 200, r_true.text
    map_true = WorldMapResponse.model_validate(r_true.json())

    r_false = client.get("/api/world/map?hide_legacy=false")
    assert r_false.status_code == 200, r_false.text
    map_false = WorldMapResponse.model_validate(r_false.json())

    assert len(map_false.stations) == 78
    assert len(map_true.stations) == 76
    assert len(map_false.trains) == 34
    assert len(map_true.trains) < len(map_false.trains)

    for wm in (map_true, map_false):
        assert len(wm.resource_nodes) == 625
        assert len(wm.rail_tracks) > 100
        assert len(wm.rail_signals) == 439
        assert len(wm.power_circuits) == 10
        assert len(wm.factories) >= 5

    assert len(map_true.factories) <= len(map_false.factories)
    assert all(not f.is_legacy for f in map_true.factories)


def test_factories_override_layout3d_and_flow2d(integrated_env: IntegratedEnv) -> None:
    client = integrated_env.client

    r_list = client.get("/api/factories?hide_legacy=false")
    assert r_list.status_code == 200, r_list.text
    fac_list = FactoryListResponse.model_validate(r_list.json())
    assert len(fac_list.factories) >= 5

    # Pick a substantial factory for deep-dive 3D/2D tests
    target = max(fac_list.factories, key=lambda f: f.machine_count)
    fid = target.factory_id

    # /api/factories/{id}
    r_detail = client.get(f"/api/factories/{fid}")
    assert r_detail.status_code == 200, r_detail.text
    detail = FactoryDetail.model_validate(r_detail.json())
    assert detail.factory_id == fid
    assert detail.machine_count > 0
    assert len(detail.machines) > 0

    # /api/factories/{id}/layout3d
    r_3d = client.get(f"/api/factories/{fid}/layout3d")
    assert r_3d.status_code == 200, r_3d.text
    layout3d = FactoryLayout3D.model_validate(r_3d.json())
    assert layout3d.factory_id == fid
    assert len(layout3d.instances) > 0
    assert len(layout3d.floors) >= 1

    # /api/factories/{id}/flow2d
    r_2d = client.get(f"/api/factories/{fid}/flow2d")
    assert r_2d.status_code == 200, r_2d.text
    flow2d = FactoryFlow2D.model_validate(r_2d.json())
    assert flow2d.factory_id == fid
    assert len(flow2d.nodes) > 0

    # PATCH /api/factories/{id}/override (mark legacy + custom name, then restore)
    r_ov = client.patch(
        f"/api/factories/{fid}/override",
        json={
            "custom_name": "QA Verified Microfactory",
            "is_legacy": True,
            "notes": "Integration test override",
        },
    )
    assert r_ov.status_code == 200, r_ov.text
    ov = FactoryOverrideResponse.model_validate(r_ov.json())
    assert ov.factory_id == fid
    assert ov.custom_name == "QA Verified Microfactory"
    assert ov.is_legacy is True

    # Confirm hide_legacy=true excludes it while hide_legacy=false includes renamed factory
    r_hidden = client.get("/api/factories?hide_legacy=true")
    assert r_hidden.status_code == 200, r_hidden.text
    hidden_ids = {f.factory_id for f in FactoryListResponse.model_validate(r_hidden.json()).factories}
    assert fid not in hidden_ids

    r_shown = client.get("/api/factories?hide_legacy=false")
    assert r_shown.status_code == 200, r_shown.text
    shown_by_id = {f.factory_id: f for f in FactoryListResponse.model_validate(r_shown.json()).factories}
    assert fid in shown_by_id
    assert shown_by_id[fid].name == "QA Verified Microfactory"
    assert shown_by_id[fid].is_legacy is True

    # Restore original non-legacy state so downstream tests see clean factories
    r_reset = client.patch(
        f"/api/factories/{fid}/override",
        json={
            "custom_name": None,
            "is_legacy": False,
            "notes": None,
        },
    )
    assert r_reset.status_code == 200, r_reset.text


def test_trains_stations_and_optimize_loop(integrated_env: IntegratedEnv) -> None:
    client = integrated_env.client

    # /api/trains
    r_trains = client.get("/api/trains")
    assert r_trains.status_code == 200, r_trains.text
    train_list = TrainListResponse.model_validate(r_trains.json())
    assert len(train_list.trains) == 34

    # /api/stations
    r_stations = client.get("/api/stations")
    assert r_stations.status_code == 200, r_stations.text
    st_list = StationListResponse.model_validate(r_stations.json())
    assert len(st_list.stations) == 78

    freight_platforms = [
        p
        for st in st_list.stations
        for p in st.platforms
        if p.platform_kind == "freight"
    ]
    assert len(freight_platforms) == 144
    assert sum(1 for p in freight_platforms if p.is_load_mode is True) == 67
    assert sum(1 for p in freight_platforms if p.is_load_mode is False) == 77

    # Pick a multi-stop train for detail + optimize-loop (cyclic and car_simulated)
    multi_stop = next(
        (t for t in train_list.trains if t.stop_count >= 3 and t.has_timetable),
        None,
    )
    assert multi_stop is not None

    r_td = client.get(f"/api/trains/{multi_stop.train_id}")
    assert r_td.status_code == 200, r_td.text
    td = TrainDetail.model_validate(r_td.json())
    assert td.train_id == multi_stop.train_id
    assert len(td.vehicles) == td.loco_count + td.wagon_count
    assert len(td.stops) == td.stop_count

    for mode in ("cyclic", "car_simulated"):
        r_opt = client.post(
            f"/api/trains/{multi_stop.train_id}/optimize-loop",
            json={"mode": mode},
        )
        assert r_opt.status_code == 200, f"optimize-loop ({mode}) failed: {r_opt.text}"
        opt = OptimizeLoopResponse.model_validate(r_opt.json())
        assert opt.train_id == multi_stop.train_id
        assert opt.mode == mode
        assert len(opt.current_order) == td.stop_count
        assert len(opt.optimized_order) == td.stop_count


def test_patch_preview_export_roundtrip_and_mark_tested(
    integrated_env: IntegratedEnv,
) -> None:
    client = integrated_env.client
    snap_id = integrated_env.latest_snapshot_id

    trains_resp = TrainListResponse.model_validate(client.get("/api/trains").json())
    stations_resp = StationListResponse.model_validate(client.get("/api/stations").json())

    # Select a non-docked train with >= 2 stops
    candidate_train = next(
        (
            t
            for t in trains_resp.trains
            if t.has_timetable and not t.is_docked and t.stop_count >= 2
        ),
        None,
    )
    assert candidate_train is not None
    train_detail = TrainDetail.model_validate(
        client.get(f"/api/trains/{candidate_train.train_id}").json()
    )

    # Select a non-docked freight platform that can flip safely
    candidate_platform = next(
        (
            p
            for st in stations_resp.stations
            for p in st.platforms
            if p.platform_kind == "freight"
            and p.can_flip_safely
            and not p.has_docked_actor
            and not p.is_load_unloading
            and p.is_load_mode is not None
        ),
        None,
    )
    assert candidate_platform is not None
    target_flip_mode = not candidate_platform.is_load_mode

    # Build a modified timetable: rotate stops by 1 and adjust stop 0 duration to 22.5s
    orig_stops = train_detail.stops
    rotated = list(orig_stops[1:]) + [orig_stops[0]]
    new_stops_payload = []
    for idx, stp in enumerate(rotated):
        d = stp.model_dump()
        d["stop_index"] = idx
        d["is_current_stop"] = False
        if idx == 0:
            d["docking_rule_set"]["dock_for_duration"] = 22.5
        new_stops_payload.append(d)

    operations = [
        {
            "op": "set_timetable",
            "train_id": train_detail.train_id,
            "stops": new_stops_payload,
        },
        {
            "op": "flip_platform_mode",
            "platform_actor_id": candidate_platform.actor_id,
            "target_is_load_mode": target_flip_mode,
        },
    ]

    # 1. POST /api/patch/preview
    r_prev = client.post(
        "/api/patch/preview",
        json={
            "source_snapshot_id": snap_id,
            "operations": operations,
            "allow_docked_override": False,
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    prev = PatchPreviewResponse.model_validate(r_prev.json())
    assert prev.can_export is True
    assert prev.blocking_errors == []
    assert prev.snapshot_drifted is False
    assert len(prev.diffs) >= 2
    assert train_detail.actor_id in prev.affected_trains
    assert candidate_platform.actor_id in prev.affected_platforms

    # 2. POST /api/patch/export (real surgical write into temp DATA_DIR/exports)
    r_exp = client.post(
        "/api/patch/export",
        json={
            "source_snapshot_id": snap_id,
            "output_save_name": "qa_integration_surgical_patch",
            "operations": operations,
            "allow_docked_override": False,
            "acknowledge_snapshot_drift": False,
        },
    )
    assert r_exp.status_code == 200, r_exp.text
    exp = PatchExportResponse.model_validate(r_exp.json())
    assert exp.verified is True
    assert exp.export_id > 0
    assert exp.local_client_tested is False
    assert len(exp.verification_checks) >= 1
    assert all(c.passed for c in exp.verification_checks)

    out_path = Path(exp.output_path)
    backup_path = Path(exp.backup_path)
    assert out_path.is_file()
    assert backup_path.is_file()
    # Must reside strictly inside our temp DATA_DIR (never live /mnt/unraid)
    assert str(out_path.resolve()).startswith(str(integrated_env.data_dir.resolve()))
    assert str(backup_path.resolve()).startswith(str(integrated_env.data_dir.resolve()))

    # 3. Independent round-trip parse verification on the exported .sav
    patched_world = SaveWorld.from_file(out_path)
    assert patched_world.header.save_name == "qa_integration_surgical_patch"
    assert patched_world.index.persistent_object_count == 112_106
    assert patched_world.index.eof_exact is True

    patched_trains = extract_trains(patched_world, include_inventories=False)
    pt = next((t for t in patched_trains if t.actor_id == train_detail.actor_id), None)
    assert pt is not None
    assert pt.timetable is not None
    assert len(pt.timetable.stops) == len(orig_stops)
    assert pt.timetable.stops[0].station_identifier_path == rotated[0].station_identifier_path
    assert abs(pt.timetable.stops[0].docking_rule_set.dock_for_duration - 22.5) < 1e-4

    patched_platforms = extract_train_platforms(patched_world, include_inventories=False)
    pp = next(
        (p for p in patched_platforms if p.actor_id == candidate_platform.actor_id),
        None,
    )
    assert pp is not None
    assert pp.is_in_load_mode is target_flip_mode

    # 4. GET /api/patch/exports, GET /api/patch/exports/{id}/download, and mark-tested
    r_exps = client.get("/api/patch/exports")
    assert r_exps.status_code == 200, r_exps.text
    exps_list = ExportAuditListResponse.model_validate(r_exps.json())
    assert any(rec.id == exp.export_id for rec in exps_list.exports)

    r_dl = client.get(f"/api/patch/exports/{exp.export_id}/download")
    assert r_dl.status_code == 200, r_dl.text
    assert r_dl.headers.get("content-type", "").startswith("application/octet-stream")
    assert "qa_integration_surgical_patch.sav" in r_dl.headers.get("content-disposition", "")
    assert r_dl.content == out_path.read_bytes()

    r_dl_404 = client.get("/api/patch/exports/999999/download")
    assert r_dl_404.status_code == 404

    r_mark = client.post(
        f"/api/patch/exports/{exp.export_id}/mark-tested",
        json={"tested": True, "notes": "Verified in integration test"},
    )
    assert r_mark.status_code == 200, r_mark.text
    marked = ExportAuditRecord.model_validate(r_mark.json())
    assert marked.id == exp.export_id
    assert marked.local_client_tested is True


def test_observability_suite_endpoints(integrated_env: IntegratedEnv) -> None:
    client = integrated_env.client

    # /api/balance (hide_legacy true & false) + /api/balance/{item}/locations
    r_bal = client.get("/api/balance?hide_legacy=true")
    assert r_bal.status_code == 200, r_bal.text
    bal = BalanceSheetResponse.model_validate(r_bal.json())
    assert len(bal.items) > 30

    r_bal_all = client.get("/api/balance?hide_legacy=false")
    assert r_bal_all.status_code == 200, r_bal_all.text
    BalanceSheetResponse.model_validate(r_bal_all.json())

    sample_item = bal.items[0].item_class
    r_loc = client.get(f"/api/balance/{sample_item}/locations")
    assert r_loc.status_code == 200, r_loc.text
    loc = ItemLocationsResponse.model_validate(r_loc.json())
    assert loc.item_class == sample_item

    # /api/power (no unsaved fuse_triggered field)
    r_pwr = client.get("/api/power")
    assert r_pwr.status_code == 200, r_pwr.text
    assert "fuse_triggered" not in r_pwr.text
    pwr = PowerGridResponse.model_validate(r_pwr.json())
    assert len(pwr.circuits) == 10
    assert pwr.total_capacity_mw > 0.0

    # /api/rails/diagnostics
    r_rails = client.get("/api/rails/diagnostics")
    assert r_rails.status_code == 200, r_rails.text
    rails = RailDiagnosticsResponse.model_validate(r_rails.json())
    assert rails.block_signals == 439
    assert rails.path_signals == 0
    assert rails.stations_count == 78
    assert rails.total_tracks > 100
    assert rails.total_length_m > 0.0

    # /api/macro-graph
    r_mg = client.get("/api/macro-graph?hide_legacy=true")
    assert r_mg.status_code == 200, r_mg.text
    mg = MacroGraphResponse.model_validate(r_mg.json())
    assert len(mg.nodes) > 0

    # /api/history/trends
    r_trends = client.get("/api/history/trends")
    assert r_trends.status_code == 200, r_trends.text
    trends = HistoryTrendsResponse.model_validate(r_trends.json())
    assert len(trends.points) == 2

    # /api/history/diff (older.sav -> latest.sav)
    r_diff = client.get(
        f"/api/history/diff?from_id={integrated_env.older_snapshot_id}"
        f"&to_id={integrated_env.latest_snapshot_id}"
    )
    assert r_diff.status_code == 200, r_diff.text
    diff = HistoryDiffResponse.model_validate(r_diff.json())
    assert diff.from_snapshot.id == integrated_env.older_snapshot_id
    assert diff.to_snapshot.id == integrated_env.latest_snapshot_id

    # /api/resources
    r_res = client.get("/api/resources")
    assert r_res.status_code == 200, r_res.text
    res = ResourcesAuditResponse.model_validate(r_res.json())
    assert res.total_nodes == 625
    assert len(res.nodes) == 625

    # /api/alerts & POST /api/alerts/{fp}/mute
    r_alerts = client.get("/api/alerts?hide_legacy=false&include_muted=false")
    assert r_alerts.status_code == 200, r_alerts.text
    alerts = AlertListResponse.model_validate(r_alerts.json())
    assert len(alerts.alerts) > 0

    fp = alerts.alerts[0].fingerprint
    r_mute = client.post(
        f"/api/alerts/{fp}/mute",
        json={"muted": True, "reason": "QA mute check", "duration_hours": 24},
    )
    assert r_mute.status_code == 200, r_mute.text
    mute_resp = AlertMuteResponse.model_validate(r_mute.json())
    assert mute_resp.fingerprint == fp
    assert mute_resp.muted is True

    # Verify muted alert is filtered out when include_muted=false and visible when true
    r_after_mute = client.get("/api/alerts?hide_legacy=false&include_muted=false")
    assert r_after_mute.status_code == 200, r_after_mute.text
    fps_unmuted = {
        a.fingerprint for a in AlertListResponse.model_validate(r_after_mute.json()).alerts
    }
    assert fp not in fps_unmuted

    r_with_muted = client.get("/api/alerts?hide_legacy=false&include_muted=true")
    assert r_with_muted.status_code == 200, r_with_muted.text
    by_fp = {
        a.fingerprint: a
        for a in AlertListResponse.model_validate(r_with_muted.json()).alerts
    }
    assert fp in by_fp
    assert by_fp[fp].muted is True

    # Unmute cleanly
    r_unmute = client.post(
        f"/api/alerts/{fp}/mute",
        json={"muted": False},
    )
    assert r_unmute.status_code == 200, r_unmute.text
    assert AlertMuteResponse.model_validate(r_unmute.json()).muted is False

    # /api/plan/compare
    r_plan = client.get("/api/plan/compare")
    assert r_plan.status_code == 200, r_plan.text
    plan = PlanCompareResponse.model_validate(r_plan.json())
    assert plan.plan_loaded is False

    # /api/plan/schema
    r_schema = client.get("/api/plan/schema")
    assert r_schema.status_code == 200, r_schema.text
    schema_body = r_schema.json()
    assert schema_body["schema_version"] == "1.0"
    assert schema_body["game_build"] == 588266
    assert isinstance(schema_body["schema"], dict)
    assert schema_body["schema"].get("type") == "object"
    assert isinstance(schema_body["conventions"], list)
    assert len(schema_body["conventions"]) >= 5
    assert isinstance(schema_body["example"], dict)
    # Example payload must pass strict JSON Schema validation and 1.2.6 catalog validation
    jsonschema.validate(instance=schema_body["example"], schema=schema_body["schema"])
    resolved_example = parse_and_validate_plan(
        schema_body["example"],
        catalog=integrated_env.runtime.catalog,
    )
    assert resolved_example.schema_version == "1.0"
    assert len(resolved_example.factories) >= 1


def test_terrain_map_upload_cache_bust_and_delete(integrated_env: IntegratedEnv) -> None:
    client = integrated_env.client

    # Minimal 1x1 PNG bytes
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )

    r_up1 = client.post(
        "/api/settings/terrain-map",
        files={"file": ("terrain.png", png_bytes, "image/png")},
    )
    assert r_up1.status_code == 200, r_up1.text
    body1 = r_up1.json()
    assert body1["image_url"].startswith("/api/settings/terrain-map/image?v=")
    assert body1["calibration"]["image_url"] == body1["image_url"]
    assert body1["calibration"]["enabled"] is True

    r_img = client.get("/api/settings/terrain-map/image")
    assert r_img.status_code == 200
    assert r_img.headers.get("cache-control") == "no-store"
    assert r_img.content == png_bytes

    # Reset back to built-in biome map via DELETE
    r_del = client.delete("/api/settings/terrain-map")
    assert r_del.status_code == 200, r_del.text
    del_cal = r_del.json()
    assert del_cal["image_url"] is None
    assert del_cal["enabled"] is True

    r_img_404 = client.get("/api/settings/terrain-map/image")
    assert r_img_404.status_code == 404


def test_selective_gzip_compresses_api_and_bypasses_sse(
    integrated_env: IntegratedEnv,
) -> None:
    client = integrated_env.client

    r_map = client.get("/api/world/map", headers={"Accept-Encoding": "gzip"})
    assert r_map.status_code == 200, r_map.text
    assert r_map.headers.get("content-encoding") == "gzip"
    WorldMapResponse.model_validate(r_map.json())

    r_sse = client.get("/api/events?once=true", headers={"Accept-Encoding": "gzip"})
    assert r_sse.status_code == 200, r_sse.text
    assert "content-encoding" not in r_sse.headers
    assert "text/event-stream" in r_sse.headers.get("content-type", "")
    assert "event: heartbeat" in r_sse.text
