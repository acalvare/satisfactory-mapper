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

from app.analysis.regions import classify_region_label
from app.analysis.resources import (
    PURITY_MULTIPLIERS,
    _extractor_base_rate,
    _lookup_node_entry,
    _normalize_purity,
    load_resource_node_lookup,
)
from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    BeltData,
    ConduitConnectorData,
    FactoryBuildingData,
    FactoryConnectionData,
    InventoryItemData,
    LiftData,
    PipeConnectionData,
    PipeData,
    PipeNetworkData,
    PowerCircuitData,
    PowerInfoData,
    ResourceNodeData,
    SplinePointData,
    TrainData,
    TrainPlatformData,
    TrainStationData,
    extract_factory_domain,
    extract_power_circuits,
    short_class_name,
    unreal_cm_to_m,
    unreal_to_map_2d,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    FactoryAlertRef,
    FactoryDetail,
    FactoryExtractorDetail,
    FactoryHealthStatus,
    FactorySummary,
    FactoryTerminalStation,
    HealthStatus,
    InventoryEntry,
    ItemRate,
    MachineDetail,
    MachineHealthStatus,
    StationBayChip,
    StationVisitingTrain,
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

_RAW_SOLID_RESOURCES: frozenset[str] = frozenset(
    {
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
    }
)

