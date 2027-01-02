"""3D factory layout synthesis (floors, InstancedMesh instances, Hermite splines, lifts,
multi-hop conduit bridging, fittings, boundary caps, station overlays, recipe banks,
and per-machine port I/O) and 2D logical recipe-stage DAG builder.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any, Literal

from app.analysis.factories import (
    ExtractedWorldCache,
    FactoryAnalysisResult,
    _compute_efficiency_5m,
    _lookup_building_name,
    _lookup_item_meta,
    _lookup_recipe,
    _port_role,
    _rollup_factory_health,
    _slugify,
    build_concise_station_label,
    compute_direction_mismatch,
    compute_physical_direction,
    compute_platform_fill_pct,
)
from app.analysis.power import (
    GENERATOR_SUPPLEMENTAL_WATER_M3_MIN,
    _compute_generator_rated_mw,
    _estimate_generator_fuel_demand_per_min,
)
from app.analysis.resources import (
    PURITY_MULTIPLIERS,
    _extractor_base_rate,
    _lookup_node_entry,
    _normalize_purity,
    load_resource_node_lookup,
)
from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    ConduitConnectorData,
    FactoryBuildingData,
    TrainPlatformData,
    TrainStationData,
    extract_factory_domain,
    local_to_world_three,
    quat_rotate_vec,
    short_class_name,
    unreal_cm_to_m,
    unreal_to_three_pos,
    unreal_to_three_quat,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    BoundaryCap3D,
    BoundaryCapItem,
    Bounds3D,
    BuildingInstance3D,
    FactoryDetail,
    FactoryExtractorDetail,
    FactoryFlow2D,
    FactoryHealthStatus,
    FactoryLayout3D,
    FloorLevel3D,
    Flow2DEdge,
    Flow2DNode,
    HealthStatus,
    ItemColorLegend,
    LiftFlow3D,
    MachineDetail,
    MachineHealthStatus,
    MachinePortIO3D,
    RecipeBank3D,
    SplineControlPoint3D,
    SplineFlow3D,
    SplitterSortRule3D,
    StationBay3D,
    StationOverlay3D,
    StationVisitingTrain3D,
    Vec3M,
)

FactoryLayout3DResponse = FactoryLayout3D
FactoryFlow2DResponse = FactoryFlow2D

DEFAULT_BUILDING_SPECS_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "building_specs_3d.json"
)

_BELT_TIER_RATE_FALLBACK: dict[int, float] = {
    1: 60.0,
    2: 120.0,
    3: 270.0,
    4: 480.0,
    5: 780.0,
    6: 1200.0,
}

_PIPE_TIER_RATE_FALLBACK: dict[int, float] = {
    1: 300.0,
    2: 600.0,
}

_CATEGORY_MAP_FOR_SPECS: dict[str, str] = {
    "production": "manufacturer",
    "extractor": "extractor",
    "generator": "generator",
    "sink": "sink",
    "splitter": "splitter_merger",
    "merger": "splitter_merger",
    "storage": "storage",
    "fluid_buffer": "storage",
    "pipe_junction": "pipe",
    "pipe_pump_valve": "pipe",
    "passthrough_hole": "pipe",
}

_CONNECTOR_DEFAULT_SIZE: dict[str, tuple[float, float, float]] = {
    "pipe_junction": (2.0, 2.0, 2.0),
    "pipe_pump_valve": (2.0, 2.2, 2.5),
    "passthrough_hole": (2.5, 1.0, 2.5),
}

_DEFAULT_UNTRACED_COLOR = "#64748b"
_NEARBY_EXTRACTOR_RADIUS_M = 250.0
_BBOX_MARGIN_M = 60.0

_SPLITTER_SPECIAL_SHORT: frozenset[str] = frozenset(
    {
        "Desc_Wildcard_C",
        "FGWildCardDescriptor",
        "Desc_AnyUndefined_C",
        "FGAnyUndefinedDescriptor",
        "Desc_Overflow_C",
        "FGOverflowDescriptor",
        "Desc_None_C",
        "FGNoneDescriptor",
    }
)

_SMART_SPLITTER_CLASSES: frozenset[str] = frozenset(
    {
        "Build_ConveyorAttachmentSplitterSmart_C",
        "Build_ConveyorAttachmentSplitterProgrammable_C",
    }
)

# Verified against Satisfactory UE local splitter port coordinates on latest.sav:
# Input1 = (-100, 0, 0), Output1 = (+100, 0, 0) Center,
# Output2 = (0, +100, 0) Right (Unreal +Y), Output3 = (0, -100, 0) Left (Unreal -Y).
_SPLITTER_OUTPUT_DIR: dict[int, Literal["Left", "Center", "Right"]] = {
    0: "Center",
    1: "Right",
    2: "Left",
}

_SPLITTER_DIR_ORDER: dict[str, int] = {
    "Left": 0,
    "Center": 1,
    "Right": 2,
}

_SPLITTER_SPECIAL_META: dict[str, tuple[str, str]] = {
    "Desc_Overflow_C": ("Overflow", "#f59e0b"),
    "FGOverflowDescriptor": ("Overflow", "#f59e0b"),
    "Desc_Wildcard_C": ("Any", "#94a3b8"),
    "FGWildCardDescriptor": ("Any", "#94a3b8"),
    "Desc_AnyUndefined_C": ("Any Undefined", "#a78bfa"),
    "FGAnyUndefinedDescriptor": ("Any Undefined", "#a78bfa"),
    "Desc_None_C": ("None", "#475569"),
    "FGNoneDescriptor": ("None", "#475569"),
}


def _build_splitter_sort_rules(
    b: FactoryBuildingData,
    catalog: GameCatalog,
) -> tuple[bool, list[SplitterSortRule3D]]:
    """Build human-readable SplitterSortRule3D entries for smart/programmable splitters."""
    is_smart = b.short_class in _SMART_SPLITTER_CLASSES
    if not is_smart:
        return False, []
    rules_out: list[SplitterSortRule3D] = []
    for rule in b.sort_rules:
        raw_short = short_class_name(rule.item_class)
        if not raw_short:
            continue
        direction: Literal["Left", "Center", "Right"] = _SPLITTER_OUTPUT_DIR.get(
            rule.output_index, "Center"
        )
        if raw_short in _SPLITTER_SPECIAL_META:
            disp_name, color = _SPLITTER_SPECIAL_META[raw_short]
            rules_out.append(
                SplitterSortRule3D(
                    output_index=rule.output_index,
                    direction=direction,
                    item_class=raw_short,
                    item_name=disp_name,
                    color=color,
                    is_special=True,
                )
            )
        else:
            item_short, disp_name, _ru, _iu, color, _stack = _lookup_item_meta(
                catalog, raw_short
            )
            rules_out.append(
                SplitterSortRule3D(
                    output_index=rule.output_index,
                    direction=direction,
                    item_class=item_short,
                    item_name=disp_name,
                    color=color,
                    is_special=False,
                )
            )
    rules_out.sort(
        key=lambda r: (_SPLITTER_DIR_ORDER.get(r.direction, 1), r.is_special, r.item_name)
    )
    return True, rules_out


def load_building_specs_3d(path: Path | None = None) -> dict[str, Any]:
    """Load building_specs_3d.json from disk."""
    target = path or DEFAULT_BUILDING_SPECS_PATH
    if not target.is_file():
        return {"category_defaults": {}, "buildings": {}}
    return json.loads(target.read_text(encoding="utf-8"))


def _ensure_extracted(world: SaveWorld, analysis: FactoryAnalysisResult) -> ExtractedWorldCache:
    if analysis.extracted is not None:
        return analysis.extracted
    domain = extract_factory_domain(world, include_inventories=True)
    cache = ExtractedWorldCache(
        buildings=domain.buildings,
        buildings_by_id={b.actor_id: b for b in domain.buildings},
        belts=domain.belts,
        belts_by_id={b.actor_id: b for b in domain.belts},
        lifts=domain.lifts,
        lifts_by_id={l.actor_id: l for l in domain.lifts},
        pipes=domain.pipes,
        pipes_by_id={p.actor_id: p for p in domain.pipes},
        pipe_networks=domain.pipe_networks,
        factory_connections=domain.factory_connections,
        pipe_connections=domain.pipe_connections,
        platforms=domain.platforms,
        platforms_by_id={p.actor_id: p for p in domain.platforms},
        stations=domain.stations,
        stations_by_id={s.actor_id: s for s in domain.stations},
        trains=domain.trains,
        power_info_by_id={pi.component_id: pi for pi in domain.power_info},
        power_info_by_outer={pi.outer_path: pi for pi in domain.power_info if pi.outer_path},
        connectors=domain.connectors,
        connectors_by_id={c.actor_id: c for c in domain.connectors},
        resource_nodes=domain.resource_nodes,
    )
    analysis.extracted = cache
    return cache


def _resolve_building_3d_spec(
    building_specs: dict[str, Any],
    short_class: str,
    fallback_category: str,
) -> tuple[str, tuple[float, float, float]]:
    """Return (spec_category, (width_m, height_m, length_m)) in Three.js Y-up axes."""
    bldgs_map = building_specs.get("buildings", {})
    cat_defaults = building_specs.get("category_defaults", {})
    spec = bldgs_map.get(short_class)
    if isinstance(spec, dict):
        cat = str(spec.get("category") or fallback_category)
        w = float(spec.get("width_m", 6.0))
        h = float(spec.get("height_m", 6.0))
        l = float(spec.get("length_m", 6.0))
        return cat, (round(w, 2), round(h, 2), round(l, 2))

    if fallback_category in _CONNECTOR_DEFAULT_SIZE:
        return fallback_category, _CONNECTOR_DEFAULT_SIZE[fallback_category]

    mapped_cat = _CATEGORY_MAP_FOR_SPECS.get(fallback_category, fallback_category)
    cat_spec = cat_defaults.get(mapped_cat)
    if isinstance(cat_spec, dict):
        w = float(cat_spec.get("width_m", 6.0))
        h = float(cat_spec.get("height_m", 6.0))
        l = float(cat_spec.get("length_m", 6.0))
        return mapped_cat, (round(w, 2), round(h, 2), round(l, 2))

    return mapped_cat, (6.0, 6.0, 6.0)


def _belt_max_rate(catalog: GameCatalog, short_class: str, tier: int) -> float:
    try:
        return float(catalog.get_belt_max_rate(short_class))
    except Exception:
        return _BELT_TIER_RATE_FALLBACK.get(tier, 60.0)


def _pipe_max_rate(catalog: GameCatalog, short_class: str, tier: int) -> float:
    try:
        return float(catalog.get_pipe_max_rate(short_class))
    except Exception:
        return _PIPE_TIER_RATE_FALLBACK.get(tier, 300.0)


def _synthesize_floors(
    machine_z_m: list[float],
    *,
    gap_threshold_m: float = 3.5,
) -> tuple[list[tuple[float, int]], float]:
    """Cluster machine Unreal Z heights (meters) into discrete floor slabs."""
    if not machine_z_m:
        return [(0.0, 0)], 0.0

    sorted_z = sorted(machine_z_m)
    clusters: list[list[float]] = [[sorted_z[0]]]
    for z in sorted_z[1:]:
        if z - clusters[-1][-1] > gap_threshold_m:
            clusters.append([z])
        else:
            clusters[-1].append(z)

    floors_world: list[tuple[float, int]] = []
    for cl in clusters:
        mid = cl[len(cl) // 2]
        snapped = round(mid * 2.0) / 2.0
        floors_world.append((snapped, len(cl)))

    base_z_m = floors_world[0][0]
    return floors_world, base_z_m


def _nearest_floor_index(world_z_m: float, floors_world: list[tuple[float, int]]) -> int:
    best_idx = 0
    best_diff = abs(world_z_m - floors_world[0][0])
    for idx, (fz, _cnt) in enumerate(floors_world[1:], start=1):
        diff = abs(world_z_m - fz)
        if diff < best_diff:
            best_diff = diff
            best_idx = idx
    return best_idx


def _round3(vec: tuple[float, float, float]) -> tuple[float, float, float]:
    return (round(vec[0], 3), round(vec[1], 3), round(vec[2], 3))


def _round4(quat: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    return (round(quat[0], 5), round(quat[1], 5), round(quat[2], 5), round(quat[3], 5))


def _normalize3(vec: tuple[float, float, float]) -> list[float]:
    mag = math.sqrt(vec[0] * vec[0] + vec[1] * vec[1] + vec[2] * vec[2])
    if mag < 1e-6:
        return [1.0, 0.0, 0.0]
    return [round(vec[0] / mag, 4), round(vec[1] / mag, 4), round(vec[2] / mag, 4)]


def _coerce_machine_health(status: HealthStatus) -> MachineHealthStatus:
    valid: set[str] = {
        "healthy",
        "starving",
        "back_pressured",
        "degraded",
        "standby",
        "no_recipe",
        "unpowered",
    }
    if status in valid:
        return status  # type: ignore[return-value]
    if status == "idle":
        return "standby"
    return "degraded"


def _build_machine_port_io(
    b: FactoryBuildingData,
    md: MachineDetail | None,
    catalog: GameCatalog,
    power_info_by_outer: dict[str, Any] | None = None,
) -> tuple[str | None, str | None, list[MachinePortIO3D], list[MachinePortIO3D]]:
    """Compute output item/color and per-port I/O details for a production or generator building."""
    inputs_io: list[MachinePortIO3D] = []
    outputs_io: list[MachinePortIO3D] = []
    output_item_class: str | None = None
    output_item_color: str | None = None

    if b.category == "production" and md is not None and b.recipe_class:
        rec = _lookup_recipe(catalog, b.recipe_class)
        if rec:
            in_inv_by_cls = {e.item_class: e for e in md.input_inventory}
            out_inv_by_cls = {e.item_class: e for e in md.output_inventory}
            clock_ratio = max(0.0, md.clock_pct / 100.0)
            boost = max(1.0, md.production_boost_pct / 100.0)
            eff_ratio = max(0.0, md.efficiency_5m / 100.0)

            for ing in rec.get("ingredients", []):
                raw_ic = str(ing.get("item_class", ""))
                if not raw_ic:
                    continue
                short, display, _ru, _iu, color, _stack = _lookup_item_meta(catalog, raw_ic)
                is_fluid = (ing.get("unit") == "m3") or bool(
                    catalog.items.get(short, {}).get("is_fluid")
                )
                max_rate = round(float(ing.get("per_min", 0.0)) * clock_ratio, 2)
                live_rate = 0.0 if md.is_paused else round(max_rate * eff_ratio, 2)
                inv_entry = in_inv_by_cls.get(short)
                qty = inv_entry.quantity if inv_entry is not None else 0.0
                fill_pct = (
                    float(inv_entry.fill_pct)
                    if (inv_entry is not None and inv_entry.fill_pct is not None)
                    else 0.0
                )
                needed_batch = float(ing.get("amount", 0.0))
                io_status: Literal["ok", "starving", "full"] = "ok"
                if not md.is_paused and needed_batch > 0.0:
                    if qty + 1e-6 < needed_batch or (
                        md.health_status == "starving" and fill_pct < 5.0
                    ):
                        io_status = "starving"
                inputs_io.append(
                    MachinePortIO3D(
                        item_class=short,
                        item_name=display,
                        item_color=color,
                        live_per_min=live_rate,
                        max_per_min=max_rate,
                        fill_pct=round(fill_pct, 1),
                        is_fluid=is_fluid,
                        status=io_status,
                    )
                )

            for prod in rec.get("products", []):
                raw_ic = str(prod.get("item_class", ""))
                if not raw_ic:
                    continue
                short, display, _ru, _iu, color, _stack = _lookup_item_meta(catalog, raw_ic)
                is_fluid = (prod.get("unit") == "m3") or bool(
                    catalog.items.get(short, {}).get("is_fluid")
                )
                max_rate = round(float(prod.get("per_min", 0.0)) * clock_ratio * boost, 2)
                live_rate = 0.0 if md.is_paused else round(max_rate * eff_ratio, 2)
                inv_entry = out_inv_by_cls.get(short)
                fill_pct = (
                    float(inv_entry.fill_pct)
                    if (inv_entry is not None and inv_entry.fill_pct is not None)
                    else 0.0
                )
                io_status = "full" if fill_pct >= 90.0 else "ok"
                outputs_io.append(
                    MachinePortIO3D(
                        item_class=short,
                        item_name=display,
                        item_color=color,
                        live_per_min=live_rate,
                        max_per_min=max_rate,
                        fill_pct=round(fill_pct, 1),
                        is_fluid=is_fluid,
                        status=io_status,
                    )
                )

            if outputs_io:
                # Prefer solid primary output, else first output
                primary = next((o for o in outputs_io if not o.is_fluid), outputs_io[0])
                output_item_class = primary.item_class
                output_item_color = primary.item_color
    elif b.category == "generator" and md is not None:
        clock_ratio = max(0.0, md.clock_pct / 100.0)
        rated_mw = _compute_generator_rated_mw(b, catalog)
        if rated_mw <= 0.0 and power_info_by_outer is not None:
            pinfo = power_info_by_outer.get(b.actor_id)
            if pinfo is not None:
                rated_mw = max(
                    float(getattr(pinfo, "base_production", 0.0) or 0.0),
                    float(getattr(pinfo, "dynamic_production_capacity", 0.0) or 0.0),
                )
        is_active_gen = (not md.is_paused) and (b.is_producing or md.health_status == "healthy")
        eff_ratio = (
            (md.efficiency_5m / 100.0)
            if md.efficiency_5m > 0.0
            else (1.0 if is_active_gen else 0.0)
        )
        io_status: Literal["ok", "starving", "full"] = (
            "starving" if md.health_status == "starving" else "ok"
        )

        fuel_raw = b.current_fuel_class
        if not fuel_raw:
            for inv in b.input_inventory:
                if inv.item_short_class and inv.item_short_class != "Desc_Water_C":
                    fuel_raw = inv.item_short_class
                    break
        if fuel_raw:
            fuel_short, fuel_name, _ru, _iu, color, _stack = _lookup_item_meta(
                catalog, fuel_raw
            )
            fuel_meta = catalog.items.get(fuel_short, {})
            is_fluid = bool(fuel_meta.get("is_fluid"))
            max_rate = (
                round(_estimate_generator_fuel_demand_per_min(b, catalog, fuel_short, rated_mw), 2)
                if rated_mw > 0.0
                else 0.0
            )
            live_rate = round(max_rate * eff_ratio, 2) if is_active_gen else 0.0
            inv_entry = next((e for e in md.input_inventory if e.item_class == fuel_short), None)
            fill_pct = (
                float(inv_entry.fill_pct)
                if (inv_entry is not None and inv_entry.fill_pct is not None)
                else 0.0
            )
            inputs_io.append(
                MachinePortIO3D(
                    item_class=fuel_short,
                    item_name=fuel_name,
                    item_color=color,
                    live_per_min=live_rate,
                    max_per_min=max_rate,
                    fill_pct=round(fill_pct, 1),
                    is_fluid=is_fluid,
                    status=io_status,
                )
            )

        water_base = GENERATOR_SUPPLEMENTAL_WATER_M3_MIN.get(b.short_class, 0.0)
        if water_base > 0.0 and clock_ratio > 0.0:
            w_short, w_name, _wru, _wiu, w_color, _wstack = _lookup_item_meta(
                catalog, "Desc_Water_C"
            )
            w_max = round(water_base * clock_ratio, 2)
            w_live = round(w_max * eff_ratio, 2) if is_active_gen else 0.0
            w_inv = next((e for e in md.input_inventory if e.item_class == w_short), None)
            if w_inv is not None and w_inv.fill_pct is not None:
                w_fill = float(w_inv.fill_pct)
            elif b.fluid_box_m3 is not None:
                w_fill = min(100.0, (float(b.fluid_box_m3) / 50.0) * 100.0)
            else:
                w_fill = 0.0
            inputs_io.append(
                MachinePortIO3D(
                    item_class=w_short,
                    item_name=w_name,
                    item_color=w_color,
                    live_per_min=w_live,
                    max_per_min=w_max,
                    fill_pct=round(w_fill, 1),
                    is_fluid=True,
                    status=io_status,
                )
            )

    return output_item_class, output_item_color, inputs_io, outputs_io


def _build_extractor_port_io(
    ext_detail: FactoryExtractorDetail | None,
    b: FactoryBuildingData,
    catalog: GameCatalog,
) -> tuple[str | None, str | None, list[MachinePortIO3D]]:
    """Compute output_item_class, output_item_color, and outputs_io for an extractor."""
    res_cls = ext_detail.resource_class if ext_detail else (
        b.output_inventory[0].item_short_class if b.output_inventory else None
    )
    if not res_cls:
        return None, None, []
    short, display, _ru, _iu, color, stack = _lookup_item_meta(catalog, res_cls)
    is_fluid = bool(catalog.items.get(short, {}).get("is_fluid"))
    max_rate = round(ext_detail.rate_per_min, 2) if ext_detail else 0.0
    eff_ratio = (ext_detail.live_efficiency / 100.0) if ext_detail else 0.0
    live_rate = round(max_rate * eff_ratio, 2)
    fill_pct = 0.0
    for inv in b.output_inventory:
        if inv.item_short_class == short:
            cap = (stack / 1000.0) if is_fluid else float(stack)
            if cap > 0:
                fill_pct = round(min(100.0, (inv.quantity / cap) * 100.0), 1)
    io_status: Literal["ok", "starving", "full"] = "full" if fill_pct >= 90.0 else "ok"
    return (
        short,
        color,
        [
            MachinePortIO3D(
                item_class=short,
                item_name=display,
                item_color=color,
                live_per_min=live_rate,
                max_per_min=max_rate,
                fill_pct=fill_pct,
                is_fluid=is_fluid,
                status=io_status,
            )
        ],
    )


def _format_rate_summary(
    rates: dict[str, tuple[float, float, str, str]],
) -> str:
    """Format aggregated item rates into a crisp bank banner string."""
    if not rates:
        return "None"
    parts: list[str] = []
    for _ic, (live, max_r, disp, unit) in sorted(
        rates.items(), key=lambda kv: (-kv[1][1], kv[1][2])
    )[:3]:
        u = "m3/m" if unit == "m3/min" else "/m"
        parts.append(f"{disp} {live:.0f}/{max_r:.0f}{u}")
    if len(rates) > 3:
        parts.append(f"+{len(rates) - 3}")
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Public 3D Layout Builder
# ---------------------------------------------------------------------------


def build_factory_layout3d(
    world: SaveWorld,
    catalog: GameCatalog,
    building_specs: dict[str, Any],
    factory_id: str,
    analysis: FactoryAnalysisResult,
    *,
    snapshot_id: int = 0,
    trains_res: Any | None = None,
    power_result: Any | None = None,
) -> FactoryLayout3D:
    """Build a Three.js-ready 3D layout payload with multi-hop conduits, fittings,
    boundary caps, station overlays, recipe banks, and machine port I/O.
    """
    factory = analysis.get_factory(factory_id)
    if factory is None:
        raise KeyError(f"Factory not found: {factory_id}")

    extracted = _ensure_extracted(world, analysis)
    specs = building_specs or load_building_specs_3d()
    member_ids = set(analysis.factory_members.get(factory_id, set()))
    machine_detail_by_id: dict[str, MachineDetail] = {m.actor_id: m for m in factory.machines}
    member_ids.update(machine_detail_by_id.keys())

    # Collect attached extractors (nearby <= 250m rendered in 3D; distant > 250m get boundary caps)
    attached_extractors = list(
        factory.extractors or analysis.factory_extractors.get(factory_id, [])
    )
    extractor_detail_by_id: dict[str, FactoryExtractorDetail] = {
        e.actor_id: e for e in attached_extractors
    }
    nearby_extractor_ids: set[str] = {
        e.actor_id
        for e in attached_extractors
        if e.distance_m <= _NEARBY_EXTRACTOR_RADIUS_M and e.actor_id in extracted.buildings_by_id
    }
    distant_extractor_ids: set[str] = {
        e.actor_id
        for e in attached_extractors
        if e.distance_m > _NEARBY_EXTRACTOR_RADIUS_M
    }

    # Collect serving train stations and their platforms for contextual rendering
    serving_station_ids = list(analysis.factory_stations.get(factory_id, factory.serving_stations))
    station_objs: list[TrainStationData] = [
        extracted.stations_by_id[sid]
        for sid in serving_station_ids
        if sid in extracted.stations_by_id
    ]
    platform_objs: list[TrainPlatformData] = []
    seen_plats: set[str] = set()
    for st in station_objs:
        for pid in st.platform_chain:
            if pid not in seen_plats and pid in extracted.platforms_by_id:
                seen_plats.add(pid)
                platform_objs.append(extracted.platforms_by_id[pid])

    # Collect all factory building actors (members + nearby extractors <= 250m)
    rendered_bldg_ids = {
        aid for aid in (member_ids | nearby_extractor_ids) if aid in extracted.buildings_by_id
    }
    factory_bldgs: list[FactoryBuildingData] = [
        extracted.buildings_by_id[aid] for aid in sorted(rendered_bldg_ids)
    ]

    # 1. Machine-height Z histogram to synthesize floor slabs
    floor_seed_zs = [
        b.pos_cm[2] / 100.0
        for b in factory_bldgs
        if b.actor_id in member_ids
        and b.category in ("production", "generator", "extractor", "storage", "fluid_buffer")
    ]
    if not floor_seed_zs:
        floor_seed_zs = [b.pos_cm[2] / 100.0 for b in factory_bldgs]
    floors_world, base_z_m = _synthesize_floors(floor_seed_zs)

    # Compute origin in Unreal meters (centroid X/Y of core machines, Z = base floor)
    core_for_origin = [
        b
        for b in factory_bldgs
        if b.actor_id in member_ids and b.category in ("production", "generator")
    ] or factory_bldgs
    if core_for_origin:
        orig_ux = sum(b.pos_cm[0] for b in core_for_origin) / len(core_for_origin) / 100.0
        orig_uy = sum(b.pos_cm[1] for b in core_for_origin) / len(core_for_origin) / 100.0
    else:
        orig_ux = factory.centroid_m.x
        orig_uy = factory.centroid_m.y

    origin_m = Vec3M(x=round(orig_ux, 2), y=round(orig_uy, 2), z=round(base_z_m, 2))
    origin_three = (orig_ux, base_z_m, orig_uy)

    floors: list[FloorLevel3D] = [
        FloorLevel3D(
            level_index=idx,
            z_m=0.0 if abs(fz - base_z_m) < 0.05 else round(fz - base_z_m, 2),
            machine_count=cnt,
            label=f"Floor {idx + 1} ({(0.0 if abs(fz) < 0.05 else fz):+.0f}m)",
        )
        for idx, (fz, cnt) in enumerate(floors_world)
    ]

    # Track 3D bounds in Three.js local space
    min_x = float("inf")
    min_y = float("inf")
    min_z = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")
    max_z = float("-inf")

    def _expand_bounds(
        px: float,
        py: float,
        pz: float,
        pad_x: float = 0.0,
        pad_y: float = 0.0,
        pad_z: float = 0.0,
    ) -> None:
        nonlocal min_x, min_y, min_z, max_x, max_y, max_z
        min_x = min(min_x, px - pad_x)
        max_x = max(max_x, px + pad_x)
        min_y = min(min_y, py)
        max_y = max(max_y, py + pad_y)
        min_z = min(min_z, pz - pad_z)
        max_z = max(max_z, pz + pad_z)

    # Compute Unreal-world bbox of (factory + stations + nearby extractors) + 60m margin
    bbox_pts_u: list[tuple[float, float, float]] = []
    for b in factory_bldgs:
        bbox_pts_u.append(unreal_cm_to_m(b.pos_cm))
    for st in station_objs:
        bbox_pts_u.append(unreal_cm_to_m(st.pos_cm))
    for plat in platform_objs:
        bbox_pts_u.append(unreal_cm_to_m(plat.pos_cm))

    if bbox_pts_u:
        bx_min = min(p[0] for p in bbox_pts_u) - _BBOX_MARGIN_M
        bx_max = max(p[0] for p in bbox_pts_u) + _BBOX_MARGIN_M
        by_min = min(p[1] for p in bbox_pts_u) - _BBOX_MARGIN_M
        by_max = max(p[1] for p in bbox_pts_u) + _BBOX_MARGIN_M
        bz_min = min(p[2] for p in bbox_pts_u) - _BBOX_MARGIN_M
        bz_max = max(p[2] for p in bbox_pts_u) + _BBOX_MARGIN_M
    else:
        bx_min = orig_ux - _BBOX_MARGIN_M
        bx_max = orig_ux + _BBOX_MARGIN_M
        by_min = orig_uy - _BBOX_MARGIN_M
        by_max = orig_uy + _BBOX_MARGIN_M
        bz_min = base_z_m - _BBOX_MARGIN_M
        bz_max = base_z_m + _BBOX_MARGIN_M

    def _pt_in_bbox_u(pt_u: tuple[float, float, float]) -> bool:
        return (
            bx_min <= pt_u[0] <= bx_max
            and by_min <= pt_u[1] <= by_max
            and bz_min <= pt_u[2] <= bz_max
        )

    def _actor_pos_u(aid: str) -> tuple[float, float, float] | None:
        b = extracted.buildings_by_id.get(aid)
        if b is not None:
            return unreal_cm_to_m(b.pos_cm)
        c = extracted.connectors_by_id.get(aid)
        if c is not None:
            return unreal_cm_to_m(c.pos_cm)
        blt = extracted.belts_by_id.get(aid)
        if blt is not None:
            return unreal_cm_to_m(blt.pos_cm)
        lf = extracted.lifts_by_id.get(aid)
        if lf is not None:
            return unreal_cm_to_m(lf.pos_cm)
        pp = extracted.pipes_by_id.get(aid)
        if pp is not None:
            return unreal_cm_to_m(pp.pos_cm)
        pl = extracted.platforms_by_id.get(aid)
        if pl is not None:
            return unreal_cm_to_m(pl.pos_cm)
        st = extracted.stations_by_id.get(aid)
        if st is not None:
            return unreal_cm_to_m(st.pos_cm)
        sp = world.get_span(aid)
        if sp is not None and sp.pos is not None:
            return unreal_cm_to_m(sp.pos)
        return None

    def _actor_in_bbox(aid: str) -> bool:
        # For splines, accept if actor pos OR any control point sits inside expanded bbox
        blt = extracted.belts_by_id.get(aid)
        if blt is not None:
            if _pt_in_bbox_u(unreal_cm_to_m(blt.pos_cm)):
                return True
            for pt in blt.spline_data:
                rx, ry, rz = quat_rotate_vec(blt.quat, pt.location)
                wp = (
                    (blt.pos_cm[0] + rx) / 100.0,
                    (blt.pos_cm[1] + ry) / 100.0,
                    (blt.pos_cm[2] + rz) / 100.0,
                )
                if _pt_in_bbox_u(wp):
                    return True
            return False
        pp = extracted.pipes_by_id.get(aid)
        if pp is not None:
            if _pt_in_bbox_u(unreal_cm_to_m(pp.pos_cm)):
                return True
            for pt in pp.spline_data:
                rx, ry, rz = quat_rotate_vec(pp.quat, pt.location)
                wp = (
                    (pp.pos_cm[0] + rx) / 100.0,
                    (pp.pos_cm[1] + ry) / 100.0,
                    (pp.pos_cm[2] + rz) / 100.0,
                )
                if _pt_in_bbox_u(wp):
                    return True
            return False
        pos_u = _actor_pos_u(aid)
        return _pt_in_bbox_u(pos_u) if pos_u is not None else False

    # 2. Build full logistics connection graphs (belts/lifts/pipes/connectors/passthroughs)
    fc_by_id = {c.component_id: c for c in extracted.factory_connections}
    pc_by_id = {c.component_id: c for c in extracted.pipe_connections}

    full_adj: dict[str, set[str]] = defaultdict(set)
    pipe_adj: dict[str, set[str]] = defaultdict(set)
    dir_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    dir_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
    dir_in_src_port: dict[str, list[tuple[str, str]]] = defaultdict(list)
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
        full_adj[u].add(v)
        full_adj[v].add(u)
        role_u, suf_u = _port_role(fc.component_id)
        role_v, suf_v = _port_role(other.component_id)
        if role_u == "out" and role_v in ("in", "any"):
            key = (u, v, suf_u)
            if key not in seen_dir:
                seen_dir.add(key)
                dir_out[u].append((v, suf_u))
                dir_in[v].append((u, suf_v))
                dir_in_src_port[v].append((u, suf_u))
        elif role_v == "out" and role_u in ("in", "any"):
            key = (v, u, suf_v)
            if key not in seen_dir:
                seen_dir.add(key)
                dir_out[v].append((u, suf_v))
                dir_in[u].append((v, suf_u))
                dir_in_src_port[u].append((v, suf_v))

    net_id_to_fluid: dict[int, str] = {}
    for pn in extracted.pipe_networks:
        if pn.fluid_descriptor:
            net_id_to_fluid[pn.pipe_network_id] = short_class_name(pn.fluid_descriptor)

    pipe_fluid_by_actor: dict[str, str] = {}
    for pc in extracted.pipe_connections:
        if pc.pipe_network_id is not None and pc.pipe_network_id in net_id_to_fluid:
            pipe_fluid_by_actor[pc.outer_path] = net_id_to_fluid[pc.pipe_network_id]
        if not pc.connected_component:
            continue
        other = pc_by_id.get(pc.connected_component)
        if other and pc.outer_path and other.outer_path and pc.outer_path != other.outer_path:
            full_adj[pc.outer_path].add(other.outer_path)
            full_adj[other.outer_path].add(pc.outer_path)
            pipe_adj[pc.outer_path].add(other.outer_path)
            pipe_adj[other.outer_path].add(pc.outer_path)

    # Link floor/wall passthrough holes to their snapped lifts/pipes
    passthrough_links_belt: dict[str, set[str]] = defaultdict(set)
    passthrough_links_pipe: dict[str, set[str]] = defaultdict(set)
    for lf in extracted.lifts:
        for pt in lf.snapped_passthroughs:
            full_adj[lf.actor_id].add(pt)
            full_adj[pt].add(lf.actor_id)
            passthrough_links_belt[lf.actor_id].add(pt)
            passthrough_links_belt[pt].add(lf.actor_id)
    for pp in extracted.pipes:
        for pt in pp.snapped_passthroughs:
            full_adj[pp.actor_id].add(pt)
            full_adj[pt].add(pp.actor_id)
            pipe_adj[pp.actor_id].add(pt)
            pipe_adj[pt].add(pp.actor_id)
            passthrough_links_pipe[pp.actor_id].add(pt)
            passthrough_links_pipe[pt].add(pp.actor_id)
    for conn in extracted.connectors:
        for ref in (conn.bottom_snapped_connection, conn.top_snapped_connection):
            if not ref:
                continue
            outer = ref.rsplit(".", 1)[0] if "." in ref else ref
            if outer in extracted.pipes_by_id:
                full_adj[conn.actor_id].add(outer)
                full_adj[outer].add(conn.actor_id)
                pipe_adj[conn.actor_id].add(outer)
                pipe_adj[outer].add(conn.actor_id)
                passthrough_links_pipe[conn.actor_id].add(outer)
                passthrough_links_pipe[outer].add(conn.actor_id)
            elif outer in extracted.lifts_by_id or outer in extracted.belts_by_id:
                full_adj[conn.actor_id].add(outer)
                full_adj[outer].add(conn.actor_id)
                passthrough_links_belt[conn.actor_id].add(outer)
                passthrough_links_belt[outer].add(conn.actor_id)

    # 3. Bounded Multi-Hop 3D Conduit Traversal
    anchor_actors: set[str] = rendered_bldg_ids | seen_plats | nearby_extractor_ids

    # Identify other factories' machines so traversal never leaks into another factory
    other_factory_machines: set[str] = set()
    for aid, owner_fid in analysis.machine_to_factory.items():
        if owner_fid != factory_id and aid not in anchor_actors:
            b_other = extracted.buildings_by_id.get(aid)
            if b_other is not None and b_other.category in (
                "production",
                "generator",
                "sink",
                "storage",
                "fluid_buffer",
                "splitter",
                "merger",
            ):
                other_factory_machines.add(aid)

    def _is_traversable_intermediate(aid: str) -> bool:
        if aid in anchor_actors or aid in other_factory_machines:
            return False
        if aid in extracted.platforms_by_id or aid in extracted.stations_by_id:
            return False
        if (
            aid in extracted.belts_by_id
            or aid in extracted.lifts_by_id
            or aid in extracted.pipes_by_id
            or aid in extracted.connectors_by_id
        ):
            return True
        b = extracted.buildings_by_id.get(aid)
        if b is not None and b.category in ("splitter", "merger", "storage", "fluid_buffer"):
            return True
        return False

    visited_inter: set[str] = set()
    inter_adj: dict[str, set[str]] = defaultdict(set)
    inter_touched_anchors: dict[str, set[str]] = defaultdict(set)
    # Boundary crossings: (inside_node, outside_node)
    boundary_edges: list[tuple[str, str]] = []

    bfs_q: deque[tuple[str, int]] = deque()
    bfs_seen: set[str] = set(anchor_actors)

    # Seed BFS from all anchors AND any conduits already in member_ids
    member_conduits = {
        aid
        for aid in member_ids
        if aid in extracted.belts_by_id
        or aid in extracted.lifts_by_id
        or aid in extracted.pipes_by_id
        or aid in extracted.connectors_by_id
    }
    for aid in anchor_actors:
        for nb in full_adj.get(aid, ()):
            if nb in anchor_actors:
                continue
            if _is_traversable_intermediate(nb) and _actor_in_bbox(nb):
                inter_touched_anchors[nb].add(aid)
                if nb not in bfs_seen:
                    bfs_seen.add(nb)
                    visited_inter.add(nb)
                    bfs_q.append((nb, 1))
            else:
                # Direct anchor -> external/out-of-bbox boundary edge
                boundary_edges.append((aid, nb))

    for mc in member_conduits:
        if mc not in bfs_seen:
            bfs_seen.add(mc)
            visited_inter.add(mc)
            bfs_q.append((mc, 1))

    while bfs_q:
        cur, depth = bfs_q.popleft()
        if depth >= 45:
            continue
        for nb in full_adj.get(cur, ()):
            if nb in anchor_actors:
                inter_touched_anchors[cur].add(nb)
                continue
            if _is_traversable_intermediate(nb) and _actor_in_bbox(nb):
                inter_adj[cur].add(nb)
                inter_adj[nb].add(cur)
                if nb not in bfs_seen:
                    bfs_seen.add(nb)
                    visited_inter.add(nb)
                    bfs_q.append((nb, depth + 1))
            else:
                boundary_edges.append((cur, nb))

    # Keep intermediate components that bridge >= 2 anchors, contain existing member_conduits,
    # or bridge an anchor to a classified external boundary target.
    kept_intermediates: set[str] = set(member_conduits)
    comp_visited: set[str] = set()
    active_boundary_edges: list[tuple[str, str]] = []
    boundary_by_inside: dict[str, list[str]] = defaultdict(list)
    for inside_n, outside_n in boundary_edges:
        boundary_by_inside[inside_n].append(outside_n)
        if inside_n in anchor_actors:
            active_boundary_edges.append((inside_n, outside_n))

    for node in visited_inter:
        if node in comp_visited:
            continue
        stack = [node]
        comp_nodes: set[str] = set()
        comp_anchors: set[str] = set()
        comp_has_member = False
        comp_b_edges: list[tuple[str, str]] = []
        while stack:
            c = stack.pop()
            if c in comp_visited:
                continue
            comp_visited.add(c)
            comp_nodes.add(c)
            comp_anchors.update(inter_touched_anchors.get(c, ()))
            if c in member_conduits:
                comp_has_member = True
            for ext_nb in boundary_by_inside.get(c, ()):
                comp_b_edges.append((c, ext_nb))
            for nb in inter_adj.get(c, ()):
                if nb not in comp_visited:
                    stack.append(nb)

        if len(comp_anchors) >= 2 or comp_has_member:
            kept_intermediates.update(comp_nodes)
            active_boundary_edges.extend(comp_b_edges)
        elif len(comp_anchors) == 1 and comp_b_edges:
            # Keep shortest path stub from anchor to boundary exit so boundary cap attaches cleanly
            start_nodes = [n for n in comp_nodes if inter_touched_anchors.get(n)]
            parent: dict[str, str | None] = {s: None for s in start_nodes}
            pq: deque[str] = deque(start_nodes)
            while pq:
                cur_n = pq.popleft()
                for nb in inter_adj.get(cur_n, ()):
                    if nb not in parent:
                        parent[nb] = cur_n
                        pq.append(nb)
            for inside_exit, outside_exit in comp_b_edges:
                if inside_exit in parent:
                    cur_trace: str | None = inside_exit
                    while cur_trace is not None:
                        kept_intermediates.add(cur_trace)
                        cur_trace = parent.get(cur_trace)
                    active_boundary_edges.append((inside_exit, outside_exit))

    # Automatically include floor/wall passthrough holes snapped to any kept lift or pipe
    kept_conduits: set[str] = {
        aid
        for aid in kept_intermediates
        if aid in extracted.belts_by_id
        or aid in extracted.lifts_by_id
        or aid in extracted.pipes_by_id
    }
    kept_connectors: set[str] = {
        aid for aid in kept_intermediates if aid in extracted.connectors_by_id
    }
    for cid in list(kept_conduits):
        lf = extracted.lifts_by_id.get(cid)
        if lf is not None:
            for pt in lf.snapped_passthroughs:
                if pt in extracted.connectors_by_id:
                    kept_connectors.add(pt)
        pp = extracted.pipes_by_id.get(cid)
        if pp is not None:
            for pt in pp.snapped_passthroughs:
                if pt in extracted.connectors_by_id:
                    kept_connectors.add(pt)

    # Extra unowned intermediate splitters/mergers/storage bridging platforms or machines
    extra_inter_bldgs: list[FactoryBuildingData] = [
        extracted.buildings_by_id[aid]
        for aid in sorted(kept_intermediates)
        if aid in extracted.buildings_by_id and aid not in rendered_bldg_ids
    ]

    # 4. Multi-hop Item & Fluid Propagation across kept conduits & connectors
    local_item_map: dict[str, str] = dict(analysis.belt_item_map)
    local_item_map.update(pipe_fluid_by_actor)

    # Seed from platform traced items and platform inventories
    for plat in platform_objs:
        tr = analysis.platform_traced_items.get(plat.actor_id)
        if tr and tr[0]:
            local_item_map[plat.actor_id] = tr[0]
        elif plat.inventory:
            dom = max(plat.inventory, key=lambda x: x.quantity)
            local_item_map[plat.actor_id] = dom.item_short_class

    # Seed from attached extractors (both nearby and distant)
    for ext in attached_extractors:
        if ext.resource_class:
            local_item_map[ext.actor_id] = ext.resource_class

    # Seed from production/generator recipes on local machines
    for b in factory_bldgs:
        if b.category == "production" and b.recipe_class:
            rec = _lookup_recipe(catalog, b.recipe_class)
            if rec:
                solid_prods = [
                    short_class_name(str(p.get("item_class", "")))
                    for p in rec.get("products", [])
                    if p.get("unit") != "m3" and p.get("item_class")
                ]
                fluid_prods = [
                    short_class_name(str(p.get("item_class", "")))
                    for p in rec.get("products", [])
                    if p.get("unit") == "m3" and p.get("item_class")
                ]
                fluid_ings = [
                    short_class_name(str(i.get("item_class", "")))
                    for i in rec.get("ingredients", [])
                    if i.get("unit") == "m3" and i.get("item_class")
                ]
                if len(solid_prods) == 1:
                    for dst, _ in dir_out.get(b.actor_id, ()):
                        if dst not in local_item_map:
                            local_item_map[dst] = solid_prods[0]
                if len(fluid_prods) == 1 and not fluid_ings:
                    for nb in pipe_adj.get(b.actor_id, ()):
                        if nb not in local_item_map:
                            local_item_map[nb] = fluid_prods[0]
                elif len(fluid_ings) == 1 and not fluid_prods:
                    for nb in pipe_adj.get(b.actor_id, ()):
                        if nb not in local_item_map:
                            local_item_map[nb] = fluid_ings[0]
                elif fluid_ings and not fluid_prods:
                    # Deduce remaining fluid input when all other fluid inputs are already known
                    known_nbs = {local_item_map[nb] for nb in pipe_adj.get(b.actor_id, ()) if nb in local_item_map}
                    missing_fluids = [f for f in fluid_ings if f not in known_nbs]
                    if len(missing_fluids) == 1:
                        for nb in pipe_adj.get(b.actor_id, ()):
                            if nb not in local_item_map:
                                local_item_map[nb] = missing_fluids[0]

    # Propagate fluids through all connected pipes, junctions, pumps, valves, and pipe holes
    kept_scope = anchor_actors | kept_intermediates | kept_connectors
    fluid_q: deque[tuple[str, str]] = deque()
    for aid in kept_scope:
        ic = local_item_map.get(aid)
        if ic and catalog.items.get(ic, {}).get("is_fluid"):
            fluid_q.append((aid, ic))
    fluid_seen: set[str] = set()
    while fluid_q:
        cur, fl = fluid_q.popleft()
        if cur in fluid_seen:
            continue
        fluid_seen.add(cur)
        b_cur = extracted.buildings_by_id.get(cur)
        if b_cur is not None and b_cur.category in ("production", "generator"):
            continue
        for nb in pipe_adj.get(cur, ()):
            if nb not in kept_scope:
                continue
            if nb not in local_item_map:
                local_item_map[nb] = fl
                fluid_q.append((nb, fl))

    # Propagate solids forward along directed belts/lifts/splitters/mergers/passthroughs
    solid_fwd_q: deque[tuple[str, str]] = deque()
    for aid in kept_scope:
        ic = local_item_map.get(aid)
        if ic and not catalog.items.get(ic, {}).get("is_fluid"):
            # Seed outgoing from platforms in unload mode, or from any already-traced conduit/splitter/merger
            if aid in seen_plats:
                plat = extracted.platforms_by_id[aid]
                if plat.is_in_load_mode is False:
                    for dst, _ in dir_out.get(aid, ()):
                        if dst in kept_scope and dst not in local_item_map:
                            local_item_map[dst] = ic
                            solid_fwd_q.append((dst, ic))
                elif plat.is_in_load_mode is True:
                    for src, _ in dir_in.get(aid, ()):
                        if src in kept_scope and src not in local_item_map:
                            local_item_map[src] = ic
            elif aid in kept_intermediates or aid in nearby_extractor_ids:
                solid_fwd_q.append((aid, ic))

    # Seed outgoing belts of smart/programmable splitters that specify a single concrete item
    for aid in kept_scope:
        b_sp = extracted.buildings_by_id.get(aid)
        if b_sp is not None and b_sp.short_class in _SMART_SPLITTER_CLASSES and b_sp.sort_rules:
            port_specific: dict[str, list[str]] = defaultdict(list)
            for rule in b_sp.sort_rules:
                r_short = short_class_name(rule.item_class)
                if r_short and r_short not in _SPLITTER_SPECIAL_SHORT:
                    port_specific[f"Output{rule.output_index + 1}"].append(r_short)
            for dst, suf in dir_out.get(aid, ()):
                spec_items = port_specific.get(suf, [])
                if len(spec_items) == 1 and dst in kept_scope and dst not in local_item_map:
                    local_item_map[dst] = spec_items[0]
                    solid_fwd_q.append((dst, spec_items[0]))

    seen_sfwd: set[tuple[str, str]] = set()
    while solid_fwd_q:
        cur, item = solid_fwd_q.popleft()
        if (cur, item) in seen_sfwd:
            continue
        seen_sfwd.add((cur, item))
        b_cur = extracted.buildings_by_id.get(cur)
        if b_cur is not None and b_cur.category in ("production", "generator", "sink", "extractor"):
            continue
        if cur in extracted.platforms_by_id:
            continue
        # Respect smart/programmable splitter sort rules
        if b_cur is not None and b_cur.category == "splitter" and b_cur.sort_rules:
            port_rules: dict[str, list[str]] = defaultdict(list)
            for rule in b_cur.sort_rules:
                r_short = short_class_name(rule.item_class)
                if r_short:
                    port_rules[f"Output{rule.output_index + 1}"].append(r_short)
            for dst, suf in dir_out.get(cur, ()):
                if dst not in kept_scope:
                    continue
                rules = port_rules.get(suf, [])
                specific = [r for r in rules if r not in _SPLITTER_SPECIAL_SHORT]
                routed = specific[0] if specific else item
                if dst not in local_item_map:
                    local_item_map[dst] = routed
                    solid_fwd_q.append((dst, routed))
        else:
            for dst, _ in dir_out.get(cur, ()):
                if dst in kept_scope and dst not in local_item_map:
                    local_item_map[dst] = item
                    solid_fwd_q.append((dst, item))
            for pt_nb in passthrough_links_belt.get(cur, ()):
                if pt_nb in kept_scope and pt_nb not in local_item_map:
                    local_item_map[pt_nb] = item
                    solid_fwd_q.append((pt_nb, item))

    # Backward fill-in for solid chains feeding platforms or single-solid-input machines
    solid_back_q: deque[tuple[str, str]] = deque()
    for aid in kept_scope:
        ic = local_item_map.get(aid)
        if ic and not catalog.items.get(ic, {}).get("is_fluid"):
            if aid in kept_intermediates or aid in seen_plats:
                solid_back_q.append((aid, ic))
    for b in factory_bldgs:
        if b.category == "production" and b.recipe_class:
            rec = _lookup_recipe(catalog, b.recipe_class)
            if rec:
                solid_ings = [
                    short_class_name(str(i.get("item_class", "")))
                    for i in rec.get("ingredients", [])
                    if i.get("unit") != "m3" and i.get("item_class")
                ]
                if len(solid_ings) == 1:
                    for src, _ in dir_in.get(b.actor_id, ()):
                        if src in kept_scope and src not in local_item_map:
                            local_item_map[src] = solid_ings[0]
                            solid_back_q.append((src, solid_ings[0]))
    seen_sback: set[str] = set()
    while solid_back_q:
        cur, item = solid_back_q.popleft()
        if cur in seen_sback:
            continue
        seen_sback.add(cur)
        b_cur = extracted.buildings_by_id.get(cur)
        if b_cur is not None and b_cur.category in ("production", "generator", "sink", "extractor"):
            continue
        for src, _ in dir_in.get(cur, ()):
            if src in kept_scope and src not in local_item_map:
                local_item_map[src] = item
                solid_back_q.append((src, item))
        for pt_nb in passthrough_links_belt.get(cur, ()):
            if pt_nb in kept_scope and pt_nb not in local_item_map:
                local_item_map[pt_nb] = item
                solid_back_q.append((pt_nb, item))

    # 5. Build BuildingInstance3D entries for buildings, nearby extractors,
    #    intermediate splitters/mergers, fittings/connectors, stations, and platforms
    instances: list[BuildingInstance3D] = []
    instance_by_actor: dict[str, BuildingInstance3D] = {}

    for b in factory_bldgs + extra_inter_bldgs:
        tpos = unreal_to_three_pos(b.pos_cm)
        rel_pos = (
            tpos[0] - origin_three[0],
            tpos[1] - origin_three[1],
            tpos[2] - origin_three[2],
        )
        tquat = unreal_to_three_quat(b.quat)
        spec_cat, size_m = _resolve_building_3d_spec(specs, b.short_class, b.category)
        floor_idx = _nearest_floor_index(b.pos_cm[2] / 100.0, floors_world)
        md = machine_detail_by_id.get(b.actor_id)
        ext_det = extractor_detail_by_id.get(b.actor_id)

        out_cls: str | None = None
        out_col: str | None = None
        inputs_io: list[MachinePortIO3D] = []
        outputs_io: list[MachinePortIO3D] = []

        if b.category in ("production", "generator") and md is not None:
            out_cls, out_col, inputs_io, outputs_io = _build_machine_port_io(
                b, md, catalog, extracted.power_info_by_outer
            )
        elif b.category == "extractor":
            out_cls, out_col, outputs_io = _build_extractor_port_io(ext_det, b, catalog)

        is_smart_splitter, splitter_sort_rules = _build_splitter_sort_rules(b, catalog)

        health_val: MachineHealthStatus = (
            md.health_status
            if md is not None
            else (_coerce_machine_health(ext_det.health_status) if ext_det is not None else "healthy")
        )
        inst = BuildingInstance3D(
            actor_id=b.actor_id,
            building_class=b.short_class,
            building_name=(
                md.building_name
                if md is not None
                else (ext_det.building_name if ext_det is not None else _lookup_building_name(catalog, b.short_class))
            ),
            category=spec_cat,
            pos_m=_round3(rel_pos),
            quat=_round4(tquat),
            size_m=size_m,
            floor_index=floor_idx,
            health_status=health_val,
            inferred_flags=list(md.inferred_flags) if md else [],
            recipe_name=(
                md.recipe_name
                if md is not None
                else (f"{ext_det.resource_name} ({ext_det.purity})" if ext_det is not None else None)
            ),
            clock_pct=(
                md.clock_pct
                if md is not None
                else (ext_det.clock_pct if ext_det is not None else round(b.current_potential * 100.0, 2))
            ),
            somersloop_count=md.somersloop_count if md else 0,
            power_mw=(
                md.power_mw
                if md is not None
                else (ext_det.power_mw if ext_det is not None else 0.0)
            ),
            efficiency_5m=(
                md.efficiency_5m
                if md is not None
                else (ext_det.live_efficiency if ext_det is not None else 0.0)
            ),
            output_item_class=out_cls,
            output_item_color=out_col,
            inputs_io=inputs_io,
            outputs_io=outputs_io,
            is_smart_splitter=is_smart_splitter,
            sort_rules=splitter_sort_rules,
        )
        instances.append(inst)
        instance_by_actor[b.actor_id] = inst
        _expand_bounds(
            rel_pos[0], rel_pos[1], rel_pos[2], size_m[0] * 0.5, size_m[1], size_m[2] * 0.5
        )

    # Emit intermediate conduit connectors/passthroughs (pipe junctions, pumps/valves, floor/wall holes)
    for cid in sorted(kept_connectors):
        conn = extracted.connectors_by_id.get(cid)
        if conn is None:
            continue
        tpos = unreal_to_three_pos(conn.pos_cm)
        rel_pos = (
            tpos[0] - origin_three[0],
            tpos[1] - origin_three[1],
            tpos[2] - origin_three[2],
        )
        tquat = unreal_to_three_quat(conn.quat)
        if conn.subkind == "pipe_junction":
            emit_cat = "pipe_junction"
        elif conn.subkind == "pipe_pump_valve":
            emit_cat = "pipe_pump_valve"
        else:
            emit_cat = "passthrough_hole"

        _, size_m = _resolve_building_3d_spec(specs, conn.short_class, emit_cat)
        floor_idx = _nearest_floor_index(conn.pos_cm[2] / 100.0, floors_world)
        tr_ic = local_item_map.get(conn.actor_id)
        tr_short: str | None = None
        tr_col: str | None = None
        if tr_ic:
            tr_short, _, _, _, tr_col, _ = _lookup_item_meta(catalog, tr_ic)

        inst = BuildingInstance3D(
            actor_id=conn.actor_id,
            building_class=conn.short_class,
            building_name=_lookup_building_name(catalog, conn.short_class),
            category=emit_cat,
            pos_m=_round3(rel_pos),
            quat=_round4(tquat),
            size_m=size_m,
            floor_index=floor_idx,
            health_status="healthy",
            output_item_class=tr_short,
            output_item_color=tr_col,
        )
        instances.append(inst)
        instance_by_actor[conn.actor_id] = inst
        _expand_bounds(
            rel_pos[0], rel_pos[1], rel_pos[2], size_m[0] * 0.5, size_m[1], size_m[2] * 0.5
        )

    # Emit stations and platforms
    station_rel_pose: dict[str, tuple[list[float], list[float]]] = {}
    for st in station_objs:
        tpos = unreal_to_three_pos(st.pos_cm)
        rel_pos = (
            tpos[0] - origin_three[0],
            tpos[1] - origin_three[1],
            tpos[2] - origin_three[2],
        )
        tquat = unreal_to_three_quat(st.quat)
        spec_cat, size_m = _resolve_building_3d_spec(specs, "Build_TrainStation_C", "train_station")
        floor_idx = _nearest_floor_index(st.pos_cm[2] / 100.0, floors_world)
        rp = _round3(rel_pos)
        rq = _round4(tquat)
        station_rel_pose[st.actor_id] = (list(rp), list(rq))
        inst = BuildingInstance3D(
            actor_id=st.actor_id,
            building_class="Build_TrainStation_C",
            building_name=f"Train Station: {st.name}",
            category=spec_cat,
            pos_m=rp,
            quat=rq,
            size_m=size_m,
            floor_index=floor_idx,
            health_status="healthy",
        )
        instances.append(inst)
        instance_by_actor[st.actor_id] = inst
        _expand_bounds(
            rel_pos[0], rel_pos[1], rel_pos[2], size_m[0] * 0.5, size_m[1], size_m[2] * 0.5
        )

    platform_rel_pose: dict[str, tuple[list[float], list[float]]] = {}
    for plat in platform_objs:
        short_cls = short_class_name(plat.class_path)
        tpos = unreal_to_three_pos(plat.pos_cm)
        rel_pos = (
            tpos[0] - origin_three[0],
            tpos[1] - origin_three[1],
            tpos[2] - origin_three[2],
        )
        tquat = unreal_to_three_quat(plat.quat)
        spec_cat, size_m = _resolve_building_3d_spec(specs, short_cls, "train_platform")
        floor_idx = _nearest_floor_index(plat.pos_cm[2] / 100.0, floors_world)
        mode_tag = (
            "LOAD"
            if plat.is_in_load_mode is True
            else ("UNLOAD" if plat.is_in_load_mode is False else "EMPTY")
        )
        rp = _round3(rel_pos)
        rq = _round4(tquat)
        platform_rel_pose[plat.actor_id] = (list(rp), list(rq))
        tr_ic = local_item_map.get(plat.actor_id)
        tr_short: str | None = None
        tr_col: str | None = None
        if tr_ic:
            tr_short, _, _, _, tr_col, _ = _lookup_item_meta(catalog, tr_ic)
        inst = BuildingInstance3D(
            actor_id=plat.actor_id,
            building_class=short_cls,
            building_name=f"{_lookup_building_name(catalog, short_cls)} ({mode_tag})",
            category=spec_cat,
            pos_m=rp,
            quat=rq,
            size_m=size_m,
            floor_index=floor_idx,
            health_status="healthy",
            output_item_class=tr_short,
            output_item_color=tr_col,
        )
        instances.append(inst)
        instance_by_actor[plat.actor_id] = inst
        _expand_bounds(
            rel_pos[0], rel_pos[1], rel_pos[2], size_m[0] * 0.5, size_m[1], size_m[2] * 0.5
        )

    # 6. Emit SplineFlow3D (belts & pipes) and LiftFlow3D with multi-hop traced items
    legend_items: dict[str, ItemColorLegend] = {}

    def _resolve_traced(actor_id: str) -> tuple[str | None, str | None, str]:
        item_cls = local_item_map.get(actor_id)
        if not item_cls:
            return None, None, _DEFAULT_UNTRACED_COLOR
        short, display, rate_unit, _inv_unit, color, _stack = _lookup_item_meta(catalog, item_cls)
        if short not in legend_items:
            legend_items[short] = ItemColorLegend(
                item_class=short,
                display_name=display,
                color=color,
                unit=rate_unit,
            )
        return short, display, color

    splines: list[SplineFlow3D] = []
    spline_by_id: dict[str, SplineFlow3D] = {}

    def _emit_spline(
        actor_id: str,
        kind: Literal["belt", "pipe"],
        class_path: str,
        tier: int,
        pos_cm: tuple[float, float, float],
        quat: tuple[float, float, float, float],
        spline_data: list[Any],
    ) -> None:
        if len(spline_data) < 2:
            return
        short_cls = short_class_name(class_path)
        tquat = unreal_to_three_quat(quat)
        cps: list[SplineControlPoint3D] = []
        for pt in spline_data:
            w3 = local_to_world_three(pos_cm, quat, pt.location)
            rel_p = (
                w3[0] - origin_three[0],
                w3[1] - origin_three[1],
                w3[2] - origin_three[2],
            )
            arr_t = quat_rotate_vec(tquat, unreal_to_three_pos(pt.arrive_tangent))
            lv_t = quat_rotate_vec(tquat, unreal_to_three_pos(pt.leave_tangent))
            cps.append(
                SplineControlPoint3D(
                    pos_m=_round3(rel_p),
                    arrive_tangent_m=_round3(arr_t),
                    leave_tangent_m=_round3(lv_t),
                )
            )
            _expand_bounds(rel_p[0], rel_p[1], rel_p[2], 1.0, 1.0, 1.0)

        max_rate = (
            _belt_max_rate(catalog, short_cls, tier)
            if kind == "belt"
            else _pipe_max_rate(catalog, short_cls, tier)
        )
        t_cls, t_name, t_col = _resolve_traced(actor_id)
        sp_obj = SplineFlow3D(
            actor_id=actor_id,
            kind=kind,
            building_class=short_cls,
            tier=tier,
            max_rate=max_rate,
            control_points=cps,
            traced_item_class=t_cls,
            traced_item_name=t_name,
            traced_color=t_col,
            inferred=True,
        )
        splines.append(sp_obj)
        spline_by_id[actor_id] = sp_obj

    for aid in sorted(kept_conduits):
        belt = extracted.belts_by_id.get(aid)
        if belt is not None:
            _emit_spline(
                belt.actor_id,
                "belt",
                belt.class_path,
                belt.tier,
                belt.pos_cm,
                belt.quat,
                belt.spline_data,
            )
            continue
        pipe = extracted.pipes_by_id.get(aid)
        if pipe is not None:
            _emit_spline(
                pipe.actor_id,
                "pipe",
                pipe.class_path,
                pipe.tier,
                pipe.pos_cm,
                pipe.quat,
                pipe.spline_data,
            )

    lifts: list[LiftFlow3D] = []
    lift_by_id: dict[str, LiftFlow3D] = {}
    for aid in sorted(kept_conduits):
        lift = extracted.lifts_by_id.get(aid)
        if lift is None:
            continue
        short_cls = short_class_name(lift.class_path)
        bottom_w = unreal_to_three_pos(lift.pos_cm)
        top_w = local_to_world_three(lift.pos_cm, lift.quat, lift.top_transform.translation)
        bottom_rel = (
            bottom_w[0] - origin_three[0],
            bottom_w[1] - origin_three[1],
            bottom_w[2] - origin_three[2],
        )
        top_rel = (
            top_w[0] - origin_three[0],
            top_w[1] - origin_three[1],
            top_w[2] - origin_three[2],
        )
        _expand_bounds(bottom_rel[0], bottom_rel[1], bottom_rel[2], 1.0, 1.0, 1.0)
        _expand_bounds(top_rel[0], top_rel[1], top_rel[2], 1.0, 1.0, 1.0)

        t_cls, t_name, t_col = _resolve_traced(lift.actor_id)
        lf_obj = LiftFlow3D(
            actor_id=lift.actor_id,
            building_class=short_cls,
            tier=lift.tier,
            max_rate=_belt_max_rate(catalog, short_cls, lift.tier),
            bottom_m=_round3(bottom_rel),
            top_m=_round3(top_rel),
            quat=_round4(unreal_to_three_quat(lift.quat)),
            traced_item_class=t_cls,
            traced_item_name=t_name,
            traced_color=t_col,
            inferred=True,
        )
        lifts.append(lf_obj)
        lift_by_id[lift.actor_id] = lf_obj

    # 7. Boundary Caps (exits toward distant extractors >250m, external factories, external sinks)
    boundary_caps: list[BoundaryCap3D] = []
    factory_by_id: dict[str, FactoryDetail] = {
        f.factory_id: f for f in (analysis.all_factories or analysis.factories)
    }
    platform_to_station_info: dict[str, tuple[str, int]] = {}
    for st in extracted.stations:
        for bay_idx, pid in enumerate(st.platform_chain, start=1):
            platform_to_station_info[pid] = (st.name, bay_idx)

    net_in_items = set(analysis.net_item_flows.get(factory_id, {}).get("max_inputs", {}).keys())
    net_out_items = set(analysis.net_item_flows.get(factory_id, {}).get("max_outputs", {}).keys())

    def _collect_cap_items(
        inside_node: str,
        outside_node: str,
        flow_role: Literal["source", "sink"],
        cap_kind: Literal["belt", "pipe"],
        inferred_ic: str | None,
    ) -> list[BoundaryCapItem]:
        """Collect all distinct real items carried across a factory-boundary conduit.

        For incoming belts/lifts, walks downstream across belts, lifts, passthroughs,
        storages, and chained Smart/Programmable Splitters to detect sushi/mixed lines.
        For outgoing belts/lifts, walks upstream across mergers/conduits/splitters to
        collect distinct real products fed onto the outgoing line.
        """
        ordered_classes: list[str] = []
        seen_classes: set[str] = set()

        def _add_real(raw_ic: str | None) -> None:
            if not raw_ic:
                return
            short = short_class_name(raw_ic)
            if not short or short in _SPLITTER_SPECIAL_SHORT or short in seen_classes:
                return
            seen_classes.add(short)
            ordered_classes.append(short)

        if cap_kind == "pipe":
            _add_real(inferred_ic)
        elif flow_role == "source":
            # Trace downstream inside the factory across conduits and chained splitters
            q_dn: deque[tuple[str, int]] = deque([(inside_node, 0)])
            seen_dn: set[str] = {outside_node, inside_node}
            while q_dn:
                cur, depth = q_dn.popleft()
                b_cur = extracted.buildings_by_id.get(cur)
                if b_cur is not None:
                    if b_cur.category == "production":
                        if b_cur.recipe_class:
                            rec = _lookup_recipe(catalog, b_cur.recipe_class)
                            if rec:
                                solid_ings = [
                                    short_class_name(str(i.get("item_class", "")))
                                    for i in rec.get("ingredients", [])
                                    if i.get("unit") != "m3" and i.get("item_class")
                                ]
                                if len(solid_ings) == 1:
                                    _add_real(solid_ings[0])
                        continue
                    if b_cur.category in ("generator", "sink", "extractor"):
                        continue
                    if b_cur.category == "merger":
                        # Do not cross a multi-input merger; other branches may carry unrelated items
                        distinct_ins = {src for src, _ in dir_in.get(cur, ())}
                        if len(distinct_ins) > 1:
                            continue
                    if b_cur.short_class in _SMART_SPLITTER_CLASSES and b_cur.sort_rules:
                        # Collect all real sorted items on this smart/programmable splitter
                        port_rule_shorts: dict[str, list[str]] = defaultdict(list)
                        sorted_rules = sorted(
                            b_cur.sort_rules,
                            key=lambda r: (
                                _SPLITTER_DIR_ORDER.get(
                                    _SPLITTER_OUTPUT_DIR.get(r.output_index, "Center"), 1
                                ),
                                short_class_name(r.item_class),
                            ),
                        )
                        for rule in sorted_rules:
                            r_short = short_class_name(rule.item_class)
                            if r_short:
                                port_rule_shorts[f"Output{rule.output_index + 1}"].append(r_short)
                                if r_short not in _SPLITTER_SPECIAL_SHORT:
                                    _add_real(r_short)
                        if depth < 32:
                            for nxt, suf in dir_out.get(cur, ()):
                                if nxt in seen_dn or nxt in extracted.platforms_by_id:
                                    continue
                                p_rules = port_rule_shorts.get(suf, [])
                                if p_rules and all(
                                    r in ("Desc_None_C", "FGNoneDescriptor") for r in p_rules
                                ):
                                    continue
                                # If this output port already specifies a concrete item and does not
                                # chain into another smart splitter, avoid pulling unrelated items
                                seen_dn.add(nxt)
                                q_dn.append((nxt, depth + 1))
                        continue
                if cur in extracted.platforms_by_id:
                    continue
                if depth >= 32:
                    continue
                for nxt, _ in dir_out.get(cur, ()):
                    if nxt not in seen_dn and nxt not in extracted.platforms_by_id:
                        seen_dn.add(nxt)
                        q_dn.append((nxt, depth + 1))
                for pt_nb in passthrough_links_belt.get(cur, ()):
                    if pt_nb not in seen_dn:
                        seen_dn.add(pt_nb)
                        q_dn.append((pt_nb, depth + 1))
            _add_real(inferred_ic)
        else:
            # Outgoing (sink) belt/lift: trace upstream inside the factory
            q_up: deque[tuple[str, int]] = deque([(inside_node, 0)])
            seen_up: set[str] = {outside_node, inside_node}
            while q_up:
                cur, depth = q_up.popleft()
                b_cur = extracted.buildings_by_id.get(cur)
                if b_cur is not None:
                    if b_cur.category == "production":
                        if b_cur.recipe_class:
                            rec = _lookup_recipe(catalog, b_cur.recipe_class)
                            if rec:
                                solid_prods = [
                                    short_class_name(str(p.get("item_class", "")))
                                    for p in rec.get("products", [])
                                    if p.get("unit") != "m3" and p.get("item_class")
                                ]
                                if len(solid_prods) == 1:
                                    _add_real(solid_prods[0])
                        continue
                    if b_cur.category == "extractor":
                        ed = extractor_detail_by_id.get(cur)
                        _add_real(
                            (ed.resource_class if ed else None)
                            or local_item_map.get(cur)
                            or (
                                b_cur.output_inventory[0].item_short_class
                                if b_cur.output_inventory
                                else None
                            )
                        )
                        continue
                    if b_cur.category in ("generator", "sink"):
                        continue
                if cur in extracted.platforms_by_id:
                    plat = extracted.platforms_by_id[cur]
                    _add_real(local_item_map.get(cur))
                    for inv in plat.inventory:
                        _add_real(inv.item_short_class)
                    continue
                if depth >= 32:
                    continue
                for src, src_port in dir_in_src_port.get(cur, ()):
                    if src in seen_up:
                        continue
                    b_src = extracted.buildings_by_id.get(src)
                    if (
                        b_src is not None
                        and b_src.short_class in _SMART_SPLITTER_CLASSES
                        and b_src.sort_rules
                    ):
                        port_rules = [
                            short_class_name(r.item_class)
                            for r in b_src.sort_rules
                            if f"Output{r.output_index + 1}" == src_port and r.item_class
                        ]
                        specific = [r for r in port_rules if r not in _SPLITTER_SPECIAL_SHORT]
                        if specific:
                            for s_ic in specific:
                                _add_real(s_ic)
                            continue
                        if port_rules and all(
                            r in ("Desc_None_C", "FGNoneDescriptor") for r in port_rules
                        ):
                            continue
                    seen_up.add(src)
                    q_up.append((src, depth + 1))
                for pt_nb in passthrough_links_belt.get(cur, ()):
                    if pt_nb not in seen_up:
                        seen_up.add(pt_nb)
                        q_up.append((pt_nb, depth + 1))
            _add_real(inferred_ic)

        result_items: list[BoundaryCapItem] = []
        for raw_ic in ordered_classes:
            short, display, rate_unit, _iu, color, _stack = _lookup_item_meta(catalog, raw_ic)
            result_items.append(
                BoundaryCapItem(item_class=short, item_name=display, color=color)
            )
            if short not in legend_items:
                legend_items[short] = ItemColorLegend(
                    item_class=short,
                    display_name=display,
                    color=color,
                    unit=rate_unit,
                )
        return result_items

    def _trace_beyond_boundary(
        inside_node: str, outside_node: str
    ) -> tuple[
        list[FactoryExtractorDetail],
        list[tuple[str, bool]],
        bool,
        list[tuple[str, bool]],
    ]:
        """Walk outward from outside_node (avoiding interior) to classify what lies beyond."""
        found_exts: dict[str, FactoryExtractorDetail] = {}
        found_other_facs: dict[str, bool] = {}  # fid -> is_outgoing_to_other
        found_sink = False
        found_ext_plats: dict[str, bool] = {}

        # Determine initial belt direction (if conveyor)
        belt_goes_out = any(dst == outside_node for dst, _ in dir_out.get(inside_node, ()))
        belt_comes_in = any(src == outside_node for src, _ in dir_in.get(inside_node, ()))

        start_pos_u = _actor_pos_u(outside_node) or _actor_pos_u(inside_node)
        q: deque[tuple[str, int]] = deque([(outside_node, 0)])
        seen: set[str] = {inside_node, outside_node}
        interior_block = anchor_actors | kept_intermediates

        while q:
            cur, depth = q.popleft()
            if cur in distant_extractor_ids:
                found_exts[cur] = extractor_detail_by_id[cur]
                continue
            b_cur = extracted.buildings_by_id.get(cur)
            if b_cur is not None:
                if b_cur.category == "extractor" and cur not in anchor_actors:
                    ed = extractor_detail_by_id.get(cur)
                    if ed is None:
                        px, py, pz = unreal_cm_to_m(b_cur.pos_cm)
                        dist_c = round(
                            math.dist(
                                (px, py, pz),
                                (factory.centroid_m.x, factory.centroid_m.y, factory.centroid_m.z),
                            ),
                            1,
                        )
                        rc = local_item_map.get(cur) or (
                            b_cur.output_inventory[0].item_short_class
                            if b_cur.output_inventory
                            else None
                        )
                        r_short, r_name = (
                            (_lookup_item_meta(catalog, rc)[0], _lookup_item_meta(catalog, rc)[1])
                            if rc
                            else (None, "Unknown")
                        )
                        ed = FactoryExtractorDetail(
                            actor_id=cur,
                            building_class=b_cur.short_class,
                            building_name=_lookup_building_name(catalog, b_cur.short_class),
                            resource_class=r_short,
                            resource_name=r_name,
                            clock_pct=round(b_cur.current_potential * 100.0, 1),
                            distance_m=dist_c,
                            pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
                        )
                    found_exts[cur] = ed
                    continue
                if b_cur.category == "sink" and cur not in member_ids:
                    found_sink = True
                    continue
                if cur in other_factory_machines:
                    ofid = analysis.machine_to_factory.get(cur)
                    if ofid and ofid != factory_id:
                        found_other_facs[ofid] = belt_goes_out and not belt_comes_in
                    continue
            if cur in extracted.platforms_by_id and cur not in seen_plats:
                plat = extracted.platforms_by_id[cur]
                is_load = bool(plat.is_in_load_mode) if plat.is_in_load_mode is not None else belt_goes_out
                found_ext_plats[cur] = is_load
                continue

            if depth >= 55:
                continue
            for nb in full_adj.get(cur, ()):
                if nb in seen or nb in interior_block:
                    continue
                if start_pos_u is not None:
                    np_u = _actor_pos_u(nb)
                    if np_u is not None and math.dist(start_pos_u, np_u) > 650.0:
                        continue
                seen.add(nb)
                q.append((nb, depth + 1))

        return (
            list(found_exts.values()),
            list(found_other_facs.items()),
            found_sink,
            list(found_ext_plats.items()),
        )

    def _cap_geometry(
        inside_node: str, outside_node: str
    ) -> tuple[list[float], list[float]]:
        out_u = _actor_pos_u(outside_node)
        out_rel: tuple[float, float, float] | None = None
        if out_u is not None:
            out_t = (out_u[0], out_u[2], out_u[1])
            out_rel = (
                out_t[0] - origin_three[0],
                out_t[1] - origin_three[1],
                out_t[2] - origin_three[2],
            )

        sp = spline_by_id.get(inside_node)
        if sp is not None and len(sp.control_points) >= 2:
            p0 = sp.control_points[0].pos_m
            p1 = sp.control_points[-1].pos_m
            if out_rel is not None:
                if math.dist(p1, out_rel) <= math.dist(p0, out_rel):
                    cap_p = p1
                    prev_p = sp.control_points[-2].pos_m
                else:
                    cap_p = p0
                    prev_p = sp.control_points[1].pos_m
            else:
                cap_p = p1
                prev_p = sp.control_points[-2].pos_m
            return [round(cap_p[0], 3), round(cap_p[1], 3), round(cap_p[2], 3)], _normalize3(
                (cap_p[0] - prev_p[0], cap_p[1] - prev_p[1], cap_p[2] - prev_p[2])
            )

        lf = lift_by_id.get(inside_node)
        if lf is not None:
            p0, p1 = lf.bottom_m, lf.top_m
            if out_rel is not None and math.dist(p0, out_rel) < math.dist(p1, out_rel):
                cap_p, prev_p = p0, p1
            else:
                cap_p, prev_p = p1, p0
            return [round(cap_p[0], 3), round(cap_p[1], 3), round(cap_p[2], 3)], _normalize3(
                (cap_p[0] - prev_p[0], cap_p[1] - prev_p[1], cap_p[2] - prev_p[2])
            )

        inst = instance_by_actor.get(inside_node)
        if inst is not None:
            cap_p = inst.pos_m
            dvec = (
                (out_rel[0] - cap_p[0], out_rel[1] - cap_p[1], out_rel[2] - cap_p[2])
                if out_rel is not None
                else (1.0, 0.0, 0.0)
            )
            return [round(cap_p[0], 3), round(cap_p[1], 3), round(cap_p[2], 3)], _normalize3(dvec)

        return [0.0, 1.0, 0.0], [1.0, 0.0, 0.0]

    seen_boundary_pairs: set[tuple[str, str]] = set()
    emitted_cap_sigs: list[tuple[str, str, str, list[float]]] = []
    cap_seq = 0

    for inside_n, outside_n in sorted(active_boundary_edges):
        if (inside_n, outside_n) in seen_boundary_pairs:
            continue
        seen_boundary_pairs.add((inside_n, outside_n))

        exts_found, facs_found, sink_found, plats_found = _trace_beyond_boundary(
            inside_n, outside_n
        )
        if not exts_found and not facs_found and not sink_found and not plats_found:
            continue

        is_pipe = (
            inside_n in extracted.pipes_by_id
            or outside_n in extracted.pipes_by_id
            or (
                inside_n in extracted.connectors_by_id
                and extracted.connectors_by_id[inside_n].subkind
                in ("pipe_junction", "pipe_pump_valve")
            )
            or (
                outside_n in extracted.connectors_by_id
                and extracted.connectors_by_id[outside_n].subkind
                in ("pipe_junction", "pipe_pump_valve")
            )
        )
        cap_kind: Literal["belt", "pipe"] = "pipe" if is_pipe else "belt"

        tr_ic = local_item_map.get(inside_n) or local_item_map.get(outside_n)
        if not tr_ic and exts_found:
            tr_ic = exts_found[0].resource_class
        if tr_ic:
            item_cls, item_name, rate_unit, _, item_col, _ = _lookup_item_meta(catalog, tr_ic)
        else:
            item_cls, item_name, rate_unit, item_col = None, None, "items/min", "#94a3b8"

        flow_role: Literal["source", "sink"]
        station_bay_label: str | None = None
        if exts_found:
            flow_role = "source"
        elif sink_found:
            flow_role = "sink"
        elif facs_found:
            ofid, belt_out_flag = facs_found[0]
            other_out_items = set(
                analysis.net_item_flows.get(ofid, {}).get("max_outputs", {}).keys()
            )
            other_in_items = set(
                analysis.net_item_flows.get(ofid, {}).get("max_inputs", {}).keys()
            )
            if cap_kind == "pipe":
                if item_cls and item_cls in other_out_items and item_cls in net_in_items:
                    flow_role = "source"
                elif item_cls and item_cls in other_in_items and item_cls not in other_out_items:
                    flow_role = "sink"
                elif item_cls and item_cls in net_out_items and item_cls not in net_in_items:
                    flow_role = "sink"
                else:
                    flow_role = "source"
            else:
                flow_role = "sink" if belt_out_flag else "source"
        else:
            pid, is_load = plats_found[0]
            flow_role = "sink" if is_load else "source"

        cap_items = _collect_cap_items(inside_n, outside_n, flow_role, cap_kind, item_cls)
        is_mixed = len(cap_items) >= 2
        if cap_items:
            item_cls = cap_items[0].item_class
            item_name = cap_items[0].item_name
            item_col = cap_items[0].color
        items_joined = " + ".join(it.item_name for it in cap_items)

        label: str
        detail_str = ""

        if exts_found:
            res_lbl = items_joined if is_mixed else (item_name or exts_found[0].resource_name)
            by_bldg = Counter(e.building_name for e in exts_found)
            top_bldg, _ = by_bldg.most_common(1)[0]
            avg_clk = sum(e.clock_pct for e in exts_found) / len(exts_found)
            if len(by_bldg) == 1:
                label = f"{res_lbl}: {len(exts_found)}x {top_bldg} @ {avg_clk:.0f}%"
            else:
                label = f"{res_lbl}: {len(exts_found)}x Extractor @ {avg_clk:.0f}%"
            tot_r = sum(e.rate_per_min for e in exts_found)
            min_d = min(e.distance_m for e in exts_found)
            u_str = "m3/min" if cap_kind == "pipe" else "items/min"
            detail_str = f"{tot_r:.0f} {u_str} ({min_d:.0f}m away)"
        elif sink_found:
            if is_mixed:
                label = f"To AWESOME Sink: {items_joined}"
                detail_str = items_joined
            else:
                label = "To AWESOME Sink"
                detail_str = item_name or "Overflow"
        elif facs_found:
            ofid, _belt_out_flag = facs_found[0]
            ofac = factory_by_id.get(ofid)
            oname = ofac.name if ofac else ofid
            base_lbl = f"To {oname}" if flow_role == "sink" else f"From {oname}"
            if is_mixed:
                label = f"{base_lbl}: {items_joined}"
                detail_str = items_joined
            else:
                label = base_lbl
                detail_str = item_name or ("Pipeline" if cap_kind == "pipe" else "Conveyor")
        else:
            pid, is_load = plats_found[0]
            st_info = platform_to_station_info.get(pid)
            if st_info is not None:
                st_nm, bay_num = st_info
                plat_obj = extracted.platforms_by_id.get(pid)
                if plat_obj is not None and plat_obj.is_in_load_mode is not None:
                    mode_word = "LOAD" if plat_obj.is_in_load_mode else "UNLOAD"
                else:
                    mode_word = "LOAD" if is_load else "UNLOAD"
                station_bay_label = f"Bay {bay_num} {mode_word}"
            else:
                st_nm = "Train Station"
            base_lbl = f"To {st_nm}" if flow_role == "sink" else f"From {st_nm}"
            if station_bay_label:
                base_lbl = f"{base_lbl} ({station_bay_label})"
            if is_mixed:
                label = f"{base_lbl}: {items_joined}"
                detail_str = items_joined
            else:
                label = base_lbl
                detail_str = item_name or (
                    "Fluid Platform" if cap_kind == "pipe" else "Freight Platform"
                )

        cap_pos, cap_dir = _cap_geometry(inside_n, outside_n)
        # Deduplicate nearby caps with the same role/kind/label (wider radius for shared manifolds)
        dedup_radius = 16.0 if facs_found else 4.0
        is_dup = any(
            sig_role == flow_role
            and sig_kind == cap_kind
            and sig_lbl == label
            and math.dist(sig_pos, cap_pos) < dedup_radius
            for sig_role, sig_kind, sig_lbl, sig_pos in emitted_cap_sigs
        )
        if is_dup:
            continue
        emitted_cap_sigs.append((flow_role, cap_kind, label, cap_pos))
        cap_seq += 1
        boundary_caps.append(
            BoundaryCap3D(
                cap_id=f"cap-{cap_seq}",
                pos_m=cap_pos,
                direction=cap_dir,
                flow_role=flow_role,
                kind=cap_kind,
                item_class=item_cls,
                item_name=item_name,
                item_color=item_col,
                label=label,
                detail=detail_str,
                items=cap_items,
                is_mixed=is_mixed,
                station_bay_label=station_bay_label,
            )
        )

    # 8. Station Overlays (stations_3d) with per-bay metadata, connected splines, and visiting trains
    # Index trains_res (if provided) and extracted.trains fallback
    train_detail_by_id: dict[str, Any] = {}
    station_detail_by_id: dict[str, Any] = {}
    if trains_res is not None:
        for td in getattr(trains_res, "trains", None) or []:
            tid = str(getattr(td, "train_id", ""))
            if tid:
                train_detail_by_id[tid] = td
        for sd in getattr(trains_res, "stations", None) or []:
            sid = str(getattr(sd, "station_id", ""))
            if sid:
                station_detail_by_id[sid] = sd

    # Map vehicle actor_id -> train_id for docked detection fallback
    loco_to_train_id: dict[str, str] = {}
    visiting_by_ident: dict[str, list[StationVisitingTrain3D]] = defaultdict(list)
    for tr in extracted.trains:
        tid = short_class_name(tr.actor_id)
        for v in tr.vehicles:
            loco_to_train_id[v.actor_id] = tid
        consist_slots = [
            "L" if v.vehicle_kind == "locomotive" else "W" for v in tr.vehicles
        ]
        if tr.timetable:
            seen_idents: set[str] = set()
            for stop in tr.timetable.stops:
                ident = stop.station_identifier_path
                if ident and ident not in seen_idents:
                    seen_idents.add(ident)
                    visiting_by_ident[ident].append(
                        StationVisitingTrain3D(
                            train_id=tid,
                            train_name=tr.name,
                            is_docked=False,
                            consist_slots=consist_slots,
                        )
                    )

    # Precompute factory net live rates per item for platform bay rate allocation fallback
    fac_live_in = analysis.net_item_flows.get(factory_id, {}).get("inputs", {})
    fac_live_out = analysis.net_item_flows.get(factory_id, {}).get("outputs", {})

    # Count how many bays across this factory handle each (mode, item_class)
    bay_item_mode_counts: Counter[tuple[str, str]] = Counter()
    for st in station_objs:
        for pid in st.platform_chain:
            plat = extracted.platforms_by_id.get(pid)
            if plat is None or plat.platform_kind == "empty":
                continue
            mode_s = "load" if plat.is_in_load_mode is True else "unload"
            ic = local_item_map.get(pid)
            if ic:
                bay_item_mode_counts[(mode_s, ic)] += 1

    stations_3d: list[StationOverlay3D] = []
    for st in station_objs:
        sid = short_class_name(st.actor_id)
        term = analysis.station_terminals.get(sid)
        st_pos, st_quat = station_rel_pose.get(st.actor_id, ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]))

        # Resolve docked train ID
        docked_tid: str | None = None
        if st.docking_locomotive:
            docked_tid = loco_to_train_id.get(st.docking_locomotive)
        if docked_tid is None:
            for td in train_detail_by_id.values():
                if getattr(td, "is_docked", False) and getattr(td, "docked_station_id", None) in (
                    sid,
                    st.actor_id,
                ):
                    docked_tid = str(td.train_id)
                    break

        # Build visiting_trains list with is_docked and consist_slots
        raw_visiting = visiting_by_ident.get(st.identifier_path, [])
        visiting_list: list[StationVisitingTrain3D] = []
        seen_vtids: set[str] = set()
        for vt in raw_visiting:
            seen_vtids.add(vt.train_id)
            td = train_detail_by_id.get(vt.train_id)
            slots = list(vt.consist_slots)
            if not slots and td is not None:
                slots = [
                    "L" if getattr(v, "vehicle_kind", "") == "locomotive" else "W"
                    for v in (getattr(td, "vehicles", None) or [])
                ]
            visiting_list.append(
                StationVisitingTrain3D(
                    train_id=vt.train_id,
                    train_name=vt.train_name,
                    is_docked=(docked_tid == vt.train_id),
                    consist_slots=slots,
                )
            )
        if docked_tid and docked_tid not in seen_vtids:
            td = train_detail_by_id.get(docked_tid)
            t_name = str(getattr(td, "name", docked_tid)) if td is not None else docked_tid
            slots = (
                [
                    "L" if getattr(v, "vehicle_kind", "") == "locomotive" else "W"
                    for v in (getattr(td, "vehicles", None) or [])
                ]
                if td is not None
                else []
            )
            visiting_list.append(
                StationVisitingTrain3D(
                    train_id=docked_tid,
                    train_name=t_name,
                    is_docked=True,
                    consist_slots=slots,
                )
            )

        # Platform delta_rate lookup from trains_res if available
        sd = station_detail_by_id.get(sid)
        plat_delta_by_id: dict[str, float] = {}
        if sd is not None:
            for pbd in getattr(sd, "platforms", None) or []:
                dr = getattr(pbd, "delta_rate_per_min", None)
                if dr is not None and dr > 0.0:
                    plat_delta_by_id[str(pbd.actor_id)] = float(dr)

        bays_3d: list[StationBay3D] = []
        chip_by_bay = {c.bay_index: c for c in (term.bay_strip if term else [])}
        for bay_idx, pid in enumerate(st.platform_chain, start=1):
            plat = extracted.platforms_by_id.get(pid)
            if plat is None:
                continue
            p_pos, p_quat = platform_rel_pose.get(pid, (st_pos, st_quat))
            kind: Literal["freight", "fluid", "empty"] = (
                "fluid" if plat.platform_kind == "liquid" else plat.platform_kind
            )
            mode: Literal["load", "unload", "empty"] = (
                "empty"
                if (kind == "empty" or plat.is_in_load_mode is None)
                else ("load" if plat.is_in_load_mode else "unload")
            )

            # Find directly connected splines (and lifts) attached to this platform
            conn_splines: list[str] = []
            max_rate = 0.0
            for nb in sorted(full_adj.get(pid, ())):
                if nb in spline_by_id:
                    conn_splines.append(nb)
                    max_rate += spline_by_id[nb].max_rate
                elif nb in lift_by_id:
                    conn_splines.append(nb)
                    max_rate += lift_by_id[nb].max_rate

            # Resolve item class, name, color
            chip = chip_by_bay.get(bay_idx)
            ic = (chip.item_class if chip else None) or local_item_map.get(pid)
            if not ic:
                for csid in conn_splines:
                    tr_c = local_item_map.get(csid)
                    if tr_c:
                        ic = tr_c
                        break
            if ic:
                item_cls, item_name, _, _, item_col, _ = _lookup_item_meta(catalog, ic)
            else:
                item_cls, item_name, item_col = None, None, None

            fill_pct = chip.fill_pct if chip is not None else compute_platform_fill_pct(plat, catalog)

            # Live rate: prefer trains_res delta_rate_per_min, else factory net live flow share
            live_rate = plat_delta_by_id.get(pid, 0.0)
            if live_rate <= 0.0 and item_cls and mode in ("load", "unload"):
                net_map = fac_live_out if mode == "load" else fac_live_in
                fac_rate = float(net_map.get(item_cls, 0.0))
                if fac_rate > 0.0:
                    denom = max(1, bay_item_mode_counts.get((mode, item_cls), 1))
                    live_rate = fac_rate / denom
                    if max_rate > 0.0:
                        live_rate = min(live_rate, max_rate)

            bays_3d.append(
                StationBay3D(
                    platform_id=pid,
                    bay_index=bay_idx,
                    kind=kind,
                    mode=mode,
                    item_class=item_cls,
                    item_name=item_name,
                    item_color=item_col,
                    fill_pct=round(fill_pct, 1),
                    live_rate_per_min=round(live_rate, 2),
                    max_rate_per_min=round(max_rate, 2),
                    pos_m=p_pos,
                    quat=p_quat,
                    connected_spline_ids=conn_splines,
                )
            )

        if term is not None:
            raw_name = term.raw_name
            concise_label = term.concise_label
            phys_dir = term.physical_direction
            dir_mismatch = term.direction_mismatch
        else:
            raw_name = st.name
            phys_dir = compute_physical_direction([])
            dir_mismatch = compute_direction_mismatch(st.name, phys_dir)
            concise_label = build_concise_station_label([], phys_dir)

        active_bays = [b for b in bays_3d if b.kind != "empty"]
        has_fluid_bay = any(b.kind == "fluid" for b in active_bays)
        has_solid_bay = any(b.kind == "freight" for b in active_bays)
        st_rate_unit: Literal["items/min", "m3/min", "mixed"] | None
        if has_fluid_bay and has_solid_bay:
            st_rate_unit = "mixed"
        elif has_fluid_bay:
            st_rate_unit = "m3/min"
        elif has_solid_bay:
            st_rate_unit = "items/min"
        else:
            st_rate_unit = None

        stations_3d.append(
            StationOverlay3D(
                station_id=sid,
                raw_name=raw_name,
                concise_label=concise_label,
                physical_direction=phys_dir,
                direction_mismatch=dir_mismatch,
                pos_m=st_pos,
                quat=st_quat,
                total_live_rate_per_min=round(sum(b.live_rate_per_min for b in bays_3d), 2),
                rate_unit=st_rate_unit,
                docked_train_id=docked_tid,
                visiting_trains=visiting_list,
                bays=bays_3d,
            )
        )

    # 9. Recipe Banks (spatially cluster adjacent machines on same floor running same recipe)
    recipe_banks: list[RecipeBank3D] = []
    bank_groups: dict[tuple[int, str, str | None], list[tuple[MachineDetail, BuildingInstance3D]]] = (
        defaultdict(list)
    )
    for md in factory.machines:
        inst = instance_by_actor.get(md.actor_id)
        if inst is None:
            continue
        bank_groups[(inst.floor_index, md.building_class, md.recipe_class)].append((md, inst))

    bank_seq = 0
    for (fl_idx, bldg_cls, rec_cls), pairs in sorted(
        bank_groups.items(), key=lambda kv: (kv[0][0], -len(kv[1]), kv[0][1], kv[0][2] or "")
    ):
        # Spatial clustering in Three.js XZ plane (45m threshold merges full rows)
        n_items = len(pairs)
        visited_idx: set[int] = set()
        for start_i in range(n_items):
            if start_i in visited_idx:
                continue
            cluster_indices: list[int] = []
            sq: deque[int] = deque([start_i])
            visited_idx.add(start_i)
            while sq:
                ci = sq.popleft()
                cluster_indices.append(ci)
                c_pos = pairs[ci][1].pos_m
                for j in range(n_items):
                    if j in visited_idx:
                        continue
                    j_pos = pairs[j][1].pos_m
                    if math.hypot(c_pos[0] - j_pos[0], c_pos[2] - j_pos[2]) <= 45.0:
                        visited_idx.add(j)
                        sq.append(j)

            cluster_mds = [pairs[i][0] for i in cluster_indices]
            cluster_insts = [pairs[i][1] for i in cluster_indices]
            health_s, _flags, avg_eff, _act = _rollup_factory_health(cluster_mds)

            mean_x = sum(i.pos_m[0] for i in cluster_insts) / len(cluster_insts)
            mean_z = sum(i.pos_m[2] for i in cluster_insts) / len(cluster_insts)
            top_y = max(i.pos_m[1] + i.size_m[1] for i in cluster_insts) + 2.5

            in_agg: dict[str, list[Any]] = {}
            out_agg: dict[str, list[Any]] = {}
            for inst in cluster_insts:
                for io in inst.inputs_io:
                    unit_s = "m3/min" if io.is_fluid else "items/min"
                    if io.item_class not in in_agg:
                        in_agg[io.item_class] = [0.0, 0.0, io.item_name, unit_s]
                    in_agg[io.item_class][0] += io.live_per_min
                    in_agg[io.item_class][1] += io.max_per_min
                for io in inst.outputs_io:
                    unit_s = "m3/min" if io.is_fluid else "items/min"
                    if io.item_class not in out_agg:
                        out_agg[io.item_class] = [0.0, 0.0, io.item_name, unit_s]
                    out_agg[io.item_class][0] += io.live_per_min
                    out_agg[io.item_class][1] += io.max_per_min

            in_rates = {k: (v[0], v[1], v[2], v[3]) for k, v in in_agg.items()}
            out_rates = {k: (v[0], v[1], v[2], v[3]) for k, v in out_agg.items()}

            out_cls = next((i.output_item_class for i in cluster_insts if i.output_item_class), None)
            out_col = next((i.output_item_color for i in cluster_insts if i.output_item_color), None)

            b_name = cluster_mds[0].building_name
            r_name = cluster_mds[0].recipe_name or b_name
            bank_seq += 1
            recipe_banks.append(
                RecipeBank3D(
                    bank_id=f"bank-f{fl_idx}-{_slugify(r_name, 18)}-{bank_seq}",
                    floor_index=fl_idx,
                    building_name=b_name,
                    recipe_name=r_name,
                    machine_count=len(cluster_mds),
                    avg_efficiency=avg_eff,
                    health_status=health_s,
                    pos_m=[round(mean_x, 2), round(top_y, 2), round(mean_z, 2)],
                    input_summary=_format_rate_summary(in_rates),
                    output_summary=_format_rate_summary(out_rates),
                    output_item_class=out_cls,
                    output_item_color=out_col,
                )
            )

    if not math.isfinite(min_x):
        bounds_m = Bounds3D(
            min_x=-10.0, min_y=0.0, min_z=-10.0, max_x=10.0, max_y=10.0, max_z=10.0
        )
    else:
        bounds_m = Bounds3D(
            min_x=round(min_x, 2),
            min_y=round(min_y, 2),
            min_z=round(min_z, 2),
            max_x=round(max_x, 2),
            max_y=round(max_y, 2),
            max_z=round(max_z, 2),
        )

    # 10. Diagnostic 3D Fix Overlays (Fluid sloshing / Mk.1 bottleneck / headlift / isolated generators)
    from app.analysis.fluid_diagnostics import (
        analyze_fluid_and_power_diagnostics,
        build_fix_overlays_for_factory,
    )

    pwr_res = power_result
    if pwr_res is None:
        from app.analysis.power import analyze_power

        pwr_res = analyze_power(
            world,
            catalog,
            snapshot_id=snapshot_id,
            factories_result=analysis,
            buildings=extracted.buildings,
        )

    diag_res = analyze_fluid_and_power_diagnostics(analysis, pwr_res, catalog=catalog)
    fix_overlays = build_fix_overlays_for_factory(
        diag_res,
        factory_id,
        origin_m,
        world=world,
        extracted=extracted,
        power_result=pwr_res,
        spline_ids_in_layout=set(spline_by_id.keys()),
        instance_ids_in_layout=set(instance_by_actor.keys()),
    )

    return FactoryLayout3D(
        snapshot_id=snapshot_id,
        factory_id=factory.factory_id,
        factory_name=factory.name,
        origin_m=origin_m,
        bounds_m=bounds_m,
        floors=floors,
        instances=instances,
        splines=splines,
        lifts=lifts,
        item_legend=sorted(legend_items.values(), key=lambda x: x.display_name),
        stations_3d=stations_3d,
        recipe_banks=recipe_banks,
        boundary_caps=boundary_caps,
        fix_overlays=fix_overlays,
    )


# ---------------------------------------------------------------------------
# Public 2D Logical Flow DAG Builder
# ---------------------------------------------------------------------------


def build_factory_flow2d(
    world: SaveWorld,
    catalog: GameCatalog,
    factory_id: str,
    analysis: FactoryAnalysisResult,
    *,
    snapshot_id: int = 0,
) -> FactoryFlow2D:
    """Aggregate identical recipe stages into a Dagre-ready directed 2D flow DAG."""
    factory = analysis.get_factory(factory_id)
    if factory is None:
        raise KeyError(f"Factory not found: {factory_id}")

    extracted = _ensure_extracted(world, analysis)
    member_ids = set(analysis.factory_members.get(factory_id, set()))

    nodes: list[Flow2DNode] = []
    edges: list[Flow2DEdge] = []
    edge_counter = 0

    def _add_edge(
        src: str,
        dst: str,
        item_class: str,
        theo_rate: float,
        live_rate: float,
        *,
        inferred: bool = True,
    ) -> None:
        nonlocal edge_counter
        if src == dst or (theo_rate <= 0.01 and live_rate <= 0.01):
            return
        short, display, rate_unit, _inv_unit, color, _stack = _lookup_item_meta(catalog, item_class)
        edge_counter += 1
        edges.append(
            Flow2DEdge(
                id=f"e-{edge_counter}",
                source=src,
                target=dst,
                item_class=short,
                item_name=display,
                color=color,
                unit=rate_unit,
                theoretical_rate_per_min=round(theo_rate, 2),
                live_rate_per_min=round(live_rate, 2),
                inferred=inferred,
            )
        )

    stage_prod_theo: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stage_prod_live: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stage_cons_theo: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stage_cons_live: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    used_node_ids: set[str] = set()
    extractor_node_ids: set[str] = set()

    # 1. Attached extractors as left-hand source nodes feeding the first recipe stage
    attached_exts = list(
        factory.extractors or analysis.factory_extractors.get(factory_id, [])
    )
    if attached_exts:
        ext_by_res: dict[str, list[FactoryExtractorDetail]] = defaultdict(list)
        for ext in attached_exts:
            if ext.resource_class:
                ext_by_res[ext.resource_class].append(ext)
        for rc, exts in sorted(ext_by_res.items()):
            short, display, _ru, _iu, _col, _st = _lookup_item_meta(catalog, rc)
            nid = f"ext-{_slugify(short, 24)}"
            used_node_ids.add(nid)
            extractor_node_ids.add(nid)
            theo = sum(e.rate_per_min for e in exts)
            live = sum(e.rate_per_min * (e.live_efficiency / 100.0) for e in exts)
            avg_eff = round(sum(e.live_efficiency for e in exts) / len(exts), 1)
            power_mw = round(sum(e.power_mw for e in exts), 2)
            by_bldg = Counter(e.building_name for e in exts)
            bldg_lbl = by_bldg.most_common(1)[0][0]
            if len(by_bldg) == 1:
                bldg_summary = f"{len(exts)}x {bldg_lbl}"
            else:
                bldg_summary = " + ".join(
                    f"{cnt}x {nm}" for nm, cnt in by_bldg.most_common()
                )
            shared_tag = " (Shared)" if any(e.shared_factory_count > 1 for e in exts) else ""
            # Health rollup for extractor group
            if any(e.health_status == "unpowered" for e in exts):
                ext_h: FactoryHealthStatus = "unpowered"
            elif avg_eff >= 90.0:
                ext_h = "healthy"
            elif avg_eff >= 50.0:
                ext_h = "degraded"
            else:
                ext_h = "warning"
            stage_prod_theo[nid][short] = max(theo, 0.1)
            stage_prod_live[nid][short] = live
            nodes.append(
                Flow2DNode(
                    id=nid,
                    label=f"{display} ({bldg_summary}{shared_tag})",
                    kind="input",
                    building_name=bldg_lbl,
                    machine_count=len(exts),
                    avg_efficiency=avg_eff,
                    health_status=ext_h,
                    power_mw=power_mw,
                    theoretical_rate_per_min=round(theo, 2),
                    live_rate_per_min=round(live, 2),
                )
            )
    else:
        # Fallback to member extractors if post-clustering list was empty
        local_extractors = [
            extracted.buildings_by_id[aid]
            for aid in member_ids
            if aid in extracted.buildings_by_id
            and extracted.buildings_by_id[aid].category == "extractor"
        ]
        ext_by_item: dict[str, list[FactoryBuildingData]] = defaultdict(list)
        for ext in local_extractors:
            item = ext.output_inventory[0].item_short_class if ext.output_inventory else None
            if not item and ext.short_class == "Build_WaterPump_C":
                item = "Desc_Water_C"
            elif not item and ext.short_class == "Build_OilPump_C":
                item = "Desc_LiquidOil_C"
            if item:
                ext_by_item[item].append(ext)
        node_lookup = load_resource_node_lookup()
        res_nodes = list(getattr(extracted, "resource_nodes", None) or [])
        for ic, exts in sorted(ext_by_item.items()):
            nid = f"ext-{_slugify(ic, 24)}"
            used_node_ids.add(nid)
            extractor_node_ids.add(nid)
            short, display, _ru, _iu, _col, _st = _lookup_item_meta(catalog, ic)
            theo = 0.0
            live = 0.0
            effs: list[float] = []
            for e in exts:
                base_rate, is_fl = _extractor_base_rate(e.short_class, catalog)
                if base_rate <= 0.0:
                    bmeta = catalog.buildings.get(e.short_class, {})
                    raw_base = float(bmeta.get("base_rate_per_min", 120.0) or 120.0)
                    base_rate = (
                        raw_base / 1000.0
                        if (is_fl or catalog.is_fluid(short) or raw_base > 1000.0)
                        else raw_base
                    )
                purity_mult = 1.0
                if e.short_class != "Build_WaterPump_C" and res_nodes:
                    ex, ey, ez = unreal_cm_to_m(e.pos_cm)
                    best_rn = None
                    best_d = 25.0
                    for rn in res_nodes:
                        rx, ry, rz = unreal_cm_to_m(rn.pos_cm)
                        d = math.sqrt((ex - rx) ** 2 + (ey - ry) ** 2 + (ez - rz) ** 2)
                        if d < best_d:
                            best_d = d
                            best_rn = rn
                    if best_rn is not None:
                        l_entry = _lookup_node_entry(node_lookup, best_rn.actor_id)
                        raw_p = (l_entry.get("purity") if l_entry else None) or best_rn.purity_override
                        norm_p = _normalize_purity(raw_p)
                        purity_mult = PURITY_MULTIPLIERS.get(norm_p, 1.0)
                rate_cap = 600.0 if (is_fl or catalog.is_fluid(short)) else 1200.0
                e_theo = (
                    0.0
                    if e.is_production_paused
                    else min(rate_cap, base_rate * purity_mult * max(0.0, float(e.current_potential)))
                )
                e_eff = _compute_efficiency_5m(e)
                effs.append(e_eff)
                theo += e_theo
                live += e_theo * (e_eff / 100.0)
            avg_eff = round(sum(effs) / len(effs), 1) if effs else 0.0
            if avg_eff >= 90.0:
                ext_h: FactoryHealthStatus = "healthy"
            elif avg_eff >= 50.0:
                ext_h = "degraded"
            else:
                ext_h = "warning"
            stage_prod_theo[nid][short] = theo
            stage_prod_live[nid][short] = live
            nodes.append(
                Flow2DNode(
                    id=nid,
                    label=f"{display} (Local Extraction)",
                    kind="input",
                    building_name=_lookup_building_name(catalog, exts[0].short_class),
                    machine_count=len(exts),
                    avg_efficiency=avg_eff,
                    health_status=ext_h,
                    power_mw=0.0,
                    theoretical_rate_per_min=round(theo, 2),
                    live_rate_per_min=round(live, 2),
                )
            )

    # 2. Group factory machines into recipe stages: (recipe_class, building_class)
    stage_machines: dict[tuple[str | None, str], list[MachineDetail]] = defaultdict(list)
    for m in factory.machines:
        stage_machines[(m.recipe_class, m.building_class)].append(m)

    stage_id_by_key: dict[tuple[str | None, str], str] = {}
    for (rec_cls, bldg_cls), grp in sorted(
        stage_machines.items(), key=lambda kv: (-len(kv[1]), kv[0][1], kv[0][0] or "")
    ):
        base_id = f"stage-{_slugify((rec_cls or bldg_cls).replace('Recipe_', '').replace('Build_', '').replace('_C', ''), 28)}"
        sid = base_id
        n = 2
        while sid in used_node_ids:
            sid = f"{base_id}-{n}"
            n += 1
        used_node_ids.add(sid)
        stage_id_by_key[(rec_cls, bldg_cls)] = sid

        rec = _lookup_recipe(catalog, rec_cls)
        bldg_name = grp[0].building_name
        label = grp[0].recipe_name or bldg_name
        health, _flags, avg_eff, _active = _rollup_factory_health(grp)
        power_mw = round(sum(m.power_mw for m in grp), 2)

        for m in grp:
            if m.is_paused:
                continue
            clock_ratio = m.clock_pct / 100.0
            boost = max(1.0, m.production_boost_pct / 100.0)
            eff_ratio = m.efficiency_5m / 100.0
            if rec:
                for p in rec.get("products", []):
                    ic = short_class_name(str(p.get("item_class", "")))
                    rate = float(p.get("per_min", 0.0)) * clock_ratio * boost
                    if ic and rate > 0:
                        stage_prod_theo[sid][ic] += rate
                        stage_prod_live[sid][ic] += rate * eff_ratio
                for ing in rec.get("ingredients", []):
                    ic = short_class_name(str(ing.get("item_class", "")))
                    rate = float(ing.get("per_min", 0.0)) * clock_ratio
                    if ic and rate > 0:
                        stage_cons_theo[sid][ic] += rate
                        stage_cons_live[sid][ic] += rate * eff_ratio
            else:
                b_raw = extracted.buildings_by_id.get(m.actor_id)
                if b_raw and b_raw.category == "generator":
                    rated_mw = _compute_generator_rated_mw(b_raw, catalog)
                    if rated_mw <= 0.0:
                        pinfo = extracted.power_info_by_outer.get(b_raw.actor_id)
                        if pinfo is not None:
                            rated_mw = max(
                                float(getattr(pinfo, "base_production", 0.0) or 0.0),
                                float(getattr(pinfo, "dynamic_production_capacity", 0.0) or 0.0),
                            )
                    is_active_gen = m.is_producing or m.health_status == "healthy"
                    gen_eff = (
                        eff_ratio
                        if eff_ratio > 0.0
                        else (1.0 if is_active_gen else 0.0)
                    )
                    fuel_short = (
                        short_class_name(b_raw.current_fuel_class)
                        if b_raw.current_fuel_class
                        else ""
                    )
                    if not fuel_short:
                        for inv in b_raw.input_inventory:
                            if inv.item_short_class and inv.item_short_class != "Desc_Water_C":
                                fuel_short = inv.item_short_class
                                break
                    if fuel_short and rated_mw > 0.0:
                        rate = _estimate_generator_fuel_demand_per_min(
                            b_raw, catalog, fuel_short, rated_mw
                        )
                        if rate > 0.0:
                            stage_cons_theo[sid][fuel_short] += rate
                            if is_active_gen:
                                stage_cons_live[sid][fuel_short] += rate * gen_eff
                    water_base = GENERATOR_SUPPLEMENTAL_WATER_M3_MIN.get(b_raw.short_class, 0.0)
                    if water_base > 0.0 and clock_ratio > 0.0:
                        w_rate = water_base * clock_ratio
                        stage_cons_theo[sid]["Desc_Water_C"] += w_rate
                        if is_active_gen:
                            stage_cons_live[sid]["Desc_Water_C"] += w_rate * gen_eff

        primary_theo = max(stage_prod_theo[sid].values(), default=0.0)
        primary_live = max(stage_prod_live[sid].values(), default=0.0)
        if primary_theo <= 0.0 and stage_cons_theo[sid]:
            non_water = {k: v for k, v in stage_cons_theo[sid].items() if k != "Desc_Water_C"}
            pick_key = (
                max(non_water, key=lambda k: non_water[k])
                if non_water
                else max(stage_cons_theo[sid], key=lambda k: stage_cons_theo[sid][k])
            )
            primary_theo = stage_cons_theo[sid][pick_key]
            primary_live = stage_cons_live[sid].get(pick_key, 0.0)
        nodes.append(
            Flow2DNode(
                id=sid,
                label=label,
                kind="recipe_stage",
                building_name=bldg_name,
                machine_count=len(grp),
                avg_efficiency=avg_eff,
                health_status=health,
                power_mw=power_mw,
                theoretical_rate_per_min=round(primary_theo, 2),
                live_rate_per_min=round(primary_live, 2),
            )
        )

    # 3. Inspect serving stations (load vs unload) & local sinks/storage for boundary node kinds
    serving_st_ids = list(analysis.factory_stations.get(factory_id, factory.serving_stations))
    unload_station_items: dict[str, str] = {}
    load_station_items: dict[str, str] = {}
    has_unload_station = False
    has_load_station = False

    for sid in serving_st_ids:
        st = extracted.stations_by_id.get(sid)
        if not st:
            continue
        for pid in st.platform_chain:
            plat = extracted.platforms_by_id.get(pid)
            if not plat or plat.platform_kind == "empty":
                continue
            if plat.is_in_load_mode is False:
                has_unload_station = True
                for inv in plat.inventory:
                    unload_station_items.setdefault(inv.item_short_class, st.name)
            elif plat.is_in_load_mode is True:
                has_load_station = True
                for inv in plat.inventory:
                    load_station_items.setdefault(inv.item_short_class, st.name)

    has_sink = any(
        aid in extracted.buildings_by_id and extracted.buildings_by_id[aid].category == "sink"
        for aid in member_ids
    )
    has_storage = any(
        aid in extracted.buildings_by_id
        and extracted.buildings_by_id[aid].category in ("storage", "fluid_buffer")
        for aid in member_ids
    )

    # 4. Connect internal producers (including extractors) -> consumers, and add External nodes
    all_items_in_factory: set[str] = set()
    for m in stage_prod_theo.values():
        all_items_in_factory.update(m.keys())
    for m in stage_cons_theo.values():
        all_items_in_factory.update(m.keys())

    for ic in sorted(all_items_in_factory):
        producers = [
            (sid, stage_prod_theo[sid][ic], stage_prod_live[sid][ic])
            for sid in stage_prod_theo
            if stage_prod_theo[sid].get(ic, 0.0) > 0.01
        ]
        recipe_producers = [p for p in producers if p[0] not in extractor_node_ids]
        consumers = [
            (sid, stage_cons_theo[sid][ic], stage_cons_live[sid][ic])
            for sid in stage_cons_theo
            if stage_cons_theo[sid].get(ic, 0.0) > 0.01
        ]
        tot_prod_theo = sum(r for _, r, _ in producers)
        tot_prod_live = sum(r for _, _, r in producers)
        tot_recipe_prod_theo = sum(r for _, r, _ in recipe_producers)
        tot_recipe_prod_live = sum(r for _, _, r in recipe_producers)
        tot_cons_theo = sum(r for _, r, _ in consumers)
        tot_cons_live = sum(r for _, _, r in consumers)

        # Internal stage-to-stage (and extractor-to-stage) edges
        if producers and consumers:
            internal_theo = min(tot_prod_theo, tot_cons_theo)
            internal_live = min(tot_prod_live, tot_cons_live)
            for psid, p_theo, _p_live in producers:
                p_share = p_theo / tot_prod_theo if tot_prod_theo > 0 else 0.0
                for csid, c_theo, _c_live in consumers:
                    if psid == csid:
                        continue
                    c_share = c_theo / tot_cons_theo if tot_cons_theo > 0 else 0.0
                    _add_edge(
                        psid,
                        csid,
                        ic,
                        internal_theo * p_share * c_share,
                        internal_live * p_share * c_share,
                        inferred=True,
                    )

        # Net external input node -> consuming stages (only when extractors + stages don't cover demand)
        if tot_cons_theo - tot_prod_theo > 0.05:
            net_in_theo = tot_cons_theo - tot_prod_theo
            net_in_live = max(0.0, tot_cons_live - tot_prod_live)
            short, display, _ru, _iu, _col, _st = _lookup_item_meta(catalog, ic)
            in_nid = f"in-{_slugify(short, 24)}"
            if in_nid not in used_node_ids:
                used_node_ids.add(in_nid)
                st_name = unload_station_items.get(short)
                is_train_in = st_name is not None or has_unload_station
                nodes.append(
                    Flow2DNode(
                        id=in_nid,
                        label=(
                            f"{display} ({st_name})"
                            if st_name
                            else (f"{display} (Train In)" if is_train_in else f"{display} (External In)")
                        ),
                        kind="station" if st_name else "input",
                        building_name="Freight Platform" if is_train_in else "External Input",
                        machine_count=1,
                        avg_efficiency=(
                            round((net_in_live / net_in_theo) * 100.0, 1)
                            if net_in_theo > 0
                            else 0.0
                        ),
                        health_status="healthy",
                        power_mw=0.0,
                        theoretical_rate_per_min=round(net_in_theo, 2),
                        live_rate_per_min=round(net_in_live, 2),
                    )
                )
            for csid, c_theo, _c_live in consumers:
                share = c_theo / tot_cons_theo if tot_cons_theo > 0 else 0.0
                _add_edge(in_nid, csid, short, net_in_theo * share, net_in_live * share, inferred=True)

        # Producing recipe stages -> Net external output / station / sink / storage node
        # Exclude extractor surplus so overbuilt/shared extractors do not emit fake factory outputs.
        if recipe_producers and tot_recipe_prod_theo - tot_cons_theo > 0.05:
            net_out_theo = tot_recipe_prod_theo - tot_cons_theo
            net_out_live = max(0.0, tot_recipe_prod_live - tot_cons_live)
            short, display, _ru, _iu, _col, _st = _lookup_item_meta(catalog, ic)
            out_nid = f"out-{_slugify(short, 24)}"
            if out_nid not in used_node_ids:
                used_node_ids.add(out_nid)
                st_name = load_station_items.get(short)
                out_kind: Literal["output", "sink", "station", "storage"]
                if st_name or has_load_station:
                    out_kind = "station"
                    out_bname = "Train Station"
                    out_label = f"{display} -> {st_name}" if st_name else f"{display} (Train Out)"
                elif has_sink and short in ("Desc_PolymerResin_C", "Desc_PetroleumCoke_C"):
                    out_kind = "sink"
                    out_bname = "AWESOME Sink"
                    out_label = f"{display} (AWESOME Sink)"
                elif has_storage:
                    out_kind = "storage"
                    out_bname = "Storage Container"
                    out_label = f"{display} (Storage)"
                else:
                    out_kind = "output"
                    out_bname = "Factory Output"
                    out_label = f"{display} (Output)"

                nodes.append(
                    Flow2DNode(
                        id=out_nid,
                        label=out_label,
                        kind=out_kind,
                        building_name=out_bname,
                        machine_count=1,
                        avg_efficiency=(
                            round((net_out_live / net_out_theo) * 100.0, 1)
                            if net_out_theo > 0
                            else 0.0
                        ),
                        health_status="healthy",
                        power_mw=0.0,
                        theoretical_rate_per_min=round(net_out_theo, 2),
                        live_rate_per_min=round(net_out_live, 2),
                    )
                )
            for psid, p_theo, _p_live in recipe_producers:
                share = p_theo / tot_recipe_prod_theo if tot_recipe_prod_theo > 0 else 0.0
                _add_edge(
                    psid, out_nid, short, net_out_theo * share, net_out_live * share, inferred=True
                )

    return FactoryFlow2D(
        snapshot_id=snapshot_id,
        factory_id=factory.factory_id,
        factory_name=factory.name,
        nodes=nodes,
        edges=edges,
    )


__all__ = [
    "DEFAULT_BUILDING_SPECS_PATH",
    "FactoryFlow2DResponse",
    "FactoryLayout3DResponse",
    "build_factory_flow2d",
    "build_factory_layout3d",
    "load_building_specs_3d",
]
