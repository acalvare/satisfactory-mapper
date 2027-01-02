"""Fluid pipe network diagnostics (sloshing, Mk.1 bottlenecks, headlift deficits),
dead-circuit fuel-burning generator diagnostics with feedstock-capped fuel budgets,
and 3D Fix Overlay synthesis.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Literal

from app.analysis.power import (
    CONTINUOUS_BURN_GENERATOR_CLASSES,
    GENERATOR_SUPPLEMENTAL_WATER_M3_MIN,
)
from app.infra.catalog import GameCatalog, get_catalog
from app.parser.domain_extract import (
    ConduitConnectorData,
    FactoryBuildingData,
    PipeConnectionData,
    PipeData,
    PipeNetworkData,
    PowerInfoData,
    short_class_name,
    unreal_cm_to_m,
    unreal_to_three_pos,
)
from app.schemas import (
    AlertSeverity,
    DiagnosticFixOverlay3D,
    FixBeacon3D,
    FixGuideLine3D,
    FixStep3D,
    GeneratorSiteFuelBudget,
    ManifoldHeatStripItem,
    ManifoldMachineHop3D,
    Vec3M,
)

# Pipe rated capacities (m3/min)
PIPE_CAPACITY_M3_MIN: dict[int, float] = {
    1: 300.0,
    2: 600.0,
}

# Headlift limits (meters)
BASE_PRODUCER_HEADLIFT_M: float = 10.0
PUMP_HEADLIFT_M: dict[str, float] = {
    "Build_PipelinePump_C": 20.0,
    "Build_PipelinePumpMk2_C": 50.0,
}

# Fallback generator rated power and fuel rate at 100% clock
_GEN_FALLBACK_MW: dict[str, float] = {
    "Build_GeneratorFuel_C": 250.0,
    "Build_GeneratorCoal_C": 75.0,
    "Build_GeneratorNuclear_C": 2500.0,
}
_GEN_FALLBACK_FUEL_RATE: dict[str, float] = {
    "Build_GeneratorFuel_C": 20.0,
    "Build_GeneratorCoal_C": 15.0,
    "Build_GeneratorNuclear_C": 0.2,
}
_GEN_FALLBACK_FUEL_CLASS: dict[str, str] = {
    "Build_GeneratorFuel_C": "Desc_LiquidFuel_C",
    "Build_GeneratorCoal_C": "Desc_Coal_C",
    "Build_GeneratorNuclear_C": "Desc_NuclearFuelRod_C",
}

# Raw resources supplied by extractors/world nodes (not capped by internal recipe production)
_RAW_RESOURCE_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_Water_C",
        "Desc_LiquidOil_C",
        "Desc_NitrogenGas_C",
        "Desc_OreIron_C",
        "Desc_OreCopper_C",
        "Desc_Coal_C",
        "Desc_Stone_C",
        "Desc_OreGold_C",
        "Desc_RawQuartz_C",
        "Desc_Sulfur_C",
        "Desc_OreBauxite_C",
        "Desc_OreUranium_C",
        "Desc_SAM_C",
    }
)

# Small process-level memoization cache keyed by (id(factories_result), id(power_result))
_DIAG_CACHE: dict[tuple[int, int], FluidPowerDiagnosticsResult] = {}
_DIAG_CACHE_MAX = 8


# ---------------------------------------------------------------------------
# Internal diagnostic records
# ---------------------------------------------------------------------------


@dataclass
class FluidNetworkDiagnostic:
    overlay_id: str
    kind: Literal["fluid_sloshing", "mk1_pipe_bottleneck", "headlift_deficit"]
    code: Literal["FLUID_MANIFOLD_SLOSHING", "MK1_PIPE_BOTTLENECK", "HEADLIFT_DEFICIT"]
    severity: AlertSeverity
    pipe_network_id: int
    factory_id: str | None
    factory_name: str | None
    is_legacy: bool
    fluid_item_class: str
    fluid_item_name: str
    demand_m3_min: float
    min_cut_cap_m3_min: float
    producer_ids: list[str]
    backed_up_producer_ids: list[str]
    min_producer_eff_pct: float
    consumer_hops: list[dict[str, Any]]
    entry_junction_id: str | None
    tail_junction_id: str | None
    bottleneck_pipe_ids: list[str]
    headlift_climb_m: float
    headlift_provided_m: float
    headlift_pump_pos_cm: tuple[float, float, float] | None
    highlighted_pipe_ids: list[str]
    highlighted_pipe_role: Literal["near_cap_trunk", "mk1_bottleneck", "headlift_climb"]
    highlighted_actor_ids: list[str]
    pos_m: Vec3M | None
    title: str
    detail: str
    diagnosis: str
    recommended_actions: list[str]
    summary: str


@dataclass
class IsolatedGeneratorSiteDiagnostic:
    overlay_id: str
    factory_id: str
    factory_name: str
    is_legacy: bool
    severity: AlertSeverity
    primary_circuit_id: int | None
    fuel_budget: GeneratorSiteFuelBudget
    isolated_gen_ids: list[str]
    dismantle_gen_ids: list[str]
    wire_gen_ids: list[str]
    starved_main_gen_ids: list[str]
    shared_pipe_ids: list[str]
    gen_circuit_by_id: dict[str, int]
    gen_rated_mw_by_id: dict[str, float]
    pos_m: Vec3M | None
    title: str
    detail: str
    diagnosis: str
    recommended_actions: list[str]
    summary: str


@dataclass
class FluidPowerDiagnosticsResult:
    fluid_diagnostics: list[FluidNetworkDiagnostic] = field(default_factory=list)
    isolated_generator_sites: list[IsolatedGeneratorSiteDiagnostic] = field(default_factory=list)
    fluid_by_factory: dict[str, list[FluidNetworkDiagnostic]] = field(default_factory=dict)
    isolated_by_factory: dict[str, list[IsolatedGeneratorSiteDiagnostic]] = field(default_factory=dict)
    affected_pipe_networks_by_factory: dict[str, set[int]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _machine_eff_pct(b: FactoryBuildingData) -> float:
    if b.last_prod_dur > 0.0:
        return round(max(0.0, min(100.0, (b.last_prod_produce_dur / b.last_prod_dur) * 100.0)), 1)
    if b.current_prod_dur > 0.0:
        return round(
            max(0.0, min(100.0, (b.current_prod_produce_dur / b.current_prod_dur) * 100.0)), 1
        )
    return 100.0 if b.is_producing else 0.0


def _consumer_fluid_buffer_m3(b: FactoryBuildingData, fluid_cls: str) -> float:
    qty = sum(
        float(it.quantity)
        for it in (b.input_inventory or [])
        if it.item_short_class == fluid_cls
    )
    if qty <= 0.0 and b.category == "generator" and b.fluid_box_m3 is not None:
        qty = max(0.0, float(b.fluid_box_m3))
    return round(qty, 2)


def _producer_fluid_output_m3(b: FactoryBuildingData, fluid_cls: str) -> float:
    return sum(
        float(it.quantity)
        for it in (b.output_inventory or [])
        if it.item_short_class == fluid_cls
    )


def _lookup_item_name(catalog: GameCatalog, item_cls: str) -> str:
    meta = catalog.items.get(item_cls)
    if meta and meta.get("display_name"):
        return str(meta["display_name"])
    return item_cls


def _is_gas_fluid(catalog: GameCatalog, fluid_cls: str) -> bool:
    meta = catalog.items.get(fluid_cls)
    if meta and meta.get("form") == "RF_GAS":
        return True
    return fluid_cls in ("Desc_NitrogenGas_C", "Desc_RocketFuel_C", "Desc_IonizedFuel_C")


def _generator_rated_mw(b: FactoryBuildingData, catalog: GameCatalog) -> float:
    bmeta = catalog.buildings.get(b.short_class, {})
    base = float(bmeta.get("power_production_mw", 0.0) or 0.0)
    if base <= 0.0:
        base = _GEN_FALLBACK_MW.get(b.short_class, 0.0)
    return base * max(0.0, float(b.current_potential))


def _generator_fuel_rate_per_min(
    b: FactoryBuildingData,
    catalog: GameCatalog,
    fuel_cls: str | None,
) -> float:
    rated_mw = _generator_rated_mw(b, catalog)
    if fuel_cls and rated_mw > 0.0:
        meta = catalog.items.get(fuel_cls)
        if meta:
            energy_mj = float(meta.get("energy_value", 0.0) or 0.0)
            if energy_mj > 0.0:
                if catalog.is_fluid(fuel_cls):
                    return (rated_mw * 60.0) / (energy_mj * 1000.0)
                return (rated_mw * 60.0) / energy_mj
    return _GEN_FALLBACK_FUEL_RATE.get(b.short_class, 0.0) * max(0.0, float(b.current_potential))


def _recipe_display_name(b: FactoryBuildingData, catalog: GameCatalog) -> str | None:
    if not b.recipe_class:
        return None
    short = short_class_name(b.recipe_class)
    rec = catalog.recipes.get(short)
    if rec and rec.get("display_name"):
        return str(rec["display_name"])
    return short


def _edmonds_karp(
    cap_graph: dict[str, dict[str, float]],
    src: str,
    sink: str,
) -> tuple[float, set[str]]:
    """Compute max flow and source-side min-cut reachable vertex set."""
    res: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for u, nbs in cap_graph.items():
        for v, c in nbs.items():
            if c > 0.0:
                res[u][v] += c

    flow = 0.0
    while True:
        parent: dict[str, str | None] = {src: None}
        q: deque[str] = deque([src])
        while q and sink not in parent:
            u = q.popleft()
            for v, c in res[u].items():
                if v not in parent and c > 1e-6:
                    parent[v] = u
                    q.append(v)
        if sink not in parent:
            break
        bottleneck = float("inf")
        v = sink
        while parent[v] is not None:
            u = parent[v]
            assert u is not None
            bottleneck = min(bottleneck, res[u][v])
            v = u
        v = sink
        while parent[v] is not None:
            u = parent[v]
            assert u is not None
            res[u][v] -= bottleneck
            res[v][u] += bottleneck
            v = u
        flow += bottleneck

    reachable: set[str] = {src}
    rq: deque[str] = deque([src])
    while rq:
        u = rq.popleft()
        for v, c in res[u].items():
            if v not in reachable and c > 1e-6:
                reachable.add(v)
                rq.append(v)
    return flow, reachable


def _build_pipe_adjacency(
    pipes: list[PipeData],
    connectors: list[ConduitConnectorData],
    pipe_connections: list[PipeConnectionData],
    pipes_by_id: dict[str, PipeData],
) -> dict[str, set[str]]:
    pc_by_id = {c.component_id: c for c in pipe_connections}
    pipe_adj: dict[str, set[str]] = defaultdict(set)

    for pc in pipe_connections:
        if not pc.connected_component:
            continue
        other = pc_by_id.get(pc.connected_component)
        if other and pc.outer_path and other.outer_path and pc.outer_path != other.outer_path:
            pipe_adj[pc.outer_path].add(other.outer_path)
            pipe_adj[other.outer_path].add(pc.outer_path)

    for pp in pipes:
        for pt in pp.snapped_passthroughs:
            if pt and pt != pp.actor_id:
                pipe_adj[pp.actor_id].add(pt)
                pipe_adj[pt].add(pp.actor_id)

    for conn in connectors:
        for ref in (conn.bottom_snapped_connection, conn.top_snapped_connection):
            if not ref:
                continue
            outer = ref.rsplit(".", 1)[0] if "." in ref else ref
            if outer in pipes_by_id and outer != conn.actor_id:
                pipe_adj[conn.actor_id].add(outer)
                pipe_adj[outer].add(conn.actor_id)

    return pipe_adj


def _build_flow_graph(
    mems: set[str],
    pipe_adj: dict[str, set[str]],
    pipes_by_id: dict[str, PipeData],
    producers: list[tuple[FactoryBuildingData, float]],
    consumers: list[tuple[FactoryBuildingData, float]],
    *,
    bound_producers: bool,
    bound_consumers: bool,
    upgrade_pipe_ids: set[str] | None = None,
) -> dict[str, dict[str, float]]:
    cap: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    src, sink = "__SRC__", "__SINK__"
    inf = 1e9

    for u in mems:
        if u in pipes_by_id:
            p = pipes_by_id[u]
            if upgrade_pipe_ids and u in upgrade_pipe_ids:
                c_val = 600.0
            else:
                c_val = PIPE_CAPACITY_M3_MIN.get(p.tier, 300.0)
            cap[f"{u}:in"][f"{u}:out"] = c_val
        else:
            cap[f"{u}:in"][f"{u}:out"] = inf

    for u in mems:
        for v in pipe_adj.get(u, ()):
            if v in mems:
                cap[f"{u}:out"][f"{v}:in"] = inf

    for p, p_rate in producers:
        cap[src][f"{p.actor_id}:in"] = p_rate if bound_producers else inf

    for c, c_rate in consumers:
        cap[f"{c.actor_id}:out"][sink] = c_rate if bound_consumers else inf

    return cap


def _edge_disjoint_path_count(
    mems: set[str],
    pipe_adj: dict[str, set[str]],
    source_ids: list[str],
    target_id: str,
) -> int:
    """Count edge-disjoint paths in the pipe graph from source_ids to target_id.

    Used to verify whether a manifold tail is a dead end (1 path) vs looped (>= 2 paths).
    """
    cap: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    src = "__SRC__"
    for s in source_ids:
        cap[src][s] = 10.0
    for u in mems:
        for v in pipe_adj.get(u, ()):
            if v in mems:
                cap[u][v] = 1.0
    flow, _ = _edmonds_karp(cap, src, target_id)
    return int(round(flow))


def _nearest_junction(
    start_id: str,
    mems: set[str],
    pipe_adj: dict[str, set[str]],
    connectors_by_id: dict[str, ConduitConnectorData],
    *,
    max_hops: int = 4,
) -> str | None:
    q: deque[tuple[str, int]] = deque([(start_id, 0)])
    seen: set[str] = {start_id}
    while q:
        u, d = q.popleft()
        conn = connectors_by_id.get(u)
        if conn is not None and conn.subkind == "pipe_junction":
            return u
        if d >= max_hops:
            continue
        for v in pipe_adj.get(u, ()):
            if v in mems and v not in seen:
                seen.add(v)
                q.append((v, d + 1))
    return None


def _compute_demand_disconnected_by_pipe(
    pipe_id: str,
    mems: set[str],
    pipe_adj: dict[str, set[str]],
    producer_ids: set[str],
    consumer_demand: dict[str, float],
) -> tuple[float, int]:
    """Return (disconnected_consumer_demand_m3_min, disconnected_consumer_count) if pipe_id is removed."""
    reached: set[str] = set()
    q: deque[str] = deque()
    for pid in producer_ids:
        if pid in mems and pid != pipe_id:
            reached.add(pid)
            q.append(pid)
    while q:
        u = q.popleft()
        for v in pipe_adj.get(u, ()):
            if v in mems and v != pipe_id and v not in reached:
                reached.add(v)
                q.append(v)

    disc_demand = 0.0
    disc_count = 0
    for cid, dem in consumer_demand.items():
        if cid not in reached:
            disc_demand += dem
            disc_count += 1
    return disc_demand, disc_count


def _producer_max_rate(
    b: FactoryBuildingData,
    fluid_cls: str,
    catalog: GameCatalog,
) -> float:
    clock = max(0.0, float(b.current_potential))
    if b.category == "extractor":
        if b.short_class == "Build_WaterPump_C":
            return 120.0 * clock
        # Oil Extractor / Fracking Extractor: up to 600 m3/min on pure node at 250%
        return max(300.0, 240.0 * clock)
    if b.category == "production" and b.recipe_class:
        rec = catalog.recipes.get(short_class_name(b.recipe_class))
        if rec:
            boost = max(1.0, float(b.current_production_boost))
            for prod in rec.get("products", []):
                if prod.get("item_class") == fluid_cls:
                    return float(prod.get("per_min", 0.0)) * clock * boost
    return 600.0


def _is_producer_backed_up(
    b: FactoryBuildingData,
    fluid_cls: str,
    eff_pct: float,
    unpowered_ids: set[str],
) -> bool:
    # Fracking satellites draw power via the pressurizer rather than a direct wire;
    # only treat a producer as unpowered when it is actually idle (0% and not producing).
    if b.actor_id in unpowered_ids and eff_pct <= 0.0 and not b.is_producing:
        return False
    if eff_pct >= 98.0:
        return False
    if b.category == "extractor":
        return True
    # Production machines producing a fluid only count as backed up when their fluid output
    # buffer is near full (prevents upstream input-starved refineries from looking backed up).
    out_m3 = _producer_fluid_output_m3(b, fluid_cls)
    return out_m3 >= 35.0


# ---------------------------------------------------------------------------
# Diagnostic 1: Fluid Network Analysis
# ---------------------------------------------------------------------------


def analyze_fluid_networks(
    *,
    buildings_by_id: dict[str, FactoryBuildingData],
    pipes: list[PipeData],
    pipes_by_id: dict[str, PipeData],
    pipe_networks: list[PipeNetworkData],
    pipe_connections: list[PipeConnectionData],
    connectors: list[ConduitConnectorData],
    connectors_by_id: dict[str, ConduitConnectorData],
    catalog: GameCatalog,
    machine_to_factory: dict[str, str] | None = None,
    factory_meta_by_id: dict[str, tuple[str, bool]] | None = None,
    unpowered_actor_ids: set[str] | None = None,
) -> list[FluidNetworkDiagnostic]:
    """Detect MK1_PIPE_BOTTLENECK, HEADLIFT_DEFICIT, and FLUID_MANIFOLD_SLOSHING per mPipeNetworkID."""
    machine_to_factory = machine_to_factory or {}
    factory_meta_by_id = factory_meta_by_id or {}
    unpowered_ids = unpowered_actor_ids or set()

    pipe_adj = _build_pipe_adjacency(pipes, connectors, pipe_connections, pipes_by_id)

    net_members: dict[int, set[str]] = defaultdict(set)
    net_fluid: dict[int, str | None] = {}

    for pn in pipe_networks:
        net_fluid[pn.pipe_network_id] = (
            short_class_name(pn.fluid_descriptor) if pn.fluid_descriptor else None
        )
        for ref in pn.integrant_refs:
            outer = ref.rsplit(".", 1)[0] if "." in ref else ref
            if outer:
                net_members[pn.pipe_network_id].add(outer)

    for pc in pipe_connections:
        if pc.pipe_network_id is not None and pc.outer_path:
            net_members[pc.pipe_network_id].add(pc.outer_path)

    diagnostics: list[FluidNetworkDiagnostic] = []

    for nid in sorted(net_members):
        mems = net_members[nid]
        fluid_cls = net_fluid.get(nid)

        bldgs = [buildings_by_id[m] for m in mems if m in buildings_by_id]
        if not fluid_cls:
            # Infer fluid descriptor from extractor or recipe if pipe_network omitted it
            for b in bldgs:
                if b.short_class == "Build_OilPump_C":
                    fluid_cls = "Desc_LiquidOil_C"
                    break
                if b.short_class == "Build_WaterPump_C":
                    fluid_cls = "Desc_Water_C"
                    break
                if b.output_inventory and catalog.is_fluid(b.output_inventory[0].item_short_class):
                    fluid_cls = b.output_inventory[0].item_short_class
                    break
        if not fluid_cls:
            continue

        fluid_name = _lookup_item_name(catalog, fluid_cls)

        producers: list[tuple[FactoryBuildingData, float]] = []
        consumers: list[tuple[FactoryBuildingData, float]] = []

        for b in bldgs:
            if b.is_production_paused:
                continue
            if b.category == "extractor":
                producers.append((b, _producer_max_rate(b, fluid_cls, catalog)))
            elif b.category == "production" and b.recipe_class:
                rec = catalog.recipes.get(short_class_name(b.recipe_class))
                if not rec:
                    continue
                clock = max(0.0, float(b.current_potential))
                boost = max(1.0, float(b.current_production_boost))
                for p in rec.get("products", []):
                    if p.get("item_class") == fluid_cls:
                        producers.append((b, float(p.get("per_min", 0.0)) * clock * boost))
                for ing in rec.get("ingredients", []):
                    if ing.get("item_class") == fluid_cls:
                        consumers.append((b, float(ing.get("per_min", 0.0)) * clock))
            elif b.category == "generator":
                fuel_short = short_class_name(b.current_fuel_class) if b.current_fuel_class else None
                if fuel_short == fluid_cls or (
                    not fuel_short and b.short_class == "Build_GeneratorFuel_C" and fluid_cls == "Desc_LiquidFuel_C"
                ):
                    rate = _generator_fuel_rate_per_min(b, catalog, fluid_cls)
                    consumers.append((b, rate))
                elif fluid_cls == "Desc_Water_C" and b.short_class in GENERATOR_SUPPLEMENTAL_WATER_M3_MIN:
                    rate = GENERATOR_SUPPLEMENTAL_WATER_M3_MIN[b.short_class] * max(
                        0.0, float(b.current_potential)
                    )
                    consumers.append((b, rate))

        if not producers or not consumers:
            continue

        total_demand = sum(r for _, r in consumers)
        if total_demand <= 0.01:
            continue

        # Live runtime efficiency & buffers
        prod_eff_by_id = {b.actor_id: _machine_eff_pct(b) for b, _ in producers}
        backed_up_producers = [
            b
            for b, _ in producers
            if _is_producer_backed_up(b, fluid_cls, prod_eff_by_id[b.actor_id], unpowered_ids)
        ]
        if not backed_up_producers:
            # Producers running at 100% -> true supply shortage or healthy, not sloshing/bottleneck/headlift
            continue

        # Order consumers by BFS hop distance from producers inside this pipe network
        dist: dict[str, int] = {}
        bfs_q: deque[str] = deque()
        for p, _ in producers:
            dist[p.actor_id] = 0
            bfs_q.append(p.actor_id)
        while bfs_q:
            u = bfs_q.popleft()
            for v in pipe_adj.get(u, ()):
                if v in mems and v not in dist:
                    dist[v] = dist[u] + 1
                    bfs_q.append(v)

        prod_centroid = (
            sum(p.pos_cm[0] for p, _ in producers) / len(producers),
            sum(p.pos_cm[1] for p, _ in producers) / len(producers),
        )

        consumers_sorted = sorted(
            consumers,
            key=lambda pair: (
                dist.get(pair[0].actor_id, 999999),
                math.hypot(
                    pair[0].pos_cm[0] - prod_centroid[0],
                    pair[0].pos_cm[1] - prod_centroid[1],
                ),
                pair[0].actor_id,
            ),
        )

        consumer_hops: list[dict[str, Any]] = []
        for idx, (c, c_rate) in enumerate(consumers_sorted, start=1):
            eff = _machine_eff_pct(c)
            buf = _consumer_fluid_buffer_m3(c, fluid_cls)
            consumer_hops.append(
                {
                    "actor_id": c.actor_id,
                    "hop_index": idx,
                    "recipe_name": _recipe_display_name(c, catalog) or c.short_class,
                    "efficiency_pct": eff,
                    "fluid_buffer_m3": buf,
                    "demand_m3_min": c_rate,
                    "pos_cm": c.pos_cm,
                }
            )

        starving_hops = [
            h for h in consumer_hops if h["efficiency_pct"] < 95.0 and h["fluid_buffer_m3"] < 25.0
        ]
        if not starving_hops:
            continue

        # Determine owning factory (mode across consumers)
        fac_counts: Counter[str] = Counter()
        for c, _ in consumers_sorted:
            fid = machine_to_factory.get(c.actor_id)
            if fid:
                fac_counts[fid] += 1
        factory_id = fac_counts.most_common(1)[0][0] if fac_counts else None
        factory_name, is_legacy = (
            factory_meta_by_id.get(factory_id, (factory_id, False))
            if factory_id
            else (None, False)
        )

        # Compute min-cut pipe capacity (unbounded producer/consumer) & demand-bounded max flow
        cap_unbounded = _build_flow_graph(
            mems,
            pipe_adj,
            pipes_by_id,
            producers,
            consumers_sorted,
            bound_producers=False,
            bound_consumers=False,
        )
        min_cut_cap, _ = _edmonds_karp(cap_unbounded, "__SRC__", "__SINK__")

        cap_bounded = _build_flow_graph(
            mems,
            pipe_adj,
            pipes_by_id,
            producers,
            consumers_sorted,
            bound_producers=True,
            bound_consumers=True,
        )
        dem_flow, reach_bounded = _edmonds_karp(cap_bounded, "__SRC__", "__SINK__")

        all_net_pipe_ids = sorted(m for m in mems if m in pipes_by_id)
        active_net_pipe_ids = [
            pid
            for pid in all_net_pipe_ids
            if len([v for v in pipe_adj.get(pid, ()) if v in mems]) >= 2
        ] or all_net_pipe_ids
        producer_ids = [p.actor_id for p, _ in producers]
        backed_up_ids = [p.actor_id for p in backed_up_producers]
        min_prod_eff = min(prod_eff_by_id[p.actor_id] for p in backed_up_producers)

        first_c_id = consumer_hops[0]["actor_id"]
        last_c_id = consumer_hops[-1]["actor_id"]
        entry_junc = _nearest_junction(first_c_id, mems, pipe_adj, connectors_by_id)
        tail_junc = _nearest_junction(last_c_id, mems, pipe_adj, connectors_by_id)

        # Representative world position (centroid of starving consumers)
        st_x = sum(h["pos_cm"][0] for h in starving_hops) / len(starving_hops)
        st_y = sum(h["pos_cm"][1] for h in starving_hops) / len(starving_hops)
        st_z = sum(h["pos_cm"][2] for h in starving_hops) / len(starving_hops)
        ux, uy, uz = unreal_cm_to_m((st_x, st_y, st_z))
        pos_m = Vec3M(x=round(ux, 2), y=round(uy, 2), z=round(uz, 2))

        # ------------------------------------------------------------------
        # Priority 1: MK1_PIPE_BOTTLENECK
        # ------------------------------------------------------------------
        if total_demand > 300.0 + 1e-3 and dem_flow < total_demand - 1.0:
            consumer_demand_map = {c.actor_id: r for c, r in consumers_sorted}
            prod_id_set = set(producer_ids)
            candidate_cut_mk1: list[str] = []

            for pid in all_net_pipe_ids:
                pipe_obj = pipes_by_id[pid]
                if pipe_obj.tier != 1:
                    continue
                nbs = [v for v in pipe_adj.get(pid, ()) if v in mems]
                # Ignore dead-end Mk.1 stubs (degree <= 1)
                if len(nbs) <= 1:
                    continue
                # Ignore leaf Mk.1 drops feeding a single low-demand machine/generator (<= 300 m3/min)
                direct_consumers = [v for v in nbs if v in consumer_demand_map]
                if (
                    len(nbs) == 2
                    and len(direct_consumers) == 1
                    and consumer_demand_map[direct_consumers[0]] <= 300.0
                ):
                    continue
                # Must sit on the saturated min-cut between producers and consumers
                if f"{pid}:in" in reach_bounded and f"{pid}:out" not in reach_bounded:
                    disc_dem, _disc_cnt = _compute_demand_disconnected_by_pipe(
                        pid, mems, pipe_adj, prod_id_set, consumer_demand_map
                    )
                    if disc_dem > 300.0 + 1e-3 or min_cut_cap <= 300.0 + 1e-3:
                        candidate_cut_mk1.append(pid)

            if candidate_cut_mk1:
                cap_upgraded = _build_flow_graph(
                    mems,
                    pipe_adj,
                    pipes_by_id,
                    producers,
                    consumers_sorted,
                    bound_producers=True,
                    bound_consumers=True,
                    upgrade_pipe_ids=set(candidate_cut_mk1),
                )
                upgraded_flow, _ = _edmonds_karp(cap_upgraded, "__SRC__", "__SINK__")
                if upgraded_flow > dem_flow + 1.0:
                    fac_prefix = f"{factory_name}: " if factory_name else ""
                    title = (
                        f"{fac_prefix}Mk.1 pipe bottleneck on {fluid_name} PipeNet #{nid}"
                    )
                    summary = (
                        f"{len(candidate_cut_mk1)} Mk.1 pipe segment(s) cap {fluid_name} flow at "
                        f"{dem_flow:.0f}/{total_demand:.0f} m3/min while producers back up to {min_prod_eff:.0f}%."
                    )
                    detail = (
                        f"PipeNet #{nid} ({fluid_name}) demands {total_demand:.0f} m3/min, but "
                        f"{len(candidate_cut_mk1)} active Mk.1 pipe segment(s) throttle flow to {dem_flow:.0f} m3/min."
                    )
                    diagnosis = (
                        f"Upstream {fluid_name} source is backed up at {min_prod_eff:.1f}% while "
                        f"{len(starving_hops)} consumer(s) starve on PipeNet #{nid}. "
                        f"Min-cut analysis traced {len(candidate_cut_mk1)} Mk.1 pipe segment(s) (300 m3/min cap) "
                        f"on an active trunk needing {total_demand:.0f} m3/min. Upgrading to Mk.2 restores flow to "
                        f"{upgraded_flow:.0f} m3/min."
                    )
                    actions = [
                        f"Upgrade the {len(candidate_cut_mk1)} highlighted Mk.1 pipe segment(s) on PipeNet #{nid} to Mk.2 (600 m3/min).",
                        "Check adjacent Pipeline Junctions and Floor/Wall Pipe Holes to ensure no hidden short Mk.1 stub remains in the trunk.",
                    ]
                    diagnostics.append(
                        FluidNetworkDiagnostic(
                            overlay_id=f"mk1-bottleneck:net-{nid}",
                            kind="mk1_pipe_bottleneck",
                            code="MK1_PIPE_BOTTLENECK",
                            severity="critical",
                            pipe_network_id=nid,
                            factory_id=factory_id,
                            factory_name=factory_name,
                            is_legacy=is_legacy,
                            fluid_item_class=fluid_cls,
                            fluid_item_name=fluid_name,
                            demand_m3_min=round(total_demand, 1),
                            min_cut_cap_m3_min=round(min_cut_cap, 1),
                            producer_ids=producer_ids,
                            backed_up_producer_ids=backed_up_ids,
                            min_producer_eff_pct=round(min_prod_eff, 1),
                            consumer_hops=consumer_hops,
                            entry_junction_id=entry_junc,
                            tail_junction_id=tail_junc,
                            bottleneck_pipe_ids=candidate_cut_mk1,
                            headlift_climb_m=0.0,
                            headlift_provided_m=0.0,
                            headlift_pump_pos_cm=None,
                            highlighted_pipe_ids=candidate_cut_mk1,
                            highlighted_pipe_role="mk1_bottleneck",
                            highlighted_actor_ids=sorted(
                                set(h["actor_id"] for h in starving_hops) | set(backed_up_ids)
                            ),
                            pos_m=pos_m,
                            title=title,
                            detail=detail,
                            diagnosis=diagnosis,
                            recommended_actions=actions,
                            summary=summary,
                        )
                    )
                    continue

        # ------------------------------------------------------------------
        # Priority 2: HEADLIFT_DEFICIT (liquids only, front machines starve too)
        # ------------------------------------------------------------------
        n_hops = len(consumer_hops)
        front_half = consumer_hops[: max(1, n_hops // 2)]
        front_avg_eff = sum(h["efficiency_pct"] for h in front_half) / len(front_half)

        if not _is_gas_fluid(catalog, fluid_cls):
            front_starving = [
                h for h in front_half if h["efficiency_pct"] < 95.0 and h["fluid_buffer_m3"] < 15.0
            ]
            if front_starving and front_avg_eff < 90.0:
                min_prod_z_m = min(p.pos_cm[2] / 100.0 for p, _ in producers)
                max_reachable_z_m = max(
                    (p.pos_cm[2] / 100.0) + BASE_PRODUCER_HEADLIFT_M for p, _ in producers
                )
                pumps = [
                    connectors_by_id[m]
                    for m in mems
                    if m in connectors_by_id
                    and connectors_by_id[m].short_class in PUMP_HEADLIFT_M
                ]
                # Iteratively propagate headlift through reachable pumps
                used_pumps: set[str] = set()
                changed = True
                while changed:
                    changed = False
                    for pm in pumps:
                        if pm.actor_id in used_pumps:
                            continue
                        pz_m = pm.pos_cm[2] / 100.0
                        if pz_m <= max_reachable_z_m + 2.0:
                            used_pumps.add(pm.actor_id)
                            hl = PUMP_HEADLIFT_M[pm.short_class]
                            if pz_m + hl > max_reachable_z_m:
                                max_reachable_z_m = pz_m + hl
                                changed = True

                max_cons_z_m = max(h["pos_cm"][2] / 100.0 for h in front_starving)
                if max_cons_z_m > max_reachable_z_m + 2.0:
                    climb_m = round(max_cons_z_m - min_prod_z_m, 1)
                    provided_m = round(max_reachable_z_m - min_prod_z_m, 1)
                    # Pick a climb pipe near the max_reachable_z elevation for the pump beacon
                    climb_pipes = [
                        pipes_by_id[pid]
                        for pid in all_net_pipe_ids
                        if (pipes_by_id[pid].pos_cm[2] / 100.0) >= min_prod_z_m
                    ]
                    best_pipe = (
                        min(
                            climb_pipes,
                            key=lambda p: abs((p.pos_cm[2] / 100.0) - (max_reachable_z_m - 2.0)),
                        )
                        if climb_pipes
                        else None
                    )
                    pump_pos_cm = (
                        best_pipe.pos_cm if best_pipe is not None else producers[0][0].pos_cm
                    )
                    fac_prefix = f"{factory_name}: " if factory_name else ""
                    title = (
                        f"{fac_prefix}Headlift deficit on {fluid_name} PipeNet #{nid}"
                    )
                    summary = (
                        f"{fluid_name} climbs {climb_m:.1f}m with only {provided_m:.1f}m headlift; "
                        f"front machines average {front_avg_eff:.0f}% while producers back up to {min_prod_eff:.0f}%."
                    )
                    detail = (
                        f"PipeNet #{nid} ({fluid_name}) rises {climb_m:.1f}m above source vs "
                        f"{provided_m:.1f}m available headlift (front consumers starving at {front_avg_eff:.1f}%)."
                    )
                    diagnosis = (
                        f"Consumers on PipeNet #{nid} sit {climb_m:.1f}m above the {fluid_name} source, "
                        f"exceeding the {provided_m:.1f}m of headlift provided by base extraction/pumps. "
                        f"Front-of-manifold machines are starving ({front_avg_eff:.1f}% avg) while the "
                        f"upstream producer is backed up at {min_prod_eff:.1f}%."
                    )
                    actions = [
                        f"Place a Pipeline Pump Mk.2 (50m headlift) on the vertical rise of PipeNet #{nid} below {max_reachable_z_m:.0f}m elevation.",
                        "Verify existing Pipeline Pumps are powered and oriented in the direction of flow.",
                    ]
                    diagnostics.append(
                        FluidNetworkDiagnostic(
                            overlay_id=f"headlift:net-{nid}",
                            kind="headlift_deficit",
                            code="HEADLIFT_DEFICIT",
                            severity="critical",
                            pipe_network_id=nid,
                            factory_id=factory_id,
                            factory_name=factory_name,
                            is_legacy=is_legacy,
                            fluid_item_class=fluid_cls,
                            fluid_item_name=fluid_name,
                            demand_m3_min=round(total_demand, 1),
                            min_cut_cap_m3_min=round(min_cut_cap, 1),
                            producer_ids=producer_ids,
                            backed_up_producer_ids=backed_up_ids,
                            min_producer_eff_pct=round(min_prod_eff, 1),
                            consumer_hops=consumer_hops,
                            entry_junction_id=entry_junc,
                            tail_junction_id=tail_junc,
                            bottleneck_pipe_ids=[],
                            headlift_climb_m=climb_m,
                            headlift_provided_m=provided_m,
                            headlift_pump_pos_cm=pump_pos_cm,
                            highlighted_pipe_ids=all_net_pipe_ids,
                            highlighted_pipe_role="headlift_climb",
                            highlighted_actor_ids=sorted(
                                set(h["actor_id"] for h in front_starving) | set(backed_up_ids)
                            ),
                            pos_m=pos_m,
                            title=title,
                            detail=detail,
                            diagnosis=diagnosis,
                            recommended_actions=actions,
                            summary=summary,
                        )
                    )
                    continue

        # ------------------------------------------------------------------
        # Priority 3: FLUID_MANIFOLD_SLOSHING
        # ------------------------------------------------------------------
        if n_hops < 4 or min_cut_cap <= 0.0:
            continue
        utilization_ratio = total_demand / min_cut_cap
        if utilization_ratio < 0.90:
            continue

        # Live runtime proof: front-full -> tail-dry gradient
        tail_slice = consumer_hops[max(n_hops // 2, n_hops - max(2, n_hops // 4)) :]
        tail_avg_eff = sum(h["efficiency_pct"] for h in tail_slice) / len(tail_slice)
        last_hop = consumer_hops[-1]
        tail_3_min_buf = min(h["fluid_buffer_m3"] for h in consumer_hops[-3:])
        has_dry_consumer = any(
            h["efficiency_pct"] < 95.0 and h["fluid_buffer_m3"] < 15.0 for h in consumer_hops
        )

        if not (
            front_avg_eff >= 95.0
            and last_hop["efficiency_pct"] < 95.0
            and tail_avg_eff < front_avg_eff - 5.0
            and (has_dry_consumer or tail_3_min_buf < 25.0)
        ):
            continue

        # Dead-end topology check: single edge-disjoint path from producers to tail junction
        tail_target = tail_junc or last_c_id
        disjoint_paths = _edge_disjoint_path_count(mems, pipe_adj, producer_ids, tail_target)
        if disjoint_paths != 1:
            continue

        starving_tail = [h for h in consumer_hops if h["efficiency_pct"] < 95.0]
        worst_eff = min(h["efficiency_pct"] for h in starving_tail)
        best_starving_eff = max(h["efficiency_pct"] for h in starving_tail)
        starving_recipes = Counter(h["recipe_name"] for h in starving_tail if h.get("recipe_name"))
        top_recipe = starving_recipes.most_common(1)[0][0] if starving_recipes else "consumers"

        multi_extractor = len(producers) > 1
        prod_label = (
            f"{len(producers)} upstream extractors (lowest {min_prod_eff:.0f}%)"
            if multi_extractor
            else f"Upstream extractor is backed up at {min_prod_eff:.0f}%"
        )
        fac_prefix = f"{factory_name}: " if factory_name else ""
        pipe_tier_lbl = "Mk.2" if min_cut_cap >= 550.0 else "Mk.1"
        title = f"{fac_prefix}{fluid_name} manifold sloshing (PipeNet #{nid})"
        summary = (
            f"{prod_label} while the last {len(starving_tail)} {top_recipe} machine(s) starve "
            f"({worst_eff:.0f} to {best_starving_eff:.0f}%). Demand matches pipe cap "
            f"({total_demand:.0f}/{min_cut_cap:.0f} m3/min), indicating dead-end {pipe_tier_lbl} sloshing."
        )
        detail = (
            f"PipeNet #{nid} ({fluid_name}): {total_demand:.0f}/{min_cut_cap:.0f} m3/min dead-end "
            f"manifold ({n_hops} machines); front {front_avg_eff:.0f}% -> tail {last_hop['efficiency_pct']:.0f}%, "
            f"source backed up at {min_prod_eff:.1f}%."
        )
        diagnosis = (
            f"{prod_label} while the last {len(starving_tail)} {top_recipe} machine(s) starve "
            f"({worst_eff:.0f}% to {best_starving_eff:.0f}%, tail fluid buffer {last_hop['fluid_buffer_m3']:.1f} m3). "
            f"Total capacity matches demand ({total_demand:.0f}/{min_cut_cap:.0f} m3/min on a single dead-end "
            f"{pipe_tier_lbl} trunk), confirming dead-end pipe sloshing rather than a {fluid_name} shortage."
        )
        actions = [
            (
                f"Place a Pipeline Junction before machine #1 on PipeNet #{nid} and run a second {pipe_tier_lbl} "
                "pipe to connect into the dead-end tail junction so the manifold feeds from both ends."
            ),
            (
                f"Because PipeNet #{nid} merges {len(producers)} extractors into one {min_cut_cap:.0f} m3/min trunk, "
                "alternatively split them into two separate pipes feeding opposite ends of the manifold."
                if multi_extractor
                else "Keep the loop-back pipe level or slightly elevated above machine inputs to dampen slosh waves."
            ),
            "Pause the consuming machines for ~10 seconds after connecting the loop so the pipe manifold primes to 100%.",
        ]

        hl_actors = [h["actor_id"] for h in consumer_hops] + list(producer_ids)
        if entry_junc:
            hl_actors.append(entry_junc)
        if tail_junc:
            hl_actors.append(tail_junc)

        diagnostics.append(
            FluidNetworkDiagnostic(
                overlay_id=f"sloshing:net-{nid}",
                kind="fluid_sloshing",
                code="FLUID_MANIFOLD_SLOSHING",
                severity="warning" if len(starving_tail) < 4 else "critical",
                pipe_network_id=nid,
                factory_id=factory_id,
                factory_name=factory_name,
                is_legacy=is_legacy,
                fluid_item_class=fluid_cls,
                fluid_item_name=fluid_name,
                demand_m3_min=round(total_demand, 1),
                min_cut_cap_m3_min=round(min_cut_cap, 1),
                producer_ids=producer_ids,
                backed_up_producer_ids=backed_up_ids,
                min_producer_eff_pct=round(min_prod_eff, 1),
                consumer_hops=consumer_hops,
                entry_junction_id=entry_junc,
                tail_junction_id=tail_junc,
                bottleneck_pipe_ids=[],
                headlift_climb_m=0.0,
                headlift_provided_m=0.0,
                headlift_pump_pos_cm=None,
                highlighted_pipe_ids=active_net_pipe_ids,
                highlighted_pipe_role="near_cap_trunk",
                highlighted_actor_ids=sorted(set(hl_actors)),
                pos_m=pos_m,
                title=title,
                detail=detail,
                diagnosis=diagnosis,
                recommended_actions=actions,
                summary=summary,
            )
        )

    return diagnostics


# ---------------------------------------------------------------------------
# Diagnostic 2: Isolated / Dead-Circuit Fuel-Burning Generators + Fuel Budget
# ---------------------------------------------------------------------------


def _compute_factory_feedstock_capped_fuel_budget(
    fac: Any,
    fuel_cls: str,
    buildings_by_id: dict[str, FactoryBuildingData],
    catalog: GameCatalog,
    extracted: Any | None,
) -> float | None:
    """Compute max fuel/min produced inside `fac`, capping stages by upstream internal feedstock.

    Returns None when this factory has no internal fuel-producing recipes (e.g. a Coal power plant
    fed directly by external Miners).
    """
    # Collect production machines in this factory grouped by recipe_class
    machines = list(getattr(fac, "machines", None) or [])
    stage_clocks: dict[str, float] = defaultdict(float)
    stage_boost_clocks: dict[str, float] = defaultdict(float)

    for m in machines:
        b = buildings_by_id.get(m.actor_id)
        if b is None or b.category != "production" or b.is_production_paused or not b.recipe_class:
            continue
        rshort = short_class_name(b.recipe_class)
        if rshort not in catalog.recipes:
            continue
        clk = max(0.0, float(b.current_potential))
        boost = max(1.0, float(b.current_production_boost))
        stage_clocks[rshort] += clk
        stage_boost_clocks[rshort] += clk * boost

    if not stage_clocks:
        return None

    # Check if any recipe in this factory produces fuel_cls
    produces_fuel = False
    stage_nameplate_in: dict[str, dict[str, float]] = {}
    stage_nameplate_out: dict[str, dict[str, float]] = {}

    for rshort, clk_sum in stage_clocks.items():
        rec = catalog.recipes[rshort]
        bclk_sum = stage_boost_clocks[rshort]
        ins: dict[str, float] = {}
        outs: dict[str, float] = {}
        for ing in rec.get("ingredients", []):
            ic = str(ing.get("item_class", ""))
            if ic:
                ins[ic] = ins.get(ic, 0.0) + float(ing.get("per_min", 0.0)) * clk_sum
        for prod in rec.get("products", []):
            ic = str(prod.get("item_class", ""))
            if ic:
                outs[ic] = outs.get(ic, 0.0) + float(prod.get("per_min", 0.0)) * bclk_sum
                if ic == fuel_cls:
                    produces_fuel = True
        stage_nameplate_in[rshort] = ins
        stage_nameplate_out[rshort] = outs

    if not produces_fuel:
        return None

    # Identify items imported via serving unload train stations (not constrained by internal production)
    imported_items: set[str] = set()
    if extracted is not None:
        stations_by_id = getattr(extracted, "stations_by_id", {}) or {}
        platforms_by_id = getattr(extracted, "platforms_by_id", {}) or {}
        for sid in getattr(fac, "serving_stations", None) or []:
            st = stations_by_id.get(sid)
            if st is None:
                continue
            for pid in getattr(st, "platform_chain", None) or []:
                plat = platforms_by_id.get(pid)
                if plat is not None and plat.is_in_load_mode is False:
                    for inv in plat.inventory:
                        imported_items.add(inv.item_short_class)

    # Identify items produced internally by at least one recipe stage
    internally_produced_items: set[str] = set()
    for outs in stage_nameplate_out.values():
        internally_produced_items.update(outs.keys())

    # Iterative feedstock bottleneck propagation across internal recipe stages
    stage_scale: dict[str, float] = {r: 1.0 for r in stage_clocks}
    for _ in range(4):
        # Total available internal production per item under current scales
        avail: dict[str, float] = defaultdict(float)
        demand: dict[str, float] = defaultdict(float)
        for rshort, sc in stage_scale.items():
            for ic, rate in stage_nameplate_out[rshort].items():
                avail[ic] += rate * sc
            for ic, rate in stage_nameplate_in[rshort].items():
                demand[ic] += rate

        next_scale: dict[str, float] = {}
        for rshort in stage_clocks:
            sc = 1.0
            for ic, req in stage_nameplate_in[rshort].items():
                if req <= 0.0:
                    continue
                if ic in _RAW_RESOURCE_CLASSES or ic in imported_items:
                    continue
                if ic not in internally_produced_items:
                    continue
                tot_dem = demand.get(ic, 0.0)
                if tot_dem > 0.0:
                    sc = min(sc, avail.get(ic, 0.0) / tot_dem)
            next_scale[rshort] = max(0.0, min(1.0, sc))
        stage_scale = next_scale

    total_fuel_max = sum(
        stage_nameplate_out[rshort].get(fuel_cls, 0.0) * stage_scale[rshort]
        for rshort in stage_clocks
    )
    return round(total_fuel_max, 2)


def analyze_isolated_generators(
    *,
    buildings: list[FactoryBuildingData],
    buildings_by_id: dict[str, FactoryBuildingData],
    pipe_connections: list[PipeConnectionData],
    pipe_networks: list[PipeNetworkData],
    pipes_by_id: dict[str, PipeData],
    power_info_by_id: dict[str, PowerInfoData],
    power_info_by_outer: dict[str, PowerInfoData],
    power_result: Any | None,
    factories_result: Any | None,
    catalog: GameCatalog,
) -> list[IsolatedGeneratorSiteDiagnostic]:
    """Detect continuous-burn generators burning fuel on 0 MW isolated circuits, grouped by factory."""
    if power_result is None:
        return []

    power_resp = getattr(power_result, "response", None)
    circuits = list(getattr(power_resp, "circuits", None) or []) if power_resp is not None else []
    if not circuits:
        return []

    actor_to_circuit: dict[str, int] = dict(getattr(power_result, "actor_to_circuit", None) or {})
    primary_cid = getattr(power_result, "primary_circuit_id", None)
    if primary_cid is None:
        primary_circ = max(
            circuits,
            key=lambda c: (c.max_consumption_mw, c.consumption_mw, c.capacity_mw, -c.circuit_id),
        )
        primary_cid = primary_circ.circuit_id

    dead_circuit_ids: set[int] = set(getattr(power_result, "dead_circuit_ids", None) or set())
    if not dead_circuit_ids:
        dead_circuit_ids = {
            c.circuit_id
            for c in circuits
            if c.consumption_mw == 0.0 and c.max_consumption_mw == 0.0 and c.circuit_id != primary_cid
        }
    if not dead_circuit_ids:
        return []

    # Map actor_id -> pipe network IDs and pipe_network_id -> pipe actor IDs
    actor_to_nets: dict[str, set[int]] = defaultdict(set)
    net_to_pipes: dict[int, list[str]] = defaultdict(list)
    for pn in pipe_networks:
        for ref in pn.integrant_refs:
            outer = ref.rsplit(".", 1)[0] if "." in ref else ref
            if outer:
                actor_to_nets[outer].add(pn.pipe_network_id)
                if outer in pipes_by_id:
                    net_to_pipes[pn.pipe_network_id].append(outer)
    for pc in pipe_connections:
        if pc.pipe_network_id is not None and pc.outer_path:
            actor_to_nets[pc.outer_path].add(pc.pipe_network_id)
            if pc.outer_path in pipes_by_id:
                net_to_pipes[pc.pipe_network_id].append(pc.outer_path)
    for nid in net_to_pipes:
        net_to_pipes[nid] = sorted(set(net_to_pipes[nid]))

    machine_to_factory: dict[str, str] = (
        dict(getattr(factories_result, "machine_to_factory", None) or {})
        if factories_result is not None
        else {}
    )
    all_factories = (
        list(
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "factories", None)
            or []
        )
        if factories_result is not None
        else []
    )
    fac_by_id: dict[str, Any] = {f.factory_id: f for f in all_factories}
    extracted = getattr(factories_result, "extracted", None) if factories_result is not None else None

    # Group continuous-burn generators by parent factory
    gens_by_factory: dict[str, list[FactoryBuildingData]] = defaultdict(list)
    for b in buildings:
        if b.category != "generator" or b.is_production_paused:
            continue
        if b.short_class not in CONTINUOUS_BURN_GENERATOR_CLASSES:
            continue
        fid = machine_to_factory.get(b.actor_id)
        if not fid:
            # Fallback synthetic group by circuit ID if outside any clustered factory
            cid = actor_to_circuit.get(b.actor_id)
            if cid in dead_circuit_ids:
                fid = f"isolated-circuit-{cid}"
            else:
                continue
        gens_by_factory[fid].append(b)

    results: list[IsolatedGeneratorSiteDiagnostic] = []

    for fid in sorted(gens_by_factory):
        site_gens = gens_by_factory[fid]
        isolated_gens: list[FactoryBuildingData] = []
        isolated_burning: list[FactoryBuildingData] = []
        main_grid_gens: list[FactoryBuildingData] = []
        starved_main_gens: list[FactoryBuildingData] = []

        gen_eff: dict[str, float] = {}
        gen_live_mw: dict[str, float] = {}
        gen_rated_mw: dict[str, float] = {}
        gen_circuit: dict[str, int] = {}

        for g in site_gens:
            cid = actor_to_circuit.get(g.actor_id)
            pi = (
                power_info_by_id.get(g.power_info)
                if g.power_info
                else power_info_by_outer.get(g.actor_id)
            )
            live_mw = (
                (float(pi.base_production) + float(pi.dynamic_production_capacity))
                if pi is not None
                else 0.0
            )
            eff = _machine_eff_pct(g)
            rated = _generator_rated_mw(g, catalog)
            gen_eff[g.actor_id] = eff
            gen_live_mw[g.actor_id] = live_mw
            gen_rated_mw[g.actor_id] = rated
            if cid is not None:
                gen_circuit[g.actor_id] = cid

            if cid in dead_circuit_ids:
                isolated_gens.append(g)
                is_burning = bool(g.is_producing or live_mw > 0.0 or eff > 0.0)
                if is_burning:
                    isolated_burning.append(g)
            elif cid == primary_cid:
                main_grid_gens.append(g)
                if eff < 95.0 or not g.has_fuel_cached or live_mw <= 0.0:
                    starved_main_gens.append(g)

        if not isolated_burning:
            continue

        # Scope fuel budget to the dominant generator class among isolated burning generators
        dom_gen_cls = Counter(g.short_class for g in isolated_burning).most_common(1)[0][0]
        same_cls_gens = [g for g in site_gens if g.short_class == dom_gen_cls]
        same_cls_main = [g for g in main_grid_gens if g.short_class == dom_gen_cls]
        same_cls_starved_main = [g for g in starved_main_gens if g.short_class == dom_gen_cls]
        same_cls_isolated = [g for g in isolated_gens if g.short_class == dom_gen_cls]
        same_cls_burning = [g for g in isolated_burning if g.short_class == dom_gen_cls]

        # Resolve fuel item class and per-generator consumption
        fuel_cls: str | None = None
        for g in same_cls_burning + same_cls_gens:
            if g.current_fuel_class:
                fuel_cls = short_class_name(g.current_fuel_class)
                break
            if g.input_inventory:
                fuel_cls = g.input_inventory[0].item_short_class
                break
        if not fuel_cls:
            fuel_cls = _GEN_FALLBACK_FUEL_CLASS.get(dom_gen_cls, "Desc_LiquidFuel_C")
        fuel_name = _lookup_item_name(catalog, fuel_cls)
        is_fluid_fuel = catalog.is_fluid(fuel_cls)
        fuel_unit = "m3/min" if is_fluid_fuel else "/min"

        per_gen_rates = [_generator_fuel_rate_per_min(g, catalog, fuel_cls) for g in same_cls_gens]
        fuel_per_gen = (
            round(sum(per_gen_rates) / len(per_gen_rates), 2)
            if per_gen_rates
            else _GEN_FALLBACK_FUEL_RATE.get(dom_gen_cls, 20.0)
        )
        if fuel_per_gen <= 0.0:
            fuel_per_gen = _GEN_FALLBACK_FUEL_RATE.get(dom_gen_cls, 20.0)

        fac = fac_by_id.get(fid)
        fname = str(getattr(fac, "name", fid)) if fac is not None else fid
        is_legacy = bool(getattr(fac, "is_legacy", False)) if fac is not None else False

        total_built_gens = len(same_cls_gens)
        capped_fuel_per_min = (
            _compute_factory_feedstock_capped_fuel_budget(
                fac, fuel_cls, buildings_by_id, catalog, extracted
            )
            if fac is not None
            else None
        )

        if capped_fuel_per_min is not None and capped_fuel_per_min > 0.0:
            max_fuel_per_min = capped_fuel_per_min
            max_supported_gens = int(math.floor((max_fuel_per_min + 1e-6) / fuel_per_gen))
        else:
            # No local fuel-producing recipes (e.g. Coal plant fed by miners): treat built count as supported
            max_supported_gens = total_built_gens
            max_fuel_per_min = round(total_built_gens * fuel_per_gen, 2)

        excess_gens = max(0, total_built_gens - max_supported_gens)
        isolated_count = len(same_cls_isolated)
        dismantle_count = min(excess_gens, isolated_count)
        wire_count = isolated_count - dismantle_count

        # Calculate wasted fuel/min and wasted MW across burning isolated generators
        wasted_fuel = 0.0
        wasted_mw = 0.0
        for g in same_cls_burning:
            g_rate = _generator_fuel_rate_per_min(g, catalog, fuel_cls)
            eff_ratio = gen_eff[g.actor_id] / 100.0
            burn_factor = (
                eff_ratio
                if eff_ratio > 0.0
                else (1.0 if (g.is_producing or gen_live_mw[g.actor_id] > 0.0) else 0.0)
            )
            wasted_fuel += g_rate * burn_factor
            wasted_mw += gen_rated_mw[g.actor_id]

        # Shared pipe networks between isolated generators and main-grid generators
        iso_nets: set[int] = set()
        for g in same_cls_isolated:
            iso_nets.update(actor_to_nets.get(g.actor_id, set()))
        main_nets: set[int] = set()
        for g in same_cls_main:
            main_nets.update(actor_to_nets.get(g.actor_id, set()))
        shared_nets = sorted(iso_nets & main_nets)
        shared_pipe_ids: list[str] = []
        for nid in shared_nets:
            shared_pipe_ids.extend(net_to_pipes.get(nid, []))
        shared_pipe_ids = sorted(set(shared_pipe_ids))

        site_dead_cids = sorted({gen_circuit[g.actor_id] for g in same_cls_isolated if g.actor_id in gen_circuit})

        # Deterministically choose outermost / lowest-efficiency isolated gens to dismantle first
        cx_cm = sum(g.pos_cm[0] for g in same_cls_gens) / len(same_cls_gens)
        cy_cm = sum(g.pos_cm[1] for g in same_cls_gens) / len(same_cls_gens)

        ordered_isolated = sorted(
            same_cls_isolated,
            key=lambda g: (
                gen_eff[g.actor_id],
                -math.hypot(g.pos_cm[0] - cx_cm, g.pos_cm[1] - cy_cm),
                g.actor_id,
            ),
        )
        dismantle_gen_ids = [g.actor_id for g in ordered_isolated[:dismantle_count]]
        wire_gen_ids = [g.actor_id for g in ordered_isolated[dismantle_count:]]

        budget = GeneratorSiteFuelBudget(
            max_fuel_per_min=round(max_fuel_per_min, 2),
            fuel_item_name=fuel_name,
            fuel_per_gen_per_min=round(fuel_per_gen, 2),
            max_supported_gens=max_supported_gens,
            total_built_gens=total_built_gens,
            main_grid_gens=len(same_cls_main),
            starved_main_grid_gens=len(same_cls_starved_main),
            isolated_gens=isolated_count,
            isolated_burning_gens=len(same_cls_burning),
            excess_gens=excess_gens,
            dismantle_count=dismantle_count,
            wire_count=wire_count,
            wasted_fuel_per_min=round(wasted_fuel, 2),
            wasted_capacity_mw=round(wasted_mw, 2),
            shared_pipe_network_ids=shared_nets,
            dead_circuit_ids=site_dead_cids,
        )

        # Build clear, actionable alert copy (ZERO em-dashes!)
        dead_cids_str = ", ".join(f"#{c}" for c in site_dead_cids)
        b_name = catalog.buildings.get(dom_gen_cls, {}).get("display_name", dom_gen_cls)
        if dismantle_count > 0 and wire_count > 0:
            action_phrase = (
                f"Dismantle or unpipe {dismantle_count} extra generator(s) and wire "
                f"{wire_count} to main grid #{primary_cid}."
            )
        elif dismantle_count > 0:
            action_phrase = (
                f"Dismantle or unpipe all {dismantle_count} excess generator(s) to stop fuel theft."
            )
        else:
            action_phrase = (
                f"Wire all {wire_count} isolated generator(s) to main grid #{primary_cid}."
            )

        theft_clause = (
            f" They share PipeNet {', '.join(f'#{n}' for n in shared_nets)} with "
            f"{len(same_cls_starved_main)} starved main-grid generator(s)."
            if shared_nets and same_cls_starved_main
            else ""
        )

        title = (
            f"{fname}: {len(same_cls_burning)} {b_name}(s) burning {fuel_name} on dead circuit(s) {dead_cids_str}"
        )
        summary = (
            f"Wasting {wasted_fuel:.1f} {fuel_name} {fuel_unit} ({wasted_mw:.0f} MW capacity) into 0 MW load. "
            f"Fuel budget: {total_built_gens} built vs {max_supported_gens} supported "
            f"({excess_gens} excess). {action_phrase}"
        )
        detail = (
            f"{len(same_cls_burning)}/{isolated_count} isolated generator(s) on dead circuit(s) {dead_cids_str} "
            f"burn {wasted_fuel:.1f} {fuel_name} {fuel_unit} ({wasted_mw:.0f} MW) into 0 MW load. {action_phrase}"
        )
        diagnosis = (
            f"{len(same_cls_burning)} {b_name}(s) in {fname} are actively burning "
            f"{wasted_fuel:.1f} {fuel_name} {fuel_unit} ({wasted_mw:.0f} MW rated capacity) on dead/isolated "
            f"circuit(s) {dead_cids_str} with 0 MW connected load.{theft_clause} "
            f"Feedstock-capped site fuel budget is {max_fuel_per_min:.0f} {fuel_name} {fuel_unit} "
            f"(supports {max_supported_gens} generators vs {total_built_gens} built, {excess_gens} excess)."
        )

        actions: list[str] = []
        if dismantle_count > 0:
            actions.append(
                f"Dismantle or disconnect fuel pipes from the {dismantle_count} highlighted excess generator(s) "
                f"so their {fuel_name} stays available for main-grid generators."
            )
        if wire_count > 0:
            wire_mw = sum(gen_rated_mw.get(gid, 0.0) for gid in wire_gen_ids)
            actions.append(
                f"Connect the {wire_count} highlighted isolated generator(s) to the nearest main-grid Power Pole "
                f"(Circuit #{primary_cid}) to recover +{wire_mw:.0f} MW of generation capacity."
            )
        if shared_nets and same_cls_starved_main:
            actions.append(
                f"Verify the {len(same_cls_starved_main)} starved main-grid generator(s) on shared PipeNet "
                f"{', '.join(f'#{n}' for n in shared_nets)} recover to 100% once fuel theft stops."
            )

        # Position centroid of isolated generators
        ix = sum(g.pos_cm[0] for g in same_cls_isolated) / len(same_cls_isolated)
        iy = sum(g.pos_cm[1] for g in same_cls_isolated) / len(same_cls_isolated)
        iz = sum(g.pos_cm[2] for g in same_cls_isolated) / len(same_cls_isolated)
        ux, uy, uz = unreal_cm_to_m((ix, iy, iz))
        pos_m = Vec3M(x=round(ux, 2), y=round(uy, 2), z=round(uz, 2))

        severity: AlertSeverity = (
            "critical" if (wasted_mw >= 1000.0 or (shared_nets and len(same_cls_starved_main) >= 5)) else "warning"
        )

        results.append(
            IsolatedGeneratorSiteDiagnostic(
                overlay_id=f"dead-gens:{fid}",
                factory_id=fid,
                factory_name=fname,
                is_legacy=is_legacy,
                severity=severity,
                primary_circuit_id=primary_cid,
                fuel_budget=budget,
                isolated_gen_ids=[g.actor_id for g in ordered_isolated],
                dismantle_gen_ids=dismantle_gen_ids,
                wire_gen_ids=wire_gen_ids,
                starved_main_gen_ids=[g.actor_id for g in same_cls_starved_main],
                shared_pipe_ids=shared_pipe_ids,
                gen_circuit_by_id={g.actor_id: gen_circuit[g.actor_id] for g in ordered_isolated if g.actor_id in gen_circuit},
                gen_rated_mw_by_id={g.actor_id: gen_rated_mw[g.actor_id] for g in ordered_isolated},
                pos_m=pos_m,
                title=title,
                detail=detail,
                diagnosis=diagnosis,
                recommended_actions=actions,
                summary=summary,
            )
        )

    return results


# ---------------------------------------------------------------------------
# Combined Entrypoint (Cached per factories_result + power_result pair)
# ---------------------------------------------------------------------------


def analyze_fluid_and_power_diagnostics(
    factories_result: Any | None,
    power_result: Any | None,
    *,
    catalog: GameCatalog | None = None,
    use_cache: bool = True,
) -> FluidPowerDiagnosticsResult:
    """Run Diagnostic 1 (Fluid networks) and Diagnostic 2 (Isolated burning generators)."""
    if factories_result is None:
        return FluidPowerDiagnosticsResult()

    cache_key = (id(factories_result), id(power_result))
    if use_cache and cache_key in _DIAG_CACHE:
        return _DIAG_CACHE[cache_key]

    extracted = getattr(factories_result, "extracted", None)
    if extracted is None:
        return FluidPowerDiagnosticsResult()

    cat = catalog or get_catalog()

    all_factories = list(
        getattr(factories_result, "all_factories", None)
        or getattr(factories_result, "factories", None)
        or []
    )
    factory_meta_by_id: dict[str, tuple[str, bool]] = {
        f.factory_id: (str(f.name), bool(getattr(f, "is_legacy", False)))
        for f in all_factories
    }
    machine_to_factory = dict(getattr(factories_result, "machine_to_factory", None) or {})
    unpowered_ids = set(getattr(factories_result, "unpowered_machine_ids", None) or set())
    if power_result is not None:
        unpowered_ids.update(getattr(power_result, "unpowered_actor_ids", None) or set())

    fluid_diags = analyze_fluid_networks(
        buildings_by_id=extracted.buildings_by_id,
        pipes=extracted.pipes,
        pipes_by_id=extracted.pipes_by_id,
        pipe_networks=extracted.pipe_networks,
        pipe_connections=extracted.pipe_connections,
        connectors=extracted.connectors,
        connectors_by_id=extracted.connectors_by_id,
        catalog=cat,
        machine_to_factory=machine_to_factory,
        factory_meta_by_id=factory_meta_by_id,
        unpowered_actor_ids=unpowered_ids,
    )

    isolated_sites = analyze_isolated_generators(
        buildings=extracted.buildings,
        buildings_by_id=extracted.buildings_by_id,
        pipe_connections=extracted.pipe_connections,
        pipe_networks=extracted.pipe_networks,
        pipes_by_id=extracted.pipes_by_id,
        power_info_by_id=extracted.power_info_by_id,
        power_info_by_outer=extracted.power_info_by_outer,
        power_result=power_result,
        factories_result=factories_result,
        catalog=cat,
    )

    fluid_by_fac: dict[str, list[FluidNetworkDiagnostic]] = defaultdict(list)
    nets_by_fac: dict[str, set[int]] = defaultdict(set)
    for d in fluid_diags:
        if d.factory_id:
            fluid_by_fac[d.factory_id].append(d)
            nets_by_fac[d.factory_id].add(d.pipe_network_id)

    isolated_by_fac: dict[str, list[IsolatedGeneratorSiteDiagnostic]] = defaultdict(list)
    for s in isolated_sites:
        isolated_by_fac[s.factory_id].append(s)
        for nid in s.fuel_budget.shared_pipe_network_ids:
            nets_by_fac[s.factory_id].add(nid)

    res = FluidPowerDiagnosticsResult(
        fluid_diagnostics=fluid_diags,
        isolated_generator_sites=isolated_sites,
        fluid_by_factory=dict(fluid_by_fac),
        isolated_by_factory=dict(isolated_by_fac),
        affected_pipe_networks_by_factory=dict(nets_by_fac),
    )

    if use_cache:
        if len(_DIAG_CACHE) >= _DIAG_CACHE_MAX:
            _DIAG_CACHE.clear()
        _DIAG_CACHE[cache_key] = res

    return res


# ---------------------------------------------------------------------------
# 3D Fix Overlay Synthesis
# ---------------------------------------------------------------------------


def _cm_to_local_three(
    pos_cm: tuple[float, float, float],
    origin_three: tuple[float, float, float],
    y_offset: float = 0.0,
) -> Vec3M:
    t = unreal_to_three_pos(pos_cm)
    return Vec3M(
        x=round(t[0] - origin_three[0], 3),
        y=round(t[1] - origin_three[1] + y_offset, 3),
        z=round(t[2] - origin_three[2], 3),
    )


def _build_arch_polyline(
    start: Vec3M,
    end: Vec3M,
    arch_top_y: float,
    num_points: int = 7,
) -> list[Vec3M]:
    """Build a smooth parabolic arch polyline between start and end peaking at arch_top_y."""
    pts: list[Vec3M] = []
    n = max(3, num_points)
    for i in range(n):
        t = i / (n - 1)
        x = start.x + (end.x - start.x) * t
        z = start.z + (end.z - start.z) * t
        base_y = start.y + (end.y - start.y) * t
        bump = max(0.0, arch_top_y - base_y) * (4.0 * t * (1.0 - t))
        pts.append(Vec3M(x=round(x, 3), y=round(base_y + bump, 3), z=round(z, 3)))
    return pts


def _find_nearest_main_grid_target(
    gen_pos_cm: tuple[float, float, float],
    primary_cid: int | None,
    *,
    world: Any | None,
    power_result: Any | None,
    main_grid_pole_positions: list[tuple[str, tuple[float, float, float]]],
    factory_main_buildings: list[tuple[str, tuple[float, float, float]]],
) -> tuple[str | None, tuple[float, float, float] | None]:
    """Find nearest main-grid power pole (or fallback main-grid building) to a generator."""
    best_id: str | None = None
    best_pos: tuple[float, float, float] | None = None
    best_dist = float("inf")

    for aid, pos_cm in main_grid_pole_positions:
        d = math.dist(gen_pos_cm, pos_cm)
        if d < best_dist:
            best_dist = d
            best_id = aid
            best_pos = pos_cm

    # If a pole is within 120m (12000 cm), prefer it; else check wired main-grid buildings
    if best_pos is not None and best_dist <= 12000.0:
        return best_id, best_pos

    for aid, pos_cm in factory_main_buildings:
        d = math.dist(gen_pos_cm, pos_cm)
        if d < best_dist:
            best_dist = d
            best_id = aid
            best_pos = pos_cm

    return best_id, best_pos


def build_manifold_heat_strip(diag: FluidNetworkDiagnostic) -> list[ManifoldHeatStripItem]:
    """Build compact hop-ordered heat strip items for AlertItem."""
    return [
        ManifoldHeatStripItem(
            actor_id=h["actor_id"],
            hop_index=int(h["hop_index"]),
            recipe_name=h.get("recipe_name"),
            efficiency_pct=round(float(h["efficiency_pct"]), 1),
            fluid_buffer_m3=round(float(h["fluid_buffer_m3"]), 2),
        )
        for h in diag.consumer_hops
    ]


def build_fix_overlays_for_factory(
    diagnostics: FluidPowerDiagnosticsResult,
    factory_id: str,
    origin_m: Vec3M,
    *,
    world: Any | None = None,
    extracted: Any | None = None,
    power_result: Any | None = None,
    spline_ids_in_layout: set[str] | None = None,
    instance_ids_in_layout: set[str] | None = None,
) -> list[DiagnosticFixOverlay3D]:
    """Synthesize Three.js local-coordinate DiagnosticFixOverlay3D items for a factory."""
    origin_three = (origin_m.x, origin_m.z, origin_m.y)
    overlays: list[DiagnosticFixOverlay3D] = []

    buildings_by_id: dict[str, FactoryBuildingData] = (
        getattr(extracted, "buildings_by_id", {}) or {}
        if extracted is not None
        else {}
    )
    connectors_by_id: dict[str, ConduitConnectorData] = (
        getattr(extracted, "connectors_by_id", {}) or {}
        if extracted is not None
        else {}
    )
    pipes_by_id: dict[str, PipeData] = (
        getattr(extracted, "pipes_by_id", {}) or {}
        if extracted is not None
        else {}
    )

    # 1. Fluid Diagnostics Overlays (Sloshing, Mk.1 Bottleneck, Headlift Deficit)
    for d in diagnostics.fluid_by_factory.get(factory_id, []):
        hops_3d = [
            ManifoldMachineHop3D(
                actor_id=h["actor_id"],
                hop_index=int(h["hop_index"]),
                recipe_name=h.get("recipe_name"),
                efficiency_pct=round(float(h["efficiency_pct"]), 1),
                fluid_buffer_m3=round(float(h["fluid_buffer_m3"]), 2),
                pos_local_m=_cm_to_local_three(h["pos_cm"], origin_three),
            )
            for h in d.consumer_hops
        ]

        # Prefer highlighted pipes actually rendered in the 3D layout; fallback to full set
        hl_pipes = list(d.highlighted_pipe_ids)
        if spline_ids_in_layout:
            in_layout = [pid for pid in hl_pipes if pid in spline_ids_in_layout]
            if in_layout:
                hl_pipes = in_layout

        beacons: list[FixBeacon3D] = []
        guide_lines: list[FixGuideLine3D] = []
        steps: list[FixStep3D] = []

        if d.kind == "fluid_sloshing":
            entry_pos_cm = (
                connectors_by_id[d.entry_junction_id].pos_cm
                if (d.entry_junction_id and d.entry_junction_id in connectors_by_id)
                else d.consumer_hops[0]["pos_cm"]
            )
            tail_pos_cm = (
                connectors_by_id[d.tail_junction_id].pos_cm
                if (d.tail_junction_id and d.tail_junction_id in connectors_by_id)
                else d.consumer_hops[-1]["pos_cm"]
            )
            entry_local = _cm_to_local_three(entry_pos_cm, origin_three, y_offset=2.0)
            tail_local = _cm_to_local_three(tail_pos_cm, origin_three, y_offset=2.0)

            beacons.append(
                FixBeacon3D(
                    beacon_id=f"beacon-entry-net-{d.pipe_network_id}",
                    actor_id=d.entry_junction_id,
                    pos_local_m=entry_local,
                    label="1. Split Mk.2 pipe here",
                    sublabel=f"Feed entry ({d.demand_m3_min:.0f}/{d.min_cut_cap_m3_min:.0f} m3/min)",
                    role="entry_junction",
                    step_number=1,
                )
            )
            last_hop = d.consumer_hops[-1]
            beacons.append(
                FixBeacon3D(
                    beacon_id=f"beacon-tail-net-{d.pipe_network_id}",
                    actor_id=d.tail_junction_id,
                    pos_local_m=tail_local,
                    label="2. Connect loop-back here",
                    sublabel=f"Dead-end tail (hop #{last_hop['hop_index']} at {last_hop['efficiency_pct']:.0f}%)",
                    role="tail_junction",
                    step_number=2,
                )
            )

            # Optional backed_up_extractor beacon if producer is rendered inside factory 3D bounds
            for pid in d.backed_up_producer_ids[:1]:
                if instance_ids_in_layout is None or pid in instance_ids_in_layout:
                    p_bldg = buildings_by_id.get(pid)
                    if p_bldg is not None:
                        p_eff = _machine_eff_pct(p_bldg)
                        beacons.append(
                            FixBeacon3D(
                                beacon_id=f"beacon-ext-net-{d.pipe_network_id}",
                                actor_id=pid,
                                pos_local_m=_cm_to_local_three(p_bldg.pos_cm, origin_three, y_offset=6.0),
                                label=f"Backed up at {p_eff:.0f}%",
                                sublabel=f"PipeNet #{d.pipe_network_id} {d.fluid_item_name}",
                                role="backed_up_extractor",
                                step_number=None,
                            )
                        )

            manifold_top_y = max((h.pos_local_m.y for h in hops_3d), default=0.0)
            arch_top_y = max(manifold_top_y + 4.0, entry_local.y + 4.0, tail_local.y + 4.0)
            bypass_label = (
                "Loop Mk.2 pipe (or run 2nd extractor line to tail)"
                if len(d.producer_ids) > 1
                else "Suggested Mk.2 Loop-Back Pipe"
            )
            guide_lines.append(
                FixGuideLine3D(
                    line_id=f"bypass-net-{d.pipe_network_id}",
                    kind="bypass_pipe",
                    label=bypass_label,
                    points_local_m=_build_arch_polyline(entry_local, tail_local, arch_top_y, num_points=7),
                )
            )

            starving_3d = [h for h in hops_3d if h.efficiency_pct < 95.0] or hops_3d[-3:]
            tail_mid = Vec3M(
                x=round(sum(h.pos_local_m.x for h in starving_3d) / len(starving_3d), 3),
                y=round(sum(h.pos_local_m.y for h in starving_3d) / len(starving_3d) + 3.0, 3),
                z=round(sum(h.pos_local_m.z for h in starving_3d) / len(starving_3d), 3),
            )
            steps = [
                FixStep3D(
                    step_number=1,
                    title="Split feed before machine #1",
                    detail=(
                        f"Place or branch off a Pipeline Junction at the entry of PipeNet #{d.pipe_network_id} "
                        f"({d.demand_m3_min:.0f}/{d.min_cut_cap_m3_min:.0f} m3/min)."
                    ),
                    focus_pos_local_m=entry_local,
                ),
                FixStep3D(
                    step_number=2,
                    title="Loop Mk.2 pipe to dead-end tail",
                    detail=(
                        f"Run a second Mk.2 pipe from the entry junction into the dead-end tail junction "
                        f"at machine #{last_hop['hop_index']} ({last_hop['efficiency_pct']:.0f}%)."
                    ),
                    focus_pos_local_m=tail_local,
                ),
                FixStep3D(
                    step_number=3,
                    title="Prime manifold (~10s pause)",
                    detail=(
                        "Briefly pause the consuming machines for ~10 seconds after connecting the loop "
                        "so pipes fill to 100% and sloshing stops."
                    ),
                    focus_pos_local_m=tail_mid,
                ),
            ]

        elif d.kind == "mk1_pipe_bottleneck":
            first_focus: Vec3M | None = None
            for idx, pid in enumerate(d.bottleneck_pipe_ids[:6], start=1):
                p_obj = pipes_by_id.get(pid)
                if p_obj is None:
                    continue
                p_local = _cm_to_local_three(p_obj.pos_cm, origin_three, y_offset=2.0)
                if first_focus is None:
                    first_focus = p_local
                beacons.append(
                    FixBeacon3D(
                        beacon_id=f"beacon-mk1-{d.pipe_network_id}-{idx}",
                        actor_id=pid,
                        pos_local_m=p_local,
                        label="Upgrade Mk.1 -> Mk.2 pipe",
                        sublabel=f"300 m3/min cap on {d.demand_m3_min:.0f} m3/min trunk",
                        role="mk1_upgrade",
                        step_number=1,
                    )
                )
            steps = [
                FixStep3D(
                    step_number=1,
                    title="Upgrade Mk.1 trunk segment(s) to Mk.2",
                    detail=(
                        f"Replace the {len(d.bottleneck_pipe_ids)} highlighted Mk.1 pipe(s) on PipeNet "
                        f"#{d.pipe_network_id} with Pipeline Mk.2 (600 m3/min)."
                    ),
                    focus_pos_local_m=first_focus,
                ),
                FixStep3D(
                    step_number=2,
                    title="Verify downstream machines refill",
                    detail="Confirm fluid buffers on downstream consumers fill back to 50 m3.",
                    focus_pos_local_m=hops_3d[-1].pos_local_m if hops_3d else first_focus,
                ),
            ]

        elif d.kind == "headlift_deficit":
            pump_pos_cm = d.headlift_pump_pos_cm or d.consumer_hops[0]["pos_cm"]
            pump_local = _cm_to_local_three(pump_pos_cm, origin_three, y_offset=2.0)
            beacons.append(
                FixBeacon3D(
                    beacon_id=f"beacon-headlift-net-{d.pipe_network_id}",
                    actor_id=None,
                    pos_local_m=pump_local,
                    label="Add Pipeline Pump Mk.2 here",
                    sublabel=f"Climb {d.headlift_climb_m:.1f}m vs {d.headlift_provided_m:.1f}m headlift",
                    role="headlift_pump",
                    step_number=1,
                )
            )
            steps = [
                FixStep3D(
                    step_number=1,
                    title="Add Pipeline Pump Mk.2 on climb",
                    detail=(
                        f"PipeNet #{d.pipe_network_id} climbs {d.headlift_climb_m:.1f}m with only "
                        f"{d.headlift_provided_m:.1f}m headlift. Place a powered Pipeline Pump Mk.2 on the riser."
                    ),
                    focus_pos_local_m=pump_local,
                ),
                FixStep3D(
                    step_number=2,
                    title="Confirm front-of-manifold recovery",
                    detail="Check front consumers recover from low fluid buffer back to 100%.",
                    focus_pos_local_m=hops_3d[0].pos_local_m if hops_3d else pump_local,
                ),
            ]

        overlays.append(
            DiagnosticFixOverlay3D(
                overlay_id=d.overlay_id,
                kind=d.kind,
                severity=d.severity,
                title=d.title,
                summary=d.summary,
                pipe_network_id=d.pipe_network_id,
                fluid_item_class=d.fluid_item_class,
                fluid_item_name=d.fluid_item_name,
                demand_m3_min=d.demand_m3_min,
                min_cut_cap_m3_min=d.min_cut_cap_m3_min,
                machine_hops=hops_3d,
                highlighted_pipe_ids=hl_pipes,
                highlighted_pipe_role=d.highlighted_pipe_role,
                highlighted_actor_ids=d.highlighted_actor_ids,
                beacons=beacons,
                guide_lines=guide_lines,
                steps=steps,
                fuel_budget=None,
            )
        )

    # 2. Isolated / Dead-Circuit Generator Overlays
    iso_sites = diagnostics.isolated_by_factory.get(factory_id, [])
    if iso_sites:
        # Precompute main-grid power pole positions once if world & power_result are available
        main_pole_positions: list[tuple[str, tuple[float, float, float]]] = []
        fac_main_buildings: list[tuple[str, tuple[float, float, float]]] = []
        primary_cid = iso_sites[0].primary_circuit_id
        actor_to_circuit: dict[str, int] = (
            dict(getattr(power_result, "actor_to_circuit", None) or {})
            if power_result is not None
            else {}
        )
        if primary_cid is not None and actor_to_circuit:
            for aid, cid in actor_to_circuit.items():
                if cid != primary_cid:
                    continue
                if any(tok in aid for tok in ("PowerPole", "PowerTower", "WallOutlet")):
                    if world is not None:
                        sp = world.get_span(aid)
                        if sp is not None and sp.pos is not None:
                            main_pole_positions.append((aid, sp.pos))
                elif aid in buildings_by_id:
                    b = buildings_by_id[aid]
                    if b.category in ("generator", "production"):
                        fac_main_buildings.append((aid, b.pos_cm))

        for s in iso_sites:
            beacons = []
            guide_lines = []
            steps = []
            hl_actors = set(s.isolated_gen_ids) | set(s.starved_main_gen_ids)

            first_dismantle_pos: Vec3M | None = None
            for idx, gid in enumerate(s.dismantle_gen_ids, start=1):
                g_bldg = buildings_by_id.get(gid)
                if g_bldg is None:
                    continue
                g_local = _cm_to_local_three(g_bldg.pos_cm, origin_three, y_offset=9.0)
                if first_dismantle_pos is None:
                    first_dismantle_pos = g_local
                gcid = s.gen_circuit_by_id.get(gid)
                beacons.append(
                    FixBeacon3D(
                        beacon_id=f"beacon-dismantle-{idx}",
                        actor_id=gid,
                        pos_local_m=g_local,
                        label=f"DISMANTLE / UNPIPE (Extra #{idx})",
                        sublabel=f"Dead Circuit #{gcid} (0 MW load)",
                        role="dismantle_gen",
                        step_number=1,
                    )
                )

            wire_step_num = 2 if s.dismantle_gen_ids else 1
            first_wire_pos: Vec3M | None = None
            for idx, gid in enumerate(s.wire_gen_ids, start=1):
                g_bldg = buildings_by_id.get(gid)
                if g_bldg is None:
                    continue
                g_local = _cm_to_local_three(g_bldg.pos_cm, origin_three, y_offset=9.0)
                if first_wire_pos is None:
                    first_wire_pos = g_local
                gcid = s.gen_circuit_by_id.get(gid)
                mw = s.gen_rated_mw_by_id.get(gid, 250.0)
                beacons.append(
                    FixBeacon3D(
                        beacon_id=f"beacon-wire-{idx}",
                        actor_id=gid,
                        pos_local_m=g_local,
                        label=f"WIRE TO MAIN GRID (+{mw:.0f} MW)",
                        sublabel=f"Circuit #{gcid} -> Main Grid #{s.primary_circuit_id}",
                        role="wire_gen",
                        step_number=wire_step_num,
                    )
                )

                # Nearest main-grid power pole or wired main-grid building for power_wire guide line
                tgt_id, tgt_pos_cm = _find_nearest_main_grid_target(
                    g_bldg.pos_cm,
                    s.primary_circuit_id,
                    world=world,
                    power_result=power_result,
                    main_grid_pole_positions=main_pole_positions,
                    factory_main_buildings=fac_main_buildings,
                )
                if tgt_pos_cm is not None:
                    if tgt_id:
                        hl_actors.add(tgt_id)
                    tgt_local = _cm_to_local_three(tgt_pos_cm, origin_three, y_offset=6.0)
                    arch_y = max(g_local.y, tgt_local.y) + 3.5
                    guide_lines.append(
                        FixGuideLine3D(
                            line_id=f"power-wire-{idx}",
                            kind="power_wire",
                            label="Connect to Main Grid",
                            points_local_m=_build_arch_polyline(
                                g_local, tgt_local, arch_y, num_points=5
                            ),
                        )
                    )

            fb = s.fuel_budget
            step_idx = 1
            if fb.dismantle_count > 0:
                steps.append(
                    FixStep3D(
                        step_number=step_idx,
                        title=f"Dismantle or unpipe {fb.dismantle_count} excess generator(s)",
                        detail=(
                            f"Site fuel budget supports {fb.max_supported_gens} generators "
                            f"({fb.max_fuel_per_min:.0f} {fb.fuel_item_name}/min) vs {fb.total_built_gens} built. "
                            f"Remove or disconnect pipes from the {fb.dismantle_count} marked extra generator(s)."
                        ),
                        focus_pos_local_m=first_dismantle_pos,
                    )
                )
                step_idx += 1
            if fb.wire_count > 0:
                wire_mw = sum(s.gen_rated_mw_by_id.get(gid, 0.0) for gid in s.wire_gen_ids)
                steps.append(
                    FixStep3D(
                        step_number=step_idx,
                        title=f"Wire {fb.wire_count} isolated generator(s) to main grid",
                        detail=(
                            f"Connect the {fb.wire_count} marked generator(s) to the nearest main-grid "
                            f"Power Pole (Circuit #{s.primary_circuit_id}) to add +{wire_mw:.0f} MW."
                        ),
                        focus_pos_local_m=first_wire_pos,
                    )
                )
                step_idx += 1

            starved_focus: Vec3M | None = None
            if s.starved_main_gen_ids:
                sb = buildings_by_id.get(s.starved_main_gen_ids[0])
                if sb is not None:
                    starved_focus = _cm_to_local_three(sb.pos_cm, origin_three, y_offset=6.0)
            steps.append(
                FixStep3D(
                    step_number=step_idx,
                    title="Verify fuel manifold and grid headroom",
                    detail=(
                        f"Confirm wasted fuel ({fb.wasted_fuel_per_min:.1f}/min) drops to 0 and "
                        f"main-grid generators stabilize at 100%."
                    ),
                    focus_pos_local_m=starved_focus or first_wire_pos or first_dismantle_pos,
                )
            )

            hl_pipes = list(s.shared_pipe_ids)
            if spline_ids_in_layout:
                in_layout = [pid for pid in hl_pipes if pid in spline_ids_in_layout]
                if in_layout:
                    hl_pipes = in_layout

            overlays.append(
                DiagnosticFixOverlay3D(
                    overlay_id=s.overlay_id,
                    kind="isolated_generators",
                    severity=s.severity,
                    title=s.title,
                    summary=s.summary,
                    pipe_network_id=fb.shared_pipe_network_ids[0] if fb.shared_pipe_network_ids else None,
                    fluid_item_class=None,
                    fluid_item_name=fb.fuel_item_name,
                    demand_m3_min=None,
                    min_cut_cap_m3_min=None,
                    machine_hops=[],
                    highlighted_pipe_ids=hl_pipes,
                    highlighted_pipe_role="shared_fuel_theft" if hl_pipes else None,
                    highlighted_actor_ids=sorted(hl_actors),
                    beacons=beacons,
                    guide_lines=guide_lines,
                    steps=steps,
                    fuel_budget=fb,
                )
            )

    return overlays
