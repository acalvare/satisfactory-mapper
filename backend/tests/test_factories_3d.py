"""Tests for factory clustering, recipe-traced flows, health classification,
3D layout synthesis, 2D logical flow DAG, and /api/factories routes.

Runs against the real read-only local copy `data/test-saves/latest.sav` and
never touches `/mnt/unraid/satisfactory/` or `/mnt/c/`.
"""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.analysis.factories import FactoryAnalysisResult, analyze_factories
from app.analysis.layout3d import (
    build_factory_flow2d,
    build_factory_layout3d,
    load_building_specs_3d,
)
from app.api import routes_factories
from app.config import Settings
from app.infra import auth as auth_mod
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.parser.save_model import SaveWorld


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@pytest.fixture(scope="module")
def building_specs() -> dict[str, Any]:
    return load_building_specs_3d()


@pytest.fixture(scope="module")
def latest_world(latest_sav_path: Path, tmp_path_factory: pytest.TempPathFactory) -> SaveWorld:
    cache_dir = tmp_path_factory.mktemp("sav_idx_cache")
    return SaveWorld.from_file(latest_sav_path, cache_dir=cache_dir)


@pytest.fixture(scope="module")
def real_analysis(latest_world: SaveWorld, catalog: GameCatalog) -> FactoryAnalysisResult:
    return analyze_factories(latest_world, catalog, hide_legacy=False)


# ---------------------------------------------------------------------------
# 1. Factory Clustering, Flow Tracing & Health Tests (Real latest.sav)
# ---------------------------------------------------------------------------


def test_real_save_microfactory_clustering_no_mega_merge(
    real_analysis: FactoryAnalysisResult,
) -> None:
    assert len(real_analysis.factories) >= 25
    assert len(real_analysis.summaries) == len(real_analysis.factories)

    total_machines = sum(f.machine_count for f in real_analysis.factories)
    max_cluster_machines = max(f.machine_count for f in real_analysis.factories)

    assert total_machines >= 1400
    # Guard against mega-cluster over-merge: no single cluster should swallow > 20% of all machines
    assert max_cluster_machines < total_machines * 0.20, (
        f"Largest cluster has {max_cluster_machines}/{total_machines} machines (over-merged)"
    )

    # Core reverse lookup maps must be populated
    assert len(real_analysis.machine_to_factory) >= total_machines
    assert len(real_analysis.station_to_factory) >= 40
    assert len(real_analysis.belt_item_map) >= 5000
    assert len(real_analysis.net_item_flows) == len(real_analysis.factories)


def test_real_save_detects_key_microfactory_areas(
    real_analysis: FactoryAnalysisResult,
) -> None:
    names_lower = [f.name.lower() for f in real_analysis.factories]
    all_output_names = {
        o.display_name.lower() for f in real_analysis.factories for o in f.outputs
    }

    # HMF area detected
    assert any("hmf" in n for n in names_lower) or "heavy modular frame" in all_output_names
    # Steel area detected (Steel Ingot / Steel Pipe / Steel Beam)
    assert any("steel" in n for n in names_lower)
    assert "steel ingot" in all_output_names or "steel pipe" in all_output_names
    # Rubber/Plastic oil refining area detected
    assert any("rubber" in n or "plastic" in n for n in names_lower)
    assert "plastic" in all_output_names and "rubber" in all_output_names


def test_net_boundary_flows_exclude_internal_transfers(
    real_analysis: FactoryAnalysisResult,
) -> None:
    for fac in real_analysis.factories:
        out_items = {o.item_class for o in fac.outputs}
        in_items = {i.item_class for i in fac.inputs}
        # An item cannot be simultaneously a net boundary input and a net boundary output
        assert out_items.isdisjoint(in_items), (
            f"Factory {fac.factory_id} has overlapping net inputs/outputs: {out_items & in_items}"
        )
        for rate in fac.outputs + fac.inputs:
            assert rate.rate_per_min >= 0.0
            assert rate.max_rate_per_min is not None and rate.max_rate_per_min > 0.0


