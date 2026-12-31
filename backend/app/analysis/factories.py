"""Graph-cut hybrid factory clustering, recipe-traced item propagation, and health analysis.

Implements Section 4.3 of the Satisfactory Mapper architecture plan:
1. Graph-cut hybrid clustering over FGFactoryConnectionComponent and
   FGPipeConnectionComponent, cutting edges at train platforms (handling merged
   stations), extractor-rooted fluid networks, storage containers / fluid
   buffers, and belts/pipes (including contiguous pure-conduit chains) longer
   than `belt_cut_threshold_m` (default 120 m).
2. Community / spatial-bridge refinement to prevent single mega-cluster
   over-merges while keeping cohesive multi-stage microfactories together.
3. Downstream recipe-output tracing through belts, lifts, pipes, smart/
   programmable splitter rules, pipe network fluid descriptors, and platform
   inventories to populate `belt_item_map` and compute net boundary
   inputs/outputs per minute (excluding internal intra-factory transfers).
4. Per-machine health classification (`no_recipe`, `standby`, `unpowered`
   [inferred=True], `healthy`, `back_pressured`, `starving`, `degraded`),
   power consumption rollup (preferring saved `mTargetConsumption` with catalog
   fallback), SQLite `factory_overrides` application, and `is_legacy`
   auto-suggestion.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Literal

from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    BeltData,
    FactoryBuildingData,
    FactoryConnectionData,
    InventoryItemData,
    LiftData,
    PipeConnectionData,
    PipeData,
    PipeNetworkData,
    PowerCircuitData,
    PowerInfoData,
    SplinePointData,
    TrainData,
    TrainPlatformData,
    TrainStationData,
    extract_belts,
    extract_factory_buildings,
    extract_factory_connections,
    extract_lifts,
    extract_pipe_connections,
    extract_pipe_networks,
    extract_pipes,
    extract_power_circuits,
    extract_power_info,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
    short_class_name,
    unreal_cm_to_m,
    unreal_to_map_2d,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    FactoryAlertRef,
    FactoryDetail,
    FactoryHealthStatus,
    FactorySummary,
    InventoryEntry,
    ItemRate,
    MachineDetail,
    MachineHealthStatus,
    Vec2M,
    Vec3M,
)

# Special smart/programmable splitter rule descriptors
_SPLITTER_WILDCARD_SHORT: frozenset[str] = frozenset(
    {"Desc_Wildcard_C", "FGWildCardDescriptor"}
)
_SPLITTER_ANY_UNDEFINED_SHORT: frozenset[str] = frozenset(
    {"Desc_AnyUndefined_C", "FGAnyUndefinedDescriptor"}
)
_SPLITTER_OVERFLOW_SHORT: frozenset[str] = frozenset(
    {"Desc_Overflow_C", "FGOverflowDescriptor"}
)
_SPLITTER_NONE_SHORT: frozenset[str] = frozenset(
    {"Desc_None_C", "FGNoneDescriptor"}
)
_SPLITTER_SPECIAL_SHORT: frozenset[str] = (
    _SPLITTER_WILDCARD_SHORT
    | _SPLITTER_ANY_UNDEFINED_SHORT
    | _SPLITTER_OVERFLOW_SHORT
    | _SPLITTER_NONE_SHORT
)

# Somersloop item short class name in Satisfactory 1.2.6
SOMERSLOOP_ITEM_CLASS = "Desc_WAT1_C"

# Default fallback extractor items when output inventory is empty
_EXTRACTOR_DEFAULT_ITEM: dict[str, str] = {
    "Build_WaterPump_C": "Desc_Water_C",
    "Build_OilPump_C": "Desc_LiquidOil_C",
}

_RESOURCE_NAME_HINTS: list[tuple[str, str]] = [
    ("iron", "Desc_OreIron_C"),
    ("copper", "Desc_OreCopper_C"),
    ("limestone", "Desc_Stone_C"),
    ("stone", "Desc_Stone_C"),
    ("coal", "Desc_Coal_C"),
    ("caterium", "Desc_OreGold_C"),
    ("gold", "Desc_OreGold_C"),
    ("quartz", "Desc_RawQuartz_C"),
    ("sulfur", "Desc_Sulfur_C"),
    ("bauxite", "Desc_OreBauxite_C"),
    ("uranium", "Desc_OreUranium_C"),
    ("sam", "Desc_SAM_C"),
    ("nitrogen", "Desc_NitrogenGas_C"),
    ("oil", "Desc_LiquidOil_C"),
    ("water", "Desc_Water_C"),
]

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_STATION_PREFIX_RE = re.compile(r"^(?:->|<-|\s)+")
_STATION_PARENS_RE = re.compile(r"\([^)]*\)")


@dataclass
class ExtractedWorldCache:
    """Reusable extracted domain objects shared between factories.py and layout3d.py."""

    buildings: list[FactoryBuildingData]
    buildings_by_id: dict[str, FactoryBuildingData]
    belts: list[BeltData]
    belts_by_id: dict[str, BeltData]
    lifts: list[LiftData]
    lifts_by_id: dict[str, LiftData]
    pipes: list[PipeData]
    pipes_by_id: dict[str, PipeData]
    pipe_networks: list[PipeNetworkData]
    factory_connections: list[FactoryConnectionData]
    pipe_connections: list[PipeConnectionData]
    platforms: list[TrainPlatformData]
    platforms_by_id: dict[str, TrainPlatformData]
    stations: list[TrainStationData]
    stations_by_id: dict[str, TrainStationData]
    trains: list[TrainData]
    power_info_by_id: dict[str, PowerInfoData]
    power_info_by_outer: dict[str, PowerInfoData]


@dataclass
class FactoryAnalysisResult:
    """Complete result of factory clustering, item tracing, and health analysis."""

    factories: list[FactoryDetail]
    summaries: list[FactorySummary]
    machine_to_factory: dict[str, str]
    station_to_factory: dict[str, str]
    belt_item_map: dict[str, str]
    net_item_flows: dict[str, dict[str, dict[str, float]]]
    all_factories: list[FactoryDetail] = field(default_factory=list)
    factory_members: dict[str, set[str]] = field(default_factory=dict)
    factory_stations: dict[str, list[str]] = field(default_factory=dict)
    factory_polygons_m: dict[str, list[Vec2M]] = field(default_factory=dict)
    unpowered_machine_ids: set[str] = field(default_factory=set)
    extracted: ExtractedWorldCache | None = None

    def get_factory(self, factory_id: str) -> FactoryDetail | None:
        for fac in self.all_factories or self.factories:
            if fac.factory_id == factory_id:
                return fac
        return None


# ---------------------------------------------------------------------------
# Helpers: Geometry, Naming, Catalog Lookups
# ---------------------------------------------------------------------------


def _slugify(text: str, max_len: int = 36) -> str:
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    if not slug:
        slug = "factory"
    return slug[:max_len].rstrip("-")


def _clean_station_name(name: str) -> str:
    cleaned = _STATION_PARENS_RE.sub("", name)
    cleaned = _STATION_PREFIX_RE.sub("", cleaned)
    cleaned = cleaned.replace("->", "").replace("<-", "").strip(" -/|,")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or name.strip()


def _spline_length_m(points: list[SplinePointData]) -> float:
    if len(points) < 2:
        return 0.0
    total_cm = 0.0
    for a, b in zip(points, points[1:]):
        dx = b.location[0] - a.location[0]
        dy = b.location[1] - a.location[1]
        dz = b.location[2] - a.location[2]
        total_cm += math.sqrt(dx * dx + dy * dy + dz * dz)
    return total_cm / 100.0


def _lift_length_m(lift: LiftData) -> float:
    tx, ty, tz = lift.top_transform.translation
    return math.sqrt(tx * tx + ty * ty + tz * tz) / 100.0


def _convex_hull_2d(points: list[tuple[float, float]], pad_m: float = 12.0) -> list[Vec2M]:
    """Compute a padded 2D convex hull polygon for map footprints."""
    if not points:
        return []
    unique = sorted(set((round(x, 2), round(y, 2)) for x, y in points))
    if len(unique) == 1:
        x, y = unique[0]
        return [
            Vec2M(x=x - pad_m, y=y - pad_m),
            Vec2M(x=x + pad_m, y=y - pad_m),
            Vec2M(x=x + pad_m, y=y + pad_m),
            Vec2M(x=x - pad_m, y=y + pad_m),
        ]
    if len(unique) == 2:
        (x1, y1), (x2, y2) = unique
        min_x, max_x = min(x1, x2) - pad_m, max(x1, x2) + pad_m
        min_y, max_y = min(y1, y2) - pad_m, max(y1, y2) + pad_m
        return [
            Vec2M(x=min_x, y=min_y),
            Vec2M(x=max_x, y=min_y),
            Vec2M(x=max_x, y=max_y),
            Vec2M(x=min_x, y=max_y),
        ]

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in unique:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)

    upper: list[tuple[float, float]] = []
    for p in reversed(unique):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)

    hull = lower[:-1] + upper[:-1]
    if not hull:
        return []

    cx = sum(p[0] for p in hull) / len(hull)
    cy = sum(p[1] for p in hull) / len(hull)
    padded: list[Vec2M] = []
    for hx, hy in hull:
        dx, dy = hx - cx, hy - cy
        dist = math.hypot(dx, dy)
        if dist > 1e-6:
            padded.append(Vec2M(x=round(hx + (dx / dist) * pad_m, 2), y=round(hy + (dy / dist) * pad_m, 2)))
        else:
            padded.append(Vec2M(x=round(hx, 2), y=round(hy, 2)))
    return padded


def _lookup_item_meta(catalog: GameCatalog, item_class: str) -> tuple[str, str, Literal["items/min", "m3/min"], Literal["items", "m3"], str, int]:
    """Return (short_class, display_name, rate_unit, inv_unit, color, stack_size)."""
    short = short_class_name(item_class)
    meta = catalog.items.get(short)
    if meta is None:
        return short, short.replace("Desc_", "").replace("_C", ""), "items/min", "items", "#94a3b8", 100
    is_fluid = bool(meta.get("is_fluid")) or meta.get("form") in ("RF_LIQUID", "RF_GAS")
    rate_unit: Literal["items/min", "m3/min"] = "m3/min" if is_fluid else "items/min"
    inv_unit: Literal["items", "m3"] = "m3" if is_fluid else "items"
    display = str(meta.get("display_name") or short)
    color = str(meta.get("color") or "#94a3b8")
    stack = int(meta.get("stack_size") or (50000 if is_fluid else 100))
    return short, display, rate_unit, inv_unit, color, stack


def _lookup_building_name(catalog: GameCatalog, short_class: str) -> str:
    meta = catalog.buildings.get(short_class)
    if meta and meta.get("display_name"):
        return str(meta["display_name"])
    return short_class.replace("Build_", "").replace("_C", "")


def _lookup_recipe(catalog: GameCatalog, recipe_class: str | None) -> dict[str, Any] | None:
    if not recipe_class:
        return None
    short = short_class_name(recipe_class)
    return catalog.recipes.get(short)


def _infer_extractor_item(
    b: FactoryBuildingData,
    pipe_net_fluid_by_actor: dict[str, str],
) -> str | None:
    if b.output_inventory:
        return b.output_inventory[0].item_short_class
    if b.actor_id in pipe_net_fluid_by_actor:
        return pipe_net_fluid_by_actor[b.actor_id]
    if b.short_class in _EXTRACTOR_DEFAULT_ITEM:
        return _EXTRACTOR_DEFAULT_ITEM[b.short_class]
    if b.extractable_resource:
        low = b.extractable_resource.lower()
        for token, desc in _RESOURCE_NAME_HINTS:
            if token in low:
                return desc
    return None


def _compute_efficiency_5m(b: FactoryBuildingData) -> float:
    if b.last_prod_dur > 0.0:
        eff = (b.last_prod_produce_dur / b.last_prod_dur) * 100.0
    elif b.current_prod_dur > 0.0:
        eff = (b.current_prod_produce_dur / b.current_prod_dur) * 100.0
    elif b.is_producing:
        eff = 100.0
    else:
        eff = 0.0
    return round(max(0.0, min(100.0, eff)), 2)


def _count_somersloops(b: FactoryBuildingData) -> int:
    total = 0
    for item in b.potential_inventory:
        if item.item_short_class == SOMERSLOOP_ITEM_CLASS:
            total += int(item.raw_num_items)
    return total


# ---------------------------------------------------------------------------
# Unpowered Machine Inference (inferred=True)
# ---------------------------------------------------------------------------


def _infer_unpowered_machines(
    world: SaveWorld,
    buildings: list[FactoryBuildingData],
    power_info_by_id: dict[str, PowerInfoData],
    power_info_by_outer: dict[str, PowerInfoData],
    power_circuits_arg: dict[str, Any] | None,
) -> set[str]:
    """Identify machines inferred to be unpowered due to circuit deficit or disconnection."""
    unpowered: set[str] = set()

    # 1. Honour explicit power_circuits payload from analysis/power.py if supplied
    if isinstance(power_circuits_arg, dict):
        direct_ids = power_circuits_arg.get("unpowered_machine_ids")
        if direct_ids:
            unpowered.update(str(x) for x in direct_ids)

        deficit_circuit_ids: set[int] = set()
        if "deficit_circuit_ids" in power_circuits_arg:
            deficit_circuit_ids.update(int(x) for x in power_circuits_arg["deficit_circuit_ids"])
        if "circuits" in power_circuits_arg and isinstance(power_circuits_arg["circuits"], (list, dict)):
            circuits_obj = power_circuits_arg["circuits"]
            entries = circuits_obj.values() if isinstance(circuits_obj, dict) else circuits_obj
            for entry in entries:
                if isinstance(entry, dict):
                    cid = entry.get("circuit_id")
                    if cid is not None and (
                        entry.get("deficit_inferred")
                        or (
                            float(entry.get("capacity_mw", 0.0)) <= 0.0
                            and float(entry.get("consumption_mw", 0.0)) > 0.0
                        )
                    ):
                        deficit_circuit_ids.add(int(cid))
        else:
            for k, v in power_circuits_arg.items():
                if isinstance(v, dict) and (
                    v.get("deficit_inferred")
                    or (float(v.get("capacity_mw", 0.0)) <= 0.0 and float(v.get("consumption_mw", 0.0)) > 0.0)
                ):
                    try:
                        deficit_circuit_ids.add(int(k))
                    except (TypeError, ValueError):
                        pass

        if deficit_circuit_ids:
            circuits_raw = extract_power_circuits(world)
            for c in circuits_raw:
                if c.circuit_id in deficit_circuit_ids:
                    for comp in c.components:
                        actor = comp.rsplit(".", 1)[0] if "." in comp else comp
                        unpowered.add(actor)

    # 2. Local fallback directly from SaveWorld FGPowerCircuit + FGPowerInfoComponent
    circuits_raw: list[PowerCircuitData] = extract_power_circuits(world)
    actor_to_circuit: dict[str, int] = {}
    circuit_capacity: dict[int, float] = defaultdict(float)
    circuit_consumption: dict[int, float] = defaultdict(float)
    circuit_actors: dict[int, set[str]] = defaultdict(set)

    for c in circuits_raw:
        for comp in c.components:
            actor = comp.rsplit(".", 1)[0] if "." in comp else comp
            actor_to_circuit[actor] = c.circuit_id
            circuit_actors[c.circuit_id].add(actor)
            pinfo = power_info_by_outer.get(actor)
            if pinfo is not None:
                circuit_capacity[c.circuit_id] += max(
                    pinfo.base_production, pinfo.dynamic_production_capacity
                )
                circuit_consumption[c.circuit_id] += pinfo.target_consumption

    deficit_cids: set[int] = set()
    for cid in circuit_actors:
        cap = circuit_capacity[cid]
        cons = circuit_consumption[cid]
        if (cap <= 0.0 and cons > 0.0) or (cap > 0.0 and cons > cap * 1.01):
            deficit_cids.add(cid)

    for b in buildings:
        if b.category not in ("production", "extractor"):
            continue
        if b.is_production_paused or b.is_producing:
            continue
        if b.category == "production" and not b.recipe_class:
            continue
        cid = actor_to_circuit.get(b.actor_id)
        if cid is None:
            # Disconnected from every power circuit while configured and not paused
            pinfo = (power_info_by_id.get(b.power_info) if b.power_info else None) or power_info_by_outer.get(b.actor_id)
            if pinfo is None or pinfo.target_consumption <= 0.0:
                unpowered.add(b.actor_id)
        elif cid in deficit_cids or circuit_capacity.get(cid, 0.0) <= 0.0:
            unpowered.add(b.actor_id)

    return unpowered


# ---------------------------------------------------------------------------
# Directed Logistics Graph & Recipe Output Tracing
# ---------------------------------------------------------------------------


def _port_role(comp_id: str) -> tuple[Literal["in", "out", "any"], str]:
    """Classify a factory/pipe connection component suffix as input, output, or bidirectional."""
    suffix = comp_id.rsplit(".", 1)[-1]
    low = suffix.lower()
    if suffix == "ConveyorAny0":
        return "in", suffix
    if suffix == "ConveyorAny1":
        return "out", suffix
    if low.startswith("output") or low.startswith("pipeoutput"):
        return "out", suffix
    if low.startswith("input") or low.startswith("pipeinput"):
        return "in", suffix
    return "any", suffix


def _trace_belt_and_pipe_items(
    extracted: ExtractedWorldCache,
    catalog: GameCatalog,
) -> tuple[
    dict[str, str],
    dict[str, list[tuple[str, str]]],
    dict[str, list[tuple[str, str]]],
    dict[str, str],
]:
    """Trace solid and fluid items through belts, lifts, pipes, smart splitters, and platforms.

    Returns:
        belt_item_map: actor_id (belt/lift/pipe) -> item_short_class
        directed_out: actor_id -> list of (target_actor_id, source_port_suffix)
        directed_in: actor_id -> list of (source_actor_id, target_port_suffix)
        pipe_net_fluid_by_actor: actor_id -> fluid_short_class
    """
    bldg_by_id = extracted.buildings_by_id
    plat_by_id = extracted.platforms_by_id
    fc_by_id = {c.component_id: c for c in extracted.factory_connections}
    pc_by_id = {c.component_id: c for c in extracted.pipe_connections}

    # 1. Pipe network fluid descriptors directly from FGPipeNetwork
    net_id_to_fluid: dict[int, str] = {}
    for pn in extracted.pipe_networks:
        if pn.fluid_descriptor:
            net_id_to_fluid[pn.pipe_network_id] = short_class_name(pn.fluid_descriptor)

    pipe_net_fluid_by_actor: dict[str, str] = {}
    pipe_adj: dict[str, set[str]] = defaultdict(set)
    for pc in extracted.pipe_connections:
        if pc.pipe_network_id is not None and pc.pipe_network_id in net_id_to_fluid:
            pipe_net_fluid_by_actor[pc.outer_path] = net_id_to_fluid[pc.pipe_network_id]
        if pc.connected_component:
            other = pc_by_id.get(pc.connected_component)
            if other and pc.outer_path and other.outer_path and pc.outer_path != other.outer_path:
                pipe_adj[pc.outer_path].add(other.outer_path)
                pipe_adj[other.outer_path].add(pc.outer_path)

    # 2. Directed factory (conveyor) graph
    directed_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    directed_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
    seen_dir_edges: set[tuple[str, str, str]] = set()

    for fc in extracted.factory_connections:
        if not fc.connected_component:
            continue
        other = fc_by_id.get(fc.connected_component)
        if other is None:
            continue
        u, v = fc.outer_path, other.outer_path
        if not u or not v or u == v:
            continue
        role_u, suf_u = _port_role(fc.component_id)
        role_v, suf_v = _port_role(other.component_id)
        if role_u == "out" and role_v in ("in", "any"):
            key = (u, v, suf_u)
            if key not in seen_dir_edges:
                seen_dir_edges.add(key)
                directed_out[u].append((v, suf_u))
                directed_in[v].append((u, suf_v))
        elif role_v == "out" and role_u in ("in", "any"):
            key = (v, u, suf_v)
            if key not in seen_dir_edges:
                seen_dir_edges.add(key)
                directed_out[v].append((u, suf_v))
                directed_in[u].append((v, suf_u))

    # 3. Seed items from production recipes, extractors, platforms, and storage
    actor_item: dict[str, str] = {}
    queue: deque[tuple[str, str]] = deque()

    def seed_outgoing(src_actor: str, item_short: str, *, only_fluid: bool = False, only_solid: bool = False) -> None:
        if not item_short:
            return
        if only_fluid:
            for nb in pipe_adj.get(src_actor, ()):
                if nb not in pipe_net_fluid_by_actor:
                    pipe_net_fluid_by_actor[nb] = item_short
            return
        for dst, _port in directed_out.get(src_actor, ()):
            if dst not in actor_item:
                actor_item[dst] = item_short
                queue.append((dst, item_short))

    for b in extracted.buildings:
        if b.category == "production":
            recipe = _lookup_recipe(catalog, b.recipe_class)
            solid_prods: list[str] = []
            fluid_prods: list[str] = []
            if recipe:
                for prod in recipe.get("products", []):
                    ic = short_class_name(str(prod.get("item_class", "")))
                    if not ic:
                        continue
                    if prod.get("unit") == "m3":
                        fluid_prods.append(ic)
                    else:
                        solid_prods.append(ic)
            # Fall back to output inventory if recipe has no catalog match
            if not solid_prods and not fluid_prods and b.output_inventory:
                for inv in b.output_inventory:
                    if inv.is_fluid:
                        fluid_prods.append(inv.item_short_class)
                    else:
                        solid_prods.append(inv.item_short_class)
            if solid_prods:
                seed_outgoing(b.actor_id, solid_prods[0], only_solid=True)
            if fluid_prods:
                seed_outgoing(b.actor_id, fluid_prods[0], only_fluid=True)
        elif b.category == "extractor":
            ext_item = _infer_extractor_item(b, pipe_net_fluid_by_actor)
            if ext_item:
                is_fl = catalog.items.get(ext_item, {}).get("is_fluid", False)
                if is_fl:
                    seed_outgoing(b.actor_id, ext_item, only_fluid=True)
                else:
                    seed_outgoing(b.actor_id, ext_item, only_solid=True)
        elif b.category == "storage" and b.output_inventory:
            dominant = max(b.output_inventory, key=lambda x: x.quantity).item_short_class
            seed_outgoing(b.actor_id, dominant, only_solid=True)

    # Seed from train platforms (inventory dominant item)
    for plat in extracted.platforms:
        if plat.inventory:
            dominant = max(plat.inventory, key=lambda x: x.quantity)
            if dominant.is_fluid:
                seed_outgoing(plat.actor_id, dominant.item_short_class, only_fluid=True)
            else:
                seed_outgoing(plat.actor_id, dominant.item_short_class, only_solid=True)

    # 4. Forward BFS propagation respecting Smart / Programmable Splitter rules
    visited_prop: set[tuple[str, str]] = set()
    while queue:
        node, item = queue.popleft()
        if (node, item) in visited_prop:
            continue
        visited_prop.add((node, item))

        b = bldg_by_id.get(node)
        # Do not propagate past production/sink/generator/platform endpoints
        if b is not None and b.category in ("production", "sink", "generator", "extractor"):
            continue
        if node in plat_by_id:
            continue

        if b is not None and b.category == "splitter" and b.sort_rules:
            # Map OutputIndex 0->Output1, 1->Output2, 2->Output3
            port_rules: dict[str, list[str]] = defaultdict(list)
            explicit_items: set[str] = set()
            for rule in b.sort_rules:
                port_name = f"Output{rule.output_index + 1}"
                r_short = short_class_name(rule.item_class)
                if r_short:
                    port_rules[port_name].append(r_short)
                    if r_short not in _SPLITTER_SPECIAL_SHORT:
                        explicit_items.add(r_short)

            for dst, port_suf in directed_out.get(node, ()):
                rules_for_port = port_rules.get(port_suf, [])
                routed_item: str | None = None
                if not rules_for_port:
                    routed_item = item
                else:
                    specific = [r for r in rules_for_port if r not in _SPLITTER_SPECIAL_SHORT]
                    if specific:
                        routed_item = specific[0]
                    elif any(r in _SPLITTER_WILDCARD_SHORT or r in _SPLITTER_OVERFLOW_SHORT for r in rules_for_port):
                        routed_item = item
                    elif any(r in _SPLITTER_ANY_UNDEFINED_SHORT for r in rules_for_port):
                        if item not in explicit_items:
                            routed_item = item
                    elif all(r in _SPLITTER_NONE_SHORT for r in rules_for_port):
                        routed_item = None

                if routed_item and dst not in actor_item:
                    actor_item[dst] = routed_item
                    queue.append((dst, routed_item))
        else:
            # Regular belt, lift, splitter, merger, storage, or snap passthrough
            for dst, _port_suf in directed_out.get(node, ()):
                if dst not in actor_item:
                    actor_item[dst] = item
                    queue.append((dst, item))

    # 5. Propagate fluid items across pipe adjacency for any untagged pipe segments
    pipe_q: deque[tuple[str, str]] = deque(pipe_net_fluid_by_actor.items())
    while pipe_q:
        node, fluid = pipe_q.popleft()
        b = bldg_by_id.get(node)
        if b is not None and b.category in ("production", "generator"):
            continue
        for nb in pipe_adj.get(node, ()):
            if nb not in pipe_net_fluid_by_actor:
                pipe_net_fluid_by_actor[nb] = fluid
                pipe_q.append((nb, fluid))

    # 6. Backward fill-in for untagged solid belts feeding single-solid-input consumers
    back_q: deque[tuple[str, str]] = deque()
    for b in extracted.buildings:
        if b.category == "production" and b.recipe_class:
            recipe = _lookup_recipe(catalog, b.recipe_class)
            if recipe:
                solid_ings = [
                    short_class_name(str(ing.get("item_class", "")))
                    for ing in recipe.get("ingredients", [])
                    if ing.get("unit") != "m3" and ing.get("item_class")
                ]
                if len(solid_ings) == 1:
                    for src, _ in directed_in.get(b.actor_id, ()):
                        if src not in actor_item:
                            actor_item[src] = solid_ings[0]
                            back_q.append((src, solid_ings[0]))
        elif b.category == "generator" and b.current_fuel_class:
            fuel = short_class_name(b.current_fuel_class)
            if fuel and not catalog.items.get(fuel, {}).get("is_fluid", False):
                for src, _ in directed_in.get(b.actor_id, ()):
                    if src not in actor_item:
                        actor_item[src] = fuel
                        back_q.append((src, fuel))

    # Also backward seed from platforms with inventory on their Input ports
    for plat in extracted.platforms:
        if plat.inventory:
            dominant = max(plat.inventory, key=lambda x: x.quantity)
            if not dominant.is_fluid:
                for src, _ in directed_in.get(plat.actor_id, ()):
                    if src not in actor_item:
                        actor_item[src] = dominant.item_short_class
                        back_q.append((src, dominant.item_short_class))

    visited_back: set[str] = set()
    while back_q:
        node, item = back_q.popleft()
        if node in visited_back:
            continue
        visited_back.add(node)
        b = bldg_by_id.get(node)
        if b is not None and b.category in ("production", "extractor", "generator", "sink"):
            continue
        if node in plat_by_id:
            continue
        for src, _ in directed_in.get(node, ()):
            if src not in actor_item:
                actor_item[src] = item
                back_q.append((src, item))

    # Collect final belt_item_map for belts, lifts, and pipes
    belt_item_map: dict[str, str] = {}
    for belt_id in extracted.belts_by_id:
        if belt_id in actor_item:
            belt_item_map[belt_id] = actor_item[belt_id]
    for lift_id in extracted.lifts_by_id:
        if lift_id in actor_item:
            belt_item_map[lift_id] = actor_item[lift_id]
    for pipe_id in extracted.pipes_by_id:
        if pipe_id in pipe_net_fluid_by_actor:
            belt_item_map[pipe_id] = pipe_net_fluid_by_actor[pipe_id]

    return belt_item_map, directed_out, directed_in, pipe_net_fluid_by_actor


# ---------------------------------------------------------------------------
# Graph-Cut Hybrid Clustering + Community Splitting
# ---------------------------------------------------------------------------


def _find_long_conduit_actors(
    extracted: ExtractedWorldCache,
    full_adj: dict[str, set[str]],
    threshold_m: float,
) -> set[str]:
    """Return belt/lift/pipe actor IDs that exceed threshold_m individually or as a pure chain."""
    conduit_len: dict[str, float] = {}
    for b in extracted.belts:
        conduit_len[b.actor_id] = _spline_length_m(b.spline_data)
    for l in extracted.lifts:
        conduit_len[l.actor_id] = _lift_length_m(l)
    for p in extracted.pipes:
        conduit_len[p.actor_id] = _spline_length_m(p.spline_data)

    cut_actors: set[str] = {aid for aid, length in conduit_len.items() if length > threshold_m}

    # Sum contiguous pure-conduit chains (belts/lifts/pipes connected end-to-end with no machines)
    visited: set[str] = set()
    for cid in conduit_len:
        if cid in visited:
            continue
        stack = [cid]
        chain: list[str] = []
        while stack:
            curr = stack.pop()
            if curr in visited:
                continue
            visited.add(curr)
            chain.append(curr)
            for nb in full_adj.get(curr, ()):
                if nb in conduit_len and nb not in visited:
                    stack.append(nb)
        if sum(conduit_len[x] for x in chain) > threshold_m:
            cut_actors.update(chain)

    return cut_actors


def _spatial_community_split(
    comp_nodes: list[str],
    adj: dict[str, set[str]],
    bldg_by_id: dict[str, FactoryBuildingData],
    *,
    max_span_m: float = 280.0,
    min_machines_to_split: int = 80,
) -> list[list[str]]:
    """Split oversized, spatially-spread components via spatial-bridge cutting / modularity.

    Keeps compact single-site factories (even 150-machine fuel/rubber plants within
    ~200m) intact while separating accidentally bridged factories > 280m apart.
    """
    core_bldgs = [
        bldg_by_id[n]
        for n in comp_nodes
        if n in bldg_by_id and bldg_by_id[n].category in ("production", "generator")
    ]
    if len(core_bldgs) < min_machines_to_split:
        return [comp_nodes]

    xs = [b.pos_cm[0] / 100.0 for b in core_bldgs]
    ys = [b.pos_cm[1] / 100.0 for b in core_bldgs]
    span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
    if span <= max_span_m:
        return [comp_nodes]

    # Build node positions for actors in this component
    comp_set = set(comp_nodes)
    node_pos: dict[str, tuple[float, float]] = {}
    for n in comp_nodes:
        b = bldg_by_id.get(n)
        if b is not None:
            node_pos[n] = (b.pos_cm[0] / 100.0, b.pos_cm[1] / 100.0)

    # Spatial connected clustering of core machines at 90m radius to discover spatial communities
    core_ids = [b.actor_id for b in core_bldgs]
    cell_size = 90.0
    grid: dict[tuple[int, int], list[str]] = defaultdict(list)
    for cid in core_ids:
        px, py = node_pos[cid]
        grid[(int(math.floor(px / cell_size)), int(math.floor(py / cell_size)))].append(cid)

    sub_label: dict[str, int] = {}
    next_lbl = 0
    for cid in core_ids:
        if cid in sub_label:
            continue
        q = deque([cid])
        sub_label[cid] = next_lbl
        while q:
            cur = q.popleft()
            cx, cy = node_pos[cur]
            gx, gy = int(math.floor(cx / cell_size)), int(math.floor(cy / cell_size))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for nb in grid.get((gx + dx, gy + dy), ()):
                        if nb not in sub_label:
                            nx, ny = node_pos[nb]
                            if math.hypot(nx - cx, ny - cy) <= cell_size:
                                sub_label[nb] = next_lbl
                                q.append(nb)
        next_lbl += 1

    if next_lbl <= 1:
        return [comp_nodes]

    # Multi-source BFS over component graph to assign non-core logistics to nearest labeled community
    q_assign: deque[str] = deque(sub_label.keys())
    while q_assign:
        cur = q_assign.popleft()
        lbl = sub_label[cur]
        for nb in adj.get(cur, ()):
            if nb in comp_set and nb not in sub_label:
                sub_label[nb] = lbl
                q_assign.append(nb)

    groups: dict[int, list[str]] = defaultdict(list)
    for n in comp_nodes:
        groups[sub_label.get(n, 0)].append(n)

    # Filter out tiny orphan shards by folding shards with < 3 core machines into nearest group
    valid_groups: list[list[str]] = []
    for grp in groups.values():
        core_count = sum(
            1
            for n in grp
            if n in bldg_by_id and bldg_by_id[n].category in ("production", "generator")
        )
        if core_count > 0:
            valid_groups.append(grp)
    return valid_groups if len(valid_groups) > 1 else [comp_nodes]


def _cluster_factories(
    extracted: ExtractedWorldCache,
    belt_cut_threshold_m: float,
) -> tuple[list[set[str]], dict[str, set[str]], dict[str, set[str]]]:
    """Perform graph-cut hybrid clustering and return clusters + full adjacency + cut adjacency."""
    bldg_by_id = extracted.buildings_by_id
    plat_ids = set(extracted.platforms_by_id.keys())
    station_ids = set(extracted.stations_by_id.keys())
    storage_ids = {
        b.actor_id for b in extracted.buildings if b.category in ("storage", "fluid_buffer")
    }
    extractor_ids = {b.actor_id for b in extracted.buildings if b.category == "extractor"}

    fc_by_id = {c.component_id: c for c in extracted.factory_connections}
    pc_by_id = {c.component_id: c for c in extracted.pipe_connections}

    # Build full uncut undirected adjacency (used for chain length detection & station tracing)
    full_adj: dict[str, set[str]] = defaultdict(set)
    for fc in extracted.factory_connections:
        if not fc.connected_component:
            continue
        other = fc_by_id.get(fc.connected_component)
        if other and fc.outer_path and other.outer_path and fc.outer_path != other.outer_path:
            full_adj[fc.outer_path].add(other.outer_path)
            full_adj[other.outer_path].add(fc.outer_path)
    for pc in extracted.pipe_connections:
        if not pc.connected_component:
            continue
        other = pc_by_id.get(pc.connected_component)
        if other and pc.outer_path and other.outer_path and pc.outer_path != other.outer_path:
            full_adj[pc.outer_path].add(other.outer_path)
            full_adj[other.outer_path].add(pc.outer_path)

    # Identify cut sets:
    # 1. Train platforms & stations
    # 2. Storage containers & fluid buffers
    # 3. Extractor-rooted pipe networks
    # 4. Belts / pipes / contiguous pure-conduit chains longer than threshold
    ext_pipe_nets: set[int] = set()
    for pc in extracted.pipe_connections:
        if pc.outer_path in extractor_ids and pc.pipe_network_id is not None:
            ext_pipe_nets.add(pc.pipe_network_id)

    long_conduits = _find_long_conduit_actors(extracted, full_adj, belt_cut_threshold_m)
    cut_nodes = plat_ids | station_ids | storage_ids | long_conduits

    # Build cut adjacency
    cut_adj: dict[str, set[str]] = defaultdict(set)
    for fc in extracted.factory_connections:
        if not fc.connected_component:
            continue
        other = fc_by_id.get(fc.connected_component)
        if not other:
            continue
        u, v = fc.outer_path, other.outer_path
        if not u or not v or u == v:
            continue
        if u in cut_nodes or v in cut_nodes:
            continue
        cut_adj[u].add(v)
        cut_adj[v].add(u)

    for pc in extracted.pipe_connections:
        if not pc.connected_component:
            continue
        if pc.pipe_network_id is not None and pc.pipe_network_id in ext_pipe_nets:
            continue
        other = pc_by_id.get(pc.connected_component)
        if not other:
            continue
        if other.pipe_network_id is not None and other.pipe_network_id in ext_pipe_nets:
            continue
        u, v = pc.outer_path, other.outer_path
        if not u or not v or u == v:
            continue
        if u in cut_nodes or v in cut_nodes:
            continue
        cut_adj[u].add(v)
        cut_adj[v].add(u)

    # Connected components seeded from production & generator buildings
    core_ids = [
        b.actor_id for b in extracted.buildings if b.category in ("production", "generator")
    ]
    visited: set[str] = set()
    raw_clusters: list[set[str]] = []

    for cid in core_ids:
        if cid in visited:
            continue
        stack = [cid]
        comp: list[str] = []
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            comp.append(cur)
            for nb in cut_adj.get(cur, ()):
                if nb not in visited:
                    stack.append(nb)

        # Apply community / spatial split guard against mega-cluster over-merge
        for sub in _spatial_community_split(comp, cut_adj, bldg_by_id):
            raw_clusters.append(set(sub))

    # Re-attach peripheral storage, fluid buffers, sinks, and local belts/lifts/pipes
    # that connect solely (or predominantly) to a single cluster without merging clusters.
    actor_to_cluster_idx: dict[str, int] = {}
    for idx, members in enumerate(raw_clusters):
        for m in members:
            actor_to_cluster_idx[m] = idx

    # Re-attach storage / fluid_buffer / sink / extractor within 2 hops of a single cluster
    peripheral_candidates = [
        b.actor_id
        for b in extracted.buildings
        if b.actor_id not in actor_to_cluster_idx
        and b.category in ("storage", "fluid_buffer", "sink", "extractor")
    ]
    for cand in peripheral_candidates:
        # Walk up to 6 hops through non-cut-length conduits (stopping at platforms or other buildings)
        touched_clusters: Counter[int] = Counter()
        q: deque[tuple[str, int]] = deque([(cand, 0)])
        seen: set[str] = {cand}
        while q:
            cur, depth = q.popleft()
            if depth >= 6:
                continue
            for nb in full_adj.get(cur, ()):
                if nb in seen or nb in plat_ids or nb in long_conduits:
                    continue
                seen.add(nb)
                if nb in actor_to_cluster_idx:
                    touched_clusters[actor_to_cluster_idx[nb]] += 1
                elif nb in extracted.belts_by_id or nb in extracted.lifts_by_id or nb in extracted.pipes_by_id:
                    q.append((nb, depth + 1))
        if len(touched_clusters) == 1:
            target_idx = next(iter(touched_clusters))
            raw_clusters[target_idx].add(cand)
            actor_to_cluster_idx[cand] = target_idx

    # Include non-long conduits adjacent to a cluster so 3D layout renders all factory belts/lifts/pipes
    conduit_ids = (
        set(extracted.belts_by_id.keys())
        | set(extracted.lifts_by_id.keys())
        | set(extracted.pipes_by_id.keys())
    )
    for cid in conduit_ids:
        if cid in actor_to_cluster_idx or cid in long_conduits:
            continue
        adj_clusters = {
            actor_to_cluster_idx[nb]
            for nb in full_adj.get(cid, ())
            if nb in actor_to_cluster_idx
        }
        if len(adj_clusters) == 1:
            target_idx = next(iter(adj_clusters))
            raw_clusters[target_idx].add(cid)
            actor_to_cluster_idx[cid] = target_idx

    return raw_clusters, full_adj, cut_adj


# ---------------------------------------------------------------------------
# Machine Health, Power, and Factory Rollup
# ---------------------------------------------------------------------------


def _build_machine_detail(
    b: FactoryBuildingData,
    catalog: GameCatalog,
    power_info_by_id: dict[str, PowerInfoData],
    power_info_by_outer: dict[str, PowerInfoData],
    unpowered_ids: set[str],
) -> MachineDetail:
    recipe = _lookup_recipe(catalog, b.recipe_class)
    recipe_short = short_class_name(b.recipe_class) if b.recipe_class else None
    recipe_name = str(recipe.get("display_name")) if recipe else recipe_short
    building_name = _lookup_building_name(catalog, b.short_class)

    clock_ratio = max(0.0, float(b.current_potential))
    clock_pct = round(clock_ratio * 100.0, 2)
    somersloop_count = _count_somersloops(b)
    boost = max(1.0, float(b.current_production_boost))
    boost_pct = round(boost * 100.0, 2)
    eff_5m = _compute_efficiency_5m(b)

    # Power consumption: prefer saved mTargetConsumption, fallback to catalog formula
    pinfo = (
        power_info_by_id.get(b.power_info) if b.power_info else None
    ) or power_info_by_outer.get(b.actor_id)
    power_source: Literal["saved_target", "formula_inferred"] = "saved_target"
    if pinfo is not None and pinfo.target_consumption > 0.0:
        power_mw = round(pinfo.target_consumption, 3)
    elif b.category == "generator":
        power_mw = 0.0
    elif b.is_production_paused or (b.category == "production" and not b.recipe_class):
        power_mw = 0.0
    else:
        power_source = "formula_inferred"
        try:
            power_mw = round(
                catalog.compute_machine_power_mw(
                    b.short_class,
                    clock_ratio=clock_ratio,
                    somersloop_count=somersloop_count,
                    recipe_key_or_display=recipe_short if recipe else None,
                    production_boost=boost,
                ),
                3,
            )
        except Exception:
            power_mw = 0.0

    # Format inventories with fill_pct
    bldg_meta = catalog.buildings.get(b.short_class, {})
    fluid_mult = float(bldg_meta.get("fluid_stack_size_multiplier", 1) or 1)

    def _convert_inv(items: list[InventoryItemData]) -> tuple[list[InventoryEntry], float]:
        entries: list[InventoryEntry] = []
        max_fill = 0.0
        for inv in items:
            short, display, _runit, inv_unit, _col, stack_size = _lookup_item_meta(
                catalog, inv.item_short_class
            )
            if inv.is_fluid:
                cap = (stack_size / 1000.0) * fluid_mult
            else:
                cap = float(stack_size)
            fill = round(min(100.0, (inv.quantity / cap) * 100.0), 1) if cap > 0 else 0.0
            if fill > max_fill:
                max_fill = fill
            entries.append(
                InventoryEntry(
                    item_class=short,
                    display_name=display,
                    quantity=round(inv.quantity, 3),
                    unit=inv_unit,
                    fill_pct=fill,
                )
            )
        return entries, max_fill

    in_entries, _ = _convert_inv(b.input_inventory)
    out_entries, max_out_fill = _convert_inv(b.output_inventory)

    # Classify per-machine health
    inferred_flags: list[str] = []
    status: MachineHealthStatus

    if b.category == "production" and not b.recipe_class:
        status = "no_recipe"
    elif b.is_production_paused:
        status = "standby"
    elif b.actor_id in unpowered_ids:
        status = "unpowered"
        inferred_flags.append("unpowered_inferred")
    elif b.category == "generator":
        if b.is_producing or b.has_fuel_cached or b.current_fuel_amount > 0.0 or (pinfo and pinfo.base_production > 0):
            status = "healthy"
        else:
            status = "starving"
    elif b.is_producing and eff_5m >= 95.0:
        status = "healthy"
    elif max_out_fill >= 90.0:
        status = "back_pressured"
    else:
        # Check if missing an input batch for the active recipe
        is_starving = False
        if recipe:
            avail_by_item: dict[str, float] = defaultdict(float)
            for inv in b.input_inventory:
                avail_by_item[inv.item_short_class] += inv.quantity
            for ing in recipe.get("ingredients", []):
                ic = short_class_name(str(ing.get("item_class", "")))
                needed = float(ing.get("amount", 0.0))
                if ic and needed > 0.0 and avail_by_item.get(ic, 0.0) + 1e-6 < needed:
                    is_starving = True
                    break
        if is_starving:
            status = "starving"
        elif b.is_producing:
            status = "degraded"
        else:
            status = "degraded"

    px, py, pz = unreal_cm_to_m(b.pos_cm)
    return MachineDetail(
        actor_id=b.actor_id,
        building_class=b.short_class,
        building_name=building_name,
        recipe_class=recipe_short,
        recipe_name=recipe_name,
        pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
        clock_pct=clock_pct,
        somersloop_count=somersloop_count,
        production_boost_pct=boost_pct,
        power_mw=power_mw,
        power_source=power_source,
        is_producing=b.is_producing,
        is_paused=b.is_production_paused,
        efficiency_5m=eff_5m,
        health_status=status,
        inferred_flags=inferred_flags,
        input_inventory=in_entries,
        output_inventory=out_entries,
    )


def _rollup_factory_health(
    machines: list[MachineDetail],
) -> tuple[FactoryHealthStatus, list[str], float, int]:
    if not machines:
        return "idle", [], 0.0, 0

    status_counts = Counter(m.health_status for m in machines)
    active_count = sum(1 for m in machines if m.is_producing)
    eff_machines = [
        m for m in machines if m.health_status not in ("standby", "no_recipe")
    ]
    avg_eff = (
        round(sum(m.efficiency_5m for m in eff_machines) / len(eff_machines), 2)
        if eff_machines
        else 0.0
    )

    inferred_flags: list[str] = []
    if status_counts["unpowered"] > 0:
        inferred_flags.append("unpowered_inferred")

    n = len(machines)
    if status_counts["unpowered"] >= max(1, (n + 1) // 2):
        health: FactoryHealthStatus = "unpowered"
    elif status_counts["standby"] + status_counts["no_recipe"] == n or (
        active_count == 0 and avg_eff < 1.0 and status_counts["starving"] == 0 and status_counts["back_pressured"] == 0
    ):
        health = "idle"
    elif avg_eff >= 95.0 and status_counts["starving"] == 0 and status_counts["unpowered"] == 0:
        health = "healthy"
    elif avg_eff < 50.0 or (status_counts["starving"] + status_counts["unpowered"]) > n * 0.5:
        health = "critical"
    elif avg_eff < 80.0 or status_counts["starving"] > 0 or status_counts["back_pressured"] > 0:
        health = "warning"
    else:
        health = "degraded"

    return health, inferred_flags, avg_eff, active_count


# ---------------------------------------------------------------------------
# Public Entry Point
# ---------------------------------------------------------------------------


def analyze_factories(
    world: SaveWorld,
    catalog: GameCatalog,
    overrides: dict[str, dict[str, Any]] | None = None,
    *,
    hide_legacy: bool = False,
    power_circuits: dict[str, Any] | None = None,
    belt_cut_threshold_m: float = 120.0,
) -> FactoryAnalysisResult:
    """Cluster microfactories, trace belt/pipe items, and compute net flows & health."""
    overrides_map = overrides or {}

    # 1. Extract domain entities once
    buildings = extract_factory_buildings(world, include_inventories=True)
    belts = extract_belts(world)
    lifts = extract_lifts(world)
    pipes = extract_pipes(world)
    pipe_networks = extract_pipe_networks(world)
    fconns = extract_factory_connections(world)
    pconns = extract_pipe_connections(world)
    platforms = extract_train_platforms(world, include_inventories=True)
    stations = extract_train_stations(world, platforms=platforms)
    trains = extract_trains(world, include_inventories=False)
    power_infos = extract_power_info(world)

    extracted = ExtractedWorldCache(
        buildings=buildings,
        buildings_by_id={b.actor_id: b for b in buildings},
        belts=belts,
        belts_by_id={b.actor_id: b for b in belts},
        lifts=lifts,
        lifts_by_id={l.actor_id: l for l in lifts},
        pipes=pipes,
        pipes_by_id={p.actor_id: p for p in pipes},
        pipe_networks=pipe_networks,
        factory_connections=fconns,
        pipe_connections=pconns,
        platforms=platforms,
        platforms_by_id={p.actor_id: p for p in platforms},
        stations=stations,
        stations_by_id={s.actor_id: s for s in stations},
        trains=trains,
        power_info_by_id={pi.component_id: pi for pi in power_infos},
        power_info_by_outer={pi.outer_path: pi for pi in power_infos if pi.outer_path},
    )

    # 2. Infer unpowered machines
    unpowered_ids = _infer_unpowered_machines(
        world,
        buildings,
        extracted.power_info_by_id,
        extracted.power_info_by_outer,
        power_circuits,
    )

    # 3. Trace recipe outputs & fluid networks across belts/lifts/pipes
    belt_item_map, directed_out, directed_in, pipe_net_fluid_by_actor = _trace_belt_and_pipe_items(
        extracted, catalog
    )

    # 4. Graph-cut hybrid clustering
    raw_clusters, full_adj, _cut_adj = _cluster_factories(extracted, belt_cut_threshold_m)

    # Map platform -> owning station
    platform_to_station: dict[str, TrainStationData] = {}
    for st in stations:
        for plat_id in st.platform_chain:
            platform_to_station[plat_id] = st

    # Map station identifier -> visiting train names (for legacy detection)
    station_visiting_trains: dict[str, list[str]] = defaultdict(list)
    for tr in trains:
        if tr.timetable:
            for stop in tr.timetable.stops:
                if stop.station_identifier_path:
                    station_visiting_trains[stop.station_identifier_path].append(tr.name)

    # Build preliminary cluster actor membership lookup
    actor_to_cluster: dict[str, int] = {}
    for idx, members in enumerate(raw_clusters):
        for aid in members:
            actor_to_cluster[aid] = idx

    # 5. Attach train stations to clusters (platform belt/pipe reachability + spatial fallback)
    cluster_stations: dict[int, list[TrainStationData]] = defaultdict(list)
    station_cluster_votes: dict[str, Counter[int]] = defaultdict(Counter)

    for plat in platforms:
        st = platform_to_station.get(plat.actor_id)
        if st is None:
            continue
        # BFS outward from platform through belts/pipes/storage up to 25 hops to find served cluster(s)
        q: deque[tuple[str, int]] = deque([(plat.actor_id, 0)])
        seen: set[str] = {plat.actor_id}
        found_clusters: set[int] = set()
        while q:
            cur, depth = q.popleft()
            if depth >= 25:
                continue
            for nb in full_adj.get(cur, ()):
                if nb in seen:
                    continue
                seen.add(nb)
                if nb in actor_to_cluster:
                    found_clusters.add(actor_to_cluster[nb])
                elif nb not in extracted.platforms_by_id and nb not in extracted.stations_by_id:
                    q.append((nb, depth + 1))
        for cidx in found_clusters:
            station_cluster_votes[st.actor_id][cidx] += 1
            if st not in cluster_stations[cidx]:
                cluster_stations[cidx].append(st)

    # Compute cluster centroids for spatial fallback & stable IDs
    cluster_centroids: dict[int, tuple[float, float, float]] = {}
    for idx, members in enumerate(raw_clusters):
        core_pts = [
            unreal_cm_to_m(extracted.buildings_by_id[m].pos_cm)
            for m in members
            if m in extracted.buildings_by_id
            and extracted.buildings_by_id[m].category in ("production", "generator")
        ]
        if core_pts:
            cluster_centroids[idx] = (
                sum(p[0] for p in core_pts) / len(core_pts),
                sum(p[1] for p in core_pts) / len(core_pts),
                sum(p[2] for p in core_pts) / len(core_pts),
            )
        else:
            cluster_centroids[idx] = (0.0, 0.0, 0.0)

    # Spatial fallback for stations with no direct belt/pipe match (within 150m)
    for st in stations:
        if st.actor_id in station_cluster_votes:
            continue
        sx, sy, _sz = unreal_cm_to_m(st.pos_cm)
        best_idx: int | None = None
        best_dist = 150.0
        for idx, (cx, cy, _cz) in cluster_centroids.items():
            d = math.hypot(sx - cx, sy - cy)
            if d < best_dist:
                best_dist = d
                best_idx = idx
        if best_idx is not None:
            station_cluster_votes[st.actor_id][best_idx] += 1
            if st not in cluster_stations[best_idx]:
                cluster_stations[best_idx].append(st)

    # 6. Assign deterministic factory_id & auto-names before applying merge/manual overrides
    def _primary_output_name(members: set[str]) -> str:
        prod_rates: Counter[str] = Counter()
        cons_rates: Counter[str] = Counter()
        gen_count = 0
        prod_count = 0
        for aid in members:
            b = extracted.buildings_by_id.get(aid)
            if b is None:
                continue
            if b.category == "generator":
                gen_count += 1
            elif b.category == "production":
                prod_count += 1
                rec = _lookup_recipe(catalog, b.recipe_class)
                if rec:
                    mult = max(0.01, b.current_potential * max(1.0, b.current_production_boost))
                    for p in rec.get("products", []):
                        prod_rates[short_class_name(str(p.get("item_class", "")))] += float(p.get("per_min", 0.0)) * mult
                    for i in rec.get("ingredients", []):
                        cons_rates[short_class_name(str(i.get("item_class", "")))] += float(i.get("per_min", 0.0)) * max(0.01, b.current_potential)
        if gen_count > prod_count and prod_count == 0:
            return "Power Plant"
        net_outs = [(item, rate - cons_rates.get(item, 0.0)) for item, rate in prod_rates.items()]
        net_outs = [(item, r) for item, r in net_outs if r > 0.01]
        if net_outs:
            # Prefer non-fluid, higher-tier (higher sink points) primary product
            def _rank(pair: tuple[str, float]) -> tuple[int, int, float]:
                item, rate = pair
                meta = catalog.items.get(item, {})
                is_solid = 0 if meta.get("is_fluid") else 1
                pts = int(meta.get("sink_points", 0) or 0)
                return (is_solid, pts, rate)

            best_item = max(net_outs, key=_rank)[0]
            _, disp, _, _, _, _ = _lookup_item_meta(catalog, best_item)
            return f"{disp} Factory"
        if gen_count > 0:
            return "Power & Refining Complex"
        return "Microfactory"

    def _auto_name_cluster(idx: int, members: set[str]) -> str:
        sts = cluster_stations.get(idx, [])
        if sts:
            # Prefer export stations (starting with <- or containing Export) or closest station
            cx, cy, _ = cluster_centroids[idx]

            def _st_rank(s: TrainStationData) -> tuple[int, float]:
                nm = s.name.strip()
                low = nm.lower()
                is_input = 1 if (nm.startswith("->") or "import" in low or "input" in low) else 0
                is_export = 0 if (nm.startswith("<-") or "export" in low or "<-" in nm) else (1 if ("factory" in low or "works" in low) else 2)
                sx, sy, _ = unreal_cm_to_m(s.pos_cm)
                return (is_input * 4 + is_export, math.hypot(sx - cx, sy - cy))

            best_st = min(sts, key=_st_rank)
            cleaned = _clean_station_name(best_st.name)
            if cleaned:
                return cleaned
        return _primary_output_name(members)

    used_keys: set[str] = set()
    cluster_key: dict[int, str] = {}
    cluster_auto_name: dict[int, str] = {}

    # Sort deterministically by quantized centroid so keys are stable across saves
    ordered_indices = sorted(
        range(len(raw_clusters)),
        key=lambda i: (
            round(cluster_centroids[i][0] / 50.0),
            round(cluster_centroids[i][1] / 50.0),
            -len(raw_clusters[i]),
        ),
    )

    for idx in ordered_indices:
        auto_name = _auto_name_cluster(idx, raw_clusters[idx])
        cluster_auto_name[idx] = auto_name
        cx, cy, _ = cluster_centroids[idx]
        base_slug = _slugify(auto_name, max_len=28)
        qx = int(round(cx / 100.0)) * 100
        qy = int(round(cy / 100.0)) * 100
        candidate = f"fac-{base_slug}"
        if candidate in used_keys:
            candidate = f"fac-{base_slug}-{qx}_{qy}"
        suffix = 2
        while candidate in used_keys:
            candidate = f"fac-{base_slug}-{suffix}"
            suffix += 1
        used_keys.add(candidate)
        cluster_key[idx] = candidate

    # 7. Apply SQLite overrides: merged_into_key & manual_actor_ids
    key_to_members: dict[str, set[str]] = {}
    key_to_stations: dict[str, list[TrainStationData]] = {}
    key_to_auto_name: dict[str, str] = {}

    for idx in ordered_indices:
        fkey = cluster_key[idx]
        key_to_members[fkey] = set(raw_clusters[idx])
        key_to_stations[fkey] = list(cluster_stations.get(idx, []))
        key_to_auto_name[fkey] = cluster_auto_name[idx]

    # Resolve merge chains safely (prevent cycles)
    def _resolve_merge_target(fkey: str) -> str:
        seen: set[str] = {fkey}
        curr = fkey
        while True:
            ov = overrides_map.get(curr)
            tgt = ov.get("merged_into_key") if ov else None
            if not tgt or tgt == curr or tgt in seen or tgt not in key_to_members:
                return curr
            seen.add(tgt)
            curr = tgt

    merged_keys: set[str] = set()
    for fkey in list(key_to_members.keys()):
        target = _resolve_merge_target(fkey)
        if target != fkey:
            key_to_members[target].update(key_to_members[fkey])
            for st in key_to_stations[fkey]:
                if st not in key_to_stations[target]:
                    key_to_stations[target].append(st)
            merged_keys.add(fkey)

    for mk in merged_keys:
        key_to_members.pop(mk, None)
        key_to_stations.pop(mk, None)
        key_to_auto_name.pop(mk, None)

    # Apply manual_actor_ids overrides
    for fkey, ov in overrides_map.items():
        manual_ids = ov.get("manual_actor_ids") or []
        if not manual_ids:
            continue
        if fkey not in key_to_members:
            key_to_members[fkey] = set()
            key_to_stations[fkey] = []
            key_to_auto_name[fkey] = ov.get("custom_name") or fkey
        for aid in manual_ids:
            for other_key, other_members in key_to_members.items():
                if other_key != fkey:
                    other_members.discard(aid)
            key_to_members[fkey].add(aid)

    # 8. Build FactoryDetail, net boundary flows, polygons, and reverse lookup maps
    all_factory_details: list[FactoryDetail] = []
    machine_to_factory: dict[str, str] = {}
    station_to_factory: dict[str, str] = {}
    net_item_flows: dict[str, dict[str, dict[str, float]]] = {}
    factory_members_out: dict[str, set[str]] = {}
    factory_stations_out: dict[str, list[str]] = {}
    factory_polygons_m: dict[str, list[Vec2M]] = {}

    # Build station -> primary factory mapping (most platform connections / closest)
    for fkey, members in key_to_members.items():
        for aid in members:
            machine_to_factory[aid] = fkey

    for st in stations:
        best_fkey: str | None = None
        best_score = -1.0
        sx, sy, _ = unreal_cm_to_m(st.pos_cm)
        for fkey, st_list in key_to_stations.items():
            if st in st_list:
                # Score by number of platforms linked + closeness
                pts = [
                    unreal_cm_to_m(extracted.buildings_by_id[m].pos_cm)
                    for m in key_to_members[fkey]
                    if m in extracted.buildings_by_id
                ]
                if pts:
                    cx = sum(p[0] for p in pts) / len(pts)
                    cy = sum(p[1] for p in pts) / len(pts)
                    dist = math.hypot(sx - cx, sy - cy)
                else:
                    dist = 1000.0
                score = 10000.0 - dist
                if score > best_score:
                    best_score = score
                    best_fkey = fkey
        if best_fkey is not None:
            station_to_factory[st.actor_id] = best_fkey
            if st.identifier_path:
                station_to_factory[st.identifier_path] = best_fkey

    for fkey, members in key_to_members.items():
        core_bldgs = [
            extracted.buildings_by_id[aid]
            for aid in members
            if aid in extracted.buildings_by_id
            and extracted.buildings_by_id[aid].category in ("production", "generator")
        ]
        if not core_bldgs:
            continue

        # Also include local extractors inside the factory for net input cancellation
        local_extractors = [
            extracted.buildings_by_id[aid]
            for aid in members
            if aid in extracted.buildings_by_id
            and extracted.buildings_by_id[aid].category == "extractor"
        ]

        machines = [
            _build_machine_detail(
                b,
                catalog,
                extracted.power_info_by_id,
                extracted.power_info_by_outer,
                unpowered_ids,
            )
            for b in core_bldgs
        ]
        machines.sort(key=lambda m: (m.building_name, m.recipe_name or "", m.actor_id))

        # Compute centroid & 2D map footprint polygon
        cx = round(sum(m.pos_m.x for m in machines) / len(machines), 2)
        cy = round(sum(m.pos_m.y for m in machines) / len(machines), 2)
        cz = round(sum(m.pos_m.z for m in machines) / len(machines), 2)
        map_pts = [unreal_to_map_2d(b.pos_cm) for b in core_bldgs]
        factory_polygons_m[fkey] = _convex_hull_2d(map_pts, pad_m=14.0)

        # Roll up factory health & power
        health_status, inferred_flags, avg_eff, active_machines = _rollup_factory_health(machines)
        total_power_mw = round(sum(m.power_mw for m in machines), 2)

        # Compute net boundary inputs & outputs (cancelling intra-factory transfers!)
        prod_max: dict[str, float] = defaultdict(float)
        prod_live: dict[str, float] = defaultdict(float)
        cons_max: dict[str, float] = defaultdict(float)
        cons_live: dict[str, float] = defaultdict(float)

        for b, md in zip(core_bldgs, machines):
            if b.category == "production" and b.recipe_class and not b.is_production_paused:
                rec = _lookup_recipe(catalog, b.recipe_class)
                if rec:
                    clock_ratio = max(0.0, b.current_potential)
                    boost = max(1.0, b.current_production_boost)
                    eff_ratio = md.efficiency_5m / 100.0
                    for p in rec.get("products", []):
                        ic = short_class_name(str(p.get("item_class", "")))
                        base_rate = float(p.get("per_min", 0.0))
                        if ic and base_rate > 0:
                            rmax = base_rate * clock_ratio * boost
                            prod_max[ic] += rmax
                            prod_live[ic] += rmax * eff_ratio
                    for ing in rec.get("ingredients", []):
                        ic = short_class_name(str(ing.get("item_class", "")))
                        base_rate = float(ing.get("per_min", 0.0))
                        if ic and base_rate > 0:
                            rmax = base_rate * clock_ratio
                            cons_max[ic] += rmax
                            cons_live[ic] += rmax * eff_ratio
            elif b.category == "generator" and not b.is_production_paused:
                # Account for generator fuel consumption when fuel class is known
                if b.current_fuel_class:
                    fuel_short = short_class_name(b.current_fuel_class)
                    fuel_meta = catalog.items.get(fuel_short)
                    bldg_meta = catalog.buildings.get(b.short_class, {})
                    p_mw = float(bldg_meta.get("power_consumption_mw", 0.0) or 0.0)
                    if p_mw <= 0.0:
                        pinfo = extracted.power_info_by_outer.get(b.actor_id)
                        if pinfo:
                            p_mw = max(pinfo.base_production, pinfo.dynamic_production_capacity)
                    energy = float(fuel_meta.get("energy_value", 0.0)) if fuel_meta else 0.0
                    if energy > 0.0 and p_mw > 0.0:
                        # Energy is MJ per item (or MJ per liter for fluids -> *1000 for m3)
                        is_fl = bool(fuel_meta.get("is_fluid"))
                        mj_per_unit = energy * 1000.0 if is_fl else energy
                        rate_per_min = (p_mw * 60.0) / mj_per_unit
                        cons_max[fuel_short] += rate_per_min
                        if b.is_producing or md.health_status == "healthy":
                            cons_live[fuel_short] += rate_per_min

        # Credit local extractors inside the factory so local ore/water cancels internal consumption
        for ext in local_extractors:
            ext_item = _infer_extractor_item(ext, pipe_net_fluid_by_actor)
            if not ext_item:
                continue
            bldg_meta = catalog.buildings.get(ext.short_class, {})
            base_rate = float(bldg_meta.get("base_rate_per_min", 120.0) or 120.0)
            rmax = base_rate * max(0.0, ext.current_potential)
            eff_ratio = _compute_efficiency_5m(ext) / 100.0
            prod_max[ext_item] += rmax
            prod_live[ext_item] += rmax * eff_ratio

        # Check traced items crossing the cluster boundary to mark inferred=False vs True
        boundary_in_items: set[str] = set()
        boundary_out_items: set[str] = set()
        for aid in members:
            for dst, _ in directed_out.get(aid, ()):
                if dst not in members:
                    traced = belt_item_map.get(aid) or belt_item_map.get(dst)
                    if traced:
                        boundary_out_items.add(traced)
            for src, _ in directed_in.get(aid, ()):
                if src not in members:
                    traced = belt_item_map.get(aid) or belt_item_map.get(src)
                    if traced:
                        boundary_in_items.add(traced)

        all_items = set(prod_max.keys()) | set(cons_max.keys())
        outputs: list[ItemRate] = []
        inputs: list[ItemRate] = []
        net_in_map: dict[str, float] = {}
        net_out_map: dict[str, float] = {}
        max_in_map: dict[str, float] = {}
        max_out_map: dict[str, float] = {}

        for ic in sorted(all_items):
            p_max = prod_max.get(ic, 0.0)
            c_max = cons_max.get(ic, 0.0)
            p_live = prod_live.get(ic, 0.0)
            c_live = cons_live.get(ic, 0.0)
            short, display, rate_unit, _inv_unit, color, _stack = _lookup_item_meta(catalog, ic)

            if p_max - c_max > 0.05:
                net_max = round(p_max - c_max, 2)
                net_live = round(max(0.0, p_live - c_live), 2)
                net_out_map[short] = net_live
                max_out_map[short] = net_max
                outputs.append(
                    ItemRate(
                        item_class=short,
                        display_name=display,
                        rate_per_min=net_live,
                        max_rate_per_min=net_max,
                        unit=rate_unit,
                        color=color,
                        inferred=(short not in boundary_out_items),
                    )
                )
            elif c_max - p_max > 0.05:
                net_max = round(c_max - p_max, 2)
                net_live = round(max(0.0, c_live - p_live), 2)
                net_in_map[short] = net_live
                max_in_map[short] = net_max
                inputs.append(
                    ItemRate(
                        item_class=short,
                        display_name=display,
                        rate_per_min=net_live,
                        max_rate_per_min=net_max,
                        unit=rate_unit,
                        color=color,
                        inferred=(short not in boundary_in_items),
                    )
                )

        outputs.sort(key=lambda r: -(r.max_rate_per_min or r.rate_per_min))
        inputs.sort(key=lambda r: -(r.max_rate_per_min or r.rate_per_min))
        net_item_flows[fkey] = {
            "inputs": net_in_map,
            "outputs": net_out_map,
            "max_inputs": max_in_map,
            "max_outputs": max_out_map,
        }

        # Recipe summary grouped by (recipe_class, building_name)
        recipe_groups: dict[tuple[str | None, str], list[MachineDetail]] = defaultdict(list)
        for m in machines:
            recipe_groups[(m.recipe_class, m.building_name)].append(m)
        recipe_summary: list[dict[str, Any]] = []
        for (rc, bname), grp in sorted(
            recipe_groups.items(), key=lambda kv: (-len(kv[1]), kv[0][1], kv[0][0] or "")
        ):
            recipe_summary.append(
                {
                    "recipe_class": rc,
                    "recipe_name": grp[0].recipe_name or bname,
                    "building_name": bname,
                    "machine_count": len(grp),
                    "avg_efficiency": round(sum(x.efficiency_5m for x in grp) / len(grp), 2),
                    "power_mw": round(sum(x.power_mw for x in grp), 2),
                }
            )

        # Factory-scoped alerts
        alerts: list[FactoryAlertRef] = []
        by_status: dict[str, list[MachineDetail]] = defaultdict(list)
        for m in machines:
            by_status[m.health_status].append(m)

        if by_status["unpowered"]:
            alerts.append(
                FactoryAlertRef(
                    fingerprint=f"fac:{fkey}:unpowered",
                    severity="critical",
                    code="MACHINE_UNPOWERED",
                    title=f"{len(by_status['unpowered'])} machine(s) inferred unpowered",
                    inferred=True,
                )
            )
        if by_status["starving"]:
            alerts.append(
                FactoryAlertRef(
                    fingerprint=f"fac:{fkey}:starving",
                    severity="warning",
                    code="MACHINE_STARVING",
                    title=f"{len(by_status['starving'])} machine(s) starving for inputs",
                    inferred=False,
                )
            )
        if by_status["back_pressured"]:
            alerts.append(
                FactoryAlertRef(
                    fingerprint=f"fac:{fkey}:back_pressured",
                    severity="warning",
                    code="MACHINE_BACK_PRESSURED",
                    title=f"{len(by_status['back_pressured'])} machine(s) output back-pressured (>=90%)",
                    inferred=False,
                )
            )
        if by_status["no_recipe"]:
            alerts.append(
                FactoryAlertRef(
                    fingerprint=f"fac:{fkey}:no_recipe",
                    severity="info",
                    code="MACHINE_NO_RECIPE",
                    title=f"{len(by_status['no_recipe'])} machine(s) have no recipe assigned",
                    inferred=False,
                )
            )

        # Serving stations & Legacy auto-suggestion
        st_objs = key_to_stations.get(fkey, [])
        serving_station_ids = [s.actor_id for s in st_objs]
        factory_stations_out[fkey] = serving_station_ids
        factory_members_out[fkey] = set(members)

        auto_is_legacy = False
        gen_count = sum(1 for b in core_bldgs if b.category == "generator")
        is_power_plant = gen_count > (len(core_bldgs) * 0.5)

        if st_objs:
            if any("legacy" in s.name.lower() or "obsolete" in s.name.lower() for s in st_objs):
                auto_is_legacy = True
            else:
                visiting_trains = [
                    tname
                    for s in st_objs
                    for tname in station_visiting_trains.get(s.identifier_path, [])
                ]
                if visiting_trains and all(
                    "obsolete" in tn.lower() or "legacy" in tn.lower() for tn in visiting_trains
                ):
                    auto_is_legacy = True
        elif not is_power_plant:
            # Disconnected from all active train stations: mark as legacy when small/idle
            if active_machines == 0 or avg_eff < 25.0 or len(core_bldgs) <= 20:
                auto_is_legacy = True

        # Apply SQLite override fields
        ov = overrides_map.get(fkey)
        custom_name = ov.get("custom_name") if ov else None
        is_legacy = bool(ov["is_legacy"]) if (ov and ov.get("is_legacy") is not None) else auto_is_legacy
        linked_plan_id = ov.get("linked_plan_id") if ov else None
        notes = ov.get("notes") if ov else None
        merged_into = ov.get("merged_into_key") if ov else None
        display_name = custom_name or key_to_auto_name.get(fkey, fkey)

        detail = FactoryDetail(
            factory_id=fkey,
            name=display_name,
            custom_name=custom_name,
            is_legacy=is_legacy,
            linked_plan_id=linked_plan_id,
            centroid_m=Vec3M(x=cx, y=cy, z=cz),
            machine_count=len(machines),
            active_machines=active_machines,
            avg_efficiency=avg_eff,
            health_status=health_status,
            inferred_flags=inferred_flags,
            power_mw=total_power_mw,
            outputs=outputs,
            inputs=inputs,
            serving_stations=serving_station_ids,
            alert_count=len(alerts),
            notes=notes,
            merged_into_key=merged_into,
            machines=machines,
            recipe_summary=recipe_summary,
            alerts=alerts,
        )
        all_factory_details.append(detail)

    all_factory_details.sort(key=lambda f: (-f.machine_count, f.name.lower(), f.factory_id))

    visible_details = (
        [f for f in all_factory_details if not f.is_legacy]
        if hide_legacy
        else list(all_factory_details)
    )
    summaries = [
        FactorySummary(
            factory_id=f.factory_id,
            name=f.name,
            custom_name=f.custom_name,
            is_legacy=f.is_legacy,
            linked_plan_id=f.linked_plan_id,
            centroid_m=f.centroid_m,
            machine_count=f.machine_count,
            active_machines=f.active_machines,
            avg_efficiency=f.avg_efficiency,
            health_status=f.health_status,
            inferred_flags=f.inferred_flags,
            power_mw=f.power_mw,
            outputs=f.outputs,
            inputs=f.inputs,
            serving_stations=f.serving_stations,
            alert_count=f.alert_count,
        )
        for f in visible_details
    ]

    return FactoryAnalysisResult(
        factories=visible_details,
        summaries=summaries,
        machine_to_factory=machine_to_factory,
        station_to_factory=station_to_factory,
        belt_item_map=belt_item_map,
        net_item_flows=net_item_flows,
        all_factories=all_factory_details,
        factory_members=factory_members_out,
        factory_stations=factory_stations_out,
        factory_polygons_m=factory_polygons_m,
        unpowered_machine_ids=unpowered_ids,
        extracted=extracted,
    )


__all__ = [
    "ExtractedWorldCache",
    "FactoryAnalysisResult",
    "analyze_factories",
]
