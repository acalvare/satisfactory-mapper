"""Regression tests for factory output/input rate alignment and multi-output plan comparison.

Guards against:
1. Misaligned zip(core_bldgs, machines) after in-place sorting of `machines`, which
   scrambled per-machine efficiency_5m across stages inside a factory cluster.
2. Cross-item mismatch in plan_compare.py when match_hints.primary_output_item
   differs from the first is_primary entry in planned outputs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.analysis.balance import analyze_balance
from app.analysis.factories import analyze_factories
from app.analysis.plan_compare import compare_plan
from app.infra.catalog import GameCatalog
from app.infra.plan_loader import parse_and_validate_plan
from app.parser.domain_extract import short_class_name
from app.parser.save_model import SaveWorld
from app.schemas import FactoryDetail, FactorySummary, ItemRate, Vec3M

REPO_ROOT = Path(__file__).resolve().parents[2]
LATEST_SAVE = REPO_ROOT / "data" / "test-saves" / "latest.sav"


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@dataclass
class _FakeFactoriesContainer:
    summaries: list[FactorySummary]
    all_factories: list[FactoryDetail] = field(default_factory=list)
    net_item_flows: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)


@pytest.mark.skipif(not LATEST_SAVE.exists(), reason="latest.sav fixture unavailable")
def test_real_save_factory_outputs_match_exact_machine_rates(catalog: GameCatalog) -> None:
    """Every production output rate must equal sum(max * eff_5m) minus internal consumption."""
    world = SaveWorld.from_file(LATEST_SAVE)
    facs = analyze_factories(world, catalog)
    bal = analyze_balance(world, catalog, factories_result=facs)
    bal_by_item = {row.item_class: row for row in bal.response.items}

    # Items produced purely by production machines (not raw local extractors)
    raw_extractor_items = {
        "Desc_OreIron_C",
        "Desc_OreCopper_C",
        "Desc_Stone_C",
        "Desc_Coal_C",
        "Desc_OreGold_C",
        "Desc_RawQuartz_C",
        "Desc_Sulfur_C",
        "Desc_OreBauxite_C",
        "Desc_OreUranium_C",
        "Desc_SAM_C",
        "Desc_Water_C",
        "Desc_LiquidOil_C",
        "Desc_NitrogenGas_C",
    }

    for fac in facs.all_factories:
        # Recompute exact production/consumption directly from each machine's own efficiency_5m
        prod_live: dict[str, float] = {}
        cons_live: dict[str, float] = {}
        for m in fac.machines:
            if not m.recipe_class or m.health_status == "standby":
                continue
            rec_short = short_class_name(m.recipe_class)
            rec = catalog.recipes.get(rec_short) or catalog.recipes.get(m.recipe_class)
            if not rec:
                continue
            clock = max(0.0, float(m.clock_pct) / 100.0)
            boost = max(1.0, float(m.production_boost_pct) / 100.0)
            eff = max(0.0, float(m.efficiency_5m) / 100.0)
            for p in rec.get("products", []):
                ic = short_class_name(str(p.get("item_class", "")))
                prod_live[ic] = prod_live.get(ic, 0.0) + float(p.get("per_min", 0.0)) * clock * boost * eff
            for ing in rec.get("ingredients", []):
                ic = short_class_name(str(ing.get("item_class", "")))
                cons_live[ic] = cons_live.get(ic, 0.0) + float(ing.get("per_min", 0.0)) * clock * eff

        for out in fac.outputs:
            if out.item_class in raw_extractor_items:
                continue
            expected_net = round(max(0.0, prod_live.get(out.item_class, 0.0) - cons_live.get(out.item_class, 0.0)), 2)
            assert abs(out.rate_per_min - expected_net) <= 0.1, (
                f"{fac.name} ({fac.factory_id}) {out.display_name}: "
                f"reported {out.rate_per_min} != expected {expected_net}"
            )

    # Spot-check Aluminum Casing & Alclad Aluminum Sheet: 100% stages must not be dragged down
    alu_fac = next(
        (f for f in facs.all_factories if "alclad" in f.name.lower() and "casing" in f.name.lower()),
        None,
    )
    assert alu_fac is not None
    alu_outs = {o.item_class: o for o in alu_fac.outputs}
    assert alu_outs["Desc_AluminumCasing_C"].rate_per_min == pytest.approx(300.0, abs=0.1)
    assert alu_outs["Desc_AluminumPlate_C"].rate_per_min == pytest.approx(240.0, abs=0.1)

    # Global live_prod for Alclad Aluminum Sheet and Aluminum Casing reconciles with factory outputs
    assert bal_by_item["Desc_AluminumPlate_C"].live_prod == pytest.approx(
        sum(
            o.rate_per_min
            for f in facs.all_factories
            for o in f.outputs
            if o.item_class == "Desc_AluminumPlate_C"
        ),
        abs=0.2,
    )


def test_plan_compare_multi_output_primary_hint_stays_single_item(catalog: GameCatalog) -> None:
    """When match_hints.primary_output_item names the 2nd primary output, all top-level
    summary fields (primary_item_name, target_per_min, actual_per_min, delta_per_min)
    must come from that same item rather than mixing two different outputs."""
    plan_dict: dict[str, Any] = {
        "schema_version": "1.0",
        "game_build": 588266,
        "plan_name": "Aluminum Multi-Output Consistency",
        "phase": 4,
        "tolerance_pct": 5.0,
        "factories": [
            {
                "plan_id": "plan-aluminum-casing-alclad",
                "name": "Aluminum Casing & Alclad Sheet",
                "category": "advanced",
                "priority": "high",
                "status": "built",
                "match_hints": {
                    "station_names": ["OUT: Alclad"],
                    "primary_output_item": "Alclad Aluminum Sheet",
                },
                "outputs": [
                    {"item": "Aluminum Casing", "target_per_min": 410.0, "is_primary": True},
                    {"item": "Alclad Aluminum Sheet", "target_per_min": 280.0, "is_primary": True},
                ],
            }
        ],
    }
    plan = parse_and_validate_plan(plan_dict, catalog=catalog)

    live_fac = FactorySummary(
        factory_id="fac-aluminum-casing-alclad-alumi",
        name="Aluminum Casing & Alclad Aluminum Sheet",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=30,
        active_machines=29,
        avg_efficiency=85.0,
        health_status="healthy",
        power_mw=400.0,
        serving_stations=["OUT: Alclad"],
        outputs=[
            ItemRate(
                item_class="Desc_AluminumCasing_C",
                display_name="Aluminum Casing",
                rate_per_min=420.0,
                max_rate_per_min=420.0,
            ),
            ItemRate(
                item_class="Desc_AluminumPlate_C",
                display_name="Alclad Aluminum Sheet",
                rate_per_min=300.0,
                max_rate_per_min=300.0,
            ),
        ],
    )

    res = compare_plan(
        plan,
        catalog,
        snapshot_id=76,
        save_hash="hash-76",
        factories_result=_FakeFactoriesContainer(summaries=[live_fac]),
    )
    assert len(res.factories) == 1
    comp = res.factories[0]

    # Top-level summary fields must all agree on Alclad Aluminum Sheet (280 target vs 300 actual)
    assert comp.primary_item_name == "Alclad Aluminum Sheet"
    assert comp.target_per_min == pytest.approx(280.0)
    assert comp.actual_per_min == pytest.approx(300.0)
    assert comp.delta_per_min == pytest.approx(20.0)
    assert comp.status == "over_producing"
    assert comp.all_outputs_on_target is True

    by_name = {oc.item_name: oc for oc in comp.output_comparisons}
    assert by_name["Aluminum Casing"].actual_per_min == pytest.approx(420.0)
    assert by_name["Aluminum Casing"].delta_per_min == pytest.approx(10.0)
    assert by_name["Alclad Aluminum Sheet"].actual_per_min == pytest.approx(300.0)
    assert by_name["Alclad Aluminum Sheet"].delta_per_min == pytest.approx(20.0)


def test_plan_compare_multi_output_without_primary_hint_uses_first_primary(
    catalog: GameCatalog,
) -> None:
    """Without match_hints.primary_output_item, top-level summary tracks the first primary output."""
    plan_dict: dict[str, Any] = {
        "schema_version": "1.0",
        "game_build": 588266,
        "plan_name": "Aluminum Multi-Output Default Primary",
        "phase": 4,
        "tolerance_pct": 5.0,
        "factories": [
            {
                "plan_id": "plan-aluminum-casing-alclad",
                "name": "Aluminum Casing & Alclad Sheet",
                "category": "advanced",
                "priority": "high",
                "status": "built",
                "match_hints": {
                    "station_names": ["OUT: Alclad"],
                },
                "outputs": [
                    {"item": "Aluminum Casing", "target_per_min": 410.0, "is_primary": True},
                    {"item": "Alclad Aluminum Sheet", "target_per_min": 280.0, "is_primary": True},
                ],
            }
        ],
    }
    plan = parse_and_validate_plan(plan_dict, catalog=catalog)

    live_fac = FactorySummary(
        factory_id="fac-aluminum-casing-alclad-alumi",
        name="Aluminum Casing & Alclad Aluminum Sheet",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=30,
        active_machines=29,
        avg_efficiency=85.0,
        health_status="healthy",
        power_mw=400.0,
        serving_stations=["OUT: Alclad"],
        outputs=[
            ItemRate(
                item_class="Desc_AluminumCasing_C",
                display_name="Aluminum Casing",
                rate_per_min=420.0,
                max_rate_per_min=420.0,
            ),
            ItemRate(
                item_class="Desc_AluminumPlate_C",
                display_name="Alclad Aluminum Sheet",
                rate_per_min=200.0,
                max_rate_per_min=300.0,
            ),
        ],
    )

    res = compare_plan(
        plan,
        catalog,
        snapshot_id=77,
        save_hash="hash-77",
        factories_result=_FakeFactoriesContainer(summaries=[live_fac]),
    )
    comp = res.factories[0]
    assert comp.primary_item_name == "Aluminum Casing"
    assert comp.target_per_min == pytest.approx(410.0)
    assert comp.actual_per_min == pytest.approx(420.0)
    assert comp.delta_per_min == pytest.approx(10.0)
    # Overall status still escalates to under_producing because Alclad Sheet is 200 vs 280
    assert comp.status == "under_producing"
    assert comp.all_outputs_on_target is False
