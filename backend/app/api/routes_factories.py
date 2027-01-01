"""Factories, overrides, 3D layout, and 2D logical flow FastAPI routes.

Wires all /api/factories endpoints to analysis/factories.py and
analysis/layout3d.py via lazy `app.runtime.get_runtime()`, with a clean mock
fallback when runtime is not yet initialized during isolated unit tests.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.analysis.diff import compute_factory_history
from app.analysis.factories import FactoryAnalysisResult, analyze_factories, compute_plan_scope
from app.analysis.factory_logistics import enrich_factory_detail_with_logistics
from app.analysis.fluid_diagnostics import (
    analyze_fluid_and_power_diagnostics,
    build_fix_overlays_for_factory,
)
from app.analysis.layout3d import (
    build_factory_flow2d,
    build_factory_layout3d,
    load_building_specs_3d,
)
from app.analysis.regions import classify_region_label
from app.api._mock_loader import load_mock_bundle
from app.infra import auth as _auth_mod
from app.schemas import (
    FactoryDetail,
    FactoryFlow2D,
    FactoryHistoryResponse,
    FactoryLayout3D,
    FactoryListResponse,
    FactoryOverrideRequest,
    FactoryOverrideResponse,
)

# Resolve write auth guard from infra.auth (require_write_auth or require_api_key)
_require_write_auth = getattr(_auth_mod, "require_write_auth", _auth_mod.require_api_key)

router = APIRouter(prefix="/api/factories", tags=["factories"])


def _get_live_runtime() -> Any | None:
    """Import and return AppRuntime lazily; return None if unavailable or unloaded."""
    try:
        from app.runtime import get_runtime  # type: ignore[import-not-found]

        rt = get_runtime()
    except Exception:
        return None
    if rt is None or getattr(rt, "world", None) is None:
        return None
    return rt


def _get_runtime_db() -> Any | None:
    """Return runtime SQLite DB handle if runtime is initialized (even without active world)."""
    try:
        from app.runtime import get_runtime  # type: ignore[import-not-found]

        rt = get_runtime()
    except Exception:
        return None
    return getattr(rt, "db", None) if rt is not None else None


def _get_factory_analysis(rt: Any, *, hide_legacy: bool) -> FactoryAnalysisResult:
    """Fetch cached FactoryAnalysisResult from runtime or compute on demand."""
    # Check if runtime provides an explicit helper method
    getter = getattr(rt, "get_factory_analysis", None)
    if callable(getter):
        res = getter(hide_legacy=hide_legacy)
        if isinstance(res, FactoryAnalysisResult):
            return res

    # Check if runtime caches an unfiltered FactoryAnalysisResult
    cached = getattr(rt, "factories", None)
    if isinstance(cached, FactoryAnalysisResult) and cached.all_factories:
        if not hide_legacy:
            return cached
        visible = [f for f in cached.all_factories if not f.is_legacy]
        visible_ids = {f.factory_id for f in visible}
        return FactoryAnalysisResult(
            factories=visible,
            summaries=[s for s in cached.summaries if s.factory_id in visible_ids],
            machine_to_factory=cached.machine_to_factory,
            station_to_factory=cached.station_to_factory,
            belt_item_map=cached.belt_item_map,
            net_item_flows=cached.net_item_flows,
            all_factories=cached.all_factories,
            factory_members=cached.factory_members,
            factory_stations=cached.factory_stations,
            factory_polygons_m=cached.factory_polygons_m,
            unpowered_machine_ids=cached.unpowered_machine_ids,
            extracted=cached.extracted,
            station_override_active_ids=cached.station_override_active_ids,
            station_terminals=cached.station_terminals,
            platform_traced_items=cached.platform_traced_items,
            factory_extractors=cached.factory_extractors,
            in_plan_factory_ids=cached.in_plan_factory_ids,
        )

    db = getattr(rt, "db", None)
    overrides = db.list_factory_overrides() if db is not None else None
    power_circuits = getattr(rt, "power", None)
    if power_circuits is not None and not isinstance(power_circuits, dict):
        if hasattr(power_circuits, "model_dump"):
            power_circuits = power_circuits.model_dump()
        elif hasattr(power_circuits, "__dict__"):
            power_circuits = vars(power_circuits)
        else:
            power_circuits = None

    belt_cut = 120.0
    if db is not None:
        try:
            saved_cut = db.get_setting("belt_cut_threshold_m")
            if saved_cut is not None:
                belt_cut = float(saved_cut)
        except Exception:
            pass

    analysis = analyze_factories(
        rt.world,
        rt.catalog,
        overrides=overrides,
        hide_legacy=False,
        power_circuits=power_circuits,
        belt_cut_threshold_m=belt_cut,
    )
    try:
        rt.factories = analysis
    except Exception:
        pass

    if not hide_legacy:
        return analysis

    visible = [f for f in analysis.all_factories if not f.is_legacy]
    visible_ids = {f.factory_id for f in visible}
    return FactoryAnalysisResult(
        factories=visible,
        summaries=[s for s in analysis.summaries if s.factory_id in visible_ids],
        machine_to_factory=analysis.machine_to_factory,
        station_to_factory=analysis.station_to_factory,
        belt_item_map=analysis.belt_item_map,
        net_item_flows=analysis.net_item_flows,
        all_factories=analysis.all_factories,
        factory_members=analysis.factory_members,
        factory_stations=analysis.factory_stations,
        factory_polygons_m=analysis.factory_polygons_m,
        unpowered_machine_ids=analysis.unpowered_machine_ids,
        extracted=analysis.extracted,
        station_override_active_ids=analysis.station_override_active_ids,
        station_terminals=analysis.station_terminals,
        platform_traced_items=analysis.platform_traced_items,
        factory_extractors=analysis.factory_extractors,
        in_plan_factory_ids=analysis.in_plan_factory_ids,
    )


def _snapshot_meta(rt: Any) -> tuple[int, str]:
    snap_id = int(getattr(rt, "active_snapshot_id", None) or 0)
    meta = getattr(rt, "active_snapshot_meta", None) or {}
    save_hash = str(meta.get("save_hash") or getattr(rt.world, "md5_hex", "") or "")
    return snap_id, save_hash


@router.get("", response_model=FactoryListResponse)
async def list_factories(
    hide_legacy: bool = Query(default=True),
    plan_only: bool = Query(default=False),
) -> FactoryListResponse:
    rt = _get_live_runtime()
    if rt is None:
        data = json.loads(json.dumps(load_mock_bundle("factories")["factories_list"]))
        data["hide_legacy"] = hide_legacy
        data["plan_only"] = plan_only
        raw_factories = data.get("factories", [])
        in_plan_count = sum(1 for f in raw_factories if f.get("in_plan") and not f.get("is_legacy"))
        data["in_plan_factory_count"] = in_plan_count
        if plan_only:
            data["factories"] = [
                f for f in raw_factories if f.get("in_plan") and not f.get("is_legacy")
            ]
        elif hide_legacy:
            data["factories"] = [f for f in raw_factories if not f.get("is_legacy")]
        return FactoryListResponse.model_validate(data)

    analysis = _get_factory_analysis(rt, hide_legacy=hide_legacy)
    plan_compare = (
        rt.get_plan_compare()
        if getattr(rt, "plan", None) is not None and callable(getattr(rt, "get_plan_compare", None))
        else None
    )
    scope = compute_plan_scope(analysis, plan_compare=plan_compare)
    summaries = [
        s.model_copy(update={"in_plan": s.factory_id in scope.factory_ids})
        if s.in_plan != (s.factory_id in scope.factory_ids)
        else s
        for s in analysis.summaries
    ]
    if plan_only:
        summaries = [s for s in summaries if s.in_plan]
    snap_id, save_hash = _snapshot_meta(rt)
    return FactoryListResponse(
        snapshot_id=snap_id,
        save_hash=save_hash,
        hide_legacy=hide_legacy,
        plan_only=plan_only,
        in_plan_factory_count=len(scope.factory_ids),
        factories=summaries,
    )


@router.get("/{factory_id}", response_model=FactoryDetail)
async def get_factory_detail(
    factory_id: str,
    detail_level: Literal["summary", "full"] = Query(default="full"),
) -> FactoryDetail:
    rt = _get_live_runtime()
    if rt is None:
        data = json.loads(json.dumps(load_mock_bundle("factories")["factory_detail"]))
        data["factory_id"] = factory_id
        detail = FactoryDetail.model_validate(data)
        if not detail.region_label:
            detail = detail.model_copy(
                update={
                    "region_label": classify_region_label(
                        detail.centroid_m.x, detail.centroid_m.y
                    )
                }
            )
        if detail_level == "summary":
            kept = [
                m
                for m in detail.machines
                if m.health_status != "healthy"
                or m.efficiency_5m < 95.0
                or m.is_paused
                or bool(m.inferred_flags)
            ]
            detail = detail.model_copy(
                update={
                    "detail_level": "summary",
                    "healthy_machines_omitted": len(detail.machines) - len(kept),
                    "machines": kept,
                }
            )
        return detail

    analysis = _get_factory_analysis(rt, hide_legacy=False)
    detail = analysis.get_factory(factory_id)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Factory {factory_id!r} not found in active snapshot.",
        )
    plan_compare = (
        rt.get_plan_compare()
        if getattr(rt, "plan", None) is not None and callable(getattr(rt, "get_plan_compare", None))
        else None
    )
    scope = compute_plan_scope(analysis, plan_compare=plan_compare)
    is_in_plan = detail.factory_id in scope.factory_ids
    updates: dict[str, Any] = {}
    if detail.in_plan != is_in_plan:
        updates["in_plan"] = is_in_plan
    if not detail.region_label:
        updates["region_label"] = classify_region_label(
            detail.centroid_m.x, detail.centroid_m.y
        )

    # Attach 3D/inspector diagnostic fix overlays (sloshing heat strips, fuel budget, fix steps)
    get_power_fn = getattr(rt, "get_power", None)
    power_res = get_power_fn() if callable(get_power_fn) else getattr(rt, "power", None)
    diag_res = analyze_fluid_and_power_diagnostics(
        analysis, power_res, catalog=getattr(rt, "catalog", None)
    )
    if (
        diag_res.fluid_by_factory.get(factory_id)
        or diag_res.isolated_by_factory.get(factory_id)
    ):
        overlays = build_fix_overlays_for_factory(
            diag_res,
            factory_id,
            detail.centroid_m,
            world=getattr(rt, "world", None),
            extracted=analysis.extracted,
            power_result=power_res,
        )
        updates["fix_overlays"] = overlays

    if updates:
        detail = detail.model_copy(update=updates)

    # Always enrich with cross-cluster input_sources, sinks/splitters, and pipe_networks
    detail = enrich_factory_detail_with_logistics(detail, analysis, rt.catalog)

    if detail_level == "summary":
        kept_machines = [
            m
            for m in detail.machines
            if m.health_status != "healthy"
            or m.efficiency_5m < 95.0
            or m.is_paused
            or bool(m.inferred_flags)
        ]
        # Strip heavy 3D-viewer-only actor/pipe/beacon coordinate arrays from fix_overlays
        # while preserving diagnostic title, summary, steps, and fuel_budget.
        compact_overlays = [
            ov.model_copy(
                update={
                    "machine_hops": [],
                    "highlighted_pipe_ids": [],
                    "highlighted_actor_ids": [],
                    "beacons": [],
                    "guide_lines": [],
                }
            )
            for ov in detail.fix_overlays
        ]
        detail = detail.model_copy(
            update={
                "detail_level": "summary",
                "healthy_machines_omitted": len(detail.machines) - len(kept_machines),
                "machines": kept_machines,
                "fix_overlays": compact_overlays,
            }
        )
    else:
        detail = detail.model_copy(
            update={
                "detail_level": "full",
                "healthy_machines_omitted": 0,
            }
        )

    return detail


@router.patch(
    "/{factory_id}/override",
    response_model=FactoryOverrideResponse,
    dependencies=[Depends(_require_write_auth)],
)
async def patch_factory_override(
    factory_id: str, body: FactoryOverrideRequest
) -> FactoryOverrideResponse:
    db = _get_runtime_db()
    if db is not None:
        record = db.upsert_factory_override(
            factory_id,
            custom_name=body.custom_name,
            is_legacy=body.is_legacy,
            merged_into_key=body.merged_into_key,
            manual_actor_ids=body.manual_actor_ids,
            linked_plan_id=None if body.clear_linked_plan else body.linked_plan_id,
            notes=body.notes,
        )
        if body.clear_linked_plan and hasattr(db, "connect"):
            now_iso = datetime.now(timezone.utc).isoformat()
            with db.connect() as conn:
                conn.execute(
                    "UPDATE factory_overrides SET linked_plan_id = NULL, updated_at = ? WHERE factory_key = ?",
                    (now_iso, factory_id),
                )
            refreshed = db.get_factory_override(factory_id)
            if refreshed is not None:
                record = refreshed
            else:
                record = dict(record)
                record["linked_plan_id"] = None
                record["updated_at"] = now_iso
        rt = _get_live_runtime()
        if rt is not None:
            invalidate = getattr(rt, "invalidate_analysis_cache", None)
            if callable(invalidate):
                invalidate()
            elif hasattr(rt, "factories"):
                try:
                    rt.factories = None
                except Exception:
                    pass
        return FactoryOverrideResponse(
            factory_id=factory_id,
            custom_name=record.get("custom_name"),
            is_legacy=bool(record.get("is_legacy", False)),
            merged_into_key=record.get("merged_into_key"),
            linked_plan_id=record.get("linked_plan_id"),
            notes=record.get("notes"),
            updated_at=str(record.get("updated_at") or datetime.now(timezone.utc).isoformat()),
        )

    return FactoryOverrideResponse(
        factory_id=factory_id,
        custom_name=body.custom_name,
        is_legacy=bool(body.is_legacy) if body.is_legacy is not None else False,
        merged_into_key=body.merged_into_key,
        linked_plan_id=None if body.clear_linked_plan else body.linked_plan_id,
        notes=body.notes,
        updated_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/{factory_id}/history", response_model=FactoryHistoryResponse)
async def get_factory_history(
    factory_id: str,
    limit: int = Query(default=24, ge=1, le=100),
) -> FactoryHistoryResponse:
    db = _get_runtime_db()
    rt = _get_live_runtime()
    fallback_name: str | None = None
    active_snap_id: int | None = None
    if rt is not None:
        active_snap_id = getattr(rt, "active_snapshot_id", None)
        try:
            analysis = _get_factory_analysis(rt, hide_legacy=False)
            detail = analysis.get_factory(factory_id)
            if detail is not None:
                fallback_name = detail.name
        except Exception:
            fallback_name = None
    if db is None:
        return FactoryHistoryResponse(
            factory_id=factory_id,
            factory_name=fallback_name or factory_id,
            snapshot_count=0,
        )
    return compute_factory_history(
        db,
        factory_id,
        limit=limit,
        fallback_factory_name=fallback_name,
        current_snapshot_id=active_snap_id,
    )


@router.get("/{factory_id}/layout3d", response_model=FactoryLayout3D)
async def get_factory_layout3d(factory_id: str) -> FactoryLayout3D:
    rt = _get_live_runtime()
    if rt is None:
        data = json.loads(json.dumps(load_mock_bundle("factories")["layout3d"]))
        data["factory_id"] = factory_id
        return FactoryLayout3D.model_validate(data)

    analysis = _get_factory_analysis(rt, hide_legacy=False)
    if analysis.get_factory(factory_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Factory {factory_id!r} not found in active snapshot.",
        )

    specs = getattr(rt, "building_specs_3d", None) or load_building_specs_3d()
    snap_id, _save_hash = _snapshot_meta(rt)
    trains_res = None
    get_trains_fn = getattr(rt, "get_trains", None)
    if callable(get_trains_fn):
        try:
            trains_res = get_trains_fn()
        except Exception:
            trains_res = None
    get_power_fn = getattr(rt, "get_power", None)
    power_res = None
    if callable(get_power_fn):
        try:
            power_res = get_power_fn()
        except Exception:
            power_res = None
    return build_factory_layout3d(
        rt.world,
        rt.catalog,
        specs,
        factory_id,
        analysis,
        snapshot_id=snap_id,
        trains_res=trains_res,
        power_result=power_res,
    )


@router.get("/{factory_id}/flow2d", response_model=FactoryFlow2D)
async def get_factory_flow2d(factory_id: str) -> FactoryFlow2D:
    rt = _get_live_runtime()
    if rt is None:
        data = json.loads(json.dumps(load_mock_bundle("factories")["flow2d"]))
        data["factory_id"] = factory_id
        return FactoryFlow2D.model_validate(data)

    analysis = _get_factory_analysis(rt, hide_legacy=False)
    if analysis.get_factory(factory_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Factory {factory_id!r} not found in active snapshot.",
        )

    snap_id, _save_hash = _snapshot_meta(rt)
    return build_factory_flow2d(
        rt.world,
        rt.catalog,
        factory_id,
        analysis,
        snapshot_id=snap_id,
    )
