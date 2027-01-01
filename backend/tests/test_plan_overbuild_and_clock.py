"""Tests for multi-output plan comparison, plan-aware expected_overbuild triage, and simulation clock.

Operates on synthetic scenarios and local read-only data/test-saves/{older,latest}.sav
with isolated temporary DATA_DIRs. Never touches /mnt/unraid/satisfactory/ or /mnt/c/.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.analysis.plan_compare import compare_plan
from app.analysis.triage import build_triage, render_triage_markdown
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.infra.plan_loader import parse_and_validate_plan
from app.main import app
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AlertItem,
    AlertListResponse,
    FactoryDetail,
    FactorySummary,
    ItemRate,
    MachineDetail,
    PlanCompareResponse,
    PlanFactoryComparison,
    PlanOutputComparison,
    TriageResponse,
    Vec3M,
)


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


def _multi_output_plan_dict() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "game_build": 588266,
        "plan_name": "Phase 4 Multi-Output Plan",
        "phase": 4,
        "tolerance_pct": 5.0,
        "factories": [
            {
                "plan_id": "mf-petrochem",
                "name": "Petrochem Plastic & Rubber",
                "category": "intermediate",
                "priority": "high",
                "status": "built",
                "match_hints": {
                    "station_names": ["OUT: Petrochem"],
                    "primary_output_item": "Plastic",
                },
                "outputs": [
                    {"item": "Plastic", "target_per_min": 300.0, "is_primary": True},
                    {"item": "Rubber", "target_per_min": 200.0, "is_primary": False},
                ],
                "target_power_mw": 600.0,
            },
            {
                "plan_id": "mf-unbuilt-alu",
                "name": "Aluminum Sheets & Casings",
                "category": "advanced",
                "priority": "medium",
                "status": "planned",
                "outputs": [
                    {"item": "Alclad Aluminum Sheet", "target_per_min": 240.0, "is_primary": True},
                    {"item": "Aluminum Casing", "target_per_min": 180.0, "is_primary": False},
                ],
            },
        ],
    }


@dataclass
class _FakeFactoriesContainer:
    summaries: list[FactorySummary]
    all_factories: list[FactoryDetail] = field(default_factory=list)
    net_item_flows: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)


def _make_alert(
    *,
    fp: str,
    severity: str = "warning",
    category: str = "factory",
    code: str = "FACTORY_STARVING",
    title: str = "Alert",
    detail: str = "Detail",
    entity_type: str | None = "factory",
    entity_id: str | None = None,
    related_factory_id: str | None = None,
    related_circuit_id: int | None = None,
    highlight_item_class: str | None = None,
    highlight_item_name: str | None = None,
) -> AlertItem:
    return AlertItem(
        fingerprint=fp,
        severity=severity,  # type: ignore[arg-type]
        category=category,  # type: ignore[arg-type]
        code=code,
        title=title,
        detail=detail,
        entity_type=entity_type,
        entity_id=entity_id,
        related_factory_id=related_factory_id,
        related_circuit_id=related_circuit_id,
        highlight_item_class=highlight_item_class,
        highlight_item_name=highlight_item_name,
    )


# ---------------------------------------------------------------------------
# 1. Multi-Output Plan Comparison (Item #7)
# ---------------------------------------------------------------------------


def test_multi_output_plan_compare_partial_underproducing_and_all_on_target(
    catalog: GameCatalog,
) -> None:
    plan = parse_and_validate_plan(_multi_output_plan_dict(), catalog=catalog)

    # Case A: Plastic meets target (300/300) while secondary Rubber is under-producing (120/200)
    fac_partial = FactorySummary(
        factory_id="live-petrochem",
        name="Petrochem Plant",
        centroid_m=Vec3M(x=100.0, y=200.0, z=0.0),
        machine_count=30,
        active_machines=24,
        avg_efficiency=80.0,
        health_status="warning",
        power_mw=540.0,
        serving_stations=["OUT: Petrochem"],
        outputs=[
            ItemRate(
                item_class="Desc_Plastic_C",
                display_name="Plastic",
                rate_per_min=300.0,
            ),
            ItemRate(
                item_class="Desc_Rubber_C",
                display_name="Rubber",
                rate_per_min=120.0,
            ),
        ],
    )
    res_partial = compare_plan(
        plan,
        catalog,
        snapshot_id=10,
        save_hash="hash-partial",
        factories_result=_FakeFactoriesContainer(summaries=[fac_partial]),
    )

    pf_petro = next(f for f in res_partial.factories if f.plan_id == "mf-petrochem")
    assert pf_petro.matched_factory_id == "live-petrochem"
    assert len(pf_petro.output_comparisons) == 2

    oc_plastic = next(oc for oc in pf_petro.output_comparisons if oc.item_class == "Desc_Plastic_C")
    oc_rubber = next(oc for oc in pf_petro.output_comparisons if oc.item_class == "Desc_Rubber_C")

    assert oc_plastic.is_primary is True
    assert oc_plastic.target_per_min == 300.0
    assert oc_plastic.actual_per_min == 300.0
    assert oc_plastic.delta_per_min == 0.0
    assert oc_plastic.delta_pct == 0.0
    assert oc_plastic.status == "on_target"

    assert oc_rubber.is_primary is False
    assert oc_rubber.target_per_min == 200.0
    assert oc_rubber.actual_per_min == 120.0
    assert oc_rubber.delta_per_min == -80.0
    assert oc_rubber.delta_pct == -40.0
    assert oc_rubber.status == "under_producing"

    # Secondary under-producing upgrades overall factory status and sets all_outputs_on_target=False
    assert pf_petro.all_outputs_on_target is False
    assert pf_petro.status == "under_producing"
    assert res_partial.summary["factories_on_target"] == 0

    # Unbuilt factory outputs report status="not_built"
    pf_unbuilt = next(f for f in res_partial.factories if f.plan_id == "mf-unbuilt-alu")
    assert pf_unbuilt.matched_factory_id is None
    assert pf_unbuilt.all_outputs_on_target is False
    assert len(pf_unbuilt.output_comparisons) == 2
    assert all(oc.status == "not_built" for oc in pf_unbuilt.output_comparisons)
    assert all(oc.delta_pct == -100.0 for oc in pf_unbuilt.output_comparisons)

    # Case B: Both Plastic (305/300 -> on_target within 5%) and Rubber (230/200 -> over_producing) meet target
    fac_ok = fac_partial.model_copy(
        update={
            "outputs": [
                ItemRate(
                    item_class="Desc_Plastic_C",
                    display_name="Plastic",
                    rate_per_min=305.0,
                ),
                ItemRate(
                    item_class="Desc_Rubber_C",
                    display_name="Rubber",
                    rate_per_min=230.0,
                ),
            ]
        }
    )
    res_ok = compare_plan(
        plan,
        catalog,
        snapshot_id=11,
        save_hash="hash-ok",
        factories_result=_FakeFactoriesContainer(summaries=[fac_ok]),
    )
    pf_petro_ok = next(f for f in res_ok.factories if f.plan_id == "mf-petrochem")
    assert pf_petro_ok.all_outputs_on_target is True
    assert pf_petro_ok.status == "on_target"
    assert res_ok.summary["factories_on_target"] == 1
    oc_rub_ok = next(oc for oc in pf_petro_ok.output_comparisons if oc.item_class == "Desc_Rubber_C")
    assert oc_rub_ok.status == "over_producing"
    assert oc_rub_ok.delta_per_min == 30.0
    assert oc_rub_ok.delta_pct == 15.0


def test_multi_output_plan_compare_reads_secondary_output_from_factory_machines(
    catalog: GameCatalog,
) -> None:
    """Secondary output omitted from FactorySummary.outputs is still measured from live machines."""
    plan = parse_and_validate_plan(_multi_output_plan_dict(), catalog=catalog)

    # Find standard Rubber recipe in catalog (e.g. Recipe_Rubber_C producing 20 Rubber/min)
    rubber_recipe_cls = catalog.resolve_recipe("Rubber")
    rubber_rec = catalog.recipes[rubber_recipe_cls]
    rubber_per_min = next(
        float(p["per_min"])
        for p in rubber_rec["products"]
        if p["item_class"] == "Desc_Rubber_C"
    )
    needed_machines = int(round(200.0 / rubber_per_min))

    summary_only_primary = FactorySummary(
        factory_id="live-petro-machines",
        name="Petrochem Combined",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=needed_machines,
        active_machines=needed_machines,
        avg_efficiency=100.0,
        health_status="healthy",
        power_mw=500.0,
        serving_stations=["OUT: Petrochem"],
        outputs=[
            ItemRate(
                item_class="Desc_Plastic_C",
                display_name="Plastic",
                rate_per_min=300.0,
            ),
        ],
    )
    detail_with_machines = FactoryDetail(
        **summary_only_primary.model_dump(),
        machines=[
            MachineDetail(
                actor_id=f"ref-rubber-{i}",
                building_class="Build_OilRefinery_C",
                building_name="Refinery",
                recipe_class=rubber_recipe_cls,
                recipe_name="Rubber",
                pos_m=Vec3M(x=float(i * 10), y=0.0, z=0.0),
                clock_pct=100.0,
                production_boost_pct=100.0,
                is_producing=True,
                efficiency_5m=100.0,
                health_status="healthy",
            )
            for i in range(needed_machines)
        ],
    )

    res = compare_plan(
        plan,
        catalog,
        snapshot_id=12,
        save_hash="hash-machines",
        factories_result=_FakeFactoriesContainer(
            summaries=[summary_only_primary],
            all_factories=[detail_with_machines],
        ),
    )
    pf_petro = next(f for f in res.factories if f.plan_id == "mf-petrochem")
    oc_rub = next(oc for oc in pf_petro.output_comparisons if oc.item_class == "Desc_Rubber_C")
    assert oc_rub.actual_per_min == pytest.approx(200.0, abs=0.5)
    assert oc_rub.status == "on_target"
    assert pf_petro.all_outputs_on_target is True


# ---------------------------------------------------------------------------
# 2. Plan-Aware Overbuild Downgrade & Critical Safety Guard (Item #7)
# ---------------------------------------------------------------------------


def test_triage_expected_overbuild_downgrade_and_safety_guards() -> None:
    """Overbuilt factory meeting >=100% of planned outputs downgrades starving alerts only.

    Critical fluid, unpowered, and isolated-generator alerts on the SAME factory MUST stay
    in action_required.
    """
    plan_cmp = PlanCompareResponse(
        snapshot_id=20,
        save_hash="abc123",
        plan_loaded=True,
        plan_name="Phase 4 Plan",
        phase=4,
        tolerance_pct=5.0,
        factories=[
            PlanFactoryComparison(
                plan_id="plan-iron",
                plan_name="Iron Smeltery",
                priority="high",
                planned_status="built",
                matched_factory_id="fac-iron-overbuilt",
                matched_factory_name="Iron Smeltery",
                match_confidence="manual",
                primary_item_name="Iron Ingot",
                target_per_min=435.0,
                actual_per_min=600.0,
                delta_per_min=165.0,
                status="over_producing",
                all_outputs_on_target=True,
                output_comparisons=[
                    PlanOutputComparison(
                        item_class="Desc_IronIngot_C",
                        item_name="Iron Ingot",
                        is_primary=True,
                        target_per_min=435.0,
                        actual_per_min=600.0,
                        delta_per_min=165.0,
                        delta_pct=37.93,
                        status="over_producing",
                    )
                ],
            ),
            PlanFactoryComparison(
                plan_id="plan-petro",
                plan_name="Petrochem Plant",
                priority="high",
                planned_status="built",
                matched_factory_id="fac-petro-under",
                matched_factory_name="Petrochem Plant",
                match_confidence="manual",
                primary_item_name="Plastic",
                target_per_min=300.0,
                actual_per_min=300.0,
                delta_per_min=0.0,
                status="under_producing",
                all_outputs_on_target=False,
                output_comparisons=[
                    PlanOutputComparison(
                        item_class="Desc_Plastic_C",
                        item_name="Plastic",
                        is_primary=True,
                        target_per_min=300.0,
                        actual_per_min=300.0,
                        delta_per_min=0.0,
                        delta_pct=0.0,
                        status="on_target",
                    ),
                    PlanOutputComparison(
                        item_class="Desc_Rubber_C",
                        item_name="Rubber",
                        is_primary=False,
                        target_per_min=200.0,
                        actual_per_min=110.0,
                        delta_per_min=-90.0,
                        delta_pct=-45.0,
                        status="under_producing",
                    ),
                ],
            ),
        ],
    )

    alerts = [
        # Eligible for expected_overbuild on fac-iron-overbuilt
        _make_alert(
            fp="fac:iron:starving",
            severity="warning",
            category="factory",
            code="FACTORY_STARVING",
            title="Iron Smeltery: 16 machine(s) starving for inputs",
            detail="16 of 36 smelters starving on 600/min Iron Ore belt",
            entity_id="fac-iron-overbuilt",
            related_factory_id="fac-iron-overbuilt",
            highlight_item_class="Desc_OreIron_C",
            highlight_item_name="Iron Ore",
        ),
        _make_alert(
            fp="fac:iron:degraded",
            severity="warning",
            category="factory",
            code="FACTORY_DEGRADED",
            title="Iron Smeltery: avg efficiency 55%",
            detail="Overbuilt smeltery running below 80% average efficiency",
            entity_id="fac-iron-overbuilt",
            related_factory_id="fac-iron-overbuilt",
        ),
        # CRITICAL SAFETY GUARD: MUST NEVER BE DOWNGRADED even on the same factory!
        _make_alert(
            fp="fac:iron:sloshing",
            severity="critical",
            category="factory",
            code="FLUID_MANIFOLD_SLOSHING",
            title="Iron Smeltery: fluid manifold sloshing detected",
            detail="Tail refineries starving due to single-ended fluid manifold sloshing",
            entity_id="fac-iron-overbuilt",
            related_factory_id="fac-iron-overbuilt",
        ),
        _make_alert(
            fp="fac:iron:mk1",
            severity="critical",
            category="factory",
            code="MK1_PIPE_BOTTLENECK",
            title="Iron Smeltery: Mk.1 pipe bottleneck",
            detail="Pipe network exceeds 300 m3/min cap",
            entity_id="fac-iron-overbuilt",
            related_factory_id="fac-iron-overbuilt",
        ),
        _make_alert(
            fp="fac:iron:headlift",
            severity="warning",
            category="factory",
            code="HEADLIFT_DEFICIT",
            title="Iron Smeltery: headlift deficit",
            detail="Elevated pipe exceeds pump headlift",
            entity_id="fac-iron-overbuilt",
            related_factory_id="fac-iron-overbuilt",
        ),
        _make_alert(
            fp="fac:iron:unpowered",
            severity="critical",
            category="factory",
            code="FACTORY_UNPOWERED",
            title="Iron Smeltery: 2 machine(s) unpowered",
            detail="2 machines disconnected from power grid",
            entity_id="fac-iron-overbuilt",
            related_factory_id="fac-iron-overbuilt",
        ),
        _make_alert(
            fp="power:iron:isolated-gen",
            severity="critical",
            category="power",
            code="GENERATOR_ISOLATED_BURNING_FUEL",
            title="Iron Smeltery: 4 isolated generator(s) burning fuel on dead circuit",
            detail="Isolated generators wasting fuel",
            entity_type="factory",
            entity_id="fac-iron-overbuilt",
            related_factory_id="fac-iron-overbuilt",
            related_circuit_id=99,
        ),
        # Factory where secondary output is under-producing -> MUST STAY in action_required!
        _make_alert(
            fp="fac:petro:starving",
            severity="warning",
            category="factory",
            code="FACTORY_STARVING",
            title="Petrochem Plant: 4 machine(s) starving for inputs",
            detail="Rubber line starving for Heavy Oil Residue",
            entity_id="fac-petro-under",
            related_factory_id="fac-petro-under",
        ),
    ]

    alerts_res = AlertListResponse(
        snapshot_id=20,
        save_hash="abc123",
        hide_legacy=True,
        include_muted=False,
        critical_count=sum(1 for a in alerts if a.severity == "critical"),
        warning_count=sum(1 for a in alerts if a.severity == "warning"),
        info_count=0,
        alerts=alerts,
    )

    triage = build_triage(
        alerts_res,
        plan_compare=plan_cmp,
        play_duration_sec=448500,  # 124h 35m
        delta_play_sec=0,
        simulation_paused=True,
    )

    # Conservation invariant including expected_overbuild
    s = triage.summary
    assert s.raw_alert_count == len(alerts)
    assert (
        s.raw_alert_count
        == s.action_required_count
        + s.collapsed_downstream_count
        + s.expected_backpressure_count
        + s.expected_overbuild_count
        + s.advisory_count
    )

    # Overbuilt starving/degraded alerts moved cleanly to expected_overbuild
    overbuild_fps = {inc.alert.fingerprint for inc in triage.expected_overbuild}
    assert overbuild_fps == {"fac:iron:starving", "fac:iron:degraded"}
    assert s.expected_overbuild_count == 2
    for inc in triage.expected_overbuild:
        assert inc.bucket == "expected_overbuild"
        assert "Expected overbuild" in inc.root_cause_summary
        assert "Iron Ingot 600/435 /min" in inc.root_cause_summary
        assert "\u2014" not in inc.root_cause_summary

    # Safety guard: critical fluid/power/unpowered alerts & under-producing factory STAY in action_required
    action_fps = {inc.alert.fingerprint for inc in triage.top_fixes}
    assert "fac:iron:sloshing" in action_fps
    assert "fac:iron:mk1" in action_fps
    assert "fac:iron:headlift" in action_fps
    assert "fac:iron:unpowered" in action_fps
    assert "power:iron:isolated-gen" in action_fps
    assert "fac:petro:starving" in action_fps

    # Simulation clock fields and Markdown output
    assert triage.play_duration_sec == 448500
    assert triage.delta_play_sec == 0
    assert triage.simulation_paused is True

    md = render_triage_markdown(triage)
    assert "\u2014" not in md
    assert "Simulation Clock:** 124h 35m (delta +0s since prev save, SERVER PAUSED)" in md
    assert "## Expected Overbuild (2)" in md
    assert "Iron Ingot 600/435 /min" in md

    # Running clock (not paused) Markdown check
    triage_running = build_triage(
        alerts_res,
        plan_compare=plan_cmp,
        play_duration_sec=448500,
        delta_play_sec=300,
        simulation_paused=False,
    )
    md_running = render_triage_markdown(triage_running)
    assert "Simulation Clock:** 124h 35m (delta +300s since prev save)" in md_running
    assert "SERVER PAUSED" not in md_running


# ---------------------------------------------------------------------------
# 3. Simulation Clock on /api/triage, /api/triage/markdown, /api/plan/compare (Item #5)
# ---------------------------------------------------------------------------


def test_simulation_clock_api_single_advancing_and_paused(
    older_sav_path: Path,
    latest_sav_path: Path,
    tmp_path: Path,
) -> None:
    """Verify play_duration_sec, delta_play_sec, and simulation_paused across all 3 endpoints."""
    data_dir = tmp_path / "sim_clock_data"
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=data_dir,
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=None,
    )
    rt = AppRuntime(settings=settings)
    set_runtime(rt)
    client = TestClient(app)

    try:
        # 1. Single snapshot ingested: delta_play_sec is None, simulation_paused is False
        rt.ingest_save(older_sav_path, filename="older.sav")
        assert rt.world is not None
        older_play = int(rt.world.header.play_duration_seconds)
        assert older_play > 0

        r_tri_1 = client.get("/api/triage")
        assert r_tri_1.status_code == 200, r_tri_1.text
        tri_1 = TriageResponse.model_validate(r_tri_1.json())
        assert tri_1.play_duration_sec == older_play
        assert tri_1.delta_play_sec is None
        assert tri_1.simulation_paused is False

        r_plan_1 = client.get("/api/plan/compare")
        assert r_plan_1.status_code == 200, r_plan_1.text
        plan_1 = PlanCompareResponse.model_validate(r_plan_1.json())
        assert plan_1.play_duration_sec == older_play
        assert plan_1.delta_play_sec is None
        assert plan_1.simulation_paused is False

        r_md_1 = client.get("/api/triage/markdown")
        assert r_md_1.status_code == 200
        assert "no prior snapshot" in r_md_1.text
        assert "\u2014" not in r_md_1.text

        # 2. Second snapshot with advancing play clock (older.sav -> latest.sav)
        rt.ingest_save(latest_sav_path, filename="latest.sav")
        latest_play = int(rt.world.header.play_duration_seconds)
        expected_delta = latest_play - older_play
        assert expected_delta > 0

        tri_2 = TriageResponse.model_validate(client.get("/api/triage").json())
        assert tri_2.play_duration_sec == latest_play
        assert tri_2.delta_play_sec == expected_delta
        assert tri_2.simulation_paused is False

        plan_2 = PlanCompareResponse.model_validate(client.get("/api/plan/compare").json())
        assert plan_2.play_duration_sec == latest_play
        assert plan_2.delta_play_sec == expected_delta
        assert plan_2.simulation_paused is False

        md_2 = client.get("/api/triage/markdown").text
        assert f"delta +{expected_delta}s since prev save)" in md_2
        assert "SERVER PAUSED" not in md_2
        assert "\u2014" not in md_2

        # 3. Insert consecutive snapshot with IDENTICAL play_duration_sec -> SERVER PAUSED
        rt.db.insert_snapshot(
            filename="latest_paused_copy.sav",
            save_hash="deadbeef000000000000000000000001",
            save_timestamp="2099-01-01T00:00:00+00:00",
            build_version=588266,
            play_duration_sec=latest_play,
        )

        tri_paused = TriageResponse.model_validate(client.get("/api/triage").json())
        assert tri_paused.play_duration_sec == latest_play
        assert tri_paused.delta_play_sec == 0
        assert tri_paused.simulation_paused is True

        plan_paused = PlanCompareResponse.model_validate(client.get("/api/plan/compare").json())
        assert plan_paused.play_duration_sec == latest_play
        assert plan_paused.delta_play_sec == 0
        assert plan_paused.simulation_paused is True

        md_paused = client.get("/api/triage/markdown").text
        assert "delta +0s since prev save, SERVER PAUSED" in md_paused
        assert "\u2014" not in md_paused
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()
