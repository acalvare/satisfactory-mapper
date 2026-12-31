"""End-to-end tests for generalized `in_plan` / `plan_only` scope filtering and `clear_linked_plan`.

Runs against real local `data/test-saves/latest.sav` in an isolated temporary DATA_DIR.
Never touches /mnt/unraid/satisfactory/, /mnt/c/, or live saves.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.main import app
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AlertListResponse,
    BalanceSheetResponse,
    FactoryDetail,
    FactoryListResponse,
    FactoryOverrideResponse,
    MacroGraphResponse,
    PlanUploadResponse,
    TrainListResponse,
    TriageResponse,
    WorldMapResponse,
)


@pytest.fixture(scope="module")
def plan_scope_env(
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
):
    """Ingest real latest.sav into an isolated temp DATA_DIR."""
    data_dir = tmp_path_factory.mktemp("plan_scope_data")
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=data_dir,
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=None,
    )
    runtime = AppRuntime(settings=settings)
    runtime.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(runtime)
    client = TestClient(app)
    try:
        yield client, runtime
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()


def _pick_two_factories_with_trains(client: TestClient) -> tuple[dict, dict]:
    """Select 2 non-legacy factories from latest.sav that have attached stations visited by trains."""
    fac_resp = client.get("/api/factories", params={"hide_legacy": True})
    assert fac_resp.status_code == 200
    factories = fac_resp.json()["factories"]

    st_resp = client.get("/api/stations")
    assert st_resp.status_code == 200
    stations_by_id = {st["station_id"]: st for st in st_resp.json()["stations"]}

    candidates: list[dict] = []
    for fac in factories:
        attached = fac.get("attached_station_ids") or []
        has_train = any(
            bool((stations_by_id.get(sid) or {}).get("serving_train_ids"))
            for sid in attached
        )
        if attached and has_train:
            candidates.append(fac)
        if len(candidates) >= 2:
            break

    assert len(candidates) >= 2, "Expected at least 2 non-legacy factories with train-served stations in latest.sav"
    return candidates[0], candidates[1]


def test_plan_only_empty_baseline(plan_scope_env) -> None:
    client, _rt = plan_scope_env

    r_facs = client.get("/api/factories", params={"hide_legacy": True, "plan_only": False})
    assert r_facs.status_code == 200
    fac_list = FactoryListResponse.model_validate(r_facs.json())
    assert fac_list.plan_only is False
    assert fac_list.in_plan_factory_count == 0
    assert len(fac_list.factories) > 2
    assert all(not f.in_plan for f in fac_list.factories)

    r_facs_po = client.get("/api/factories", params={"hide_legacy": True, "plan_only": True})
    assert r_facs_po.status_code == 200
    fac_po = FactoryListResponse.model_validate(r_facs_po.json())
    assert fac_po.plan_only is True
    assert fac_po.in_plan_factory_count == 0
    assert fac_po.factories == []

    r_map_po = client.get("/api/world/map", params={"hide_legacy": True, "plan_only": True})
    assert r_map_po.status_code == 200
    wm_po = WorldMapResponse.model_validate(r_map_po.json())
    assert wm_po.plan_only is True
    assert wm_po.in_plan_factory_count == 0
    assert wm_po.factories == []
    assert wm_po.stations == []
    assert wm_po.trains == []
    assert wm_po.power_circuits == []

    r_trains_po = client.get("/api/trains", params={"plan_only": True})
    assert r_trains_po.status_code == 200
    tr_po = TrainListResponse.model_validate(r_trains_po.json())
    assert tr_po.plan_only is True
    assert tr_po.trains == []

    r_bal_po = client.get("/api/balance", params={"hide_legacy": True, "plan_only": True})
    assert r_bal_po.status_code == 200
    bal_po = BalanceSheetResponse.model_validate(r_bal_po.json())
    assert bal_po.plan_only is True
    assert bal_po.items == []

    r_mg_po = client.get("/api/macro-graph", params={"hide_legacy": True, "plan_only": True})
    assert r_mg_po.status_code == 200
    mg_po = MacroGraphResponse.model_validate(r_mg_po.json())
    assert mg_po.plan_only is True
    assert mg_po.nodes == []
    assert mg_po.edges == []

    r_alerts_po = client.get("/api/alerts", params={"hide_legacy": True, "plan_only": True})
    assert r_alerts_po.status_code == 200
    al_po = AlertListResponse.model_validate(r_alerts_po.json())
    assert al_po.plan_only is True
    assert al_po.alerts == []
    assert al_po.critical_count == 0
    assert al_po.warning_count == 0
    assert al_po.info_count == 0

    r_tri_po = client.get("/api/triage", params={"hide_legacy": True, "plan_only": True})
    assert r_tri_po.status_code == 200
    tri_po = TriageResponse.model_validate(r_tri_po.json())
    assert tri_po.plan_only is True
    assert tri_po.summary.raw_alert_count == 0
    assert tri_po.top_fixes == []

    r_md_po = client.get("/api/triage/markdown", params={"hide_legacy": True, "plan_only": True})
    assert r_md_po.status_code == 200
    assert "plan_only=True" in r_md_po.text
    assert "\u2014" not in r_md_po.text


def test_plan_only_scoping_end_to_end_and_clear_linked_plan(plan_scope_env) -> None:
    client, _rt = plan_scope_env
    fac1, fac2 = _pick_two_factories_with_trains(client)
    fid1 = fac1["factory_id"]
    fid2 = fac2["factory_id"]
    scoped_fids = {fid1, fid2}

    # Global baselines for comparison
    all_trains = TrainListResponse.model_validate(client.get("/api/trains").json())
    all_balance = BalanceSheetResponse.model_validate(
        client.get("/api/balance", params={"hide_legacy": True}).json()
    )
    all_alerts = AlertListResponse.model_validate(
        client.get("/api/alerts", params={"hide_legacy": True}).json()
    )

    # Link both factories to plan IDs (plus notes on fac1 to verify clear_linked_plan preserves other fields)
    p1 = client.patch(
        f"/api/factories/{fid1}/override",
        json={"linked_plan_id": "plan-alpha", "notes": "Keep this note"},
    )
    assert p1.status_code == 200, p1.text
    ov1 = FactoryOverrideResponse.model_validate(p1.json())
    assert ov1.linked_plan_id == "plan-alpha"
    assert ov1.notes == "Keep this note"

    p2 = client.patch(
        f"/api/factories/{fid2}/override",
        json={"linked_plan_id": "plan-beta"},
    )
    assert p2.status_code == 200, p2.text

    try:
        # 1. /api/factories (unfiltered vs plan_only=True)
        r_fac_all = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": True}).json()
        )
        assert r_fac_all.in_plan_factory_count == 2
        in_plan_ids_all = {f.factory_id for f in r_fac_all.factories if f.in_plan}
        assert in_plan_ids_all == scoped_fids

        r_fac_po = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert r_fac_po.plan_only is True
        assert r_fac_po.in_plan_factory_count == 2
        assert {f.factory_id for f in r_fac_po.factories} == scoped_fids
        assert all(f.in_plan for f in r_fac_po.factories)

        # Single factory detail carries in_plan=True
        det1 = FactoryDetail.model_validate(client.get(f"/api/factories/{fid1}").json())
        assert det1.in_plan is True
        assert det1.linked_plan_id == "plan-alpha"

        expected_station_ids = set(fac1["attached_station_ids"]) | set(fac2["attached_station_ids"])
        assert len(expected_station_ids) >= 2

        # 2. /api/world/map?plan_only=true
        wm_po = WorldMapResponse.model_validate(
            client.get("/api/world/map", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert wm_po.plan_only is True
        assert wm_po.in_plan_factory_count == 2
        assert {f.factory_id for f in wm_po.factories} == scoped_fids
        assert all(f.in_plan for f in wm_po.factories)
        assert {s.station_id for s in wm_po.stations} == expected_station_ids
        assert len(wm_po.trains) >= 1
        assert len(wm_po.trains) <= len(all_trains.trains)
        assert len(wm_po.power_circuits) >= 1
        scoped_train_ids = {t.train_id for t in wm_po.trains}
        scoped_circuit_ids = {c.circuit_id for c in wm_po.power_circuits}

        # 3. /api/trains?plan_only=true matches world/map scoped trains
        tr_po = TrainListResponse.model_validate(
            client.get("/api/trains", params={"plan_only": True}).json()
        )
        assert tr_po.plan_only is True
        assert {t.train_id for t in tr_po.trains} == scoped_train_ids

        # 4. /api/balance?plan_only=true scopes exclusively to the 2 factories
        bal_po = BalanceSheetResponse.model_validate(
            client.get("/api/balance", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert bal_po.plan_only is True
        assert len(bal_po.items) > 0
        assert len(bal_po.items) < len(all_balance.items)
        # Verify item locations drill-down with plan_only=true has no out-of-plan factories
        sample_item = bal_po.items[0].item_class
        loc_resp = client.get(
            f"/api/balance/{sample_item}/locations",
            params={"hide_legacy": True, "plan_only": True},
        )
        assert loc_resp.status_code == 200
        for loc in loc_resp.json()["locations"]:
            if loc["factory_id"] is not None:
                assert loc["factory_id"] in scoped_fids

        # 5. /api/macro-graph?plan_only=true
        mg_po = MacroGraphResponse.model_validate(
            client.get("/api/macro-graph", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert mg_po.plan_only is True
        assert {n.id for n in mg_po.nodes} == scoped_fids
        for edge in mg_po.edges:
            assert edge.source in scoped_fids
            assert edge.target in scoped_fids

        # 6. /api/alerts?plan_only=true
        al_po = AlertListResponse.model_validate(
            client.get("/api/alerts", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert al_po.plan_only is True
        assert len(al_po.alerts) <= len(all_alerts.alerts)
        for al in al_po.alerts:
            if al.category == "factory":
                assert (al.related_factory_id or al.entity_id) in scoped_fids
            elif al.category == "train":
                assert (al.related_train_id or al.entity_id) in scoped_train_ids
            elif al.category == "power":
                if al.related_circuit_id is not None:
                    assert al.related_circuit_id in scoped_circuit_ids
            elif al.category == "rail":
                assert (
                    (al.related_train_id in scoped_train_ids)
                    or (al.entity_id in expected_station_ids)
                )

        # 7. /api/triage?plan_only=true and /api/triage/markdown?plan_only=true
        tri_po = TriageResponse.model_validate(
            client.get("/api/triage", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert tri_po.plan_only is True
        s = tri_po.summary
        assert s.raw_alert_count == len(al_po.alerts)
        assert (
            s.raw_alert_count
            == s.action_required_count
            + s.collapsed_downstream_count
            + s.expected_backpressure_count
            + s.advisory_count
        )
        md_po = client.get(
            "/api/triage/markdown", params={"hide_legacy": True, "plan_only": True}
        )
        assert md_po.status_code == 200
        assert "plan_only=True" in md_po.text
        assert "\u2014" not in md_po.text

        # 8. Marking a linked factory is_legacy=True excludes it from in_plan
        p_leg = client.patch(f"/api/factories/{fid1}/override", json={"is_legacy": True})
        assert p_leg.status_code == 200
        ov_leg = FactoryOverrideResponse.model_validate(p_leg.json())
        assert ov_leg.is_legacy is True
        assert ov_leg.linked_plan_id == "plan-alpha"

        r_fac_leg = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": False, "plan_only": True}).json()
        )
        assert r_fac_leg.in_plan_factory_count == 1
        assert [f.factory_id for f in r_fac_leg.factories] == [fid2]
        det1_leg = FactoryDetail.model_validate(client.get(f"/api/factories/{fid1}").json())
        assert det1_leg.is_legacy is True
        assert det1_leg.in_plan is False

        # Restore is_legacy=False -> back in plan
        assert client.patch(f"/api/factories/{fid1}/override", json={"is_legacy": False}).status_code == 200
        r_fac_restored = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert {f.factory_id for f in r_fac_restored.factories} == scoped_fids

        # 9. clear_linked_plan=True cleanly unlinks while preserving notes
        p_clear1 = client.patch(
            f"/api/factories/{fid1}/override",
            json={"clear_linked_plan": True},
        )
        assert p_clear1.status_code == 200, p_clear1.text
        ov_clear1 = FactoryOverrideResponse.model_validate(p_clear1.json())
        assert ov_clear1.linked_plan_id is None
        assert ov_clear1.notes == "Keep this note"

        r_after_clear1 = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert r_after_clear1.in_plan_factory_count == 1
        assert [f.factory_id for f in r_after_clear1.factories] == [fid2]

        # Clear second factory as well
        p_clear2 = client.patch(
            f"/api/factories/{fid2}/override",
            json={"clear_linked_plan": True},
        )
        assert p_clear2.status_code == 200
        r_after_clear2 = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert r_after_clear2.in_plan_factory_count == 0
        assert r_after_clear2.factories == []
    finally:
        # Ensure clean state for subsequent tests
        client.patch(
            f"/api/factories/{fid1}/override",
            json={"is_legacy": False, "clear_linked_plan": True},
        )
        client.patch(
            f"/api/factories/{fid2}/override",
            json={"is_legacy": False, "clear_linked_plan": True},
        )


def test_plan_auto_match_marks_factory_in_plan(plan_scope_env) -> None:
    """Uploading factory-plan.v1.json auto-matches non-legacy factories into in_plan."""
    client, rt = plan_scope_env
    fac1, _fac2 = _pick_two_factories_with_trains(client)
    fid1 = fac1["factory_id"]

    # Build a realistic plan entry using fac1's primary output + centroid coords (and name hint)
    outputs_spec: list[dict] = []
    match_hints: dict = {
        "station_names": [fac1["name"]],
        "approx_coords_m": {
            "x": fac1["centroid_m"]["x"],
            "y": fac1["centroid_m"]["y"],
        },
        "radius_m": 250.0,
    }
    if fac1.get("outputs"):
        primary = fac1["outputs"][0]
        outputs_spec.append(
            {
                "item": primary["item_class"],
                "target_per_min": max(1.0, float(primary.get("rate_per_min") or 10.0)),
                "is_primary": True,
            }
        )
        match_hints["primary_output_item"] = primary["item_class"]

    plan_doc = {
        "schema_version": "1.0",
        "plan_name": "Auto-Match Scope Test Plan",
        "phase": 4,
        "factories": [
            {
                "plan_id": "auto-plan-fac-1",
                "name": "Auto Matched Target",
                "status": "built",
                "match_hints": match_hints,
                "outputs": outputs_spec,
            }
        ],
    }

    up_resp = client.post(
        "/api/settings/plan-file",
        files={"file": ("factory-plan.v1.json", json.dumps(plan_doc).encode("utf-8"), "application/json")},
    )
    assert up_resp.status_code == 200, up_resp.text
    up = PlanUploadResponse.model_validate(up_resp.json())
    assert up.plan_name == "Auto-Match Scope Test Plan"
    assert up.factories_count == 1

    try:
        cmp_resp = client.get("/api/plan/compare")
        assert cmp_resp.status_code == 200
        cmp_data = cmp_resp.json()
        assert cmp_data["plan_loaded"] is True
        assert cmp_data["factories"][0]["matched_factory_id"] == fid1
        assert cmp_data["factories"][0]["match_confidence"] != "manual"

        fac_po = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": True, "plan_only": True}).json()
        )
        assert fac_po.in_plan_factory_count >= 1
        assert fid1 in {f.factory_id for f in fac_po.factories}

        # Confirm marking auto-matched factory as legacy still excludes it from in_plan
        client.patch(f"/api/factories/{fid1}/override", json={"is_legacy": True})
        fac_po_leg = FactoryListResponse.model_validate(
            client.get("/api/factories", params={"hide_legacy": False, "plan_only": True}).json()
        )
        assert fid1 not in {f.factory_id for f in fac_po_leg.factories}
    finally:
        client.patch(f"/api/factories/{fid1}/override", json={"is_legacy": False})
        rt.plan = None
        if rt.custom_plan_path.is_file():
            rt.custom_plan_path.unlink()
        rt.invalidate_analysis_cache()
