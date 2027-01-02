"""Train consist analysis, vehicle-slot bay alignment, diagnostics, and loop optimizer.

Implements Satisfactory 1.2.6 ground-truth semantics:
- Vehicle-slot consist alignment: Slot 0 = lead locomotive at station head,
  preserving rear locomotives and modeling push-pull (`L-Wr-W-Lr`) slot reversal,
  and respecting `mIsOrientationReversed` on both vehicles and platforms.
- Single `BP_FreightWagon_C` class: infers solid vs. fluid role from cargo or
  planned route item (empty wagon docks at either); fluid capacity = 1600 m3
  (32 * 50,000 L), solid capacity = 32 * true 1.2.6 stack size.
- Corrected `mIsInLoadMode` default TRUE (omitted = LOAD, False = UNLOAD) with
  physical belt/pipe direction checks, soft `<-`/`->` station-name hints, and
  fluid-platform flip lock.
- Zero unsaved runtime fields read; docked state derived from saved station
  `mDockingLocomotive` and platform `mHasDockedActor`/`mIsLoadUnloading`;
  stalled state inferred strictly from cross-save deltas (`inferred=True`).
- Car-simulated stop-instance loop optimizer: exact Held-Karp DP capped at
  <= 12 stops, 2-opt/3-opt + simulated annealing above 12 stops.
"""

from __future__ import annotations

import math
import random
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

from app.analysis.factories import (
    build_concise_station_label,
    compute_direction_mismatch,
    compute_physical_direction,
)
from app.analysis.rail_graph import RailGraph, canonical_station_id
from app.analysis.regions import classify_region_label
from app.infra.catalog import FALLBACK_BELT_RATES, FALLBACK_PIPE_RATES, GameCatalog
from app.parser.domain_extract import (
    DockingRuleSetData,
    FactoryConnectionData,
    InventoryItemData,
    PipeConnectionData,
    TrainData,
    TrainPlatformData,
    TrainStationData,
    TrainVehicleData,
    extract_factory_connections,
    extract_pipe_connections,
    extract_platform_connections,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
    short_class_name,
    unreal_cm_to_m,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    CarCapacityDetail,
    CarSimStep,
    DockingDefinition,
    DockingRuleSetSchema,
    InventoryEntry,
    OptimizeLoopRequest,
    OptimizeLoopResponse,
    PlatformBayDetail,
    SimulateRouteRequest,
    SimulateRouteResponse,
    SimulatedCarThroughput,
    SimulatedLegDetail,
    SlotBayMatch,
    StationBayChip,
    StationDetail,
    StationVisitingTrain,
    StopBayAlignment,
    TimetableStopDetail,
    TrainDetail,
    TrainDiagnostic,
    TrainVehicleSlot,
    UnreachableLegSchema,
    Vec2M,
    Vec3M,
)

FG_NONE_DESCRIPTOR = "/Script/FactoryGame.FGNoneDescriptor"
DESC_NONE_BLUEPRINT = "/Game/FactoryGame/Resource/FilteringRules/Desc_None.Desc_None_C"
EXACT_HELD_KARP_MAX_STOPS = 12
FREIGHT_WAGON_SLOTS = 32
FREIGHT_PLATFORM_SLOTS = 48
FLUID_CAR_CAPACITY_M3 = 1600.0
FLUID_PLATFORM_CAPACITY_M3 = 2400.0
STALLED_INFERRED_MIN_DT_SEC = 180.0
LOOPING_MIN_DT_SEC = 600
LOOPING_MIN_MOVEMENT_M = 20.0
LOOPING_MIN_VELOCITY_M_S = 1.0

# Speed model constants (calibrated around Satisfactory 1.2.6 locomotive physics)
EFFECTIVE_CRUISE_SPEED_M_S = 26.0  # ~93.6 km/h average accounting for grades & signals
ACCEL_BRAKE_OVERHEAD_SEC = 12.0  # per leg acceleration/deceleration penalty
NOOP_STOP_OVERHEAD_SEC = 8.0

_EXPORT_ARROW_RE = re.compile(r"<-")
_IMPORT_ARROW_RE = re.compile(r"->")


def canonical_train_id(actor_id: str) -> str:
    """Return URL-safe canonical train ID from a BP_Train_C actor_id."""
    return short_class_name(actor_id)


def _normalize_docking_definition(raw_enum: str) -> DockingDefinition:
    if "TDD_FullyLoadUnload" in raw_enum:
        return "TDD_FullyLoadUnload"
    return "TDD_LoadUnloadOnce"


def _is_none_descriptor(path: str) -> bool:
    short = short_class_name(path)
    return (
        path == FG_NONE_DESCRIPTOR
        or path == DESC_NONE_BLUEPRINT
        or short in ("FGNoneDescriptor", "Desc_None_C")
    )


def _is_wildcard_descriptor(path: str) -> bool:
    short = short_class_name(path)
    return (
        path == "/Script/FactoryGame.FGWildCardDescriptor"
        or path == "/Game/FactoryGame/Resource/FilteringRules/Desc_Wildcard.Desc_Wildcard_C"
        or short in ("FGWildCardDescriptor", "Desc_Wildcard_C")
    )


def _classify_filter(descriptors: list[str]) -> tuple[Literal["all", "none", "explicit"], list[str]]:
    """Classify a Satisfactory Load/Unload filter array.

    - Empty list `[]` or wildcard (`FGWildCardDescriptor` / `Desc_Wildcard_C`) means ALL items.
    - Contains `FGNoneDescriptor` (and no real items) means NONE.
    - Otherwise explicit list of short item class names.
    """
    if not descriptors:
        return "all", []
    if any(d and _is_wildcard_descriptor(d) for d in descriptors):
        return "all", []
    real_items = [short_class_name(d) for d in descriptors if d and not _is_none_descriptor(d)]
    if not real_items:
        return "none", []
    return "explicit", real_items


def _filter_allows_item(descriptors: list[str], item_short_class: str | None) -> bool:
    kind, items = _classify_filter(descriptors)
    if kind == "none":
        return False
    if kind == "all":
        return True
    if not item_short_class:
        return True
    return item_short_class in items


def _safe_item_display_name(catalog: GameCatalog, item_short_class: str) -> str:
    try:
        return str(catalog.get_item(item_short_class).get("display_name", item_short_class))
    except Exception:
        return item_short_class


def _safe_stack_size(catalog: GameCatalog, item_short_class: str) -> int:
    try:
        return catalog.get_stack_size(item_short_class)
    except Exception:
        return 100


def _safe_is_fluid(catalog: GameCatalog, item_short_class: str, fallback: bool = False) -> bool:
    try:
        return catalog.is_fluid(item_short_class)
    except Exception:
        return fallback


def _aggregate_inventory(
    items: list[InventoryItemData],
    catalog: GameCatalog,
    *,
    solid_slot_capacity: int,
    fluid_m3_capacity: float,
) -> tuple[list[InventoryEntry], float, Literal["empty", "solid", "fluid"]]:
    """Aggregate InventoryItemData by item class and compute fill percentage & cargo type."""
    if not items:
        return [], 0.0, "empty"

    by_item: dict[str, tuple[float, Literal["items", "m3"], bool]] = {}
    for entry in items:
        prev = by_item.get(entry.item_short_class)
        is_fl = _safe_is_fluid(catalog, entry.item_short_class, fallback=entry.is_fluid)
        unit: Literal["items", "m3"] = "m3" if is_fl else "items"
        qty = (entry.raw_num_items / 1000.0) if is_fl else float(entry.raw_num_items)
        if prev is None:
            by_item[entry.item_short_class] = (qty, unit, is_fl)
        else:
            by_item[entry.item_short_class] = (prev[0] + qty, unit, prev[2] or is_fl)

    any_fluid = any(v[2] for v in by_item.values())
    total_fill_frac = 0.0
    entries: list[InventoryEntry] = []

    for short_cls, (qty, unit, is_fl) in sorted(by_item.items(), key=lambda kv: -kv[1][0]):
        if is_fl:
            item_fill_frac = qty / fluid_m3_capacity if fluid_m3_capacity > 0 else 0.0
        else:
            stack = max(1, _safe_stack_size(catalog, short_cls))
            slots_used = qty / stack
            item_fill_frac = slots_used / solid_slot_capacity if solid_slot_capacity > 0 else 0.0
        total_fill_frac += item_fill_frac
        entries.append(
            InventoryEntry(
                item_class=short_cls,
                display_name=_safe_item_display_name(catalog, short_cls),
                quantity=round(qty, 2),
                unit=unit,
                fill_pct=round(min(100.0, item_fill_frac * 100.0), 1),
            )
        )

    cargo_type: Literal["empty", "solid", "fluid"] = "fluid" if any_fluid else "solid"
    return entries, round(min(100.0, total_fill_frac * 100.0), 1), cargo_type


def _schema_rule_from_data(rule: DockingRuleSetData) -> DockingRuleSetSchema:
    return DockingRuleSetSchema(
        docking_definition=_normalize_docking_definition(rule.docking_definition),
        dock_for_duration=float(rule.dock_for_duration),
        is_duration_and_rule=bool(rule.is_duration_and_rule),
        ignore_if_blocked_by_filters=bool(rule.ignore_if_blocked_by_filters),
        load_filter_descriptors=list(rule.load_filter_descriptors),
        unload_filter_descriptors=list(rule.unload_filter_descriptors),
    )


def _estimate_stop_dwell_sec(
    rule: DockingRuleSetSchema,
    load_cycle_sec: float,
) -> float:
    """Estimate dwell time (seconds) for one stop given its docking rule set."""
    load_kind, _ = _classify_filter(rule.load_filter_descriptors)
    unload_kind, _ = _classify_filter(rule.unload_filter_descriptors)
    if load_kind == "none" and unload_kind == "none":
        return NOOP_STOP_OVERHEAD_SEC

    base_sec = load_cycle_sec
    if rule.is_duration_and_rule:
        return max(base_sec, float(rule.dock_for_duration))
    return base_sec


def _estimate_loop_time_min(
    leg_distances_m: list[float],
    stop_rules: list[DockingRuleSetSchema],
    load_cycle_sec: float,
    cruise_speed_m_s: float = EFFECTIVE_CRUISE_SPEED_M_S,
) -> float:
    """Estimate total loop time in minutes using calibrated speed + 27s load-cycle model."""
    if not stop_rules:
        return 0.0
    total_sec = 0.0
    for idx, rule in enumerate(stop_rules):
        total_sec += _estimate_stop_dwell_sec(rule, load_cycle_sec)
        dist_m = leg_distances_m[idx] if idx < len(leg_distances_m) else 0.0
        if dist_m > 0.0 and math.isfinite(dist_m):
            accel_pen = min(ACCEL_BRAKE_OVERHEAD_SEC, dist_m / 15.0)
            total_sec += (dist_m / max(1.0, cruise_speed_m_s)) + accel_pen
    return round(total_sec / 60.0, 2)


def _conduit_rated_cap_per_min(
    world: SaveWorld,
    catalog: GameCatalog,
    connected_component: str,
    *,
    is_pipe: bool,
) -> float:
    """Resolve the rated throughput (items/min or m3/min) of a connected belt, lift, or pipe."""
    if not connected_component or "." not in connected_component:
        return 0.0
    outer_path = connected_component.rsplit(".", 1)[0]
    span = world.get_span(outer_path)
    if span is None:
        return 0.0
    short_cls = short_class_name(span.class_path)
    if is_pipe:
        try:
            return float(catalog.get_pipe_max_rate(short_cls))
        except Exception:
            return float(FALLBACK_PIPE_RATES.get(short_cls, 0.0))
    try:
        return float(catalog.get_belt_max_rate(short_cls))
    except Exception:
        return float(FALLBACK_BELT_RATES.get(short_cls, 0.0))


@dataclass(slots=True)
class _PlatformConduitStats:
    has_in: bool = False
    has_out: bool = False
    in_count: int = 0
    in_cap: float = 0.0
    out_count: int = 0
    out_cap: float = 0.0


def _extract_platform_conduit_stats(
    world: SaveWorld,
    catalog: GameCatalog,
    platform_actor_ids: set[str],
    factory_conns: list[FactoryConnectionData] | None = None,
    pipe_conns: list[PipeConnectionData] | None = None,
) -> dict[str, _PlatformConduitStats]:
    """Extract connected belt/pipe counts, directions, and rated tier capacities per platform."""
    fconns = factory_conns if factory_conns is not None else extract_factory_connections(world)
    pconns = pipe_conns if pipe_conns is not None else extract_pipe_connections(world)

    stats: dict[str, _PlatformConduitStats] = {
        pid: _PlatformConduitStats() for pid in platform_actor_ids
    }

    for fc in fconns:
        if fc.outer_path not in stats or not fc.connected_component:
            continue
        st = stats[fc.outer_path]
        suffix = fc.component_id.rsplit(".", 1)[-1]
        cap = _conduit_rated_cap_per_min(world, catalog, fc.connected_component, is_pipe=False)
        if "Input" in suffix:
            st.has_in = True
            st.in_count += 1
            st.in_cap += cap
        elif "Output" in suffix:
            st.has_out = True
            st.out_count += 1
            st.out_cap += cap

    for pc in pconns:
        if pc.outer_path not in stats or not pc.connected_component:
            continue
        st = stats[pc.outer_path]
        suffix = pc.component_id.rsplit(".", 1)[-1]
        cap = _conduit_rated_cap_per_min(world, catalog, pc.connected_component, is_pipe=True)
        if "Input" in suffix:
            st.has_in = True
            st.in_count += 1
            st.in_cap += cap
        elif "Output" in suffix:
            st.has_out = True
            st.out_count += 1
            st.out_cap += cap

    return stats


def _extract_platform_belt_directions(
    world: SaveWorld,
    platform_actor_ids: set[str],
    factory_conns: list[FactoryConnectionData] | None = None,
    pipe_conns: list[PipeConnectionData] | None = None,
) -> dict[str, tuple[bool, bool]]:
    """Return `platform_actor_id -> (has_input_connected, has_output_connected)`."""
    fconns = factory_conns if factory_conns is not None else extract_factory_connections(world)
    pconns = pipe_conns if pipe_conns is not None else extract_pipe_connections(world)

    has_in: dict[str, bool] = {}
    has_out: dict[str, bool] = {}

    for fc in fconns:
        if fc.outer_path not in platform_actor_ids or not fc.connected_component:
            continue
        suffix = fc.component_id.rsplit(".", 1)[-1]
        if "Input" in suffix:
            has_in[fc.outer_path] = True
        elif "Output" in suffix:
            has_out[fc.outer_path] = True

    for pc in pconns:
        if pc.outer_path not in platform_actor_ids or not pc.connected_component:
            continue
        suffix = pc.component_id.rsplit(".", 1)[-1]
        if "Input" in suffix:
            has_in[pc.outer_path] = True
        elif "Output" in suffix:
            has_out[pc.outer_path] = True

    return {pid: (has_in.get(pid, False), has_out.get(pid, False)) for pid in platform_actor_ids}


