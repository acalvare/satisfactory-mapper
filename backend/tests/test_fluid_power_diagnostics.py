"""Tests for Fluid Manifold Diagnostics (Sloshing, Mk.1 Bottleneck, Headlift),
Isolated Dead-Circuit Fuel-Burning Generators, Feedstock-Capped Fuel Budgets,
3D Fix Overlays, Triage Collapse, and API Endpoints.

Operates on local read-only data/test-saves/latest.sav with isolated temporary
directories plus deterministic synthetic graph tests.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.analysis.fluid_diagnostics import (
    analyze_fluid_and_power_diagnostics,
    analyze_fluid_networks,
    analyze_isolated_generators,
)
from app.analysis.power import PowerAnalysisResult, analyze_power
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.main import app
from app.parser.domain_extract import (
    ConduitConnectorData,
    FactoryBuildingData,
    InventoryItemData,
    PipeConnectionData,
    PipeData,
    PipeNetworkData,
    PowerInfoData,
)
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AlertListResponse,
    FactoryDetail,
    FactoryLayout3D,
    PowerCircuitDetail,
    PowerGridResponse,
    TriageResponse,
)


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@pytest.fixture(scope="module")
def live_env(
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
):
    """Ingest real latest.sav into an isolated temp DATA_DIR."""
    data_dir = tmp_path_factory.mktemp("fluid_power_diag_data")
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


# ---------------------------------------------------------------------------
# 1. Real latest.sav: Diagnostic 1 (Fluid Manifold Sloshing + Zero False Mk.1)
# ---------------------------------------------------------------------------


def test_real_save_detects_all_6_sloshing_oil_manifolds_and_zero_false_mk1(live_env) -> None:
    _client, rt = live_env
    facs = rt.get_factories(hide_legacy=False)
    pwr = rt.get_power()
    diag_res = analyze_fluid_and_power_diagnostics(facs, pwr, catalog=rt.catalog)

    slosh_by_net = {
        d.pipe_network_id: d
        for d in diag_res.fluid_diagnostics
        if d.code == "FLUID_MANIFOLD_SLOSHING"
    }
    mk1_nets = [
        d.pipe_network_id
        for d in diag_res.fluid_diagnostics
        if d.code == "MK1_PIPE_BOTTLENECK"
    ]
    headlift_nets = [
        d.pipe_network_id
        for d in diag_res.fluid_diagnostics
        if d.code == "HEADLIFT_DEFICIT"
    ]

    # Exact 6 sloshing Crude Oil networks on latest.sav
    expected_slosh_nets = {209, 208, 205, 112, 123, 133}
    assert set(slosh_by_net.keys()) == expected_slosh_nets

    # Zero false Mk.1 bottlenecks (especially #123's 6 stubs and #168's 10 leaf drops)
    assert mk1_nets == []
    assert 123 not in mk1_nets
    assert 168 not in mk1_nets
    assert headlift_nets == []

    # Verify exact factory assignments
    for nid in (209, 208, 205):
        assert slosh_by_net[nid].factory_id == "fac-rubber-plastic"
        assert slosh_by_net[nid].overlay_id == f"sloshing:net-{nid}"
        assert slosh_by_net[nid].demand_m3_min == pytest.approx(600.0, abs=1.0)
        assert slosh_by_net[nid].min_cut_cap_m3_min == pytest.approx(600.0, abs=1.0)
        assert len(slosh_by_net[nid].consumer_hops) == 20

    for nid in (112, 123, 133):
        assert slosh_by_net[nid].factory_id == "fac-rubber-plastic-1700_2100"
        assert slosh_by_net[nid].overlay_id == f"sloshing:net-{nid}"
        assert slosh_by_net[nid].demand_m3_min == pytest.approx(600.0, abs=1.0)
        assert slosh_by_net[nid].min_cut_cap_m3_min == pytest.approx(600.0, abs=1.0)
        assert len(slosh_by_net[nid].consumer_hops) == 20

    # Verify exact #209 gradient (front 15 at 100%, tail dropping 95.7 -> 66.4 -> 38.0 -> 23.8 -> 20.0)
    d209 = slosh_by_net[209]
    assert d209.min_producer_eff_pct == pytest.approx(84.6, abs=0.5)
    effs_209 = [h["efficiency_pct"] for h in d209.consumer_hops]
    bufs_209 = [h["fluid_buffer_m3"] for h in d209.consumer_hops]
    assert all(e >= 99.5 for e in effs_209[:15])
    assert effs_209[-5:] == [
        pytest.approx(95.7, abs=0.5),
        pytest.approx(66.4, abs=0.5),
        pytest.approx(38.0, abs=0.5),
        pytest.approx(23.8, abs=0.5),
        pytest.approx(20.0, abs=0.5),
    ]
    assert bufs_209[-3] < 15.0
    assert bufs_209[-2] < 10.0
    assert bufs_209[-1] < 10.0

    # Verify #123's 6 degree-1 Mk.1 stubs are not included in highlighted_pipe_ids
    d123 = slosh_by_net[123]
    pipes_by_id = facs.extracted.pipes_by_id
    assert all(pipes_by_id[pid].tier == 2 for pid in d123.highlighted_pipe_ids)


# ---------------------------------------------------------------------------
# 2. Real latest.sav: Diagnostic 2 (Isolated Dead-Circuit Generators + Fuel Budget)
# ---------------------------------------------------------------------------


def test_real_save_isolated_generators_and_feedstock_capped_fuel_budget(live_env) -> None:
    client, rt = live_env
    facs = rt.get_factories(hide_legacy=False)
    pwr = rt.get_power()
    diag_res = analyze_fluid_and_power_diagnostics(facs, pwr, catalog=rt.catalog)

    sites_by_fac = {s.factory_id: s for s in diag_res.isolated_generator_sites}
    assert set(sites_by_fac.keys()) == {
        "fac-rubber-plastic",
        "fac-rubber-plastic-1700_2100",
        "fac-power-plant--800_1400",
    }

    # Site 1: Rubber & Plastic (780 HOR -> 1,560 Fuel/min -> 78 supported vs 82 built -> dismantle 4, wire 1)
    s1 = sites_by_fac["fac-rubber-plastic"]
    fb1 = s1.fuel_budget
    assert fb1.max_fuel_per_min == pytest.approx(1560.0, abs=1.0)
    assert fb1.fuel_per_gen_per_min == pytest.approx(20.0, abs=0.1)
    assert fb1.max_supported_gens == 78
    assert fb1.total_built_gens == 82
    assert fb1.excess_gens == 4
    assert fb1.isolated_gens == 5
    assert fb1.isolated_burning_gens == 5
    assert fb1.dismantle_count == 4
    assert fb1.wire_count == 1
    assert fb1.shared_pipe_network_ids == [90]
    assert set(fb1.dead_circuit_ids) == {12, 13, 49}
    assert len(s1.dismantle_gen_ids) == 4
    assert len(s1.wire_gen_ids) == 1

    # Site 2: Rubber & Plastic #2 (780 HOR -> 1,560 Fuel/min -> 78 supported vs 78 built -> dismantle 0, wire 3)
    s2 = sites_by_fac["fac-rubber-plastic-1700_2100"]
    fb2 = s2.fuel_budget
    assert fb2.max_fuel_per_min == pytest.approx(1560.0, abs=1.0)
    assert fb2.max_supported_gens == 78
    assert fb2.total_built_gens == 78
    assert fb2.excess_gens == 0
    assert fb2.isolated_gens == 3
    assert fb2.isolated_burning_gens == 3
    assert fb2.dismantle_count == 0
    assert fb2.wire_count == 3
    assert fb2.shared_pipe_network_ids == [168]
    assert set(fb2.dead_circuit_ids) == {20, 45, 75}
    assert len(s2.dismantle_gen_ids) == 0
    assert len(s2.wire_gen_ids) == 3

    # Site 3: Power Plant #3 (Coal Gen on Circuit #0 -> wire 1, no false dismantle)
    s3 = sites_by_fac["fac-power-plant--800_1400"]
    fb3 = s3.fuel_budget
    assert fb3.dead_circuit_ids == [0]
    assert fb3.isolated_gens == 1
    assert fb3.dismantle_count == 0
    assert fb3.wire_count == 1
    assert fb3.wasted_capacity_mw == pytest.approx(75.0, abs=1.0)

    # PowerCircuitDetail annotations via /api/power
    r_pwr = client.get("/api/power")
    assert r_pwr.status_code == 200, r_pwr.text
    grid = PowerGridResponse.model_validate(r_pwr.json())
    by_cid = {c.circuit_id: c for c in grid.circuits}

    assert by_cid[28].is_isolated_dead is False
    assert by_cid[28].wasting_fuel_gens == 0
    assert by_cid[19].is_isolated_dead is False  # Biomass circuit has load > 0
    assert by_cid[19].wasting_fuel_gens == 0
    for dead_cid in (0, 12, 13, 20, 45, 49, 75):
        assert by_cid[dead_cid].is_isolated_dead is True
        assert by_cid[dead_cid].wasting_fuel_gens >= 1
        assert by_cid[dead_cid].wasted_capacity_mw > 0.0
        assert by_cid[dead_cid].wasted_fuel_per_min > 0.0


# ---------------------------------------------------------------------------
# 3. Real latest.sav: 3D Fix Overlays, FactoryDetail, Alerts & Triage API
# ---------------------------------------------------------------------------


def test_real_save_layout3d_and_factory_detail_fix_overlays(live_env) -> None:
    client, _rt = live_env

    for fid, expected_ids in (
        (
            "fac-rubber-plastic",
            {"sloshing:net-205", "sloshing:net-208", "sloshing:net-209", "dead-gens:fac-rubber-plastic"},
        ),
        (
            "fac-rubber-plastic-1700_2100",
            {
                "sloshing:net-112",
                "sloshing:net-123",
                "sloshing:net-133",
                "dead-gens:fac-rubber-plastic-1700_2100",
            },
        ),
    ):
        r_3d = client.get(f"/api/factories/{fid}/layout3d")
        assert r_3d.status_code == 200, r_3d.text
        layout = FactoryLayout3D.model_validate(r_3d.json())
        assert "\u2014" not in r_3d.text

        ov_by_id = {ov.overlay_id: ov for ov in layout.fix_overlays}
        assert set(ov_by_id.keys()) == expected_ids

        for oid, ov in ov_by_id.items():
            assert len(ov.beacons) >= 2
            assert len(ov.guide_lines) >= 1
            assert len(ov.highlighted_pipe_ids) > 0
            assert len(ov.highlighted_actor_ids) > 0
            assert len(ov.steps) >= 2
            assert all(st.focus_pos_local_m is not None for st in ov.steps)
            if ov.kind == "fluid_sloshing":
                assert len(ov.machine_hops) == 20
                assert ov.highlighted_pipe_role == "near_cap_trunk"
                assert ov.guide_lines[0].kind == "bypass_pipe"
                assert len(ov.guide_lines[0].points_local_m) >= 5
                roles = {b.role for b in ov.beacons}
                assert "entry_junction" in roles
                assert "tail_junction" in roles
            elif ov.kind == "isolated_generators":
                assert ov.fuel_budget is not None
                assert ov.highlighted_pipe_role == "shared_fuel_theft"
                assert all(gl.kind == "power_wire" for gl in ov.guide_lines)

        # FactoryDetail also exposes fix_overlays for FactoryDrawer mini strips / fuel budget
        r_det = client.get(f"/api/factories/{fid}")
        assert r_det.status_code == 200, r_det.text
        detail = FactoryDetail.model_validate(r_det.json())
        assert {ov.overlay_id for ov in detail.fix_overlays} == expected_ids


def test_real_save_alerts_triage_and_markdown_surface_root_causes(live_env) -> None:
    client, _rt = live_env

    r_alerts = client.get("/api/alerts", params={"hide_legacy": True})
    assert r_alerts.status_code == 200, r_alerts.text
    assert "\u2014" not in r_alerts.text
    alerts_resp = AlertListResponse.model_validate(r_alerts.json())

    slosh_alerts = [a for a in alerts_resp.alerts if a.code == "FLUID_MANIFOLD_SLOSHING"]
    iso_alerts = [a for a in alerts_resp.alerts if a.code == "GENERATOR_ISOLATED_BURNING_FUEL"]
    assert len(slosh_alerts) == 6
    assert len(iso_alerts) == 3
    for a in slosh_alerts:
        assert a.fix_overlay_id is not None
        assert a.related_factory_id is not None
        assert a.manifold_heat_strip is not None and len(a.manifold_heat_strip) == 20
    for a in iso_alerts:
        assert a.fix_overlay_id is not None
        assert a.related_factory_id is not None
        assert a.fuel_budget_summary is not None

    r_triage = client.get("/api/triage", params={"hide_legacy": True})
    assert r_triage.status_code == 200, r_triage.text
    assert "\u2014" not in r_triage.text
    triage = TriageResponse.model_validate(r_triage.json())
    s = triage.summary
    assert (
        s.raw_alert_count
        == s.action_required_count
        + s.collapsed_downstream_count
        + s.expected_backpressure_count
        + s.advisory_count
    )

    top_codes = [inc.alert.code for inc in triage.top_fixes[:6]]
    assert "GENERATOR_ISOLATED_BURNING_FUEL" in top_codes
    assert "FLUID_MANIFOLD_SLOSHING" in top_codes

    # Generic FACTORY_STARVING on Rubber & Plastic sites must be collapsed onto sloshing root cause
    top_starving_fids = {
        inc.alert.related_factory_id
        for inc in triage.top_fixes
        if inc.alert.code == "FACTORY_STARVING"
    }
    assert "fac-rubber-plastic" not in top_starving_fids
    assert "fac-rubber-plastic-1700_2100" not in top_starving_fids

    r_md = client.get("/api/triage/markdown", params={"hide_legacy": True})
    assert r_md.status_code == 200, r_md.text
    assert "\u2014" not in r_md.text
    assert "Manifold Heat Strip" in r_md.text
    assert "Fuel Budget" in r_md.text


# ---------------------------------------------------------------------------
# 4. Synthetic Unit Tests: Mk.1 Bottleneck vs Stub/Leaf, Headlift, Looped Manifold, Biomass
# ---------------------------------------------------------------------------


def _mk_building(
    actor_id: str,
    short_class: str,
    category: str,
    *,
    pos_cm: tuple[float, float, float] = (0.0, 0.0, 0.0),
    recipe_class: str | None = None,
    clock: float = 1.0,
    eff_pct: float = 100.0,
    input_fluid: tuple[str, float] | None = None,
    fuel_class: str | None = None,
    is_producing: bool = True,
) -> FactoryBuildingData:
    in_inv = (
        [
            InventoryItemData(
                slot_index=0,
                item_class_path=f"/Game/{input_fluid[0]}.{input_fluid[0]}",
                item_short_class=input_fluid[0],
                raw_num_items=int(round(input_fluid[1] * 1000)),
                is_fluid=True,
                quantity=input_fluid[1],
                unit="m3",
            )
        ]
        if input_fluid is not None
        else []
    )
    return FactoryBuildingData(
        actor_id=actor_id,
        class_path=f"/Game/{short_class}.{short_class}",
        short_class=short_class,
        category=category,  # type: ignore[arg-type]
        pos_cm=pos_cm,
        quat=(0.0, 0.0, 0.0, 1.0),
        recipe_class=f"/Game/{recipe_class}.{recipe_class}" if recipe_class else None,
        current_potential=clock,
        current_production_boost=1.0,
        is_producing=is_producing,
        is_production_paused=False,
        last_prod_produce_dur=eff_pct,
        last_prod_dur=100.0,
        current_prod_produce_dur=eff_pct,
        current_prod_dur=100.0,
        power_info=None,
        input_inventory=in_inv,
        output_inventory=[],
        potential_inventory=[],
        extractable_resource=None,
        current_fuel_class=f"/Game/{fuel_class}.{fuel_class}" if fuel_class else None,
        current_fuel_amount=10.0 if fuel_class else 0.0,
        has_fuel_cached=bool(fuel_class),
        fluid_box_m3=input_fluid[1] if input_fluid else None,
        sort_rules=[],
        components=[],
    )


def _build_synthetic_oil_manifold(
    *,
    nid: int = 999,
    trunk_tier: int = 2,
    add_mk1_stub: bool = False,
    add_mk1_leaf_drop: bool = False,
    add_return_loop: bool = False,
    consumer_z_cm: float = 0.0,
    add_mk2_pump: bool = False,
    front_eff: float = 100.0,
    front_buf: float = 50.0,
):
    """Build a synthetic 12-Refinery (360 m3/min Plastic) Crude Oil manifold."""
    buildings: dict[str, FactoryBuildingData] = {}
    pipes: list[PipeData] = []
    connectors: list[ConduitConnectorData] = []
    pipe_conns: list[PipeConnectionData] = []

    def link(a: str, b: str, idx: int) -> None:
        ca = f"{a}.PipeConn_{idx}_a"
        cb = f"{b}.PipeConn_{idx}_b"
        pipe_conns.append(
            PipeConnectionData(
                component_id=ca,
                outer_path=a,
                connected_component=cb,
                pipe_network_id=nid,
                fluid_box_m3=None,
            )
        )
        pipe_conns.append(
            PipeConnectionData(
                component_id=cb,
                outer_path=b,
                connected_component=ca,
                pipe_network_id=nid,
                fluid_box_m3=None,
            )
        )

    def mk_pipe(pid: str, tier: int, pos_cm: tuple[float, float, float]) -> PipeData:
        cls = "Build_PipelineMK2_C" if tier == 2 else "Build_Pipeline_C"
        p = PipeData(
            actor_id=pid,
            class_path=f"/Game/{cls}.{cls}",
            tier=tier,
            pos_cm=pos_cm,
            quat=(0.0, 0.0, 0.0, 1.0),
            spline_data=[],
            fluid_box_m3=None,
            snapped_passthroughs=[],
            components=[],
        )
        pipes.append(p)
        return p

    # 1 Oil Extractor at Z=0, 250% clock, backed up at 75%
    ext_id = "ext_oil_1"
    buildings[ext_id] = _mk_building(
        ext_id,
        "Build_OilPump_C",
        "extractor",
        pos_cm=(0.0, 0.0, 0.0),
        clock=2.5,
        eff_pct=75.0,
    )

    # Trunk pipe (tier configurable) from extractor to junction 0
    trunk_id = "pipe_trunk_0"
    mk_pipe(trunk_id, trunk_tier, (500.0, 0.0, consumer_z_cm * 0.5))
    if add_mk2_pump:
        pump_id = "pump_mk2_1"
        connectors.append(
            ConduitConnectorData(
                actor_id=pump_id,
                class_path="/Game/Build_PipelinePumpMk2_C.Build_PipelinePumpMk2_C",
                short_class="Build_PipelinePumpMk2_C",
                category="connector",
                subkind="pipe_pump_valve",
                pos_cm=(250.0, 0.0, 500.0),
                quat=(0.0, 0.0, 0.0, 1.0),
            )
        )
        link(ext_id, pump_id, 1)
        link(pump_id, trunk_id, 2)
    else:
        link(ext_id, trunk_id, 1)

    seq = 10
    n_machines = 12  # 12 * 30 m3/min = 360 m3/min (>300 Mk.1 cap, 360/600 = 60% unless we use 20)
    # Use 20 Plastic refineries -> 600 m3/min exact
    n_machines = 20
    prev_junc: str | None = None
    for i in range(n_machines):
        jid = f"junc_{i}"
        connectors.append(
            ConduitConnectorData(
                actor_id=jid,
                class_path="/Game/Build_PipelineJunction_Cross_C.Build_PipelineJunction_Cross_C",
                short_class="Build_PipelineJunction_Cross_C",
                category="connector",
                subkind="pipe_junction",
                pos_cm=((i + 1) * 1000.0, 0.0, consumer_z_cm),
                quat=(0.0, 0.0, 0.0, 1.0),
            )
        )
        if i == 0:
            link(trunk_id, jid, seq)
            seq += 1
        else:
            spine_pid = f"pipe_spine_{i}"
            mk_pipe(spine_pid, 2, ((i + 0.5) * 1000.0, 0.0, consumer_z_cm))
            assert prev_junc is not None
            link(prev_junc, spine_pid, seq)
            seq += 1
            link(spine_pid, jid, seq)
            seq += 1

        # Drop pipe to refinery i
        drop_tier = 1 if (add_mk1_leaf_drop and i == 3) else 2
        drop_pid = f"pipe_drop_{i}"
        mk_pipe(drop_pid, drop_tier, ((i + 1) * 1000.0, 300.0, consumer_z_cm))
        ref_id = f"ref_{i}"
        if i >= 16:
            eff = max(20.0, 85.0 - (i - 16) * 20.0)
            buf = 5.0
        else:
            eff = front_eff
            buf = front_buf
        buildings[ref_id] = _mk_building(
            ref_id,
            "Build_OilRefinery_C",
            "production",
            pos_cm=((i + 1) * 1000.0, 800.0, consumer_z_cm),
            recipe_class="Recipe_Plastic_C",
            clock=1.0,
            eff_pct=eff,
            input_fluid=("Desc_LiquidOil_C", buf),
        )
        link(jid, drop_pid, seq)
        seq += 1
        link(drop_pid, ref_id, seq)
        seq += 1
        prev_junc = jid

    if add_mk1_stub:
        stub_id = "pipe_mk1_stub"
        mk_pipe(stub_id, 1, (2000.0, -300.0, consumer_z_cm))
        link("junc_1", stub_id, seq)
        seq += 1

    if add_return_loop:
        loop_pid = "pipe_return_loop"
        mk_pipe(loop_pid, 2, (10000.0, -400.0, consumer_z_cm))
        link("junc_0", loop_pid, seq)
        seq += 1
        link(loop_pid, f"junc_{n_machines - 1}", seq)
        seq += 1

    all_ids = (
        list(buildings.keys())
        + [p.actor_id for p in pipes]
        + [c.actor_id for c in connectors]
    )
    pnet = PipeNetworkData(
        actor_id=f"PipeNet_{nid}",
        pipe_network_id=nid,
        fluid_descriptor="/Game/Desc_LiquidOil_C.Desc_LiquidOil_C",
        integrant_refs=all_ids,
    )
    return {
        "buildings_by_id": buildings,
        "pipes": pipes,
        "pipes_by_id": {p.actor_id: p for p in pipes},
        "pipe_networks": [pnet],
        "pipe_connections": pipe_conns,
        "connectors": connectors,
        "connectors_by_id": {c.actor_id: c for c in connectors},
    }


def test_synthetic_true_mk1_bottleneck_vs_stub_and_leaf_drop(catalog: GameCatalog) -> None:
    # Case 1: True Mk.1 trunk segment carrying 600 m3/min -> MK1_PIPE_BOTTLENECK
    g_bottleneck = _build_synthetic_oil_manifold(trunk_tier=1)
    diags = analyze_fluid_networks(catalog=catalog, **g_bottleneck)
    assert len(diags) == 1
    assert diags[0].code == "MK1_PIPE_BOTTLENECK"
    assert diags[0].bottleneck_pipe_ids == ["pipe_trunk_0"]

    # Case 2: Mk.2 trunk + dead-end Mk.1 stub + single-refinery Mk.1 leaf drop (30 m3/min)
    # -> NOT MK1_PIPE_BOTTLENECK; triggers FLUID_MANIFOLD_SLOSHING instead!
    g_stubs = _build_synthetic_oil_manifold(
        trunk_tier=2, add_mk1_stub=True, add_mk1_leaf_drop=True
    )
    diags_stubs = analyze_fluid_networks(catalog=catalog, **g_stubs)
    assert len(diags_stubs) == 1
    assert diags_stubs[0].code == "FLUID_MANIFOLD_SLOSHING"
    assert "pipe_mk1_stub" not in diags_stubs[0].highlighted_pipe_ids

    # Case 3: Looped Mk.2 manifold (return pipe connects junc_0 -> junc_19) -> NOT dead-end sloshing
    g_looped = _build_synthetic_oil_manifold(trunk_tier=2, add_return_loop=True)
    diags_looped = analyze_fluid_networks(catalog=catalog, **g_looped)
    assert diags_looped == []


def test_synthetic_headlift_deficit_vs_pumped(catalog: GameCatalog) -> None:
    # 30m vertical climb with 0 pumps and front machines starving -> HEADLIFT_DEFICIT
    g_hl = _build_synthetic_oil_manifold(
        trunk_tier=2,
        consumer_z_cm=3000.0,
        add_mk2_pump=False,
        front_eff=40.0,
        front_buf=2.0,
    )
    diags_hl = analyze_fluid_networks(catalog=catalog, **g_hl)
    assert len(diags_hl) == 1
    assert diags_hl[0].code == "HEADLIFT_DEFICIT"
    assert diags_hl[0].headlift_climb_m == pytest.approx(30.0, abs=0.5)
    assert diags_hl[0].headlift_provided_m == pytest.approx(10.0, abs=0.5)

    # Adding a Mk.2 pump at Z=5m provides 55m reachable Z -> clears HEADLIFT_DEFICIT
    g_pumped = _build_synthetic_oil_manifold(
        trunk_tier=2,
        consumer_z_cm=3000.0,
        add_mk2_pump=True,
        front_eff=40.0,
        front_buf=2.0,
    )
    diags_pumped = analyze_fluid_networks(catalog=catalog, **g_pumped)
    assert all(d.code != "HEADLIFT_DEFICIT" for d in diags_pumped)


def test_synthetic_isolated_biomass_burner_excluded(catalog: GameCatalog) -> None:
    """Biomass Burners on 0 MW dead circuits must NOT emit GENERATOR_ISOLATED_BURNING_FUEL."""
    bio = _mk_building(
        "bio_1",
        "Build_GeneratorBiomass_Automated_C",
        "generator",
        eff_pct=100.0,
        fuel_class="Desc_Biofuel_C",
        is_producing=True,
    )
    main_circ = PowerCircuitDetail(
        circuit_id=1,
        capacity_mw=1000.0,
        production_mw=500.0,
        consumption_mw=500.0,
        max_consumption_mw=600.0,
        headroom_mw=500.0,
        utilization_pct=50.0,
    )
    dead_bio_circ = PowerCircuitDetail(
        circuit_id=2,
        capacity_mw=30.0,
        production_mw=0.0,
        consumption_mw=0.0,
        max_consumption_mw=0.0,
        headroom_mw=30.0,
        utilization_pct=0.0,
        is_isolated_dead=True,
    )
    pwr_res = PowerAnalysisResult(
        response=PowerGridResponse(
            snapshot_id=1,
            save_hash="synth",
            total_capacity_mw=1030.0,
            total_production_mw=500.0,
            total_consumption_mw=500.0,
            total_max_consumption_mw=600.0,
            total_battery_stored_mwh=0.0,
            total_battery_capacity_mwh=0.0,
            circuits=[main_circ, dead_bio_circ],
        ),
        actor_to_circuit={"bio_1": 2},
        primary_circuit_id=1,
        dead_circuit_ids={2},
    )
    sites = analyze_isolated_generators(
        buildings=[bio],
        buildings_by_id={"bio_1": bio},
        pipe_connections=[],
        pipe_networks=[],
        pipes_by_id={},
        power_info_by_id={},
        power_info_by_outer={"bio_1": PowerInfoData("bio_1.PI", "bio_1", 0.0, 0.0, 30.0, False)},
        power_result=pwr_res,
        factories_result=None,
        catalog=catalog,
    )
    assert sites == []