_RAW_FLUID_RESOURCES: frozenset[str] = frozenset(
    {
        "Desc_Water_C",
        "Desc_LiquidOil_C",
        "Desc_NitrogenGas_C",
    }
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_STATION_PREFIX_RE = re.compile(r"^(?:->|<-|\s)+")
_STATION_PARENS_RE = re.compile(r"\([^)]*\)")
_STATION_ROLE_SUFFIX_RE = re.compile(
    r"(?:[\s\-_/]+(?:in|out|input|output|import|imports|export|exports))+$",
    re.IGNORECASE,
)
_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_FREIGHT_PLATFORM_SLOTS = 48
_FLUID_PLATFORM_CAPACITY_M3 = 2400.0
_STATION_SPATIAL_FALLBACK_M = 350.0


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
    connectors: list[ConduitConnectorData] = field(default_factory=list)
    connectors_by_id: dict[str, ConduitConnectorData] = field(default_factory=dict)
    resource_nodes: list[ResourceNodeData] = field(default_factory=list)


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
    station_override_active_ids: set[str] = field(default_factory=set)
    station_terminals: dict[str, FactoryTerminalStation] = field(default_factory=dict)
    platform_traced_items: dict[str, tuple[str, str]] = field(default_factory=dict)
    factory_extractors: dict[str, list[FactoryExtractorDetail]] = field(default_factory=dict)
    in_plan_factory_ids: set[str] = field(default_factory=set)

    def get_factory(self, factory_id: str) -> FactoryDetail | None:
        for fac in self.all_factories or self.factories:
            if fac.factory_id == factory_id:
                return fac
        return None


@dataclass
class PlanScope:
    """Resolved set of in-plan factories and their attached stations, trains, and power circuits."""

    factory_ids: set[str] = field(default_factory=set)
    station_keys: set[str] = field(default_factory=set)
    train_ids: set[str] = field(default_factory=set)
    circuit_ids: set[int] = field(default_factory=set)
    actor_ids: set[str] = field(default_factory=set)


def _is_legacy_named_train(name: str | None) -> bool:
    low = str(name or "").lower()
    return "obsolete" in low or "legacy" in low


def compute_plan_scope(
    factories_result: Any | None,
    *,
    trains_result: Any | None = None,
    power_result: Any | None = None,
    plan_compare: Any | None = None,
) -> PlanScope:
    """Resolve in-plan factories, attached stations, visiting trains, and serving power circuits.

    A factory is in-plan iff `not factory.is_legacy` AND (`factory.in_plan` OR
    `bool(factory.linked_plan_id)` OR `plan_compare` matched it to a planned factory).
    """
    scope = PlanScope()
    if factories_result is None and plan_compare is None:
        return scope

    plan_matched_ids: set[str] = set()
    plan_matched_station_ids: set[str] = set()
    plan_matched_train_ids: set[str] = set()
    if plan_compare is not None and bool(getattr(plan_compare, "plan_loaded", False)):
        for pf in getattr(plan_compare, "factories", None) or []:
            mfid = getattr(pf, "matched_factory_id", None)
            if mfid:
                plan_matched_ids.add(str(mfid))
        for ps in getattr(plan_compare, "stations", None) or []:
            msid = getattr(ps, "matched_station_id", None)
            if msid:
                plan_matched_station_ids.add(str(msid))
                plan_matched_station_ids.add(short_class_name(str(msid)))
        for pt in getattr(plan_compare, "trains", None) or []:
            for mtid in getattr(pt, "matched_train_ids", None) or []:
                if mtid:
                    plan_matched_train_ids.add(str(mtid))

    all_facs: list[Any] = []
    if factories_result is not None:
        if isinstance(factories_result, (list, tuple)):
            all_facs = list(factories_result)
        elif isinstance(factories_result, dict):
            all_facs = list(factories_result.values())
        else:
            for attr in ("all_factories", "factories", "summaries"):
                val = getattr(factories_result, attr, None)
                if val:
                    all_facs = list(val)
                    break

    for fac in all_facs:
        fid = str(getattr(fac, "factory_id", "") or "")
        if not fid:
            continue
        is_legacy = bool(getattr(fac, "is_legacy", False))
        is_in_plan = (not is_legacy) and (
            bool(getattr(fac, "in_plan", False))
            or bool(getattr(fac, "linked_plan_id", None))
            or (fid in plan_matched_ids)
        )
        if is_in_plan:
            scope.factory_ids.add(fid)

    # Union matched planned stations and trains directly from plan_compare
    scope.station_keys.update(plan_matched_station_ids)
    scope.train_ids.update(plan_matched_train_ids)

    if not scope.factory_ids and not scope.station_keys and not scope.train_ids:
        return scope

    # Collect actors (machines, factory members, linked extractors)
    machine_to_factory = (
        getattr(factories_result, "machine_to_factory", None) or {}
        if factories_result is not None
        else {}
    )
    for aid, fid in machine_to_factory.items():
        if fid in scope.factory_ids:
            scope.actor_ids.add(str(aid))

    factory_members = (
        getattr(factories_result, "factory_members", None) or {}
        if factories_result is not None
        else {}
    )
    for fid in scope.factory_ids:
        for aid in factory_members.get(fid, ()) or ():
            scope.actor_ids.add(str(aid))

    for fac in all_facs:
        fid = str(getattr(fac, "factory_id", "") or "")
        if fid not in scope.factory_ids:
            continue
        for m in getattr(fac, "machines", None) or []:
            maid = getattr(m, "actor_id", None)
            if maid:
                scope.actor_ids.add(str(maid))
        for ext in getattr(fac, "extractors", None) or []:
            eaid = getattr(ext, "actor_id", None)
            if eaid:
                scope.actor_ids.add(str(eaid))
        for sid in getattr(fac, "attached_station_ids", None) or []:
            if sid:
                scope.station_keys.add(str(sid))
                scope.station_keys.add(short_class_name(str(sid)))
        for sid in getattr(fac, "serving_stations", None) or []:
            if sid:
                scope.station_keys.add(str(sid))
                scope.station_keys.add(short_class_name(str(sid)))

    # Collect attached station keys from station_to_factory and trains_result.stations
    station_to_factory = (
        getattr(factories_result, "station_to_factory", None) or {}
        if factories_result is not None
        else {}
    )
    for st_key, fid in station_to_factory.items():
        if fid in scope.factory_ids:
            scope.station_keys.add(str(st_key))
            scope.station_keys.add(short_class_name(str(st_key)))

    legacy_train_ids: set[str] = set()
    if trains_result is not None:
        for tr in getattr(trains_result, "trains", None) or []:
            if _is_legacy_named_train(getattr(tr, "name", None)):
                tid = str(getattr(tr, "train_id", "") or "")
                taid = str(getattr(tr, "actor_id", "") or "")
                if tid:
                    legacy_train_ids.add(tid)
                if taid:
                    legacy_train_ids.add(taid)

        for st in getattr(trains_result, "stations", None) or []:
            sid = str(getattr(st, "station_id", "") or "")
            aid = str(getattr(st, "actor_id", "") or "")
            ipath = str(getattr(st, "identifier_path", "") or "")
            pfid = getattr(st, "parent_factory_id", None)
            if (
                (pfid and str(pfid) in scope.factory_ids)
                or (sid and sid in scope.station_keys)
                or (aid and aid in scope.station_keys)
                or (ipath and ipath in scope.station_keys)
            ):
                if sid:
                    scope.station_keys.add(sid)
                if aid:
                    scope.station_keys.add(aid)
                    scope.station_keys.add(short_class_name(aid))
                if ipath:
                    scope.station_keys.add(ipath)
                for tid in getattr(st, "serving_train_ids", None) or []:
                    if tid and str(tid) not in legacy_train_ids:
                        scope.train_ids.add(str(tid))

        # Collect trains visiting at least one station attached to an in-plan factory
        for tr in getattr(trains_result, "trains", None) or []:
            tid = str(getattr(tr, "train_id", "") or "")
            taid = str(getattr(tr, "actor_id", "") or "")
            if _is_legacy_named_train(getattr(tr, "name", None)):
                continue
            if (tid and tid in scope.train_ids) or (taid and taid in scope.train_ids):
                if tid:
                    scope.train_ids.add(tid)
                if taid:
                    scope.train_ids.add(taid)
                continue
            visits_plan_station = False
            for stop in getattr(tr, "stops", None) or []:
                stop_sid = str(getattr(stop, "station_id", "") or "")
                stop_ipath = str(getattr(stop, "station_identifier_path", "") or "")
                if (
                    (stop_sid and stop_sid in scope.station_keys)
                    or (stop_ipath and stop_ipath in scope.station_keys)
                ):
                    visits_plan_station = True
                    break
            if visits_plan_station:
                if tid:
                    scope.train_ids.add(tid)
                if taid:
                    scope.train_ids.add(taid)

    if legacy_train_ids:
        scope.train_ids.difference_update(legacy_train_ids)

    # Collect power circuits serving in-plan factories
    if power_result is not None:
        actor_to_circuit = getattr(power_result, "actor_to_circuit", None) or {}
        for aid in scope.actor_ids:
            cid = actor_to_circuit.get(aid)
            if cid is not None:
                scope.circuit_ids.add(int(cid))
        power_resp = getattr(power_result, "response", None)
        for circuit in getattr(power_resp, "circuits", None) or []:
            for tc in getattr(circuit, "top_consumers", None) or []:
                if getattr(tc, "factory_id", None) in scope.factory_ids:
                    scope.circuit_ids.add(int(circuit.circuit_id))
                    break

    return scope


# ---------------------------------------------------------------------------
# Helpers: Geometry, Naming, Catalog Lookups, Structured Station Metadata
# ---------------------------------------------------------------------------


def _slugify(text: str, max_len: int = 36) -> str:
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    if not slug:
        slug = "factory"
    return slug[:max_len].rstrip("-")


def normalize_station_base_name(name: str) -> str:
    """Strip leading arrows, parenthesized bay annotations, and In/Out/Export/Import suffixes."""
    cleaned = _STATION_PARENS_RE.sub("", name)
    if "(" in cleaned:
        cleaned = cleaned.split("(", 1)[0]
    cleaned = _STATION_PREFIX_RE.sub("", cleaned)
    cleaned = cleaned.replace("->", "").replace("<-", "").strip(" -/|,")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    stripped = _STATION_ROLE_SUFFIX_RE.sub("", cleaned).strip(" -/|,")
    if stripped:
        cleaned = stripped
    return cleaned or name.strip()


def _clean_station_name(name: str) -> str:
    return normalize_station_base_name(name)


def _norm_token(text: str) -> str:
    t = _ALNUM_RE.sub("", text.lower())
    if len(t) > 3 and t.endswith("s"):
        t = t[:-1]
    return t


def _name_acronyms(text: str) -> set[str]:
    """Generate common Satisfactory abbreviations from a display name (e.g. HSC, HMF, SmP, AI)."""
    words = [w for w in re.split(r"[\s\-_/]+", text.strip()) if w]
    if not words:
        return set()
    acronyms: set[str] = set()
    if len(words) >= 2:
        acronyms.add("".join(w[0].lower() for w in words if w[0].isalnum()))
    if len(words) >= 2 and words[0].isupper() and len(words[0]) >= 2:
        acronyms.add(words[0].lower())
    # Special common 2-word abbreviations like Smart Plating -> smp, Quickwire -> qw
    low = text.lower()
    if low == "smart plating":
        acronyms.add("smp")
    elif low == "quickwire":
        acronyms.add("qw")
    elif low == "ai limiter":
        acronyms.add("ai")
    elif low == "aluminum casing":
        acronyms.add("ac")
    elif low == "alclad aluminum sheet":
        acronyms.add("as")
    elif low == "steel pipe":
        acronyms.add("sp")
    elif low == "steel beam":
        acronyms.add("sb")
    elif low == "computer":
        acronyms.add("comp")
    elif low == "caterium ingot":
        acronyms.add("cat")
    return acronyms


def _is_clean_area_tag(raw_station_name: str, base_factory_name: str) -> str | None:
    """Return a clean human-readable area tag if raw_station_name is a place name, not noisy syntax."""
    raw = raw_station_name.strip()
    if not raw:
        return None
    # Reject noisy routing syntax or slash-separated bay descriptions
    if "/" in raw or "->" in raw or "<-" in raw:
        return None
    # Strip trailing (Legacy) / (Obsolete) markers only
    tag = re.sub(r"\s*\((?:legacy|obsolete)\)\s*$", "", raw, flags=re.IGNORECASE).strip()
    if "(" in tag or ")" in tag:
        return None
    if not (2 <= len(tag) <= 36):
        return None
    norm_tag = _norm_token(tag)
    norm_base = _norm_token(base_factory_name)
    norm_base_fac = _norm_token(f"{base_factory_name} factory")
    if not norm_tag or norm_tag in (norm_base, norm_base_fac):
        return None
    return tag


def _station_name_matches_factory(
    station_raw_name: str,
    factory_names: list[str],
    output_names: list[str],
) -> float:
    """Score how strongly a station's normalized base name matches a factory's names/outputs."""
    base = normalize_station_base_name(station_raw_name)
    if not base or "/" in base:
        return 0.0
    base_norm = _norm_token(base)
    base_words = [w.lower() for w in re.split(r"[\s\-_/]+", base) if w]
    if not base_norm:
        return 0.0

    best = 0.0
    all_targets = [t for t in (*factory_names, *output_names) if t]
    for target in all_targets:
        t_norm = _norm_token(target)
        t_words = [w.lower() for w in re.split(r"[\s\-_/]+", target) if w]
        if not t_norm:
            continue
        if base_norm == t_norm:
            best = max(best, 3.0)
            continue
        # Strip trailing "factory" from base when comparing
        base_no_fac = re.sub(r"\bfactory\b", "", base, flags=re.IGNORECASE).strip()
        if base_no_fac and _norm_token(base_no_fac) == t_norm:
            best = max(best, 2.8)
            continue
        acronyms = _name_acronyms(target)
        if base_norm in acronyms or (base_words and base_words[0] in acronyms):
            best = max(best, 2.5)
            continue
        if len(base_norm) >= 3 and (t_norm.startswith(base_norm) or base_norm.startswith(t_norm)):
            best = max(best, 2.0)
            continue
        if len(base_words) >= 1 and len(base_words[0]) >= 4:
            if any(tw.startswith(base_words[0]) for tw in t_words):
                best = max(best, 1.5)
    return best


def compute_physical_direction(
    bay_strip: list[StationBayChip],
) -> Literal["import", "export", "mixed", "empty"]:
    """Derive physical direction strictly from mIsInLoadMode across non-empty cargo bays."""
    has_load = any(chip.mode == "load" for chip in bay_strip if chip.kind != "empty")
    has_unload = any(chip.mode == "unload" for chip in bay_strip if chip.kind != "empty")
    if has_load and has_unload:
        return "mixed"
    if has_unload:
        return "import"
    if has_load:
        return "export"
    return "empty"


def compute_direction_mismatch(
    raw_name: str,
    physical_direction: Literal["import", "export", "mixed", "empty"],
) -> bool:
    """Return True if leading arrow hint contradicts actual physical bay direction."""
    stripped = raw_name.strip()
    if stripped.startswith("->") and physical_direction == "export":
        return True
    if stripped.startswith("<-") and physical_direction == "import":
        return True
    return False


def build_concise_station_label(
    bay_strip: list[StationBayChip],
    physical_direction: Literal["import", "export", "mixed", "empty"],
) -> str:
    """Build a crisp, grouped station summary like 'IN: Cable x2' or 'OUT: High-Speed Connector'."""
    if physical_direction == "empty":
        return "Empty"
    prefix = {
        "import": "IN",
        "export": "OUT",
        "mixed": "MIXED",
    }[physical_direction]

    ordered_counts: dict[str, int] = {}
    for chip in bay_strip:
        if chip.kind == "empty" or not chip.item_name:
            continue
        ordered_counts[chip.item_name] = ordered_counts.get(chip.item_name, 0) + 1

    if not ordered_counts:
        return f"{prefix}: Empty"

    parts = [
        f"{item} x{cnt}" if cnt > 1 else item
        for item, cnt in ordered_counts.items()
    ]
    if len(parts) > 3:
        shown = ", ".join(parts[:3])
        return f"{prefix}: {shown} +{len(parts) - 3}"
    return f"{prefix}: {', '.join(parts)}"


def compute_platform_fill_pct(plat: TrainPlatformData, catalog: GameCatalog) -> float:
    """Compute platform storage fill percentage (48 solid slots or 2400 m3 fluid)."""
    if plat.platform_kind == "empty" or not plat.inventory:
        return 0.0
    total_frac = 0.0
    for inv in plat.inventory:
        meta = catalog.items.get(inv.item_short_class, {})
        is_fl = bool(meta.get("is_fluid")) or inv.is_fluid
        if is_fl:
            qty_m3 = inv.raw_num_items / 1000.0
            total_frac += qty_m3 / _FLUID_PLATFORM_CAPACITY_M3
        else:
            stack = max(1, int(meta.get("stack_size") or 100))
            total_frac += (float(inv.raw_num_items) / stack) / _FREIGHT_PLATFORM_SLOTS
    return round(min(100.0, total_frac * 100.0), 1)


def _trace_platform_item(
    plat: TrainPlatformData,
    catalog: GameCatalog,
    belt_item_map: dict[str, str],
    directed_in: dict[str, list[tuple[str, str]]],
    directed_out: dict[str, list[tuple[str, str]]],
    pipe_net_fluid_by_actor: dict[str, str],
    buildings_by_id: dict[str, FactoryBuildingData],
) -> tuple[str | None, str | None]:
    """Resolve dominant item for a platform from inventory or traced connected belts/pipes."""
    if plat.platform_kind == "empty":
        return None, None

    if plat.inventory:
        dom = max(plat.inventory, key=lambda x: x.quantity)
        short, display, _, _, _, _ = _lookup_item_meta(catalog, dom.item_short_class)
        return short, display

    if plat.platform_kind == "liquid":
        fl = pipe_net_fluid_by_actor.get(plat.actor_id)
        if fl:
            short, display, _, _, _, _ = _lookup_item_meta(catalog, fl)
            return short, display
        return None, None

    # Walk connected conveyor graph up to 4 hops to find traced belt/lift item
    def _walk_dir(graph: dict[str, list[tuple[str, str]]]) -> str | None:
        q: deque[tuple[str, int]] = deque([(plat.actor_id, 0)])
        seen: set[str] = {plat.actor_id}
        while q:
            cur, depth = q.popleft()
            if depth >= 4:
                continue
            for nb, _ in graph.get(cur, ()):
                if nb in seen:
                    continue
                seen.add(nb)
                traced = belt_item_map.get(nb)
                if traced:
                    return traced
                b = buildings_by_id.get(nb)
                if b is None or b.category in ("splitter", "merger", "storage"):
                    q.append((nb, depth + 1))
        return None

    primary_graph = directed_in if plat.is_in_load_mode is True else directed_out
    secondary_graph = directed_out if plat.is_in_load_mode is True else directed_in
    found = _walk_dir(primary_graph) or _walk_dir(secondary_graph)
    if found:
        short, display, _, _, _, _ = _lookup_item_meta(catalog, found)
        return short, display
    return None, None


def _resolve_station_overrides(
    station_overrides: dict[str, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """Use explicit station_overrides or read from active AppRuntime DB if already initialized."""
    if station_overrides is not None:
        return station_overrides
    try:
        import app.runtime as _rt_mod

        rt = getattr(_rt_mod, "_RUNTIME_SINGLETON", None)
        if rt is not None and getattr(rt, "db", None) is not None:
            return rt.db.list_station_overrides()
    except Exception:
        pass
    return {}


def _resolve_active_plan(plan: Any | None) -> Any | None:
    """Use explicit plan or read from active AppRuntime singleton if already initialized."""
    if plan is not None:
        return plan
    try:
        import app.runtime as _rt_mod

        rt = getattr(_rt_mod, "_RUNTIME_SINGLETON", None)
        if rt is not None:
            return getattr(rt, "plan", None)
    except Exception:
        pass
    return None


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


_BIOMASS_GENERATOR_CLASSES: frozenset[str] = frozenset(
    {
        "Build_GeneratorBiomass_C",
        "Build_GeneratorBiomass_Automated_C",
        "Build_GeneratorIntegratedBiomass_C",
    }
)
_BIOMASS_STANDBY_GRID_MW: float = 1000.0


def _is_zero_power_building(
    b: FactoryBuildingData,
    catalog: GameCatalog | None = None,
) -> bool:
    """Return True for passive buildings that cannot draw grid power (e.g. FrackingExtractor)."""
    if b.short_class == "Build_FrackingExtractor_C":
        return True
    if catalog is not None:
        meta = catalog.buildings.get(b.short_class)
        if meta is not None:
            if meta.get("category") == "variable_manufacturer" or meta.get("has_variable_power"):
                return False
            if float(meta.get("power_consumption_mw", 0.0) or 0.0) <= 0.0:
                return True
    return False


def _infer_unpowered_machines(
    world: SaveWorld,
    buildings: list[FactoryBuildingData],
    power_info_by_id: dict[str, PowerInfoData],
    power_info_by_outer: dict[str, PowerInfoData],
    power_circuits_arg: dict[str, Any] | None,
    catalog: GameCatalog | None = None,
) -> set[str]:
    """Identify machines inferred to be unpowered due to circuit deficit or disconnection."""
    unpowered: set[str] = set()
    zero_power_actor_ids = {
        b.actor_id for b in buildings if _is_zero_power_building(b, catalog)
    }

    # 1. Honour explicit power_circuits payload from analysis/power.py if supplied
    if isinstance(power_circuits_arg, dict):
        direct_ids = (
            power_circuits_arg.get("unpowered_machine_ids")
            or power_circuits_arg.get("unpowered_actor_ids")
        )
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
        if b.actor_id in zero_power_actor_ids:
            continue
        if b.is_production_paused or b.is_producing:
            continue
        if b.category == "production" and not b.recipe_class:
            continue
        cid = actor_to_circuit.get(b.actor_id)
        if cid is None:
            # Disconnected from every power circuit while configured and not paused
            # (Satisfactory serializes 0.1 MW standby mTargetConsumption even when unwired)
            unpowered.add(b.actor_id)
        elif cid in deficit_cids or circuit_capacity.get(cid, 0.0) <= 0.0:
            unpowered.add(b.actor_id)

    unpowered.difference_update(zero_power_actor_ids)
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
    *,
    primary_grid_capacity_mw: float = 0.0,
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
        elif b.short_class == "Build_GeneratorIntegratedBiomass_C" or (
            b.short_class in _BIOMASS_GENERATOR_CLASSES
            and primary_grid_capacity_mw >= _BIOMASS_STANDBY_GRID_MW
        ):
            status = "standby"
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


def find_harmless_internal_bp_machine_ids(
    machines: list[MachineDetail],
    leaving_output_items: set[str],
    catalog: Any,
    internally_consumed_items: set[str] | None = None,
) -> set[str]:
    """Identify back-pressured machines that are harmless on-site single-output intermediates.

    A machine is a harmless on-site intermediate backup when:
      1. Its health_status == "back_pressured",
      2. Its recipe has exactly 1 product (never multi-output byproduct recipes), and
      3. That single product is consumed on-site (in internally_consumed_items) and
         is not in the factory's leaving/terminal outputs (leaving_output_items).
    """
    if not machines or catalog is None:
        return set()
    recipes_map = getattr(catalog, "recipes", None) or {}
    if not recipes_map:
        return set()

    if internally_consumed_items is None:
        consumed: set[str] = set()
        for m in machines:
            rc = getattr(m, "recipe_class", None)
            if not rc:
                continue
            rec = recipes_map.get(short_class_name(str(rc)))
            if not rec:
                continue
            for ing in rec.get("ingredients") or []:
                ic = short_class_name(str(ing.get("item_class", "")))
                if ic:
                    consumed.add(ic)
    else:
        consumed = internally_consumed_items

    if not consumed:
        return set()

    harmless_ids: set[str] = set()
    for m in machines:
        if getattr(m, "health_status", "") != "back_pressured":
            continue
        rc = getattr(m, "recipe_class", None)
        if not rc:
            continue
        rec = recipes_map.get(short_class_name(str(rc)))
        if not rec:
            continue
        prods = rec.get("products") or []
        if len(prods) != 1:
            continue
        prod_cls = short_class_name(str(prods[0].get("item_class", "")))
        if prod_cls and prod_cls in consumed and prod_cls not in leaving_output_items:
            aid = str(getattr(m, "actor_id", ""))
            if aid:
                harmless_ids.add(aid)
    return harmless_ids


def find_terminal_machine_ids(
    machines: list[MachineDetail],
    leaving_output_items: set[str],
    catalog: Any,
    buildings_by_id: dict[str, FactoryBuildingData] | None = None,
) -> set[str]:
    """Identify terminal machines whose efficiency defines the factory's headline efficiency.

    A machine is terminal when:
      1. It is a power generator (produces power for the grid / combined oil plants), OR
      2. Its recipe produces at least one item in `leaving_output_items`.

    Internal-only feeder stages (such as overbuilt Copper Ingot Smelters or Wire
    Constructors consumed solely on-site) are excluded so harmlessly back-pressured
    feeders do not drag down a healthy factory's efficiency, and healthy upstream
    feeders do not mask a starving output stage.
    """
    if not machines:
        return set()

    recipes_map = (getattr(catalog, "recipes", None) or {}) if catalog is not None else {}
    buildings_meta = (getattr(catalog, "buildings", None) or {}) if catalog is not None else {}

    terminal_ids: set[str] = set()
    for m in machines:
        aid = str(getattr(m, "actor_id", ""))
        if not aid:
            continue

        # 1. Power generators are always terminal outputs (MW)
        is_gen = False
        if buildings_by_id is not None and aid in buildings_by_id:
            is_gen = buildings_by_id[aid].category == "generator"
        else:
            bcls = str(getattr(m, "building_class", "") or "")
            bmeta = buildings_meta.get(bcls) or {}
            if bmeta.get("category") == "generator":
                is_gen = True
            elif any(tok in bcls for tok in ("Generator", "Biomass", "Nuclear")):
                is_gen = True
        if is_gen:
            terminal_ids.add(aid)
            continue

        # 2. Production machines producing at least one leaving output item
        if not leaving_output_items or not recipes_map:
            continue
        rc = getattr(m, "recipe_class", None)
        if not rc:
            continue
        rec = recipes_map.get(short_class_name(str(rc))) or recipes_map.get(str(rc))
        if not rec:
            continue
        for prod in rec.get("products") or []:
            prod_cls = short_class_name(str(prod.get("item_class", "")))
            if prod_cls and prod_cls in leaving_output_items:
                terminal_ids.add(aid)
                break

    return terminal_ids


def _machine_low_input_items(
    m: MachineDetail,
    catalog: Any,
    buildings_by_id: dict[str, FactoryBuildingData] | None = None,
) -> set[str]:
    """Return short item class names for inputs that are missing or low (<50% fill / <1.5 cycles)."""
    low: set[str] = set()
    inv_by_cls = {
        short_class_name(str(e.item_class)): e
        for e in (getattr(m, "input_inventory", None) or [])
        if getattr(e, "item_class", None)
    }
    recipes_map = (getattr(catalog, "recipes", None) or {}) if catalog is not None else {}
    buildings_meta = (getattr(catalog, "buildings", None) or {}) if catalog is not None else {}

    rc = getattr(m, "recipe_class", None)
    if rc and recipes_map:
        rec = recipes_map.get(short_class_name(str(rc))) or recipes_map.get(str(rc))
        if rec:
            for ing in rec.get("ingredients") or []:
                ic = short_class_name(str(ing.get("item_class", "")))
                if not ic:
                    continue
                entry = inv_by_cls.get(ic)
                amt = float(ing.get("amount", 0.0) or 0.0)
                if entry is None:
                    low.add(ic)
                elif entry.fill_pct is not None and float(entry.fill_pct) < 50.0:
                    low.add(ic)
                elif amt > 0.0 and float(entry.quantity) < amt * 1.5:
                    low.add(ic)
            return low

    # Power generators or machines without a recipe_class
    for ic, entry in inv_by_cls.items():
        if entry.fill_pct is None or float(entry.fill_pct) < 50.0:
            low.add(ic)

    aid = str(getattr(m, "actor_id", ""))
    b = buildings_by_id.get(aid) if (buildings_by_id is not None and aid) else None
    bcls = str(getattr(m, "building_class", "") or (getattr(b, "short_class", "") if b else ""))
    bmeta = buildings_meta.get(bcls) or {}

    if b is not None and getattr(b, "category", None) == "generator":
        fuel_cls = short_class_name(str(getattr(b, "current_fuel_class", None) or ""))
        if fuel_cls:
            entry = inv_by_cls.get(fuel_cls)
            if entry is None or entry.fill_pct is None or float(entry.fill_pct) < 50.0:
                low.add(fuel_cls)
            for f_entry in bmeta.get("fuels") or []:
                if short_class_name(str(f_entry.get("fuel_class", ""))) == fuel_cls:
                    supp = short_class_name(str(f_entry.get("supplemental_class", "")))
                    if supp:
                        s_entry = inv_by_cls.get(supp)
                        if s_entry is None or s_entry.fill_pct is None or float(s_entry.fill_pct) < 50.0:
                            low.add(supp)
                    break
    elif not inv_by_cls and bmeta.get("category") == "generator":
        for f_entry in bmeta.get("fuels") or []:
            fc = short_class_name(str(f_entry.get("fuel_class", "")))
            if fc:
                low.add(fc)
            supp = short_class_name(str(f_entry.get("supplemental_class", "")))
            if supp:
                low.add(supp)

    return low


def find_causal_internal_machine_ids(
    machines: list[MachineDetail],
    terminal_machine_ids: set[str],
    catalog: Any,
    *,
    harmless_internal_bp_ids: set[str] | None = None,
    buildings_by_id: dict[str, FactoryBuildingData] | None = None,
    top_level_eff_pct: float | None = None,
) -> set[str]:
    """Trace backwards from underperforming terminal machines to find ONLY internal
    machines that are actually causing a top-level input shortage.

    An internal (non-terminal) machine is causal iff:
      1. Top-level terminal efficiency has actually dropped (< 97.5%),
      2. An underperforming terminal machine (or an already-causal internal machine)
         is missing or low on an input item X that this internal machine produces, AND
      3. This internal machine is itself underperforming/unpowered/starving (excluding
         standby, no_recipe, and harmless single-output back-pressured machines whose
         output slot is already full of X).
    """
    if not machines or not terminal_machine_ids or catalog is None:
        return set()
    if top_level_eff_pct is not None and top_level_eff_pct >= 97.5:
        return set()

    recipes_map = getattr(catalog, "recipes", None) or {}
    if not recipes_map:
        return set()

    harmless_bp = harmless_internal_bp_ids or set()

    # Seed short items from underperforming terminal machines (not back_pressured/unpowered/standby)
    queue: deque[str] = deque()
    seen_items: set[str] = set()
    for m in machines:
        aid = str(getattr(m, "actor_id", ""))
        if aid not in terminal_machine_ids:
            continue
        hs = str(getattr(m, "health_status", ""))
        if hs in ("standby", "no_recipe", "back_pressured", "unpowered"):
            continue
        eff = float(getattr(m, "efficiency_5m", 0.0) or 0.0)
        if eff < 97.5 or hs in ("starving", "degraded"):
            for ic in _machine_low_input_items(m, catalog, buildings_by_id=buildings_by_id):
                if ic not in seen_items:
                    seen_items.add(ic)
                    queue.append(ic)

    if not queue:
        return set()

    # Index internal machines by the items they produce
    producers_by_item: dict[str, list[MachineDetail]] = defaultdict(list)
    for m in machines:
        aid = str(getattr(m, "actor_id", ""))
        if not aid or aid in terminal_machine_ids or aid in harmless_bp:
            continue
        hs = str(getattr(m, "health_status", ""))
        if hs in ("standby", "no_recipe"):
            continue
        rc = getattr(m, "recipe_class", None)
        if not rc:
            continue
        rec = recipes_map.get(short_class_name(str(rc))) or recipes_map.get(str(rc))
        if not rec:
            continue
        for prod in rec.get("products") or []:
            prod_cls = short_class_name(str(prod.get("item_class", "")))
            if prod_cls:
                producers_by_item[prod_cls].append(m)

    causal_ids: set[str] = set()
    while queue:
        ic = queue.popleft()
        for m in producers_by_item.get(ic, ()):
            aid = str(getattr(m, "actor_id", ""))
            if aid in causal_ids:
                continue
            hs = str(getattr(m, "health_status", ""))
            eff = float(getattr(m, "efficiency_5m", 0.0) or 0.0)
            if eff < 97.5 or hs in ("starving", "degraded", "unpowered", "back_pressured"):
                causal_ids.add(aid)
                if hs not in ("unpowered", "back_pressured"):
                    for next_ic in _machine_low_input_items(
                        m, catalog, buildings_by_id=buildings_by_id
                    ):
                        if next_ic not in seen_items:
                            seen_items.add(next_ic)
                            queue.append(next_ic)

    return causal_ids


def _rollup_factory_health(
    machines: list[MachineDetail],
    harmless_internal_bp_ids: set[str] | None = None,
    terminal_machine_ids: set[str] | None = None,
    causal_internal_machine_ids: set[str] | None = None,
) -> tuple[FactoryHealthStatus, list[str], float, int]:
    if not machines:
        return "idle", [], 0.0, 0

    harmless_bp = harmless_internal_bp_ids or set()
    status_counts = Counter(m.health_status for m in machines)
    active_count = sum(1 for m in machines if m.is_producing)
    eff_machines = [
        m for m in machines if m.health_status not in ("standby", "no_recipe")
    ]
    raw_avg_eff = (
        round(sum(m.efficiency_5m for m in eff_machines) / len(eff_machines), 2)
        if eff_machines
        else 0.0
    )

    # Prefer terminal machines (leaving-output producers + power generators) when
    # supplied so overbuilt on-site feeder stages never distort factory efficiency.
    terminal_eff_machines = (
        [m for m in eff_machines if m.actor_id in terminal_machine_ids]
        if terminal_machine_ids
        else []
    )
    if terminal_eff_machines:
        avg_eff = round(
            sum(m.efficiency_5m for m in terminal_eff_machines) / len(terminal_eff_machines),
            2,
        )
        health_eff_machines = [
            m for m in terminal_eff_machines if m.actor_id not in harmless_bp
        ]
        health_eff = (
            round(
                sum(m.efficiency_5m for m in health_eff_machines) / len(health_eff_machines),
                2,
            )
            if health_eff_machines
            else avg_eff
        )
    else:
        health_eff_machines = [
            m for m in eff_machines if m.actor_id not in harmless_bp
        ]
        health_eff = (
            round(
                sum(m.efficiency_5m for m in health_eff_machines) / len(health_eff_machines),
                2,
            )
            if health_eff_machines
            else raw_avg_eff
        )
        avg_eff = health_eff

    # Internal (non-terminal) machines only raise factory health warnings if they are
    # on the causal upstream shortage chain for an underperforming terminal output.
    if terminal_machine_ids:
        if causal_internal_machine_ids is not None:
            allowed_warn_ids = (
                set(terminal_machine_ids)
                if health_eff >= 97.5
                else (set(terminal_machine_ids) | set(causal_internal_machine_ids))
            )
            warn_machines = [m for m in machines if m.actor_id in allowed_warn_ids]
        elif terminal_eff_machines and health_eff >= 97.5:
            warn_machines = [m for m in machines if m.actor_id in terminal_machine_ids]
        else:
            warn_machines = machines
    else:
        warn_machines = machines
    warn_status_counts = Counter(m.health_status for m in warn_machines)
    effective_bp_count = sum(
        1
        for m in warn_machines
        if m.health_status == "back_pressured" and m.actor_id not in harmless_bp
    )
    non_harmless_count = sum(1 for m in warn_machines if m.actor_id not in harmless_bp)
    effective_n = non_harmless_count if non_harmless_count > 0 else len(warn_machines)

    inferred_flags: list[str] = []
    if warn_status_counts["unpowered"] > 0:
        inferred_flags.append("unpowered_inferred")

    n = len(machines)
    warn_n = len(warn_machines) or n
    if warn_status_counts["unpowered"] >= max(1, (warn_n + 1) // 2):
        health: FactoryHealthStatus = "unpowered"
    elif status_counts["standby"] + status_counts["no_recipe"] == n or (
        active_count == 0
        and raw_avg_eff < 1.0
        and status_counts["starving"] == 0
        and status_counts["back_pressured"] == 0
    ):
        health = "idle"
    elif (
        health_eff >= 97.5
        and warn_status_counts["unpowered"] == 0
        and effective_bp_count < max(1, (effective_n + 1) // 2)
    ):
        health = "healthy"
    elif (
        health_eff >= 95.0
        and warn_status_counts["starving"] == 0
        and warn_status_counts["unpowered"] == 0
    ):
        health = "healthy"
    elif (
        health_eff < 50.0
        or (warn_status_counts["starving"] + warn_status_counts["unpowered"]) > effective_n * 0.5
    ):
        health = "critical"
    elif (
        health_eff < 80.0
        or warn_status_counts["starving"] > 0
        or effective_bp_count > 0
    ):
        health = "warning"
    else:
        health = "degraded"

    return health, inferred_flags, avg_eff, active_count


def _resolve_resource_node_lookup() -> dict[str, dict[str, str]]:
    """Return active runtime resource_node_lookup if initialized, else default file lookup."""
    try:
        import app.runtime as _rt_mod

        rt = getattr(_rt_mod, "_RUNTIME_SINGLETON", None)
        if rt is not None and isinstance(getattr(rt, "resource_node_lookup", None), dict):
            return rt.resource_node_lookup
    except Exception:
        pass
    return load_resource_node_lookup()


def _discover_factory_extractors(
    world: SaveWorld,
    extracted: ExtractedWorldCache,
    catalog: GameCatalog,
    valid_factory_keys: list[str],
    key_to_members: dict[str, set[str]],
    factory_centroids: dict[str, tuple[float, float, float]],
    belt_item_map: dict[str, str],
    directed_out: dict[str, list[tuple[str, str]]],
    pipe_net_fluid_by_actor: dict[str, str],
    unpowered_ids: set[str],
) -> dict[str, list[FactoryExtractorDetail]]:
    """Post-clustering downstream walk from every extractor across the full uncut graph.

    Keeps existing 2D clustering cuts 100% intact while attaching both dedicated
    and shared extractors (miners, oil extractors, water extractors, fracking
    extractors) onto every factory cluster they feed.
    """
    core_machine_to_factory: dict[str, str] = {}
    for fkey in valid_factory_keys:
        for aid in key_to_members.get(fkey, ()):
            b = extracted.buildings_by_id.get(aid)
            if b is not None and b.category in ("production", "generator"):
                core_machine_to_factory[aid] = fkey

    if not core_machine_to_factory:
        return {}

    fc_by_id = {c.component_id: c for c in extracted.factory_connections}
    pc_by_id = {c.component_id: c for c in extracted.pipe_connections}

    belt_out_adj: dict[str, set[str]] = defaultdict(set)
    for src, targets in directed_out.items():
        for dst, _ in targets:
            belt_out_adj[src].add(dst)
    for fc in extracted.factory_connections:
        if not fc.connected_component:
            continue
        other = fc_by_id.get(fc.connected_component)
        if other is None:
            continue
        u, v = fc.outer_path, other.outer_path
        if not u or not v or u == v:
            continue
        ru, _ = _port_role(fc.component_id)
        rv, _ = _port_role(other.component_id)
        if ru == "any" and rv == "any":
            belt_out_adj[u].add(v)
            belt_out_adj[v].add(u)

    pipe_adj: dict[str, set[str]] = defaultdict(set)
    for pc in extracted.pipe_connections:
        if not pc.connected_component:
            continue
        other = pc_by_id.get(pc.connected_component)
        if other and pc.outer_path and other.outer_path and pc.outer_path != other.outer_path:
            pipe_adj[pc.outer_path].add(other.outer_path)
            pipe_adj[other.outer_path].add(pc.outer_path)

    # Link floor/wall passthrough connectors to their snapped lifts/pipes
    for lf in extracted.lifts:
        for pt in lf.snapped_passthroughs:
            belt_out_adj[lf.actor_id].add(pt)
            belt_out_adj[pt].add(lf.actor_id)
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
                belt_out_adj[conn.actor_id].add(outer)
                belt_out_adj[outer].add(conn.actor_id)

    connector_ids = set(extracted.connectors_by_id.keys())
    resource_lookup = _resolve_resource_node_lookup()
    nodes_by_id: dict[str, ResourceNodeData] = {}
    for rn in extracted.resource_nodes:
        nodes_by_id[rn.actor_id] = rn
        short_rn = short_class_name(rn.actor_id)
        if short_rn and short_rn not in nodes_by_id:
            nodes_by_id[short_rn] = rn

    def _find_resource_node(ext: FactoryBuildingData) -> ResourceNodeData | None:
        if ext.extractable_resource:
            rn = nodes_by_id.get(ext.extractable_resource) or nodes_by_id.get(
                short_class_name(ext.extractable_resource)
            )
            if rn is not None:
                return rn
        if ext.short_class == "Build_WaterPump_C":
            return None
        ex_m = unreal_cm_to_m(ext.pos_cm)
        best: ResourceNodeData | None = None
        best_d = 15.0
        for rn in extracted.resource_nodes:
            d = math.dist(ex_m, unreal_cm_to_m(rn.pos_cm))
            if d < best_d:
                best_d = d
                best = rn
        return best

    factory_extractors: dict[str, list[FactoryExtractorDetail]] = defaultdict(list)

    extractors = [
        b
        for b in extracted.buildings
        if b.category == "extractor" and b.short_class != "Build_FrackingSmasher_C"
    ]

    for ext in extractors:
        ex_pos_m = unreal_cm_to_m(ext.pos_cm)
        is_fluid_ext = ext.short_class in (
            "Build_OilPump_C",
            "Build_WaterPump_C",
            "Build_FrackingExtractor_C",
        )
        # Walk downstream across the full uncut belt/pipe graph:
        # up to 25 conduit segment hops (zero-cost fittings/junctions/pumps/valves/holes),
        # capped at 65 total actor hops and 500m Euclidean distance from extractor.
        q: deque[tuple[str, int, int]] = deque([(ext.actor_id, 0, 0)])
        seen: set[str] = {ext.actor_id}
        fed_factories: set[str] = set()
        reached_machines: list[str] = []

        while q:
            cur, seg_hops, total_steps = q.popleft()
            if seg_hops >= 30 or total_steps >= 65:
                continue
            neighbors = pipe_adj.get(cur, set()) if is_fluid_ext else (
                belt_out_adj.get(cur, set()) | pipe_adj.get(cur, set())
            )
            for nb in neighbors:
                if nb in seen:
                    continue
                seen.add(nb)
                if nb in core_machine_to_factory:
                    fed_factories.add(core_machine_to_factory[nb])
                    reached_machines.append(nb)
                    continue
                if nb in extracted.platforms_by_id or nb in extracted.stations_by_id:
                    continue
                b_nb = extracted.buildings_by_id.get(nb)
                if b_nb is not None and b_nb.category in ("extractor", "sink"):
                    continue
                sp = world.get_span(nb)
                if sp is not None and sp.pos is not None:
                    if math.dist(ex_pos_m, unreal_cm_to_m(sp.pos)) > 500.0:
                        continue
                hop_inc = 0 if nb in connector_ids else 1
                q.append((nb, seg_hops + hop_inc, total_steps + 1))

        if not fed_factories:
            continue

        # Resolve resource class, purity, and rate
        rn = _find_resource_node(ext)
        l_entry = None
        if ext.extractable_resource:
            l_entry = _lookup_node_entry(resource_lookup, ext.extractable_resource)
        if l_entry is None and rn is not None:
            l_entry = _lookup_node_entry(resource_lookup, rn.actor_id)

        res_class: str | None = None
        if l_entry and l_entry.get("resource_class"):
            raw_rc = l_entry["resource_class"]
            try:
                res_class = catalog.resolve_item(raw_rc)
            except ValueError:
                res_class = short_class_name(raw_rc)
        if not res_class and rn is not None and rn.resource_class_override:
            res_class = short_class_name(rn.resource_class_override)
        if not res_class and ext.output_inventory:
            res_class = ext.output_inventory[0].item_short_class
        if not res_class and ext.actor_id in pipe_net_fluid_by_actor:
            res_class = pipe_net_fluid_by_actor[ext.actor_id]
        if not res_class and ext.short_class in _EXTRACTOR_DEFAULT_ITEM:
            res_class = _EXTRACTOR_DEFAULT_ITEM[ext.short_class]

        # Check traced items on directly adjacent conduits (up to 3 hops)
        if not res_class:
            tr_q: deque[tuple[str, int]] = deque([(ext.actor_id, 0)])
            tr_seen: set[str] = {ext.actor_id}
            while tr_q and not res_class:
                c_node, d_hop = tr_q.popleft()
                if d_hop >= 3:
                    continue
                for nb in belt_out_adj.get(c_node, set()) | pipe_adj.get(c_node, set()):
                    if nb in tr_seen:
                        continue
                    tr_seen.add(nb)
                    traced = belt_item_map.get(nb) or pipe_net_fluid_by_actor.get(nb)
                    if traced:
                        res_class = traced
                        break
                    tr_q.append((nb, d_hop + 1))

        # Check downstream reached machines' recipe raw resource ingredients
        if not res_class and reached_machines:
            raw_pool = _RAW_FLUID_RESOURCES if is_fluid_ext else _RAW_SOLID_RESOURCES
            ing_votes: Counter[str] = Counter()
            for mid in reached_machines:
                mb = extracted.buildings_by_id.get(mid)
                if mb is None:
                    continue
                if mb.category == "production" and mb.recipe_class:
                    rec = _lookup_recipe(catalog, mb.recipe_class)
                    if rec:
                        for ing in rec.get("ingredients", []):
                            ic = short_class_name(str(ing.get("item_class", "")))
                            if ic in raw_pool:
                                ing_votes[ic] += 1
                elif mb.category == "generator" and mb.current_fuel_class:
                    fc_short = short_class_name(mb.current_fuel_class)
                    if fc_short in raw_pool:
                        ing_votes[fc_short] += 1
            if ing_votes:
                res_class = ing_votes.most_common(1)[0][0]

        if not res_class:
            res_class = _infer_extractor_item(ext, pipe_net_fluid_by_actor)

        if res_class:
            res_short, res_name, _, _, _, _ = _lookup_item_meta(catalog, res_class)
        else:
            res_short = None
            res_name = "Unknown"

        # Purity and rate_inferred
        if ext.short_class == "Build_WaterPump_C":
            purity = "normal"
            rate_inferred = False
        else:
            raw_purity = (l_entry.get("purity") if l_entry else None) or (
                rn.purity_override if rn is not None else None
            )
            norm_p = _normalize_purity(raw_purity)
            if norm_p == "unmapped":
                purity = "unknown"
                rate_inferred = True
            else:
                purity = norm_p
                rate_inferred = False

        clock_ratio = max(0.0, float(ext.current_potential))
        clock_pct = round(clock_ratio * 100.0, 2)
        live_eff = _compute_efficiency_5m(ext)

        base_rate, is_fl = _extractor_base_rate(ext.short_class, catalog)
        purity_mult = PURITY_MULTIPLIERS.get(purity, 1.0)
        rate_cap = 600.0 if is_fl else 1200.0
        if ext.is_production_paused or base_rate <= 0.0:
            rate_per_min = 0.0
        else:
            rate_per_min = round(min(rate_cap, base_rate * purity_mult * clock_ratio), 2)

        # Power MW
        pinfo = (
            extracted.power_info_by_id.get(ext.power_info) if ext.power_info else None
        ) or extracted.power_info_by_outer.get(ext.actor_id)
        if pinfo is not None and pinfo.target_consumption > 0.0:
            power_mw = round(pinfo.target_consumption, 3)
        elif ext.is_production_paused or ext.short_class == "Build_FrackingExtractor_C":
            power_mw = 0.0
        else:
            try:
                power_mw = round(
                    catalog.compute_machine_power_mw(
                        ext.short_class,
                        clock_ratio=clock_ratio,
                    ),
                    3,
                )
            except Exception:
                power_mw = 0.0

        # Health status
        max_out_fill = 0.0
        for inv in ext.output_inventory:
            _, _, _, _, _, stack_size = _lookup_item_meta(catalog, inv.item_short_class)
            cap = (stack_size / 1000.0) if inv.is_fluid else float(stack_size)
            if cap > 0:
                max_out_fill = max(max_out_fill, min(100.0, (inv.quantity / cap) * 100.0))

        ext_health: HealthStatus
        if ext.is_production_paused:
            ext_health = "standby"
        elif ext.actor_id in unpowered_ids:
            ext_health = "unpowered"
        elif ext.is_producing and live_eff >= 95.0:
            ext_health = "healthy"
        elif max_out_fill >= 90.0:
            ext_health = "back_pressured"
        elif ext.is_producing or live_eff > 0.0:
            ext_health = "degraded"
        else:
            ext_health = "idle"

        bldg_name = _lookup_building_name(catalog, ext.short_class)
        shared_count = len(fed_factories)
        pos_vec = Vec3M(
            x=round(ex_pos_m[0], 2),
            y=round(ex_pos_m[1], 2),
            z=round(ex_pos_m[2], 2),
        )

        for fid in sorted(fed_factories):
            centroid = factory_centroids.get(fid, (0.0, 0.0, 0.0))
            dist_m = round(math.dist(ex_pos_m, centroid), 1)
            factory_extractors[fid].append(
                FactoryExtractorDetail(
                    actor_id=ext.actor_id,
                    building_class=ext.short_class,
                    building_name=bldg_name,
                    resource_class=res_short,
                    resource_name=res_name,
                    purity=purity,
                    clock_pct=clock_pct,
                    live_efficiency=live_eff,
                    health_status=ext_health,
                    power_mw=power_mw,
                    rate_per_min=rate_per_min,
                    rate_inferred=rate_inferred,
                    shared_factory_count=shared_count,
                    distance_m=dist_m,
                    pos_m=pos_vec,
                )
            )

    for fid in factory_extractors:
        factory_extractors[fid].sort(
            key=lambda e: (e.resource_name.lower(), e.distance_m, e.actor_id)
        )

    return dict(factory_extractors)


def _splitter_port_allows_item(
    b: FactoryBuildingData,
    port_suf: str,
    item_class: str,
) -> bool:
    """Return True if a Smart/Programmable Splitter routes item_class out of port_suf."""
    if not b.sort_rules:
        return True
    port_rules: dict[str, list[str]] = defaultdict(list)
    explicit_items: set[str] = set()
    for rule in b.sort_rules:
        port_name = f"Output{rule.output_index + 1}"
        r_short = short_class_name(rule.item_class)
        if r_short:
            port_rules[port_name].append(r_short)
            if r_short not in _SPLITTER_SPECIAL_SHORT:
                explicit_items.add(r_short)

    rules_for_port = port_rules.get(port_suf, [])
    if not rules_for_port:
        return True
    specific = [r for r in rules_for_port if r not in _SPLITTER_SPECIAL_SHORT]
    if specific:
        return item_class in specific
    if any(r in _SPLITTER_WILDCARD_SHORT or r in _SPLITTER_OVERFLOW_SHORT for r in rules_for_port):
        return True
    if any(r in _SPLITTER_ANY_UNDEFINED_SHORT for r in rules_for_port):
        return item_class not in explicit_items
    if all(r in _SPLITTER_NONE_SHORT for r in rules_for_port):
        return False
    return True


def _compute_factory_leaving_items(
    extracted: ExtractedWorldCache,
    catalog: GameCatalog,
    valid_factory_keys: list[str],
    key_to_members: dict[str, set[str]],
    station_to_factory: dict[str, str],
    belt_item_map: dict[str, str],
    directed_out: dict[str, list[tuple[str, str]]],
    directed_in: dict[str, list[tuple[str, str]]],
    pipe_net_fluid_by_actor: dict[str, str],
) -> dict[str, set[str]]:
    """Compute per-factory items that physically leave via Train LOAD or cross-factory conduits.

    Excludes items that only flow into local machines or a local AWESOME Sink,
    while capturing:
      1. Train LOAD platform exits (inventory + upstream traced producers in the factory).
      2. Cross-factory belt/lift/storage exits (including Smart Splitter sorted lines)
         terminating in another factory G != F or an external Train LOAD platform.
      3. Cross-factory pipe exits terminating in another factory G != F or liquid LOAD platform.
    """
    fc_by_id = {c.component_id: c for c in extracted.factory_connections}
    pc_by_id = {c.component_id: c for c in extracted.pipe_connections}

    # Uncut directed conveyor graph (including passthrough connectors and any-to-any links)
    dir_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    dir_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for src, targets in directed_out.items():
        dir_out[src].extend(targets)
    for dst, sources in directed_in.items():
        dir_in[dst].extend(sources)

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
        if ru == "any" and rv == "any":
            dir_out[u].append((v, su))
            dir_out[v].append((u, sv))
            dir_in[v].append((u, sv))
            dir_in[u].append((v, su))

    pipe_adj: dict[str, set[str]] = defaultdict(set)
    for pc in extracted.pipe_connections:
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
            dir_in[lf.actor_id].append((pt, "snap"))
            dir_in[pt].append((lf.actor_id, "snap"))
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
                dir_in[conn.actor_id].append((outer, "snap"))
                dir_in[outer].append((conn.actor_id, "snap"))

    core_m2f: dict[str, str] = {}
    for fkey in valid_factory_keys:
        for aid in key_to_members.get(fkey, ()):
            b = extracted.buildings_by_id.get(aid)
            if b is not None and b.category in ("production", "generator"):
                core_m2f[aid] = fkey

    plat_to_fac: dict[str, str] = {}
    for st in extracted.stations:
        st_fac = station_to_factory.get(st.actor_id) or station_to_factory.get(
            short_class_name(st.actor_id)
        )
        if st_fac:
            for pid in st.platform_chain:
                plat_to_fac[pid] = st_fac

    # Precompute solid/fluid products and accepted ingredients per production/generator building
    bldg_solid_prods: dict[str, set[str]] = {}
    bldg_fluid_prods: dict[str, set[str]] = {}
    bldg_solid_ings: dict[str, set[str]] = {}
    bldg_fluid_ings: dict[str, set[str]] = {}

    for aid in core_m2f:
        b = extracted.buildings_by_id[aid]
        s_prods: set[str] = set()
        f_prods: set[str] = set()
        s_ings: set[str] = set()
        f_ings: set[str] = set()
        if b.category == "production" and b.recipe_class:
            rec = _lookup_recipe(catalog, b.recipe_class)
            if rec:
                for p in rec.get("products", []):
                    ic = short_class_name(str(p.get("item_class", "")))
                    if not ic:
                        continue
                    if p.get("unit") == "m3":
                        f_prods.add(ic)
                    else:
                        s_prods.add(ic)
                for ing in rec.get("ingredients", []):
                    ic = short_class_name(str(ing.get("item_class", "")))
                    if not ic:
                        continue
                    if ing.get("unit") == "m3":
                        f_ings.add(ic)
                    else:
                        s_ings.add(ic)
        elif b.category == "generator" and b.current_fuel_class:
            fc_s = short_class_name(b.current_fuel_class)
            if fc_s:
                if catalog.items.get(fc_s, {}).get("is_fluid"):
                    f_ings.add(fc_s)
                else:
                    s_ings.add(fc_s)
            bldg_meta = catalog.buildings.get(b.short_class) or {}
            for f_entry in bldg_meta.get("fuels") or []:
                if short_class_name(str(f_entry.get("fuel_class", ""))) == fc_s:
                    supp = short_class_name(str(f_entry.get("supplemental_class", "")))
                    if supp:
                        f_ings.add(supp)
                    break
        bldg_solid_prods[aid] = s_prods
        bldg_fluid_prods[aid] = f_prods
        bldg_solid_ings[aid] = s_ings
        bldg_fluid_ings[aid] = f_ings

    leaving_by_factory: dict[str, set[str]] = defaultdict(set)

    # 1. Train LOAD platform exits: trace upstream into feeding factory (or owning station factory)
    for plat in extracted.platforms:
        if plat.is_in_load_mode is not True or plat.platform_kind == "empty":
            continue
        plat_inv_items: set[str] = {
            inv.item_short_class for inv in plat.inventory if inv.item_short_class
        }
        if plat.platform_kind == "liquid":
            fl = pipe_net_fluid_by_actor.get(plat.actor_id)
            if fl:
                plat_inv_items.add(fl)
            q_p: deque[tuple[str, int]] = deque([(plat.actor_id, 0)])
            seen_p: set[str] = {plat.actor_id}
            upstream_facs: set[str] = set()
            while q_p:
                cur, depth = q_p.popleft()
                if depth >= 45:
                    continue
                for nb in pipe_adj.get(cur, ()):
                    if nb in seen_p:
                        continue
                    seen_p.add(nb)
                    if nb in core_m2f:
                        nfid = core_m2f[nb]
                        fprods = bldg_fluid_prods.get(nb, set())
                        net_fl = pipe_net_fluid_by_actor.get(cur) or pipe_net_fluid_by_actor.get(nb)
                        matched = set()
                        if net_fl and net_fl in fprods:
                            matched.add(net_fl)
                        elif fprods & plat_inv_items:
                            matched.update(fprods & plat_inv_items)
                        elif fprods and not plat_inv_items:
                            matched.update(fprods)
                        if matched:
                            upstream_facs.add(nfid)
                            leaving_by_factory[nfid].update(matched)
                        continue
                    if nb in extracted.platforms_by_id or nb in extracted.stations_by_id:
                        continue
                    nb_b = extracted.buildings_by_id.get(nb)
                    if nb_b is not None and nb_b.category in ("extractor", "sink"):
                        continue
                    q_p.append((nb, depth + 1))
            if not upstream_facs:
                owner_fid = plat_to_fac.get(plat.actor_id)
                if owner_fid:
                    leaving_by_factory[owner_fid].update(plat_inv_items)
        else:
            q_s: deque[tuple[str, int]] = deque([(plat.actor_id, 0)])
            seen_s: set[str] = {plat.actor_id}
            upstream_facs = set()
            traced_on_feed: set[str] = set()
            while q_s:
                cur, depth = q_s.popleft()
                if depth >= 45:
                    continue
                for nb, _ in dir_in.get(cur, ()):
                    if nb in seen_s:
                        continue
                    seen_s.add(nb)
                    tr_ic = belt_item_map.get(nb)
                    if tr_ic:
                        traced_on_feed.add(tr_ic)
                    if nb in core_m2f:
                        nfid = core_m2f[nb]
                        sprods = bldg_solid_prods.get(nb, set())
                        if sprods:
                            upstream_facs.add(nfid)
                            leaving_by_factory[nfid].update(sprods)
                        continue
                    if nb in extracted.platforms_by_id or nb in extracted.stations_by_id:
                        continue
                    nb_b = extracted.buildings_by_id.get(nb)
                    if nb_b is not None and nb_b.category in ("extractor", "sink"):
                        continue
                    q_s.append((nb, depth + 1))
            if upstream_facs:
                for ufid in upstream_facs:
                    leaving_by_factory[ufid].update(plat_inv_items)
            else:
                owner_fid = plat_to_fac.get(plat.actor_id)
                if owner_fid:
                    leaving_by_factory[owner_fid].update(plat_inv_items)
                    leaving_by_factory[owner_fid].update(traced_on_feed)

    # 2. Cross-factory belt / lift / pipe exits from producers (and storages) in Factory F
    for fkey in valid_factory_keys:
        members = key_to_members.get(fkey, ())
        for aid in members:
            b = extracted.buildings_by_id.get(aid)
            if b is None:
                continue

            # 2a. Solid exits from production buildings (or storage containers with inventory)
            seed_solids: set[str] = set()
            if aid in core_m2f and b.category == "production":
                seed_solids = set(bldg_solid_prods.get(aid, ()))
            elif b.category == "storage" and b.output_inventory:
                seed_solids = {
                    inv.item_short_class
                    for inv in b.output_inventory
                    if inv.item_short_class and not inv.is_fluid
                }

            for ic in seed_solids:
                q: deque[tuple[str, int]] = deque([(aid, 0)])
                seen_n: set[str] = {aid}
                found_exit = False
                while q and not found_exit:
                    cur, depth = q.popleft()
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
                        if nb in seen_n:
                            continue
                        seen_n.add(nb)
                        if nb in core_m2f:
                            dst_fac = core_m2f[nb]
                            if dst_fac != fkey:
                                dst_ings = bldg_solid_ings.get(nb, set())
                                if not dst_ings or ic in dst_ings:
                                    leaving_by_factory[fkey].add(ic)
                                    found_exit = True
                                    break
                            continue
                        if nb in extracted.platforms_by_id:
                            plat = extracted.platforms_by_id[nb]
                            if plat.is_in_load_mode is True:
                                leaving_by_factory[fkey].add(ic)
                                found_exit = True
                                break
                            continue
                        nb_b = extracted.buildings_by_id.get(nb)
                        # Do NOT treat local AWESOME Sink disposal as a factory export
                        if nb_b is not None and nb_b.category in ("extractor", "sink"):
                            continue
                        q.append((nb, depth + 1))

            # 2b. Fluid exits from production buildings
            seed_fluids = bldg_fluid_prods.get(aid, set()) if aid in core_m2f else set()
            for fl in seed_fluids:
                qp: deque[tuple[str, int]] = deque([(aid, 0)])
                seen_np: set[str] = {aid}
                found_fexit = False
                while qp and not found_fexit:
                    cur, depth = qp.popleft()
                    if depth >= 60:
                        continue
                    for nb in pipe_adj.get(cur, ()):
                        if nb in seen_np:
                            continue
                        seen_np.add(nb)
                        if nb in core_m2f:
                            dst_fac = core_m2f[nb]
                            if dst_fac != fkey:
                                net_fl = (
                                    pipe_net_fluid_by_actor.get(cur)
                                    or pipe_net_fluid_by_actor.get(nb)
                                )
                                dst_fings = bldg_fluid_ings.get(nb, set())
                                if (not net_fl or net_fl == fl) and (
                                    not dst_fings or fl in dst_fings
                                ):
                                    leaving_by_factory[fkey].add(fl)
                                    found_fexit = True
                                    break
                            continue
                        if nb in extracted.platforms_by_id:
                            plat = extracted.platforms_by_id[nb]
                            if plat.is_in_load_mode is True:
                                net_fl = (
                                    pipe_net_fluid_by_actor.get(cur)
                                    or pipe_net_fluid_by_actor.get(nb)
                                )
                                if not net_fl or net_fl == fl:
                                    leaving_by_factory[fkey].add(fl)
                                    found_fexit = True
                                    break
                            continue
                        nb_b = extracted.buildings_by_id.get(nb)
                        if nb_b is not None and nb_b.category in ("extractor", "sink"):
                            continue
                        qp.append((nb, depth + 1))

    return dict(leaving_by_factory)


# ---------------------------------------------------------------------------
# Public Entry Point
# ---------------------------------------------------------------------------


def analyze_factories(
    world: SaveWorld,
    catalog: GameCatalog,
    overrides: dict[str, dict[str, Any]] | None = None,
    *,
    hide_legacy: bool = False,
    plan_only: bool = False,
    power_circuits: dict[str, Any] | None = None,
    belt_cut_threshold_m: float = 120.0,
    station_overrides: dict[str, dict[str, Any]] | None = None,
    plan: Any | None = None,
) -> FactoryAnalysisResult:
    """Cluster microfactories, trace belt/pipe items, and compute net flows & health."""
    overrides_map = overrides or {}
    station_overrides_map = _resolve_station_overrides(station_overrides)

    # 1. Extract domain entities once (including intermediate conduit connectors/passthroughs)
    domain = extract_factory_domain(world, include_inventories=True)
    buildings = domain.buildings
    belts = domain.belts
    lifts = domain.lifts
    pipes = domain.pipes
    pipe_networks = domain.pipe_networks
    connectors = domain.connectors
    fconns = domain.factory_connections
    pconns = domain.pipe_connections
    platforms = domain.platforms
    stations = domain.stations
    trains = domain.trains
    power_infos = domain.power_info
    resource_nodes = domain.resource_nodes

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
        connectors=connectors,
        connectors_by_id={c.actor_id: c for c in connectors},
        resource_nodes=resource_nodes,
    )

    # 2. Infer unpowered machines and resolve primary grid capacity
    unpowered_ids = _infer_unpowered_machines(
        world,
        buildings,
        extracted.power_info_by_id,
        extracted.power_info_by_outer,
        power_circuits,
        catalog=catalog,
    )
    primary_grid_capacity_mw = 0.0
    if isinstance(power_circuits, dict) and power_circuits.get("primary_grid_capacity_mw") is not None:
        primary_grid_capacity_mw = float(power_circuits["primary_grid_capacity_mw"] or 0.0)
    else:
        circ_cap: dict[int, float] = defaultdict(float)
        for c in extract_power_circuits(world):
            for comp in c.components:
                actor = comp.rsplit(".", 1)[0] if "." in comp else comp
                pinfo = extracted.power_info_by_outer.get(actor)
                if pinfo is not None:
                    circ_cap[c.circuit_id] += max(
                        pinfo.base_production, pinfo.dynamic_production_capacity
                    )
        if circ_cap:
            primary_grid_capacity_mw = max(circ_cap.values())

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

    # Map station identifier -> visiting train (id, name) pairs (deduplicated per train)
    station_visiting_trains: dict[str, list[str]] = defaultdict(list)
    station_visiting_train_objs: dict[str, list[StationVisitingTrain]] = defaultdict(list)
    for tr in trains:
        if tr.timetable:
            tid = short_class_name(tr.actor_id)
            seen_idents: set[str] = set()
            for stop in tr.timetable.stops:
                ident = stop.station_identifier_path
                if ident and ident not in seen_idents:
                    seen_idents.add(ident)
                    station_visiting_trains[ident].append(tr.name)
                    station_visiting_train_objs[ident].append(
                        StationVisitingTrain(train_id=tid, train_name=tr.name)
                    )

    # Build preliminary cluster actor membership lookup
    actor_to_cluster: dict[str, int] = {}
    for idx, members in enumerate(raw_clusters):
        for aid in members:
            actor_to_cluster[aid] = idx

    # 5. Physical platform-to-machine connectivity (Priority 2 data)
    cluster_phys_stations: dict[int, list[TrainStationData]] = defaultdict(list)
    station_phys_cluster_votes: dict[str, Counter[int]] = defaultdict(Counter)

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
            station_phys_cluster_votes[st.actor_id][cidx] += 1
            if st not in cluster_phys_stations[cidx]:
                cluster_phys_stations[cidx].append(st)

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

    # 6. Cleaner Factory Auto-Naming: prefer catalog primary output display name
    # (including co-primary pairs like "Rubber & Plastic"), falling back to clean
    # normalized station base name only when a cluster has no net outputs.
    def _cluster_net_output_info(members: set[str]) -> tuple[str, list[str]]:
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
                        ic = short_class_name(str(p.get("item_class", "")))
                        if ic:
                            prod_rates[ic] += float(p.get("per_min", 0.0)) * mult
                    for i in rec.get("ingredients", []):
                        ic = short_class_name(str(i.get("item_class", "")))
                        if ic:
                            cons_rates[ic] += float(i.get("per_min", 0.0)) * max(0.01, b.current_potential)
        if gen_count > prod_count and prod_count == 0:
            return "Power Plant", []

        net_outs = [
            (item, rate - cons_rates.get(item, 0.0))
            for item, rate in prod_rates.items()
            if rate - cons_rates.get(item, 0.0) > 0.01
        ]
        if net_outs:
            solids = [
                pair for pair in net_outs if not catalog.items.get(pair[0], {}).get("is_fluid")
            ]
            pool = solids if solids else net_outs

            def _item_pts(item_cls: str) -> int:
                return int(catalog.items.get(item_cls, {}).get("sink_points", 0) or 0)

            ranked = sorted(
                pool,
                key=lambda pair: (_item_pts(pair[0]), pair[1], pair[0]),
                reverse=True,
            )
            top1_item, top1_rate = ranked[0]
            top1_pts = _item_pts(top1_item)
            _, disp1, _, _, _, _ = _lookup_item_meta(catalog, top1_item)
            all_disps = [_lookup_item_meta(catalog, ic)[1] for ic, _ in ranked]

            if len(ranked) >= 2:
                # Pick runner-up by value (sink_points * rate) among remaining items
                runner_up = max(
                    ranked[1:],
                    key=lambda pair: (_item_pts(pair[0]) * pair[1], _item_pts(pair[0]), pair[1]),
                )
                top2_item, top2_rate = runner_up
                top2_pts = _item_pts(top2_item)
                is_coprimary = False
                if top1_pts > 0 and top2_pts > 0:
                    top1_val = top1_pts * top1_rate
                    top2_val = top2_pts * top2_rate
                    if (
                        top2_pts >= top1_pts * 0.5
                        and top2_val >= top1_val * 0.25
                        and top2_rate >= top1_rate * 0.25
                    ):
                        is_coprimary = True
                elif top1_pts == 0 and top2_pts == 0 and top2_rate >= top1_rate * 0.4:
                    is_coprimary = True

                if is_coprimary:
                    _, disp2, _, _, _, _ = _lookup_item_meta(catalog, top2_item)
                    if {disp1, disp2} == {"Plastic", "Rubber"}:
                        return "Rubber & Plastic", all_disps
                    return f"{disp1} & {disp2}", all_disps

            return disp1, all_disps

        if gen_count > 0:
            return "Power & Refining Complex", []
        return "", []

    def _base_auto_name_cluster(idx: int, members: set[str]) -> tuple[str, list[str]]:
        out_name, out_disps = _cluster_net_output_info(members)
        if out_name:
            return out_name, out_disps
        # Fallback to normalized clean station base name when cluster has no net outputs
        sts = cluster_phys_stations.get(idx, [])
        if sts:
            cx, cy, _ = cluster_centroids[idx]

            def _st_rank(s: TrainStationData) -> tuple[int, float]:
                nm = s.name.strip()
                low = nm.lower()
                is_noisy = 1 if ("/" in nm) else 0
                is_input = 1 if (nm.startswith("->") or "import" in low or "input" in low) else 0
                sx, sy, _ = unreal_cm_to_m(s.pos_cm)
                return (is_noisy * 4 + is_input, math.hypot(sx - cx, sy - cy))

            best_st = min(sts, key=_st_rank)
            cleaned = normalize_station_base_name(best_st.name)
            if cleaned and "/" not in cleaned:
                return cleaned, out_disps
        return "Microfactory", out_disps

    used_keys: set[str] = set()
    cluster_key: dict[int, str] = {}
    cluster_base_name: dict[int, str] = {}
    cluster_output_disps: dict[int, list[str]] = {}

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
        base_name, out_disps = _base_auto_name_cluster(idx, raw_clusters[idx])
        cluster_base_name[idx] = base_name
        cluster_output_disps[idx] = out_disps
        cx, cy, _ = cluster_centroids[idx]
        base_slug = _slugify(base_name, max_len=28)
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

    # 7. Apply SQLite factory overrides: merged_into_key & manual_actor_ids
    key_to_members: dict[str, set[str]] = {}
    key_to_base_name: dict[str, str] = {}
    key_to_output_disps: dict[str, list[str]] = {}
    key_to_phys_stations: dict[str, list[TrainStationData]] = {}
    station_phys_factory_votes: dict[str, Counter[str]] = defaultdict(Counter)

    for idx in ordered_indices:
        fkey = cluster_key[idx]
        key_to_members[fkey] = set(raw_clusters[idx])
        key_to_base_name[fkey] = cluster_base_name[idx]
        key_to_output_disps[fkey] = list(cluster_output_disps[idx])
        key_to_phys_stations[fkey] = list(cluster_phys_stations.get(idx, []))

    for st_actor_id, c_votes in station_phys_cluster_votes.items():
        for cidx, cnt in c_votes.items():
            station_phys_factory_votes[st_actor_id][cluster_key[cidx]] += cnt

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
            for st in key_to_phys_stations[fkey]:
                if st not in key_to_phys_stations[target]:
                    key_to_phys_stations[target].append(st)
            for disp in key_to_output_disps[fkey]:
                if disp not in key_to_output_disps[target]:
                    key_to_output_disps[target].append(disp)
            for st_aid, f_votes in station_phys_factory_votes.items():
                if fkey in f_votes:
                    f_votes[target] += f_votes.pop(fkey)
            merged_keys.add(fkey)

    for mk in merged_keys:
        key_to_members.pop(mk, None)
        key_to_phys_stations.pop(mk, None)
        key_to_base_name.pop(mk, None)
        key_to_output_disps.pop(mk, None)

    # Apply manual_actor_ids overrides
    for fkey, ov in overrides_map.items():
        manual_ids = ov.get("manual_actor_ids") or []
        if not manual_ids:
            continue
        if fkey not in key_to_members:
            key_to_members[fkey] = set()
            key_to_phys_stations[fkey] = []
            key_to_base_name[fkey] = ov.get("custom_name") or fkey
            key_to_output_disps[fkey] = []
        for aid in manual_ids:
            for other_key, other_members in key_to_members.items():
                if other_key != fkey:
                    other_members.discard(aid)
            key_to_members[fkey].add(aid)

    # Filter out any empty keys without production/generator core buildings
    valid_factory_keys: list[str] = []
    factory_centroids: dict[str, tuple[float, float, float]] = {}
    factory_core_counts: dict[str, int] = {}
    for fkey, members in key_to_members.items():
        core_bldgs = [
            extracted.buildings_by_id[aid]
            for aid in members
            if aid in extracted.buildings_by_id
            and extracted.buildings_by_id[aid].category in ("production", "generator")
        ]
        if not core_bldgs:
            continue
        valid_factory_keys.append(fkey)
        factory_core_counts[fkey] = len(core_bldgs)
        pts = [unreal_cm_to_m(b.pos_cm) for b in core_bldgs]
        factory_centroids[fkey] = (
            sum(p[0] for p in pts) / len(pts),
            sum(p[1] for p in pts) / len(pts),
            sum(p[2] for p in pts) / len(pts),
        )
    valid_factory_set = set(valid_factory_keys)

    # Build factory search metadata (base names, custom names, outputs) for station matching
    factory_match_names: dict[str, list[str]] = {}
    for fk in valid_factory_keys:
        ov = overrides_map.get(fk)
        names_list = [key_to_base_name.get(fk, "")]
        if ov and ov.get("custom_name"):
            names_list.append(str(ov["custom_name"]))
        factory_match_names[fk] = [n for n in names_list if n]

    # 8. Station-to-Factory Linking with strict 3-level priority:
    # (1) SQLite station_overrides (attach to factory_id, or explicit detach if factory_id is None)
    # (2) Physical platform-to-machine belt/pipe connectivity
    # (3) Normalized station base-name match + spatial proximity fallback (within 350m)
    station_to_factory: dict[str, str] = {}
    station_override_active_ids: set[str] = set()
    key_to_attached_stations: dict[str, list[TrainStationData]] = defaultdict(list)

    for st in stations:
        sid = short_class_name(st.actor_id)
        sx, sy, _ = unreal_cm_to_m(st.pos_cm)

        # Priority 1: SQLite station_overrides
        st_ov = (
            station_overrides_map.get(sid)
            or station_overrides_map.get(st.actor_id)
            or (station_overrides_map.get(st.identifier_path) if st.identifier_path else None)
        )
        if st_ov is not None:
            station_override_active_ids.add(sid)
            station_override_active_ids.add(st.actor_id)
            if st.identifier_path:
                station_override_active_ids.add(st.identifier_path)
            raw_target = st_ov.get("factory_id")
            if raw_target:
                resolved_target = _resolve_merge_target(str(raw_target))
                if resolved_target in valid_factory_set:
                    station_to_factory[st.actor_id] = resolved_target
                    station_to_factory[sid] = resolved_target
                    if st.identifier_path:
                        station_to_factory[st.identifier_path] = resolved_target
                    key_to_attached_stations[resolved_target].append(st)
            # If raw_target is None / empty -> explicitly detached (do NOT auto-assign)
            continue

        # Priority 2: Physical platform-to-machine belt/pipe connectivity
        phys_votes = {
            fk: cnt
            for fk, cnt in station_phys_factory_votes.get(st.actor_id, {}).items()
            if fk in valid_factory_set and cnt > 0
        }
        chosen_fk: str | None = None
        if phys_votes:
            def _phys_rank(fk: str) -> tuple[int, int, float, float]:
                votes = phys_votes[fk]
                m_score = _station_name_matches_factory(
                    st.name, factory_match_names[fk], key_to_output_disps.get(fk, [])
                )
                cx, cy, _ = factory_centroids[fk]
                dist = math.hypot(sx - cx, sy - cy)
                return (1 if m_score >= 1.5 else 0, votes, m_score, -dist)

            chosen_fk = max(phys_votes.keys(), key=_phys_rank)

        # Priority 3: Normalized station base-name match + spatial proximity fallback (<= 350m)
        if chosen_fk is None:
            name_candidates: list[tuple[int, float, float, str]] = []
            for fk in valid_factory_keys:
                m_score = _station_name_matches_factory(
                    st.name, factory_match_names[fk], key_to_output_disps.get(fk, [])
                )
                if m_score <= 0.0:
                    continue
                cx, cy, _ = factory_centroids[fk]
                dist = math.hypot(sx - cx, sy - cy)
                if dist <= 800.0:
                    within_350 = 1 if dist <= _STATION_SPATIAL_FALLBACK_M else 0
                    name_candidates.append((within_350, m_score, -dist, fk))
            if name_candidates:
                name_candidates.sort(reverse=True)
                chosen_fk = name_candidates[0][3]
            else:
                best_fk: str | None = None
                best_dist = _STATION_SPATIAL_FALLBACK_M
                for fk in valid_factory_keys:
                    cx, cy, _ = factory_centroids[fk]
                    d = math.hypot(sx - cx, sy - cy)
                    if d <= best_dist:
                        best_dist = d
                        best_fk = fk
                chosen_fk = best_fk

        if chosen_fk is not None:
            station_to_factory[st.actor_id] = chosen_fk
            station_to_factory[sid] = chosen_fk
            if st.identifier_path:
                station_to_factory[st.identifier_path] = chosen_fk
            key_to_attached_stations[chosen_fk].append(st)

    # Disambiguate duplicate auto-names cleanly using attached station area tags or #2, #3
    # Also retain clean uppercase 3+ letter acronyms (e.g. HMF, FMF, RCU, RIP) for 3+ word outputs
    # when an attached station uses that exact acronym as its base name.
    key_to_auto_name: dict[str, str] = {}
    base_name_groups: dict[str, list[str]] = defaultdict(list)
    for fkey in valid_factory_keys:
        base_name_groups[key_to_base_name.get(fkey, fkey)].append(fkey)

    def _station_exact_acronym(fk: str, base_name: str) -> str | None:
        words = base_name.split()
        if len(words) < 3 or "&" in base_name:
            return None
        initials = "".join(w[0].upper() for w in words if w and w[0].isalnum())
        if len(initials) < 3:
            return None
        for st in key_to_attached_stations.get(fk, ()):
            st_base = normalize_station_base_name(st.name).strip()
            if st_base.upper() == initials:
                return initials
        return None

    for base_name, group_keys in base_name_groups.items():
        if len(group_keys) == 1:
            fk = group_keys[0]
            acr = _station_exact_acronym(fk, base_name)
            key_to_auto_name[fk] = f"{base_name} ({acr})" if acr else base_name
            continue
        # Prefer active rail-connected factories first, then largest machine count, then centroid
        group_keys.sort(
            key=lambda fk: (
                0 if key_to_attached_stations.get(fk) else 1,
                -factory_core_counts.get(fk, 0),
                round(factory_centroids[fk][0] / 50.0),
                round(factory_centroids[fk][1] / 50.0),
                fk,
            )
        )
        taken_names: set[str] = set()
        next_num = 2
        for fk in group_keys:
            # Check for a clean human-readable area tag from this factory's attached stations
            cx, cy, _ = factory_centroids[fk]
            clean_tags: list[tuple[int, float, str]] = []
            for st in key_to_attached_stations.get(fk, ()):
                tag = _is_clean_area_tag(st.name, base_name)
                if tag is not None:
                    sx, sy, _ = unreal_cm_to_m(st.pos_cm)
                    is_exchange = 1 if "exchange" in tag.lower() else 0
                    clean_tags.append((is_exchange, math.hypot(sx - cx, sy - cy), tag))
            clean_tags.sort()
            chosen: str | None = None
            for _ex, _d, tag in clean_tags:
                cand = f"{base_name} ({tag})"
                if cand not in taken_names:
                    chosen = cand
                    break
            if chosen is None:
                if base_name not in taken_names:
                    chosen = base_name
                else:
                    while f"{base_name} #{next_num}" in taken_names:
                        next_num += 1
                    chosen = f"{base_name} #{next_num}"
                    next_num += 1
            taken_names.add(chosen)
            key_to_auto_name[fk] = chosen

    # 9. Compute structured station metadata (bay_strip, physical_direction,
    # direction_mismatch, concise_label, visiting_trains, FactoryTerminalStation)
    platform_traced_items: dict[str, tuple[str, str]] = {}
    station_terminals: dict[str, FactoryTerminalStation] = {}

    for st in stations:
        sid = short_class_name(st.actor_id)
        bay_strip: list[StationBayChip] = []
        for bay_idx, plat_actor_id in enumerate(st.platform_chain, start=1):
            plat = extracted.platforms_by_id.get(plat_actor_id)
            if plat is None:
                continue
            kind: Literal["freight", "fluid", "empty"] = (
                "fluid" if plat.platform_kind == "liquid" else plat.platform_kind
            )
            mode: Literal["load", "unload", "empty"] = (
                "empty"
                if (kind == "empty" or plat.is_in_load_mode is None)
                else ("load" if plat.is_in_load_mode else "unload")
            )
            item_cls, item_name = _trace_platform_item(
                plat,
                catalog,
                belt_item_map,
                directed_in,
                directed_out,
                pipe_net_fluid_by_actor,
                extracted.buildings_by_id,
            )
            if item_cls and item_name:
                platform_traced_items[plat.actor_id] = (item_cls, item_name)
            fill_pct = compute_platform_fill_pct(plat, catalog)
            bay_strip.append(
                StationBayChip(
                    bay_index=bay_idx,
                    kind=kind,
                    mode=mode,
                    item_class=item_cls,
                    item_name=item_name,
                    fill_pct=fill_pct,
                    is_reversed=bool(plat.is_orientation_reversed),
                )
            )

        phys_dir = compute_physical_direction(bay_strip)
        dir_mismatch = compute_direction_mismatch(st.name, phys_dir)
        concise = build_concise_station_label(bay_strip, phys_dir)
        visiting = list(station_visiting_train_objs.get(st.identifier_path, []))
        ov_active = sid in station_override_active_ids

        st_x_m, st_y_m, _ = unreal_cm_to_m(st.pos_cm)
        station_terminals[sid] = FactoryTerminalStation(
            station_id=sid,
            raw_name=st.name,
            concise_label=concise,
            physical_direction=phys_dir,
            direction_mismatch=dir_mismatch,
            station_override_active=ov_active,
            region_label=classify_region_label(st_x_m, st_y_m),
            bay_strip=bay_strip,
            visiting_trains=visiting,
        )

    # 9b. Post-clustering extractor discovery (keeps 2D clustering cuts 100% intact)
    factory_extractors = _discover_factory_extractors(
        world,
        extracted,
        catalog,
        valid_factory_keys,
        key_to_members,
        factory_centroids,
        belt_item_map,
        directed_out,
        pipe_net_fluid_by_actor,
        unpowered_ids,
    )

    # 9c. True leaving outputs per factory (Train LOAD exits + cross-factory belt/lift/pipe exits)
    factory_leaving_items = _compute_factory_leaving_items(
        extracted,
        catalog,
        valid_factory_keys,
        key_to_members,
        station_to_factory,
        belt_item_map,
        directed_out,
        directed_in,
        pipe_net_fluid_by_actor,
    )

    # 10. Build FactoryDetail, net boundary flows, polygons, and reverse lookup maps
    all_factory_details: list[FactoryDetail] = []
    machine_to_factory: dict[str, str] = {}
    net_item_flows: dict[str, dict[str, dict[str, float]]] = {}
    factory_members_out: dict[str, set[str]] = {}
    factory_stations_out: dict[str, list[str]] = {}
    factory_polygons_m: dict[str, list[Vec2M]] = {}

    for fkey in valid_factory_keys:
        for aid in key_to_members[fkey]:
            machine_to_factory[aid] = fkey

    for fkey in valid_factory_keys:
        members = key_to_members[fkey]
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
                primary_grid_capacity_mw=primary_grid_capacity_mw,
            )
            for b in core_bldgs
        ]
        machines.sort(key=lambda m: (m.building_name, m.recipe_name or "", m.actor_id))
        machine_by_id = {m.actor_id: m for m in machines}

        # Compute centroid & 2D map footprint polygon
        cx = round(sum(m.pos_m.x for m in machines) / len(machines), 2)
        cy = round(sum(m.pos_m.y for m in machines) / len(machines), 2)
        cz = round(sum(m.pos_m.z for m in machines) / len(machines), 2)
        map_pts = [unreal_to_map_2d(b.pos_cm) for b in core_bldgs]
        factory_polygons_m[fkey] = _convex_hull_2d(map_pts, pad_m=14.0)

        # Compute total power (health rollup runs after leaving outputs are resolved)
        total_power_mw = round(sum(m.power_mw for m in machines), 2)

        # Compute net boundary inputs & outputs (cancelling intra-factory transfers!)
        prod_max: dict[str, float] = defaultdict(float)
        prod_live: dict[str, float] = defaultdict(float)
        cons_max: dict[str, float] = defaultdict(float)
        cons_live: dict[str, float] = defaultdict(float)

        for b in core_bldgs:
            md = machine_by_id[b.actor_id]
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
                # Account for generator fuel and supplemental water consumption
                from app.analysis.power import (
                    GENERATOR_SUPPLEMENTAL_WATER_M3_MIN,
                    _compute_generator_rated_mw,
                    _estimate_generator_fuel_demand_per_min,
                )

                clock_ratio = max(0.0, float(b.current_potential))
                rated_mw = _compute_generator_rated_mw(b, catalog)
                if rated_mw <= 0.0:
                    pinfo = extracted.power_info_by_outer.get(b.actor_id)
                    if pinfo is not None:
                        rated_mw = max(pinfo.base_production, pinfo.dynamic_production_capacity)
                is_active_gen = b.is_producing or md.health_status == "healthy"
                eff_ratio = (
                    (md.efficiency_5m / 100.0)
                    if md.efficiency_5m > 0.0
                    else (1.0 if is_active_gen else 0.0)
                )

                fuel_short = short_class_name(b.current_fuel_class) if b.current_fuel_class else ""
                if not fuel_short:
                    for inv in b.input_inventory:
                        if inv.item_short_class and inv.item_short_class != "Desc_Water_C":
                            fuel_short = inv.item_short_class
                            break
                if fuel_short and rated_mw > 0.0:
                    rate_per_min = _estimate_generator_fuel_demand_per_min(
                        b, catalog, fuel_short, rated_mw
                    )
                    if rate_per_min > 0.0:
                        cons_max[fuel_short] += rate_per_min
                        if is_active_gen:
                            cons_live[fuel_short] += rate_per_min * eff_ratio

                water_base = GENERATOR_SUPPLEMENTAL_WATER_M3_MIN.get(b.short_class, 0.0)
                if water_base > 0.0 and clock_ratio > 0.0:
                    water_max = water_base * clock_ratio
                    cons_max["Desc_Water_C"] += water_max
                    if is_active_gen:
                        cons_live["Desc_Water_C"] += water_max * eff_ratio

        # Credit local extractors inside the factory so local ore/water cancels internal consumption
        ext_detail_by_id = {e.actor_id: e for e in factory_extractors.get(fkey, [])}
        for ext in local_extractors:
            if ext.is_production_paused:
                continue
            ext_det = ext_detail_by_id.get(ext.actor_id)
            ext_item = (
                (ext_det.resource_class if ext_det and ext_det.resource_class else None)
                or _infer_extractor_item(ext, pipe_net_fluid_by_actor)
            )
            if not ext_item:
                continue
            if ext_det is not None and ext_det.rate_per_min > 0.0:
                rmax = float(ext_det.rate_per_min)
                eff_ratio = float(ext_det.live_efficiency) / 100.0
            else:
                base_rate, is_fl = _extractor_base_rate(ext.short_class, catalog)
                if base_rate <= 0.0:
                    raw_base = float(
                        catalog.buildings.get(ext.short_class, {}).get("base_rate_per_min", 120.0)
                        or 120.0
                    )
                    base_rate = (
                        raw_base / 1000.0
                        if (is_fl or catalog.is_fluid(ext_item) or raw_base > 1000.0)
                        else raw_base
                    )
                purity_mult = (
                    PURITY_MULTIPLIERS.get(ext_det.purity, 1.0)
                    if ext_det is not None
                    else 1.0
                )
                rate_cap = 600.0 if (is_fl or catalog.is_fluid(ext_item)) else 1200.0
                rmax = min(
                    rate_cap,
                    base_rate * purity_mult * max(0.0, float(ext.current_potential)),
                )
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

        # Compute internally consumed items (all recipe ingredients & generator fuels in this factory)
        internally_consumed_items: set[str] = set(cons_max.keys())
        for b in core_bldgs:
            if b.category == "production" and b.recipe_class:
                rec = _lookup_recipe(catalog, b.recipe_class)
                if rec:
                    for ing in rec.get("ingredients", []):
                        ic = short_class_name(str(ing.get("item_class", "")))
                        if ic:
                            internally_consumed_items.add(ic)
            elif b.category == "generator" and b.current_fuel_class:
                fuel_short = short_class_name(b.current_fuel_class)
                if fuel_short:
                    internally_consumed_items.add(fuel_short)
                bldg_meta = catalog.buildings.get(b.short_class) or {}
                for f_entry in bldg_meta.get("fuels") or []:
                    if short_class_name(str(f_entry.get("fuel_class", ""))) == fuel_short:
                        supp = short_class_name(str(f_entry.get("supplemental_class", "")))
                        if supp:
                            internally_consumed_items.add(supp)
                        break

        leaving_items = factory_leaving_items.get(fkey, set())

        all_items = set(prod_max.keys()) | set(cons_max.keys())
        raw_outputs: list[ItemRate] = []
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
                raw_outputs.append(
                    ItemRate(
                        item_class=short,
                        display_name=display,
                        rate_per_min=net_live,
                        max_rate_per_min=net_max,
                        unit=rate_unit,
                        color=color,
                        inferred=(short not in boundary_out_items and short not in leaving_items),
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

        # Keep items that physically leave the factory OR are true terminal products
        # (not consumed by any machine inside this factory); fallback to raw_outputs if empty.
        filtered_outputs = [
            r
            for r in raw_outputs
            if (r.item_class in leaving_items)
            or (r.item_class not in internally_consumed_items)
        ]
        outputs = filtered_outputs if filtered_outputs else raw_outputs
        for r in outputs:
            net_out_map[r.item_class] = r.rate_per_min
            max_out_map[r.item_class] = (
                r.max_rate_per_min if r.max_rate_per_min is not None else r.rate_per_min
            )

        outputs.sort(key=lambda r: -(r.max_rate_per_min or r.rate_per_min))
        inputs.sort(key=lambda r: -(r.max_rate_per_min or r.rate_per_min))
        net_item_flows[fkey] = {
            "inputs": net_in_map,
            "outputs": net_out_map,
            "max_inputs": max_in_map,
            "max_outputs": max_out_map,
        }

        leaving_output_items = {short_class_name(r.item_class) for r in outputs}
        harmless_internal_bp_ids = find_harmless_internal_bp_machine_ids(
            machines,
            leaving_output_items,
            catalog,
            internally_consumed_items=internally_consumed_items,
        )
        terminal_machine_ids = find_terminal_machine_ids(
            machines,
            leaving_output_items,
            catalog,
            buildings_by_id=extracted.buildings_by_id,
        )
        causal_internal_ids = find_causal_internal_machine_ids(
            machines,
            terminal_machine_ids,
            catalog,
            harmless_internal_bp_ids=harmless_internal_bp_ids,
            buildings_by_id=extracted.buildings_by_id,
        )
        health_status, inferred_flags, avg_eff, active_machines = _rollup_factory_health(
            machines,
            harmless_internal_bp_ids=harmless_internal_bp_ids,
            terminal_machine_ids=terminal_machine_ids,
            causal_internal_machine_ids=causal_internal_ids,
        )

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

        # Factory-scoped alerts (internal machines only trigger warnings when
        # top-level terminal efficiency is dropping < 97.5% AND they are on the
        # causal upstream shortage chain for an underperforming terminal output)
        alerts: list[FactoryAlertRef] = []
        if terminal_machine_ids:
            allowed_alert_ids = (
                terminal_machine_ids
                if avg_eff >= 97.5
                else (terminal_machine_ids | causal_internal_ids)
            )
            alert_machines = [m for m in machines if m.actor_id in allowed_alert_ids]
        else:
            alert_machines = machines
        by_status: dict[str, list[MachineDetail]] = defaultdict(list)
        for m in alert_machines:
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
        if by_status["starving"] and avg_eff < 97.5:
            alerts.append(
                FactoryAlertRef(
                    fingerprint=f"fac:{fkey}:starving",
                    severity="warning",
                    code="MACHINE_STARVING",
                    title=f"{len(by_status['starving'])} machine(s) starving for inputs",
                    inferred=False,
                )
            )
        real_bp_machines = [
            m for m in by_status["back_pressured"] if m.actor_id not in harmless_internal_bp_ids
        ]
        if real_bp_machines:
            alerts.append(
                FactoryAlertRef(
                    fingerprint=f"fac:{fkey}:back_pressured",
                    severity="warning",
                    code="MACHINE_BACK_PRESSURED",
                    title=f"{len(real_bp_machines)} machine(s) output back-pressured (>=90%)",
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

        # Serving & attached stations + Legacy auto-suggestion
        dir_order = {"export": 0, "mixed": 1, "import": 2, "empty": 3}
        attached_st_objs = sorted(
            key_to_attached_stations.get(fkey, []),
            key=lambda s: (
                dir_order.get(
                    station_terminals[short_class_name(s.actor_id)].physical_direction, 3
                ),
                s.name.lower(),
                s.actor_id,
            ),
        )
        serving_station_ids = [s.actor_id for s in attached_st_objs]
        attached_station_ids = [short_class_name(s.actor_id) for s in attached_st_objs]
        attached_terminals = [station_terminals[sid] for sid in attached_station_ids]
        factory_stations_out[fkey] = serving_station_ids
        factory_members_out[fkey] = set(members)

        # Use physically connected OR attached stations for legacy detection
        legacy_check_sts = attached_st_objs or key_to_phys_stations.get(fkey, [])
        auto_is_legacy = False
        gen_count = sum(1 for b in core_bldgs if b.category == "generator")
        is_power_plant = gen_count > (len(core_bldgs) * 0.5)

        if legacy_check_sts:
            if any(
                "legacy" in s.name.lower() or "obsolete" in s.name.lower()
                for s in legacy_check_sts
            ):
                auto_is_legacy = True
            else:
                visiting_trains = [
                    tname
                    for s in legacy_check_sts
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
            in_plan=(not is_legacy) and bool(linked_plan_id),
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
            station_count=len(attached_station_ids),
            attached_station_ids=attached_station_ids,
            region_label=classify_region_label(cx, cy),
            notes=notes,
            merged_into_key=merged_into,
            machines=machines,
            recipe_summary=recipe_summary,
            alerts=alerts,
            attached_stations=attached_terminals,
            extractors=factory_extractors.get(fkey, []),
        )
        all_factory_details.append(detail)

    all_factory_details.sort(key=lambda f: (-f.machine_count, f.name.lower(), f.factory_id))

    # Populate `in_plan`: not legacy AND (manual linked_plan_id OR plan_compare auto-match)
    active_plan = _resolve_active_plan(plan)
    plan_matched_ids: set[str] = set()
    if active_plan is not None:
        try:
            from app.analysis.plan_compare import _compare_factories

            class _FacStub:
                def __init__(self, items: list[FactoryDetail]) -> None:
                    self.summaries = items
                    self.factories = items

            comparisons, _stats = _compare_factories(
                active_plan, _FacStub(all_factory_details), overrides_map
            )
            for pf in comparisons:
                if pf.matched_factory_id:
                    plan_matched_ids.add(pf.matched_factory_id)
        except Exception:
            plan_matched_ids = set()

    in_plan_factory_ids: set[str] = set()
    for idx, fac in enumerate(all_factory_details):
        is_in_plan = (not fac.is_legacy) and (
            bool(fac.linked_plan_id) or (fac.factory_id in plan_matched_ids)
        )
        if is_in_plan:
            in_plan_factory_ids.add(fac.factory_id)
        if fac.in_plan != is_in_plan:
            all_factory_details[idx] = fac.model_copy(update={"in_plan": is_in_plan})

    if plan_only:
        visible_details = [f for f in all_factory_details if f.in_plan]
    elif hide_legacy:
        visible_details = [f for f in all_factory_details if not f.is_legacy]
    else:
        visible_details = list(all_factory_details)

    summaries = [
        FactorySummary(
            factory_id=f.factory_id,
            name=f.name,
            custom_name=f.custom_name,
            is_legacy=f.is_legacy,
            linked_plan_id=f.linked_plan_id,
            in_plan=f.in_plan,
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
            station_count=f.station_count,
            attached_station_ids=f.attached_station_ids,
            region_label=f.region_label,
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
        station_override_active_ids=station_override_active_ids,
        station_terminals=station_terminals,
        platform_traced_items=platform_traced_items,
        factory_extractors=factory_extractors,
        in_plan_factory_ids=in_plan_factory_ids,
    )


__all__ = [
    "ExtractedWorldCache",
    "FactoryAnalysisResult",
    "PlanScope",
    "analyze_factories",
    "build_concise_station_label",
    "compute_direction_mismatch",
    "compute_physical_direction",
    "compute_plan_scope",
    "compute_platform_fill_pct",
    "find_causal_internal_machine_ids",
    "find_harmless_internal_bp_machine_ids",
    "find_terminal_machine_ids",
    "normalize_station_base_name",
]
