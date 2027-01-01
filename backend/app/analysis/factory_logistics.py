"""Factory-level logistics introspection: cross-cluster input supply tracing,
Smart/Programmable Splitter & AWESOME Sink inspection, and compact pipe network
topology summaries.

Implements MCP spec items:
- #8: Cross-cluster `input_sources` reverse-BFS tracing across belts, lifts,
  splitters, mergers, storages, pipes, junctions, and pumps into Train
  Platforms (with visiting trains and upstream LOAD factories including legacy),
  Extractors, and upstream Factories.
- #9 (factory): `logistics_sinks_and_splitters` and `pipe_networks[]` summaries
  reusing min-cut and loop topology helpers from `fluid_diagnostics.py`.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Literal

from app.analysis.factories import (
    ExtractedWorldCache,
    FactoryAnalysisResult,
    _RAW_SOLID_RESOURCES,
    _SPLITTER_ANY_UNDEFINED_SHORT,
    _SPLITTER_NONE_SHORT,
    _SPLITTER_OVERFLOW_SHORT,
    _SPLITTER_SPECIAL_SHORT,
    _SPLITTER_WILDCARD_SHORT,
    _infer_extractor_item,
    _lookup_item_meta,
    _lookup_recipe,
    _port_role,
    _splitter_port_allows_item,
)
from app.analysis.fluid_diagnostics import (
    _build_flow_graph,
    _build_pipe_adjacency,
    _edge_disjoint_path_count,
    _edmonds_karp,
    _generator_fuel_rate_per_min,
    _lookup_item_name,
    _machine_eff_pct,
    _nearest_junction,
    _producer_max_rate,
)
from app.analysis.power import GENERATOR_SUPPLEMENTAL_WATER_M3_MIN
from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    FactoryBuildingData,
    TrainPlatformData,
    TrainStationData,
    short_class_name,
)
from app.schemas import (
    FactoryDetail,
    FactoryLogisticsSinksAndSplitters,
    FactoryPipeNetworkSummary,
    InputSupplySource,
    SmartSplitterSummary,
)

_SMART_SPLITTER_CLASSES: frozenset[str] = frozenset(
    {
        "Build_ConveyorAttachmentSplitterSmart_C",
        "Build_ConveyorAttachmentSplitterProgrammable_C",
    }
)

# Verified against Satisfactory UE local splitter port coordinates on latest.sav
# (matching layout3d.py c8a7627): 0 -> center, 1 -> right, 2 -> left.
_SPLITTER_OUTPUT_DIR_LOWER: dict[int, Literal["left", "center", "right"]] = {
    0: "center",
    1: "right",
    2: "left",
}

_SPLITTER_SPECIAL_NAMES: dict[str, str] = {
    "Desc_Overflow_C": "Overflow",
    "FGOverflowDescriptor": "Overflow",
    "Desc_Wildcard_C": "Any",
    "FGWildCardDescriptor": "Any",
    "Desc_AnyUndefined_C": "Any Undefined",
    "FGAnyUndefinedDescriptor": "Any Undefined",
    "Desc_None_C": "None",
    "FGNoneDescriptor": "None",
}

_NONE_FILTER_SHORT: frozenset[str] = frozenset({"FGNoneDescriptor", "Desc_None_C"})

# Small process-level graph cache keyed by (id(analysis), id(extracted), bldg_count, fac_count)
_GRAPH_CACHE: dict[tuple[int, int, int, int], _LogisticsGraphIndex] = {}
_GRAPH_CACHE_MAX = 4


@dataclass
class _LogisticsGraphIndex:
    """Precomputed uncut conveyor, pipe, and station/factory lookup index."""

    extracted: ExtractedWorldCache
    dir_out: dict[str, list[tuple[str, str]]]
    dir_in: dict[str, list[tuple[str, str]]]
    pipe_adj: dict[str, set[str]]
    net_members: dict[int, set[str]]
    net_fluid: dict[int, str | None]
    pipe_net_fluid_by_actor: dict[str, str]
    actor_to_pipe_nets: dict[str, set[int]]
    core_m2f: dict[str, str]
    factory_by_id: dict[str, FactoryDetail]
    platform_to_station_bay: dict[str, tuple[TrainStationData, int]]
    station_by_ident: dict[str, TrainStationData]
    station_to_factory: dict[str, str]
    bldg_solid_prods: dict[str, set[str]]
    bldg_fluid_prods: dict[str, set[str]]
    bldg_solid_ings: dict[str, set[str]]
    bldg_fluid_ings: dict[str, set[str]]
    extractor_resource_by_id: dict[str, str]
    platform_sushi_cache: dict[str, tuple[bool, set[str]]] = field(default_factory=dict)
    load_plat_upstream_cache: dict[tuple[str, str], list[str]] = field(default_factory=dict)


def _parse_filter_descriptors(descriptors: list[str]) -> tuple[list[str], bool]:
    """Return (real_item_short_classes, explicit_none_block) from a DockingRuleSet filter list."""
    items: list[str] = []
    has_none = False
    for raw in descriptors:
        short = short_class_name(raw)
        if not short:
            continue
        if short in _NONE_FILTER_SHORT:
            has_none = True
            continue
        if short in _SPLITTER_SPECIAL_SHORT:
            continue
        items.append(short)
    return items, (has_none and not items)


def _get_or_build_graph_index(
    analysis: FactoryAnalysisResult,
    catalog: GameCatalog,
) -> _LogisticsGraphIndex | None:
    """Build or fetch the cached uncut logistics graph for `analysis`."""
    extracted = analysis.extracted
    if extracted is None:
        return None

    all_facs = analysis.all_factories or analysis.factories
    cache_key = (id(analysis), id(extracted), len(extracted.buildings), len(all_facs))
    cached = _GRAPH_CACHE.get(cache_key)
    if cached is not None and cached.extracted is extracted:
        return cached

    fc_by_id = {c.component_id: c for c in extracted.factory_connections}

    # Build uncut directed conveyor graph.
    # IMPORTANT: dir_in[dst] stores (src, src_out_port_suffix) so reverse-BFS
    # through Smart Splitters knows which output port on `src` feeds `dst`.
    dir_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    dir_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
    seen_edges: set[tuple[str, str, str]] = set()

    def _add_dir_edge(u: str, v: str, src_port: str) -> None:
        key = (u, v, src_port)
        if key not in seen_edges:
            seen_edges.add(key)
            dir_out[u].append((v, src_port))
            dir_in[v].append((u, src_port))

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
            _add_dir_edge(u, v, su)
        elif rv == "out" and ru in ("in", "any"):
            _add_dir_edge(v, u, sv)
        elif ru == "any" and rv == "any":
            _add_dir_edge(u, v, su)
            _add_dir_edge(v, u, sv)

    for lf in extracted.lifts:
        for pt in lf.snapped_passthroughs:
            if pt and pt != lf.actor_id:
                _add_dir_edge(lf.actor_id, pt, "snap")
                _add_dir_edge(pt, lf.actor_id, "snap")

    for conn in extracted.connectors:
        for ref in (conn.bottom_snapped_connection, conn.top_snapped_connection):
            if not ref:
                continue
            outer = ref.rsplit(".", 1)[0] if "." in ref else ref
            if outer != conn.actor_id and (
                outer in extracted.lifts_by_id or outer in extracted.belts_by_id
            ):
                _add_dir_edge(conn.actor_id, outer, "snap")
                _add_dir_edge(outer, conn.actor_id, "snap")

    # Uncut pipe adjacency + network memberships
    pipe_adj = _build_pipe_adjacency(
        extracted.pipes,
        extracted.connectors,
        extracted.pipe_connections,
        extracted.pipes_by_id,
    )

    net_members: dict[int, set[str]] = defaultdict(set)
    net_fluid: dict[int, str | None] = {}
    for pn in extracted.pipe_networks:
        fl = short_class_name(pn.fluid_descriptor) if pn.fluid_descriptor else None
        net_fluid[pn.pipe_network_id] = fl
        for ref in pn.integrant_refs:
            outer = ref.rsplit(".", 1)[0] if "." in ref else ref
            if outer:
                net_members[pn.pipe_network_id].add(outer)

    pipe_net_fluid_by_actor: dict[str, str] = {}
    actor_to_pipe_nets: dict[str, set[int]] = defaultdict(set)
    for pc in extracted.pipe_connections:
        if pc.pipe_network_id is not None and pc.outer_path:
            net_members[pc.pipe_network_id].add(pc.outer_path)
            actor_to_pipe_nets[pc.outer_path].add(pc.pipe_network_id)
            fl = net_fluid.get(pc.pipe_network_id)
            if fl:
                pipe_net_fluid_by_actor[pc.outer_path] = fl

    for nid, mems in net_members.items():
        fl = net_fluid.get(nid)
        for m in mems:
            actor_to_pipe_nets[m].add(nid)
            if fl and m not in pipe_net_fluid_by_actor:
                pipe_net_fluid_by_actor[m] = fl

    # Factory and machine lookup maps (including legacy factories)
    factory_by_id: dict[str, FactoryDetail] = {f.factory_id: f for f in all_facs}
    core_m2f: dict[str, str] = {}
    for fid, members in analysis.factory_members.items():
        for aid in members:
            b = extracted.buildings_by_id.get(aid)
            if b is not None and b.category in ("production", "generator"):
                core_m2f[aid] = fid

    platform_to_station_bay: dict[str, tuple[TrainStationData, int]] = {}
    station_by_ident: dict[str, TrainStationData] = {}
    for st in extracted.stations:
        if st.identifier_path:
            station_by_ident[st.identifier_path] = st
        for bay_idx, pid in enumerate(st.platform_chain, start=1):
            platform_to_station_bay[pid] = (st, bay_idx)

    # Precompute solid/fluid products and ingredients per production/generator building
    bldg_solid_prods: dict[str, set[str]] = {}
    bldg_fluid_prods: dict[str, set[str]] = {}
    bldg_solid_ings: dict[str, set[str]] = {}
    bldg_fluid_ings: dict[str, set[str]] = {}

    for b in extracted.buildings:
        if b.category not in ("production", "generator"):
            continue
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
            if not sp_set and not fp_set and b.output_inventory:
                for inv in b.output_inventory:
                    if inv.item_short_class:
                        (fp_set if inv.is_fluid else sp_set).add(inv.item_short_class)
        elif b.category == "generator":
            if b.current_fuel_class:
                fc_s = short_class_name(b.current_fuel_class)
                if fc_s:
                    (fi_set if catalog.is_fluid(fc_s) else si_set).add(fc_s)
            if b.short_class in GENERATOR_SUPPLEMENTAL_WATER_M3_MIN:
                fi_set.add("Desc_Water_C")
        bldg_solid_prods[b.actor_id] = sp_set
        bldg_fluid_prods[b.actor_id] = fp_set
        bldg_solid_ings[b.actor_id] = si_set
        bldg_fluid_ings[b.actor_id] = fi_set

    # Known extractor resource classes from factory_extractors
    extractor_resource_by_id: dict[str, str] = {}
    for ext_list in analysis.factory_extractors.values():
        for ext_det in ext_list:
            if ext_det.resource_class:
                extractor_resource_by_id[ext_det.actor_id] = short_class_name(
                    ext_det.resource_class
                )

    idx = _LogisticsGraphIndex(
        extracted=extracted,
        dir_out=dict(dir_out),
        dir_in=dict(dir_in),
        pipe_adj=pipe_adj,
        net_members=dict(net_members),
        net_fluid=net_fluid,
        pipe_net_fluid_by_actor=pipe_net_fluid_by_actor,
        actor_to_pipe_nets=dict(actor_to_pipe_nets),
        core_m2f=core_m2f,
        factory_by_id=factory_by_id,
        platform_to_station_bay=platform_to_station_bay,
        station_by_ident=station_by_ident,
        station_to_factory=analysis.station_to_factory,
        bldg_solid_prods=bldg_solid_prods,
        bldg_fluid_prods=bldg_fluid_prods,
        bldg_solid_ings=bldg_solid_ings,
        bldg_fluid_ings=bldg_fluid_ings,
        extractor_resource_by_id=extractor_resource_by_id,
    )

    if len(_GRAPH_CACHE) >= _GRAPH_CACHE_MAX:
        _GRAPH_CACHE.clear()
    _GRAPH_CACHE[cache_key] = idx
    return idx


# ---------------------------------------------------------------------------
# Item #8: Cross-Cluster Input Supply Tracing
# ---------------------------------------------------------------------------


def _analyze_platform_sushi(
    idx: _LogisticsGraphIndex,
    plat: TrainPlatformData,
) -> tuple[bool, set[str]]:
    """Determine if a platform is a mixed sushi bay and return its known real items."""
    cached = idx.platform_sushi_cache.get(plat.actor_id)
    if cached is not None:
        return cached

    inv_items: set[str] = {
        inv.item_short_class
        for inv in plat.inventory
        if inv.item_short_class and inv.item_short_class not in _SPLITTER_SPECIAL_SHORT
    }
    if plat.platform_kind != "freight":
        res = (len(inv_items) >= 2, inv_items)
        idx.platform_sushi_cache[plat.actor_id] = res
        return res

    sorted_items: set[str] = set()
    downstream_consumer_single_ings: set[str] = set()

    q: deque[tuple[str, int]] = deque([(plat.actor_id, 0)])
    seen: set[str] = {plat.actor_id}
    while q:
        cur, depth = q.popleft()
        if depth >= 35:
            continue
        for nb, _port in idx.dir_out.get(cur, ()):
            if nb in seen:
                continue
            seen.add(nb)
            if nb in idx.extracted.platforms_by_id:
                continue
            b = idx.extracted.buildings_by_id.get(nb)
            if b is not None:
                if b.category == "splitter" and b.sort_rules:
                    for rule in b.sort_rules:
                        r_short = short_class_name(rule.item_class)
                        if r_short and r_short not in _SPLITTER_SPECIAL_SHORT:
                            sorted_items.add(r_short)
                if b.category == "production":
                    s_ings = idx.bldg_solid_ings.get(nb, set())
                    if len(s_ings) == 1:
                        downstream_consumer_single_ings.update(s_ings)
                    continue
                if b.category in ("extractor", "generator", "sink"):
                    continue
            q.append((nb, depth + 1))

    known_items = inv_items | sorted_items
    is_mixed = (
        len(inv_items) >= 2
        or len(sorted_items) >= 2
        or len(known_items) >= 2
        or len(downstream_consumer_single_ings) >= 2
    )
    res = (is_mixed, known_items | downstream_consumer_single_ings)
    idx.platform_sushi_cache[plat.actor_id] = res
    return res


def _trace_load_platform_upstream_factories(
    idx: _LogisticsGraphIndex,
    plat: TrainPlatformData,
    item_class: str,
) -> list[str]:
    """Reverse-BFS from a LOAD platform to find upstream factory IDs producing `item_class`."""
    key = (plat.actor_id, item_class)
    cached = idx.load_plat_upstream_cache.get(key)
    if cached is not None:
        return cached

    found_fids: set[str] = set()

    if plat.platform_kind == "liquid":
        q: deque[tuple[str, int]] = deque([(plat.actor_id, 0)])
        seen: set[str] = {plat.actor_id}
        while q:
            cur, depth = q.popleft()
            if depth >= 60:
                continue
            for nb in idx.pipe_adj.get(cur, ()):
                if nb in seen:
                    continue
                seen.add(nb)
                net_fl = idx.pipe_net_fluid_by_actor.get(nb)
                if net_fl and net_fl != item_class:
                    continue
                if nb in idx.core_m2f:
                    if item_class in idx.bldg_fluid_prods.get(nb, set()):
                        found_fids.add(idx.core_m2f[nb])
                    continue
                if nb in idx.extracted.platforms_by_id:
                    continue
                b = idx.extracted.buildings_by_id.get(nb)
                if b is not None and b.category in ("extractor", "sink"):
                    continue
                q.append((nb, depth + 1))
    else:
        q = deque([(plat.actor_id, 0)])
        seen = {plat.actor_id}
        while q:
            cur, depth = q.popleft()
            if depth >= 50:
                continue
            for src, src_out_port in idx.dir_in.get(cur, ()):
                src_b = idx.extracted.buildings_by_id.get(src)
                if (
                    src_b is not None
                    and src_b.category == "splitter"
                    and src_b.sort_rules
                    and src_out_port != "snap"
                    and not _splitter_port_allows_item(src_b, src_out_port, item_class)
                ):
                    continue
                if src in seen:
                    continue
                seen.add(src)
                if src in idx.core_m2f:
                    if item_class in idx.bldg_solid_prods.get(src, set()):
                        found_fids.add(idx.core_m2f[src])
                    continue
                if src in idx.extracted.platforms_by_id:
                    continue
                if src_b is not None and src_b.category in ("extractor", "sink", "generator"):
                    continue
                q.append((src, depth + 1))

    result = sorted(found_fids)
    idx.load_plat_upstream_cache[key] = result
    return result


def _resolve_station_bay_source(
    idx: _LogisticsGraphIndex,
    analysis: FactoryAnalysisResult,
    st: TrainStationData,
    plat: TrainPlatformData,
    bay_index: int,
    item_class: str,
) -> tuple[InputSupplySource, bool]:
    """Build InputSupplySource for a reached UNLOAD platform and report whether delivery is confirmed."""
    is_mixed, plat_items = _analyze_platform_sushi(idx, plat)
    inv_items = {inv.item_short_class for inv in plat.inventory if inv.item_short_class}
    traced_pair = analysis.platform_traced_items.get(plat.actor_id)
    traced_item = traced_pair[0] if traced_pair else None

    confirmed_trains: list[str] = []
    eligible_trains: list[str] = []
    upstream_fids: set[str] = set()

    for tr in idx.extracted.trains:
        if tr.timetable is None or not tr.timetable.stops:
            continue
        if tr.wagon_count < bay_index:
            continue

        # Check whether this train stops at `st` and allows unloading `item_class`
        stops_here = [
            s for s in tr.timetable.stops if s.station_identifier_path == st.identifier_path
        ]
        if not stops_here:
            continue

        allows_unload = False
        explicit_unload = False
        for stop in stops_here:
            u_items, u_blocked = _parse_filter_descriptors(
                stop.docking_rule_set.unload_filter_descriptors
            )
            if u_blocked:
                continue
            if u_items:
                if item_class in u_items:
                    allows_unload = True
                    explicit_unload = True
            else:
                allows_unload = True

        if not allows_unload:
            continue

        eligible_trains.append(tr.name)

        # Check freight wagon `bay_index` inventory for `item_class`
        wagons = [v for v in tr.vehicles if v.vehicle_kind == "freight_wagon"]
        carries_in_wagon = False
        if len(wagons) >= bay_index:
            w_inv = {inv.item_short_class for inv in wagons[bay_index - 1].inventory}
            if item_class in w_inv:
                carries_in_wagon = True

        # Check other stops on this train's timetable for LOAD platforms at `bay_index`
        loaded_from_stop = False
        for other_stop in tr.timetable.stops:
            other_st = idx.station_by_ident.get(other_stop.station_identifier_path)
            if other_st is None or other_st.actor_id == st.actor_id:
                continue
            if len(other_st.platform_chain) < bay_index:
                continue
            other_plat = idx.extracted.platforms_by_id.get(
                other_st.platform_chain[bay_index - 1]
            )
            if (
                other_plat is None
                or other_plat.platform_kind != plat.platform_kind
                or other_plat.is_in_load_mode is not True
            ):
                continue

            l_items, l_blocked = _parse_filter_descriptors(
                other_stop.docking_rule_set.load_filter_descriptors
            )
            if l_blocked:
                continue
            if l_items and item_class not in l_items:
                continue

            other_inv = {
                inv.item_short_class
                for inv in other_plat.inventory
                if inv.item_short_class
            }
            other_tr_pair = analysis.platform_traced_items.get(other_plat.actor_id)
            other_traced = other_tr_pair[0] if other_tr_pair else None
            other_net_fl = (
                idx.pipe_net_fluid_by_actor.get(other_plat.actor_id)
                if other_plat.platform_kind == "liquid"
                else None
            )
            traced_up_fids = _trace_load_platform_upstream_factories(
                idx, other_plat, item_class
            )

            plat_supplies_item = (
                (item_class in other_inv)
                or (other_traced == item_class)
                or (other_net_fl == item_class)
                or (item_class in l_items)
                or bool(traced_up_fids)
            )
            if plat_supplies_item:
                loaded_from_stop = True
                if traced_up_fids:
                    upstream_fids.update(traced_up_fids)
                else:
                    owner_fid = idx.station_to_factory.get(
                        other_st.actor_id
                    ) or idx.station_to_factory.get(short_class_name(other_st.actor_id))
                    if owner_fid:
                        upstream_fids.add(owner_fid)

        if loaded_from_stop or explicit_unload or carries_in_wagon:
            confirmed_trains.append(tr.name)

    visiting = sorted(set(confirmed_trains or eligible_trains))

    # Determine whether this platform plausibly supplies `item_class`
    plat_matches = (
        (item_class in inv_items)
        or (item_class in plat_items)
        or (traced_item == item_class)
        or (
            plat.platform_kind == "liquid"
            and idx.pipe_net_fluid_by_actor.get(plat.actor_id) == item_class
        )
        or bool(confirmed_trains)
        or (not inv_items and not plat_items and traced_item is None and bool(eligible_trains))
    )

    sorted_up_fids = sorted(upstream_fids)
    up_names: list[str] = []
    includes_legacy = False
    for ufid in sorted_up_fids:
        ufac = idx.factory_by_id.get(ufid)
        if ufac is not None:
            up_names.append(ufac.name)
            if ufac.is_legacy:
                includes_legacy = True
        else:
            up_names.append(ufid)

    src = InputSupplySource(
        source_type="station_bay",
        station_id=short_class_name(st.actor_id),
        station_name=st.name,
        bay_index=bay_index,
        is_mixed_sushi_bay=is_mixed,
        visiting_trains=visiting,
        upstream_factory_ids=sorted_up_fids,
        upstream_factory_names=up_names,
        includes_legacy=includes_legacy,
    )
    return src, plat_matches


def trace_factory_input_sources(
    analysis: FactoryAnalysisResult,
    catalog: GameCatalog,
    factory_id: str,
) -> dict[str, list[InputSupplySource]]:
    """Trace every input item of `factory_id` backwards across cluster boundaries."""
    idx = _get_or_build_graph_index(analysis, catalog)
    if idx is None:
        return {}
    detail = idx.factory_by_id.get(factory_id)
    if detail is None or not detail.inputs:
        return {}

    members = analysis.factory_members.get(factory_id, set())
    results: dict[str, list[InputSupplySource]] = {}

    for inp in detail.inputs:
        item_class = short_class_name(inp.item_class)
        if not item_class:
            continue
        is_fluid = catalog.is_fluid(item_class) or inp.unit == "m3/min"

        station_sources: dict[tuple[str, int], InputSupplySource] = {}
        factory_sources: dict[str, InputSupplySource] = {}
        extractor_sources: dict[tuple[str, ...], InputSupplySource] = {}

        def _record_extractor(ext_bldg: FactoryBuildingData) -> None:
            ext_fid = analysis.machine_to_factory.get(ext_bldg.actor_id)
            if ext_fid and ext_fid != factory_id:
                ufac = idx.factory_by_id.get(ext_fid)
                fids = [ext_fid]
                fnames = [ufac.name if ufac else ext_fid]
                inc_leg = bool(ufac.is_legacy) if ufac else False
            else:
                fids = []
                fnames = []
                inc_leg = False
            key = tuple(fids)
            if key not in extractor_sources:
                extractor_sources[key] = InputSupplySource(
                    source_type="extractor",
                    upstream_factory_ids=fids,
                    upstream_factory_names=fnames,
                    includes_legacy=inc_leg,
                )

        def _record_factory(src_fid: str) -> None:
            if src_fid == factory_id or src_fid in factory_sources:
                return
            ufac = idx.factory_by_id.get(src_fid)
            factory_sources[src_fid] = InputSupplySource(
                source_type="factory",
                upstream_factory_ids=[src_fid],
                upstream_factory_names=[ufac.name if ufac else src_fid],
                includes_legacy=bool(ufac.is_legacy) if ufac else False,
            )

        if is_fluid:
            seeds: set[str] = set()
            for aid in members:
                if item_class in idx.bldg_fluid_ings.get(aid, set()):
                    seeds.add(aid)
                elif aid in idx.extracted.pipes_by_id:
                    if idx.pipe_net_fluid_by_actor.get(aid) == item_class:
                        for nb in idx.pipe_adj.get(aid, ()):
                            if nb not in members:
                                seeds.add(aid)
                                break

            q: deque[tuple[str, int]] = deque((s, 0) for s in sorted(seeds))
            seen: set[str] = set(seeds)

            while q:
                cur, depth = q.popleft()
                if depth >= 100:
                    continue
                for nb in idx.pipe_adj.get(cur, ()):
                    if nb in seen:
                        continue
                    nb_fl = idx.pipe_net_fluid_by_actor.get(nb)
                    if nb_fl and nb_fl != item_class:
                        continue
                    seen.add(nb)

                    plat = idx.extracted.platforms_by_id.get(nb)
                    if plat is not None:
                        if plat.platform_kind == "liquid" and plat.is_in_load_mode is False:
                            st_bay = idx.platform_to_station_bay.get(nb)
                            if st_bay is not None:
                                st_obj, bay_idx = st_bay
                                src_obj, matched = _resolve_station_bay_source(
                                    idx, analysis, st_obj, plat, bay_idx, item_class
                                )
                                if matched:
                                    station_sources[(src_obj.station_id or "", bay_idx)] = src_obj
                        continue

                    b = idx.extracted.buildings_by_id.get(nb)
                    if b is not None:
                        if b.category == "extractor":
                            ext_item = (
                                idx.extractor_resource_by_id.get(b.actor_id)
                                or _infer_extractor_item(b, idx.pipe_net_fluid_by_actor)
                            )
                            if ext_item is None or ext_item == item_class:
                                _record_extractor(b)
                            continue
                        if b.category == "production":
                            if item_class in idx.bldg_fluid_prods.get(nb, set()):
                                src_fid = idx.core_m2f.get(nb)
                                if src_fid and src_fid != factory_id:
                                    _record_factory(src_fid)
                            # Do not traverse through another machine's unrelated pipe ports
                            continue
                        if b.category in ("sink", "generator"):
                            continue

                    q.append((nb, depth + 1))
        else:
            # Solid input reverse-BFS across belts, lifts, splitters, mergers, storages
            seeds = set()
            for aid in members:
                if item_class in idx.bldg_solid_ings.get(aid, set()):
                    seeds.add(aid)
                elif aid in idx.extracted.belts_by_id or aid in idx.extracted.lifts_by_id:
                    if analysis.belt_item_map.get(aid) == item_class:
                        for src_nb, _ in idx.dir_in.get(aid, ()):
                            if src_nb not in members:
                                seeds.add(aid)
                                break

            q = deque((s, 0) for s in sorted(seeds))
            seen = set(seeds)

            while q:
                cur, depth = q.popleft()
                if depth >= 90:
                    continue
                for src, src_out_port in idx.dir_in.get(cur, ()):
                    src_b = idx.extracted.buildings_by_id.get(src)
                    if (
                        src_b is not None
                        and src_b.category == "splitter"
                        and src_b.sort_rules
                        and src_out_port != "snap"
                        and not _splitter_port_allows_item(src_b, src_out_port, item_class)
                    ):
                        continue
                    if src in seen:
                        continue
                    seen.add(src)

                    plat = idx.extracted.platforms_by_id.get(src)
                    if plat is not None:
                        if plat.platform_kind == "freight" and plat.is_in_load_mode is False:
                            st_bay = idx.platform_to_station_bay.get(src)
                            if st_bay is not None:
                                st_obj, bay_idx = st_bay
                                src_obj, matched = _resolve_station_bay_source(
                                    idx, analysis, st_obj, plat, bay_idx, item_class
                                )
                                if matched:
                                    station_sources[(src_obj.station_id or "", bay_idx)] = src_obj
                        continue

                    if src_b is not None:
                        if src_b.category == "extractor":
                            ext_item = (
                                idx.extractor_resource_by_id.get(src_b.actor_id)
                                or _infer_extractor_item(src_b, idx.pipe_net_fluid_by_actor)
                                or analysis.belt_item_map.get(cur)
                            )
                            if ext_item == item_class or (
                                ext_item is None and item_class in _RAW_SOLID_RESOURCES
                            ):
                                _record_extractor(src_b)
                            continue
                        if src_b.category == "production":
                            prod_items = idx.bldg_solid_prods.get(src, set())
                            out_inv = {
                                inv.item_short_class
                                for inv in src_b.output_inventory
                                if inv.item_short_class
                            }
                            if item_class in prod_items or item_class in out_inv:
                                src_fid = idx.core_m2f.get(src)
                                if src_fid and src_fid != factory_id:
                                    _record_factory(src_fid)
                            continue
                        if src_b.category in ("sink", "generator"):
                            continue
                        if src_b.category == "storage" and not idx.dir_in.get(src):
                            inv_items = {
                                inv.item_short_class for inv in src_b.output_inventory
                            }
                            if item_class in inv_items:
                                st_fid = analysis.machine_to_factory.get(src)
                                if st_fid and st_fid != factory_id:
                                    _record_factory(st_fid)
                            continue

                    q.append((src, depth + 1))

        combined: list[InputSupplySource] = []
        combined.extend(
            sorted(
                station_sources.values(),
                key=lambda s: ((s.station_name or "").lower(), s.bay_index or 0),
            )
        )
        combined.extend(
            sorted(
                factory_sources.values(),
                key=lambda s: (
                    s.upstream_factory_names[0].lower() if s.upstream_factory_names else "",
                    s.upstream_factory_ids[0] if s.upstream_factory_ids else "",
                ),
            )
        )
        combined.extend(extractor_sources.values())
        results[item_class] = combined

    return results


# ---------------------------------------------------------------------------
# Item #9a: Logistics Sinks & Smart/Programmable Splitters
# ---------------------------------------------------------------------------


def _format_splitter_rules(
    b: FactoryBuildingData,
    catalog: GameCatalog,
) -> tuple[dict[str, list[str]], set[str], set[str]]:
    """Return (rules_by_dir, overflow_port_suffixes, real_rule_item_classes)."""
    rules: dict[str, list[str]] = {"left": [], "center": [], "right": []}
    overflow_ports: set[str] = set()
    real_rule_classes: set[str] = set()

    for rule in b.sort_rules:
        raw_short = short_class_name(rule.item_class)
        if not raw_short:
            continue
        dir_key = _SPLITTER_OUTPUT_DIR_LOWER.get(rule.output_index, "center")
        port_suf = f"Output{rule.output_index + 1}"

        if raw_short in _SPLITTER_SPECIAL_NAMES:
            label = _SPLITTER_SPECIAL_NAMES[raw_short]
            if label not in rules[dir_key]:
                rules[dir_key].append(label)
            if raw_short in _SPLITTER_OVERFLOW_SHORT:
                overflow_ports.add(port_suf)
        else:
            item_short, disp_name, _ru, _iu, _col, _stack = _lookup_item_meta(
                catalog, raw_short
            )
            if disp_name not in rules[dir_key]:
                rules[dir_key].append(disp_name)
            real_rule_classes.add(item_short)

    return rules, overflow_ports, real_rule_classes


def _forward_sinks_from_node(
    idx: _LogisticsGraphIndex,
    start_id: str,
    *,
    allowed_first_ports: set[str] | None = None,
    max_depth: int = 30,
) -> set[str]:
    """Forward-BFS along conveyor graph from `start_id` to find reachable AWESOME Sinks."""
    sinks_hit: set[str] = set()
    q: deque[tuple[str, int]] = deque()
    seen: set[str] = {start_id}

    for dst, port_suf in idx.dir_out.get(start_id, ()):
        if allowed_first_ports is not None and port_suf not in allowed_first_ports:
            continue
        if dst not in seen:
            seen.add(dst)
            q.append((dst, 1))

    while q:
        cur, depth = q.popleft()
        b = idx.extracted.buildings_by_id.get(cur)
        if b is not None:
            if b.category == "sink":
                sinks_hit.add(cur)
                continue
            if b.category in ("production", "extractor", "generator"):
                continue
        if cur in idx.extracted.platforms_by_id:
            continue
        if depth >= max_depth:
            continue
        for dst, _port_suf in idx.dir_out.get(cur, ()):
            if dst not in seen:
                seen.add(dst)
                q.append((dst, depth + 1))

    return sinks_hit


def _trace_upstream_solid_items(
    idx: _LogisticsGraphIndex,
    analysis: FactoryAnalysisResult,
    start_id: str,
    *,
    max_depth: int = 20,
) -> tuple[set[str], bool]:
    """Walk backwards from a splitter or sink to gather real item classes and mixed-stream flag."""
    items: set[str] = set()
    mixed_upstream = False

    start_b = idx.extracted.buildings_by_id.get(start_id)
    if start_b is not None:
        for inv in start_b.input_inventory:
            if inv.item_short_class and inv.item_short_class not in _SPLITTER_SPECIAL_SHORT:
                items.add(inv.item_short_class)

    q: deque[tuple[str, int]] = deque([(start_id, 0)])
    seen: set[str] = {start_id}
    traced_belt_items: set[str] = set()
    producer_items: set[str] = set()

    while q:
        cur, depth = q.popleft()
        if depth >= max_depth:
            continue
        for src, src_out_port in idx.dir_in.get(cur, ()):
            if src in seen:
                continue
            seen.add(src)

            tr = analysis.belt_item_map.get(src)
            if tr and tr not in _SPLITTER_SPECIAL_SHORT:
                traced_belt_items.add(tr)

            plat = idx.extracted.platforms_by_id.get(src)
            if plat is not None:
                is_sushi, plat_items = _analyze_platform_sushi(idx, plat)
                if is_sushi:
                    mixed_upstream = True
                items.update(plat_items)
                continue

            sb = idx.extracted.buildings_by_id.get(src)
            if sb is not None:
                if sb.category == "production":
                    p_items = idx.bldg_solid_prods.get(src, set())
                    producer_items.update(p_items)
                    continue
                if sb.category == "extractor":
                    ext_ic = idx.extractor_resource_by_id.get(src) or _infer_extractor_item(
                        sb, idx.pipe_net_fluid_by_actor
                    )
                    if ext_ic:
                        producer_items.add(ext_ic)
                    continue
                if sb.category in ("sink", "generator"):
                    continue
                if sb.category == "splitter" and sb.sort_rules:
                    # Check if this upstream splitter filters a specific item on src_out_port
                    # vs passing through overflow/wildcard from a mixed stream
                    port_specific: set[str] = set()
                    port_has_wild_or_ovf = False
                    all_splitter_real: set[str] = set()
                    for rule in sb.sort_rules:
                        r_short = short_class_name(rule.item_class)
                        if not r_short:
                            continue
                        if r_short not in _SPLITTER_SPECIAL_SHORT:
                            all_splitter_real.add(r_short)
                        if f"Output{rule.output_index + 1}" == src_out_port:
                            if r_short not in _SPLITTER_SPECIAL_SHORT:
                                port_specific.add(r_short)
                            elif (
                                r_short in _SPLITTER_OVERFLOW_SHORT
                                or r_short in _SPLITTER_WILDCARD_SHORT
                                or r_short in _SPLITTER_ANY_UNDEFINED_SHORT
                            ):
                                port_has_wild_or_ovf = True
                    if port_specific:
                        items.update(port_specific)
                        # Specific sorted output: do not inherit mixed upstream items
                        continue
                    if port_has_wild_or_ovf and all_splitter_real:
                        items.update(all_splitter_real)
            q.append((src, depth + 1))

    all_found = items | producer_items
    if not all_found:
        all_found = traced_belt_items
    if len(producer_items) >= 2 or len(all_found) >= 2:
        mixed_upstream = True
    return all_found, mixed_upstream


def build_factory_sinks_and_splitters(
    analysis: FactoryAnalysisResult,
    catalog: GameCatalog,
    factory_id: str,
) -> FactoryLogisticsSinksAndSplitters:
    """Inspect all AWESOME Sinks and Smart/Programmable Splitters attached to `factory_id`."""
    idx = _get_or_build_graph_index(analysis, catalog)
    if idx is None:
        return FactoryLogisticsSinksAndSplitters()

    members = analysis.factory_members.get(factory_id, set())
    if not members:
        return FactoryLogisticsSinksAndSplitters()

    sink_ids: set[str] = set()
    splitter_ids: set[str] = set()

    for aid in members:
        b = idx.extracted.buildings_by_id.get(aid)
        if b is None:
            continue
        if b.category == "sink":
            sink_ids.add(aid)
        elif b.short_class in _SMART_SPLITTER_CLASSES:
            splitter_ids.add(aid)

    # Also capture unowned sinks/smart-splitters directly on outbound/inbound belts
    # connected to this factory cluster (without pulling in buildings owned by other factories).
    m2f = analysis.machine_to_factory

    # Forward walk from factory boundary members to catch unowned output splitters & sinks
    q_fwd: deque[tuple[str, int]] = deque()
    seen_fwd: set[str] = set(members)
    for aid in members:
        for dst, _ in idx.dir_out.get(aid, ()):
            if dst not in seen_fwd:
                seen_fwd.add(dst)
                q_fwd.append((dst, 1))
    while q_fwd:
        cur, depth = q_fwd.popleft()
        owner = m2f.get(cur)
        if owner is not None and owner != factory_id:
            continue
        if cur in idx.extracted.platforms_by_id:
            continue
        b = idx.extracted.buildings_by_id.get(cur)
        if b is not None:
            if b.category == "sink":
                sink_ids.add(cur)
                continue
            if b.short_class in _SMART_SPLITTER_CLASSES:
                splitter_ids.add(cur)
            if b.category in ("production", "extractor", "generator"):
                continue
        if depth >= 20:
            continue
        for dst, _ in idx.dir_out.get(cur, ()):
            if dst not in seen_fwd:
                seen_fwd.add(dst)
                q_fwd.append((dst, depth + 1))

    # Backward walk from factory boundary members to catch unowned inbound sushi splitters
    q_bwd: deque[tuple[str, int]] = deque()
    seen_bwd: set[str] = set(members)
    for aid in members:
        for src, _ in idx.dir_in.get(aid, ()):
            if src not in seen_bwd:
                seen_bwd.add(src)
                q_bwd.append((src, 1))
    while q_bwd:
        cur, depth = q_bwd.popleft()
        owner = m2f.get(cur)
        if owner is not None and owner != factory_id:
            continue
        if cur in idx.extracted.platforms_by_id:
            continue
        b = idx.extracted.buildings_by_id.get(cur)
        if b is not None:
            if b.short_class in _SMART_SPLITTER_CLASSES:
                splitter_ids.add(cur)
            if b.category in ("production", "extractor", "generator", "sink"):
                continue
        if depth >= 20:
            continue
        for src, _ in idx.dir_in.get(cur, ()):
            if src not in seen_bwd:
                seen_bwd.add(src)
                q_bwd.append((src, depth + 1))

    overflow_protected_classes: set[str] = set()
    smart_summaries: list[SmartSplitterSummary] = []

    for sp_id in sorted(splitter_ids):
        b = idx.extracted.buildings_by_id[sp_id]
        rules, overflow_ports, real_rule_classes = _format_splitter_rules(b, catalog)

        all_sinks = _forward_sinks_from_node(idx, sp_id)
        for sk in all_sinks:
            owner = m2f.get(sk)
            if owner is None or owner == factory_id:
                sink_ids.add(sk)
        feeds_sink = bool(all_sinks)

        upstream_items, mixed_upstream = _trace_upstream_solid_items(idx, analysis, sp_id)
        distinct_real = real_rule_classes | upstream_items
        has_mixed_input = len(real_rule_classes) >= 2 or mixed_upstream or len(distinct_real) >= 2

        if overflow_ports:
            ovf_sinks = _forward_sinks_from_node(
                idx, sp_id, allowed_first_ports=overflow_ports
            )
            if ovf_sinks:
                # Items sorted by this splitter or flowing into it are overflow-protected
                protected = real_rule_classes or upstream_items
                overflow_protected_classes.update(protected)

        smart_summaries.append(
            SmartSplitterSummary(
                actor_id=short_class_name(sp_id),
                building_class=b.short_class,
                rules=rules,
                feeds_sink=feeds_sink,
                has_mixed_input=has_mixed_input,
            )
        )

    # Also collect items fed directly into any attached AWESOME Sink
    for sk_id in sorted(sink_ids):
        sk_items, _ = _trace_upstream_solid_items(idx, analysis, sk_id, max_depth=12)
        overflow_protected_classes.update(sk_items)

    overflow_protected_names = sorted(
        {
            _lookup_item_meta(catalog, ic)[1]
            for ic in overflow_protected_classes
            if ic and ic not in _SPLITTER_SPECIAL_SHORT
        }
    )

    return FactoryLogisticsSinksAndSplitters(
        awesome_sink_count=len(sink_ids),
        overflow_protected_items=overflow_protected_names,
        smart_splitters=smart_summaries,
    )


# ---------------------------------------------------------------------------
# Item #9b: Compact Per-mPipeNetworkID Summaries
# ---------------------------------------------------------------------------


def build_factory_pipe_networks(
    analysis: FactoryAnalysisResult,
    catalog: GameCatalog,
    factory_id: str,
) -> list[FactoryPipeNetworkSummary]:
    """Build compact FactoryPipeNetworkSummary entries for every pipe network in `factory_id`."""
    idx = _get_or_build_graph_index(analysis, catalog)
    if idx is None:
        return []

    members = analysis.factory_members.get(factory_id, set())
    if not members:
        return []

    # Collect every mPipeNetworkID connected to buildings/extractors/generators in this factory
    factory_net_ids: set[int] = set()
    for aid in members:
        if aid in idx.extracted.buildings_by_id:
            factory_net_ids.update(idx.actor_to_pipe_nets.get(aid, ()))

    if not factory_net_ids:
        return []

    summaries: list[FactoryPipeNetworkSummary] = []

    for nid in sorted(factory_net_ids):
        mems = idx.net_members.get(nid, set())
        if not mems:
            continue

        bldgs = [
            idx.extracted.buildings_by_id[m]
            for m in mems
            if m in idx.extracted.buildings_by_id
        ]

        fluid_cls = idx.net_fluid.get(nid)
        if not fluid_cls:
            for b in bldgs:
                if b.short_class == "Build_OilPump_C":
                    fluid_cls = "Desc_LiquidOil_C"
                    break
                if b.short_class == "Build_WaterPump_C":
                    fluid_cls = "Desc_Water_C"
                    break
                if b.output_inventory and catalog.is_fluid(
                    b.output_inventory[0].item_short_class
                ):
                    fluid_cls = b.output_inventory[0].item_short_class
                    break

        fluid_name = _lookup_item_name(catalog, fluid_cls) if fluid_cls else None

        producers: list[tuple[FactoryBuildingData, float]] = []
        consumers: list[tuple[FactoryBuildingData, float]] = []
        extractors: list[FactoryBuildingData] = []
        factory_byproduct_producers: list[FactoryBuildingData] = []

        if fluid_cls:
            for b in bldgs:
                if b.is_production_paused:
                    continue
                if b.category == "extractor":
                    producers.append((b, _producer_max_rate(b, fluid_cls, catalog)))
                    extractors.append(b)
                elif b.category == "production" and b.recipe_class:
                    rec = catalog.recipes.get(short_class_name(b.recipe_class))
                    if not rec:
                        continue
                    clock = max(0.0, float(b.current_potential))
                    boost = max(1.0, float(b.current_production_boost))
                    for p in rec.get("products", []):
                        if p.get("item_class") == fluid_cls:
                            producers.append(
                                (b, float(p.get("per_min", 0.0)) * clock * boost)
                            )
                            if b.actor_id in members:
                                factory_byproduct_producers.append(b)
                    for ing in rec.get("ingredients", []):
                        if ing.get("item_class") == fluid_cls:
                            consumers.append((b, float(ing.get("per_min", 0.0)) * clock))
                elif b.category == "generator":
                    fuel_short = (
                        short_class_name(b.current_fuel_class)
                        if b.current_fuel_class
                        else None
                    )
                    if fuel_short == fluid_cls or (
                        not fuel_short
                        and b.short_class == "Build_GeneratorFuel_C"
                        and fluid_cls == "Desc_LiquidFuel_C"
                    ):
                        rate = _generator_fuel_rate_per_min(b, catalog, fluid_cls)
                        consumers.append((b, rate))
                    elif (
                        fluid_cls == "Desc_Water_C"
                        and b.short_class in GENERATOR_SUPPLEMENTAL_WATER_M3_MIN
                    ):
                        rate = GENERATOR_SUPPLEMENTAL_WATER_M3_MIN[b.short_class] * max(
                            0.0, float(b.current_potential)
                        )
                        consumers.append((b, rate))

        demand_m3_min = round(sum(r for _, r in consumers), 1)
        min_cut_cap_m3_min = 0.0
        is_looped = False
        tail_consumer_min_eff: float | None = None

        if producers and consumers:
            cap_unbounded = _build_flow_graph(
                mems,
                idx.pipe_adj,
                idx.extracted.pipes_by_id,
                producers,
                consumers,
                bound_producers=False,
                bound_consumers=False,
            )
            raw_min_cut, _ = _edmonds_karp(cap_unbounded, "__SRC__", "__SINK__")
            if raw_min_cut < 1e8:
                min_cut_cap_m3_min = round(raw_min_cut, 1)

            # Order consumers by BFS hop distance from producers inside this pipe network
            dist: dict[str, int] = {}
            bfs_q: deque[str] = deque()
            for p, _ in producers:
                dist[p.actor_id] = 0
                bfs_q.append(p.actor_id)
            while bfs_q:
                u = bfs_q.popleft()
                for v in idx.pipe_adj.get(u, ()):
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

            producer_ids = [p.actor_id for p, _ in producers]
            first_c_id = consumers_sorted[0][0].actor_id
            last_c_id = consumers_sorted[-1][0].actor_id
            entry_junc = _nearest_junction(
                first_c_id, mems, idx.pipe_adj, idx.extracted.connectors_by_id
            )
            tail_junc = _nearest_junction(
                last_c_id, mems, idx.pipe_adj, idx.extracted.connectors_by_id
            )
            tail_target = tail_junc or last_c_id

            disjoint_from_prods = _edge_disjoint_path_count(
                mems, idx.pipe_adj, producer_ids, tail_target
            )
            disjoint_manifold_loop = 0
            if entry_junc is not None and tail_junc is not None and entry_junc != tail_junc:
                disjoint_manifold_loop = _edge_disjoint_path_count(
                    mems, idx.pipe_adj, [entry_junc], tail_junc
                )
            is_looped = (disjoint_from_prods >= 2) or (disjoint_manifold_loop >= 2)

            n_cons = len(consumers_sorted)
            tail_start = max(n_cons // 2, n_cons - max(2, n_cons // 4))
            tail_slice = consumers_sorted[tail_start:] or consumers_sorted[-1:]
            tail_consumer_min_eff = round(
                min(_machine_eff_pct(c) for c, _ in tail_slice), 1
            )
        elif consumers:
            tail_consumer_min_eff = round(
                min(_machine_eff_pct(c) for c, _ in consumers), 1
            )

        extractor_avg_eff: float | None = None
        if extractors:
            extractor_avg_eff = round(
                sum(_machine_eff_pct(e) for e in extractors) / len(extractors), 1
            )

        has_recycled_byproduct_input = bool(extractors) and bool(
            factory_byproduct_producers
        )

        summaries.append(
            FactoryPipeNetworkSummary(
                pipe_network_id=nid,
                fluid_item_class=fluid_cls,
                fluid_item_name=fluid_name,
                demand_m3_min=demand_m3_min,
                min_cut_cap_m3_min=min_cut_cap_m3_min,
                is_looped=is_looped,
                has_recycled_byproduct_input=has_recycled_byproduct_input,
                extractor_avg_eff=extractor_avg_eff,
                tail_consumer_min_eff=tail_consumer_min_eff,
            )
        )

    return summaries


# ---------------------------------------------------------------------------
# Combined FactoryDetail Enrichment Helper
# ---------------------------------------------------------------------------


def enrich_factory_detail_with_logistics(
    detail: FactoryDetail,
    analysis: FactoryAnalysisResult,
    catalog: GameCatalog,
) -> FactoryDetail:
    """Return a copy of `detail` enriched with input sources, sinks/splitters, and pipe networks."""
    sources_by_item = trace_factory_input_sources(analysis, catalog, detail.factory_id)
    enriched_inputs = [
        inp.model_copy(
            update={"sources": sources_by_item.get(short_class_name(inp.item_class), [])}
        )
        for inp in detail.inputs
    ]
    sinks_and_splitters = build_factory_sinks_and_splitters(
        analysis, catalog, detail.factory_id
    )
    pipe_networks = build_factory_pipe_networks(analysis, catalog, detail.factory_id)

    return detail.model_copy(
        update={
            "inputs": enriched_inputs,
            "logistics_sinks_and_splitters": sinks_and_splitters,
            "pipe_networks": pipe_networks,
        }
    )


__all__ = [
    "build_factory_pipe_networks",
    "build_factory_sinks_and_splitters",
    "enrich_factory_detail_with_logistics",
    "trace_factory_input_sources",
]
