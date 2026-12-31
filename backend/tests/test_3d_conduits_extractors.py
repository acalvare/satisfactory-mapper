"""Tests for intermediate conduit connectors/passthroughs, post-clustering local
extractors, multi-hop 3D conduit traversal, fittings, boundary caps, station
overlays, recipe banks, machine port I/O, and 2D flow extractor source nodes.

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
from app.analysis.rail_graph import build_rail_graph
from app.analysis.trains import analyze_trains
from app.api import routes_factories
from app.infra.catalog import GameCatalog
from app.parser.domain_extract import extract_factory_domain
from app.parser.save_model import SaveWorld
from app.schemas import FactoryDetail, FactoryLayout3D


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@pytest.fixture(scope="module")
def building_specs() -> dict[str, Any]:
    return load_building_specs_3d()


@pytest.fixture(scope="module")
def latest_world(latest_sav_path: Path, tmp_path_factory: pytest.TempPathFactory) -> SaveWorld:
    cache_dir = tmp_path_factory.mktemp("sav_idx_3d_cache")
    return SaveWorld.from_file(latest_sav_path, cache_dir=cache_dir)


@pytest.fixture(scope="module")
def real_analysis(latest_world: SaveWorld, catalog: GameCatalog) -> FactoryAnalysisResult:
    return analyze_factories(latest_world, catalog, hide_legacy=False)


@pytest.fixture(scope="module")
def real_trains(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    real_analysis: FactoryAnalysisResult,
) -> Any:
    rg = build_rail_graph(latest_world)
    return analyze_trains(latest_world, catalog, rg, factories_result=real_analysis)


def _find_factory(analysis: FactoryAnalysisResult, needle: str) -> FactoryDetail:
    low = needle.lower()
    for fac in analysis.all_factories:
        if low in fac.name.lower() or low == fac.factory_id.lower():
            return fac
    raise AssertionError(f"Factory matching {needle!r} not found")


# ---------------------------------------------------------------------------
# 1. Domain Extraction of Intermediate Connectors & Passthroughs
# ---------------------------------------------------------------------------


def test_extract_factory_domain_connectors_and_passthroughs(
    latest_world: SaveWorld,
) -> None:
    domain = extract_factory_domain(latest_world, include_inventories=False)
    assert len(domain.connectors) >= 1000

    subkinds = {c.subkind for c in domain.connectors}
    categories = {c.category for c in domain.connectors}
    short_classes = {c.short_class for c in domain.connectors}

    assert "pipe_junction" in subkinds
    assert "pipe_pump_valve" in subkinds
    assert "passthrough_hole" in subkinds
    assert categories == {"connector", "passthrough"}
    assert "Build_PipelineJunction_Cross_C" in short_classes
    assert "Build_PipelinePumpMk2_C" in short_classes
    assert "Build_Valve_C" in short_classes

    for conn in domain.connectors[:50]:
        assert conn.actor_id
        assert conn.class_path
        assert len(conn.pos_cm) == 3 and all(math.isfinite(v) for v in conn.pos_cm)
        assert len(conn.quat) == 4 and all(math.isfinite(v) for v in conn.quat)


# ---------------------------------------------------------------------------
# 2. Post-Clustering Local & Shared Extractors (Clustering Cuts Preserved)
# ---------------------------------------------------------------------------


def test_rubber_plastic_and_shared_extractors_post_clustering(
    real_analysis: FactoryAnalysisResult,
) -> None:
    # Verify 2D clustering cuts remain intact (no mega-merge)
    total_machines = sum(f.machine_count for f in real_analysis.all_factories)
    max_machines = max(f.machine_count for f in real_analysis.all_factories)
    assert len(real_analysis.all_factories) >= 70
    assert max_machines < total_machines * 0.20

    # Rubber & Plastic factory must list both Crude Oil and Water extractors
    rp = _find_factory(real_analysis, "fac-rubber-plastic")
    assert len(rp.extractors) >= 10
    assert real_analysis.factory_extractors.get(rp.factory_id) == rp.extractors

    res_names = {e.resource_name for e in rp.extractors}
    bldg_classes = {e.building_class for e in rp.extractors}
    assert "Crude Oil" in res_names
    assert "Water" in res_names
    assert "Build_OilPump_C" in bldg_classes
    assert "Build_WaterPump_C" in bldg_classes

    for ext in rp.extractors:
        assert ext.clock_pct > 0.0
        assert 0.0 <= ext.live_efficiency <= 100.0
        assert ext.power_mw >= 0.0
        assert ext.distance_m > 0.0
        assert math.isfinite(ext.pos_m.x)
        if ext.building_class == "Build_WaterPump_C":
            assert ext.rate_inferred is False
        elif ext.purity == "unknown":
            assert ext.rate_inferred is True

    # Shared extractors (Cooling System & Fused Modular Frame share Nitrogen Gas well)
    cs = _find_factory(real_analysis, "fac-cooling-system")
    fmf = _find_factory(real_analysis, "fac-fused-modular-frame")
    shared_cs = [e for e in cs.extractors if e.shared_factory_count >= 2]
    shared_fmf = [e for e in fmf.extractors if e.shared_factory_count >= 2]
    assert len(shared_cs) >= 1
    assert len(shared_fmf) >= 1
    assert {e.actor_id for e in shared_cs} & {e.actor_id for e in shared_fmf}


# ---------------------------------------------------------------------------
# 3. Multi-Hop 3D Conduits, Fittings, Boundary Caps, Stations, Banks & Port I/O
# ---------------------------------------------------------------------------


def test_layout3d_multihop_conduits_fittings_caps_stations_banks_and_port_io(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    building_specs: dict[str, Any],
    real_analysis: FactoryAnalysisResult,
    real_trains: Any,
) -> None:
    rp = _find_factory(real_analysis, "fac-rubber-plastic")
    layout = build_factory_layout3d(
        latest_world,
        catalog,
        building_specs,
        rp.factory_id,
        real_analysis,
        snapshot_id=9,
        trains_res=real_trains,
    )

    # Fittings emitted with expected categories
    cats = {inst.category for inst in layout.instances}
    assert "pipe_junction" in cats
    assert "pipe_pump_valve" in cats
    assert "passthrough_hole" in cats
    assert "extractor" in cats

    junctions = [i for i in layout.instances if i.category == "pipe_junction"]
    assert len(junctions) >= 100
    assert any(j.output_item_class is not None and j.output_item_color is not None for j in junctions)

    # Multi-hop pipe traversal bridges > 800 pipes, all traced with fluid colors
    pipes = [s for s in layout.splines if s.kind == "pipe"]
    assert len(pipes) >= 800
    traced_pipes = [s for s in pipes if s.traced_item_class is not None]
    assert len(traced_pipes) == len(pipes)

    # Never leaks another factory's production machines into instances
    for inst in layout.instances:
        owner = real_analysis.machine_to_factory.get(inst.actor_id)
        if owner is not None and owner != rp.factory_id:
            assert inst.category not in ("manufacturer", "variable_manufacturer", "generator")

    # Machine port I/O populated on production machines, with starved & full statuses detected
    prod_insts = [i for i in layout.instances if i.category == "manufacturer"]
    assert len(prod_insts) >= 50
    with_io = [i for i in prod_insts if i.inputs_io and i.outputs_io and i.output_item_class]
    assert len(with_io) >= 50
    assert any(io.status == "starving" for i in prod_insts for io in i.inputs_io)
    assert any(io.status == "full" for i in layout.instances for io in i.outputs_io)

    # Station 3D overlays populated with bays, connected_spline_ids, visiting trains
    assert len(layout.stations_3d) >= 1
    st0 = layout.stations_3d[0]
    assert st0.concise_label
    assert len(st0.pos_m) == 3
    assert len(st0.quat) == 4
    assert st0.total_live_rate_per_min > 0.0
    assert len(st0.visiting_trains) >= 1
    assert all(len(vt.consist_slots) >= 2 for vt in st0.visiting_trains)
    assert len(st0.bays) >= 2
    assert any(len(b.connected_spline_ids) >= 1 for b in st0.bays)
    assert any(b.item_class is not None and b.item_color is not None for b in st0.bays)

    # Recipe banks spatially clustered with clean summaries (including generator fuel rate)
    assert len(layout.recipe_banks) >= 3
    for bank in layout.recipe_banks:
        assert bank.machine_count >= 1
        assert len(bank.pos_m) == 3
        assert bank.input_summary
        assert bank.output_summary
    gen_banks = [b for b in layout.recipe_banks if "Generator" in b.building_name]
    assert gen_banks and "0/0" not in gen_banks[0].input_summary

    # Boundary caps emitted for distant (>250m) Crude Oil extractors
    assert len(layout.boundary_caps) >= 1
    oil_caps = [c for c in layout.boundary_caps if c.flow_role == "source" and c.kind == "pipe"]
    assert len(oil_caps) >= 1
    for cap in oil_caps:
        assert "Crude Oil" in cap.label
        assert len(cap.pos_m) == 3
        assert len(cap.direction) == 3
        mag = math.sqrt(sum(d * d for d in cap.direction))
        assert 0.99 <= mag <= 1.01


def test_layout3d_hmf_platform_belts_caps_and_aluminum_docked_train(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    building_specs: dict[str, Any],
    real_analysis: FactoryAnalysisResult,
    real_trains: Any,
) -> None:
    # HMF: multi-hop platform belts + floor holes + distant miner & sink & external factory caps
    hmf = _find_factory(real_analysis, "fac-heavy-modular-frame")
    hmf_layout = build_factory_layout3d(
        latest_world,
        catalog,
        building_specs,
        hmf.factory_id,
        real_analysis,
        trains_res=real_trains,
    )
    belts = [s for s in hmf_layout.splines if s.kind == "belt"]
    traced_belts = [s for s in belts if s.traced_item_class is not None]
    assert len(belts) >= 250
    assert len(traced_belts) >= 230
    assert any(i.category == "passthrough_hole" for i in hmf_layout.instances)
    hmf_prods = [i for i in hmf_layout.instances if i.category == "manufacturer"]
    assert any(io.status == "starving" for i in hmf_prods for io in i.inputs_io)
    assert any(io.status == "full" for i in hmf_prods for io in i.outputs_io)

    cap_labels = [c.label for c in hmf_layout.boundary_caps]
    assert any("Iron Ore" in lbl for lbl in cap_labels)
    assert any("AWESOME Sink" in lbl for lbl in cap_labels)

    # Aluminum Ingot: docked train on station_3d + 100% traced belts & pipes
    alu = _find_factory(real_analysis, "fac-aluminum-ingot")
    alu_layout = build_factory_layout3d(
        latest_world,
        catalog,
        building_specs,
        alu.factory_id,
        real_analysis,
        trains_res=real_trains,
    )
    assert len(alu_layout.stations_3d) == 1
    assert alu_layout.stations_3d[0].docked_train_id is not None
    assert any(vt.is_docked for vt in alu_layout.stations_3d[0].visiting_trains)


# ---------------------------------------------------------------------------
# 4. 2D Flow DAG Extractor Source Nodes & FastAPI Route Wiring
# ---------------------------------------------------------------------------


def test_flow2d_emits_attached_extractor_source_nodes(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    real_analysis: FactoryAnalysisResult,
) -> None:
    rp = _find_factory(real_analysis, "fac-rubber-plastic")
    flow = build_factory_flow2d(latest_world, catalog, rp.factory_id, real_analysis, snapshot_id=9)

    ext_nodes = [n for n in flow.nodes if n.id.startswith("ext-")]
    assert len(ext_nodes) == 2
    ext_labels = " | ".join(n.label for n in ext_nodes)
    assert "Crude Oil" in ext_labels
    assert "Water" in ext_labels
    assert all(n.kind == "input" for n in ext_nodes)

    # Extractor nodes must feed recipe stages and must not generate fake raw output nodes
    ext_ids = {n.id for n in ext_nodes}
    assert any(e.source in ext_ids for e in flow.edges)
    out_ids = {n.id for n in flow.nodes if n.id.startswith("out-")}
    assert "out-desc-water-c" not in out_ids
    assert "out-desc-liquidoil-c" not in out_ids


def test_routes_factories_exposes_extractors_and_trains_wired_layout3d(
    latest_world: SaveWorld,
    catalog: GameCatalog,
    building_specs: dict[str, Any],
    real_analysis: FactoryAnalysisResult,
    real_trains: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_rt = SimpleNamespace(
        world=latest_world,
        catalog=catalog,
        db=None,
        active_snapshot_id=12,
        active_snapshot_meta={"save_hash": latest_world.md5_hex},
        building_specs_3d=building_specs,
        factories=real_analysis,
        power=None,
        get_trains=lambda: real_trains,
    )
    monkeypatch.setattr(routes_factories, "_get_live_runtime", lambda: fake_rt)

    test_app = FastAPI()
    test_app.include_router(routes_factories.router)
    client = TestClient(test_app)

    r_det = client.get("/api/factories/fac-rubber-plastic")
    assert r_det.status_code == 200
    det = FactoryDetail.model_validate(r_det.json())
    assert len(det.extractors) >= 10

    r_3d = client.get("/api/factories/fac-rubber-plastic/layout3d")
    assert r_3d.status_code == 200
    lay = FactoryLayout3D.model_validate(r_3d.json())
    assert len(lay.stations_3d) >= 1
    assert len(lay.recipe_banks) >= 3
    assert len(lay.boundary_caps) >= 1
