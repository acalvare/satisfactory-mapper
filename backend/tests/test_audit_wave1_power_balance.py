"""Regression tests for Audit Wave 1 fixes across power, resources, balance, and fluid_diagnostics.

Operates strictly on local read-only fixtures (data/test-saves/latest.sav) and synthetic
in-memory objects / temporary SQLite DBs. Never touches /mnt/unraid or /mnt/c.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.analysis.balance import (
    analyze_balance,
    build_macro_graph,
    enrich_balance_with_history,
)
from app.analysis.factories import PlanScope, analyze_factories
from app.analysis.fluid_diagnostics import analyze_fluid_and_power_diagnostics
from app.analysis.power import _humanize_building_class, analyze_power
from app.analysis.rail_graph import build_rail_graph
from app.analysis.resources import analyze_resources
from app.analysis.trains import analyze_trains
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.parser.domain_extract import (
    FactoryBuildingData,
    InventoryItemData,
    PowerCircuitData,
    PowerInfoData,
    ResourceNodeData,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    BalanceSheetResponse,
    CarCapacityDetail,
    FactoryExtractorDetail,
    ItemBalanceRow,
    StationDetail,
    TrainDetail,
    Vec3M,
)


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@pytest.fixture(scope="module")
def latest_world(latest_sav_path: Path, tmp_path_factory: pytest.TempPathFactory) -> SaveWorld:
    cache_dir = tmp_path_factory.mktemp("wave1_sav_cache")
    return SaveWorld.from_file(latest_sav_path, cache_dir=cache_dir)


@pytest.fixture(scope="module")
def latest_analysis(latest_world: SaveWorld, catalog: GameCatalog) -> dict[str, Any]:
    facs = analyze_factories(latest_world, catalog, hide_legacy=False)
    rg = build_rail_graph(latest_world)
    trains = analyze_trains(latest_world, catalog, rg, factories_result=facs)
    power = analyze_power(latest_world, catalog, factories_result=facs)
    resources = analyze_resources(latest_world, catalog, factories_result=facs)
    return {
        "facs": facs,
        "rg": rg,
        "trains": trains,
        "power": power,
        "resources": resources,
    }


def _make_building(
    *,
    actor_id: str,
    short_class: str,
    category: str,
    recipe_class: str | None = None,
    current_potential: float = 1.0,
    current_production_boost: float = 1.0,
    is_producing: bool = True,
    is_production_paused: bool = False,
    last_prod_produce_dur: float = 0.0,
    last_prod_dur: float = 0.0,
    power_info: str | None = None,
    input_inventory: list[InventoryItemData] | None = None,
    output_inventory: list[InventoryItemData] | None = None,
    extractable_resource: str | None = None,
    current_fuel_class: str | None = None,
    current_fuel_amount: float = 0.0,
    has_fuel_cached: bool = True,
    fluid_box_m3: float | None = None,
) -> FactoryBuildingData:
    return FactoryBuildingData(
        actor_id=actor_id,
        class_path=f"/Game/{short_class}.{short_class}",
        short_class=short_class,
        category=category,  # type: ignore[arg-type]
        pos_cm=(0.0, 0.0, 0.0),
        quat=(0.0, 0.0, 0.0, 1.0),
        recipe_class=recipe_class,
        current_potential=current_potential,
        current_production_boost=current_production_boost,
        is_producing=is_producing,
        is_production_paused=is_production_paused,
        last_prod_produce_dur=last_prod_produce_dur,
        last_prod_dur=last_prod_dur,
        current_prod_produce_dur=0.0,
        current_prod_dur=0.0,
        power_info=power_info,
        input_inventory=input_inventory or [],
        output_inventory=output_inventory or [],
        potential_inventory=[],
        extractable_resource=extractable_resource,
        current_fuel_class=current_fuel_class,
        current_fuel_amount=current_fuel_amount,
        has_fuel_cached=has_fuel_cached,
        fluid_box_m3=fluid_box_m3,
        sort_rules=[],
        components=[],
    )


def _make_inv(item_short: str, qty: float, *, is_fluid: bool = False) -> InventoryItemData:
    return InventoryItemData(
        slot_index=0,
        item_class_path=f"/Game/{item_short}.{item_short}",
        item_short_class=item_short,
        raw_num_items=int(round(qty * 1000.0)) if is_fluid else int(round(qty)),
        is_fluid=is_fluid,
        quantity=qty,
        unit="m3" if is_fluid else "items",
    )


class _DummyWorld:
    """Minimal SaveWorld stub for deterministic unit tests."""

    def __init__(self, drop_pods: list[Any] | None = None) -> None:
        self._drop_pods = drop_pods or []
        self.body = b""

    def decode_class(self, short_cls: str) -> list[Any]:
        if short_cls == "BP_DropPod_C":
            return self._drop_pods
        return []

    def get_span(self, _actor_id: str) -> Any | None:
        return None


# ---------------------------------------------------------------------------
# 1. Power Analysis Fixes
# ---------------------------------------------------------------------------


def test_power_excludes_opened_drop_pods_and_humanizes_consumers(
    latest_world: SaveWorld, catalog: GameCatalog, latest_analysis: dict[str, Any]
) -> None:
    pwr = latest_analysis["power"]
    c28 = next(c for c in pwr.response.circuits if c.circuit_id == 28)

    # Opened BP_DropPod_C actors (+1,180 MW phantom load) are excluded: ~28,191.57 MW vs 29,371.57 MW
    assert 27500.0 < c28.consumption_mw < 28500.0
    assert c28.headroom_mw > 6500.0

    # Non-catalog powered classes are humanized (no raw UE class names)
    pwr_no_fac = analyze_power(latest_world, catalog)
    c28_nf = next(c for c in pwr_no_fac.response.circuits if c.circuit_id == 28)
    labels = {tc.label for tc in c28.top_consumers} | {tc.label for tc in c28_nf.top_consumers}
    assert "Hypertube Entrance" in labels
    assert "Electric Locomotive" in labels
    assert not any(lbl.startswith(("Build_", "BP_")) for lbl in labels)

    # Direct humanizer checks
    assert _humanize_building_class("Build_PipeHyperStart_C", catalog) == "Hypertube Entrance"
    assert _humanize_building_class("BP_Locomotive_C", catalog) == "Electric Locomotive"
    assert _humanize_building_class("Build_TrainStation_C", catalog) == "Train Station"
    assert _humanize_building_class("Build_TrainDockingStation_C", catalog) == "Freight Platform"
    assert (
        _humanize_building_class("Build_TrainDockingStationLiquid_C", catalog)
        == "Fluid Freight Platform"
    )
    assert _humanize_building_class("Build_CustomWidgetMk2_C", catalog) == "Custom Widget Mk2"


def test_power_fuel_buffer_mj_conversion_and_water_inventory_real_and_synthetic(
    latest_analysis: dict[str, Any], catalog: GameCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real save checks: Coal & Biofuel buffers no longer inflated by raw MJ; Water > 0 and healthy
    pwr = latest_analysis["power"]
    c28 = next(c for c in pwr.response.circuits if c.circuit_id == 28)
    c28_fuels = {f.fuel_item_class: f for f in c28.fuel_supplies}

    assert c28_fuels["Desc_Coal_C"].buffer_units < 2500.0
    assert c28_fuels["Desc_Biofuel_C"].buffer_units < 2500.0
    assert c28_fuels["Desc_Water_C"].buffer_units > 1000.0
    assert c28_fuels["Desc_Water_C"].status == "healthy"

    c0 = next(c for c in pwr.response.circuits if c.circuit_id == 0)
    c0_water = next(f for f in c0.fuel_supplies if f.fuel_item_class == "Desc_Water_C")
    assert c0_water.buffer_units > 40.0
    assert c0_water.status == "healthy"

    # Synthetic unit test: 150 MJ remaining on Coal (300 MJ/item) -> +0.5 item (NOT +150);
    # 375 MJ remaining on Liquid Fuel (750 MJ/m3) -> +0.5 m3; Water from input_inventory
    coal_gen = _make_building(
        actor_id="gen_coal_1",
        short_class="Build_GeneratorCoal_C",
        category="generator",
        current_fuel_class="/Game/Desc_Coal_C.Desc_Coal_C",
        current_fuel_amount=150.0,
        input_inventory=[
            _make_inv("Desc_Coal_C", 100.0),
            _make_inv("Desc_Water_C", 45.0, is_fluid=True),
        ],
        fluid_box_m3=None,
    )
    fuel_gen = _make_building(
        actor_id="gen_fuel_1",
        short_class="Build_GeneratorFuel_C",
        category="generator",
        current_fuel_class="/Game/Desc_LiquidFuel_C.Desc_LiquidFuel_C",
        current_fuel_amount=375.0,
        input_inventory=[_make_inv("Desc_LiquidFuel_C", 40.0, is_fluid=True)],
        fluid_box_m3=None,
    )
    circuits = [
        PowerCircuitData(
            actor_id="circuit_1",
            circuit_id=1,
            components=["gen_coal_1.PowerConnection", "gen_fuel_1.PowerConnection"],
        )
    ]
    pinfos = [
        PowerInfoData(
            component_id="gen_coal_1.PowerInfo",
            outer_path="gen_coal_1",
            target_consumption=0.0,
            base_production=75.0,
            dynamic_production_capacity=0.0,
            is_full_blast=True,
        ),
        PowerInfoData(
            component_id="gen_fuel_1.PowerInfo",
            outer_path="gen_fuel_1",
            target_consumption=0.0,
            base_production=250.0,
            dynamic_production_capacity=0.0,
            is_full_blast=True,
        ),
    ]
    monkeypatch.setattr("app.analysis.power.extract_power_circuits", lambda _w: circuits)
    monkeypatch.setattr("app.analysis.power.extract_power_info", lambda _w: pinfos)
    monkeypatch.setattr("app.analysis.power._extract_all_power_storage", lambda _w: [])

    res = analyze_power(_DummyWorld(), catalog, buildings=[coal_gen, fuel_gen])  # type: ignore[arg-type]
    fs = {f.fuel_item_class: f for f in res.response.circuits[0].fuel_supplies}
    assert fs["Desc_Coal_C"].buffer_units == pytest.approx(100.5, abs=0.01)
    assert fs["Desc_LiquidFuel_C"].buffer_units == pytest.approx(40.5, abs=0.01)
    assert fs["Desc_Water_C"].buffer_units == pytest.approx(45.0, abs=0.01)
    assert fs["Desc_Water_C"].status == "healthy"


def test_power_unpowered_excludes_fracking_and_detects_standby_disconnected(
    latest_analysis: dict[str, Any], catalog: GameCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real save: no Build_FrackingExtractor_C in unpowered_actor_ids; unwired machines detected
    pwr = latest_analysis["power"]
    assert not any("Build_FrackingExtractor_C" in aid for aid in pwr.unpowered_actor_ids)
    assert len(pwr.unpowered_actor_ids) == 6

    # Synthetic: FrackingExtractor excluded; disconnected idle machine with 0.1 MW standby included; paused excluded
    frack = _make_building(
        actor_id="frack_1",
        short_class="Build_FrackingExtractor_C",
        category="extractor",
        is_producing=False,
    )
    unwired = _make_building(
        actor_id="asm_unwired",
        short_class="Build_AssemblerMk1_C",
        category="production",
        recipe_class="/Game/Recipe_Motor_C.Recipe_Motor_C",
        is_producing=False,
        is_production_paused=False,
    )
    paused = _make_building(
        actor_id="asm_paused",
        short_class="Build_AssemblerMk1_C",
        category="production",
        recipe_class="/Game/Recipe_Motor_C.Recipe_Motor_C",
        is_producing=False,
        is_production_paused=True,
    )
    pinfos = [
        PowerInfoData(
            component_id="asm_unwired.PowerInfo",
            outer_path="asm_unwired",
            target_consumption=0.1,
            base_production=0.0,
            dynamic_production_capacity=0.0,
            is_full_blast=False,
        )
    ]
    monkeypatch.setattr("app.analysis.power.extract_power_circuits", lambda _w: [])
    monkeypatch.setattr("app.analysis.power.extract_power_info", lambda _w: pinfos)
    monkeypatch.setattr("app.analysis.power._extract_all_power_storage", lambda _w: [])

    res = analyze_power(_DummyWorld(), catalog, buildings=[frack, unwired, paused])  # type: ignore[arg-type]
    assert "frack_1" not in res.unpowered_actor_ids
    assert "asm_unwired" in res.unpowered_actor_ids
    assert "asm_paused" not in res.unpowered_actor_ids


def test_power_item_supply_uses_factory_extractors_duty_and_purity(
    catalog: GameCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    coal_gen = _make_building(
        actor_id="gen_coal_1",
        short_class="Build_GeneratorCoal_C",
        category="generator",
        current_fuel_class="/Game/Desc_Coal_C.Desc_Coal_C",
        input_inventory=[_make_inv("Desc_Coal_C", 100.0), _make_inv("Desc_Water_C", 50.0, is_fluid=True)],
    )
    # Empty-buffer Miner Mk.2 at 100% clock on Pure node (base 120 * 2.0 = 240) running at 50% duty -> 120/min
    miner = _make_building(
        actor_id="miner_coal_empty",
        short_class="Build_MinerMk2_C",
        category="extractor",
        current_potential=1.0,
        is_producing=True,
        last_prod_produce_dur=150.0,
        last_prod_dur=300.0,
        output_inventory=[],
    )
    fake_facs = SimpleNamespace(
        machine_to_factory={},
        all_factories=[],
        factory_extractors={
            "fac-coal": [
                FactoryExtractorDetail(
                    actor_id="miner_coal_empty",
                    building_class="Build_MinerMk2_C",
                    building_name="Miner Mk.2",
                    resource_class="Desc_Coal_C",
                    resource_name="Coal",
                    purity="pure",
                    pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
                )
            ]
        },
    )
    circuits = [
        PowerCircuitData(
            actor_id="circuit_1",
            circuit_id=1,
            components=["gen_coal_1.PowerConnection"],
        )
    ]
    pinfos = [
        PowerInfoData(
            component_id="gen_coal_1.PowerInfo",
            outer_path="gen_coal_1",
            target_consumption=0.0,
            base_production=75.0,
            dynamic_production_capacity=0.0,
            is_full_blast=True,
        )
    ]
    monkeypatch.setattr("app.analysis.power.extract_power_circuits", lambda _w: circuits)
    monkeypatch.setattr("app.analysis.power.extract_power_info", lambda _w: pinfos)
    monkeypatch.setattr("app.analysis.power._extract_all_power_storage", lambda _w: [])

    res = analyze_power(
        _DummyWorld(),  # type: ignore[arg-type]
        catalog,
        factories_result=fake_facs,
        buildings=[coal_gen, miner],
    )
    coal_sup = next(f for f in res.response.circuits[0].fuel_supplies if f.fuel_item_class == "Desc_Coal_C")
    assert coal_sup.supply_per_min == pytest.approx(120.0, abs=0.01)


# ---------------------------------------------------------------------------
# 2. Resource Audit Fixes
# ---------------------------------------------------------------------------


def test_resources_reconciles_with_balance_and_never_labels_tapped_untapped(
    latest_world: SaveWorld, catalog: GameCatalog, latest_analysis: dict[str, Any]
) -> None:
    res = latest_analysis["resources"]
    bal_all = analyze_balance(
        latest_world,
        catalog,
        hide_legacy=False,
        factories_result=latest_analysis["facs"],
        trains_result=latest_analysis["trains"],
        resources_result=res,
    )

    # No "Untapped" summary row may ever have tapped nodes or extraction rate
    for row in res.summary_by_resource:
        if "Untapped" in row.resource_name:
            assert row.tapped_nodes == 0
            assert row.current_extraction_per_min == 0.0

    # Active empty-buffer miners are resolved (Iron, Coal, Copper, Raw Quartz all credited)
    bal_by_ic = {r.item_class: r for r in bal_all.response.items}
    for row in res.summary_by_resource:
        if row.resource_class in bal_by_ic:
            assert row.current_extraction_per_min == pytest.approx(
                bal_by_ic[row.resource_class].live_prod, abs=0.05
            )

    # Stopped extractors (Limestone, SAM) report 0.0 extraction instead of 100% clock rate
    res_by_ic = {r.resource_class: r for r in res.summary_by_resource}
    assert res_by_ic["Desc_Stone_C"].current_extraction_per_min == 0.0
    assert res_by_ic["Desc_SAM_C"].current_extraction_per_min == 0.0


def test_resources_synthetic_duty_cycle_and_tapped_unmapped_label(
    catalog: GameCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    nodes = [
        ResourceNodeData(
            actor_id="node_1",
            class_path="BP_ResourceNode_C",
            node_kind="node",
            pos_cm=(0.0, 0.0, 0.0),
            quat=(0.0, 0.0, 0.0, 1.0),
            resources_left=0,
            purity_override=None,
            resource_class_override=None,
            state=None,
        ),
        ResourceNodeData(
            actor_id="node_2",
            class_path="BP_ResourceNode_C",
            node_kind="node",
            pos_cm=(5000.0, 0.0, 0.0),
            quat=(0.0, 0.0, 0.0, 1.0),
            resources_left=0,
            purity_override=None,
            resource_class_override=None,
            state=None,
        ),
        ResourceNodeData(
            actor_id="node_3",
            class_path="BP_ResourceNode_C",
            node_kind="node",
            pos_cm=(10000.0, 0.0, 0.0),
            quat=(0.0, 0.0, 0.0, 1.0),
            resources_left=0,
            purity_override=None,
            resource_class_override=None,
            state=None,
        ),
    ]
    # node_1: Miner Mk.2 at 50% duty cycle with empty buffer resolved via factories_result
    m1 = _make_building(
        actor_id="miner_1",
        short_class="Build_MinerMk2_C",
        category="extractor",
        extractable_resource="node_1",
        current_potential=1.0,
        is_producing=True,
        last_prod_produce_dur=150.0,
        last_prod_dur=300.0,
        output_inventory=[],
    )
    # node_2: Stopped miner (last_prod_produce_dur == 0) -> 0.0/min, unmapped resource -> "Tapped (unmapped resource)"
    m2 = _make_building(
        actor_id="miner_2",
        short_class="Build_MinerMk1_C",
        category="extractor",
        extractable_resource="node_2",
        current_potential=2.0,
        is_producing=False,
        last_prod_produce_dur=0.0,
        last_prod_dur=300.0,
        output_inventory=[],
    )
    fake_facs = SimpleNamespace(
        unpowered_machine_ids=set(),
        factory_extractors={
            "fac-iron": [
                FactoryExtractorDetail(
                    actor_id="miner_1",
                    building_class="Build_MinerMk2_C",
                    building_name="Miner Mk.2",
                    resource_class="Desc_OreIron_C",
                    resource_name="Iron Ore",
                    purity="unmapped",
                    pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
                )
            ]
        },
    )
    monkeypatch.setattr("app.analysis.resources.extract_resource_nodes", lambda _w: nodes)

    audit = analyze_resources(
        _DummyWorld(),  # type: ignore[arg-type]
        catalog,
        lookup={},
        buildings=[m1, m2],
        factories_result=fake_facs,
    )
    by_node = {n.actor_id: n for n in audit.nodes}
    assert by_node["node_1"].resource_class == "Desc_OreIron_C"
    assert by_node["node_1"].current_rate_per_min == pytest.approx(60.0, abs=0.01)
    assert by_node["node_2"].current_rate_per_min == 0.0
    assert by_node["node_2"].resource_name == "Tapped (unmapped resource)"
    assert by_node["node_3"].resource_name == "Untapped (purity unmapped)"

    by_sum = {s.resource_class: s for s in audit.summary_by_resource}
    assert by_sum["tapped_unmapped"].resource_name == "Tapped (unmapped resource)"
    assert by_sum["unmapped"].tapped_nodes == 0


# ---------------------------------------------------------------------------
# 3. Balance Sheet, Fluid Buffers, Nuclear Waste, Legacy Filtering, Sparklines
# ---------------------------------------------------------------------------


def test_balance_fluid_buffers_water_locations_and_stored_reconciliation(
    latest_world: SaveWorld, catalog: GameCatalog, latest_analysis: dict[str, Any]
) -> None:
    bal_all = analyze_balance(
        latest_world,
        catalog,
        hide_legacy=False,
        factories_result=latest_analysis["facs"],
        trains_result=latest_analysis["trains"],
        resources_result=latest_analysis["resources"],
    )

    # Industrial Fluid Buffers included in stored_total and locations_by_item (>24,000 m3)
    tank_locs = [
        loc
        for locs in bal_all.locations_by_item.values()
        for loc in locs
        if loc.kind == "storage" and "Industrial Fluid Buffer" in loc.label
    ]
    assert len(tank_locs) == 13
    assert sum(loc.stored_units for loc in tank_locs) > 24000.0

    # Coal generator supplemental Water (+1,080 m3/min) included in Desc_Water_C consumer locations
    water_row = next(r for r in bal_all.response.items if r.item_class == "Desc_Water_C")
    water_cons_locs = [
        loc for loc in bal_all.locations_by_item["Desc_Water_C"] if loc.kind == "consumer"
    ]
    assert any("Coal-Powered Generator" in loc.label for loc in water_cons_locs)
    assert sum(loc.rate_per_min for loc in water_cons_locs) == pytest.approx(
        water_row.live_cons, abs=0.2
    )

    # Every item's stored_total reconciles with sum(locations_by_item.stored_units)
    for row in bal_all.response.items:
        locs = bal_all.locations_by_item.get(row.item_class, [])
        loc_sum = sum(loc.stored_units for loc in locs)
        assert row.stored_total == pytest.approx(loc_sum, abs=0.25), (
            f"{row.item_class}: stored_total={row.stored_total} vs sum(locations)={loc_sum}"
        )


def test_balance_nuclear_waste_and_sink_rate_synthetic(catalog: GameCatalog) -> None:
    # Uranium Nuclear generator @ 150% clock, 80% live eff -> 15 max / 12 live Uranium Waste + 360 Water
    nuc_u = _make_building(
        actor_id="nuc_u_1",
        short_class="Build_GeneratorNuclear_C",
        category="generator",
        current_potential=1.5,
        is_producing=True,
        last_prod_produce_dur=240.0,
        last_prod_dur=300.0,
        current_fuel_class="/Game/Desc_NuclearFuelRod_C.Desc_NuclearFuelRod_C",
        input_inventory=[_make_inv("Desc_Water_C", 50.0, is_fluid=True)],
    )
    # Plutonium Nuclear generator @ 200% clock, 50% live eff -> 2 max / 1 live Plutonium Waste
    nuc_p = _make_building(
        actor_id="nuc_p_1",
        short_class="Build_GeneratorNuclear_C",
        category="generator",
        current_potential=2.0,
        is_producing=True,
        last_prod_produce_dur=150.0,
        last_prod_dur=300.0,
        current_fuel_class="/Game/Desc_PlutoniumFuelRod_C.Desc_PlutoniumFuelRod_C",
        input_inventory=[_make_inv("Desc_Water_C", 50.0, is_fluid=True)],
    )
    # Idle sink with static input_inventory must NOT credit sink_rate
    idle_sink = _make_building(
        actor_id="sink_idle_1",
        short_class="Build_ResourceSink_C",
        category="sink",
        is_producing=False,
        input_inventory=[_make_inv("Desc_IronPlate_C", 500.0)],
    )

    bal = analyze_balance(
        _DummyWorld(),  # type: ignore[arg-type]
        catalog,
        buildings=[nuc_u, nuc_p, idle_sink],
        stations=[],
        platforms=[],
        trains=[],
    )
    rows = {r.item_class: r for r in bal.response.items}

    assert rows["Desc_NuclearWaste_C"].max_prod == pytest.approx(15.0, abs=0.01)
    assert rows["Desc_NuclearWaste_C"].live_prod == pytest.approx(12.0, abs=0.01)
    assert rows["Desc_PlutoniumWaste_C"].max_prod == pytest.approx(2.0, abs=0.01)
    assert rows["Desc_PlutoniumWaste_C"].live_prod == pytest.approx(1.0, abs=0.01)
    assert rows["Desc_Water_C"].max_cons == pytest.approx(240.0 * 1.5 + 240.0 * 2.0, abs=0.01)
    assert len([l for l in bal.locations_by_item["Desc_Water_C"] if l.kind == "consumer"]) == 2

    assert rows["Desc_IronPlate_C"].sink_rate == 0.0
    assert rows["Desc_IronPlate_C"].stored_total == pytest.approx(500.0, abs=0.01)
    sink_locs = [l for l in bal.locations_by_item["Desc_IronPlate_C"] if l.kind == "sink"]
    assert len(sink_locs) == 1
    assert sink_locs[0].rate_per_min == 0.0
    assert sink_locs[0].stored_units == 500.0


def test_balance_plan_only_extractors_hide_legacy_and_rail_capacity(
    latest_world: SaveWorld, catalog: GameCatalog, latest_analysis: dict[str, Any]
) -> None:
    facs = latest_analysis["facs"]
    trains = latest_analysis["trains"]
    res = latest_analysis["resources"]

    # 1. plan_only=True includes belt-cut Crude Oil extractors linked to fac-rubber-plastic
    scope = PlanScope(factory_ids={"fac-rubber-plastic"})
    bal_po = analyze_balance(
        latest_world,
        catalog,
        hide_legacy=True,
        plan_only=True,
        plan_scope=scope,
        factories_result=facs,
        trains_result=trains,
        resources_result=res,
    )
    oil_po = next((r for r in bal_po.response.items if r.item_class == "Desc_LiquidOil_C"), None)
    assert oil_po is not None
    assert oil_po.max_prod > 0.0
    assert oil_po.live_prod > 0.0

    # 2. hide_legacy=True excludes Obsolete train and Legacy platforms
    bal_act = analyze_balance(
        latest_world,
        catalog,
        hide_legacy=True,
        factories_result=facs,
        trains_result=trains,
        resources_result=res,
    )
    all_act_labels = [
        loc.label for locs in bal_act.locations_by_item.values() for loc in locs
    ]
    assert not any("Obsolete" in lbl or "Legacy" in lbl for lbl in all_act_labels)

    # 3. Synthetic train rail_capacity excludes non-self-driving and derailed trains
    stopped_train = TrainDetail(
        train_id="tr_manual",
        actor_id="BP_Train_C_1",
        name="Manual Train",
        consist="L-W",
        loco_count=1,
        wagon_count=1,
        self_driving_enabled=False,
        is_derailed=False,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        car_capacities=[
            CarCapacityDetail(
                slot_index=1,
                vehicle_actor_id="wagon_1",
                item_class="Desc_OreIron_C",
                max_throughput_per_min=400.0,
            )
        ],
    )
    derailed_train = TrainDetail(
        train_id="tr_derailed",
        actor_id="BP_Train_C_2",
        name="Derailed Train",
        consist="L-W",
        loco_count=1,
        wagon_count=1,
        self_driving_enabled=True,
        is_derailed=True,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        car_capacities=[
            CarCapacityDetail(
                slot_index=1,
                vehicle_actor_id="wagon_2",
                item_class="Desc_OreIron_C",
                max_throughput_per_min=300.0,
            )
        ],
    )
    active_train = TrainDetail(
        train_id="tr_active",
        actor_id="BP_Train_C_3",
        name="Active Iron Train",
        consist="L-W",
        loco_count=1,
        wagon_count=1,
        self_driving_enabled=True,
        is_derailed=False,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        car_capacities=[
            CarCapacityDetail(
                slot_index=1,
                vehicle_actor_id="wagon_3",
                item_class="Desc_OreIron_C",
                max_throughput_per_min=250.0,
            )
        ],
    )
    fake_trains = SimpleNamespace(
        stations=[
            StationDetail(
                station_id="st_1",
                actor_id="Build_TrainStation_C_1",
                identifier_path="Ident_1",
                name="Iron Depot",
                pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
                heading_deg=0.0,
                platforms=[],
            )
        ],
        trains=[stopped_train, derailed_train, active_train],
    )
    bal_tr = analyze_balance(
        _DummyWorld(),  # type: ignore[arg-type]
        catalog,
        buildings=[],
        trains_result=fake_trains,
    )
    iron_row = next(r for r in bal_tr.response.items if r.item_class == "Desc_OreIron_C")
    assert iron_row.rail_capacity == pytest.approx(250.0, abs=0.01)


def test_macro_graph_hide_legacy_does_not_resurrect_legacy_stations(
    latest_world: SaveWorld, catalog: GameCatalog, latest_analysis: dict[str, Any]
) -> None:
    mg = build_macro_graph(
        latest_world,
        catalog,
        hide_legacy=True,
        factories_result=latest_analysis["facs"],
        trains_result=latest_analysis["trains"],
    )
    assert not any(n.is_legacy for n in mg.nodes)
    assert not any(n.kind == "station" and "Legacy" in n.label for n in mg.nodes)
    # Dropped legacy factories must not appear as standalone station nodes
    legacy_fac_ids = {
        f.factory_id for f in latest_analysis["facs"].all_factories if f.is_legacy
    }
    legacy_station_shorts = {
        st_id.rsplit(".", 1)[-1]
        for st_id, fid in latest_analysis["facs"].station_to_factory.items()
        if fid in legacy_fac_ids
    }
    for n in mg.nodes:
        if n.kind == "station":
            assert n.id.removeprefix("st:") not in legacy_station_shorts


def test_enrich_balance_with_history_plan_only_and_hide_legacy(tmp_path: Path) -> None:
    db = Database(tmp_path / "hist.db")
    s1, _ = db.insert_snapshot(
        filename="s1.sav",
        save_hash="h1",
        save_timestamp="2026-12-24T08:00:00+00:00",
        build_version=517554,
        play_duration_sec=1000,
    )
    s2, _ = db.insert_snapshot(
        filename="s2.sav",
        save_hash="h2",
        save_timestamp="2026-12-31T08:00:00+00:00",
        build_version=588266,
        play_duration_sec=2000,
    )
    # Global metrics in DB include +300/min legacy production on both snapshots,
    # with active production rising +20/min (1000->1020 active; 1300->1320 global).
    db.save_item_metrics(
        s1,
        [{"item_class": "Desc_Wire_C", "live_prod": 1300.0, "live_cons": 1200.0}],
    )
    db.save_item_metrics(
        s2,
        [{"item_class": "Desc_Wire_C", "live_prod": 1320.0, "live_cons": 1200.0}],
    )

    base_row = ItemBalanceRow(
        item_class="Desc_Wire_C",
        display_name="Wire",
        form="RF_SOLID",
        live_prod=1020.0,
        live_cons=1200.0,
        net_live=-180.0,
    )

    # 1. plan_only=True suppresses global sparklines & deltas completely
    po_resp = BalanceSheetResponse(
        snapshot_id=s2,
        save_hash="h2",
        hide_legacy=True,
        plan_only=True,
        items=[base_row],
    )
    po_enriched = enrich_balance_with_history(po_resp, db, hide_legacy=True, plan_only=True)
    po_item = po_enriched.items[0]
    assert po_item.sparkline_live_prod == []
    assert po_item.sparkline_net == []
    assert po_item.delta_live_prod is None
    assert po_item.delta_net is None

    # 2. hide_legacy=True aligns final sparkline point to active row and preserves true delta (+20)
    hl_resp = BalanceSheetResponse(
        snapshot_id=s2,
        save_hash="h2",
        hide_legacy=True,
        plan_only=False,
        items=[base_row],
    )
    hl_enriched = enrich_balance_with_history(hl_resp, db, hide_legacy=True, plan_only=False)
    hl_item = hl_enriched.items[0]
    assert hl_item.sparkline_live_prod[-1] == pytest.approx(1020.0, abs=0.01)
    assert hl_item.sparkline_net[-1] == pytest.approx(-180.0, abs=0.01)
    assert hl_item.delta_live_prod == pytest.approx(20.0, abs=0.01)
    assert hl_item.delta_net == pytest.approx(20.0, abs=0.01)


# ---------------------------------------------------------------------------
# 4. Fluid Diagnostics Unit Formatting Fix
# ---------------------------------------------------------------------------


def test_fluid_diagnostics_unit_spacing(
    catalog: GameCatalog, latest_analysis: dict[str, Any]
) -> None:
    diag = analyze_fluid_and_power_diagnostics(
        latest_analysis["facs"],
        latest_analysis["power"],
        catalog=catalog,
    )
    assert len(diag.isolated_generator_sites) > 0
    for site in diag.isolated_generator_sites:
        for text in (site.summary, site.detail, site.diagnosis):
            assert "Fuelm3/min" not in text
            assert "\u2014" not in text
        if site.fuel_budget.fuel_item_name == "Fuel":
            assert "Fuel m3/min" in site.summary
            assert "Fuel m3/min" in site.detail
            assert "Fuel m3/min" in site.diagnosis