def _annotate_sibling_bay_imbalances(
    bay_details: list[PlatformBayDetail],
    bay_strip: list[StationBayChip],
) -> None:
    """Detect and annotate uneven fill% or belt count across sibling bays at one station.

    Triggers when 2+ bays at the same station carry the same item in the same mode
    (load/unload) and either:
    - fill% diverges by more than 50 percentage points, OR
    - belt counts differ sharply (max_belts >= 2 * min_belts with max_belts > 0).
    """
    groups: dict[tuple[str, str], list[int]] = {}
    for idx, chip in enumerate(bay_strip):
        if chip.mode not in ("load", "unload") or not chip.item_class:
            continue
        groups.setdefault((chip.mode, chip.item_class), []).append(idx)

    for (_mode, _item_cls), indices in groups.items():
        if len(indices) < 2:
            continue
        chips = [bay_strip[i] for i in indices]
        hi_fill = max(chips, key=lambda c: c.fill_pct)
        lo_fill = min(chips, key=lambda c: c.fill_pct)
        fill_div = hi_fill.fill_pct - lo_fill.fill_pct

        hi_belts = max(chips, key=lambda c: (c.belt_count, c.connected_belt_cap_per_min))
        lo_belts = min(chips, key=lambda c: (c.belt_count, c.connected_belt_cap_per_min))
        fill_imbalanced = fill_div > 50.0
        belt_imbalanced = hi_belts.belt_count > 0 and hi_belts.belt_count >= 2 * lo_belts.belt_count

        if not (fill_imbalanced or belt_imbalanced):
            continue

        item_label = hi_fill.item_name or hi_fill.item_class or "cargo"
        if fill_imbalanced and belt_imbalanced:
            msg = (
                f"Sibling bay imbalance: Bay {hi_fill.bay_index} at {hi_fill.fill_pct:.0f}% "
                f"({hi_fill.belt_count} belt(s)) vs Bay {lo_fill.bay_index} at "
                f"{lo_fill.fill_pct:.0f}% ({lo_fill.belt_count} belt(s)) for {item_label}"
            )
        elif fill_imbalanced:
            msg = (
                f"Sibling bay imbalance: Bay {hi_fill.bay_index} at {hi_fill.fill_pct:.0f}% "
                f"vs Bay {lo_fill.bay_index} at {lo_fill.fill_pct:.0f}% for {item_label}"
            )
        else:
            msg = (
                f"Sibling bay imbalance: Bay {hi_belts.bay_index} has {hi_belts.belt_count} belt(s) "
                f"({hi_belts.connected_belt_cap_per_min:.0f}/min) vs Bay {lo_belts.bay_index} with "
                f"{lo_belts.belt_count} belt(s) ({lo_belts.connected_belt_cap_per_min:.0f}/min) "
                f"for {item_label}"
            )

        for i in indices:
            bay_strip[i].imbalance_warning = msg
            if i < len(bay_details):
                bay_details[i].imbalance_warning = msg


def _station_name_mode_hint(station_name: str) -> Literal["load", "unload", "mixed", "none"]:
    """Parse soft `<-` (export/load) and `->` (import/unload) hints from station names."""
    has_export = bool(_EXPORT_ARROW_RE.search(station_name))
    has_import = bool(_IMPORT_ARROW_RE.search(station_name))
    if has_export and has_import:
        return "mixed"
    if has_export:
        return "load"
    if has_import:
        return "unload"
    return "none"


def _extract_factory_demand_by_station(factories_result: Any) -> dict[str, dict[str, float]]:
    """Extract optional station_name/station_id -> {item_short_class: demand_per_min} from factories."""
    demand: dict[str, dict[str, float]] = {}
    if factories_result is None:
        return demand
    factories = (
        getattr(factories_result, "all_factories", None)
        or getattr(factories_result, "factories", None)
    )
    if factories is None and isinstance(factories_result, list):
        factories = factories_result
    if not factories:
        return demand

    for fac in factories:
        serving = list(getattr(fac, "serving_stations", None) or [])
        attached = list(getattr(fac, "attached_station_ids", None) or [])
        st_keys: set[str] = set()
        for st_ref in serving + attached:
            raw_ref = str(st_ref)
            if raw_ref:
                st_keys.add(raw_ref)
                short_ref = short_class_name(raw_ref)
                if short_ref:
                    st_keys.add(short_ref)
        inputs = getattr(fac, "inputs", None) or []
        for st_key in st_keys:
            bucket = demand.setdefault(st_key, {})
            for ir in inputs:
                cls_name = short_class_name(getattr(ir, "item_class", ""))
                rate = float(getattr(ir, "max_rate_per_min", None) or getattr(ir, "rate_per_min", 0.0) or 0.0)
                if cls_name and rate > 0:
                    bucket[cls_name] = bucket.get(cls_name, 0.0) + rate
    return demand


# ---------------------------------------------------------------------------
# Car-Simulated Stop-Instance Loop Optimizer
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _StopSlotAction:
    """Simulated cargo action for one freight wagon slot at one stop instance."""

    mode: Literal["load", "unload", "none"]
    item_class: str | None = None
    delta_fraction: float = 0.5


@dataclass(slots=True)
class _StopSimProfile:
    """Precomputed simulation profile for one stop instance."""

    stop_index: int
    station_id: str
    station_name: str
    slot_actions: dict[int, _StopSlotAction] = field(default_factory=dict)


def simulate_stop_order(
    order: list[int],
    profiles: list[_StopSimProfile],
    wagon_slots: list[int],
    initial_cargo: dict[int, tuple[str | None, float]] | None = None,
) -> tuple[bool, str | None, list[CarSimStep]]:
    """Simulate per-wagon fill and contamination around a directed cyclic stop order.

    Runs 2 revolutions over `order`: revolution 1 establishes steady-state cyclic
    carryover, and revolution 2 checks steady-state overflow/contamination and
    records the `CarSimStep` trace.
    """
    if not order or not wagon_slots:
        trace = [
            CarSimStep(
                stop_index=idx,
                station_name=profiles[idx].station_name,
                car_fills_pct={},
                overflow_detected=False,
                contamination_detected=False,
            )
            for idx in order
        ]
        return True, None, trace

    # Determine whether any slot has both load and unload stops in the loop
    slot_has_unload: dict[int, bool] = {s: False for s in wagon_slots}
    slot_load_count: dict[int, int] = {s: 0 for s in wagon_slots}
    slot_unload_count: dict[int, int] = {s: 0 for s in wagon_slots}
    for idx in order:
        prof = profiles[idx]
        for s in wagon_slots:
            act = prof.slot_actions.get(s)
            if act is None:
                continue
            if act.mode == "load":
                slot_load_count[s] += 1
            elif act.mode == "unload":
                slot_has_unload[s] = True
                slot_unload_count[s] += 1

    # State per wagon slot: [current_item_class | None, fill_fraction]
    state_item: dict[int, str | None] = {}
    state_fill: dict[int, float] = {}
    for s in wagon_slots:
        if initial_cargo and s in initial_cargo:
            state_item[s] = initial_cargo[s][0]
            state_fill[s] = max(0.0, min(1.0, initial_cargo[s][1]))
        else:
            state_item[s] = None
            state_fill[s] = 0.0

    feasible = True
    reason: str | None = None
    trace: list[CarSimStep] = []

    for rev in (0, 1):
        for stop_idx in order:
            prof = profiles[stop_idx]
            step_overflow = False
            step_contam = False
            fills_pct: dict[int, float] = {}

            for s in wagon_slots:
                act = prof.slot_actions.get(s)
                if act is not None and act.mode == "load":
                    cur_item = state_item[s]
                    cur_fill = state_fill[s]
                    # Contamination: loading a different item into a non-empty car
                    if (
                        cur_item is not None
                        and act.item_class is not None
                        and cur_item != act.item_class
                        and cur_fill > 0.01
                    ):
                        step_contam = True
                        if rev == 1:
                            feasible = False
                            if reason is None:
                                reason = (
                                    f"Car slot {s} contamination at stop {stop_idx} "
                                    f"({prof.station_name}): holds {cur_item}, attempted to load {act.item_class}."
                                )
                    else:
                        if act.item_class is not None:
                            state_item[s] = act.item_class
                        # Overflow: loading into an already full car when loop has multiple pickups
                        new_fill = cur_fill + act.delta_fraction
                        if new_fill > 1.0 + 1e-6 and slot_load_count[s] > 1 and slot_has_unload[s]:
                            step_overflow = True
                            if rev == 1:
                                feasible = False
                                if reason is None:
                                    reason = (
                                        f"Car slot {s} overflow at stop {stop_idx} "
                                        f"({prof.station_name}): consecutive pickups exceed 100% capacity."
                                    )
                        state_fill[s] = min(1.0, new_fill)

                elif act is not None and act.mode == "unload":
                    cur_item = state_item[s]
                    cur_fill = state_fill[s]
                    if act.item_class is None or cur_item is None or cur_item == act.item_class:
                        new_fill = max(0.0, cur_fill - act.delta_fraction)
                        state_fill[s] = new_fill
                        if new_fill <= 0.01:
                            state_fill[s] = 0.0
                            state_item[s] = None

                fills_pct[s] = round(state_fill[s] * 100.0, 1)

            if rev == 1:
                trace.append(
                    CarSimStep(
                        stop_index=stop_idx,
                        station_name=prof.station_name,
                        car_fills_pct=fills_pct,
                        overflow_detected=step_overflow,
                        contamination_detected=step_contam,
                    )
                )

    return feasible, reason, trace


def _tour_distance(order: list[int], dist_matrix: list[list[float]]) -> float:
    n = len(order)
    if n < 2:
        return 0.0
    total = 0.0
    for i in range(n):
        d = dist_matrix[order[i]][order[(i + 1) % n]]
        if not math.isfinite(d):
            return math.inf
        total += d
    return total


def _held_karp_exact(dist_matrix: list[list[float]]) -> tuple[list[int] | None, float]:
    """Exact asymmetric TSP over stop instances `0..n-1` with stop 0 anchored.

    Strictly called only when `3 <= n <= EXACT_HELD_KARP_MAX_STOPS` (12).
    """
    n = len(dist_matrix)
    if n <= 2:
        order = list(range(n))
        return order, _tour_distance(order, dist_matrix)

    m = n - 1  # non-anchor vertices 1..n-1 mapped to bit 0..m-1
    full_mask = (1 << m) - 1
    inf = math.inf

    # dp[mask][j] = min cost from 0 visiting bitmask `mask` ending at vertex j+1
    dp: list[list[float]] = [[inf] * m for _ in range(1 << m)]
    parent: list[list[int]] = [[-1] * m for _ in range(1 << m)]

    for j in range(m):
        d = dist_matrix[0][j + 1]
        if math.isfinite(d):
            dp[1 << j][j] = d

    for mask in range(1, full_mask + 1):
        row = dp[mask]
        for j in range(m):
            if not (mask & (1 << j)):
                continue
            cost_j = row[j]
            if not math.isfinite(cost_j):
                continue
            src_v = j + 1
            rem = full_mask ^ mask
            while rem:
                lsb = rem & -rem
                k = lsb.bit_length() - 1
                rem ^= lsb
                d = dist_matrix[src_v][k + 1]
                if not math.isfinite(d):
                    continue
                nc = cost_j + d
                nmask = mask | lsb
                if nc < dp[nmask][k]:
                    dp[nmask][k] = nc
                    parent[nmask][k] = j

    best_cost = inf
    best_last = -1
    for j in range(m):
        c = dp[full_mask][j]
        back = dist_matrix[j + 1][0]
        if math.isfinite(c) and math.isfinite(back):
            tot = c + back
            if tot < best_cost:
                best_cost = tot
                best_last = j

    if best_last < 0:
        return None, inf

    rev_path: list[int] = []
    mask = full_mask
    cur = best_last
    while cur >= 0:
        rev_path.append(cur + 1)
        prev_j = parent[mask][cur]
        mask ^= 1 << cur
        cur = prev_j
    rev_path.append(0)
    rev_path.reverse()
    return rev_path, best_cost


def _branch_and_bound_feasible(
    dist_matrix: list[list[float]],
    profiles: list[_StopSimProfile],
    wagon_slots: list[int],
    initial_cargo: dict[int, tuple[str | None, float]] | None,
    seed_order: list[int],
    seed_cost: float,
    *,
    max_nodes: int = 40000,
) -> tuple[list[int], float]:
    """Exact branch-and-bound search over stop permutations for <= 12 stops with car simulation."""
    n = len(dist_matrix)
    best_order = list(seed_order)
    best_cost = seed_cost

    # Precompute outgoing minimum edge per node for admissible lower bound
    min_out = [
        min((dist_matrix[i][j] for j in range(n) if j != i), default=0.0)
        for i in range(n)
    ]
    if any(not math.isfinite(v) for v in min_out):
        return best_order, best_cost

    # Order candidate next vertices by ascending edge distance
    sorted_nbs = [
        sorted((j for j in range(1, n) if j != i and math.isfinite(dist_matrix[i][j])), key=lambda j: dist_matrix[i][j])
        for i in range(n)
    ]

    nodes_visited = 0
    path = [0]
    visited = [False] * n
    visited[0] = True
    rem_lb_total = sum(min_out[1:])

    def dfs(last: int, cost_so_far: float, rem_lb: float) -> None:
        nonlocal best_order, best_cost, nodes_visited
        if nodes_visited >= max_nodes:
            return
        nodes_visited += 1

        if len(path) == n:
            back = dist_matrix[last][0]
            if not math.isfinite(back):
                return
            total = cost_so_far + back
            if total < best_cost - 1e-6:
                ok, _, _ = simulate_stop_order(path, profiles, wagon_slots, initial_cargo)
                if ok:
                    best_cost = total
                    best_order = list(path)
            return

        if cost_so_far + rem_lb >= best_cost - 1e-6:
            return

        for nxt in sorted_nbs[last]:
            if visited[nxt]:
                continue
            step = dist_matrix[last][nxt]
            new_cost = cost_so_far + step
            new_lb = rem_lb - min_out[nxt]
            if new_cost + new_lb >= best_cost - 1e-6:
                continue
            visited[nxt] = True
            path.append(nxt)
            dfs(nxt, new_cost, new_lb)
            path.pop()
            visited[nxt] = False

    dfs(0, 0.0, rem_lb_total)
    return best_order, best_cost


