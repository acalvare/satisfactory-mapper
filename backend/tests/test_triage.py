"""Tests for Actionable Triage, Causal Root-Cause Collapse, and /api/triage routes.

Operates on local read-only data/test-saves/latest.sav with isolated temporary
directories, plus deterministic synthetic scenarios. Never touches /mnt/unraid/satisfactory/
or /mnt/c/.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.analysis.triage import build_triage, render_triage_markdown
from app.config import Settings, reset_settings_cache
from app.main import app
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AlertItem,
    AlertListResponse,
    FactoryDetail,
    FactoryListResponse,
    InventoryEntry,
    ItemRate,
    MacroGraphEdge,
    MacroGraphNode,
    MacroGraphResponse,
    MachineDetail,
    PatchOpFlipPlatformMode,
    PlanCompareResponse,
    PlanFactoryComparison,
    PlanTargetComparison,
    TriageResponse,
    Vec2M,
    Vec3M,
)


def _make_alert(
    *,
    fp: str,
    severity: str = "warning",
    category: str = "factory",
    code: str = "FACTORY_STARVING",
    title: str = "Test Alert",
    detail: str = "Test detail",
    entity_type: str | None = "factory",
    entity_id: str | None = None,
    is_legacy: bool = False,
    highlight_item_class: str | None = None,
    highlight_item_name: str | None = None,
    related_factory_id: str | None = None,
    related_train_id: str | None = None,
    related_circuit_id: int | None = None,
    quick_fix_op=None,
    quick_fix_label: str | None = None,
    diagnosis: str | None = None,
) -> AlertItem:
    return AlertItem(
        fingerprint=fp,
        severity=severity,  # type: ignore[arg-type]
        category=category,  # type: ignore[arg-type]
        code=code,
        title=title,
        detail=detail,
        is_legacy=is_legacy,
        entity_type=entity_type,
        entity_id=entity_id,
        highlight_item_class=highlight_item_class,
        highlight_item_name=highlight_item_name,
        related_factory_id=related_factory_id,
        related_train_id=related_train_id,
        related_circuit_id=related_circuit_id,
        quick_fix_op=quick_fix_op,
        quick_fix_label=quick_fix_label,
        diagnosis=diagnosis,
        recommended_actions=["Inspect upstream supply."],
    )


def _make_factory(
    fid: str,
    name: str,
    *,
    is_legacy: bool = False,
    outputs: list[ItemRate] | None = None,
    inputs: list[ItemRate] | None = None,
    machines: list[MachineDetail] | None = None,
) -> FactoryDetail:
    return FactoryDetail(
        factory_id=fid,
        name=name,
        is_legacy=is_legacy,
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=max(1, len(machines or [])),
        active_machines=max(1, len(machines or [])),
        avg_efficiency=50.0,
        health_status="warning",
        power_mw=100.0,
        outputs=outputs or [],
        inputs=inputs or [],
        machines=machines or [],
    )


@pytest.fixture(scope="module")
def latest_triage_env(
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
):
    """Ingest real latest.sav once into an isolated temp directory for triage tests."""
    data_dir = tmp_path_factory.mktemp("triage_api_data")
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
# 1. Real latest.sav Triage & API Integration Tests
# ---------------------------------------------------------------------------


def test_triage_real_save_reduction_and_invariants(latest_triage_env) -> None:
    _client, rt = latest_triage_env
    alerts_res = rt.get_alerts(hide_legacy=True, include_muted=False)
    triage = build_triage(
        alerts_res,
        factories_res=rt.get_factories(hide_legacy=False),
        trains_res=rt.get_trains(),
        balance_res=rt.get_balance(hide_legacy=True),
        macro_graph=rt.get_macro_graph(hide_legacy=True),
        power_res=rt.get_power(),
        plan_compare=rt.get_plan_compare(),
        hide_legacy=True,
        include_muted=False,
    )

    s = triage.summary
    assert s.raw_alert_count == len(alerts_res.alerts)
    assert s.raw_alert_count > 0
    assert (
        s.raw_alert_count
        == s.action_required_count
        + s.collapsed_downstream_count
        + s.expected_backpressure_count
        + s.advisory_count
    )
    assert s.action_required_count == len(triage.top_fixes)
    assert s.expected_backpressure_count == len(triage.expected_backpressure)
    assert s.advisory_count == len(triage.advisory)
    assert s.collapsed_downstream_count == sum(inc.downstream_count for inc in triage.top_fixes)

    # Meaningful noise reduction on real save
    assert s.action_required_count < s.raw_alert_count
    assert s.collapsed_downstream_count > 0
    assert s.expected_backpressure_count > 0
    assert s.advisory_count > 0

    # Top fixes sorted descending by priority_score, clamped 0..100, ranks 1..N
    scores = [inc.priority_score for inc in triage.top_fixes]
    assert scores == sorted(scores, reverse=True)
    assert all(0 <= sc <= 100 for sc in scores)
    assert [inc.rank for inc in triage.top_fixes] == list(range(1, len(triage.top_fixes) + 1))
    assert all(inc.bucket == "action_required" for inc in triage.top_fixes)
    assert all(inc.bucket == "expected_backpressure" for inc in triage.expected_backpressure)
    assert all(inc.bucket == "advisory" for inc in triage.advisory)

    # No em-dashes in rendered Markdown or incident summaries
    md = render_triage_markdown(triage)
    assert "\u2014" not in md
    for inc in triage.top_fixes + triage.expected_backpressure + triage.advisory:
        assert "\u2014" not in inc.root_cause_summary


def test_triage_api_endpoints_real_save(latest_triage_env) -> None:
    client, _rt = latest_triage_env

    resp = client.get("/api/triage", params={"hide_legacy": True, "include_muted": False})
    assert resp.status_code == 200, resp.text
    triage = TriageResponse.model_validate(resp.json())
    s = triage.summary
    assert (
        s.raw_alert_count
        == s.action_required_count
        + s.collapsed_downstream_count
        + s.expected_backpressure_count
        + s.advisory_count
    )
    assert s.action_required_count < s.raw_alert_count
    assert "\u2014" not in resp.text

    md_resp = client.get(
        "/api/triage/markdown", params={"hide_legacy": True, "include_muted": False}
    )
    assert md_resp.status_code == 200, md_resp.text
    assert "text/markdown" in md_resp.headers.get("content-type", "")
    assert "\u2014" not in md_resp.text
    assert "Satisfactory Factory Triage Brief" in md_resp.text
    assert f"{s.raw_alert_count} raw ->" in md_resp.text
    assert f"{s.action_required_count} action_required" in md_resp.text


# ---------------------------------------------------------------------------
# 2. Synthetic Upstream-Causes-Downstream Collapse & Cycle Avoidance
# ---------------------------------------------------------------------------


def test_synthetic_upstream_downstream_collapse_and_transitive_chain() -> None:
    """Upstream producer starving -> mid consumer -> leaf consumer collapses into one root fix."""
    a_steel = _make_alert(
        fp="factory:starving:steel",
        severity="warning",
        code="FACTORY_STARVING",
        title="Steel Mill: 4 machine(s) starving for inputs",
        detail="Starving for Coal",
        entity_id="fac-steel",
        related_factory_id="fac-steel",
        highlight_item_class="Desc_Coal_C",
        highlight_item_name="Coal",
    )
    a_frames = _make_alert(
        fp="factory:starving:frames",
        severity="critical",
        code="FACTORY_STARVING",
        title="Modular Frames: 10 machine(s) starving for inputs",
        detail="Starving for Steel Beam",
        entity_id="fac-frames",
        related_factory_id="fac-frames",
        highlight_item_class="Desc_SteelPlate_C",
        highlight_item_name="Steel Beam",
    )
    a_hmf = _make_alert(
        fp="factory:starving:hmf",
        severity="critical",
        code="FACTORY_STARVING",
        title="Heavy Modular Frames: 6 machine(s) starving for inputs",
        detail="Starving for Modular Frame",
        entity_id="fac-hmf",
        related_factory_id="fac-hmf",
        highlight_item_class="Desc_ModularFrame_C",
        highlight_item_name="Modular Frame",
    )

    alerts_res = AlertListResponse(
        snapshot_id=1,
        save_hash="abc123",
        hide_legacy=True,
        include_muted=False,
        critical_count=2,
        warning_count=1,
        info_count=0,
        alerts=[a_steel, a_frames, a_hmf],
    )

    factories_res = FactoryListResponse(
        snapshot_id=1,
        save_hash="abc123",
        hide_legacy=True,
        factories=[
            _make_factory(
                "fac-steel",
                "Steel Mill",
                outputs=[
                    ItemRate(
                        item_class="Desc_SteelPlate_C",
                        display_name="Steel Beam",
                        rate_per_min=120.0,
                    )
                ],
            ),
            _make_factory(
                "fac-frames",
                "Modular Frames",
                outputs=[
                    ItemRate(
                        item_class="Desc_ModularFrame_C",
                        display_name="Modular Frame",
                        rate_per_min=30.0,
                    )
                ],
            ),
            _make_factory("fac-hmf", "Heavy Modular Frames"),
        ],
    )

    macro_graph = MacroGraphResponse(
        snapshot_id=1,
        save_hash="abc123",
        hide_legacy=True,
        nodes=[
            MacroGraphNode(id="fac-steel", label="Steel Mill", kind="factory", pos_m=Vec2M(x=0, y=0)),
            MacroGraphNode(id="fac-frames", label="Modular Frames", kind="factory", pos_m=Vec2M(x=100, y=0)),
            MacroGraphNode(id="fac-hmf", label="Heavy Modular Frames", kind="factory", pos_m=Vec2M(x=200, y=0)),
        ],
        edges=[
            MacroGraphEdge(
                id="e1",
                source="fac-steel",
                target="fac-frames",
                transport_mode="train",
                item_class="Desc_SteelPlate_C",
                item_name="Steel Beam",
            ),
            MacroGraphEdge(
                id="e2",
                source="fac-frames",
                target="fac-hmf",
                transport_mode="train",
                item_class="Desc_ModularFrame_C",
                item_name="Modular Frame",
            ),
        ],
    )

    triage = build_triage(
        alerts_res,
        factories_res=factories_res,
        macro_graph=macro_graph,
    )

    assert triage.summary.raw_alert_count == 3
    assert triage.summary.action_required_count == 1
    assert triage.summary.collapsed_downstream_count == 2
    assert len(triage.top_fixes) == 1

    root = triage.top_fixes[0]
    assert root.alert.fingerprint == "factory:starving:steel"
    assert root.downstream_count == 2
    impact_fps = {imp.fingerprint for imp in root.downstream_impacts}
    assert impact_fps == {"factory:starving:frames", "factory:starving:hmf"}
    # Warning (28) + 2 downstream (20) = 48
    assert root.priority_score == 48
    assert any("2 downstream" in r for r in root.score_reasons)


def test_synthetic_train_collapse_and_cycle_avoidance() -> None:
    """Delivering train fault collapses downstream starving factory; mutual cycles do not drop alerts."""
    a_train = _make_alert(
        fp="train:derailed:t1",
        severity="critical",
        category="train",
        code="DERAILED",
        title="Copper Express: Derailed",
        detail="Derailed near junction",
        entity_type="train",
        entity_id="tr-copper",
        related_train_id="tr-copper",
    )
    a_consumer = _make_alert(
        fp="factory:starving:wire",
        severity="warning",
        category="factory",
        code="FACTORY_STARVING",
        title="Wire Plant: starving",
        detail="Starving for Copper Ingot",
        entity_id="fac-wire",
        related_factory_id="fac-wire",
        related_train_id="tr-copper",
        highlight_item_class="Desc_CopperIngot_C",
        highlight_item_name="Copper Ingot",
    )
    # Mutual cycle between fac-cyc-a and fac-cyc-b
    a_cyc_a = _make_alert(
        fp="factory:starving:cyc-a",
        severity="warning",
        code="FACTORY_STARVING",
        title="Cycle A: starving",
        entity_id="fac-cyc-a",
        related_factory_id="fac-cyc-a",
        highlight_item_class="Desc_ItemB_C",
        highlight_item_name="Item B",
    )
    a_cyc_b = _make_alert(
        fp="factory:starving:cyc-b",
        severity="warning",
        code="FACTORY_STARVING",
        title="Cycle B: starving",
        entity_id="fac-cyc-b",
        related_factory_id="fac-cyc-b",
        highlight_item_class="Desc_ItemA_C",
        highlight_item_name="Item A",
    )

    macro_graph = MacroGraphResponse(
        snapshot_id=1,
        save_hash="cyc",
        hide_legacy=True,
        edges=[
            MacroGraphEdge(
                id="ec1",
                source="fac-cyc-b",
                target="fac-cyc-a",
                transport_mode="belt",
                item_class="Desc_ItemB_C",
                item_name="Item B",
            ),
            MacroGraphEdge(
                id="ec2",
                source="fac-cyc-a",
                target="fac-cyc-b",
                transport_mode="belt",
                item_class="Desc_ItemA_C",
                item_name="Item A",
            ),
        ],
    )

    alerts_res = AlertListResponse(
        snapshot_id=1,
        save_hash="cyc",
        hide_legacy=True,
        include_muted=False,
        critical_count=1,
        warning_count=3,
        info_count=0,
        alerts=[a_train, a_consumer, a_cyc_a, a_cyc_b],
    )

    triage = build_triage(alerts_res, macro_graph=macro_graph)
    s = triage.summary
    assert s.raw_alert_count == 4
    assert (
        s.raw_alert_count
        == s.action_required_count
        + s.collapsed_downstream_count
        + s.expected_backpressure_count
        + s.advisory_count
    )

    # Train alert absorbed Wire Plant
    train_inc = next(inc for inc in triage.top_fixes if inc.alert.fingerprint == "train:derailed:t1")
    assert train_inc.downstream_count == 1
    assert train_inc.downstream_impacts[0].fingerprint == "factory:starving:wire"

    # Exactly one of the cyclic pair survives as top-level and collapses the other (no alert lost!)
    cyc_roots = [
        inc
        for inc in triage.top_fixes
        if inc.alert.fingerprint in ("factory:starving:cyc-a", "factory:starving:cyc-b")
    ]
    assert len(cyc_roots) == 1
    assert cyc_roots[0].downstream_count == 1


# ---------------------------------------------------------------------------
# 3. Byproduct Jam vs Healthy Expected Back-Pressure
# ---------------------------------------------------------------------------


def test_byproduct_jam_stays_action_required_while_healthy_full_buffer_is_expected() -> None:
    """Multi-output byproduct jam -> action_required; healthy single-output buffer -> expected_backpressure."""
    # Refinery jammed by Heavy Oil Residue byproduct blocking Plastic output
    refinery_machine = MachineDetail(
        actor_id="ref_1",
        building_class="Build_OilRefinery_C",
        building_name="Refinery",
        recipe_class="Recipe_Plastic_C",
        recipe_name="Plastic",
        pos_m=Vec3M(x=0, y=0, z=0),
        health_status="back_pressured",
        output_inventory=[
            InventoryEntry(
                item_class="Desc_Plastic_C",
                display_name="Plastic",
                quantity=10.0,
                unit="items",
                fill_pct=5.0,
            ),
            InventoryEntry(
                item_class="Desc_HeavyOilResidue_C",
                display_name="Heavy Oil Residue",
                quantity=50.0,
                unit="m3",
                fill_pct=100.0,
            ),
        ],
    )
    fac_refinery = _make_factory(
        "fac-oil-refinery",
        "Oil Refinery",
        outputs=[
            ItemRate(item_class="Desc_Plastic_C", display_name="Plastic", rate_per_min=60.0),
            ItemRate(
                item_class="Desc_HeavyOilResidue_C",
                display_name="Heavy Oil Residue",
                rate_per_min=30.0,
                unit="m3/min",
            ),
        ],
        machines=[refinery_machine],
    )

    # Healthy single-output concrete factory with full buffer and no starving consumer
    concrete_machine = MachineDetail(
        actor_id="con_1",
        building_class="Build_ConstructorMk1_C",
        building_name="Constructor",
        recipe_class="Recipe_Concrete_C",
        recipe_name="Concrete",
        pos_m=Vec3M(x=10, y=0, z=0),
        health_status="back_pressured",
        output_inventory=[
            InventoryEntry(
                item_class="Desc_Cement_C",
                display_name="Concrete",
                quantity=500.0,
                unit="items",
                fill_pct=100.0,
            )
        ],
    )
    fac_concrete = _make_factory(
        "fac-concrete",
        "Concrete Depot",
        outputs=[
            ItemRate(item_class="Desc_Cement_C", display_name="Concrete", rate_per_min=45.0)
        ],
        machines=[concrete_machine],
    )

    # Back-pressured factory whose output IS starved by a non-legacy downstream factory
    fac_cable = _make_factory(
        "fac-cable-export",
        "Cable Export",
        outputs=[ItemRate(item_class="Desc_Cable_C", display_name="Cable", rate_per_min=120.0)],
    )
    fac_comp = _make_factory("fac-computer-consumer", "Computer Plant")

    # Legacy starving consumer for Concrete should NOT block Concrete Depot from expected_backpressure
    fac_legacy_consumer = _make_factory(
        "fac-legacy-concrete-user",
        "Legacy Concrete User",
        is_legacy=True,
    )

    a_refinery_bp = _make_alert(
        fp="factory:bp:refinery",
        severity="warning",
        code="FACTORY_BACK_PRESSURED",
        title="Oil Refinery: 1 machine(s) back-pressured",
        detail="Output inventory >= 90% full.",
        entity_id="fac-oil-refinery",
        related_factory_id="fac-oil-refinery",
        highlight_item_class="Desc_HeavyOilResidue_C",
        highlight_item_name="Heavy Oil Residue",
    )
    a_concrete_bp = _make_alert(
        fp="factory:bp:concrete",
        severity="warning",
        code="FACTORY_BACK_PRESSURED",
        title="Concrete Depot: 1 machine(s) back-pressured",
        detail="Output inventory >= 90% full.",
        entity_id="fac-concrete",
        related_factory_id="fac-concrete",
        highlight_item_class="Desc_Cement_C",
        highlight_item_name="Concrete",
    )
    a_cable_bp = _make_alert(
        fp="factory:bp:cable",
        severity="info",
        code="FACTORY_BACK_PRESSURED",
        title="Cable Export: 2 machine(s) back-pressured",
        detail="Output inventory >= 90% full.",
        entity_id="fac-cable-export",
        related_factory_id="fac-cable-export",
        highlight_item_class="Desc_Cable_C",
        highlight_item_name="Cable",
    )
    a_comp_starving = _make_alert(
        fp="factory:starving:comp",
        severity="critical",
        code="FACTORY_STARVING",
        title="Computer Plant: 4 machine(s) starving for inputs",
        detail="Starving for Cable.",
        entity_id="fac-computer-consumer",
        related_factory_id="fac-computer-consumer",
        highlight_item_class="Desc_Cable_C",
        highlight_item_name="Cable",
    )
    a_legacy_starving = _make_alert(
        fp="factory:starving:legacy-conc",
        severity="warning",
        code="FACTORY_STARVING",
        title="Legacy Concrete User: starving",
        detail="Starving for Concrete.",
        entity_id="fac-legacy-concrete-user",
        related_factory_id="fac-legacy-concrete-user",
        is_legacy=True,
        highlight_item_class="Desc_Cement_C",
        highlight_item_name="Concrete",
    )

    alerts_res = AlertListResponse(
        snapshot_id=2,
        save_hash="bp_test",
        hide_legacy=False,
        include_muted=False,
        critical_count=1,
        warning_count=3,
        info_count=1,
        alerts=[a_refinery_bp, a_concrete_bp, a_cable_bp, a_comp_starving, a_legacy_starving],
    )

    triage = build_triage(
        alerts_res,
        factories_res=[fac_refinery, fac_concrete, fac_cable, fac_comp, fac_legacy_consumer],
        hide_legacy=False,
    )

    top_fps = {inc.alert.fingerprint for inc in triage.top_fixes}
    bp_fps = {inc.alert.fingerprint for inc in triage.expected_backpressure}

    # Byproduct jam MUST stay action_required with explicit note
    assert "factory:bp:refinery" in top_fps
    ref_inc = next(inc for inc in triage.top_fixes if inc.alert.fingerprint == "factory:bp:refinery")
    assert "byproduct" in ref_inc.root_cause_summary.lower()

    # Cable back-pressure with starving non-legacy Computer Plant stays action_required
    assert "factory:bp:cable" in top_fps
    cable_inc = next(inc for inc in triage.top_fixes if inc.alert.fingerprint == "factory:bp:cable")
    assert "starving" in cable_inc.root_cause_summary.lower()
    # And Computer Plant collapsed onto Cable Export!
    assert cable_inc.downstream_count == 1
    assert cable_inc.downstream_impacts[0].fingerprint == "factory:starving:comp"

    # Healthy Concrete Depot goes to expected_backpressure (legacy starving consumer ignored)
    assert "factory:bp:concrete" in bp_fps
    assert "factory:bp:concrete" not in top_fps


# ---------------------------------------------------------------------------
# 4. Scoring Bonuses, Rail Bucket Classification, and Empty World Safety
# ---------------------------------------------------------------------------


def test_scoring_bonuses_and_rail_advisory_vs_unreachable() -> None:
    a_power = _make_alert(
        fp="power:deficit:c1",
        severity="critical",
        category="power",
        code="POWER_DEFICIT_INFERRED",
        title="Power Circuit #1 deficit inferred",
        entity_type="power_circuit",
        entity_id="1",
        related_circuit_id=1,
    )
    a_train_qf = _make_alert(
        fp="train:flip:t1",
        severity="warning",
        category="train",
        code="FLIPPED_PLATFORM_MODE",
        title="Iron Express: Flipped Platform Mode",
        entity_type="train",
        entity_id="tr-1",
        related_train_id="tr-1",
        quick_fix_op=PatchOpFlipPlatformMode(
            platform_actor_id="plat-1", target_is_load_mode=False
        ),
        quick_fix_label="Stage Bay 1 Flip (LOAD -> UNLOAD)",
    )
    a_plan_fac = _make_alert(
        fp="factory:starving:ads",
        severity="warning",
        category="factory",
        code="FACTORY_STARVING",
        title="Assembly Director System: starving",
        entity_id="fac-ads",
        related_factory_id="fac-ads",
        highlight_item_class="Desc_SpaceElevatorPart_7_C",
        highlight_item_name="Assembly Director System",
    )
    a_rail_hygiene = _make_alert(
        fp="rail:path:sig1",
        severity="warning",
        category="rail",
        code="MISSING_PATH_BEFORE_JUNCTION",
        title="Block signal before junction",
        entity_type="rail_signal",
        entity_id="sig-1",
    )
    a_rail_unreachable = _make_alert(
        fp="rail:unreachable:st1",
        severity="critical",
        category="rail",
        code="UNREACHABLE_STOP",
        title="Unreachable stop: North Hub",
        entity_type="station",
        entity_id="st-1",
    )

    plan_compare = PlanCompareResponse(
        snapshot_id=3,
        save_hash="score_test",
        plan_loaded=True,
        plan_name="Phase 4 Plan",
        phase=4,
        global_targets=[
            PlanTargetComparison(
                item_class="Desc_SpaceElevatorPart_7_C",
                item_name="Assembly Director System",
                purpose="Phase 4",
                priority="high",
                target_net_per_min=4.0,
                actual_net_per_min=1.0,
                delta_per_min=-3.0,
                status="shortfall",
            )
        ],
        factories=[
            PlanFactoryComparison(
                plan_id="p-ads",
                plan_name="ADS Factory",
                priority="high",
                planned_status="active",
                matched_factory_id="fac-ads",
                status="under_producing",
            )
        ],
    )

    alerts_res = AlertListResponse(
        snapshot_id=3,
        save_hash="score_test",
        hide_legacy=True,
        include_muted=False,
        critical_count=2,
        warning_count=3,
        info_count=0,
        alerts=[a_power, a_train_qf, a_plan_fac, a_rail_hygiene, a_rail_unreachable],
    )

    triage = build_triage(alerts_res, plan_compare=plan_compare)

    assert triage.summary.advisory_count == 1
    assert triage.advisory[0].alert.fingerprint == "rail:path:sig1"

    by_fp = {inc.alert.fingerprint: inc for inc in triage.top_fixes}
    assert "rail:unreachable:st1" in by_fp
    # Critical (45) + Power risk (20) = 65
    assert by_fp["power:deficit:c1"].priority_score == 65
    # Warning (28) + Quick fix (8) = 36
    assert by_fp["train:flip:t1"].priority_score == 36
    assert any("1-click" in r for r in by_fp["train:flip:t1"].score_reasons)
    # Warning (28) + Phase 4 plan high-priority (10) = 38
    assert by_fp["factory:starving:ads"].priority_score == 38
    assert any("Phase 4" in r for r in by_fp["factory:starving:ads"].score_reasons)

    md = render_triage_markdown(triage)
    assert "\u2014" not in md
    assert "Quick Fix" in md
    assert "Stage Bay 1 Flip" in md
