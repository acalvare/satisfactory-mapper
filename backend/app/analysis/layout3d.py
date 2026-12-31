"""3D factory layout synthesis (floors, InstancedMesh instances, Hermite splines, lifts)
and 2D logical recipe-stage DAG builder.

Implements Section 4.3 of the Satisfactory Mapper architecture plan:
- Synthesizes floor slabs (`floors[]`) from a machine-height Z histogram without
  decoding `FGLightweightBuildableSubsystem`.
- Transforms all machines, logistics buildings, storage, fluid buffers, and train
  platforms/stations via Unreal-to-Three.js helpers (`pos = (x, z, y) / 100`,
  `quat = (-qx, -qz, -qy, qw)`) relative to the factory origin, with approximate
  3D dimensions `(width_m, height_m, length_m)` from `building_specs_3d.json`.
- Emits actor-local float64 `mSplineData` converted to Three.js cubic Hermite
  control points (`pos_m`, `arrive_tangent_m`, `leave_tangent_m`) for belts and
  pipes, and bottom-to-top paths from `mTopTransform` for conveyor lifts.
- Aggregates identical recipe stages into a Dagre-ready directed 2D flow DAG
  showing theoretical vs. live throughput rates.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Literal

from app.analysis.factories import (
    ExtractedWorldCache,
    FactoryAnalysisResult,
    _lookup_building_name,
    _lookup_item_meta,
    _lookup_recipe,
    _rollup_factory_health,
    _slugify,
)
from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    BeltData,
    FactoryBuildingData,
    LiftData,
    PipeData,
    TrainPlatformData,
    TrainStationData,
    extract_belts,
    extract_factory_buildings,
    extract_factory_connections,
    extract_lifts,
    extract_pipe_connections,
    extract_pipe_networks,
    extract_pipes,
    extract_power_info,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
    local_to_world_three,
    quat_rotate_vec,
    short_class_name,
    unreal_cm_to_m,
    unreal_to_three_pos,
    unreal_to_three_quat,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    Bounds3D,
    BuildingInstance3D,
    FactoryDetail,
    FactoryFlow2D,
    FactoryHealthStatus,
    FactoryLayout3D,
    FloorLevel3D,
    Flow2DEdge,
    Flow2DNode,
    ItemColorLegend,
    LiftFlow3D,
    MachineDetail,
    SplineControlPoint3D,
    SplineFlow3D,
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
}

_DEFAULT_UNTRACED_COLOR = "#64748b"


def load_building_specs_3d(path: Path | None = None) -> dict[str, Any]:
    """Load building_specs_3d.json from disk."""
    target = path or DEFAULT_BUILDING_SPECS_PATH
    if not target.is_file():
        return {"category_defaults": {}, "buildings": {}}
    return json.loads(target.read_text(encoding="utf-8"))


def _ensure_extracted(world: SaveWorld, analysis: FactoryAnalysisResult) -> ExtractedWorldCache:
    if analysis.extracted is not None:
        return analysis.extracted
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
    cache = ExtractedWorldCache(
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
    """Cluster machine Unreal Z heights (meters) into discrete floor slabs.

    Returns:
        floors_world: sorted list of (floor_world_z_m, machine_count)
        base_z_m: lowest floor world Z in meters (used as origin_m.z)
    """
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
        # Median Z snapped to 0.5m gives clean foundation elevations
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
) -> FactoryLayout3D:
    """Build a compact Three.js-ready 3D layout payload for one factory."""
    factory = analysis.get_factory(factory_id)
    if factory is None:
        raise KeyError(f"Factory not found: {factory_id}")

    extracted = _ensure_extracted(world, analysis)
    specs = building_specs or load_building_specs_3d()
    member_ids = set(analysis.factory_members.get(factory_id, set()))
    machine_detail_by_id: dict[str, MachineDetail] = {m.actor_id: m for m in factory.machines}
    member_ids.update(machine_detail_by_id.keys())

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

    # Collect all factory building actors (machines + logistics + storage + extractors + sinks)
    factory_bldgs: list[FactoryBuildingData] = [
        extracted.buildings_by_id[aid]
        for aid in sorted(member_ids)
        if aid in extracted.buildings_by_id
    ]

    # 1. Machine-height Z histogram to synthesize floor slabs
    floor_seed_zs = [
        b.pos_cm[2] / 100.0
        for b in factory_bldgs
        if b.category in ("production", "generator", "extractor", "storage", "fluid_buffer")
    ]
    if not floor_seed_zs:
        floor_seed_zs = [b.pos_cm[2] / 100.0 for b in factory_bldgs]
    floors_world, base_z_m = _synthesize_floors(floor_seed_zs)

    # Compute origin in Unreal meters (centroid X/Y of core machines, Z = base floor)
    core_for_origin = [
        b for b in factory_bldgs if b.category in ("production", "generator")
    ] or factory_bldgs
    if core_for_origin:
        orig_ux = sum(b.pos_cm[0] for b in core_for_origin) / len(core_for_origin) / 100.0
        orig_uy = sum(b.pos_cm[1] for b in core_for_origin) / len(core_for_origin) / 100.0
    else:
        orig_ux = factory.centroid_m.x
        orig_uy = factory.centroid_m.y

    origin_m = Vec3M(x=round(orig_ux, 2), y=round(orig_uy, 2), z=round(base_z_m, 2))
    # Origin in Three.js meters: (unreal_x, unreal_z, unreal_y)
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

    def _expand_bounds(px: float, py: float, pz: float, pad_x: float = 0.0, pad_y: float = 0.0, pad_z: float = 0.0) -> None:
        nonlocal min_x, min_y, min_z, max_x, max_y, max_z
        min_x = min(min_x, px - pad_x)
        max_x = max(max_x, px + pad_x)
        min_y = min(min_y, py)
        max_y = max(max_y, py + pad_y)
        min_z = min(min_z, pz - pad_z)
        max_z = max(max_z, pz + pad_z)

    # 2. Build BuildingInstance3D entries for buildings, stations, and platforms
    instances: list[BuildingInstance3D] = []

    for b in factory_bldgs:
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

        instances.append(
            BuildingInstance3D(
                actor_id=b.actor_id,
                building_class=b.short_class,
                building_name=md.building_name if md else _lookup_building_name(catalog, b.short_class),
                category=spec_cat,
                pos_m=_round3(rel_pos),
                quat=_round4(tquat),
                size_m=size_m,
                floor_index=floor_idx,
                health_status=md.health_status if md else "healthy",
                inferred_flags=list(md.inferred_flags) if md else [],
                recipe_name=md.recipe_name if md else None,
                clock_pct=md.clock_pct if md else round(b.current_potential * 100.0, 2),
                somersloop_count=md.somersloop_count if md else 0,
                power_mw=md.power_mw if md else 0.0,
                efficiency_5m=md.efficiency_5m if md else 0.0,
            )
        )
        _expand_bounds(
            rel_pos[0], rel_pos[1], rel_pos[2], size_m[0] * 0.5, size_m[1], size_m[2] * 0.5
        )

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
        instances.append(
            BuildingInstance3D(
                actor_id=st.actor_id,
                building_class="Build_TrainStation_C",
                building_name=f"Train Station: {st.name}",
                category=spec_cat,
                pos_m=_round3(rel_pos),
                quat=_round4(tquat),
                size_m=size_m,
                floor_index=floor_idx,
                health_status="healthy",
            )
        )
        _expand_bounds(
            rel_pos[0], rel_pos[1], rel_pos[2], size_m[0] * 0.5, size_m[1], size_m[2] * 0.5
        )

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
            "LOAD" if plat.is_in_load_mode is True else ("UNLOAD" if plat.is_in_load_mode is False else "EMPTY")
        )
        instances.append(
            BuildingInstance3D(
                actor_id=plat.actor_id,
                building_class=short_cls,
                building_name=f"{_lookup_building_name(catalog, short_cls)} ({mode_tag})",
                category=spec_cat,
                pos_m=_round3(rel_pos),
                quat=_round4(tquat),
                size_m=size_m,
                floor_index=floor_idx,
                health_status="healthy",
            )
        )
        _expand_bounds(
            rel_pos[0], rel_pos[1], rel_pos[2], size_m[0] * 0.5, size_m[1], size_m[2] * 0.5
        )

    # 3. Collect belts, pipes, and lifts belonging to this factory (plus those touching platforms)
    conduit_candidates: set[str] = set(member_ids)
    # Include conduits directly touching this factory's members or serving platforms
    fc_by_id = {c.component_id: c for c in extracted.factory_connections}
    pc_by_id = {c.component_id: c for c in extracted.pipe_connections}
    anchor_actors = member_ids | seen_plats

    for fc in extracted.factory_connections:
        if not fc.connected_component:
            continue
        other = fc_by_id.get(fc.connected_component)
        if not other:
            continue
        if fc.outer_path in anchor_actors and (
            other.outer_path in extracted.belts_by_id or other.outer_path in extracted.lifts_by_id
        ):
            conduit_candidates.add(other.outer_path)
    for pc in extracted.pipe_connections:
        if not pc.connected_component:
            continue
        other = pc_by_id.get(pc.connected_component)
        if not other:
            continue
        if pc.outer_path in anchor_actors and other.outer_path in extracted.pipes_by_id:
            conduit_candidates.add(other.outer_path)

    legend_items: dict[str, ItemColorLegend] = {}

    def _resolve_traced(actor_id: str) -> tuple[str | None, str | None, str]:
        item_cls = analysis.belt_item_map.get(actor_id)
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
        splines.append(
            SplineFlow3D(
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
        )

    for aid in sorted(conduit_candidates):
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
    for aid in sorted(conduit_candidates):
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
        lifts.append(
            LiftFlow3D(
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
        )

    if not math.isfinite(min_x):
        bounds_m = Bounds3D(min_x=-10.0, min_y=0.0, min_z=-10.0, max_x=10.0, max_y=10.0, max_z=10.0)
    else:
        bounds_m = Bounds3D(
            min_x=round(min_x, 2),
            min_y=round(min_y, 2),
            min_z=round(min_z, 2),
            max_x=round(max_x, 2),
            max_y=round(max_y, 2),
            max_z=round(max_z, 2),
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

    # 1. Group factory machines into recipe stages: (recipe_class, building_class)
    stage_machines: dict[tuple[str | None, str], list[MachineDetail]] = defaultdict(list)
    for m in factory.machines:
        stage_machines[(m.recipe_class, m.building_class)].append(m)

    stage_id_by_key: dict[tuple[str | None, str], str] = {}
    stage_prod_theo: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stage_prod_live: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stage_cons_theo: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    stage_cons_live: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))

    used_node_ids: set[str] = set()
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
                # Generator stage without recipe
                b_raw = extracted.buildings_by_id.get(m.actor_id)
                if b_raw and b_raw.category == "generator" and b_raw.current_fuel_class:
                    fuel_short = short_class_name(b_raw.current_fuel_class)
                    fuel_meta = catalog.items.get(fuel_short)
                    bldg_meta = catalog.buildings.get(b_raw.short_class, {})
                    p_mw = float(bldg_meta.get("power_consumption_mw", 0.0) or 0.0)
                    energy = float(fuel_meta.get("energy_value", 0.0)) if fuel_meta else 0.0
                    if energy > 0.0 and p_mw > 0.0:
                        mj_per_unit = energy * 1000.0 if fuel_meta.get("is_fluid") else energy
                        rate = (p_mw * 60.0) / mj_per_unit
                        stage_cons_theo[sid][fuel_short] += rate
                        if m.is_producing or m.health_status == "healthy":
                            stage_cons_live[sid][fuel_short] += rate

        primary_theo = max(stage_prod_theo[sid].values(), default=0.0)
        primary_live = max(stage_prod_live[sid].values(), default=0.0)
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

    # 2. Local extractors inside this factory (as input source nodes)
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

    for ic, exts in sorted(ext_by_item.items()):
        nid = f"ext-{_slugify(ic, 24)}"
        used_node_ids.add(nid)
        short, display, _ru, _iu, _col, _st = _lookup_item_meta(catalog, ic)
        theo = 0.0
        for e in exts:
            bmeta = catalog.buildings.get(e.short_class, {})
            theo += float(bmeta.get("base_rate_per_min", 120.0) or 120.0) * max(0.0, e.current_potential)
        stage_prod_theo[nid][short] = theo
        stage_prod_live[nid][short] = theo
        nodes.append(
            Flow2DNode(
                id=nid,
                label=f"{display} (Local Extraction)",
                kind="input",
                building_name=_lookup_building_name(catalog, exts[0].short_class),
                machine_count=len(exts),
                avg_efficiency=100.0,
                health_status="healthy",
                power_mw=0.0,
                theoretical_rate_per_min=round(theo, 2),
                live_rate_per_min=round(theo, 2),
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

    # 4. Connect internal producers -> consumers, and add External Input / Output / Station / Sink nodes
    all_items_in_factory: set[str] = set()
    for m in stage_prod_theo.values():
        all_items_in_factory.update(m.keys())
    for m in stage_cons_theo.values():
        all_items_in_factory.update(m.keys())

    # Track internal edges (avoiding cycles by only allowing edges that do not form a 2-cycle unless needed)
    for ic in sorted(all_items_in_factory):
        producers = [
            (sid, stage_prod_theo[sid][ic], stage_prod_live[sid][ic])
            for sid in stage_prod_theo
            if stage_prod_theo[sid].get(ic, 0.0) > 0.01
        ]
        consumers = [
            (sid, stage_cons_theo[sid][ic], stage_cons_live[sid][ic])
            for sid in stage_cons_theo
            if stage_cons_theo[sid].get(ic, 0.0) > 0.01
        ]
        tot_prod_theo = sum(r for _, r, _ in producers)
        tot_prod_live = sum(r for _, _, r in producers)
        tot_cons_theo = sum(r for _, r, _ in consumers)
        tot_cons_live = sum(r for _, _, r in consumers)

        # Internal stage-to-stage edges (proportional allocation)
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

        # Net external input node -> consuming stages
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
                        label=f"{display} ({st_name})" if st_name else (f"{display} (Train In)" if is_train_in else f"{display} (External In)"),
                        kind="station" if st_name else "input",
                        building_name="Freight Platform" if is_train_in else "External Input",
                        machine_count=1,
                        avg_efficiency=round((net_in_live / net_in_theo) * 100.0, 1) if net_in_theo > 0 else 0.0,
                        health_status="healthy",
                        power_mw=0.0,
                        theoretical_rate_per_min=round(net_in_theo, 2),
                        live_rate_per_min=round(net_in_live, 2),
                    )
                )
            for csid, c_theo, _c_live in consumers:
                share = c_theo / tot_cons_theo if tot_cons_theo > 0 else 0.0
                _add_edge(in_nid, csid, short, net_in_theo * share, net_in_live * share, inferred=True)

        # Producing stages -> Net external output / station / sink / storage node
        if tot_prod_theo - tot_cons_theo > 0.05:
            net_out_theo = tot_prod_theo - tot_cons_theo
            net_out_live = max(0.0, tot_prod_live - tot_cons_live)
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
                        avg_efficiency=round((net_out_live / net_out_theo) * 100.0, 1) if net_out_theo > 0 else 0.0,
                        health_status="healthy",
                        power_mw=0.0,
                        theoretical_rate_per_min=round(net_out_theo, 2),
                        live_rate_per_min=round(net_out_live, 2),
                    )
                )
            for psid, p_theo, _p_live in producers:
                share = p_theo / tot_prod_theo if tot_prod_theo > 0 else 0.0
                _add_edge(psid, out_nid, short, net_out_theo * share, net_out_live * share, inferred=True)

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