def _two_opt_annealing(
    dist_matrix: list[list[float]],
    profiles: list[_StopSimProfile],
    wagon_slots: list[int],
    initial_cargo: dict[int, tuple[str | None, float]] | None,
    *,
    car_simulated: bool,
    rng_seed: int = 42,
) -> tuple[list[int], float]:
    """2-opt / Or-opt (3-opt relocate) + Simulated Annealing heuristic for > 12 stops."""
    n = len(dist_matrix)
    cur_order = list(range(n))
    cur_cost = _tour_distance(cur_order, dist_matrix)

    def is_valid(order: list[int]) -> bool:
        if not car_simulated:
            return True
        ok, _, _ = simulate_stop_order(order, profiles, wagon_slots, initial_cargo)
        return ok

    # Try greedy nearest-neighbor starting from stop 0 as an alternative seed
    nn_order = [0]
    used = {0}
    while len(nn_order) < n:
        last = nn_order[-1]
        best_j = -1
        best_d = math.inf
        for j in range(1, n):
            if j not in used and dist_matrix[last][j] < best_d:
                best_d = dist_matrix[last][j]
                best_j = j
        if best_j < 0:
            break
        nn_order.append(best_j)
        used.add(best_j)
    if len(nn_order) == n:
        nn_cost = _tour_distance(nn_order, dist_matrix)
        if nn_cost < cur_cost and is_valid(nn_order):
            cur_order = nn_order
            cur_cost = nn_cost

    best_order = list(cur_order)
    best_cost = cur_cost

    # Phase 1: Steepest-descent 2-opt (segment reversal) + Or-opt (1- and 2-node relocation, a 3-opt subset)
    improved = True
    max_passes = 25
    passes = 0
    while improved and passes < max_passes:
        improved = False
        passes += 1

        # Or-opt single-node and 2-node relocations (preserves directed orientation!)
        for seg_len in (1, 2):
            for i in range(1, n - seg_len + 1):
                seg = cur_order[i : i + seg_len]
                rest = cur_order[:i] + cur_order[i + seg_len :]
                for pos in range(1, len(rest) + 1):
                    if pos == i:
                        continue
                    cand = rest[:pos] + seg + rest[pos:]
                    c = _tour_distance(cand, dist_matrix)
                    if c < cur_cost - 1e-6 and is_valid(cand):
                        cur_order = cand
                        cur_cost = c
                        if c < best_cost - 1e-6:
                            best_order = list(cand)
                            best_cost = c
                        improved = True
                        break
                if improved:
                    break
            if improved:
                break

        if improved:
            continue

        # 2-opt segment reversals
        for i in range(1, n - 1):
            for j in range(i + 1, n):
                cand = cur_order[:i] + list(reversed(cur_order[i : j + 1])) + cur_order[j + 1 :]
                c = _tour_distance(cand, dist_matrix)
                if c < cur_cost - 1e-6 and is_valid(cand):
                    cur_order = cand
                    cur_cost = c
                    if c < best_cost - 1e-6:
                        best_order = list(cand)
                        best_cost = c
                    improved = True
                    break
            if improved:
                break

    # Phase 2: Simulated Annealing with mixed Or-opt, swap, and 2-opt moves
    rng = random.Random(rng_seed)
    temp = max(50.0, best_cost * 0.08 if math.isfinite(best_cost) else 500.0)
    cooling = 0.992
    iterations = min(600, max(200, n * 25))
    cur_order = list(best_order)
    cur_cost = best_cost

    for _ in range(iterations):
        if temp < 1.0:
            break
        move_type = rng.randrange(3)
        if move_type == 0 and n > 3:
            # Relocate a single stop (Or-opt)
            i = rng.randrange(1, n)
            j = rng.randrange(1, n)
            if i == j:
                continue
            cand = list(cur_order)
            node = cand.pop(i)
            cand.insert(j, node)
        elif move_type == 1:
            # 2-opt reverse
            i = rng.randrange(1, n - 1)
            j = rng.randrange(i + 1, n)
            cand = cur_order[:i] + list(reversed(cur_order[i : j + 1])) + cur_order[j + 1 :]
        else:
            # Swap two non-anchor stops
            i = rng.randrange(1, n)
            j = rng.randrange(1, n)
            if i == j:
                continue
            cand = list(cur_order)
            cand[i], cand[j] = cand[j], cand[i]

        c = _tour_distance(cand, dist_matrix)
        if not math.isfinite(c):
            temp *= cooling
            continue
        delta = c - cur_cost
        if delta < -1e-6 or (delta >= 0.0 and rng.random() < math.exp(-delta / temp)):
            if is_valid(cand):
                cur_order = cand
                cur_cost = c
                if c < best_cost - 1e-6:
                    best_order = list(cand)
                    best_cost = c
        temp *= cooling

    return best_order, best_cost


def optimize_stop_instances(
    dist_matrix: list[list[float]],
    profiles: list[_StopSimProfile],
    wagon_slots: list[int],
    *,
    mode: Literal["cyclic", "car_simulated"] = "car_simulated",
    initial_cargo: dict[int, tuple[str | None, float]] | None = None,
) -> tuple[
    Literal["held_karp_exact", "two_opt_annealing", "unchanged"],
    list[int],
    float,
    bool,
    str | None,
    list[CarSimStep],
]:
    """Core stop-instance loop optimizer supporting cyclic and car_simulated modes.

    Strictly enforces `EXACT_HELD_KARP_MAX_STOPS = 12`:
    - `n <= 2`: returns `unchanged`.
    - `3 <= n <= 12`: runs exact Held-Karp DP (`held_karp_exact`), with
      feasibility-pruned branch-and-bound fallback when `car_simulated` rejects
      the unconstrained shortest tour.
    - `n > 12`: runs 2-opt/Or-opt + simulated annealing (`two_opt_annealing`).
    """
    n = len(dist_matrix)
    current_order = list(range(n))
    current_dist = _tour_distance(current_order, dist_matrix)

    if n <= 2:
        ok, reason, trace = simulate_stop_order(
            current_order, profiles, wagon_slots, initial_cargo
        )
        return "unchanged", current_order, current_dist, ok, reason, trace

    if n <= EXACT_HELD_KARP_MAX_STOPS:
        algo: Literal["held_karp_exact", "two_opt_annealing", "unchanged"] = "held_karp_exact"
        hk_order, hk_dist = _held_karp_exact(dist_matrix)
        if hk_order is None or not math.isfinite(hk_dist):
            ok, reason, trace = simulate_stop_order(
                current_order, profiles, wagon_slots, initial_cargo
            )
            return "unchanged", current_order, current_dist, False, "Unreachable stops prevent full cyclic tour.", trace

        if mode == "cyclic":
            ok, reason, trace = simulate_stop_order(
                hk_order, profiles, wagon_slots, initial_cargo
            )
            return algo, hk_order, hk_dist, True, None, trace

        # car_simulated mode: verify if unconstrained Held-Karp optimum is already feasible
        hk_ok, hk_reason, hk_trace = simulate_stop_order(
            hk_order, profiles, wagon_slots, initial_cargo
        )
        if hk_ok:
            return algo, hk_order, hk_dist, True, None, hk_trace

        # Unconstrained optimum violated car simulation; search for optimal feasible order
        cur_ok, cur_reason, cur_trace = simulate_stop_order(
            current_order, profiles, wagon_slots, initial_cargo
        )
        seed_order = current_order
        seed_cost = current_dist if cur_ok else math.inf

        # Seed with fast feasible local search first to tighten the branch-and-bound upper bound
        heur_order, heur_cost = _two_opt_annealing(
            dist_matrix,
            profiles,
            wagon_slots,
            initial_cargo,
            car_simulated=True,
        )
        h_ok, _, _ = simulate_stop_order(heur_order, profiles, wagon_slots, initial_cargo)
        if h_ok and heur_cost < seed_cost:
            seed_order = heur_order
            seed_cost = heur_cost

        bb_order, bb_cost = _branch_and_bound_feasible(
            dist_matrix,
            profiles,
            wagon_slots,
            initial_cargo,
            seed_order,
            seed_cost,
        )
        bb_ok, bb_reason, bb_trace = simulate_stop_order(
            bb_order, profiles, wagon_slots, initial_cargo
        )
        if bb_ok and math.isfinite(bb_cost):
            return algo, bb_order, bb_cost, True, None, bb_trace

        return algo, current_order, current_dist, cur_ok, cur_reason or hk_reason, cur_trace

    # n > 12: strictly use 2-opt / Or-opt + Simulated Annealing (never Held-Karp)
    algo = "two_opt_annealing"
    opt_order, opt_dist = _two_opt_annealing(
        dist_matrix,
        profiles,
        wagon_slots,
        initial_cargo,
        car_simulated=(mode == "car_simulated"),
    )
    ok, reason, trace = simulate_stop_order(opt_order, profiles, wagon_slots, initial_cargo)
    if mode == "car_simulated" and not ok:
        cur_ok, cur_reason, cur_trace = simulate_stop_order(
            current_order, profiles, wagon_slots, initial_cargo
        )
        return algo, current_order, current_dist, cur_ok, cur_reason or reason, cur_trace
    return algo, opt_order, opt_dist, True if mode == "cyclic" else ok, None if mode == "cyclic" else reason, trace


# ---------------------------------------------------------------------------
# Main Train & Station Analysis Engine
# ---------------------------------------------------------------------------


@dataclass
class TrainAnalysisResult:
    """Combined output of `analyze_trains`."""

    snapshot_id: int
    save_hash: str
    trains: list[TrainDetail]
    stations: list[StationDetail]
    diagnostics: list[TrainDiagnostic]
    train_snapshots: dict[str, Any] = field(default_factory=dict)
    train_runtime_rows: list[dict[str, Any]] = field(default_factory=list)


def compute_train_cargo_signature(vehicles: list[TrainVehicleSlot]) -> dict[str, float]:
    """Compute deterministic total freight wagon item quantities by item_class."""
    totals: dict[str, float] = {}
    for veh in vehicles:
        if veh.vehicle_kind != "freight_wagon":
            continue
        for entry in veh.inventory:
            if entry.quantity <= 0:
                continue
            totals[entry.item_class] = totals.get(entry.item_class, 0.0) + float(entry.quantity)
    return {k: round(v, 2) for k, v in sorted(totals.items())}


def _cargo_signatures_equal(sig_a: dict[str, Any], sig_b: dict[str, Any]) -> bool:
    if len(sig_a) != len(sig_b):
        return False
    for k, va in sig_a.items():
        if k not in sig_b:
            return False
        if abs(float(va) - float(sig_b[k])) > 0.01:
            return False
    return True


def detect_looping_without_docking(
    *,
    is_self_driving: bool,
    is_docked: bool,
    stop_count: int,
    current_stop_index: int,
    pos_x_m: float,
    pos_y_m: float,
    velocity_m_s: float,
    est_loop_min: float,
    cargo_signature: dict[str, float],
    current_play_sec: int,
    history_rows: list[dict[str, Any]],
) -> tuple[bool, int | None, float]:
    """Detect a moving self-driving train looping without docking across unpaused play time.

    Strictly measures elapsed time via in-game `play_duration_sec` from save headers,
    NEVER wall-clock timestamps.

    Returns `(is_looping, delta_play_sec, moved_m)`.
    """
    if (
        not is_self_driving
        or is_docked
        or stop_count < 2
        or est_loop_min <= 0.0
        or not history_rows
    ):
        return False, None, 0.0

    threshold_sec = max(LOOPING_MIN_DT_SEC, int(1.2 * est_loop_min * 60.0))

    # Filter to strictly earlier play_duration_sec rows, sorted newest-first
    earlier = [
        row
        for row in history_rows
        if row.get("play_duration_sec") is not None
        and int(row["play_duration_sec"]) < int(current_play_sec)
    ]
    if not earlier:
        return False, None, 0.0
    earlier.sort(key=lambda r: (int(r["play_duration_sec"]), int(r.get("snapshot_id", 0))), reverse=True)

    # Walk backwards from most recent prior snapshot; break as soon as we see evidence
    # that the train docked, changed stop index, or changed cargo in between.
    best_match: tuple[int, float] | None = None
    for row in earlier:
        prev_play = int(row["play_duration_sec"])
        delta_play = int(current_play_sec) - prev_play
        prev_stop = int(row.get("current_stop_index", -1))
        prev_docked = bool(row.get("is_docked", False))
        prev_cargo = row.get("cargo_signature") or {}

        if prev_docked or prev_stop != int(current_stop_index) or not _cargo_signatures_equal(
            cargo_signature, prev_cargo
        ):
            break

        if delta_play >= threshold_sec:
            prev_x = float(row.get("pos_x_m", pos_x_m))
            prev_y = float(row.get("pos_y_m", pos_y_m))
            moved_m = math.hypot(pos_x_m - prev_x, pos_y_m - prev_y)
            if moved_m >= LOOPING_MIN_MOVEMENT_M or abs(velocity_m_s) >= LOOPING_MIN_VELOCITY_M_S:
                best_match = (delta_play, round(moved_m, 1))
                break

    if best_match is not None:
        return True, best_match[0], best_match[1]
    return False, None, 0.0


def _resolve_aligned_bay(
    slot_idx: int,
    bay_by_idx: dict[int, PlatformBayDetail],
    *,
    n_veh: int,
    is_push_pull: bool,
) -> tuple[PlatformBayDetail | None, bool]:
    """Return `(aligned_bay, used_reversed_docking)` for a vehicle at `slot_idx`.

    For push-pull consists, when forward `slot_idx` has no active freight/fluid platform,
    falls back to reversed docking `rev_slot = n_veh - 1 - slot_idx` if that maps to an
    active platform bay (`>= 1`).
    """
    bay = bay_by_idx.get(slot_idx)
    if bay is not None and bay.platform_kind != "empty":
        return bay, False
    if is_push_pull and n_veh > 0:
        rev_slot = n_veh - 1 - slot_idx
        if rev_slot >= 1 and rev_slot != slot_idx:
            rev_bay = bay_by_idx.get(rev_slot)
            if rev_bay is not None and rev_bay.platform_kind != "empty":
                return rev_bay, True
    return bay, False


def _infer_wagon_planned_item(
    slot_index: int,
    vehicle: TrainVehicleData,
    stops: list[TimetableStopDetail],
    station_by_id: dict[str, StationDetail],
    *,
    n_vehicles: int = 0,
    is_push_pull: bool = False,
) -> tuple[str | None, Literal["empty", "solid", "fluid"]]:
    """Infer a freight wagon's cargo item and solid/fluid role from cargo or planned route."""
    if vehicle.inventory:
        top = max(vehicle.inventory, key=lambda x: x.quantity)
        return top.item_short_class, ("fluid" if top.is_fluid else "solid")

    candidate_slots = [slot_index]
    if is_push_pull and n_vehicles > 0:
        rev_slot = n_vehicles - 1 - slot_index
        if rev_slot >= 1 and rev_slot != slot_index:
            candidate_slots.append(rev_slot)

    # Empty wagon: inspect aligned LOAD platforms along the route (forward first, then reversed for push-pull)
    for st in stops:
        station = station_by_id.get(st.station_id)
        if station is None:
            continue
        bay_by_idx = {p.bay_index: p for p in station.platforms}
        for cand_slot in candidate_slots:
            bay = bay_by_idx.get(cand_slot)
            if bay is None or bay.platform_kind == "empty":
                continue
            if bay.is_load_mode is True:
                if bay.inventory:
                    cand = bay.inventory[0].item_class
                    if _filter_allows_item(st.docking_rule_set.load_filter_descriptors, cand):
                        return cand, ("fluid" if bay.platform_kind == "fluid" else "solid")
                l_kind, l_items = _classify_filter(st.docking_rule_set.load_filter_descriptors)
                if l_kind == "explicit" and len(l_items) == 1:
                    return l_items[0], ("fluid" if bay.platform_kind == "fluid" else "solid")

    return None, "empty"


@dataclass(slots=True)
class _RawCarCap:
    slot_index: int
    item_class: str | None
    item_name: str | None
    cargo_type: Literal["empty", "solid", "fluid"]
    stack_size: int | None
    car_capacity_units: float
    unit: Literal["items", "m3"]
    max_throughput_per_min: float