def test_machine_health_and_fluid_units(real_analysis: FactoryAnalysisResult) -> None:
    statuses = {m.health_status for f in real_analysis.factories for m in f.machines}
    assert "healthy" in statuses
    assert "back_pressured" in statuses
    assert "starving" in statuses
    assert "standby" in statuses

    # Verify fluid inventory quantities are normalized to m3 (<= 500 m3 per machine slot, not raw liters)
    for fac in real_analysis.factories:
        for m in fac.machines:
            assert 0.0 <= m.efficiency_5m <= 100.0
            assert m.power_mw >= 0.0
            for entry in m.input_inventory + m.output_inventory:
                if entry.unit == "m3":
                    assert entry.quantity <= 500.0
                if entry.fill_pct is not None:
                    assert 0.0 <= entry.fill_pct <= 100.0


def test_unpowered_inferred_from_power_circuits(
    latest_world: SaveWorld, catalog: GameCatalog, real_analysis: FactoryAnalysisResult
) -> None:
    # Pick a non-paused production machine and inject it as unpowered via power_circuits
    target_machine = next(
        m
        for f in real_analysis.factories
        for m in f.machines
        if not m.is_paused and m.recipe_class
    )
    res = analyze_factories(
        latest_world,
        catalog,
        power_circuits={"unpowered_machine_ids": [target_machine.actor_id]},
    )
    found = next(
        m for f in res.factories for m in f.machines if m.actor_id == target_machine.actor_id
    )
    assert found.health_status == "unpowered"
    assert "unpowered_inferred" in found.inferred_flags


def test_legacy_auto_suggestion_and_hide_legacy_filter(
    latest_world: SaveWorld, catalog: GameCatalog, real_analysis: FactoryAnalysisResult
) -> None:
    legacy_factories = [f for f in real_analysis.factories if f.is_legacy]
    active_factories = [f for f in real_analysis.factories if not f.is_legacy]
    assert len(legacy_factories) >= 1
    assert len(active_factories) >= 20

    # Iron Plates (Legacy) and Iron Works (served by Obsolete train) should be flagged legacy
    legacy_names = {f.name.lower() for f in legacy_factories}
    assert any("iron plates" in n or "iron works" in n for n in legacy_names)

    filtered = analyze_factories(latest_world, catalog, hide_legacy=True)
    assert all(not f.is_legacy for f in filtered.factories)
    assert len(filtered.factories) == len(active_factories)


def test_factory_overrides_rename_legacy_merge_and_notes(
    latest_world: SaveWorld, catalog: GameCatalog, real_analysis: FactoryAnalysisResult
) -> None:
    f1 = real_analysis.factories[0]
    f2 = real_analysis.factories[1]
    f3 = real_analysis.factories[2]

    overrides = {
        f1.factory_id: {
            "custom_name": "Primary Refining Hub",
            "is_legacy": False,
            "linked_plan_id": "mf-refining-01",
            "notes": "Verified custom override.",
        },
        f2.factory_id: {
            "merged_into_key": f1.factory_id,
        },
        f3.factory_id: {
            "is_legacy": True,
        },
    }

    res = analyze_factories(latest_world, catalog, overrides=overrides, hide_legacy=False)
    merged = res.get_factory(f1.factory_id)
    assert merged is not None
    assert merged.name == "Primary Refining Hub"
    assert merged.custom_name == "Primary Refining Hub"
    assert merged.linked_plan_id == "mf-refining-01"
    assert merged.notes == "Verified custom override."
    assert merged.machine_count == f1.machine_count + f2.machine_count
    assert res.get_factory(f2.factory_id) is None

    f3_after = res.get_factory(f3.factory_id)
    assert f3_after is not None and f3_after.is_legacy is True


# ---------------------------------------------------------------------------
# 2. 3D Factory Layout & 2D Logical Flow DAG Tests (Real latest.sav)
# ---------------------------------------------------------------------------


