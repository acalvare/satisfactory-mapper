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

from app.analysis.alerts import analyze_alerts
from app.analysis.balance import analyze_balance
from app.analysis.factories import (
    _rollup_factory_health,
    analyze_factories,
    find_causal_internal_machine_ids,
    find_harmless_internal_bp_machine_ids,
    find_terminal_machine_ids,
)
from app.analysis.plan_compare import compare_plan
from app.infra.catalog import GameCatalog
from app.infra.plan_loader import parse_and_validate_plan
from app.parser.domain_extract import short_class_name
from app.parser.save_model import SaveWorld
from app.schemas import (
    FactoryDetail,
    FactorySummary,
    InventoryEntry,
    ItemRate,
    MachineDetail,
    Vec3M,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LATEST_SAVE = REPO_ROOT / "data" / "test-saves" / "latest.sav"


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@dataclass
class _FakeFactoriesContainer:
    summaries: list[FactorySummary]
    all_factories: list[FactoryDetail] = field(default_factory=list)
    factories: list[FactoryDetail] = field(default_factory=list)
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


@pytest.mark.skipif(not LATEST_SAVE.exists(), reason="latest.sav fixture unavailable")
def test_real_save_terminal_efficiency_rollup(catalog: GameCatalog) -> None:
    """Factory avg_efficiency must measure terminal output machines + generators, not internal feeders."""
    world = SaveWorld.from_file(LATEST_SAVE)
    facs = analyze_factories(world, catalog)
    by_id = {f.factory_id: f for f in facs.all_factories}

    # Modular Frame: 26 Steeled Frame Assemblers (~92.36%), NOT 82.9% dragged down by Copper Smelters
    mf = by_id["fac-modular-frame"]
    assert mf.avg_efficiency == pytest.approx(92.36, abs=0.2)

    # Aluminum Casing & Alclad Sheet: 100% active output machines, NOT 62.7% from Copper Smelters
    alu = by_id["fac-aluminum-casing-alclad-alumi"]
    assert alu.avg_efficiency == pytest.approx(100.0, abs=0.1)
    assert alu.health_status == "healthy"

    # Rotor: 100% active Steel Rotor Assemblers, NOT 88% from overbuilt Caterium Wire Constructors
    rotor = by_id["fac-rotor--200_2100"]
    assert rotor.avg_efficiency == pytest.approx(100.0, abs=0.1)
    assert rotor.health_status == "healthy"

    # Motor: reflects true Motor Assembler output (~51.2%), NOT inflated to 73% by upstream feeders
    motor = next(f for f in facs.all_factories if f.name == "Motor")
    assert motor.avg_efficiency == pytest.approx(51.2, abs=0.3)

    # Rubber & Plastic: still includes Fuel Generators (~86.5%) so starving power gens stay visible
    rp = by_id["fac-rubber-plastic"]
    assert 84.0 <= rp.avg_efficiency <= 89.0


def _make_synth_machine(
    actor_id: str,
    building_class: str,
    building_name: str,
    recipe_class: str,
    recipe_name: str,
    eff: float,
    health: str,
    input_inventory: list[InventoryEntry] | None = None,
) -> MachineDetail:
    return MachineDetail(
        actor_id=actor_id,
        building_class=building_class,
        building_name=building_name,
        recipe_class=recipe_class,
        recipe_name=recipe_name,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        clock_pct=100.0,
        somersloop_count=0,
        production_boost_pct=100.0,
        is_producing=(health == "healthy"),
        efficiency_5m=eff,
        power_mw=15.0 if health != "unpowered" else 0.0,
        health_status=health,  # type: ignore[arg-type]
        input_inventory=input_inventory or [],
    )


def _inv(item_class: str, display_name: str, qty: float, fill_pct: float) -> InventoryEntry:
    return InventoryEntry(
        item_class=item_class,
        display_name=display_name,
        quantity=qty,
        unit="items",
        fill_pct=fill_pct,
    )


def test_internal_machines_only_warn_when_causally_starving_top_level(
    catalog: GameCatalog,
) -> None:
    """Internal feeder machines must ONLY trigger warnings when they are actually on the
    causal input-shortage chain pulling top-level product efficiency down:
      - Case A: Top-level 100% healthy -> broken internal Copper Smelters stay silent.
      - Case B: Top-level drops to 80% due to imported Steel Pipe (RIP is 100% full) ->
                unrelated broken internal Copper Smelters STILL stay silent.
      - Case C: Top-level drops to 80% due to RIP -> Wire -> Copper Ingot chain ->
                causal internal Smelters DO surface FACTORY_UNPOWERED / FACTORY_STARVING.
    """
    leaving = {"Desc_ModularFrame_C"}
    outputs = [
        ItemRate(
            item_class="Desc_ModularFrame_C",
            display_name="Modular Frame",
            rate_per_min=12.0,
            max_rate_per_min=12.0,
        )
    ]

    broken_copper_smelters = [
        _make_synth_machine(
            "smelter_unp",
            "Build_SmelterMk1_C",
            "Smelter",
            "Recipe_IngotCopper_C",
            "Copper Ingot",
            0.0,
            "unpowered",
        ),
        _make_synth_machine(
            "smelter_starv",
            "Build_SmelterMk1_C",
            "Smelter",
            "Recipe_IngotCopper_C",
            "Copper Ingot",
            35.0,
            "starving",
            input_inventory=[_inv("Desc_OreCopper_C", "Copper Ore", 0.0, 0.0)],
        ),
    ]

    # Case A: Top-level Steeled Frame assemblers running at 100%, internal Copper Smelters broken
    machines_a = [
        _make_synth_machine(
            f"asm_{i}",
            "Build_AssemblerMk1_C",
            "Assembler",
            "Recipe_Alternate_ModularFrame_C",
            "Alternate: Steeled Frame",
            100.0,
            "healthy",
            input_inventory=[
                _inv("Desc_IronPlateReinforced_C", "Reinforced Iron Plate", 100.0, 100.0),
                _inv("Desc_SteelPipe_C", "Steel Pipe", 200.0, 100.0),
            ],
        )
        for i in range(4)
    ] + broken_copper_smelters

    harmless_a = find_harmless_internal_bp_machine_ids(machines_a, leaving, catalog)
    terminal_a = find_terminal_machine_ids(machines_a, leaving, catalog)
    causal_a = find_causal_internal_machine_ids(
        machines_a, terminal_a, catalog, harmless_internal_bp_ids=harmless_a
    )
    assert terminal_a == {f"asm_{i}" for i in range(4)}
    assert causal_a == set()

    health_a, flags_a, eff_a, _ = _rollup_factory_health(
        machines_a,
        harmless_internal_bp_ids=harmless_a,
        terminal_machine_ids=terminal_a,
        causal_internal_machine_ids=causal_a,
    )
    assert eff_a == pytest.approx(100.0)
    assert health_a == "healthy"
    assert flags_a == []

    fac_a = FactoryDetail(
        factory_id="fac-synth-mf-healthy",
        name="Synthetic Modular Frame",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=len(machines_a),
        active_machines=4,
        avg_efficiency=eff_a,
        health_status=health_a,
        inferred_flags=flags_a,
        power_mw=60.0,
        outputs=outputs,
        machines=machines_a,
    )
    alerts_a = analyze_alerts(
        factories_result=_FakeFactoriesContainer(
            summaries=[], all_factories=[fac_a], factories=[fac_a]
        ),
        catalog=catalog,
    )
    codes_a = {a.code for a in alerts_a.alerts}
    assert not (codes_a & {"FACTORY_UNPOWERED", "FACTORY_STARVING", "FACTORY_BACK_PRESSURED", "FACTORY_WARNING"})

    # Case B: Top-level Steeled Frame drops to 80% because of STEEL PIPE (RIP is 100% full!).
    # Unrelated broken Copper Smelters must STILL be ignored (noise, not cause).
    machines_b = [
        _make_synth_machine(
            f"asm_{i}",
            "Build_AssemblerMk1_C",
            "Assembler",
            "Recipe_Alternate_ModularFrame_C",
            "Alternate: Steeled Frame",
            80.0,
            "starving",
            input_inventory=[
                _inv("Desc_IronPlateReinforced_C", "Reinforced Iron Plate", 100.0, 100.0),
                _inv("Desc_SteelPipe_C", "Steel Pipe", 2.0, 1.0),
            ],
        )
        for i in range(4)
    ] + broken_copper_smelters

    harmless_b = find_harmless_internal_bp_machine_ids(machines_b, leaving, catalog)
    terminal_b = find_terminal_machine_ids(machines_b, leaving, catalog)
    causal_b = find_causal_internal_machine_ids(
        machines_b, terminal_b, catalog, harmless_internal_bp_ids=harmless_b
    )
    assert causal_b == set()

    health_b, flags_b, eff_b, _ = _rollup_factory_health(
        machines_b,
        harmless_internal_bp_ids=harmless_b,
        terminal_machine_ids=terminal_b,
        causal_internal_machine_ids=causal_b,
    )
    assert eff_b == pytest.approx(80.0)
    assert "unpowered_inferred" not in flags_b

    fac_b = FactoryDetail(
        factory_id="fac-synth-mf-steel-pipe",
        name="Synthetic Modular Frame",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=len(machines_b),
        active_machines=4,
        avg_efficiency=eff_b,
        health_status=health_b,
        inferred_flags=flags_b,
        power_mw=60.0,
        outputs=outputs,
        machines=machines_b,
    )
    alerts_b = analyze_alerts(
        factories_result=_FakeFactoriesContainer(
            summaries=[], all_factories=[fac_b], factories=[fac_b]
        ),
        catalog=catalog,
    )
    codes_b = {a.code for a in alerts_b.alerts}
    assert "FACTORY_UNPOWERED" not in codes_b
    assert "FACTORY_STARVING" in codes_b

    # Case C: Top-level Steeled Frame drops to 80% because RIP is empty ->
    # Stitched Iron Plate is starving for Wire -> Wire is starving for Copper Ingot ->
    # broken Copper Smelters ARE the true cause and MUST surface!
    machines_c = [
        _make_synth_machine(
            f"asm_{i}",
            "Build_AssemblerMk1_C",
            "Assembler",
            "Recipe_Alternate_ModularFrame_C",
            "Alternate: Steeled Frame",
            80.0,
            "degraded",
            input_inventory=[
                _inv("Desc_IronPlateReinforced_C", "Reinforced Iron Plate", 1.0, 1.0),
                _inv("Desc_SteelPipe_C", "Steel Pipe", 200.0, 100.0),
            ],
        )
        for i in range(4)
    ] + [
        _make_synth_machine(
            "rip_1",
            "Build_AssemblerMk1_C",
            "Assembler",
            "Recipe_Alternate_ReinforcedIronPlate_2_C",
            "Alternate: Stitched Iron Plate",
            70.0,
            "starving",
            input_inventory=[
                _inv("Desc_IronPlate_C", "Iron Plate", 200.0, 100.0),
                _inv("Desc_Wire_C", "Wire", 5.0, 1.0),
            ],
        ),
        _make_synth_machine(
            "wire_1",
            "Build_ConstructorMk1_C",
            "Constructor",
            "Recipe_Wire_C",
            "Wire",
            60.0,
            "starving",
            input_inventory=[
                _inv("Desc_CopperIngot_C", "Copper Ingot", 0.0, 0.0),
            ],
        ),
    ] + broken_copper_smelters

    harmless_c = find_harmless_internal_bp_machine_ids(machines_c, leaving, catalog)
    terminal_c = find_terminal_machine_ids(machines_c, leaving, catalog)
    causal_c = find_causal_internal_machine_ids(
        machines_c, terminal_c, catalog, harmless_internal_bp_ids=harmless_c
    )
    assert causal_c == {"rip_1", "wire_1", "smelter_unp", "smelter_starv"}

    health_c, flags_c, eff_c, _ = _rollup_factory_health(
        machines_c,
        harmless_internal_bp_ids=harmless_c,
        terminal_machine_ids=terminal_c,
        causal_internal_machine_ids=causal_c,
    )
    assert eff_c == pytest.approx(80.0)
    assert health_c == "warning"
    assert "unpowered_inferred" in flags_c

    fac_c = FactoryDetail(
        factory_id="fac-synth-mf-causal-chain",
        name="Synthetic Modular Frame",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=len(machines_c),
        active_machines=4,
        avg_efficiency=eff_c,
        health_status=health_c,
        inferred_flags=flags_c,
        power_mw=60.0,
        outputs=outputs,
        machines=machines_c,
    )
    alerts_c = analyze_alerts(
        factories_result=_FakeFactoriesContainer(
            summaries=[], all_factories=[fac_c], factories=[fac_c]
        ),
        catalog=catalog,
    )
    codes_c = {a.code for a in alerts_c.alerts}
    assert "FACTORY_UNPOWERED" in codes_c
    assert "FACTORY_STARVING" in codes_c