def _estimate_train_item_station_demands(
    item_cls: str,
    cargo_role: Literal["empty", "solid", "fluid"],
    item_slots: set[int],
    n_vehicles: int,
    is_push_pull: bool,
    stop_details: list[TimetableStopDetail],
    station_detail_by_id: dict[str, StationDetail],
    factory_demand_by_station: dict[str, dict[str, float]],
) -> dict[str, float]:
    """Return deduplicated `{canonical_station_id: demand_per_min}` for unload stops of `item_cls`.

    - Deduplicates by canonical `station_id` and resolves at most one demand entry per station
      (checking `station_id`, short station id, then `station_name`) so visiting a station twice
      or matching both `station_id` and `station_name` never double-counts demand.
    - Scopes demand to stops where the train actually unloads `item_cls` (unload filter permits
      `item_cls` and, when bay metadata exists, an aligned or item-matching UNLOAD bay exists).
      Falls back to unload-allowed stops when no bay metadata exists for a stop.
    """
    if not item_cls or not factory_demand_by_station:
        return {}

    expected_plat_kind = "fluid" if cargo_role == "fluid" else "freight"
    aligned_slots = set(item_slots)
    if is_push_pull and n_vehicles > 0:
        aligned_slots |= {n_vehicles - 1 - s for s in item_slots if (n_vehicles - 1 - s) >= 1}

    station_demands: dict[str, float] = {}

    for s_stop in stop_details:
        canonical_sid = s_stop.station_id or s_stop.station_name
        if not canonical_sid or canonical_sid in station_demands:
            continue

        # Resolve at most one demand entry for this station (prevent id + name double-counting)
        st_demand = 0.0
        for key in (s_stop.station_id, short_class_name(s_stop.station_id), s_stop.station_name):
            if not key:
                continue
            bucket = factory_demand_by_station.get(key)
            if bucket:
                val = float(bucket.get(item_cls, 0.0) or 0.0)
                if val > 0.0:
                    st_demand = val
                    break
        if st_demand <= 0.0:
            continue

        if not _filter_allows_item(s_stop.docking_rule_set.unload_filter_descriptors, item_cls):
            continue

        station = station_detail_by_id.get(s_stop.station_id)
        if station is not None and station.platforms:
            has_matching_unload_bay = any(
                p.platform_kind == expected_plat_kind
                and p.is_load_mode is False
                and (
                    (
                        p.bay_index in aligned_slots
                        and (
                            not p.inventory
                            or any(inv.item_class == item_cls for inv in p.inventory)
                        )
                    )
                    or any(inv.item_class == item_cls for inv in p.inventory)
                )
                for p in station.platforms
            )
            if not has_matching_unload_bay:
                continue

        station_demands[canonical_sid] = round(st_demand, 2)

    return station_demands


def _estimate_train_item_demand(
    item_cls: str,
    cargo_role: Literal["empty", "solid", "fluid"],
    item_slots: set[int],
    n_vehicles: int,
    is_push_pull: bool,
    stop_details: list[TimetableStopDetail],
    station_detail_by_id: dict[str, StationDetail],
    factory_demand_by_station: dict[str, dict[str, float]],
) -> float | None:
    """Estimate deduplicated factory demand (units/min) unloaded by this train for `item_cls`."""
    st_demands = _estimate_train_item_station_demands(
        item_cls=item_cls,
        cargo_role=cargo_role,
        item_slots=item_slots,
        n_vehicles=n_vehicles,
        is_push_pull=is_push_pull,
        stop_details=stop_details,
        station_detail_by_id=station_detail_by_id,
        factory_demand_by_station=factory_demand_by_station,
    )
    demand_sum = sum(st_demands.values())
    return round(demand_sum, 2) if demand_sum > 0.0 else None


@dataclass
class _TrainCarPlanContext:
    """Intermediate per-train car throughput and unload-station demand profile for fleet pass."""

    train_id: str
    is_active_for_fleet: bool
    raw_cars: list[_RawCarCap]
    cars_per_item: dict[str, int]
    total_tp_per_item: dict[str, float]
    slots_per_item: dict[str, list[int]]
    item_meta: dict[str, tuple[str | None, Literal["empty", "solid", "fluid"]]]
    station_demands_per_item: dict[str, dict[str, float]]


def _extract_train_car_plan_context(
    train_id: str,
    is_active_for_fleet: bool,
    vehicles: list[TrainVehicleData],
    is_push_pull: bool,
    catalog: GameCatalog,
    est_loop_min: float,
    stop_details: list[TimetableStopDetail],
    station_detail_by_id: dict[str, StationDetail],
    factory_demand_by_station: dict[str, dict[str, float]],
) -> _TrainCarPlanContext:
    raw_cars: list[_RawCarCap] = []
    cars_per_item: dict[str, int] = {}
    total_tp_per_item: dict[str, float] = {}
    slots_per_item: dict[str, list[int]] = {}
    item_meta: dict[str, tuple[str | None, Literal["empty", "solid", "fluid"]]] = {}

    n_vehicles = len(vehicles)
    for slot_idx, raw_veh in enumerate(vehicles):
        if raw_veh.vehicle_kind != "freight_wagon":
            continue
        item_cls, cargo_role = _infer_wagon_planned_item(
            slot_idx,
            raw_veh,
            stop_details,
            station_detail_by_id,
            n_vehicles=n_vehicles,
            is_push_pull=is_push_pull,
        )
        if item_cls is not None:
            is_fl = _safe_is_fluid(catalog, item_cls, fallback=(cargo_role == "fluid"))
            cargo_role = "fluid" if is_fl else "solid"
            stack_sz: int | None = 50000 if is_fl else _safe_stack_size(catalog, item_cls)
            cap_units = (
                FLUID_CAR_CAPACITY_M3 if is_fl else float(FREIGHT_WAGON_SLOTS * (stack_sz or 100))
            )
            unit: Literal["items", "m3"] = "m3" if is_fl else "items"
            item_name: str | None = _safe_item_display_name(catalog, item_cls)
        else:
            stack_sz = None
            cap_units = 0.0
            unit = "items"
            item_name = None

        max_tp = (
            round(cap_units / est_loop_min, 2)
            if (est_loop_min > 0.0 and cap_units > 0.0)
            else 0.0
        )

        raw_cars.append(
            _RawCarCap(
                slot_index=slot_idx,
                item_class=item_cls,
                item_name=item_name,
                cargo_type=cargo_role,
                stack_size=stack_sz,
                car_capacity_units=round(cap_units, 2),
                unit=unit,
                max_throughput_per_min=max_tp,
            )
        )

        if item_cls is not None:
            cars_per_item[item_cls] = cars_per_item.get(item_cls, 0) + 1
            total_tp_per_item[item_cls] = total_tp_per_item.get(item_cls, 0.0) + max_tp
            slots_per_item.setdefault(item_cls, []).append(slot_idx)
            item_meta.setdefault(item_cls, (item_name, cargo_role))

    station_demands_per_item: dict[str, dict[str, float]] = {}
    n_vehicles = len(vehicles)
    for item_cls, slots in slots_per_item.items():
        _, cargo_role = item_meta[item_cls]
        station_demands_per_item[item_cls] = _estimate_train_item_station_demands(
            item_cls=item_cls,
            cargo_role=cargo_role,
            item_slots=set(slots),
            n_vehicles=n_vehicles,
            is_push_pull=is_push_pull,
            stop_details=stop_details,
            station_detail_by_id=station_detail_by_id,
            factory_demand_by_station=factory_demand_by_station,
        )

    return _TrainCarPlanContext(
        train_id=train_id,
        is_active_for_fleet=is_active_for_fleet,
        raw_cars=raw_cars,
        cars_per_item=cars_per_item,
        total_tp_per_item=total_tp_per_item,
        slots_per_item=slots_per_item,
        item_meta=item_meta,
        station_demands_per_item=station_demands_per_item,
    )


def _finalize_train_capacities_and_shortfalls(
    ctx: _TrainCarPlanContext,
    *,
    station_fleet_tp: dict[tuple[str, str], float] | None = None,
    station_fleet_trains: dict[tuple[str, str], set[str]] | None = None,
    train_tp_by_id_item: dict[tuple[str, str], float] | None = None,
) -> tuple[list[CarCapacityDetail], list[TrainDiagnostic]]:
    """Allocate shared unload-station demand across active fleet trains and emit THROUGHPUT_SHORTFALL."""
    allocated_demand_per_item: dict[str, float | None] = {}
    fleet_count_per_item: dict[str, int] = {}
    fleet_tp_per_item: dict[str, float | None] = {}
    fleet_demand_per_item: dict[str, float | None] = {}

    for item_cls, st_demands in ctx.station_demands_per_item.items():
        total_raw_demand = sum(st_demands.values())
        if total_raw_demand <= 0.0:
            allocated_demand_per_item[item_cls] = None
            fleet_count_per_item[item_cls] = 1
            fleet_tp_per_item[item_cls] = None
            fleet_demand_per_item[item_cls] = None
            continue

        own_tp = ctx.total_tp_per_item.get(item_cls, 0.0)
        if station_fleet_tp is None or station_fleet_trains is None or own_tp <= 0.0:
            allocated_demand_per_item[item_cls] = round(total_raw_demand, 2)
            fleet_count_per_item[item_cls] = 1
            fleet_tp_per_item[item_cls] = round(own_tp, 2) if own_tp > 0.0 else None
            fleet_demand_per_item[item_cls] = round(total_raw_demand, 2)
            continue

        alloc_sum = 0.0
        shared_train_ids: set[str] = set()
        for sid, st_dem in st_demands.items():
            f_tp = station_fleet_tp.get((sid, item_cls), 0.0)
            f_trains = station_fleet_trains.get((sid, item_cls), set())
            if ctx.is_active_for_fleet and f_tp > 0.0:
                denom = f_tp
                shared_train_ids.update(f_trains)
            elif f_tp > 0.0:
                # Parked/manual train: do not falsely flag if active fleet already covers demand
                denom = max(own_tp, f_tp)
                shared_train_ids.update(f_trains)
            else:
                denom = own_tp
                shared_train_ids.add(ctx.train_id)
            alloc_sum += st_dem * (own_tp / denom) if denom > 0.0 else st_dem

        if ctx.is_active_for_fleet:
            shared_train_ids.add(ctx.train_id)
        f_count = max(1, len(shared_train_ids))
        combined_fleet_tp = (
            sum(
                (train_tp_by_id_item or {}).get((tid, item_cls), 0.0)
                for tid in shared_train_ids
            )
            if train_tp_by_id_item
            else own_tp
        )
        if combined_fleet_tp <= 0.0:
            combined_fleet_tp = own_tp

        allocated_demand_per_item[item_cls] = round(alloc_sum, 2)
        fleet_count_per_item[item_cls] = f_count
        fleet_tp_per_item[item_cls] = round(combined_fleet_tp, 2)
        fleet_demand_per_item[item_cls] = round(total_raw_demand, 2)

    shortfall_diags: list[TrainDiagnostic] = []
    for item_cls, car_count in ctx.cars_per_item.items():
        est_demand = allocated_demand_per_item.get(item_cls)
        total_tp = ctx.total_tp_per_item.get(item_cls, 0.0)
        if est_demand is None or total_tp <= 0.0:
            continue
        if est_demand > total_tp * 1.02:
            item_name, _ = ctx.item_meta[item_cls]
            first_slot = ctx.slots_per_item[item_cls][0]
            label = item_name or item_cls
            f_count = fleet_count_per_item.get(item_cls, 1)
            f_tp = fleet_tp_per_item.get(item_cls) or total_tp
            f_dem = fleet_demand_per_item.get(item_cls) or est_demand
            if f_count > 1:
                msg = (
                    f"Fleet ({f_count} trains) combined {label} max rail throughput "
                    f"{f_tp:.1f}/min is below shared demand {f_dem:.1f}/min "
                    f"(this train: {total_tp:.1f}/min vs {est_demand:.1f}/min share)."
                )
            elif car_count > 1:
                msg = (
                    f"{car_count} cars ({label}) combined max rail throughput "
                    f"{total_tp:.1f}/min is below estimated demand {est_demand:.1f}/min."
                )
            else:
                msg = (
                    f"Car slot {first_slot} ({label}) max rail throughput "
                    f"{total_tp:.1f}/min is below estimated demand {est_demand:.1f}/min."
                )
            shortfall_diags.append(
                TrainDiagnostic(
                    code="THROUGHPUT_SHORTFALL",
                    severity="warning",
                    message=msg,
                    inferred=True,
                    slot_index=first_slot,
                )
            )

    car_capacities: list[CarCapacityDetail] = []
    for rc in ctx.raw_cars:
        per_car_demand: float | None = None
        f_count = 1
        f_tp: float | None = None
        f_dem: float | None = None
        if rc.item_class is not None:
            est_demand = allocated_demand_per_item.get(rc.item_class)
            car_count = ctx.cars_per_item.get(rc.item_class, 0)
            if est_demand is not None and car_count >= 1:
                per_car_demand = round(est_demand / car_count, 2)
            f_count = fleet_count_per_item.get(rc.item_class, 1)
            f_tp = fleet_tp_per_item.get(rc.item_class)
            f_dem = fleet_demand_per_item.get(rc.item_class)

        car_capacities.append(
            CarCapacityDetail(
                slot_index=rc.slot_index,
                item_class=rc.item_class,
                item_name=rc.item_name,
                cargo_type=rc.cargo_type,
                stack_size=rc.stack_size,
                car_capacity_units=rc.car_capacity_units,
                unit=rc.unit,
                max_throughput_per_min=rc.max_throughput_per_min,
                estimated_demand_per_min=per_car_demand,
                fleet_train_count=f_count,
                fleet_max_throughput_per_min=f_tp,
                fleet_demand_per_min=f_dem,
            )
        )

    return car_capacities, shortfall_diags


def _compute_car_capacities_and_shortfalls(
    vehicles: list[TrainVehicleData],
    is_push_pull: bool,
    catalog: GameCatalog,
    est_loop_min: float,
    stop_details: list[TimetableStopDetail],
    station_detail_by_id: dict[str, StationDetail],
    factory_demand_by_station: dict[str, dict[str, float]],
) -> tuple[list[CarCapacityDetail], list[TrainDiagnostic]]:
    """Compute single-train per-car capacity details and THROUGHPUT_SHORTFALL diagnostics."""
    ctx = _extract_train_car_plan_context(
        train_id="single",
        is_active_for_fleet=True,
        vehicles=vehicles,
        is_push_pull=is_push_pull,
        catalog=catalog,
        est_loop_min=est_loop_min,
        stop_details=stop_details,
        station_detail_by_id=station_detail_by_id,
        factory_demand_by_station=factory_demand_by_station,
    )
    return _finalize_train_capacities_and_shortfalls(ctx)