def _find_hmf_factory_id(analysis: FactoryAnalysisResult) -> str:
    for fac in analysis.factories:
        if "hmf" in fac.name.lower():
            return fac.factory_id
    return analysis.factories[0].factory_id


def test_build_factory_layout3d_real_save(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    building_specs: dict[str, Any],
    real_analysis: FactoryAnalysisResult,
) -> None:
    hmf_id = _find_hmf_factory_id(real_analysis)
    layout = build_factory_layout3d(
        latest_world,
        catalog,
        building_specs,
        hmf_id,
        real_analysis,
        snapshot_id=7,
    )

    assert layout.snapshot_id == 7
    assert layout.factory_id == hmf_id
    assert len(layout.floors) >= 2
    # Floor levels must start at 0.0 and strictly increase with clean labels
    assert layout.floors[0].level_index == 0
    assert layout.floors[0].z_m == 0.0
    for a, b in zip(layout.floors, layout.floors[1:]):
        assert b.z_m > a.z_m
        assert "-0m" not in a.label and "-0m" not in b.label

    assert len(layout.instances) >= real_analysis.get_factory(hmf_id).machine_count  # type: ignore[union-attr]
    for inst in layout.instances:
        assert all(math.isfinite(v) for v in inst.pos_m)
        assert all(math.isfinite(v) for v in inst.quat)
        assert all(d > 0.0 for d in inst.size_m)
        assert 0 <= inst.floor_index < len(layout.floors)

    # Splines (belts/pipes) must have valid Hermite control points and traced items
    assert len(layout.splines) >= 50
    traced_splines = [s for s in layout.splines if s.traced_item_class is not None]
    assert len(traced_splines) >= len(layout.splines) * 0.5
    for sp in layout.splines:
        assert len(sp.control_points) >= 2
        assert sp.max_rate >= 60.0
        for cp in sp.control_points:
            assert all(math.isfinite(v) for v in cp.pos_m)
            assert all(math.isfinite(v) for v in cp.arrive_tangent_m)
            assert all(math.isfinite(v) for v in cp.leave_tangent_m)

    # Lifts must have valid vertical paths from mTopTransform
    assert len(layout.lifts) >= 10
    vertical_lifts = [
        lf for lf in layout.lifts if abs(lf.top_m[1] - lf.bottom_m[1]) > 0.5
    ]
    assert len(vertical_lifts) >= 10

    # Bounds sanity & item legend populated
    assert layout.bounds_m.min_x <= layout.bounds_m.max_x
    assert layout.bounds_m.min_y <= layout.bounds_m.max_y
    assert layout.bounds_m.min_z <= layout.bounds_m.max_z
    assert len(layout.item_legend) >= 3

    with pytest.raises(KeyError):
        build_factory_layout3d(
            latest_world, catalog, building_specs, "fac-does-not-exist", real_analysis
        )


