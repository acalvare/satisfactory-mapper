"""Global Item Balance Sheet and Macro Factory-to-Factory Logistics Graph.

Computes per-item Max Prod/min, Live Prod/min, Max Cons/min, Live Cons/min,
Net Balance, Rail Transport Capacity/min, Sunk rate, and Stored total
(fluids normalized from liters to m3 via /1000), supporting Hide Legacy
filtering and per-item location drill-downs.

Also builds the Macro Factory-to-Factory Logistics Graph with factories as
nodes and train routes (plus inter-factory logistics) as weighted utilization
edges.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import inspect
from typing import Any

from app.analysis.factories import PlanScope, compute_plan_scope
from app.analysis.power import (
    GENERATOR_SUPPLEMENTAL_WATER_M3_MIN,
    _compute_generator_rated_mw,
    _estimate_generator_fuel_demand_per_min,
)
from app.analysis.resources import PURITY_MULTIPLIERS, _extractor_base_rate
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.parser.domain_extract import (
    FactoryBuildingData,
    TrainData,
    TrainPlatformData,
    TrainStationData,
    extract_factory_buildings,
    extract_pipe_connections,
    extract_pipe_networks,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
    short_class_name,
    unreal_cm_to_m,
    unreal_to_map_2d,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    BalanceSheetResponse,
    ItemBalanceRow,
    ItemLocationEntry,
    ItemLocationsResponse,
    MacroGraphEdge,
    MacroGraphNode,
    MacroGraphResponse,
    Vec2M,
    Vec3M,
)

FG_NONE_DESCRIPTOR = "FGNoneDescriptor"

# Nuclear Power Plant radioactive waste outputs at 100% clock (items/min)
NUCLEAR_GENERATOR_WASTE_PER_MIN: dict[str, tuple[str, float]] = {
    "Desc_NuclearFuelRod_C": ("Desc_NuclearWaste_C", 10.0),
    "Desc_PlutoniumFuelRod_C": ("Desc_PlutoniumWaste_C", 1.0),
}


def _is_legacy_name(name: str | None) -> bool:
    """Return True if a station or train display name indicates legacy/obsolete infrastructure."""
    low = (name or "").strip().lower()
    return "legacy" in low or "obsolete" in low


@dataclass
class BalanceAnalysisResult:
    """Computed balance sheet plus per-item location index."""

    response: BalanceSheetResponse
    locations_by_item: dict[str, list[ItemLocationEntry]] = field(default_factory=dict)


def _machine_live_efficiency(b: FactoryBuildingData) -> float:
    if b.is_production_paused:
        return 0.0
    if b.last_prod_dur > 0.0:
        return max(0.0, min(1.0, b.last_prod_produce_dur / b.last_prod_dur))
    if b.current_prod_dur > 0.0:
        return max(0.0, min(1.0, b.current_prod_produce_dur / b.current_prod_dur))
    return 1.0 if b.is_producing else 0.0


def _extractor_rate_per_min(
    b: FactoryBuildingData,
    catalog: GameCatalog,
    resource_info_by_miner: dict[str, tuple[str | None, str]],
    extractor_resource_by_id: dict[str, str] | None = None,
    extractor_purity_by_id: dict[str, str] | None = None,
) -> tuple[str | None, float]:
    """Return (item_class, theoretical_clocked_max_rate_per_min) for an extractor building."""
    node_rc, node_purity = resource_info_by_miner.get(b.actor_id, (None, ""))
    item_cls: str | None = node_rc
    if not item_cls:
        if b.short_class == "Build_WaterPump_C":
            item_cls = "Desc_Water_C"
        elif b.short_class == "Build_OilPump_C":
            item_cls = "Desc_LiquidOil_C"
        elif b.output_inventory:
            item_cls = b.output_inventory[0].item_short_class
        elif extractor_resource_by_id and b.actor_id in extractor_resource_by_id:
            item_cls = extractor_resource_by_id[b.actor_id]

    if not item_cls:
        return None, 0.0

    purity = node_purity or (extractor_purity_by_id or {}).get(b.actor_id, "")
    purity_mult = PURITY_MULTIPLIERS.get(purity, 1.0)
    base_rate, _is_fluid_ext = _extractor_base_rate(b.short_class, catalog)
    clock = max(0.0, float(b.current_potential))
    if base_rate <= 0.0:
        meta = catalog.buildings.get(b.short_class, {})
        raw_base = float(meta.get("base_rate_per_min", 0.0) or 0.0)
        if catalog.is_fluid(item_cls):
            base_rate = raw_base / 1000.0 if raw_base > 1000.0 else (raw_base or 60.0)
        else:
            base_rate = raw_base or 60.0
    return item_cls, base_rate * purity_mult * clock


def enrich_balance_with_history(
    response: BalanceSheetResponse,
    db: Database | None,
    *,
    window_snapshots: int = 16,
    hide_legacy: bool = False,
    plan_only: bool = False,
) -> BalanceSheetResponse:
    """Populate sparkline series and rolling deltas on BalanceSheetResponse items from SQLite."""
    if not response.items:
        return response

    effective_plan_only = bool(plan_only or getattr(response, "plan_only", False))
    effective_hide_legacy = bool(hide_legacy or getattr(response, "hide_legacy", False))

    if effective_plan_only:
        cleared = [
            item.model_copy(
                update={
                    "sparkline_live_prod": [],
                    "sparkline_net": [],
                    "delta_live_prod": None,
                    "delta_net": None,
                    "history_snapshot_count": 0,
                }
            )
            for item in response.items
        ]
        return response.model_copy(update={"items": cleared})

    if db is None:
        return response

    snaps_desc = db.list_snapshots(limit=window_snapshots)
    if not snaps_desc:
        return response

    snaps_asc = list(reversed(snaps_desc))
    # If viewing an earlier snapshot, avoid including future snapshots in sparklines
    if response.snapshot_id:
        for idx, s in enumerate(snaps_asc):
            if int(s["id"]) == int(response.snapshot_id):
                snaps_asc = snaps_asc[: idx + 1]
                break

    snap_ids = [int(s["id"]) for s in snaps_asc]
    hist_count = len(snap_ids)
    if hist_count == 0:
        return response

    used_active_scoped_db = False
    history_by_item: dict[str, list[dict[str, Any]]]
    if effective_hide_legacy and hasattr(db, "get_active_item_metric_history_bulk"):
        history_by_item = db.get_active_item_metric_history_bulk(snap_ids)
        used_active_scoped_db = True
    elif effective_hide_legacy and "hide_legacy" in inspect.signature(
        db.get_item_metric_history_bulk
    ).parameters:
        history_by_item = db.get_item_metric_history_bulk(snap_ids, hide_legacy=True)  # type: ignore[call-arg]
        used_active_scoped_db = True
    else:
        history_by_item = db.get_item_metric_history_bulk(snap_ids)

    enriched_items: list[ItemBalanceRow] = []

    for item in response.items:
        rows = history_by_item.get(item.item_class, [])
        by_sid = {int(r["snapshot_id"]): r for r in rows}

        spark_live: list[float] = []
        spark_net: list[float] = []
        for sid in snap_ids:
            rec = by_sid.get(sid)
            if rec is not None:
                lp = round(float(rec.get("live_prod", 0.0)), 2)
                lc = round(float(rec.get("live_cons", 0.0)), 2)
                spark_live.append(lp)
                spark_net.append(round(lp - lc, 2))
            elif response.snapshot_id and sid == int(response.snapshot_id):
                spark_live.append(round(float(item.live_prod), 2))
                spark_net.append(round(float(item.net_live), 2))
            else:
                spark_live.append(0.0)
                spark_net.append(0.0)

        # When hide_legacy=True and SQLite only stores global (hide_legacy=False) item metrics,
        # align the final sparkline point to the active-scoped row and shift earlier points by
        # the current snapshot's legacy offset so sparkline endpoints and deltas do not contradict
        # the filtered row.
        if effective_hide_legacy and not used_active_scoped_db and spark_live:
            cur_lp = round(float(item.live_prod), 2)
            cur_net = round(float(item.net_live), 2)
            lp_offset = spark_live[-1] - cur_lp
            net_offset = spark_net[-1] - cur_net
            if abs(lp_offset) >= 0.01:
                spark_live = [
                    max(0.0, round(v - lp_offset, 2)) for v in spark_live[:-1]
                ] + [cur_lp]
            else:
                spark_live[-1] = cur_lp
            if abs(net_offset) >= 0.01:
                spark_net = [
                    round(v - net_offset, 2) for v in spark_net[:-1]
                ] + [cur_net]
            else:
                spark_net[-1] = cur_net

        delta_live: float | None = None
        delta_net: float | None = None
        if hist_count >= 2:
            d_lp = round(spark_live[-1] - spark_live[-2], 2)
            if abs(d_lp) < 0.01 and hist_count > 2:
                d_lp = round(spark_live[-1] - spark_live[0], 2)
            delta_live = d_lp

            d_net = round(spark_net[-1] - spark_net[-2], 2)
            if abs(d_net) < 0.01 and hist_count > 2:
                d_net = round(spark_net[-1] - spark_net[0], 2)
            delta_net = d_net

        enriched_items.append(
            item.model_copy(
                update={
                    "sparkline_live_prod": spark_live,
                    "sparkline_net": spark_net,
                    "delta_live_prod": delta_live,
                    "delta_net": delta_net,
                    "history_snapshot_count": hist_count,
                }
            )
        )

    return response.model_copy(update={"items": enriched_items})


def analyze_balance(
    world: SaveWorld,
    catalog: GameCatalog,
    *,
    snapshot_id: int = 0,
    save_hash: str = "",
    hide_legacy: bool = False,
    plan_only: bool = False,
    plan_scope: PlanScope | None = None,
    factories_result: Any | None = None,
    trains_result: Any | None = None,
    resources_result: Any | None = None,
    buildings: list[FactoryBuildingData] | None = None,
    stations: list[TrainStationData] | None = None,
    platforms: list[TrainPlatformData] | None = None,
    trains: list[TrainData] | None = None,
    db: Database | None = None,
) -> BalanceAnalysisResult:
    """Compute the Global Item Balance Sheet and per-item location drill-down index."""
    all_buildings = (
        buildings
        if buildings is not None
        else extract_factory_buildings(world, include_inventories=True)
    )

    # Factory membership, legacy status, linked extractors, stations, and optional plan scope
    machine_to_factory: dict[str, str] = {}
    factory_names: dict[str, str] = {}
    legacy_factory_ids: set[str] = set()
    extractor_to_factories: dict[str, set[str]] = defaultdict(set)
    extractor_resource_by_id: dict[str, str] = {}
    extractor_purity_by_id: dict[str, str] = {}
    station_to_factories: dict[str, set[str]] = defaultdict(set)
    net_item_flows: dict[str, dict[str, dict[str, float]]] = {}
    if factories_result is not None:
        machine_to_factory = dict(getattr(factories_result, "machine_to_factory", {}) or {})
        net_item_flows = dict(getattr(factories_result, "net_item_flows", None) or {})
        fac_iter = (
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "summaries", None)
            or getattr(factories_result, "factories", None)
            or []
        )
        for f in fac_iter:
            factory_names[f.factory_id] = f.name
            if getattr(f, "is_legacy", False):
                legacy_factory_ids.add(f.factory_id)
            for sid in getattr(f, "attached_station_ids", None) or []:
                if sid:
                    station_to_factories[str(sid)].add(f.factory_id)
                    station_to_factories[short_class_name(str(sid))].add(f.factory_id)
        for st_key, fid_st in (getattr(factories_result, "station_to_factory", None) or {}).items():
            if st_key and fid_st:
                station_to_factories[str(st_key)].add(str(fid_st))
                station_to_factories[short_class_name(str(st_key))].add(str(fid_st))
        for fid_st, st_list in (getattr(factories_result, "factory_stations", None) or {}).items():
            for st_key in st_list or []:
                if st_key:
                    station_to_factories[str(st_key)].add(str(fid_st))
                    station_to_factories[short_class_name(str(st_key))].add(str(fid_st))
        for fid_ext, ext_list in (getattr(factories_result, "factory_extractors", None) or {}).items():
            for fe in ext_list or []:
                eaid = getattr(fe, "actor_id", None)
                if not eaid:
                    continue
                eaid_s = str(eaid)
                extractor_to_factories[eaid_s].add(str(fid_ext))
                rc = getattr(fe, "resource_class", None)
                if rc and eaid_s not in extractor_resource_by_id:
                    extractor_resource_by_id[eaid_s] = short_class_name(str(rc))
                pur = str(getattr(fe, "purity", "") or "").strip().lower()
                if pur in PURITY_MULTIPLIERS and eaid_s not in extractor_purity_by_id:
                    extractor_purity_by_id[eaid_s] = pur

    scope: PlanScope | None = None
    if plan_only:
        scope = plan_scope or compute_plan_scope(
            factories_result,
            trains_result=trains_result,
        )

    # Resource audit metadata (resource_class, purity) by miner actor_id
    resource_info_by_miner: dict[str, tuple[str | None, str]] = {}
    if resources_result is not None:
        for node in getattr(resources_result, "nodes", []) or []:
            if node.miner_actor_id and node.resource_class and node.resource_class != "Geothermal":
                resource_info_by_miner[node.miner_actor_id] = (
                    node.resource_class,
                    str(getattr(node, "purity", "") or "").strip().lower(),
                )

    # Resolve pipe-network fluid class per actor for fluid buffers (Build_IndustrialTank_C, Build_PipeStorageTank_C)
    extracted_cache = getattr(factories_result, "extracted", None) if factories_result is not None else None
    pipe_fluid_by_actor: dict[str, str] = {}
    has_fluid_buffer_stock = any(
        b.category == "fluid_buffer" and b.fluid_box_m3 is not None and b.fluid_box_m3 > 0.0
        for b in all_buildings
    )
    if has_fluid_buffer_stock:
        if extracted_cache is not None:
            pipe_networks = extracted_cache.pipe_networks
            pipe_connections = extracted_cache.pipe_connections
        elif hasattr(world, "decode_class"):
            pipe_networks = extract_pipe_networks(world)
            pipe_connections = extract_pipe_connections(world)
        else:
            pipe_networks = []
            pipe_connections = []
        net_id_to_fluid: dict[int, str] = {
            pn.pipe_network_id: short_class_name(pn.fluid_descriptor)
            for pn in pipe_networks
            if pn.fluid_descriptor
        }
        for pc in pipe_connections:
            if pc.pipe_network_id in net_id_to_fluid and pc.outer_path:
                pipe_fluid_by_actor[pc.outer_path] = net_id_to_fluid[pc.pipe_network_id]
        for pn in pipe_networks:
            if pn.fluid_descriptor:
                fl = short_class_name(pn.fluid_descriptor)
                for ref in pn.integrant_refs:
                    pipe_fluid_by_actor.setdefault(ref, fl)
                    if "." in ref:
                        pipe_fluid_by_actor.setdefault(ref.rsplit(".", 1)[0], fl)

    # Map producing AWESOME Sinks to incoming traced belts (for belt-estimated sink_rate)
    sink_incoming_belts: dict[str, list[tuple[str, float]]] = defaultdict(list)
    if extracted_cache is not None:
        belt_item_map = getattr(factories_result, "belt_item_map", None) or {}
        if belt_item_map:
            sink_ids = {b.actor_id for b in all_buildings if b.category == "sink"}
            if sink_ids:
                fc_by_id = {c.component_id: c for c in extracted_cache.factory_connections}
                for fc in extracted_cache.factory_connections:
                    if fc.outer_path not in sink_ids or not fc.connected_component:
                        continue
                    other = fc_by_id.get(fc.connected_component)
                    if other is None or not other.outer_path:
                        continue
                    tr_ic = belt_item_map.get(other.outer_path)
                    if not tr_ic or tr_ic in _SPECIAL_FILTER_DESCRIPTORS:
                        continue
                    belt_obj = extracted_cache.belts_by_id.get(other.outer_path)
                    lift_obj = extracted_cache.lifts_by_id.get(other.outer_path)
                    tier = belt_obj.tier if belt_obj is not None else (lift_obj.tier if lift_obj is not None else 1)
                    sink_incoming_belts[fc.outer_path].append(
                        (tr_ic, _BELT_TIER_RATE_PER_MIN.get(tier, 60.0))
                    )

    stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "max_prod": 0.0,
            "live_prod": 0.0,
            "max_cons": 0.0,
            "live_cons": 0.0,
            "rail_capacity": 0.0,
            "sink_rate": 0.0,
            "stored_total": 0.0,
            "producer_count": 0,
            "consumer_count": 0,
        }
    )
    locations: dict[str, list[ItemLocationEntry]] = defaultdict(list)

    def _unit_inv(item_cls: str) -> str:
        if item_cls in catalog.items:
            return catalog.get_inventory_unit(item_cls)
        return "items"

    def _is_excluded_building(b: FactoryBuildingData) -> bool:
        fid = machine_to_factory.get(b.actor_id)
        ext_fids = extractor_to_factories.get(b.actor_id, set())
        if plan_only:
            assert scope is not None
            if fid is not None and fid in scope.factory_ids:
                return False
            if ext_fids and (ext_fids & scope.factory_ids):
                return False
            return True
        if hide_legacy:
            if fid is not None:
                if fid in legacy_factory_ids:
                    if b.category == "extractor" and any(
                        ef not in legacy_factory_ids for ef in ext_fids
                    ):
                        return False
                    return True
                return False
            if ext_fids and ext_fids <= legacy_factory_ids:
                return True
        return False

    def _resolve_building_factory_id(b: FactoryBuildingData) -> str | None:
        fid = machine_to_factory.get(b.actor_id)
        if fid is not None:
            if not plan_only or (scope is not None and fid in scope.factory_ids):
                if not hide_legacy or fid not in legacy_factory_ids:
                    return fid
        ext_fids = extractor_to_factories.get(b.actor_id)
        if ext_fids:
            if plan_only and scope is not None:
                in_scope = sorted(ext_fids & scope.factory_ids)
                if in_scope:
                    return in_scope[0]
            if hide_legacy:
                active_fids = sorted(ef for ef in ext_fids if ef not in legacy_factory_ids)
                if active_fids:
                    return active_fids[0]
            return sorted(ext_fids)[0]
        return fid

    # 1. Production buildings, extractors, generators, storage, fluid buffers, sinks
    for b in all_buildings:
        if _is_excluded_building(b):
            continue

        fid = _resolve_building_factory_id(b)
        fname = factory_names.get(fid) if fid else None
        x_m, y_m, z_m = unreal_cm_to_m(b.pos_cm)
        pos_vec = Vec3M(x=round(x_m, 2), y=round(y_m, 2), z=round(z_m, 2))
        b_name = catalog.buildings.get(b.short_class, {}).get("display_name", b.short_class)

        # Stored inventories on every building (already fluid->m3 normalized by domain_extract)
        stored_by_item: dict[str, float] = defaultdict(float)
        for inv in (*b.input_inventory, *b.output_inventory):
            stored_by_item[inv.item_short_class] += inv.quantity

        # Include fluid buffer tank contents (Build_IndustrialTank_C, Build_PipeStorageTank_C)
        if b.category == "fluid_buffer" and b.fluid_box_m3 is not None and b.fluid_box_m3 > 0.0:
            fl_cls = pipe_fluid_by_actor.get(b.actor_id)
            if fl_cls and stored_by_item.get(fl_cls, 0.0) <= 0.0:
                stored_by_item[fl_cls] += max(0.0, float(b.fluid_box_m3))

        # Include Coal/Nuclear generator fluid_box_m3 fallback when Water is absent from input_inventory
        if (
            b.category == "generator"
            and b.short_class in GENERATOR_SUPPLEMENTAL_WATER_M3_MIN
            and b.fluid_box_m3 is not None
            and b.fluid_box_m3 > 0.0
            and stored_by_item.get("Desc_Water_C", 0.0) <= 0.0
        ):
            stored_by_item["Desc_Water_C"] += max(0.0, float(b.fluid_box_m3))

        recorded_stored_items: set[str] = set()

        for item_cls, qty in stored_by_item.items():
            if qty <= 0.0:
                continue
            stats[item_cls]["stored_total"] += qty
            if b.category in ("storage", "fluid_buffer"):
                recorded_stored_items.add(item_cls)
                locations[item_cls].append(
                    ItemLocationEntry(
                        kind="storage",
                        entity_id=b.actor_id,
                        label=b_name,
                        factory_id=fid,
                        factory_name=fname,
                        pos_m=pos_vec,
                        rate_per_min=0.0,
                        stored_units=round(qty, 2),
                        unit="m3" if _unit_inv(item_cls) == "m3" else "items",
                    )
                )

        if b.category == "production" and b.recipe_class:
            rec_short = short_class_name(b.recipe_class)
            rec = catalog.recipes.get(rec_short)
            if rec is not None:
                clock = max(0.0, float(b.current_potential))
                boost = max(1.0, float(b.current_production_boost))
                eff = _machine_live_efficiency(b)

                for prod in rec.get("products", []):
                    ic = prod["item_class"]
                    max_r = float(prod.get("per_min", 0.0)) * clock * boost
                    live_r = max_r * eff
                    stats[ic]["max_prod"] += max_r
                    stats[ic]["live_prod"] += live_r
                    stats[ic]["producer_count"] += 1
                    st_qty = stored_by_item.get(ic, 0.0) if ic not in recorded_stored_items else 0.0
                    recorded_stored_items.add(ic)
                    locations[ic].append(
                        ItemLocationEntry(
                            kind="producer",
                            entity_id=b.actor_id,
                            label=f"{b_name} ({rec.get('display_name', rec_short)})",
                            factory_id=fid,
                            factory_name=fname,
                            pos_m=pos_vec,
                            rate_per_min=round(live_r, 2),
                            stored_units=round(st_qty, 2),
                            unit="m3" if _unit_inv(ic) == "m3" else "items",
                        )
                    )

                for ing in rec.get("ingredients", []):
                    ic = ing["item_class"]
                    # Somersloop boosts output only, NOT ingredient consumption
                    max_r = float(ing.get("per_min", 0.0)) * clock
                    live_r = max_r * eff
                    stats[ic]["max_cons"] += max_r
                    stats[ic]["live_cons"] += live_r
                    stats[ic]["consumer_count"] += 1
                    st_qty = stored_by_item.get(ic, 0.0) if ic not in recorded_stored_items else 0.0
                    recorded_stored_items.add(ic)
                    locations[ic].append(
                        ItemLocationEntry(
                            kind="consumer",
                            entity_id=b.actor_id,
                            label=f"{b_name} ({rec.get('display_name', rec_short)})",
                            factory_id=fid,
                            factory_name=fname,
                            pos_m=pos_vec,
                            rate_per_min=round(live_r, 2),
                            stored_units=round(st_qty, 2),
                            unit="m3" if _unit_inv(ic) == "m3" else "items",
                        )
                    )

        elif b.category == "extractor":
            ic, max_r = _extractor_rate_per_min(
                b,
                catalog,
                resource_info_by_miner,
                extractor_resource_by_id=extractor_resource_by_id,
                extractor_purity_by_id=extractor_purity_by_id,
            )
            if ic and max_r > 0.0:
                eff = _machine_live_efficiency(b)
                live_r = max_r * eff
                stats[ic]["max_prod"] += max_r
                stats[ic]["live_prod"] += live_r
                stats[ic]["producer_count"] += 1
                st_qty = stored_by_item.get(ic, 0.0) if ic not in recorded_stored_items else 0.0
                recorded_stored_items.add(ic)
                locations[ic].append(
                    ItemLocationEntry(
                        kind="producer",
                        entity_id=b.actor_id,
                        label=b_name,
                        factory_id=fid,
                        factory_name=fname,
                        pos_m=pos_vec,
                        rate_per_min=round(live_r, 2),
                        stored_units=round(st_qty, 2),
                        unit="m3" if _unit_inv(ic) == "m3" else "items",
                    )
                )

        elif b.category == "generator":
            rated_mw = _compute_generator_rated_mw(b, catalog)
            fuel_short = short_class_name(b.current_fuel_class) if b.current_fuel_class else None
            if not fuel_short:
                for inv in b.input_inventory:
                    if inv.item_short_class != "Desc_Water_C":
                        fuel_short = inv.item_short_class
                        break
            if fuel_short and rated_mw > 0.0:
                dem = _estimate_generator_fuel_demand_per_min(b, catalog, fuel_short, rated_mw)
                if dem > 0.0:
                    live_dem = dem if (b.is_producing and not b.is_production_paused) else 0.0
                    stats[fuel_short]["max_cons"] += dem
                    stats[fuel_short]["live_cons"] += live_dem
                    stats[fuel_short]["consumer_count"] += 1
                    st_qty = (
                        stored_by_item.get(fuel_short, 0.0)
                        if fuel_short not in recorded_stored_items
                        else 0.0
                    )
                    recorded_stored_items.add(fuel_short)
                    locations[fuel_short].append(
                        ItemLocationEntry(
                            kind="consumer",
                            entity_id=b.actor_id,
                            label=b_name,
                            factory_id=fid,
                            factory_name=fname,
                            pos_m=pos_vec,
                            rate_per_min=round(live_dem, 2),
                            stored_units=round(st_qty, 2),
                            unit="m3" if _unit_inv(fuel_short) == "m3" else "items",
                        )
                    )

            # Supplemental Water consumption + location entry for Coal / Nuclear generators
            water_rate = GENERATOR_SUPPLEMENTAL_WATER_M3_MIN.get(b.short_class, 0.0)
            if water_rate > 0.0:
                max_w = water_rate * max(0.0, b.current_potential)
                live_w = max_w if (b.is_producing and not b.is_production_paused) else 0.0
                stats["Desc_Water_C"]["max_cons"] += max_w
                stats["Desc_Water_C"]["live_cons"] += live_w
                stats["Desc_Water_C"]["consumer_count"] += 1
                w_stored = (
                    stored_by_item.get("Desc_Water_C", 0.0)
                    if "Desc_Water_C" not in recorded_stored_items
                    else 0.0
                )
                recorded_stored_items.add("Desc_Water_C")
                locations["Desc_Water_C"].append(
                    ItemLocationEntry(
                        kind="consumer",
                        entity_id=b.actor_id,
                        label=b_name,
                        factory_id=fid,
                        factory_name=fname,
                        pos_m=pos_vec,
                        rate_per_min=round(live_w, 2),
                        stored_units=round(w_stored, 2),
                        unit="m3",
                    )
                )

            # Nuclear Power Plant radioactive waste outputs (Uranium -> 10/min, Plutonium -> 1/min)
            if (
                b.short_class == "Build_GeneratorNuclear_C"
                and fuel_short in NUCLEAR_GENERATOR_WASTE_PER_MIN
            ):
                waste_cls, base_waste_rate = NUCLEAR_GENERATOR_WASTE_PER_MIN[fuel_short]
                clock = max(0.0, float(b.current_potential))
                eff = _machine_live_efficiency(b)
                max_waste = base_waste_rate * clock
                live_waste = max_waste * eff
                stats[waste_cls]["max_prod"] += max_waste
                stats[waste_cls]["live_prod"] += live_waste
                stats[waste_cls]["producer_count"] += 1
                w_st_qty = (
                    stored_by_item.get(waste_cls, 0.0)
                    if waste_cls not in recorded_stored_items
                    else 0.0
                )
                recorded_stored_items.add(waste_cls)
                locations[waste_cls].append(
                    ItemLocationEntry(
                        kind="producer",
                        entity_id=b.actor_id,
                        label=b_name,
                        factory_id=fid,
                        factory_name=fname,
                        pos_m=pos_vec,
                        rate_per_min=round(live_waste, 2),
                        stored_units=round(w_st_qty, 2),
                        unit="items",
                    )
                )

        elif b.category == "sink":
            # Never add static input_inventory counts into sink_rate (items/min).
            # Estimate sink_rate only from connected traced belts on actively producing sinks.
            if b.is_producing and not b.is_production_paused:
                for ic, belt_cap in sink_incoming_belts.get(b.actor_id, ()):
                    fac_flows = net_item_flows.get(fid, {}) if fid else {}
                    fac_live_out = float(fac_flows.get("live_outputs", {}).get(ic, 0.0))
                    fac_max_out = float(fac_flows.get("max_outputs", {}).get(ic, 0.0))
                    if fac_live_out > 0.0:
                        est_rate = min(belt_cap, fac_live_out)
                    elif fac_max_out > 0.0:
                        est_rate = min(belt_cap, fac_max_out)
                    else:
                        est_rate = belt_cap
                    stats[ic]["sink_rate"] += est_rate
                    st_qty = stored_by_item.get(ic, 0.0) if ic not in recorded_stored_items else 0.0
                    recorded_stored_items.add(ic)
                    locations[ic].append(
                        ItemLocationEntry(
                            kind="sink",
                            entity_id=b.actor_id,
                            label=b_name,
                            factory_id=fid,
                            factory_name=fname,
                            pos_m=pos_vec,
                            rate_per_min=round(est_rate, 2),
                            stored_units=round(st_qty, 2),
                            unit="items",
                        )
                    )
            for inv in b.input_inventory:
                ic = inv.item_short_class
                if ic not in recorded_stored_items and stored_by_item.get(ic, 0.0) > 0.0:
                    recorded_stored_items.add(ic)
                    locations[ic].append(
                        ItemLocationEntry(
                            kind="sink",
                            entity_id=b.actor_id,
                            label=b_name,
                            factory_id=fid,
                            factory_name=fname,
                            pos_m=pos_vec,
                            rate_per_min=0.0,
                            stored_units=round(stored_by_item[ic], 2),
                            unit="items",
                        )
                    )

        # Record any remaining non-zero machine/generator buffers so stored_total reconciles with locations
        for item_cls, qty in stored_by_item.items():
            if qty > 0.0 and item_cls not in recorded_stored_items:
                locations[item_cls].append(
                    ItemLocationEntry(
                        kind="storage",
                        entity_id=b.actor_id,
                        label=f"{b_name} (Buffer)",
                        factory_id=fid,
                        factory_name=fname,
                        pos_m=pos_vec,
                        rate_per_min=0.0,
                        stored_units=round(qty, 2),
                        unit="m3" if _unit_inv(item_cls) == "m3" else "items",
                    )
                )

    # 2. Train platforms & freight cars (stored totals, locations, rail transport capacity)
    if trains_result is not None and getattr(trains_result, "stations", None):
        legacy_station_keys: set[str] = set()
        for st in trains_result.stations:
            attached_fids: set[str] = set()
            if st.parent_factory_id:
                attached_fids.add(st.parent_factory_id)
            for key in (st.station_id, st.actor_id, short_class_name(st.actor_id)):
                if key:
                    attached_fids.update(station_to_factories.get(key, ()))
            st_is_legacy = _is_legacy_name(st.name) or (
                bool(attached_fids) and attached_fids <= legacy_factory_ids
            )
            if st_is_legacy:
                for key in (
                    st.station_id,
                    st.actor_id,
                    short_class_name(st.actor_id),
                    st.identifier_path,
                ):
                    if key:
                        legacy_station_keys.add(key)

        for st in trains_result.stations:
            if hide_legacy and (
                st.station_id in legacy_station_keys or st.actor_id in legacy_station_keys
            ):
                continue
            if plan_only:
                assert scope is not None
                if (
                    st.station_id not in scope.station_keys
                    and st.actor_id not in scope.station_keys
                    and st.parent_factory_id not in scope.factory_ids
                ):
                    continue
            for plat in st.platforms:
                for inv in plat.inventory:
                    ic = inv.item_class
                    stats[ic]["stored_total"] += inv.quantity
                    locations[ic].append(
                        ItemLocationEntry(
                            kind="platform",
                            entity_id=plat.actor_id,
                            label=f"{st.name} Bay {plat.bay_index}",
                            factory_id=st.parent_factory_id,
                            factory_name=st.parent_factory_name,
                            pos_m=st.pos_m,
                            rate_per_min=round(plat.delta_rate_per_min or 0.0, 2),
                            stored_units=round(inv.quantity, 2),
                            unit=inv.unit,
                        )
                    )
        for tr in getattr(trains_result, "trains", []) or []:
            if hide_legacy:
                if _is_legacy_name(tr.name):
                    continue
                tr_stops = list(getattr(tr, "stops", None) or [])
                if tr_stops and all(
                    (
                        (s.station_id and s.station_id in legacy_station_keys)
                        or (
                            s.station_identifier_path
                            and s.station_identifier_path in legacy_station_keys
                        )
                    )
                    for s in tr_stops
                ):
                    continue
            if plan_only:
                assert scope is not None
                if tr.train_id not in scope.train_ids and tr.actor_id not in scope.train_ids:
                    continue
            if tr.self_driving_enabled and not tr.is_derailed:
                for car_cap in tr.car_capacities:
                    if car_cap.item_class and car_cap.max_throughput_per_min > 0.0:
                        stats[car_cap.item_class]["rail_capacity"] += car_cap.max_throughput_per_min
            for veh in tr.vehicles:
                for inv in veh.inventory:
                    ic = inv.item_class
                    stats[ic]["stored_total"] += inv.quantity
                    locations[ic].append(
                        ItemLocationEntry(
                            kind="freight_car",
                            entity_id=veh.actor_id,
                            label=f"{tr.name} Car {veh.slot_index}",
                            factory_id=None,
                            factory_name=None,
                            pos_m=tr.pos_m,
                            rate_per_min=0.0,
                            stored_units=round(inv.quantity, 2),
                            unit=inv.unit,
                        )
                    )
    else:
        # Standalone extraction when analysis/trains.py is not provided
        raw_platforms = (
            platforms if platforms is not None else extract_train_platforms(world, include_inventories=True)
        )
        raw_stations = (
            stations if stations is not None else extract_train_stations(world, platforms=raw_platforms)
        )
        raw_trains = (
            trains if trains is not None else extract_trains(world, include_inventories=True)
        )

        raw_legacy_station_keys: set[str] = set()
        station_for_plat: dict[str, tuple[TrainStationData, int]] = {}
        for st in raw_stations:
            attached_fids = set()
            for key in (st.actor_id, short_class_name(st.actor_id), st.identifier_path):
                if key:
                    attached_fids.update(station_to_factories.get(key, ()))
            st_is_legacy = _is_legacy_name(st.name) or (
                bool(attached_fids) and attached_fids <= legacy_factory_ids
            )
            if st_is_legacy:
                for key in (st.actor_id, short_class_name(st.actor_id), st.identifier_path):
                    if key:
                        raw_legacy_station_keys.add(key)
            for bay_idx, p_id in enumerate(st.platform_chain, start=1):
                station_for_plat[p_id] = (st, bay_idx)

        for plat in raw_platforms:
            st_info = station_for_plat.get(plat.actor_id)
            if hide_legacy and st_info is not None:
                st_obj = st_info[0]
                if (
                    st_obj.actor_id in raw_legacy_station_keys
                    or short_class_name(st_obj.actor_id) in raw_legacy_station_keys
                ):
                    continue
            if plan_only:
                assert scope is not None
                if st_info is None:
                    continue
                st_obj = st_info[0]
                if (
                    st_obj.actor_id not in scope.station_keys
                    and short_class_name(st_obj.actor_id) not in scope.station_keys
                    and (not st_obj.identifier_path or st_obj.identifier_path not in scope.station_keys)
                ):
                    continue
            label = f"{st_info[0].name} Bay {st_info[1]}" if st_info else short_class_name(plat.actor_id)
            px, py, pz = unreal_cm_to_m(plat.pos_cm)
            pos_vec = Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2))
            for inv in plat.inventory:
                ic = inv.item_short_class
                stats[ic]["stored_total"] += inv.quantity
                locations[ic].append(
                    ItemLocationEntry(
                        kind="platform",
                        entity_id=plat.actor_id,
                        label=label,
                        factory_id=None,
                        factory_name=None,
                        pos_m=pos_vec,
                        rate_per_min=0.0,
                        stored_units=round(inv.quantity, 2),
                        unit=inv.unit,
                    )
                )

        # Estimate rail capacity per item carried on trains (fallback loop time 6.0 min)
        for tr in raw_trains:
            if hide_legacy:
                if _is_legacy_name(tr.name):
                    continue
                tt_stops = list(tr.timetable.stops) if tr.timetable else []
                if tt_stops and all(
                    s.station_identifier_path in raw_legacy_station_keys for s in tt_stops
                ):
                    continue
            if plan_only:
                assert scope is not None
                visits_plan = bool(
                    tr.timetable
                    and any(
                        s.station_identifier_path in scope.station_keys
                        for s in tr.timetable.stops
                    )
                )
                if not visits_plan and tr.actor_id not in scope.train_ids:
                    continue
            est_loop_min = max(2.0, 2.0 * max(1, len(tr.timetable.stops) if tr.timetable else 1))
            active_train = bool(tr.is_self_driving_enabled and not tr.is_derailed)
            for slot_idx, veh in enumerate(tr.vehicles):
                if veh.vehicle_kind != "freight_wagon":
                    continue
                vx, vy, vz = unreal_cm_to_m(veh.pos_cm)
                vpos = Vec3M(x=round(vx, 2), y=round(vy, 2), z=round(vz, 2))
                car_items: set[str] = set()
                for inv in veh.inventory:
                    ic = inv.item_short_class
                    car_items.add(ic)
                    stats[ic]["stored_total"] += inv.quantity
                    locations[ic].append(
                        ItemLocationEntry(
                            kind="freight_car",
                            entity_id=veh.actor_id,
                            label=f"{tr.name} Car {slot_idx}",
                            factory_id=None,
                            factory_name=None,
                            pos_m=vpos,
                            rate_per_min=0.0,
                            stored_units=round(inv.quantity, 2),
                            unit=inv.unit,
                        )
                    )
                if active_train:
                    for ic in car_items:
                        if ic in catalog.items:
                            cap, _u = catalog.get_freight_car_capacity(ic)
                            stats[ic]["rail_capacity"] += cap / est_loop_min

    # 3. Assemble ItemBalanceRow list
    rows: list[ItemBalanceRow] = []
    for item_cls, s in stats.items():
        if (
            s["max_prod"] <= 0.0
            and s["max_cons"] <= 0.0
            and s["stored_total"] <= 0.0
            and s["rail_capacity"] <= 0.0
            and s["sink_rate"] <= 0.0
        ):
            continue
        meta = catalog.items.get(item_cls, {})
        disp = meta.get("display_name", item_cls)
        form = str(meta.get("form", "RF_SOLID"))
        unit = catalog.get_rate_unit(item_cls) if item_cls in catalog.items else "items/min"
        stack_size = catalog.get_stack_size(item_cls) if item_cls in catalog.items else 100
        color = str(meta.get("color", "#94a3b8"))
        tier_info = catalog.classify_item_tier(item_cls)

        net_max = s["max_prod"] - s["max_cons"]
        net_live = s["live_prod"] - s["live_cons"]

        if s["max_prod"] <= 0.0 and s["max_cons"] <= 0.0:
            status = "unused"
        elif net_live < -0.5:
            status = "deficit"
        elif net_live > 0.5:
            status = "surplus"
        else:
            status = "balanced"

        rows.append(
            ItemBalanceRow(
                item_class=item_cls,
                display_name=disp,
                form=form,
                unit=unit,
                stack_size=stack_size,
                color=color,
                tier=tier_info.tier,
                tier_code=tier_info.code,
                tier_label=tier_info.label,
                tier_rank=tier_info.rank,
                max_prod=round(s["max_prod"], 2),
                live_prod=round(s["live_prod"], 2),
                max_cons=round(s["max_cons"], 2),
                live_cons=round(s["live_cons"], 2),
                net_max=round(net_max, 2),
                net_live=round(net_live, 2),
                rail_capacity=round(s["rail_capacity"], 2),
                sink_rate=round(s["sink_rate"], 2),
                stored_total=round(s["stored_total"], 2),
                producer_count=s["producer_count"],
                consumer_count=s["consumer_count"],
                status=status,
            )
        )

    rows.sort(key=lambda r: (-abs(r.live_prod), -abs(r.live_cons), -r.stored_total, r.display_name))

    response = BalanceSheetResponse(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        hide_legacy=hide_legacy,
        plan_only=plan_only,
        items=rows,
    )
    if db is not None:
        response = enrich_balance_with_history(
            response, db, hide_legacy=hide_legacy, plan_only=plan_only
        )
    return BalanceAnalysisResult(response=response, locations_by_item=dict(locations))


def get_item_locations(
    balance_result: BalanceAnalysisResult,
    item_class: str,
    catalog: GameCatalog,
    *,
    snapshot_id: int = 0,
) -> ItemLocationsResponse:
    """Return all producer, consumer, storage, platform, car, and sink locations for one item."""
    resolved = item_class
    if item_class not in balance_result.locations_by_item:
        try:
            resolved = catalog.resolve_item(item_class)
        except ValueError:
            resolved = short_class_name(item_class)

    disp = catalog.items.get(resolved, {}).get("display_name", resolved)
    entries = list(balance_result.locations_by_item.get(resolved, []))
    entries.sort(key=lambda e: (-e.rate_per_min, -e.stored_units, e.kind, e.label))
    return ItemLocationsResponse(
        snapshot_id=snapshot_id,
        item_class=resolved,
        display_name=disp,
        locations=entries,
    )


_NONE_FILTER_DESCRIPTORS: frozenset[str] = frozenset(
    {FG_NONE_DESCRIPTOR, "Desc_None_C", "FGNoneDescriptor"}
)
_SPECIAL_FILTER_DESCRIPTORS: frozenset[str] = (
    _NONE_FILTER_DESCRIPTORS
    | frozenset(
        {
            "Desc_Wildcard_C",
            "FGWildCardDescriptor",
            "Desc_Overflow_C",
            "FGOverflowDescriptor",
            "Desc_AnyUndefined_C",
            "FGAnyUndefinedDescriptor",
        }
    )
)

_BELT_TIER_RATE_PER_MIN: dict[int, float] = {
    1: 60.0,
    2: 120.0,
    3: 270.0,
    4: 480.0,
    5: 780.0,
    6: 1200.0,
}

_PIPE_TIER_RATE_PER_MIN: dict[int, float] = {
    1: 300.0,
    2: 600.0,
}


def _parse_filter_descriptors(descriptors: list[str]) -> tuple[list[str], bool]:
    """Return (real_item_short_classes, explicit_none_block) from a DockingRuleSet filter list."""
    items: list[str] = []
    has_none = False
    for d in descriptors:
        short = short_class_name(d)
        if not short:
            continue
        if short in _NONE_FILTER_DESCRIPTORS:
            has_none = True
            continue
        if short in _SPECIAL_FILTER_DESCRIPTORS:
            continue
        items.append(short)
    return items, (has_none and not items)


def _extract_filter_items(descriptors: list[str]) -> list[str]:
    """Return real item short classes from a DockingRuleSet filter list (excluding special rules)."""
    items, _ = _parse_filter_descriptors(descriptors)
    return items


def _collect_cross_factory_conduit_edges(
    factories_result: Any,
    catalog: GameCatalog,
    nodes_by_id: dict[str, MacroGraphNode],
    start_edge_idx: int,
) -> list[MacroGraphEdge]:
    """Discover cross-factory belt (including sushi/mixed Smart Splitter belts) and pipe edges."""
    extracted = getattr(factories_result, "extracted", None)
    if extracted is None:
        return []

    from collections import deque as _deque

    from app.analysis.factories import (
        _SPLITTER_SPECIAL_SHORT,
        _lookup_recipe,
        _port_role,
        _splitter_port_allows_item,
    )

    factory_members: dict[str, set[str]] = getattr(factories_result, "factory_members", None) or {}
    station_to_factory: dict[str, str] = getattr(factories_result, "station_to_factory", None) or {}
    belt_item_map: dict[str, str] = getattr(factories_result, "belt_item_map", None) or {}
    platform_traced_items: dict[str, tuple[str, str]] = (
        getattr(factories_result, "platform_traced_items", None) or {}
    )
    net_item_flows: dict[str, dict[str, dict[str, float]]] = (
        getattr(factories_result, "net_item_flows", None) or {}
    )

    fc_by_id = {c.component_id: c for c in extracted.factory_connections}
    pc_by_id = {c.component_id: c for c in extracted.pipe_connections}

    dir_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    seen_dir: set[tuple[str, str, str]] = set()
    for fc in extracted.factory_connections:
        if not fc.connected_component:
            continue
        other = fc_by_id.get(fc.connected_component)
        if other is None:
            continue
        u, v = fc.outer_path, other.outer_path
        if not u or not v or u == v:
            continue
        ru, su = _port_role(fc.component_id)
        rv, sv = _port_role(other.component_id)
        if ru == "out" and rv in ("in", "any"):
            if (u, v, su) not in seen_dir:
                seen_dir.add((u, v, su))
                dir_out[u].append((v, su))
        elif rv == "out" and ru in ("in", "any"):
            if (v, u, sv) not in seen_dir:
                seen_dir.add((v, u, sv))
                dir_out[v].append((u, sv))
        elif ru == "any" and rv == "any":
            if (u, v, su) not in seen_dir:
                seen_dir.add((u, v, su))
                dir_out[u].append((v, su))
            if (v, u, sv) not in seen_dir:
                seen_dir.add((v, u, sv))
                dir_out[v].append((u, sv))

    net_id_to_fluid: dict[int, str] = {
        pn.pipe_network_id: short_class_name(pn.fluid_descriptor)
        for pn in extracted.pipe_networks
        if pn.fluid_descriptor
    }
    pipe_net_fluid_by_actor: dict[str, str] = {}
    pipe_adj: dict[str, set[str]] = defaultdict(set)
    for pc in extracted.pipe_connections:
        if pc.pipe_network_id is not None and pc.pipe_network_id in net_id_to_fluid:
            pipe_net_fluid_by_actor[pc.outer_path] = net_id_to_fluid[pc.pipe_network_id]
        if not pc.connected_component:
            continue
        other = pc_by_id.get(pc.connected_component)
        if other and pc.outer_path and other.outer_path and pc.outer_path != other.outer_path:
            pipe_adj[pc.outer_path].add(other.outer_path)
            pipe_adj[other.outer_path].add(pc.outer_path)

    for lf in extracted.lifts:
        for pt in lf.snapped_passthroughs:
            dir_out[lf.actor_id].append((pt, "snap"))
            dir_out[pt].append((lf.actor_id, "snap"))
    for pp in extracted.pipes:
        for pt in pp.snapped_passthroughs:
            pipe_adj[pp.actor_id].add(pt)
            pipe_adj[pt].add(pp.actor_id)
    for conn in extracted.connectors:
        for ref in (conn.bottom_snapped_connection, conn.top_snapped_connection):
            if not ref:
                continue
            outer = ref.rsplit(".", 1)[0] if "." in ref else ref
            if outer in extracted.pipes_by_id:
                pipe_adj[conn.actor_id].add(outer)
                pipe_adj[outer].add(conn.actor_id)
            elif outer in extracted.lifts_by_id or outer in extracted.belts_by_id:
                dir_out[conn.actor_id].append((outer, "snap"))
                dir_out[outer].append((conn.actor_id, "snap"))

    core_m2f: dict[str, str] = {}
    for fid, members in factory_members.items():
        for aid in members:
            b = extracted.buildings_by_id.get(aid)
            if b is not None and b.category in ("production", "generator"):
                core_m2f[aid] = fid

    plat_to_fac: dict[str, str] = {}
    plat_to_st_name: dict[str, str] = {}
    for st in extracted.stations:
        st_fac = station_to_factory.get(st.actor_id) or station_to_factory.get(
            short_class_name(st.actor_id)
        )
        for pid in st.platform_chain:
            plat_to_st_name[pid] = st.name
            if st_fac:
                plat_to_fac[pid] = st_fac

    bldg_solid_prods: dict[str, set[str]] = {}
    bldg_fluid_prods: dict[str, set[str]] = {}
    bldg_solid_ings: dict[str, set[str]] = {}
    bldg_fluid_ings: dict[str, set[str]] = {}
    for aid in core_m2f:
        b = extracted.buildings_by_id[aid]
        sp_set: set[str] = set()
        fp_set: set[str] = set()
        si_set: set[str] = set()
        fi_set: set[str] = set()
        if b.category == "production" and b.recipe_class:
            rec = _lookup_recipe(catalog, b.recipe_class)
            if rec:
                for p in rec.get("products", []):
                    ic = short_class_name(str(p.get("item_class", "")))
                    if ic:
                        (fp_set if p.get("unit") == "m3" else sp_set).add(ic)
                for ing in rec.get("ingredients", []):
                    ic = short_class_name(str(ing.get("item_class", "")))
                    if ic:
                        (fi_set if ing.get("unit") == "m3" else si_set).add(ic)
        elif b.category == "generator" and b.current_fuel_class:
            fc_s = short_class_name(b.current_fuel_class)
            if fc_s:
                (fi_set if catalog.items.get(fc_s, {}).get("is_fluid") else si_set).add(fc_s)
        bldg_solid_prods[aid] = sp_set
        bldg_fluid_prods[aid] = fp_set
        bldg_solid_ings[aid] = si_set
        bldg_fluid_ings[aid] = fi_set

    def _conduit_belt_cap(actor_id: str) -> float:
        b_obj = extracted.belts_by_id.get(actor_id)
        if b_obj is not None:
            return _BELT_TIER_RATE_PER_MIN.get(b_obj.tier, 60.0)
        l_obj = extracted.lifts_by_id.get(actor_id)
        if l_obj is not None:
            return _BELT_TIER_RATE_PER_MIN.get(l_obj.tier, 60.0)
        return 0.0

    def _conduit_pipe_cap(actor_id: str) -> float:
        p_obj = extracted.pipes_by_id.get(actor_id)
        if p_obj is not None:
            return _PIPE_TIER_RATE_PER_MIN.get(p_obj.tier, 300.0)
        return 0.0

    # Key: (transport_mode, src_fac, dst_fac, item_cls) -> dict with cap, src_st, dst_st
    discovered: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def _record_edge(
        mode: str,
        src_fac: str,
        dst_fac: str,
        item_cls: str,
        cap: float,
        *,
        src_station: str | None = None,
        dst_station: str | None = None,
    ) -> None:
        if not item_cls or item_cls in _SPECIAL_FILTER_DESCRIPTORS:
            return
        if src_fac == dst_fac:
            return
        if src_fac not in nodes_by_id or dst_fac not in nodes_by_id:
            return
        key = (mode, src_fac, dst_fac, item_cls)
        existing = discovered.get(key)
        if existing is None:
            discovered[key] = {
                "cap": cap,
                "src_station": src_station,
                "dst_station": dst_station,
            }
        else:
            existing["cap"] = max(existing["cap"], cap)
            if not existing["src_station"] and src_station:
                existing["src_station"] = src_station
            if not existing["dst_station"] and dst_station:
                existing["dst_station"] = dst_station

    # Pathway A & B: Core production building in F -> core in G != F or external LOAD platform
    for aid, src_fac in core_m2f.items():
        if src_fac not in nodes_by_id:
            continue
        for ic in bldg_solid_prods.get(aid, ()):
            q: _deque[tuple[str, int, float]] = _deque([(aid, 0, 0.0)])
            seen: set[str] = {aid}
            while q:
                cur, depth, max_cap = q.popleft()
                if depth >= 45:
                    continue
                cur_b = extracted.buildings_by_id.get(cur)
                is_smart = (
                    cur_b is not None
                    and cur_b.category == "splitter"
                    and bool(cur_b.sort_rules)
                )
                for nb, port_suf in dir_out.get(cur, ()):
                    if is_smart and not _splitter_port_allows_item(cur_b, port_suf, ic):
                        continue
                    if nb in seen:
                        continue
                    seen.add(nb)
                    nb_cap = _conduit_belt_cap(nb)
                    next_cap = max(max_cap, nb_cap)
                    if nb in core_m2f:
                        dst_fac = core_m2f[nb]
                        if dst_fac != src_fac:
                            dst_ings = bldg_solid_ings.get(nb, set())
                            if not dst_ings or ic in dst_ings:
                                _record_edge("belt", src_fac, dst_fac, ic, next_cap or 780.0)
                        continue
                    if nb in extracted.platforms_by_id:
                        plat = extracted.platforms_by_id[nb]
                        pfac = plat_to_fac.get(nb)
                        if pfac and pfac != src_fac and plat.is_in_load_mode is True:
                            _record_edge(
                                "belt",
                                src_fac,
                                pfac,
                                ic,
                                next_cap or 780.0,
                                dst_station=plat_to_st_name.get(nb),
                            )
                        continue
                    nb_b = extracted.buildings_by_id.get(nb)
                    if nb_b is not None and nb_b.category in ("extractor", "sink"):
                        continue
                    q.append((nb, depth + 1, next_cap))

        # Fluid pathways from core producer F -> core G or external liquid LOAD platform
        for fl in bldg_fluid_prods.get(aid, ()):
            qp: _deque[tuple[str, int, float]] = _deque([(aid, 0, 0.0)])
            seen_p: set[str] = {aid}
            while qp:
                cur, depth, max_cap = qp.popleft()
                if depth >= 60:
                    continue
                for nb in pipe_adj.get(cur, ()):
                    if nb in seen_p:
                        continue
                    seen_p.add(nb)
                    nb_cap = _conduit_pipe_cap(nb)
                    next_cap = max(max_cap, nb_cap)
                    if nb in core_m2f:
                        dst_fac = core_m2f[nb]
                        if dst_fac != src_fac:
                            net_fl = (
                                pipe_net_fluid_by_actor.get(cur)
                                or pipe_net_fluid_by_actor.get(nb)
                            )
                            dst_fings = bldg_fluid_ings.get(nb, set())
                            if (not net_fl or net_fl == fl) and (
                                not dst_fings or fl in dst_fings
                            ):
                                _record_edge("pipe", src_fac, dst_fac, fl, next_cap or 600.0)
                        continue
                    if nb in extracted.platforms_by_id:
                        plat = extracted.platforms_by_id[nb]
                        pfac = plat_to_fac.get(nb)
                        if pfac and pfac != src_fac and plat.is_in_load_mode is True:
                            net_fl = (
                                pipe_net_fluid_by_actor.get(cur)
                                or pipe_net_fluid_by_actor.get(nb)
                            )
                            if not net_fl or net_fl == fl:
                                _record_edge(
                                    "pipe",
                                    src_fac,
                                    pfac,
                                    fl,
                                    next_cap or 600.0,
                                    dst_station=plat_to_st_name.get(nb),
                                )
                        continue
                    nb_b = extracted.buildings_by_id.get(nb)
                    if nb_b is not None and nb_b.category in ("extractor", "sink"):
                        continue
                    qp.append((nb, depth + 1, next_cap))

    # Pathway C: UNLOAD platform owned by F -> sushi/single belt or pipe -> core in G != F
    for plat in extracted.platforms:
        if plat.is_in_load_mode is not False or plat.platform_kind == "empty":
            continue
        src_fac = plat_to_fac.get(plat.actor_id)
        if not src_fac or src_fac not in nodes_by_id:
            continue
        st_name = plat_to_st_name.get(plat.actor_id)

        if plat.platform_kind == "liquid":
            fl_seeds: set[str] = {
                inv.item_short_class for inv in plat.inventory if inv.item_short_class
            }
            net_fl = pipe_net_fluid_by_actor.get(plat.actor_id)
            if net_fl:
                fl_seeds.add(net_fl)
            for fl in fl_seeds:
                qp = _deque([(plat.actor_id, 0, 0.0)])
                seen_p = {plat.actor_id}
                while qp:
                    cur, depth, max_cap = qp.popleft()
                    if depth >= 60:
                        continue
                    for nb in pipe_adj.get(cur, ()):
                        if nb in seen_p:
                            continue
                        seen_p.add(nb)
                        next_cap = max(max_cap, _conduit_pipe_cap(nb))
                        if nb in core_m2f:
                            dst_fac = core_m2f[nb]
                            if dst_fac != src_fac:
                                dst_fings = bldg_fluid_ings.get(nb, set())
                                if not dst_fings or fl in dst_fings:
                                    _record_edge(
                                        "pipe",
                                        src_fac,
                                        dst_fac,
                                        fl,
                                        next_cap or 600.0,
                                        src_station=st_name,
                                    )
                            continue
                        if nb in extracted.platforms_by_id:
                            continue
                        nb_b = extracted.buildings_by_id.get(nb)
                        if nb_b is not None and nb_b.category in ("extractor", "sink"):
                            continue
                        qp.append((nb, depth + 1, next_cap))
        else:
            # First gather candidate items: inventory + downstream Smart Splitter rules + traced item
            seed_items: set[str] = {
                inv.item_short_class
                for inv in plat.inventory
                if inv.item_short_class and not inv.is_fluid
            }
            tr_pair = platform_traced_items.get(plat.actor_id)
            if tr_pair and tr_pair[0]:
                seed_items.add(tr_pair[0])

            # Probe downstream conduits/splitters to discover sushi-belt Smart Splitter sorted items
            probe_q: _deque[tuple[str, int]] = _deque([(plat.actor_id, 0)])
            probe_seen: set[str] = {plat.actor_id}
            direct_traced: set[str] = set()
            while probe_q:
                cur, depth = probe_q.popleft()
                if depth >= 45:
                    continue
                for nb, _ in dir_out.get(cur, ()):
                    if nb in probe_seen:
                        continue
                    probe_seen.add(nb)
                    if depth <= 2:
                        tr_ic = belt_item_map.get(nb)
                        if tr_ic:
                            direct_traced.add(tr_ic)
                    if nb in core_m2f or nb in extracted.platforms_by_id:
                        continue
                    nb_b = extracted.buildings_by_id.get(nb)
                    if nb_b is not None and nb_b.category == "splitter" and nb_b.sort_rules:
                        for rule in nb_b.sort_rules:
                            r_short = short_class_name(rule.item_class)
                            if r_short and r_short not in _SPLITTER_SPECIAL_SHORT:
                                seed_items.add(r_short)
                    if nb_b is not None and nb_b.category in ("extractor", "sink"):
                        continue
                    probe_q.append((nb, depth + 1))

            if not seed_items:
                seed_items.update(direct_traced)

            for ic in sorted(seed_items):
                q = _deque([(plat.actor_id, 0, 0.0)])
                seen = {plat.actor_id}
                while q:
                    cur, depth, max_cap = q.popleft()
                    if depth >= 45:
                        continue
                    cur_b = extracted.buildings_by_id.get(cur)
                    is_smart = (
                        cur_b is not None
                        and cur_b.category == "splitter"
                        and bool(cur_b.sort_rules)
                    )
                    for nb, port_suf in dir_out.get(cur, ()):
                        if is_smart and not _splitter_port_allows_item(cur_b, port_suf, ic):
                            continue
                        if nb in seen:
                            continue
                        seen.add(nb)
                        next_cap = max(max_cap, _conduit_belt_cap(nb))
                        if nb in core_m2f:
                            dst_fac = core_m2f[nb]
                            if dst_fac != src_fac:
                                dst_ings = bldg_solid_ings.get(nb, set())
                                if not dst_ings or ic in dst_ings:
                                    _record_edge(
                                        "belt",
                                        src_fac,
                                        dst_fac,
                                        ic,
                                        next_cap or 780.0,
                                        src_station=st_name,
                                    )
                            continue
                        if nb in extracted.platforms_by_id:
                            continue
                        nb_b = extracted.buildings_by_id.get(nb)
                        if nb_b is not None and nb_b.category in ("extractor", "sink"):
                            continue
                        q.append((nb, depth + 1, next_cap))

    out_edges: list[MacroGraphEdge] = []
    edge_idx = start_edge_idx
    for (mode, src_fac, dst_fac, item_cls), info in sorted(discovered.items()):
        meta = catalog.items.get(item_cls, {})
        item_name = str(meta.get("display_name", item_cls))
        color = str(meta.get("color", "#94a3b8"))
        unit = catalog.get_rate_unit(item_cls) if item_cls in catalog.items else (
            "m3/min" if mode == "pipe" else "items/min"
        )
        cap_per_min = round(float(info["cap"]), 2)

        # Estimate flow rate from factory boundary flows, capped by conduit capacity
        src_out = float(net_item_flows.get(src_fac, {}).get("max_outputs", {}).get(item_cls, 0.0))
        dst_in = float(net_item_flows.get(dst_fac, {}).get("max_inputs", {}).get(item_cls, 0.0))
        if src_out > 0.0 and dst_in > 0.0:
            est_rate = min(src_out, dst_in)
        elif dst_in > 0.0:
            est_rate = dst_in
        elif src_out > 0.0:
            est_rate = src_out
        else:
            est_rate = 0.0
        if cap_per_min > 0.0:
            est_rate = min(est_rate, cap_per_min)
        est_rate = round(est_rate, 2)
        util_pct = round((est_rate / cap_per_min) * 100.0, 1) if cap_per_min > 0.0 else 0.0

        edge_idx += 1
        out_edges.append(
            MacroGraphEdge(
                id=f"macro-e{edge_idx}",
                source=src_fac,
                target=dst_fac,
                transport_mode=mode,  # type: ignore[arg-type]
                train_id=None,
                train_name=None,
                source_station_name=info["src_station"],
                target_station_name=info["dst_station"],
                item_class=item_cls,
                item_name=item_name,
                color=color,
                rate_per_min=est_rate,
                capacity_per_min=cap_per_min,
                unit=unit,
                utilization_pct=util_pct,
            )
        )

    return out_edges


def build_macro_graph(
    world: SaveWorld,
    catalog: GameCatalog,
    *,
    snapshot_id: int = 0,
    save_hash: str = "",
    hide_legacy: bool = False,
    plan_only: bool = False,
    plan_scope: PlanScope | None = None,
    factories_result: Any | None = None,
    trains_result: Any | None = None,
) -> MacroGraphResponse:
    """Build Macro Factory-to-Factory Logistics Graph (trains, belts, pipes, drones)."""
    nodes_by_id: dict[str, MacroGraphNode] = {}
    station_to_node: dict[str, str] = {}
    hidden_factory_ids: set[str] = set()
    hidden_station_keys: set[str] = set()

    scope: PlanScope | None = None
    if plan_only:
        scope = plan_scope or compute_plan_scope(
            factories_result,
            trains_result=trains_result,
        )

    # 1. Add factory nodes when factories_result is available
    if factories_result is not None:
        raw_st_to_fac: dict[str, str] = dict(getattr(factories_result, "station_to_factory", {}) or {})
        fac_iter = (
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "summaries", None)
            or getattr(factories_result, "factories", None)
            or []
        )
        for f in fac_iter:
            if plan_only:
                assert scope is not None
                if f.factory_id not in scope.factory_ids:
                    hidden_factory_ids.add(f.factory_id)
                    continue
            elif hide_legacy and f.is_legacy:
                hidden_factory_ids.add(f.factory_id)
                continue
            nodes_by_id[f.factory_id] = MacroGraphNode(
                id=f.factory_id,
                label=f.name,
                kind="factory",
                health_status=f.health_status,
                is_legacy=f.is_legacy,
                pos_m=Vec2M(x=round(f.centroid_m.x, 2), y=round(f.centroid_m.y, 2)),
                power_mw=round(f.power_mw, 2),
                machine_count=f.machine_count,
            )
        for st_id, fac_id in raw_st_to_fac.items():
            if fac_id in hidden_factory_ids:
                hidden_station_keys.add(st_id)
                hidden_station_keys.add(short_class_name(st_id))
            elif fac_id in nodes_by_id:
                station_to_node[st_id] = fac_id
                station_to_node[short_class_name(st_id)] = fac_id

    # 2. Load stations and trains (prefer trains_result, else direct domain extraction)
    station_meta: dict[str, tuple[str, Vec2M, dict[int, bool | None], dict[int, list[str]]]] = {}
    if trains_result is not None and getattr(trains_result, "stations", None):
        for st in trains_result.stations:
            st_hidden = (
                (st.parent_factory_id in hidden_factory_ids)
                or (st.station_id in hidden_station_keys)
                or (st.actor_id in hidden_station_keys)
                or (short_class_name(st.actor_id) in hidden_station_keys)
                or (hide_legacy and _is_legacy_name(st.name))
            )
            if st_hidden:
                for key in (
                    st.station_id,
                    st.actor_id,
                    short_class_name(st.actor_id),
                    st.identifier_path,
                ):
                    if key:
                        hidden_station_keys.add(key)
            modes = {p.bay_index: p.is_load_mode for p in st.platforms}
            plat_items = {
                p.bay_index: [i.item_class for i in p.inventory] for p in st.platforms
            }
            pos_2d = Vec2M(x=round(st.pos_m.x, 2), y=round(st.pos_m.y, 2))
            station_meta[st.station_id] = (st.name, pos_2d, modes, plat_items)
            if st.identifier_path:
                station_meta[st.identifier_path] = (st.name, pos_2d, modes, plat_items)
                if st.station_id in station_to_node and not st_hidden:
                    station_to_node[st.identifier_path] = station_to_node[st.station_id]
    else:
        raw_plats = extract_train_platforms(world, include_inventories=True)
        plat_by_id = {p.actor_id: p for p in raw_plats}
        raw_stations = extract_train_stations(world, platforms=raw_plats)
        for st in raw_stations:
            st_hidden = (
                (st.actor_id in hidden_station_keys)
                or (short_class_name(st.actor_id) in hidden_station_keys)
                or (hide_legacy and _is_legacy_name(st.name))
            )
            if st_hidden:
                for key in (st.actor_id, short_class_name(st.actor_id), st.identifier_path):
                    if key:
                        hidden_station_keys.add(key)
            modes: dict[int, bool | None] = {}
            plat_items: dict[int, list[str]] = {}
            for idx, pid in enumerate(st.platform_chain, start=1):
                p = plat_by_id.get(pid)
                if p is not None:
                    modes[idx] = p.is_in_load_mode
                    plat_items[idx] = [i.item_short_class for i in p.inventory]
            mx, my = unreal_to_map_2d(st.pos_cm)
            pos_2d = Vec2M(x=round(mx, 2), y=round(my, 2))
            station_meta[st.actor_id] = (st.name, pos_2d, modes, plat_items)
            if st.identifier_path:
                station_meta[st.identifier_path] = (st.name, pos_2d, modes, plat_items)
                if st.actor_id in station_to_node and not st_hidden:
                    station_to_node[st.identifier_path] = station_to_node[st.actor_id]

    def _ensure_station_node(st_key: str) -> str | None:
        if st_key in hidden_station_keys or short_class_name(st_key) in hidden_station_keys:
            return None
        if st_key in station_to_node:
            return station_to_node[st_key]
        if plan_only:
            return None
        info = station_meta.get(st_key)
        if info is None:
            return None
        st_name, pos_2d, _modes, _pitems = info
        if hide_legacy and _is_legacy_name(st_name):
            return None
        node_id = f"st:{short_class_name(st_key)}"
        if node_id not in nodes_by_id:
            nodes_by_id[node_id] = MacroGraphNode(
                id=node_id,
                label=st_name,
                kind="station",
                health_status="healthy",
                is_legacy=False,
                pos_m=pos_2d,
                power_mw=0.0,
                machine_count=0,
            )
        station_to_node[st_key] = node_id
        return node_id

    # 3. Derive factory-to-factory edges from train routes
    edges: list[MacroGraphEdge] = []
    edge_idx = 0

    def _process_train_stops(
        train_id: str,
        train_name: str,
        est_loop_min: float,
        wagon_count: int,
        stops_info: list[tuple[str, list[str], bool, list[str], bool]],
        car_items_by_slot: dict[int, str],
        car_rate_by_item: dict[str, float],
    ) -> None:
        nonlocal edge_idx
        if len(stops_info) < 2:
            return
        # Classify each stop as load and/or unload per item
        loaders: dict[str, list[str]] = defaultdict(list)
        unloaders: dict[str, list[str]] = defaultdict(list)

        for st_key, load_filters, load_blocked_none, unload_filters, unload_blocked_none in stops_info:
            info = station_meta.get(st_key)
            if info is None:
                continue
            _st_name, _pos, modes, plat_items = info
            has_load_bay = any(m is True for m in modes.values())
            has_unload_bay = any(m is False for m in modes.values())

            inferred_load_items = list(load_filters)
            inferred_unload_items = list(unload_filters)

            if not inferred_load_items and not load_blocked_none and has_load_bay:
                for b_idx, m in modes.items():
                    if m is True:
                        inferred_load_items.extend(plat_items.get(b_idx, []))
                        if b_idx in car_items_by_slot:
                            inferred_load_items.append(car_items_by_slot[b_idx])
            if not inferred_unload_items and not unload_blocked_none and has_unload_bay:
                for b_idx, m in modes.items():
                    if m is False:
                        inferred_unload_items.extend(plat_items.get(b_idx, []))
                        if b_idx in car_items_by_slot:
                            inferred_unload_items.append(car_items_by_slot[b_idx])

            for ic in set(inferred_load_items):
                if ic and ic not in _SPECIAL_FILTER_DESCRIPTORS:
                    loaders[ic].append(st_key)
            for ic in set(inferred_unload_items):
                if ic and ic not in _SPECIAL_FILTER_DESCRIPTORS:
                    unloaders[ic].append(st_key)

        for item_cls, src_stations in loaders.items():
            dst_stations = unloaders.get(item_cls, [])
            if not dst_stations:
                continue
            meta = catalog.items.get(item_cls, {})
            item_name = meta.get("display_name", item_cls)
            color = str(meta.get("color", "#94a3b8"))
            unit = catalog.get_rate_unit(item_cls) if item_cls in catalog.items else "items/min"

            cap_per_min = car_rate_by_item.get(item_cls, 0.0)
            if cap_per_min <= 0.0 and item_cls in catalog.items:
                car_cap, _u = catalog.get_freight_car_capacity(item_cls)
                loop_m = max(2.0, est_loop_min)
                cars_for_item = max(
                    1, sum(1 for v in car_items_by_slot.values() if v == item_cls)
                )
                cap_per_min = (car_cap * cars_for_item) / loop_m

            seen_pairs: set[tuple[str, str]] = set()
            for src_st in src_stations:
                src_node = _ensure_station_node(src_st)
                if not src_node:
                    continue
                src_st_info = station_meta.get(src_st)
                src_st_name = src_st_info[0] if src_st_info else None
                for dst_st in dst_stations:
                    dst_node = _ensure_station_node(dst_st)
                    if not dst_node or dst_node == src_node:
                        continue
                    pair = (src_node, dst_node)
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    dst_st_info = station_meta.get(dst_st)
                    dst_st_name = dst_st_info[0] if dst_st_info else None
                    edge_idx += 1
                    est_rate = round(cap_per_min * 0.5, 2) if cap_per_min > 0.0 else 0.0
                    util_pct = (
                        round((est_rate / cap_per_min) * 100.0, 1) if cap_per_min > 0.0 else 0.0
                    )
                    edges.append(
                        MacroGraphEdge(
                            id=f"macro-e{edge_idx}",
                            source=src_node,
                            target=dst_node,
                            transport_mode="train",
                            train_id=train_id,
                            train_name=train_name,
                            source_station_name=src_st_name,
                            target_station_name=dst_st_name,
                            item_class=item_cls,
                            item_name=item_name,
                            color=color,
                            rate_per_min=est_rate,
                            capacity_per_min=round(cap_per_min, 2),
                            unit=unit,
                            utilization_pct=util_pct,
                        )
                    )

    if trains_result is not None and getattr(trains_result, "trains", None):
        for tr in trains_result.trains:
            if hide_legacy and _is_legacy_name(tr.name):
                continue
            stops_info = []
            for s in tr.stops:
                lf, lf_none = _parse_filter_descriptors(s.docking_rule_set.load_filter_descriptors)
                uf, uf_none = _parse_filter_descriptors(s.docking_rule_set.unload_filter_descriptors)
                stops_info.append(
                    (s.station_id or s.station_identifier_path, lf, lf_none, uf, uf_none)
                )
            car_items = {
                c.slot_index: c.item_class
                for c in tr.car_capacities
                if c.item_class
            }
            car_rates: dict[str, float] = defaultdict(float)
            for c in tr.car_capacities:
                if c.item_class:
                    car_rates[c.item_class] += c.max_throughput_per_min
            _process_train_stops(
                tr.train_id,
                tr.name,
                tr.est_loop_min or 6.0,
                tr.wagon_count,
                stops_info,
                car_items,
                car_rates,
            )
    else:
        raw_trains = extract_trains(world, include_inventories=True)
        for tr in raw_trains:
            if hide_legacy and _is_legacy_name(tr.name):
                continue
            if not tr.timetable or len(tr.timetable.stops) < 2:
                continue
            stops_info = []
            for s in tr.timetable.stops:
                lf, lf_none = _parse_filter_descriptors(s.docking_rule_set.load_filter_descriptors)
                uf, uf_none = _parse_filter_descriptors(s.docking_rule_set.unload_filter_descriptors)
                stops_info.append((s.station_identifier_path, lf, lf_none, uf, uf_none))
            car_items = {}
            for slot_idx, veh in enumerate(tr.vehicles):
                if veh.vehicle_kind == "freight_wagon" and veh.inventory:
                    car_items[slot_idx] = veh.inventory[0].item_short_class
            _process_train_stops(
                short_class_name(tr.actor_id),
                tr.name,
                max(2.0, 2.0 * len(tr.timetable.stops)),
                tr.wagon_count,
                stops_info,
                car_items,
                {},
            )

    # 4. Derive cross-factory belt (including sushi/Smart Splitter belts) and pipe edges
    if factories_result is not None:
        conduit_edges = _collect_cross_factory_conduit_edges(
            factories_result,
            catalog,
            nodes_by_id,
            start_edge_idx=edge_idx,
        )
        edges.extend(conduit_edges)

    return MacroGraphResponse(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        hide_legacy=hide_legacy,
        plan_only=plan_only,
        nodes=list(nodes_by_id.values()),
        edges=edges,
    )