def _build_stop_sim_profiles(
    stops: list[TimetableStopDetail],
    vehicles: list[TrainVehicleSlot],
    station_by_id: dict[str, StationDetail],
    *,
    is_push_pull: bool = False,
) -> list[_StopSimProfile]:
    """Build per-stop car-simulation profiles from vehicle-slot alignments and filters."""
    wagon_slots = [v.slot_index for v in vehicles if v.vehicle_kind == "freight_wagon"]
    wagon_items: dict[int, set[str]] = {
        v.slot_index: {inv.item_class for inv in v.inventory if inv.item_class}
        for v in vehicles
        if v.vehicle_kind == "freight_wagon"
    }
    n_veh = len(vehicles)
    profiles: list[_StopSimProfile] = []

    for st in stops:
        station = station_by_id.get(st.station_id)
        bay_by_idx = {p.bay_index: p for p in station.platforms} if station else {}
        slot_actions: dict[int, _StopSlotAction] = {}

        l_kind, l_items = _classify_filter(st.docking_rule_set.load_filter_descriptors)
        u_kind, u_items = _classify_filter(st.docking_rule_set.unload_filter_descriptors)

        # For push-pull trains, pick a single physical docking orientation (forward vs reversed)
        # for this stop rather than double-mapping two wagons onto the same bay simultaneously.
        use_reversed_docking = False
        if is_push_pull and n_veh > 0 and bay_by_idx:
            def _orientation_score(reversed_mode: bool) -> tuple[int, int]:
                item_matches = 0
                active_bays = 0
                for s_idx in wagon_slots:
                    b_idx = (n_veh - 1 - s_idx) if reversed_mode else s_idx
                    if b_idx < 1:
                        continue
                    b = bay_by_idx.get(b_idx)
                    if b is None or b.platform_kind == "empty" or b.is_load_mode is None:
                        continue
                    active_bays += 1
                    w_items = wagon_items.get(s_idx, set())
                    if not w_items:
                        continue
                    bay_it = b.inventory[0].item_class if b.inventory else None
                    if bay_it and bay_it in w_items:
                        item_matches += 2
                    elif b.is_load_mode and l_kind == "explicit" and (set(l_items) & w_items):
                        item_matches += 1
                    elif (not b.is_load_mode) and u_kind == "explicit" and (set(u_items) & w_items):
                        item_matches += 1
                return (item_matches, active_bays)

            fwd_score = _orientation_score(False)
            rev_score = _orientation_score(True)
            if rev_score > fwd_score:
                use_reversed_docking = True

        for slot_idx in wagon_slots:
            target_bay_idx = (n_veh - 1 - slot_idx) if use_reversed_docking else slot_idx
            bay = bay_by_idx.get(target_bay_idx) if target_bay_idx >= 1 else None
            if bay is None or bay.platform_kind == "empty" or bay.is_load_mode is None:
                continue

            bay_item: str | None = bay.inventory[0].item_class if bay.inventory else None

            if bay.is_load_mode:
                if l_kind == "none":
                    continue
                item_cls = bay_item or (l_items[0] if l_kind == "explicit" and l_items else None)
                if item_cls is not None and not _filter_allows_item(
                    st.docking_rule_set.load_filter_descriptors, item_cls
                ):
                    continue
                # Full-load wait rule loads up to 100%; single-cycle load estimates ~60% per pickup
                delta = (
                    1.0
                    if st.docking_rule_set.docking_definition == "TDD_FullyLoadUnload"
                    else 0.6
                )
                slot_actions[slot_idx] = _StopSlotAction(
                    mode="load", item_class=item_cls, delta_fraction=delta
                )
            else:
                if u_kind == "none":
                    continue
                item_cls = bay_item or (u_items[0] if u_kind == "explicit" and u_items else None)
                if item_cls is not None and not _filter_allows_item(
                    st.docking_rule_set.unload_filter_descriptors, item_cls
                ):
                    continue
                delta = 1.0
                slot_actions[slot_idx] = _StopSlotAction(
                    mode="unload", item_class=item_cls, delta_fraction=delta
                )

        profiles.append(
            _StopSimProfile(
                stop_index=st.stop_index,
                station_id=st.station_id,
                station_name=st.station_name,
                slot_actions=slot_actions,
            )
        )

    return profiles


def _assemble_loop_polyline(
    order: list[int],
    stops: list[TimetableStopDetail],
    rail_graph: RailGraph,
    allow_reverse_departure: bool,
) -> list[Vec2M]:
    """Concatenate directed leg polylines around a stop order."""
    n = len(order)
    if n < 2:
        return []
    poly: list[Vec2M] = []
    for i in range(n):
        src_sid = stops[order[i]].station_id
        dst_sid = stops[order[(i + 1) % n]].station_id
        path = rail_graph.shortest_path(
            src_sid,
            dst_sid,
            allow_reverse_departure=allow_reverse_departure,
            include_polyline=True,
        )
        if path is None:
            continue
        for pt in path.polyline_2d:
            if not poly or abs(poly[-1].x - pt.x) > 0.05 or abs(poly[-1].y - pt.y) > 0.05:
                poly.append(pt)
    return poly