def test_fac_modular_frame_sushi_boundary_cap_and_smart_splitters(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    building_specs: dict[str, Any],
    real_analysis: FactoryAnalysisResult,
) -> None:
    layout = build_factory_layout3d(
        latest_world,
        catalog,
        building_specs,
        "fac-modular-frame",
        real_analysis,
        snapshot_id=7,
    )

    # 1. Multi-item / sushi boundary cap from Automated Wiring Bay 3 UNLOAD
    aw_caps = [
        cap
        for cap in layout.boundary_caps
        if cap.flow_role == "source" and "Automated Wiring" in cap.label
    ]
    assert len(aw_caps) >= 1, f"Expected Automated Wiring incoming cap, got {layout.boundary_caps}"
    aw_cap = aw_caps[0]
    assert aw_cap.is_mixed is True
    assert aw_cap.station_bay_label == "Bay 3 UNLOAD"
    item_names = [i.item_name for i in aw_cap.items]
    assert "Iron Plate" in item_names
    assert "Steel Pipe" in item_names
    assert "Automated Wiring" in aw_cap.label
    assert "Bay 3 UNLOAD" in aw_cap.label
    assert "Iron Plate" in aw_cap.label and "Steel Pipe" in aw_cap.label
    assert " + " in aw_cap.label
    # Backwards-compatible scalar fields populated from items[0]
    assert aw_cap.item_class == aw_cap.items[0].item_class
    assert aw_cap.item_name == aw_cap.items[0].item_name
    assert aw_cap.item_color == aw_cap.items[0].color

    # Non-mixed distant extractor cap remains single-item with no station bay label
    copper_caps = [cap for cap in layout.boundary_caps if "Copper Ore" in cap.label]
    assert len(copper_caps) >= 1
    assert copper_caps[0].is_mixed is False
    assert copper_caps[0].station_bay_label is None

    # 2. Smart Splitters 2146246818 (Iron Plate + Overflow) and 2146246798 (Steel Pipe + Overflow)
    inst_by_suffix = {inst.actor_id.rsplit("_", 1)[-1]: inst for inst in layout.instances}
    sp_iron = inst_by_suffix.get("2146246818")
    sp_steel = inst_by_suffix.get("2146246798")
    assert sp_iron is not None, "Smart Splitter 2146246818 missing from fac-modular-frame layout3d"
    assert sp_steel is not None, "Smart Splitter 2146246798 missing from fac-modular-frame layout3d"

    assert sp_iron.is_smart_splitter is True
    assert len(sp_iron.sort_rules) == 3
    iron_by_dir = {r.direction: r for r in sp_iron.sort_rules}
    assert iron_by_dir["Center"].output_index == 0
    assert iron_by_dir["Center"].item_name == "Overflow"
    assert iron_by_dir["Center"].is_special is True
    assert iron_by_dir["Right"].output_index == 1
    assert iron_by_dir["Right"].item_name == "Iron Plate"
    assert iron_by_dir["Right"].is_special is False
    assert iron_by_dir["Left"].output_index == 2
    assert iron_by_dir["Left"].item_name == "None"
    assert iron_by_dir["Left"].is_special is True

    assert sp_steel.is_smart_splitter is True
    assert len(sp_steel.sort_rules) == 3
    steel_by_dir = {r.direction: r for r in sp_steel.sort_rules}
    assert steel_by_dir["Center"].output_index == 0
    assert steel_by_dir["Center"].item_name == "Overflow"
    assert steel_by_dir["Center"].is_special is True
    assert steel_by_dir["Right"].output_index == 1
    assert steel_by_dir["Right"].item_name == "Steel Pipe"
    assert steel_by_dir["Right"].is_special is False
    assert steel_by_dir["Left"].output_index == 2
    assert steel_by_dir["Left"].item_name == "None"
    assert steel_by_dir["Left"].is_special is True

    # Regular splitters are not flagged as smart splitters
    regular_splitters = [
        inst
        for inst in layout.instances
        if inst.building_class == "Build_ConveyorAttachmentSplitter_C"
    ]
    assert len(regular_splitters) >= 1
    assert all(not s.is_smart_splitter and not s.sort_rules for s in regular_splitters)


def test_build_factory_flow2d_real_save(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    real_analysis: FactoryAnalysisResult,
) -> None:
    hmf_id = _find_hmf_factory_id(real_analysis)
    flow = build_factory_flow2d(
        latest_world, catalog, hmf_id, real_analysis, snapshot_id=7
    )

    assert flow.snapshot_id == 7
    assert flow.factory_id == hmf_id
    assert len(flow.nodes) >= 3
    assert len(flow.edges) >= 2

    node_ids = [n.id for n in flow.nodes]
    assert len(node_ids) == len(set(node_ids)), "Flow2D node IDs must be unique"
    node_id_set = set(node_ids)

    kinds = {n.kind for n in flow.nodes}
    assert "recipe_stage" in kinds
    assert ("input" in kinds) or ("station" in kinds)

    for edge in flow.edges:
        assert edge.source in node_id_set
        assert edge.target in node_id_set
        assert edge.source != edge.target
        assert edge.theoretical_rate_per_min >= 0.0
        assert edge.live_rate_per_min >= 0.0


