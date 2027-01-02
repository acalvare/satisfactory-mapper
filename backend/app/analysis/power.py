"""Power grid circuit analysis, variable power, Somersloop boost, and battery health.

Computes per-circuit balance from saved FGCircuit/FGPowerCircuit,
FGPowerInfoComponent (mTargetConsumption, mBaseProduction,
mDynamicProductionCapacity, mIsFullBlast), and PowerStorage (mPowerStore).

Never reads or exposes unsaved runtime fields (mIsFuseTriggered / fuse_triggered,
mHasPower). Instead emits `deficit_inferred` (inferred=True) whenever
consumption exceeds capacity or batteries are draining, along with battery
drain ETA, generator cluster health, fuel supply status, and inferred unpowered
machine actor IDs.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import re
from typing import Any

from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    FactoryBuildingData,
    PowerCircuitData,
    PowerInfoData,
    PowerStorageData,
    extract_factory_buildings,
    extract_power_circuits,
    extract_power_info,
    extract_power_storage,
    prop_bool,
    prop_float,
    prop_obj_ref_path,
    short_class_name,
    unreal_cm_to_m,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    FuelSupplyStatus,
    GeneratorSummary,
    PowerCircuitDetail,
    PowerConsumerSummary,
    PowerGridResponse,
)

# Supplemental water consumption at 100% clock (m3/min) for generators requiring water
GENERATOR_SUPPLEMENTAL_WATER_M3_MIN: dict[str, float] = {
    "Build_GeneratorCoal_C": 45.0,
    "Build_GeneratorNuclear_C": 240.0,
}

# Continuous-burn generators that burn fuel even on 0 MW dead circuits (excludes Biomass)
CONTINUOUS_BURN_GENERATOR_CLASSES: frozenset[str] = frozenset(
    {
        "Build_GeneratorFuel_C",
        "Build_GeneratorCoal_C",
        "Build_GeneratorNuclear_C",
    }
)

# Fallback nominal fuel rate at 100% clock when catalog energy metadata is unavailable
_FALLBACK_GEN_FUEL_PER_MIN: dict[str, float] = {
    "Build_GeneratorFuel_C": 20.0,
    "Build_GeneratorCoal_C": 15.0,
    "Build_GeneratorNuclear_C": 0.2,
}

# Fallback nominal capacity (MW) at 100% clock
_FALLBACK_GEN_BASE_MW: dict[str, float] = {
    "Build_GeneratorFuel_C": 250.0,
    "Build_GeneratorCoal_C": 75.0,
    "Build_GeneratorNuclear_C": 2500.0,
}

# Alien Power Augmenter base production (MW) and percentage boost
ALIEN_AUGMENTER_BASE_MW: float = 500.0
ALIEN_AUGMENTER_UNFUELED_BOOST_PCT: float = 10.0
ALIEN_AUGMENTER_FUELED_BOOST_PCT: float = 30.0

_PURITY_MULTIPLIERS: dict[str, float] = {
    "impure": 0.5,
    "normal": 1.0,
    "pure": 2.0,
}

# Friendly display names for non-catalog powered world actors in top_consumers
_NON_CATALOG_BUILDING_NAMES: dict[str, str] = {
    "Build_PipeHyperStart_C": "Hypertube Entrance",
    "Build_PipeHyper_C": "Hypertube",
    "BP_Locomotive_C": "Electric Locomotive",
    "Build_TrainStation_C": "Train Station",
    "Build_TrainDockingStation_C": "Freight Platform",
    "Build_TrainDockingStationLiquid_C": "Fluid Freight Platform",
    "BP_DropPod_C": "Crash Site Drop Pod",
    "Build_JumpPadAdjustable_C": "Jump Pad",
    "Build_JumpPad_C": "Jump Pad",
    "Build_Elevator_C": "Personnel Elevator",
    "Build_LandingPad_C": "U-Jelly Landing Pad",
    "Equip_HoverPack_C": "Hoverpack",
    "Build_RadarTower_C": "Radar Tower",
    "Build_DroneStation_C": "Drone Port",
    "Build_Portal_C": "Main Portal",
    "Build_PortalSatellite_C": "Satellite Portal",
    "Build_LightsControlPanel_C": "Lights Control Panel",
    "Build_StreetLight_C": "Street Light",
    "Build_FloodlightWall_C": "Wall Mounted Flood Light",
    "Build_FloodlightPole_C": "Flood Light Tower",
    "Build_CeilingLight_C": "Ceiling Light",
    "Build_PipelinePump_C": "Pipeline Pump Mk.1",
    "Build_PipelinePumpMK2_C": "Pipeline Pump Mk.2",
    "Build_PipelinePumpMk2_C": "Pipeline Pump Mk.2",
}

_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _humanize_building_class(cls_short: str, catalog: GameCatalog) -> str:
    """Resolve a human-readable display name for catalog or non-catalog powered actors."""
    cat_name = catalog.buildings.get(cls_short, {}).get("display_name")
    if cat_name:
        return str(cat_name)
    known = _NON_CATALOG_BUILDING_NAMES.get(cls_short)
    if known:
        return known
    cleaned = cls_short
    for prefix in ("Build_", "BP_", "Equip_"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    if cleaned.endswith("_C"):
        cleaned = cleaned[:-2]
    cleaned = cleaned.replace("_", " ").strip()
    cleaned = _CAMEL_SPLIT_RE.sub(" ", cleaned)
    return cleaned or cls_short


@dataclass
class PowerAnalysisResult:
    """Rich power analysis output consumed by routes, alerts, and map layers."""

    response: PowerGridResponse
    actor_to_circuit: dict[str, int] = field(default_factory=dict)
    unpowered_actor_ids: set[str] = field(default_factory=set)
    circuit_centroids: dict[int, tuple[float, float]] = field(default_factory=dict)
    battery_drain_eta_min: dict[int, float | None] = field(default_factory=dict)
    starved_generators: list[dict[str, Any]] = field(default_factory=list)
    machine_power_mw: dict[str, tuple[float, str]] = field(default_factory=dict)
    primary_circuit_id: int | None = None
    dead_circuit_ids: set[int] = field(default_factory=set)


def _extract_all_power_storage(world: SaveWorld) -> list[PowerStorageData]:
    """Extract both Build_PowerStorage_C and Build_PowerStorageMk1_C batteries."""
    batteries = extract_power_storage(world)
    seen = {b.actor_id for b in batteries}
    buf = world.body
    for short_cls in ("Build_PowerStorageMk1_C",):
        for dec in world.decode_class(short_cls):
            if dec.instance_name in seen:
                continue
            props = dec.properties
            batteries.append(
                PowerStorageData(
                    actor_id=dec.instance_name,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    power_store=prop_float(buf, props, "mPowerStore", 0.0),
                    power_store_capacity=prop_float(buf, props, "mPowerStoreCapacity", 100.0),
                    power_info=prop_obj_ref_path(buf, props, "mPowerInfo"),
                )
            )
            seen.add(dec.instance_name)
    return batteries


def _count_somersloops(building: FactoryBuildingData) -> int:
    count = 0
    for item in building.potential_inventory:
        if "WAT1" in item.item_short_class or "Somersloop" in item.item_short_class:
            count += int(round(item.quantity))
    return count


def compute_building_expected_power_mw(
    building: FactoryBuildingData,
    catalog: GameCatalog,
) -> float:
    """Compute rated power draw in MW using catalog variable power & Somersloop exponents."""
    short = building.short_class
    if short not in catalog.buildings:
        return 0.0
    clock = max(0.0, float(building.current_potential))
    boost = max(1.0, float(building.current_production_boost))
    somersloops = _count_somersloops(building)
    recipe_key: str | None = None
    if building.recipe_class:
        rec_short = short_class_name(building.recipe_class)
        if rec_short in catalog.recipes:
            recipe_key = rec_short
    try:
        return catalog.compute_machine_power_mw(
            short,
            clock_ratio=clock,
            somersloop_count=somersloops,
            recipe_key_or_display=recipe_key,
            production_boost=boost if boost > 1.0 else None,
        )
    except ValueError:
        return 0.0


def _owner_actor_from_component(comp_path: str) -> str:
    """Strip trailing component suffix (e.g. '.PowerConnection' or '.PowerInput')."""
    if "." not in comp_path:
        return comp_path
    return comp_path.rsplit(".", 1)[0]


def _estimate_generator_fuel_demand_per_min(
    gen: FactoryBuildingData,
    catalog: GameCatalog,
    fuel_short: str,
    rated_mw: float,
) -> float:
    """Estimate fuel consumption per minute (items/min or m3/min) for an active generator."""
    if rated_mw <= 0.0 or not fuel_short:
        return 0.0
    item_meta = catalog.items.get(fuel_short)
    if not item_meta:
        return 0.0
    energy_mj = float(item_meta.get("energy_value", 0.0))
    if energy_mj <= 0.0:
        return 0.0
    # In Satisfactory Docs, fluid energy_value is MJ per liter (0.001 m3);
    # dividing by 1000 converts liters/min to m3/min.
    # Solid energy_value is MJ per item.
    if catalog.is_fluid(fuel_short):
        liters_per_min = (rated_mw * 60.0) / energy_mj
        return liters_per_min / 1000.0
    return (rated_mw * 60.0) / energy_mj


def _compute_generator_rated_mw(gen: FactoryBuildingData, catalog: GameCatalog) -> float:
    b_meta = catalog.buildings.get(gen.short_class, {})
    base_mw = float(b_meta.get("power_production_mw", 0.0))
    if base_mw <= 0.0:
        if gen.short_class == "Build_GeneratorIntegratedBiomass_C":
            base_mw = 20.0
        elif gen.short_class == "Build_GeneratorGeoThermal_C":
            base_mw = 200.0
        elif gen.short_class == "Build_AlienPowerBuilding_C":
            base_mw = ALIEN_AUGMENTER_BASE_MW
    clock = max(0.0, float(gen.current_potential))
    return base_mw * clock


def analyze_power(
    world: SaveWorld,
    catalog: GameCatalog,
    *,
    snapshot_id: int = 0,
    save_hash: str = "",
    factories_result: Any | None = None,
    buildings: list[FactoryBuildingData] | None = None,
) -> PowerAnalysisResult:
    """Analyze all power circuits, generators, fuel buffers, batteries, and unpowered loads."""
    circuits: list[PowerCircuitData] = extract_power_circuits(world)
    power_infos: list[PowerInfoData] = extract_power_info(world)
    batteries: list[PowerStorageData] = _extract_all_power_storage(world)
    all_buildings: list[FactoryBuildingData] = (
        buildings
        if buildings is not None
        else extract_factory_buildings(world, include_inventories=True)
    )

    pinfo_by_outer: dict[str, PowerInfoData] = {}
    pinfo_by_id: dict[str, PowerInfoData] = {}
    for pi in power_infos:
        pinfo_by_id[pi.component_id] = pi
        if pi.outer_path:
            pinfo_by_outer[pi.outer_path] = pi

    building_by_id: dict[str, FactoryBuildingData] = {b.actor_id: b for b in all_buildings}
    battery_by_id: dict[str, PowerStorageData] = {b.actor_id: b for b in batteries}

    # Exclude opened/looted Crash Site Drop Pods (0 MW once opened in-game,
    # though serialized mTargetConsumption retains original unlock wattage).
    opened_drop_pod_ids: set[str] = set()
    if hasattr(world, "decode_class"):
        for dec in world.decode_class("BP_DropPod_C"):
            if prop_bool(dec.properties, "mHasBeenOpened", False) or prop_bool(
                dec.properties, "mHasBeenLooted", False
            ):
                opened_drop_pod_ids.add(dec.instance_name)

    # Optional factory mapping from analysis/factories.py
    machine_to_factory: dict[str, str] = {}
    factory_names: dict[str, str] = {}
    factory_is_legacy: dict[str, bool] = {}
    factory_in_plan: dict[str, bool] = {}
    extractor_traced_info: dict[str, tuple[str | None, str]] = {}
    if factories_result is not None:
        machine_to_factory = dict(getattr(factories_result, "machine_to_factory", {}) or {})
        fac_list = (
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "factories", None)
            or getattr(factories_result, "summaries", None)
            or []
        )
        for f in fac_list:
            factory_names[f.factory_id] = f.name
            factory_is_legacy[f.factory_id] = bool(getattr(f, "is_legacy", False))
            factory_in_plan[f.factory_id] = bool(getattr(f, "in_plan", False))
        for ext_list in (getattr(factories_result, "factory_extractors", None) or {}).values():
            for fe in ext_list or []:
                eaid = getattr(fe, "actor_id", None)
                if not eaid:
                    continue
                rc = getattr(fe, "resource_class", None)
                pur = str(getattr(fe, "purity", "") or "").strip().lower()
                prev = extractor_traced_info.get(str(eaid))
                resolved_rc = short_class_name(str(rc)) if rc else (prev[0] if prev else None)
                resolved_pur = pur if pur in _PURITY_MULTIPLIERS else (prev[1] if prev else "")
                extractor_traced_info[str(eaid)] = (resolved_rc, resolved_pur)

    # Pre-calculate per-building power draw (saved target vs formula fallback)
    machine_power_mw: dict[str, tuple[float, str]] = {}
    for b in all_buildings:
        if b.category == "generator":
            continue
        pi = pinfo_by_id.get(b.power_info) if b.power_info else pinfo_by_outer.get(b.actor_id)
        formula_mw = compute_building_expected_power_mw(b, catalog)
        if pi is not None and pi.target_consumption > 0.0:
            machine_power_mw[b.actor_id] = (pi.target_consumption, "saved_target")
        elif pi is not None and not b.is_producing:
            machine_power_mw[b.actor_id] = (pi.target_consumption, "saved_target")
        elif b.is_producing and formula_mw > 0.0:
            machine_power_mw[b.actor_id] = (formula_mw, "formula_inferred")
        else:
            machine_power_mw[b.actor_id] = (0.0, "saved_target" if pi is not None else "formula_inferred")

    # Estimate global item supply rates from active producers/extractors for fuel supply comparison
    item_supply_per_min: dict[str, float] = defaultdict(float)
    for b in all_buildings:
        if b.category == "production" and b.recipe_class and not b.is_production_paused:
            rec_short = short_class_name(b.recipe_class)
            rec = catalog.recipes.get(rec_short)
            if rec:
                clock = max(0.0, b.current_potential)
                boost = max(1.0, b.current_production_boost)
                eff = 1.0 if b.is_producing else 0.0
                if b.last_prod_dur > 0.0:
                    eff = max(0.0, min(1.0, b.last_prod_produce_dur / b.last_prod_dur))
                for prod in rec.get("products", []):
                    item_supply_per_min[prod["item_class"]] += (
                        float(prod.get("per_min", 0.0)) * clock * boost * eff
                    )
        elif b.category == "extractor" and not b.is_production_paused:
            if b.last_prod_dur > 0.0:
                eff = max(0.0, min(1.0, b.last_prod_produce_dur / b.last_prod_dur))
            elif b.current_prod_dur > 0.0:
                eff = max(0.0, min(1.0, b.current_prod_produce_dur / b.current_prod_dur))
            else:
                eff = 1.0 if b.is_producing else 0.0
            if eff <= 0.0:
                continue
            b_meta = catalog.buildings.get(b.short_class, {})
            base_rate = float(b_meta.get("base_rate_per_min", 0.0) or 0.0)
            clock = max(0.0, b.current_potential)
            traced_rc, traced_purity = extractor_traced_info.get(b.actor_id, (None, ""))
            purity_mult = _PURITY_MULTIPLIERS.get(traced_purity, 1.0)
            res_cls: str | None = None
            if b.short_class == "Build_WaterPump_C":
                res_cls = "Desc_Water_C"
            elif b.short_class == "Build_OilPump_C":
                res_cls = "Desc_LiquidOil_C"
            elif b.output_inventory:
                res_cls = b.output_inventory[0].item_short_class
            elif traced_rc:
                res_cls = traced_rc
            if res_cls and base_rate > 0.0:
                is_fluid_ext = catalog.is_fluid(res_cls) or b.short_class in (
                    "Build_WaterPump_C",
                    "Build_OilPump_C",
                    "Build_FrackingExtractor_C",
                )
                rate = (base_rate / 1000.0 if base_rate > 1000.0 else base_rate) if is_fluid_ext else base_rate
                item_supply_per_min[res_cls] += rate * purity_mult * clock * eff

    actor_to_circuit: dict[str, int] = {}
    circuit_details: list[PowerCircuitDetail] = []
    circuit_centroids: dict[int, tuple[float, float]] = {}
    battery_drain_eta_min: dict[int, float | None] = {}
    deficit_circuit_ids: set[int] = set()
    powered_circuit_ids: set[int] = set()
    starved_generators: list[dict[str, Any]] = []
    # Per-circuit continuous-burn generator waste candidate metrics (applied to isolated dead circuits)
    circuit_burn_stats: dict[int, tuple[int, float, float]] = {}

    for circuit in circuits:
        cid = circuit.circuit_id
        circuit_actors: set[str] = set()
        for comp in circuit.components:
            outer = _owner_actor_from_component(comp)
            if outer:
                circuit_actors.add(outer)
                actor_to_circuit[outer] = cid

        base_prod_mw = 0.0
        full_blast_dyn_mw = 0.0
        demand_dyn_mw = 0.0
        consumption_mw = 0.0
        max_consumption_mw = 0.0
        alien_boost_pct = 0.0

        # Centroid calculation from actors with known positions
        sum_x = 0.0
        sum_y = 0.0
        pos_count = 0

        # Generator clustering by (building_class, fuel_class)
        gen_groups: dict[tuple[str, str | None], dict[str, Any]] = {}
        # Fuel demand & buffer tracking
        fuel_demand: dict[str, float] = defaultdict(float)
        fuel_buffer: dict[str, float] = defaultdict(float)
        fuel_buffer_capacity: dict[str, float] = defaultdict(float)
        # Consumer breakdown by factory or building class
        consumer_buckets: dict[str, dict[str, Any]] = {}

        # Batteries on this circuit
        bat_count = 0
        bat_stored_mwh = 0.0
        bat_cap_mwh = 0.0

        # Continuous-burn active generator tallies for dead-circuit fuel waste detection
        cb_burning_count = 0
        cb_wasted_fuel_per_min = 0.0
        cb_wasted_cap_mw = 0.0

        for actor_id in circuit_actors:
            span = world.get_span(actor_id)
            if span is not None and span.pos is not None:
                mx, my, _mz = unreal_cm_to_m(span.pos)
                sum_x += mx
                sum_y += my
                pos_count += 1

            # Check battery
            bat = battery_by_id.get(actor_id)
            if bat is not None:
                bat_count += 1
                bat_stored_mwh += max(0.0, bat.power_store)
                bat_cap_mwh += max(0.0, bat.power_store_capacity or 100.0)

            b = building_by_id.get(actor_id)
            pi = (
                pinfo_by_id.get(b.power_info)
                if (b is not None and b.power_info)
                else pinfo_by_outer.get(actor_id)
            )

            if b is not None and b.category == "generator":
                if b.short_class == "Build_AlienPowerBuilding_C":
                    fueled = bool(b.current_fuel_class and b.has_fuel_cached)
                    alien_boost_pct += (
                        ALIEN_AUGMENTER_FUELED_BOOST_PCT
                        if fueled
                        else ALIEN_AUGMENTER_UNFUELED_BOOST_PCT
                    )

                gen_base = pi.base_production if pi is not None else 0.0
                gen_dyn = pi.dynamic_production_capacity if pi is not None else 0.0
                gen_full_blast = pi.is_full_blast if pi is not None else False
                rated_mw = _compute_generator_rated_mw(b, catalog)

                base_prod_mw += gen_base
                if gen_full_blast:
                    full_blast_dyn_mw += gen_dyn
                else:
                    demand_dyn_mw += gen_dyn

                gen_live_cap = gen_base + gen_dyn
                active = gen_live_cap > 0.0 or b.is_producing

                fuel_short = short_class_name(b.current_fuel_class) if b.current_fuel_class else None
                if not fuel_short and b.input_inventory:
                    fuel_short = b.input_inventory[0].item_short_class

                # Track continuous-burn generator activity for dead-circuit fuel waste annotation
                if b.short_class in CONTINUOUS_BURN_GENERATOR_CLASSES and not b.is_production_paused:
                    if b.last_prod_dur > 0.0:
                        gen_eff_ratio = max(0.0, min(1.0, b.last_prod_produce_dur / b.last_prod_dur))
                    elif b.current_prod_dur > 0.0:
                        gen_eff_ratio = max(
                            0.0, min(1.0, b.current_prod_produce_dur / b.current_prod_dur)
                        )
                    else:
                        gen_eff_ratio = 1.0 if b.is_producing else 0.0
                    is_burning = bool(b.is_producing or gen_live_cap > 0.0 or gen_eff_ratio > 0.0)
                    if is_burning:
                        cb_burning_count += 1
                        eff_rated_mw = (
                            rated_mw
                            if rated_mw > 0.0
                            else _FALLBACK_GEN_BASE_MW.get(b.short_class, 0.0)
                            * max(0.0, float(b.current_potential))
                        )
                        cb_wasted_cap_mw += eff_rated_mw
                        est_fuel_max = (
                            _estimate_generator_fuel_demand_per_min(
                                b, catalog, fuel_short, eff_rated_mw
                            )
                            if fuel_short
                            else 0.0
                        )
                        if est_fuel_max <= 0.0:
                            est_fuel_max = _FALLBACK_GEN_FUEL_PER_MIN.get(
                                b.short_class, 0.0
                            ) * max(0.0, float(b.current_potential))
                        burn_factor = (
                            gen_eff_ratio
                            if gen_eff_ratio > 0.0
                            else (1.0 if (b.is_producing or gen_live_cap > 0.0) else 0.0)
                        )
                        cb_wasted_fuel_per_min += est_fuel_max * burn_factor
                fuel_name = (
                    catalog.items[fuel_short]["display_name"]
                    if (fuel_short and fuel_short in catalog.items)
                    else fuel_short
                )
                b_name = catalog.buildings.get(b.short_class, {}).get(
                    "display_name", b.short_class
                )

                key = (b.short_class, fuel_short)
                grp = gen_groups.get(key)
                if grp is None:
                    grp = {
                        "building_class": b.short_class,
                        "building_name": b_name,
                        "count": 0,
                        "active_count": 0,
                        "capacity_mw": 0.0,
                        "production_mw": 0.0,
                        "fuel_item_class": fuel_short,
                        "fuel_item_name": fuel_name,
                    }
                    gen_groups[key] = grp
                grp["count"] += 1
                if active:
                    grp["active_count"] += 1
                grp["capacity_mw"] += gen_live_cap if gen_live_cap > 0.0 else rated_mw
                grp["production_mw"] += gen_live_cap

                # Track starved generators (not paused, not geothermal/augmenter, zero live capacity or no fuel)
                if (
                    not b.is_production_paused
                    and b.short_class
                    not in (
                        "Build_GeneratorGeoThermal_C",
                        "Build_AlienPowerBuilding_C",
                        "Build_GeneratorIntegratedBiomass_C",
                    )
                    and (gen_live_cap <= 0.0 or not b.has_fuel_cached)
                ):
                    gen_fid = machine_to_factory.get(b.actor_id)
                    starved_generators.append(
                        {
                            "actor_id": b.actor_id,
                            "building_class": b.short_class,
                            "building_name": b_name,
                            "circuit_id": cid,
                            "pos_m": unreal_cm_to_m(b.pos_cm),
                            "reason": "no_fuel" if not b.has_fuel_cached else "zero_output",
                            "factory_id": gen_fid,
                            "factory_name": factory_names.get(gen_fid) if gen_fid else None,
                            "is_legacy": factory_is_legacy.get(gen_fid, False) if gen_fid else False,
                            "in_plan": factory_in_plan.get(gen_fid, False) if gen_fid else False,
                        }
                    )

                # Fuel demand and buffer
                if fuel_short and not b.is_production_paused:
                    eff_mw = gen_live_cap if gen_live_cap > 0.0 else rated_mw
                    fuel_demand[fuel_short] += _estimate_generator_fuel_demand_per_min(
                        b, catalog, fuel_short, eff_mw
                    )
                    if catalog.is_fluid(fuel_short):
                        fuel_buffer_capacity[fuel_short] += 50.0
                    for inv_item in b.input_inventory:
                        if inv_item.item_short_class == fuel_short:
                            fuel_buffer[fuel_short] += inv_item.quantity
                    if b.fluid_box_m3 is not None and catalog.is_fluid(fuel_short):
                        fuel_buffer[fuel_short] += max(0.0, b.fluid_box_m3)
                    if b.current_fuel_amount > 0.0:
                        item_meta = catalog.items.get(fuel_short)
                        energy_mj = float(item_meta.get("energy_value", 0.0)) if item_meta else 0.0
                        if energy_mj > 0.0:
                            if catalog.is_fluid(fuel_short):
                                fuel_buffer[fuel_short] += b.current_fuel_amount / (
                                    energy_mj * 1000.0
                                )
                            else:
                                fuel_buffer[fuel_short] += b.current_fuel_amount / energy_mj

                # Supplemental water for Coal / Nuclear generators
                water_rate = GENERATOR_SUPPLEMENTAL_WATER_M3_MIN.get(b.short_class, 0.0)
                if water_rate > 0.0 and not b.is_production_paused:
                    fuel_demand["Desc_Water_C"] += water_rate * max(0.0, b.current_potential)
                    fuel_buffer_capacity["Desc_Water_C"] += 50.0
                    inv_water_m3 = sum(
                        inv_item.quantity
                        for inv_item in b.input_inventory
                        if inv_item.item_short_class == "Desc_Water_C"
                    )
                    if inv_water_m3 > 0.0:
                        fuel_buffer["Desc_Water_C"] += inv_water_m3
                    elif b.fluid_box_m3 is not None:
                        fuel_buffer["Desc_Water_C"] += max(0.0, b.fluid_box_m3)
                continue

            # Non-generator power consumer or non-factory powered actor (train station, radar, etc.)
            actor_live_mw = 0.0
            actor_max_mw = 0.0
            if b is not None:
                actor_live_mw = machine_power_mw.get(b.actor_id, (0.0, "saved_target"))[0]
                rated = compute_building_expected_power_mw(b, catalog)
                actor_max_mw = max(actor_live_mw, rated)
            elif pi is not None:
                if actor_id in opened_drop_pod_ids:
                    continue
                # Non-factory actors (train stations, hyper tubes, radar towers, drop pods, etc.)
                base_prod_mw += pi.base_production
                if pi.is_full_blast:
                    full_blast_dyn_mw += pi.dynamic_production_capacity
                else:
                    demand_dyn_mw += pi.dynamic_production_capacity
                actor_live_mw = pi.target_consumption
                actor_max_mw = pi.target_consumption

            consumption_mw += actor_live_mw
            max_consumption_mw += actor_max_mw

            if actor_live_mw > 0.0 or actor_max_mw > 0.0:
                fac_id = machine_to_factory.get(actor_id)
                if fac_id is not None:
                    bucket_key = f"fac:{fac_id}"
                    label = factory_names.get(fac_id, fac_id)
                elif b is not None:
                    bucket_key = f"cls:{b.short_class}"
                    label = _humanize_building_class(b.short_class, catalog)
                else:
                    cls_short = span.short_class if span is not None else "Other"
                    bucket_key = f"cls:{cls_short}"
                    label = _humanize_building_class(cls_short, catalog)

                bucket = consumer_buckets.get(bucket_key)
                if bucket is None:
                    bucket = {
                        "factory_id": fac_id,
                        "label": label,
                        "consumption_mw": 0.0,
                        "max_consumption_mw": 0.0,
                        "machine_count": 0,
                    }
                    consumer_buckets[bucket_key] = bucket
                bucket["consumption_mw"] += actor_live_mw
                bucket["max_consumption_mw"] += actor_max_mw
                bucket["machine_count"] += 1

        boost_mult = 1.0 + (alien_boost_pct / 100.0)
        raw_capacity_mw = base_prod_mw + full_blast_dyn_mw + demand_dyn_mw
        capacity_mw = raw_capacity_mw * boost_mult

        # Actual production: base + full-blast generators run continuously;
        # biomass/non-full-blast generators scale to meet remaining consumption.
        always_on_mw = (base_prod_mw + full_blast_dyn_mw) * boost_mult
        demand_cap_mw = demand_dyn_mw * boost_mult
        remaining_need = max(0.0, consumption_mw - always_on_mw)
        production_mw = always_on_mw + min(demand_cap_mw, remaining_need)

        headroom_mw = capacity_mw - consumption_mw
        if capacity_mw > 0.0:
            utilization_pct = round((consumption_mw / capacity_mw) * 100.0, 2)
        else:
            utilization_pct = 100.0 if consumption_mw > 0.0 else 0.0

        bat_pct = round((bat_stored_mwh / bat_cap_mwh) * 100.0, 2) if bat_cap_mwh > 0.0 else 0.0

        # Inferred power deficit (NO fuse_triggered field!)
        net_drain_mw = consumption_mw - capacity_mw
        batteries_draining = net_drain_mw > 1e-3 and bat_stored_mwh > 0.0
        deficit_inferred = (
            (consumption_mw > capacity_mw + 1e-3)
            or (consumption_mw > 0.05 and capacity_mw <= 0.0)
            or batteries_draining
        )

        if batteries_draining:
            battery_drain_eta_min[cid] = round((bat_stored_mwh / net_drain_mw) * 60.0, 1)
        else:
            battery_drain_eta_min[cid] = None

        if deficit_inferred:
            deficit_circuit_ids.add(cid)
        if capacity_mw > 0.0 and not deficit_inferred:
            powered_circuit_ids.add(cid)

        if pos_count > 0:
            circuit_centroids[cid] = (
                round(sum_x / pos_count, 2),
                round(sum_y / pos_count, 2),
            )
        else:
            circuit_centroids[cid] = (0.0, 0.0)

        # Build FuelSupplyStatus entries
        fuel_supplies: list[FuelSupplyStatus] = []
        for f_cls, dem in sorted(fuel_demand.items(), key=lambda kv: -kv[1]):
            if dem <= 0.0:
                continue
            f_meta = catalog.items.get(f_cls, {})
            f_name = f_meta.get("display_name", f_cls)
            f_unit = catalog.get_rate_unit(f_cls) if f_cls in catalog.items else "items/min"
            sup = item_supply_per_min.get(f_cls, 0.0)
            buf_units = fuel_buffer.get(f_cls, 0.0)
            tank_cap = fuel_buffer_capacity.get(f_cls, 0.0)
            mins_buf = round(buf_units / dem, 2) if dem > 0.0 else None
            # Fluid generators have a fixed 50 m3 internal tank (e.g. Coal water: max 1.11 min
            # at 100% clock; Nuclear water: max 0.21 min), so treat >=50% internal fill as healthy.
            tight_threshold_min = (
                min(2.0, 0.5 * (tank_cap / dem))
                if (tank_cap > 0.0 and dem > 0.0)
                else 2.0
            )
            if sup > 0.0 and sup < dem * 0.95:
                f_status = "deficit"
            elif mins_buf is not None and mins_buf < tight_threshold_min:
                f_status = "tight"
            else:
                f_status = "healthy"
            fuel_supplies.append(
                FuelSupplyStatus(
                    fuel_item_class=f_cls,
                    fuel_item_name=f_name,
                    unit=f_unit,
                    demand_per_min=round(dem, 2),
                    supply_per_min=round(sup, 2),
                    buffer_units=round(buf_units, 2),
                    minutes_of_buffer=mins_buf,
                    status=f_status,
                )
            )

        generators_list = [
            GeneratorSummary(
                building_class=g["building_class"],
                building_name=g["building_name"],
                count=g["count"],
                active_count=g["active_count"],
                capacity_mw=round(g["capacity_mw"], 2),
                production_mw=round(g["production_mw"], 2),
                fuel_item_class=g["fuel_item_class"],
                fuel_item_name=g["fuel_item_name"],
            )
            for g in sorted(gen_groups.values(), key=lambda x: -x["capacity_mw"])
        ]

        top_consumers = [
            PowerConsumerSummary(
                factory_id=c["factory_id"],
                label=c["label"],
                consumption_mw=round(c["consumption_mw"], 2),
                max_consumption_mw=round(c["max_consumption_mw"], 2),
                machine_count=c["machine_count"],
            )
            for c in sorted(
                consumer_buckets.values(), key=lambda x: -x["consumption_mw"]
            )[:15]
        ]

        circuit_burn_stats[cid] = (
            cb_burning_count,
            round(cb_wasted_fuel_per_min, 2),
            round(cb_wasted_cap_mw, 2),
        )

        circuit_details.append(
            PowerCircuitDetail(
                circuit_id=cid,
                capacity_mw=round(capacity_mw, 2),
                production_mw=round(production_mw, 2),
                consumption_mw=round(consumption_mw, 2),
                max_consumption_mw=round(max_consumption_mw, 2),
                headroom_mw=round(headroom_mw, 2),
                utilization_pct=utilization_pct,
                battery_count=bat_count,
                battery_stored_mwh=round(bat_stored_mwh, 2),
                battery_capacity_mwh=round(bat_cap_mwh, 2),
                battery_pct=bat_pct,
                deficit_inferred=deficit_inferred,
                inferred=True,
                alien_power_boost_pct=round(alien_boost_pct, 2),
                generators=generators_list,
                fuel_supplies=fuel_supplies,
                top_consumers=top_consumers,
            )
        )

    # Identify primary power circuit (highest max_consumption_mw) and annotate isolated dead circuits
    primary_circuit_id: int | None = None
    dead_circuit_ids: set[int] = set()
    if circuit_details:
        primary_circ = max(
            circuit_details,
            key=lambda c: (c.max_consumption_mw, c.consumption_mw, c.capacity_mw, -c.circuit_id),
        )
        primary_circuit_id = primary_circ.circuit_id
        annotated: list[PowerCircuitDetail] = []
        for c in circuit_details:
            is_dead = (
                c.consumption_mw == 0.0
                and c.max_consumption_mw == 0.0
                and c.circuit_id != primary_circuit_id
            )
            if is_dead:
                dead_circuit_ids.add(c.circuit_id)
                w_gens, w_fuel, w_cap = circuit_burn_stats.get(c.circuit_id, (0, 0.0, 0.0))
                annotated.append(
                    c.model_copy(
                        update={
                            "is_isolated_dead": True,
                            "wasting_fuel_gens": w_gens,
                            "wasted_fuel_per_min": w_fuel,
                            "wasted_capacity_mw": w_cap,
                        }
                    )
                )
            else:
                annotated.append(c)
        circuit_details = annotated

    # Sort main grid first (largest capacity, then consumption)
    circuit_details.sort(key=lambda c: (-c.capacity_mw, -c.consumption_mw, c.circuit_id))

    # Infer unpowered machine actor IDs (disconnected from powered circuits or on deficit circuits)
    unpowered_actor_ids: set[str] = set()
    for b in all_buildings:
        if b.category not in ("production", "extractor", "sink"):
            continue
        if b.is_production_paused:
            continue
        # Exclude passive zero-power extractors (e.g. Build_FrackingExtractor_C)
        if b.short_class == "Build_FrackingExtractor_C":
            continue
        if b.category == "extractor":
            b_meta = catalog.buildings.get(b.short_class)
            if b_meta is not None and float(b_meta.get("power_consumption_mw", 0.0) or 0.0) <= 0.0:
                continue
        if b.category == "production" and not b.recipe_class:
            continue
        cid = actor_to_circuit.get(b.actor_id)
        if cid is None:
            # Disconnected non-producing non-paused machines are unpowered even when
            # Satisfactory serializes 0.1 MW idle standby mTargetConsumption.
            if not b.is_producing:
                unpowered_actor_ids.add(b.actor_id)
        elif cid in deficit_circuit_ids or cid not in powered_circuit_ids:
            unpowered_actor_ids.add(b.actor_id)

    # Also detect disconnected generators (not on any circuit)
    for b in all_buildings:
        if b.category != "generator" or b.is_production_paused:
            continue
        if b.short_class == "Build_GeneratorIntegratedBiomass_C":
            continue
        if b.actor_id not in actor_to_circuit:
            b_name = catalog.buildings.get(b.short_class, {}).get(
                "display_name", b.short_class
            )
            gen_fid = machine_to_factory.get(b.actor_id)
            starved_generators.append(
                {
                    "actor_id": b.actor_id,
                    "building_class": b.short_class,
                    "building_name": b_name,
                    "circuit_id": None,
                    "pos_m": unreal_cm_to_m(b.pos_cm),
                    "reason": "disconnected",
                    "factory_id": gen_fid,
                    "factory_name": factory_names.get(gen_fid) if gen_fid else None,
                    "is_legacy": factory_is_legacy.get(gen_fid, False) if gen_fid else False,
                    "in_plan": factory_in_plan.get(gen_fid, False) if gen_fid else False,
                }
            )

    response = PowerGridResponse(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        total_capacity_mw=round(sum(c.capacity_mw for c in circuit_details), 2),
        total_production_mw=round(sum(c.production_mw for c in circuit_details), 2),
        total_consumption_mw=round(sum(c.consumption_mw for c in circuit_details), 2),
        total_max_consumption_mw=round(sum(c.max_consumption_mw for c in circuit_details), 2),
        total_battery_stored_mwh=round(sum(c.battery_stored_mwh for c in circuit_details), 2),
        total_battery_capacity_mwh=round(sum(c.battery_capacity_mwh for c in circuit_details), 2),
        circuits=circuit_details,
    )

    return PowerAnalysisResult(
        response=response,
        actor_to_circuit=actor_to_circuit,
        unpowered_actor_ids=unpowered_actor_ids,
        circuit_centroids=circuit_centroids,
        battery_drain_eta_min=battery_drain_eta_min,
        starved_generators=starved_generators,
        machine_power_mw=machine_power_mw,
        primary_circuit_id=primary_circuit_id,
        dead_circuit_ids=dead_circuit_ids,
    )