def analyze_trains(
    world: SaveWorld,
    catalog: GameCatalog,
    rail_graph: RailGraph,
    *,
    factories_result: Any = None,
    prev_train_snapshot: dict[str, Any] | None = None,
    train_runtime_history: dict[str, list[dict[str, Any]]] | None = None,
    snapshot_id: int = 0,
) -> TrainAnalysisResult:
    """Analyze all trains, stations, platforms, consists, throughput, and diagnostics."""
    save_hash = world.md5_hex
    play_duration_sec = int(world.header.play_duration_seconds)
    load_cycle_sec = catalog.get_platform_load_cycle_sec()

    # Extract domain objects once
    platform_conns = extract_platform_connections(world)
    raw_platforms = extract_train_platforms(world, include_inventories=True)
    raw_stations = extract_train_stations(
        world, platforms=raw_platforms, platform_conns=platform_conns
    )
    raw_trains = extract_trains(world, include_inventories=True)

    platform_by_actor: dict[str, TrainPlatformData] = {p.actor_id: p for p in raw_platforms}
    platform_conduit_stats = _extract_platform_conduit_stats(
        world, catalog, set(platform_by_actor.keys())
    )

    # Cross-save delta time window (if previous snapshot provided)
    prev_play_sec: int | None = None
    dt_sec = 0.0
    dt_min = 0.0
    prev_platforms_snap: dict[str, dict[str, float]] = {}
    prev_trains_snap: dict[str, dict[str, Any]] = {}
    if isinstance(prev_train_snapshot, dict):
        if prev_train_snapshot.get("play_duration_sec") is not None:
            prev_play_sec = int(prev_train_snapshot["play_duration_sec"])
            dt_sec = float(play_duration_sec - prev_play_sec)
            if dt_sec > 0.0:
                dt_min = dt_sec / 60.0
        prev_platforms_snap = prev_train_snapshot.get("platforms", {}) or {}
        prev_trains_snap = prev_train_snapshot.get("trains", {}) or {}

    # Map vehicle actor_id -> train_id and station_identifier -> raw_station
    veh_to_train_id: dict[str, str] = {}
    train_by_id: dict[str, TrainData] = {}
    for tr in raw_trains:
        tid = canonical_train_id(tr.actor_id)
        train_by_id[tid] = tr
        for v in tr.vehicles:
            veh_to_train_id[v.actor_id] = tid

    # Map station_id -> serving trains
    serving_trains_by_sid: dict[str, list[tuple[str, str]]] = {}
    station_by_ident: dict[str, TrainStationData] = {}
    station_id_by_ident: dict[str, str] = {}
    for st in raw_stations:
        sid = canonical_station_id(st.actor_id)
        if st.identifier_path:
            station_by_ident[st.identifier_path] = st
            station_id_by_ident[st.identifier_path] = sid

    for tr in raw_trains:
        tid = canonical_train_id(tr.actor_id)
        if not tr.timetable:
            continue
        seen_sids: set[str] = set()
        for stop in tr.timetable.stops:
            sid = station_id_by_ident.get(stop.station_identifier_path)
            if sid and sid not in seen_sids:
                seen_sids.add(sid)
                serving_trains_by_sid.setdefault(sid, []).append((tid, tr.name))

    # Extract optional parent-factory mapping, overrides, and traced platform belt items
    station_to_factory: dict[str, str] = {}
    factory_name_by_id: dict[str, str] = {}
    station_override_active_ids: set[str] = set()
    platform_traced_items: dict[str, tuple[str, str]] = {}
    if factories_result is not None:
        raw_s2f = getattr(factories_result, "station_to_factory", None) or {}
        if isinstance(raw_s2f, dict):
            station_to_factory = dict(raw_s2f)
        all_facs = (
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "factories", None)
            or []
        )
        for fac in all_facs:
            fid = getattr(fac, "factory_id", None)
            fname = getattr(fac, "name", None)
            if fid and fname:
                factory_name_by_id[str(fid)] = str(fname)
        raw_ov_ids = getattr(factories_result, "station_override_active_ids", None)
        if raw_ov_ids:
            station_override_active_ids = set(raw_ov_ids)
        raw_traced = getattr(factories_result, "platform_traced_items", None)
        if isinstance(raw_traced, dict):
            platform_traced_items = dict(raw_traced)

    # Build StationDetail & PlatformBayDetail models
    station_details: list[StationDetail] = []
    station_detail_by_id: dict[str, StationDetail] = {}
    current_platforms_snap: dict[str, dict[str, float]] = {}
    docked_train_to_station: dict[str, str] = {}
    platform_diagnostics_by_station: dict[str, list[TrainDiagnostic]] = {}

    for st in raw_stations:
        sid = canonical_station_id(st.actor_id)
        orient = rail_graph.get_station_orientation(sid)
        px, py, pz = unreal_cm_to_m(st.pos_cm)

        if st.docking_locomotive:
            docked_tid = veh_to_train_id.get(st.docking_locomotive)
            if docked_tid:
                docked_train_to_station[docked_tid] = sid

        bay_details: list[PlatformBayDetail] = []
        bay_strip: list[StationBayChip] = []
        st_name_hint = _station_name_mode_hint(st.name)

        for bay_idx, plat_actor_id in enumerate(st.platform_chain, start=1):
            plat = platform_by_actor.get(plat_actor_id)
            if plat is None:
                continue

            # Record docked trains from platform mDockedRailroadVehicle as well
            if plat.docked_railroad_vehicle:
                d_tid = veh_to_train_id.get(plat.docked_railroad_vehicle)
                if d_tid and d_tid not in docked_train_to_station:
                    docked_train_to_station[d_tid] = sid

            kind_schema: Literal["freight", "fluid", "empty"] = (
                "fluid" if plat.platform_kind == "liquid" else plat.platform_kind
            )
            inv_entries, fill_pct, _ = _aggregate_inventory(
                plat.inventory,
                catalog,
                solid_slot_capacity=FREIGHT_PLATFORM_SLOTS,
                fluid_m3_capacity=FLUID_PLATFORM_CAPACITY_M3,
            )

            # Snapshot total inventory for cross-save delta
            total_qty = sum(e.quantity for e in inv_entries)
            current_platforms_snap[plat.actor_id] = {"total_qty": total_qty}
            delta_rate: float | None = None
            if dt_min > 0.0 and plat.actor_id in prev_platforms_snap:
                prev_qty = float(prev_platforms_snap[plat.actor_id].get("total_qty", total_qty))
                delta_rate = round(abs(total_qty - prev_qty) / dt_min, 2)

            # Safety guard for 1-click platform flips (C1 & C7)
            can_flip = True
            flip_block_reason: str | None = None
            if kind_schema == "empty":
                can_flip = False
                flip_block_reason = "Empty platform has no LOAD/UNLOAD mode."
            elif kind_schema == "fluid":
                can_flip = False
                flip_block_reason = (
                    "Liquid platform mIsInLoadMode default is unverified; surgical flip is blocked."
                )
            elif plat.has_docked_actor or plat.is_load_unloading:
                can_flip = False
                flip_block_reason = (
                    "Platform currently has a docked vehicle or active load/unload cycle."
                )

            # Momentary smoothed rate (labeled unit_unverified=True per H8)
            smoothed_raw: float | None = None
            if plat.is_in_load_mode is True:
                smoothed_raw = (
                    plat.smoothed_load_rate
                    if plat.smoothed_load_rate is not None
                    else plat.smoothed_unload_rate
                )
            elif plat.is_in_load_mode is False:
                smoothed_raw = (
                    plat.smoothed_unload_rate
                    if plat.smoothed_unload_rate is not None
                    else plat.smoothed_load_rate
                )

            cstats = platform_conduit_stats.get(plat.actor_id) or _PlatformConduitStats()
            if plat.is_in_load_mode is True:
                belt_cnt = cstats.in_count if cstats.in_count > 0 else cstats.out_count
                belt_cap = cstats.in_cap if cstats.in_count > 0 else cstats.out_cap
            elif plat.is_in_load_mode is False:
                belt_cnt = cstats.out_count if cstats.out_count > 0 else cstats.in_count
                belt_cap = cstats.out_cap if cstats.out_count > 0 else cstats.in_cap
            else:
                belt_cnt = cstats.in_count + cstats.out_count
                belt_cap = cstats.in_cap + cstats.out_cap

            bay_details.append(
                PlatformBayDetail(
                    bay_index=bay_idx,
                    actor_id=plat.actor_id,
                    class_name=short_class_name(plat.class_path),
                    platform_kind=kind_schema,
                    is_load_mode=plat.is_in_load_mode,
                    is_orientation_reversed=plat.is_orientation_reversed,
                    has_docked_actor=plat.has_docked_actor,
                    is_load_unloading=plat.is_load_unloading,
                    can_flip_safely=can_flip,
                    flip_block_reason=flip_block_reason,
                    inventory=inv_entries,
                    fill_pct=fill_pct,
                    smoothed_load_rate_raw=(
                        round(smoothed_raw, 4) if smoothed_raw is not None else None
                    ),
                    smoothed_load_rate_unit_unverified=True,
                    delta_rate_per_min=delta_rate,
                    belt_count=belt_cnt,
                    connected_belt_cap_per_min=round(belt_cap, 1),
                )
            )

            chip_mode: Literal["load", "unload", "empty"] = (
                "empty"
                if (kind_schema == "empty" or plat.is_in_load_mode is None)
                else ("load" if plat.is_in_load_mode else "unload")
            )
            chip_item_class: str | None = None
            chip_item_name: str | None = None
            if kind_schema != "empty":
                if inv_entries:
                    chip_item_class = inv_entries[0].item_class
                    chip_item_name = inv_entries[0].display_name
                elif plat.actor_id in platform_traced_items:
                    chip_item_class, chip_item_name = platform_traced_items[plat.actor_id]
            bay_strip.append(
                StationBayChip(
                    bay_index=bay_idx,
                    kind=kind_schema,
                    mode=chip_mode,
                    item_class=chip_item_class,
                    item_name=chip_item_name,
                    fill_pct=fill_pct,
                    is_reversed=bool(plat.is_orientation_reversed),
                    belt_count=belt_cnt,
                    connected_belt_cap_per_min=round(belt_cap, 1),
                )
            )

            # Check FLIPPED_PLATFORM_MODE (freight platforms only; never suggest fluid flip)
            if kind_schema == "freight" and plat.is_in_load_mode is not None:
                has_in, has_out = cstats.has_in, cstats.has_out
                if has_in and not has_out and plat.is_in_load_mode is False:
                    platform_diagnostics_by_station.setdefault(sid, []).append(
                        TrainDiagnostic(
                            code="FLIPPED_PLATFORM_MODE",
                            severity="critical",
                            message=(
                                f"Station {st.name} bay {bay_idx} has input belts wired for LOAD "
                                "but platform mode is UNLOAD (1-click flip to LOAD suggested)."
                            ),
                            inferred=False,
                            station_id=sid,
                            platform_actor_id=plat.actor_id,
                            slot_index=bay_idx,
                        )
                    )
                elif has_out and not has_in and plat.is_in_load_mode is True:
                    platform_diagnostics_by_station.setdefault(sid, []).append(
                        TrainDiagnostic(
                            code="FLIPPED_PLATFORM_MODE",
                            severity="critical",
                            message=(
                                f"Station {st.name} bay {bay_idx} has output belts wired for UNLOAD "
                                "but platform mode is LOAD (1-click flip to UNLOAD suggested)."
                            ),
                            inferred=False,
                            station_id=sid,
                            platform_actor_id=plat.actor_id,
                            slot_index=bay_idx,
                        )
                    )
                elif not has_in and not has_out and st_name_hint in ("load", "unload"):
                    # Soft hint only when no physical belts exist AND station name disagrees
                    expected_load = st_name_hint == "load"
                    if plat.is_in_load_mode != expected_load:
                        expected_str = "LOAD" if expected_load else "UNLOAD"
                        actual_str = "LOAD" if plat.is_in_load_mode else "UNLOAD"
                        platform_diagnostics_by_station.setdefault(sid, []).append(
                            TrainDiagnostic(
                                code="FLIPPED_PLATFORM_MODE",
                                severity="warning",
                                message=(
                                    f"Station {st.name} bay {bay_idx} has no connected belts, "
                                    f"station name hints {expected_str}, but mode is {actual_str}."
                                ),
                                inferred=True,
                                station_id=sid,
                                platform_actor_id=plat.actor_id,
                                slot_index=bay_idx,
                            )
                        )

        _annotate_sibling_bay_imbalances(bay_details, bay_strip)

        serv_pairs = serving_trains_by_sid.get(sid, [])
        visiting_trains = [
            StationVisitingTrain(train_id=p[0], train_name=p[1]) for p in serv_pairs
        ]
        phys_dir = compute_physical_direction(bay_strip)
        dir_mismatch = compute_direction_mismatch(st.name, phys_dir)
        concise_label = build_concise_station_label(bay_strip, phys_dir)
        parent_fid = (
            station_to_factory.get(sid)
            or station_to_factory.get(st.actor_id)
            or (station_to_factory.get(st.identifier_path) if st.identifier_path else None)
        )
        parent_fname = factory_name_by_id.get(parent_fid) if parent_fid else None
        ov_active = (
            sid in station_override_active_ids
            or st.actor_id in station_override_active_ids
            or (bool(st.identifier_path) and st.identifier_path in station_override_active_ids)
        )

        st_detail = StationDetail(
            station_id=sid,
            actor_id=st.actor_id,
            identifier_path=st.identifier_path,
            name=st.name,
            pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
            heading_deg=round(st.heading_deg, 1),
            direction_ambiguous=orient.direction_ambiguous if orient else False,
            is_docked=bool(st.docking_locomotive),
            docking_locomotive=st.docking_locomotive,
            platforms=bay_details,
            serving_train_ids=[p[0] for p in serv_pairs],
            serving_train_names=[p[1] for p in serv_pairs],
            raw_name=st.name,
            concise_label=concise_label,
            physical_direction=phys_dir,
            direction_mismatch=dir_mismatch,
            parent_factory_id=parent_fid,
            parent_factory_name=parent_fname,
            station_override_active=ov_active,
            region_label=classify_region_label(px, py),
            bay_strip=bay_strip,
            visiting_trains=visiting_trains,
        )
        station_details.append(st_detail)
        station_detail_by_id[sid] = st_detail

    # Optional factory demand lookup
    factory_demand_by_station = _extract_factory_demand_by_station(factories_result)

    # Analyze every train
    train_details: list[TrainDetail] = []
    train_car_plan_contexts: dict[str, _TrainCarPlanContext] = {}
    all_diagnostics: list[TrainDiagnostic] = []
    current_trains_snap: dict[str, Any] = {}
    current_runtime_rows: list[dict[str, Any]] = []
    runtime_history_map = train_runtime_history or {}

    for tr in raw_trains:
        tid = canonical_train_id(tr.actor_id)
        tr_diags: list[TrainDiagnostic] = []

        # Vehicle slots (slot 0 = lead locomotive)
        veh_slots: list[TrainVehicleSlot] = []
        max_car_fill_pct = 0.0
        for slot_idx, veh in enumerate(tr.vehicles):
            if veh.vehicle_kind == "locomotive":
                veh_slots.append(
                    TrainVehicleSlot(
                        slot_index=slot_idx,
                        actor_id=veh.actor_id,
                        vehicle_kind="locomotive",
                        class_name=short_class_name(veh.class_path),
                        is_orientation_reversed=veh.is_orientation_reversed,
                        cargo_type="na",
                        fill_pct=0.0,
                        inventory=[],
                    )
                )
            else:
                inv_entries, fill_pct, cargo_type = _aggregate_inventory(
                    veh.inventory,
                    catalog,
                    solid_slot_capacity=FREIGHT_WAGON_SLOTS,
                    fluid_m3_capacity=FLUID_CAR_CAPACITY_M3,
                )
                if fill_pct > max_car_fill_pct:
                    max_car_fill_pct = fill_pct
                veh_slots.append(
                    TrainVehicleSlot(
                        slot_index=slot_idx,
                        actor_id=veh.actor_id,
                        vehicle_kind="freight_wagon",
                        class_name=short_class_name(veh.class_path),
                        is_orientation_reversed=veh.is_orientation_reversed,
                        cargo_type=cargo_type,
                        fill_pct=fill_pct,
                        inventory=inv_entries,
                    )
                )

        # Position from lead vehicle
        if tr.vehicles:
            vx, vy, vz = unreal_cm_to_m(tr.vehicles[0].pos_cm)
        else:
            vx, vy, vz = 0.0, 0.0, 0.0

        # Docked status from saved station mDockingLocomotive / platform mDockedRailroadVehicle
        docked_sid = docked_train_to_station.get(tid)
        is_docked = docked_sid is not None

        # Timetable stops & exact directed leg distances
        has_timetable = tr.timetable is not None
        raw_stops = tr.timetable.stops if tr.timetable else []
        current_stop_idx = tr.timetable.current_stop if tr.timetable else 0
        stop_details: list[TimetableStopDetail] = []
        leg_distances_m: list[float] = []
        route_polyline: list[Vec2M] = []

        n_stops = len(raw_stops)
        for i, raw_stop in enumerate(raw_stops):
            st_raw = station_by_ident.get(raw_stop.station_identifier_path)
            sid = (
                canonical_station_id(st_raw.actor_id)
                if st_raw is not None
                else short_class_name(raw_stop.station_identifier_path)
            )
            st_name = st_raw.name if st_raw is not None else sid
            rule_schema = _schema_rule_from_data(raw_stop.docking_rule_set)
            st_meta = station_detail_by_id.get(sid)

            stop_details.append(
                TimetableStopDetail(
                    stop_index=i,
                    station_id=sid,
                    station_identifier_path=raw_stop.station_identifier_path,
                    station_name=st_name,
                    is_current_stop=(i == current_stop_idx),
                    docking_rule_set=rule_schema,
                    distance_to_next_m=None,
                    reachable_from_prev=True,
                    raw_name=st_meta.raw_name if st_meta else st_name,
                    concise_label=st_meta.concise_label if st_meta else "",
                    physical_direction=st_meta.physical_direction if st_meta else "empty",
                    direction_mismatch=st_meta.direction_mismatch if st_meta else False,
                    parent_factory_id=st_meta.parent_factory_id if st_meta else None,
                    parent_factory_name=st_meta.parent_factory_name if st_meta else None,
                    station_override_active=st_meta.station_override_active if st_meta else False,
                    bay_strip=list(st_meta.bay_strip) if st_meta else [],
                    visiting_trains=list(st_meta.visiting_trains) if st_meta else [],
                )
            )

        # Compute directed leg distances & reachability around the loop
        total_loop_dist_m = 0.0
        any_unreachable = False
        if n_stops >= 2:
            for i in range(n_stops):
                nxt_i = (i + 1) % n_stops
                path = rail_graph.shortest_path(
                    stop_details[i].station_id,
                    stop_details[nxt_i].station_id,
                    allow_reverse_departure=tr.is_push_pull,
                    include_polyline=True,
                )
                if path is None:
                    any_unreachable = True
                    stop_details[i].distance_to_next_m = None
                    stop_details[nxt_i].reachable_from_prev = False
                    leg_distances_m.append(0.0)
                    tr_diags.append(
                        TrainDiagnostic(
                            code="UNREACHABLE_STOP",
                            severity="critical",
                            message=(
                                f"No legal directed rail path from stop {i} "
                                f"({stop_details[i].station_name}) to stop {nxt_i} "
                                f"({stop_details[nxt_i].station_name})."
                            ),
                            inferred=False,
                            stop_index=nxt_i,
                            station_id=stop_details[nxt_i].station_id,
                        )
                    )
                else:
                    stop_details[i].distance_to_next_m = path.distance_m
                    total_loop_dist_m += path.distance_m
                    leg_distances_m.append(path.distance_m)
                    for pt in path.polyline_2d:
                        if (
                            not route_polyline
                            or abs(route_polyline[-1].x - pt.x) > 0.05
                            or abs(route_polyline[-1].y - pt.y) > 0.05
                        ):
                            route_polyline.append(pt)

        est_loop_min = _estimate_loop_time_min(
            leg_distances_m,
            [s.docking_rule_set for s in stop_details],
            load_cycle_sec,
        )

        # Vehicle-slot-to-bay alignment at every stop + stop-level diagnostics
        bay_alignments: list[StopBayAlignment] = []
        attached_plat_diag_keys: set[tuple[str, str | None]] = set()
        load_delta_sum = 0.0
        unload_delta_sum = 0.0
        has_load_delta = False
        has_unload_delta = False

        for st_detail_stop in stop_details:
            sid = st_detail_stop.station_id
            station = station_detail_by_id.get(sid)
            rule = st_detail_stop.docking_rule_set
            l_kind, l_items = _classify_filter(rule.load_filter_descriptors)
            u_kind, u_items = _classify_filter(rule.unload_filter_descriptors)

            # Attach any FLIPPED_PLATFORM_MODE diagnostics for visited stations
            for p_diag in platform_diagnostics_by_station.get(sid, []):
                key = (p_diag.code, p_diag.platform_actor_id)
                if key not in attached_plat_diag_keys:
                    attached_plat_diag_keys.add(key)
                    tr_diags.append(
                        TrainDiagnostic(
                            code=p_diag.code,
                            severity=p_diag.severity,
                            message=p_diag.message,
                            inferred=p_diag.inferred,
                            stop_index=st_detail_stop.stop_index,
                            station_id=sid,
                            platform_actor_id=p_diag.platform_actor_id,
                            slot_index=p_diag.slot_index,
                        )
                    )

            # Diagnostic: NOOP_STOP (Load: None AND Unload: None)
            if l_kind == "none" and u_kind == "none":
                tr_diags.append(
                    TrainDiagnostic(
                        code="NOOP_STOP",
                        severity="warning",
                        message=(
                            f"Stop {st_detail_stop.stop_index} ({st_detail_stop.station_name}) "
                            "has both Load and Unload set to None (no-op stop)."
                        ),
                        inferred=False,
                        stop_index=st_detail_stop.stop_index,
                        station_id=sid,
                    )
                )

            # Diagnostic: MISSING_NONE_FILTER
            # Only emit when the station actually has at least one cargo platform in the
            # opposite mode (a 100% LOAD station cannot unload and vice versa).
            if (l_kind == "explicit" and u_kind == "all") or (
                u_kind == "explicit" and l_kind == "all"
            ):
                missing_side = "Unload" if u_kind == "all" else "Load"
                want_load_mode = missing_side == "Load"
                has_opposite_platform = bool(
                    station is not None
                    and any(
                        p.platform_kind in ("freight", "fluid")
                        and p.is_load_mode is want_load_mode
                        for p in station.platforms
                    )
                )
                if has_opposite_platform:
                    tr_diags.append(
                        TrainDiagnostic(
                            code="MISSING_NONE_FILTER",
                            severity="warning",
                            message=(
                                f"Stop {st_detail_stop.stop_index} ({st_detail_stop.station_name}) "
                                f"leaves {missing_side} filter empty (ALL) instead of FGNoneDescriptor."
                            ),
                            inferred=False,
                            stop_index=st_detail_stop.stop_index,
                            station_id=sid,
                        )
                    )

            # Build vehicle-slot alignment matrix
            bay_by_idx = {p.bay_index: p for p in station.platforms} if station else {}
            slot_matches: list[SlotBayMatch] = []
            counted_delta_bays: set[str] = set()
            n_veh = len(veh_slots)

            for v_slot in veh_slots:
                si = v_slot.slot_index
                if si == 0:
                    slot_matches.append(
                        SlotBayMatch(
                            slot_index=0,
                            vehicle_kind=v_slot.vehicle_kind,
                            vehicle_reversed=v_slot.is_orientation_reversed,
                            cargo_type="na",
                            bay_index=0,
                            platform_actor_id=station.actor_id if station else None,
                            platform_kind="station",
                            platform_mode="na",
                            platform_reversed=False,
                            mode_matches_filters=True,
                            can_dock_compatible=True,
                            notes=(
                                "Push-pull reverse docking swaps lead/rear locomotives."
                                if tr.is_push_pull
                                else None
                            ),
                        )
                    )
                    continue

                bay, used_reversed = _resolve_aligned_bay(
                    si,
                    bay_by_idx,
                    n_veh=n_veh,
                    is_push_pull=tr.is_push_pull,
                )
                notes_parts: list[str] = []
                if tr.is_push_pull:
                    rev_slot = n_veh - 1 - si
                    if rev_slot != si:
                        notes_parts.append(
                            f"Push-pull reversed docking aligns this vehicle to bay {rev_slot}."
                        )

                if bay is None:
                    slot_matches.append(
                        SlotBayMatch(
                            slot_index=si,
                            vehicle_kind=v_slot.vehicle_kind,
                            vehicle_reversed=v_slot.is_orientation_reversed,
                            cargo_type=v_slot.cargo_type,
                            bay_index=None,
                            platform_actor_id=None,
                            platform_kind="none",
                            platform_mode="na",
                            platform_reversed=False,
                            mode_matches_filters=True,
                            can_dock_compatible=True,
                            notes=" ".join(notes_parts) if notes_parts else None,
                        )
                    )
                    continue

                p_mode: Literal["load", "unload", "na"] = (
                    "na"
                    if bay.is_load_mode is None
                    else ("load" if bay.is_load_mode else "unload")
                )

                # Accumulate cross-save delta rates for aligned active cargo bays (deduplicated per bay)
                if (
                    v_slot.vehicle_kind == "freight_wagon"
                    and bay.delta_rate_per_min is not None
                    and bay.actor_id not in counted_delta_bays
                ):
                    counted_delta_bays.add(bay.actor_id)
                    if p_mode == "load":
                        load_delta_sum += bay.delta_rate_per_min
                        has_load_delta = True
                    elif p_mode == "unload":
                        unload_delta_sum += bay.delta_rate_per_min
                        has_unload_delta = True

                # Check compatibility: empty wagon can dock at either freight or fluid platform
                can_dock_ok = True
                mode_ok = True
                if v_slot.vehicle_kind == "locomotive":
                    if bay.platform_kind in ("freight", "fluid"):
                        notes_parts.append(
                            "Rear locomotive occupies this bay slot (does not transfer cargo)."
                        )
                else:
                    if bay.platform_kind == "freight" and v_slot.cargo_type == "fluid":
                        can_dock_ok = False
                        notes_parts.append("Fluid cargo wagon aligned to solid freight platform.")
                    elif bay.platform_kind == "fluid" and v_slot.cargo_type == "solid":
                        can_dock_ok = False
                        notes_parts.append("Solid cargo wagon aligned to fluid platform.")

                    if p_mode == "load" and l_kind == "none":
                        mode_ok = False
                    elif p_mode == "unload" and u_kind == "none":
                        mode_ok = False

                    if not can_dock_ok:
                        tr_diags.append(
                            TrainDiagnostic(
                                code="CAR_BAY_MISMATCH",
                                severity="critical",
                                message=(
                                    f"Stop {st_detail_stop.stop_index} ({st_detail_stop.station_name}) "
                                    f"slot {si}: {v_slot.cargo_type} freight wagon cannot dock with "
                                    f"{bay.platform_kind} platform at bay {bay.bay_index}."
                                ),
                                inferred=False,
                                stop_index=st_detail_stop.stop_index,
                                station_id=sid,
                                platform_actor_id=bay.actor_id,
                                slot_index=si,
                            )
                        )

                slot_matches.append(
                    SlotBayMatch(
                        slot_index=si,
                        vehicle_kind=v_slot.vehicle_kind,
                        vehicle_reversed=v_slot.is_orientation_reversed,
                        cargo_type=v_slot.cargo_type,
                        bay_index=bay.bay_index,
                        platform_actor_id=bay.actor_id,
                        platform_kind=bay.platform_kind,
                        platform_mode=p_mode,
                        platform_reversed=bay.is_orientation_reversed,
                        mode_matches_filters=mode_ok,
                        can_dock_compatible=can_dock_ok,
                        notes=" ".join(notes_parts) if notes_parts else None,
                    )
                )

            bay_alignments.append(
                StopBayAlignment(
                    stop_index=st_detail_stop.stop_index,
                    station_id=sid,
                    station_name=st_detail_stop.station_name,
                    reversed_approach_possible=tr.is_push_pull,
                    slots=slot_matches,
                )
            )

        # Pass 1: extract per-car capacity & unload-station demand context (fleet allocation runs after loop)
        train_car_plan_contexts[tid] = _extract_train_car_plan_context(
            train_id=tid,
            is_active_for_fleet=(bool(tr.is_self_driving_enabled) and not bool(tr.is_derailed)),
            vehicles=tr.vehicles,
            is_push_pull=tr.is_push_pull,
            catalog=catalog,
            est_loop_min=est_loop_min,
            stop_details=stop_details,
            station_detail_by_id=station_detail_by_id,
            factory_demand_by_station=factory_demand_by_station,
        )
        car_capacities: list[CarCapacityDetail] = []

        # Diagnostics: SELF_DRIVING_DISABLED, DERAILED, DOCKED_AT_SAVE, STALLED (inferred)
        if not tr.is_self_driving_enabled and n_stops >= 2:
            tr_diags.append(
                TrainDiagnostic(
                    code="SELF_DRIVING_DISABLED",
                    severity="warning",
                    message=f"Train {tr.name} has self-driving disabled despite having {n_stops} stops.",
                    inferred=False,
                )
            )

        if tr.is_derailed:
            tr_diags.append(
                TrainDiagnostic(
                    code="DERAILED",
                    severity="critical",
                    message=f"Train {tr.name} is currently derailed.",
                    inferred=False,
                )
            )

        if is_docked:
            st_dock = station_detail_by_id.get(docked_sid or "")
            tr_diags.append(
                TrainDiagnostic(
                    code="DOCKED_AT_SAVE",
                    severity="info",
                    message=(
                        f"Train {tr.name} is docked at {st_dock.name if st_dock else docked_sid} "
                        "in this snapshot (surgical timetable edits require docked override)."
                    ),
                    inferred=False,
                    station_id=docked_sid,
                )
            )

        # Cross-save inferred STALLED detection (strictly inferred=True, zero unsaved fields).
        # Strictly requires >= 180s of unpaused in-game simulation time so paused servers
        # (delta_play_sec == 0) and short intervals never emit false stall alerts.
        stalled_inferred = False
        lead_track_pos = tr.vehicles[0].track_position if tr.vehicles else None
        cur_track_path = lead_track_pos.track_path if lead_track_pos is not None else None
        cur_track_offset = float(lead_track_pos.offset) if lead_track_pos is not None else None
        current_trains_snap[tid] = {
            "pos_m": [round(vx, 2), round(vy, 2), round(vz, 2)],
            "velocity": round(tr.velocity, 2),
            "current_stop_index": current_stop_idx,
            "is_docked": is_docked,
            "track_path": cur_track_path,
            "track_offset": round(cur_track_offset, 2) if cur_track_offset is not None else None,
        }
        if dt_sec >= STALLED_INFERRED_MIN_DT_SEC and tid in prev_trains_snap:
            prev_t = prev_trains_snap[tid]
            ppos = prev_t.get("pos_m", [vx, vy, vz])
            moved_m = math.sqrt(
                (vx - ppos[0]) ** 2 + (vy - ppos[1]) ** 2 + (vz - ppos[2]) ** 2
            )
            same_stop = prev_t.get("current_stop_index") == current_stop_idx
            zero_track_progress = True
            prev_tp = prev_t.get("track_path")
            prev_to = prev_t.get("track_offset")
            if (
                prev_tp is not None
                and cur_track_path is not None
                and prev_to is not None
                and cur_track_offset is not None
            ):
                if prev_tp != cur_track_path or abs(cur_track_offset - float(prev_to)) >= 100.0:
                    zero_track_progress = False
            if (
                tr.is_self_driving_enabled
                and not tr.is_derailed
                and not is_docked
                and n_stops >= 2
                and abs(tr.velocity) < 1.0
                and moved_m < 1.0
                and same_stop
                and zero_track_progress
            ):
                stalled_inferred = True
                tr_diags.append(
                    TrainDiagnostic(
                        code="STALLED",
                        severity="critical",
                        message=(
                            f"Train {tr.name} has not moved across {int(dt_sec)}s of unpaused "
                            "in-game simulation time between saves (inferred from position/track deltas)."
                        ),
                        inferred=True,
                    )
                )

        # Diagnostic: BACKTRACKING_LOOP (check if car-simulated optimizer saves >=10% and >=500m)
        if n_stops >= 3 and not any_unreachable and total_loop_dist_m > 0.0:
            dist_mat = _build_stop_distance_matrix(
                stop_details, rail_graph, allow_reverse_departure=tr.is_push_pull
            )
            profiles = _build_stop_sim_profiles(stop_details, veh_slots, station_detail_by_id)
            wagon_slots = [v.slot_index for v in veh_slots if v.vehicle_kind == "freight_wagon"]
            _, opt_order, opt_dist, opt_ok, _, _ = optimize_stop_instances(
                dist_mat, profiles, wagon_slots, mode="car_simulated"
            )
            if (
                opt_ok
                and math.isfinite(opt_dist)
                and opt_order != list(range(n_stops))
                and (total_loop_dist_m - opt_dist) >= 500.0
                and (total_loop_dist_m - opt_dist) / total_loop_dist_m >= 0.10
            ):
                saved_km = (total_loop_dist_m - opt_dist) / 1000.0
                pct_saved = ((total_loop_dist_m - opt_dist) / total_loop_dist_m) * 100.0
                tr_diags.append(
                    TrainDiagnostic(
                        code="BACKTRACKING_LOOP",
                        severity="warning",
                        message=(
                            f"Train {tr.name} loop can be shortened by {saved_km:.2f} km "
                            f"({pct_saved:.1f}%) by reordering stops."
                        ),
                        inferred=True,
                    )
                )

        # Multi-snapshot runtime detection: TRAIN_LOOPING_WITHOUT_DOCKING
        # Strictly gated on in-game PlayDurationSeconds (never wall-clock timestamps).
        cargo_sig = compute_train_cargo_signature(veh_slots)
        velocity_m_s = abs(float(tr.velocity)) / 100.0
        current_runtime_rows.append(
            {
                "train_id": tid,
                "current_stop_index": current_stop_idx,
                "pos_x_m": round(vx, 2),
                "pos_y_m": round(vy, 2),
                "cargo_signature": cargo_sig,
                "is_self_driving": bool(tr.is_self_driving_enabled),
                "is_docked": bool(is_docked),
            }
        )
        looping_without_docking, loop_dt_sec, loop_moved_m = detect_looping_without_docking(
            is_self_driving=bool(tr.is_self_driving_enabled),
            is_docked=bool(is_docked),
            stop_count=n_stops,
            current_stop_index=current_stop_idx,
            pos_x_m=vx,
            pos_y_m=vy,
            velocity_m_s=velocity_m_s,
            est_loop_min=est_loop_min,
            cargo_signature=cargo_sig,
            current_play_sec=play_duration_sec,
            history_rows=runtime_history_map.get(tid, []),
        )
        if looping_without_docking and loop_dt_sec is not None:
            target_stop = (
                stop_details[current_stop_idx]
                if 0 <= current_stop_idx < len(stop_details)
                else None
            )
            target_name = target_stop.station_name if target_stop else f"stop {current_stop_idx}"
            tr_diags.append(
                TrainDiagnostic(
                    code="TRAIN_LOOPING_WITHOUT_DOCKING",
                    severity="critical",
                    message=(
                        f"Train {tr.name} has been moving for {loop_dt_sec}s of unpaused play time "
                        f"(est. loop {est_loop_min:.1f} min, moved {loop_moved_m:.0f}m, speed {velocity_m_s:.1f} m/s) "
                        f"without docking at {target_name} or changing cargo. Check diverging switches "
                        "for missing Railroad Switch Controls or misconfigured signals."
                    ),
                    inferred=True,
                    stop_index=current_stop_idx,
                    station_id=target_stop.station_id if target_stop else None,
                )
            )

        # Issue count excludes purely informational DOCKED_AT_SAVE notices
        actionable_issues = sum(1 for d in tr_diags if d.severity in ("critical", "warning"))
        all_diagnostics.extend(tr_diags)

        train_details.append(
            TrainDetail(
                train_id=tid,
                actor_id=tr.actor_id,
                timetable_actor_id=tr.timetable_id,
                name=tr.name,
                has_explicit_name=tr.has_explicit_name,
                consist=tr.consist,
                loco_count=tr.loco_count,
                wagon_count=tr.wagon_count,
                has_rear_loco=tr.has_rear_loco,
                is_push_pull=tr.is_push_pull,
                self_driving_enabled=tr.is_self_driving_enabled,
                has_timetable=has_timetable,
                stop_count=n_stops,
                current_stop_index=current_stop_idx,
                is_docked=is_docked,
                docked_station_id=docked_sid,
                is_derailed=tr.is_derailed,
                stalled_inferred=stalled_inferred,
                looping_without_docking=looping_without_docking,
                loop_distance_m=round(total_loop_dist_m, 2),
                est_loop_min=est_loop_min,
                max_car_fill_pct=round(max_car_fill_pct, 1),
                total_load_delta_rate=round(load_delta_sum, 2) if has_load_delta else None,
                total_unload_delta_rate=round(unload_delta_sum, 2) if has_unload_delta else None,
                issue_count=actionable_issues,
                diagnostics=tr_diags,
                pos_m=Vec3M(x=round(vx, 2), y=round(vy, 2), z=round(vz, 2)),
                play_duration_sec=play_duration_sec,
                delta_play_sec=int(dt_sec) if prev_play_sec is not None else None,
                simulation_paused=(prev_play_sec is not None and int(dt_sec) == 0),
                vehicles=veh_slots,
                stops=stop_details,
                bay_alignments=bay_alignments,
                car_capacities=car_capacities,
                route_polyline=route_polyline,
            )
        )

    # Pass 2: Fleet-wide throughput allocation across all active trains sharing unload stations
    station_fleet_tp: dict[tuple[str, str], float] = defaultdict(float)
    station_fleet_trains: dict[tuple[str, str], set[str]] = defaultdict(set)
    train_tp_by_id_item: dict[tuple[str, str], float] = {}
    for tid, ctx in train_car_plan_contexts.items():
        for item_cls, tp in ctx.total_tp_per_item.items():
            train_tp_by_id_item[(tid, item_cls)] = tp
            if ctx.is_active_for_fleet and tp > 0.0:
                for sid in ctx.station_demands_per_item.get(item_cls, {}):
                    station_fleet_tp[(sid, item_cls)] += tp
                    station_fleet_trains[(sid, item_cls)].add(tid)

    all_diagnostics = []
    final_train_details: list[TrainDetail] = []
    for td in train_details:
        ctx = train_car_plan_contexts.get(td.train_id)
        if ctx is not None:
            caps, sf_diags = _finalize_train_capacities_and_shortfalls(
                ctx,
                station_fleet_tp=station_fleet_tp,
                station_fleet_trains=station_fleet_trains,
                train_tp_by_id_item=train_tp_by_id_item,
            )
            merged_diags = list(td.diagnostics) + sf_diags
            merged_issues = sum(
                1 for d in merged_diags if d.severity in ("critical", "warning")
            )
            td = td.model_copy(
                update={
                    "car_capacities": caps,
                    "diagnostics": merged_diags,
                    "issue_count": merged_issues,
                }
            )
        all_diagnostics.extend(td.diagnostics)
        final_train_details.append(td)
    train_details = final_train_details

    # Update rail_graph audit context & traffic corridor heatmap
    rail_graph.attach_switch_audit_context(
        trains=train_details,
        stations=station_details,
        factories_result=factories_result,
    )
    rail_graph.compute_corridor_heatmap(train_details)

    # Surface MISSING_RAILROAD_SWITCH_CONTROL directly on trapped trains for MCP inspect_train / list_trains
    missing_switches = rail_graph.detect_missing_switch_controls()
    if missing_switches:
        train_detail_by_id = {t.train_id: t for t in train_details}
        for sw in missing_switches:
            cutoff_sid = sw.cutoff_station_ids[0] if sw.cutoff_station_ids else None
            cutoff_names = ", ".join(sw.cutoff_station_names[:2]) if sw.cutoff_station_names else "branch 1+"
            for trapped_tid in sw.trapped_train_ids:
                td = train_detail_by_id.get(trapped_tid)
                if td is None:
                    continue
                stop_idx = next(
                    (s.stop_index for s in td.stops if s.station_id in sw.cutoff_station_ids),
                    None,
                )
                sw_diag = TrainDiagnostic(
                    code="MISSING_RAILROAD_SWITCH_CONTROL",
                    severity="critical",
                    message=(
                        f"Missing Railroad Switch Control at ({sw.pos_m.x:.1f}m, {sw.pos_m.y:.1f}m) "
                        f"({sw.switch_id}) blocks access to {cutoff_names}. "
                        f"Train {td.name} is forced down Branch 0 and cannot reach its cut-off stop."
                    ),
                    inferred=False,
                    stop_index=stop_idx,
                    station_id=cutoff_sid,
                )
                td.diagnostics.append(sw_diag)
                td.issue_count = sum(
                    1 for d in td.diagnostics if d.severity in ("critical", "warning")
                )
                all_diagnostics.append(sw_diag)

    snapshot_out = {
        "play_duration_sec": play_duration_sec,
        "trains": current_trains_snap,
        "platforms": current_platforms_snap,
    }

    return TrainAnalysisResult(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        trains=train_details,
        stations=station_details,
        diagnostics=all_diagnostics,
        train_snapshots=snapshot_out,
        train_runtime_rows=current_runtime_rows,
    )