# ---------------------------------------------------------------------------
# 3. FastAPI Routes & SQLite Override Integration Tests
# ---------------------------------------------------------------------------


def test_factory_routes_live_runtime_and_auth(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    building_specs: dict[str, Any],
    real_analysis: FactoryAnalysisResult,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Database(tmp_path / "test_factories.db")
    fake_rt = SimpleNamespace(
        world=latest_world,
        catalog=catalog,
        db=db,
        active_snapshot_id=42,
        active_snapshot_meta={"save_hash": latest_world.md5_hex},
        building_specs_3d=building_specs,
        factories=real_analysis,
        power=None,
        invalidate_analysis_cache=lambda: setattr(fake_rt, "factories", None),
    )

    monkeypatch.setattr(routes_factories, "_get_live_runtime", lambda: fake_rt)
    monkeypatch.setattr(routes_factories, "_get_runtime_db", lambda: db)

    test_app = FastAPI()
    test_app.include_router(routes_factories.router)

    # Enforce API key on PATCH override route
    secured_settings = Settings(bind_host="127.0.0.1", mapper_api_key="test-secret-key")
    test_app.dependency_overrides[routes_factories._require_write_auth] = (
        auth_mod.make_api_key_dependency(lambda: secured_settings)
    )

    client = TestClient(test_app)

    # 1. List factories (hide_legacy=true vs false)
    r_active = client.get("/api/factories?hide_legacy=true")
    assert r_active.status_code == 200
    body_active = r_active.json()
    assert body_active["snapshot_id"] == 42
    assert body_active["hide_legacy"] is True
    assert len(body_active["factories"]) >= 20
    assert all(not f["is_legacy"] for f in body_active["factories"])

    r_all = client.get("/api/factories?hide_legacy=false")
    assert r_all.status_code == 200
    assert len(r_all.json()["factories"]) > len(body_active["factories"])

    target_id = body_active["factories"][0]["factory_id"]

    # 2. Detail, 3D layout, 2D flow
    r_det = client.get(f"/api/factories/{target_id}")
    assert r_det.status_code == 200
    assert r_det.json()["factory_id"] == target_id
    assert len(r_det.json()["machines"]) >= 1

    r_3d = client.get(f"/api/factories/{target_id}/layout3d")
    assert r_3d.status_code == 200
    assert len(r_3d.json()["floors"]) >= 1
    assert len(r_3d.json()["instances"]) >= 1

    r_2d = client.get(f"/api/factories/{target_id}/flow2d")
    assert r_2d.status_code == 200
    assert len(r_2d.json()["nodes"]) >= 1

    # 3. 404 on unknown factory
    assert client.get("/api/factories/fac-unknown-999").status_code == 404
    assert client.get("/api/factories/fac-unknown-999/layout3d").status_code == 404
    assert client.get("/api/factories/fac-unknown-999/flow2d").status_code == 404

    # 4. PATCH override requires API key and persists into SQLite
    r_unauth = client.patch(
        f"/api/factories/{target_id}/override",
        json={"custom_name": "Renamed Via API", "notes": "Test note"},
    )
    assert r_unauth.status_code == 401

    r_patch = client.patch(
        f"/api/factories/{target_id}/override",
        headers={"X-API-Key": "test-secret-key"},
        json={
            "custom_name": "Renamed Via API",
            "linked_plan_id": "mf-test-01",
            "notes": "Test note",
        },
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["custom_name"] == "Renamed Via API"
    assert db.get_factory_override(target_id)["custom_name"] == "Renamed Via API"  # type: ignore[index]
    # Cache should have been invalidated so re-fetch picks up the persisted custom name
    assert fake_rt.factories is None
    r_det_after = client.get(f"/api/factories/{target_id}")
    assert r_det_after.status_code == 200
    assert r_det_after.json()["name"] == "Renamed Via API"