def _build_stop_distance_matrix(
    stops: list[TimetableStopDetail],
    rail_graph: RailGraph,
    *,
    allow_reverse_departure: bool = False,
) -> list[list[float]]:
    n = len(stops)
    matrix: list[list[float]] = [[math.inf] * n for _ in range(n)]
    for i in range(n):
        matrix[i][i] = 0.0
        for j in range(n):
            if i == j:
                continue
            path = rail_graph.shortest_path(
                stops[i].station_id,
                stops[j].station_id,
                allow_reverse_departure=allow_reverse_departure,
                include_polyline=False,
            )
            if path is not None:
                matrix[i][j] = path.distance_m
    return matrix


def optimize_train_loop(
    world: SaveWorld,
    catalog: GameCatalog,
    rail_graph: RailGraph,
    train_id: str,
    req: OptimizeLoopRequest,
    *,
    analysis_result: TrainAnalysisResult | None = None,
    include_polylines: bool = True,
) -> OptimizeLoopResponse:
    """Optimize a train's stop-instance order using exact Held-Karp (<=12) or 2-opt/SA (>12)."""
    result = (
        analysis_result
        if analysis_result is not None
        else analyze_trains(world, catalog, rail_graph)
    )

    # Resolve train by train_id, full actor_id, or exact name
    target: TrainDetail | None = None
    for tr in result.trains:
        if tr.train_id == train_id or tr.actor_id == train_id or tr.name == train_id:
            target = tr
            break
    if target is None:
        raise KeyError(f"Train not found: {train_id!r}")

    stops = target.stops
    n = len(stops)
    current_order = list(range(n))
    load_cycle_sec = catalog.get_platform_load_cycle_sec()
    station_by_id = {s.station_id: s for s in result.stations}

    dist_matrix = _build_stop_distance_matrix(
        stops, rail_graph, allow_reverse_departure=target.is_push_pull
    )
    profiles = _build_stop_sim_profiles(
        stops, target.vehicles, station_by_id, is_push_pull=target.is_push_pull
    )
    wagon_slots = [v.slot_index for v in target.vehicles if v.vehicle_kind == "freight_wagon"]

    current_leg_dists = [
        dist_matrix[i][(i + 1) % n] if n >= 2 else 0.0 for i in range(n)
    ]
    current_dist_raw = _tour_distance(current_order, dist_matrix)
    current_dist_m = (
        round(current_dist_raw, 2)
        if math.isfinite(current_dist_raw)
        else round(target.loop_distance_m, 2)
    )
    current_loop_min = _estimate_loop_time_min(
        [d if math.isfinite(d) else 0.0 for d in current_leg_dists],
        [s.docking_rule_set for s in stops],
        load_cycle_sec,
    )

    algo, opt_order, opt_dist_raw, feasible, reason, sim_trace = optimize_stop_instances(
        dist_matrix,
        profiles,
        wagon_slots,
        mode=req.mode,
    )

    opt_dist_m = round(opt_dist_raw, 2) if math.isfinite(opt_dist_raw) else current_dist_m
    opt_leg_dists = [
        dist_matrix[opt_order[i]][opt_order[(i + 1) % n]] if n >= 2 else 0.0
        for i in range(n)
    ]
    opt_rules = [stops[idx].docking_rule_set for idx in opt_order]
    opt_loop_min = _estimate_loop_time_min(
        [d if math.isfinite(d) else 0.0 for d in opt_leg_dists],
        opt_rules,
        load_cycle_sec,
    )

    # Build re-indexed proposed_stops preserving `is_current_stop` on the same stop instance
    proposed_stops: list[TimetableStopDetail] = []
    for new_idx, old_idx in enumerate(opt_order):
        orig = stops[old_idx]
        nxt_old = opt_order[(new_idx + 1) % n] if n >= 2 else old_idx
        prev_old = opt_order[(new_idx - 1) % n] if n >= 2 else old_idx
        d_next = dist_matrix[old_idx][nxt_old] if n >= 2 else 0.0
        d_prev = dist_matrix[prev_old][old_idx] if n >= 2 else 0.0
        proposed_stops.append(
            TimetableStopDetail(
                stop_index=new_idx,
                station_id=orig.station_id,
                station_identifier_path=orig.station_identifier_path,
                station_name=orig.station_name,
                is_current_stop=orig.is_current_stop,
                docking_rule_set=orig.docking_rule_set.model_copy(deep=True),
                distance_to_next_m=round(d_next, 2) if math.isfinite(d_next) else None,
                reachable_from_prev=math.isfinite(d_prev),
                raw_name=orig.raw_name,
                concise_label=orig.concise_label,
                physical_direction=orig.physical_direction,
                direction_mismatch=orig.direction_mismatch,
                parent_factory_id=orig.parent_factory_id,
                parent_factory_name=orig.parent_factory_name,
                station_override_active=orig.station_override_active,
                bay_strip=list(orig.bay_strip),
                visiting_trains=list(orig.visiting_trains),
            )
        )

    if include_polylines:
        poly_before = _assemble_loop_polyline(
            current_order, stops, rail_graph, allow_reverse_departure=target.is_push_pull
        )
        poly_after = _assemble_loop_polyline(
            opt_order, stops, rail_graph, allow_reverse_departure=target.is_push_pull
        )
    else:
        poly_before = []
        poly_after = []

    return OptimizeLoopResponse(
        train_id=target.train_id,
        mode=req.mode,
        algorithm_used=algo,
        feasible=feasible,
        infeasibility_reason=reason,
        current_order=current_order,
        optimized_order=opt_order,
        current_distance_m=current_dist_m,
        optimized_distance_m=opt_dist_m,
        distance_saved_m=round(max(0.0, current_dist_m - opt_dist_m), 2),
        current_loop_min=current_loop_min,
        optimized_loop_min=opt_loop_min,
        time_saved_min=round(max(0.0, current_loop_min - opt_loop_min), 2),
        proposed_stops=proposed_stops,
        car_simulation_trace=sim_trace,
        map_polyline_before=poly_before,
        map_polyline_after=poly_after,
    )


def simulate_route(
    rail_graph: RailGraph,
    analysis_result: TrainAnalysisResult | None,
    req: SimulateRouteRequest,
) -> SimulateRouteResponse:
    """Evaluate a proposed train route over existing stations before building or patching.

    Resolves station_ids (accepting station_id, actor_id, identifier_path, or exact
    station name), computes original directed loop distance and estimated loop time,
    optionally optimizes stop order (exact Held-Karp <= 12 stops, 2-opt/SA > 12 stops),
    and returns leg-by-leg distances, unreachable legs, and per-car/fleet throughput
    across stack sizes 50, 100, 200, 500, and fluid (1600 m3/car).
    """
    # Build lookup from all known station identifiers and exact station names
    alias_to_sid_name: dict[str, tuple[str, str]] = {}
    if analysis_result is not None:
        for st in analysis_result.stations:
            pair = (st.station_id, st.name)
            alias_to_sid_name[st.station_id] = pair
            alias_to_sid_name[st.actor_id] = pair
            if st.identifier_path:
                alias_to_sid_name[st.identifier_path] = pair
                alias_to_sid_name[short_class_name(st.identifier_path)] = pair
            if st.name:
                alias_to_sid_name.setdefault(st.name, pair)

    for sid, orient in rail_graph.station_orientations.items():
        pair = (sid, orient.name)
        alias_to_sid_name.setdefault(sid, pair)
        alias_to_sid_name.setdefault(orient.actor_id, pair)
        if orient.identifier_path:
            alias_to_sid_name.setdefault(orient.identifier_path, pair)
            alias_to_sid_name.setdefault(short_class_name(orient.identifier_path), pair)
        if orient.name:
            alias_to_sid_name.setdefault(orient.name, pair)

    resolved: list[tuple[str, str]] = []
    for raw_ref in req.station_ids:
        token = raw_ref.strip()
        hit = alias_to_sid_name.get(token)
        if hit is None:
            rg_sid = rail_graph.resolve_station_id(token)
            if rg_sid is not None:
                orient = rail_graph.station_orientations.get(rg_sid)
                hit = (rg_sid, orient.name if orient else rg_sid)
        if hit is None:
            raise ValueError(f"Unknown station identifier or name: {raw_ref!r}")
        resolved.append(hit)

    n = len(resolved)
    dist_matrix: list[list[float]] = [[math.inf] * n for _ in range(n)]
    for i in range(n):
        dist_matrix[i][i] = 0.0
        for j in range(n):
            if i == j:
                continue
            path = rail_graph.shortest_path(
                resolved[i][0],
                resolved[j][0],
                allow_reverse_departure=False,
                include_polyline=False,
            )
            if path is not None:
                dist_matrix[i][j] = path.distance_m

    default_rules = [DockingRuleSetSchema() for _ in range(n)]

    # Original stop-order metrics
    orig_leg_dists_raw = [dist_matrix[i][(i + 1) % n] for i in range(n)]
    orig_all_reachable = all(math.isfinite(d) for d in orig_leg_dists_raw)
    orig_finite_dists = [d if math.isfinite(d) else 0.0 for d in orig_leg_dists_raw]
    original_distance_m = round(sum(orig_finite_dists), 2)
    original_est_loop_min = (
        _estimate_loop_time_min(orig_finite_dists, default_rules, req.load_cycle_sec)
        if orig_all_reachable
        else 0.0
    )

    # Optimize order if requested and >= 3 stops
    chosen_order = list(range(n))
    optimized_flag = False
    if req.optimize_order and n >= 3:
        if n <= EXACT_HELD_KARP_MAX_STOPS:
            hk_order, hk_dist = _held_karp_exact(dist_matrix)
            if hk_order is not None and math.isfinite(hk_dist):
                chosen_order = hk_order
                optimized_flag = True
        else:
            dummy_profiles = [
                _StopSimProfile(
                    stop_index=i,
                    station_id=resolved[i][0],
                    station_name=resolved[i][1],
                    slot_actions={},
                )
                for i in range(n)
            ]
            opt_order, opt_dist = _two_opt_annealing(
                dist_matrix,
                dummy_profiles,
                [],
                None,
                car_simulated=False,
            )
            if math.isfinite(opt_dist):
                chosen_order = opt_order
                optimized_flag = True

    # Build leg-by-leg details and unreachable legs for chosen_order
    legs: list[SimulatedLegDetail] = []
    unreachable_legs: list[UnreachableLegSchema] = []
    chosen_finite_dists: list[float] = []

    for i in range(n):
        src_idx = chosen_order[i]
        dst_idx = chosen_order[(i + 1) % n]
        src_sid, src_name = resolved[src_idx]
        dst_sid, dst_name = resolved[dst_idx]
        d = dist_matrix[src_idx][dst_idx]
        if math.isfinite(d):
            d_rounded = round(d, 2)
            chosen_finite_dists.append(d_rounded)
            legs.append(
                SimulatedLegDetail(
                    from_station_id=src_sid,
                    from_station_name=src_name,
                    to_station_id=dst_sid,
                    to_station_name=dst_name,
                    distance_m=d_rounded,
                    reachable=True,
                )
            )
        else:
            chosen_finite_dists.append(0.0)
            legs.append(
                SimulatedLegDetail(
                    from_station_id=src_sid,
                    from_station_name=src_name,
                    to_station_id=dst_sid,
                    to_station_name=dst_name,
                    distance_m=None,
                    reachable=False,
                )
            )
            unreachable_legs.append(
                UnreachableLegSchema(
                    from_station_id=src_sid,
                    from_station_name=src_name,
                    to_station_id=dst_sid,
                    to_station_name=dst_name,
                    reason="no directed rail path",
                )
            )

    total_distance_m = round(sum(chosen_finite_dists), 2)
    est_loop_min = (
        _estimate_loop_time_min(chosen_finite_dists, default_rules, req.load_cycle_sec)
        if not unreachable_legs
        else 0.0
    )
    distance_saved_m = (
        round(max(0.0, original_distance_m - total_distance_m), 2)
        if (orig_all_reachable and not unreachable_legs)
        else 0.0
    )

    # Throughput table for solid stack sizes 50, 100, 200, 500 + fluid (1600 m3/car)
    throughput_rows: list[SimulatedCarThroughput] = []
    for ss in (50, 100, 200, 500):
        car_cap = float(FREIGHT_WAGON_SLOTS * ss)
        per_car = round(car_cap / est_loop_min, 2) if est_loop_min > 0.0 else 0.0
        fleet = round((car_cap * req.wagon_count) / est_loop_min, 2) if est_loop_min > 0.0 else 0.0
        throughput_rows.append(
            SimulatedCarThroughput(
                stack_size=ss,
                label=f"Stack {ss}",
                per_car_per_min=per_car,
                fleet_per_min=fleet,
                unit="items/min",
            )
        )
    fluid_per_car = round(FLUID_CAR_CAPACITY_M3 / est_loop_min, 2) if est_loop_min > 0.0 else 0.0
    fluid_fleet = (
        round((FLUID_CAR_CAPACITY_M3 * req.wagon_count) / est_loop_min, 2)
        if est_loop_min > 0.0
        else 0.0
    )
    throughput_rows.append(
        SimulatedCarThroughput(
            stack_size=50000,
            label="Fluid (1600 m3/car)",
            per_car_per_min=fluid_per_car,
            fleet_per_min=fluid_fleet,
            unit="m3/min",
        )
    )

    return SimulateRouteResponse(
        ordered_station_ids=[resolved[idx][0] for idx in chosen_order],
        ordered_station_names=[resolved[idx][1] for idx in chosen_order],
        optimized=optimized_flag,
        wagon_count=req.wagon_count,
        total_distance_m=total_distance_m,
        est_loop_min=est_loop_min,
        original_distance_m=original_distance_m,
        original_est_loop_min=original_est_loop_min,
        distance_saved_m=distance_saved_m,
        legs=legs,
        unreachable_legs=unreachable_legs,
        throughput_by_stack_size=throughput_rows,
    )


__all__ = [
    "EXACT_HELD_KARP_MAX_STOPS",
    "FG_NONE_DESCRIPTOR",
    "STALLED_INFERRED_MIN_DT_SEC",
    "TrainAnalysisResult",
    "analyze_trains",
    "canonical_train_id",
    "optimize_stop_instances",
    "optimize_train_loop",
    "simulate_route",
    "simulate_stop_order",
]
