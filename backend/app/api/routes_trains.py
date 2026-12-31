"""Trains, stations, loop optimizer, and surgical .sav patcher FastAPI routes.

Lazily imports `app.runtime.get_runtime` and `app.parser.patcher.{preview_patches,
export_patched_save}` and protects all mutating endpoints with API key auth.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.analysis.factories import compute_plan_scope
from app.analysis.rail_graph import RailGraph, build_rail_graph
from app.analysis.trains import (
    TrainAnalysisResult,
    analyze_trains,
    optimize_train_loop as run_optimize_train_loop,
)
from app.api._mock_loader import load_mock_bundle
from app.infra import auth as infra_auth
from app.schemas import (
    EventPayload,
    ExportAuditListResponse,
    ExportAuditRecord,
    MarkTestedRequest,
    OptimizeLoopRequest,
    OptimizeLoopResponse,
    PatchExportRequest,
    PatchExportResponse,
    PatchPreviewRequest,
    PatchPreviewResponse,
    StationListResponse,
    StationOverrideRequest,
    StationOverrideResponse,
    TrainDetail,
    TrainListResponse,
    TrainSummary,
)

require_write_auth = getattr(infra_auth, "require_write_auth", infra_auth.require_api_key)

router = APIRouter(prefix="/api", tags=["trains"])


def _get_runtime() -> Any:
    from app.runtime import get_runtime

    return get_runtime()


def _require_loaded_world(rt: Any) -> Any:
    world = getattr(rt, "world", None)
    if world is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No save snapshot is currently loaded.",
        )
    return world


def _get_snapshot_id_and_hash(rt: Any, world: Any) -> tuple[int, str]:
    snap_id = int(getattr(rt, "active_snapshot_id", None) or 0)
    save_hash = getattr(world, "md5_hex", "")
    meta = getattr(rt, "active_snapshot_meta", None)
    if isinstance(meta, dict):
        save_hash = str(meta.get("save_hash") or save_hash)
    elif meta is not None and hasattr(meta, "save_hash"):
        save_hash = str(getattr(meta, "save_hash") or save_hash)
    return snap_id, save_hash


def _get_base_save_timestamp(rt: Any, world: Any, snapshot_id: int) -> str | None:
    db = getattr(rt, "db", None)
    if db is not None and snapshot_id > 0:
        row = db.get_snapshot(snapshot_id)
        if row and row.get("save_timestamp"):
            return str(row["save_timestamp"])
    meta = getattr(rt, "active_snapshot_meta", None)
    if isinstance(meta, dict) and meta.get("save_timestamp"):
        return str(meta["save_timestamp"])
    if meta is not None and hasattr(meta, "save_timestamp"):
        ts = getattr(meta, "save_timestamp")
        if ts:
            return str(ts)
    header = getattr(world, "header", None)
    if header is not None and getattr(header, "save_timestamp_iso", None):
        return str(header.save_timestamp_iso)
    return None


def _get_latest_snapshot_id(rt: Any) -> int | None:
    db = getattr(rt, "db", None)
    if db is not None:
        latest = db.get_latest_snapshot()
        if latest and latest.get("id") is not None:
            return int(latest["id"])
    active_id = getattr(rt, "active_snapshot_id", None)
    return int(active_id) if active_id is not None else None


def _get_or_build_rail_graph(rt: Any, world: Any) -> RailGraph:
    getter = getattr(rt, "get_rail_graph", None)
    if callable(getter):
        rg = getter()
        if rg is not None:
            return rg
    cached = getattr(rt, "rail_graph", None)
    if isinstance(cached, RailGraph):
        return cached
    snap_id, save_hash = _get_snapshot_id_and_hash(rt, world)
    rg = build_rail_graph(world, snapshot_id=snap_id, save_hash=save_hash)
    if hasattr(rt, "rail_graph"):
        try:
            rt.rail_graph = rg
        except Exception:
            pass
    return rg


def _get_or_build_trains_analysis(rt: Any, world: Any) -> TrainAnalysisResult:
    getter = getattr(rt, "get_trains", None)
    if callable(getter):
        res = getter()
        if res is not None:
            return res
    cached = getattr(rt, "trains", None)
    if isinstance(cached, TrainAnalysisResult):
        return cached

    rg = _get_or_build_rail_graph(rt, world)
    snap_id, _ = _get_snapshot_id_and_hash(rt, world)
    factories_res = getattr(rt, "factories", None)
    prev_snap = getattr(rt, "prev_train_snapshot", None)
    res = analyze_trains(
        world,
        rt.catalog,
        rg,
        factories_result=factories_res,
        prev_train_snapshot=prev_snap,
        snapshot_id=snap_id,
    )
    if hasattr(rt, "trains"):
        try:
            rt.trains = res
        except Exception:
            pass
    return res


def _find_train(analysis: TrainAnalysisResult, train_id: str) -> TrainDetail | None:
    for tr in analysis.trains:
        if tr.train_id == train_id or tr.actor_id == train_id or tr.name == train_id:
            return tr
    return None


@router.get("/trains", response_model=TrainListResponse)
async def list_trains(plan_only: bool = Query(default=False)) -> TrainListResponse:
    rt = _get_runtime()
    world = getattr(rt, "world", None)
    if world is None:
        mock = copy.deepcopy(load_mock_bundle("trains")["trains_list"])
        mock["plan_only"] = plan_only
        return TrainListResponse.model_validate(mock)
    analysis = _get_or_build_trains_analysis(rt, world)
    snap_id, save_hash = _get_snapshot_id_and_hash(rt, world)
    trains_list = list(analysis.trains)
    if plan_only:
        get_facs = getattr(rt, "get_factories", None)
        factories_res = get_facs(hide_legacy=False) if callable(get_facs) else getattr(rt, "factories", None)
        plan_compare = (
            rt.get_plan_compare()
            if getattr(rt, "plan", None) is not None and callable(getattr(rt, "get_plan_compare", None))
            else None
        )
        scope = compute_plan_scope(
            factories_res,
            trains_result=analysis,
            plan_compare=plan_compare,
        )
        trains_list = [
            tr
            for tr in trains_list
            if tr.train_id in scope.train_ids or tr.actor_id in scope.train_ids
        ]
    summaries = [
        TrainSummary.model_validate(tr.model_dump(include=set(TrainSummary.model_fields.keys())))
        for tr in trains_list
    ]
    return TrainListResponse(
        snapshot_id=snap_id,
        save_hash=save_hash,
        plan_only=plan_only,
        trains=summaries,
    )


@router.get("/trains/{train_id}", response_model=TrainDetail)
async def get_train_detail(train_id: str) -> TrainDetail:
    rt = _get_runtime()
    world = getattr(rt, "world", None)
    if world is None:
        data = copy.deepcopy(load_mock_bundle("trains")["train_detail"])
        data["train_id"] = train_id
        return TrainDetail.model_validate(data)
    analysis = _get_or_build_trains_analysis(rt, world)
    target = _find_train(analysis, train_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Train not found: {train_id}",
        )
    return target


@router.get("/stations", response_model=StationListResponse)
async def list_stations() -> StationListResponse:
    rt = _get_runtime()
    world = getattr(rt, "world", None)
    if world is None:
        return StationListResponse.model_validate(load_mock_bundle("trains")["stations_list"])
    analysis = _get_or_build_trains_analysis(rt, world)
    snap_id, save_hash = _get_snapshot_id_and_hash(rt, world)
    return StationListResponse(
        snapshot_id=snap_id,
        save_hash=save_hash,
        stations=analysis.stations,
    )


@router.patch(
    "/stations/{station_id}/override",
    response_model=StationOverrideResponse,
    dependencies=[Depends(require_write_auth)],
)
async def patch_station_override(
    station_id: str, body: StationOverrideRequest
) -> StationOverrideResponse:
    rt = _get_runtime()
    db = getattr(rt, "db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        )

    resolved_sid = station_id
    world = getattr(rt, "world", None)
    if world is not None:
        analysis = _get_or_build_trains_analysis(rt, world)
        for st in analysis.stations:
            if station_id in (st.station_id, st.actor_id, st.identifier_path):
                resolved_sid = st.station_id
                break

    record = db.upsert_station_override(
        resolved_sid,
        body.factory_id,
        notes=body.notes,
    )
    invalidate = getattr(rt, "invalidate_analysis_cache", None)
    if callable(invalidate):
        invalidate()
    else:
        for attr in ("trains", "factories"):
            if hasattr(rt, attr):
                try:
                    setattr(rt, attr, None)
                except Exception:
                    pass

    return StationOverrideResponse(
        station_id=resolved_sid,
        factory_id=record.get("factory_id"),
        notes=record.get("notes"),
        updated_at=str(record.get("updated_at") or datetime.now(timezone.utc).isoformat()),
    )


@router.post(
    "/trains/{train_id}/optimize-loop",
    response_model=OptimizeLoopResponse,
    dependencies=[Depends(require_write_auth)],
)
async def optimize_train_loop(
    train_id: str, body: OptimizeLoopRequest
) -> OptimizeLoopResponse:
    rt = _get_runtime()
    world = _require_loaded_world(rt)
    rg = _get_or_build_rail_graph(rt, world)
    analysis = _get_or_build_trains_analysis(rt, world)
    try:
        return run_optimize_train_loop(
            world,
            rt.catalog,
            rg,
            train_id,
            body,
            analysis_result=analysis,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.post(
    "/patch/preview",
    response_model=PatchPreviewResponse,
    dependencies=[Depends(require_write_auth)],
)
async def preview_patch(body: PatchPreviewRequest) -> PatchPreviewResponse:
    from app.parser.patcher import preview_patches

    rt = _get_runtime()
    world = _require_loaded_world(rt)
    latest_id = _get_latest_snapshot_id(rt)
    base_ts = _get_base_save_timestamp(rt, world, body.source_snapshot_id)
    try:
        return preview_patches(
            world,
            rt.catalog,
            body,
            latest_snapshot_id=latest_id,
            base_save_timestamp=base_ts,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "/patch/export",
    response_model=PatchExportResponse,
    dependencies=[Depends(require_write_auth)],
)
async def export_patch(body: PatchExportRequest) -> PatchExportResponse:
    from app.parser.patcher import export_patched_save

    rt = _get_runtime()
    world = _require_loaded_world(rt)
    latest_id = _get_latest_snapshot_id(rt)
    base_ts = _get_base_save_timestamp(rt, world, body.source_snapshot_id)

    exports_dir = Path(rt.settings.exports_dir)
    source_save_path = getattr(rt, "source_save_path", None) or getattr(world, "path", None)
    if source_save_path is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Active save source path is unavailable for export backup.",
        )

    try:
        result = export_patched_save(
            world,
            rt.catalog,
            body,
            exports_dir=exports_dir,
            source_save_path=Path(source_save_path),
            latest_snapshot_id=latest_id,
            base_save_timestamp=base_ts,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    db = getattr(rt, "db", None)
    if db is not None:
        snap_id = body.source_snapshot_id
        if snap_id <= 0 or db.get_snapshot(snap_id) is None:
            fallback_id = _get_latest_snapshot_id(rt)
            if fallback_id is not None:
                snap_id = fallback_id
        if snap_id > 0 and db.get_snapshot(snap_id) is not None:
            export_id = db.record_export(
                source_snapshot_id=snap_id,
                source_save=Path(source_save_path).name,
                output_save_name=result.output_save_name,
                output_path=result.output_path,
                backup_path=result.backup_path,
                verified=result.verified,
                local_client_tested=result.local_client_tested,
                summary={
                    "operations_count": len(body.operations),
                    "diffs_count": len(result.diffs),
                    "verification_checks": [c.model_dump() for c in result.verification_checks],
                },
            )
            result = result.model_copy(update={"export_id": export_id})

    broadcaster = getattr(rt, "broadcast_event", None)
    if callable(broadcaster):
        try:
            snap_id_ev, save_hash_ev = _get_snapshot_id_and_hash(rt, world)
            ev = EventPayload(
                event_type="export_verified",
                timestamp=datetime.now(timezone.utc).isoformat(),
                snapshot_id=snap_id_ev or None,
                save_hash=save_hash_ev or None,
                message=f"Exported verified save {result.output_save_name}",
                data={"export_id": result.export_id, "verified": result.verified},
            )
            res_b = broadcaster(ev)
            if hasattr(res_b, "__await__"):
                await res_b
        except Exception:
            pass

    return result


@router.get("/patch/exports", response_model=ExportAuditListResponse)
async def list_patch_exports() -> ExportAuditListResponse:
    rt = _get_runtime()
    db = getattr(rt, "db", None)
    if db is None:
        return ExportAuditListResponse(exports=[])
    rows = db.list_exports(limit=100)
    records = [
        ExportAuditRecord(
            id=int(r["id"]),
            created_at=str(r["created_at"]),
            source_snapshot_id=int(r["source_snapshot_id"]),
            source_save=str(r["source_save"]),
            output_save_name=str(r.get("output_save_name", "")),
            output_path=str(r["output_path"]),
            backup_path=str(r["backup_path"]),
            verified=bool(r["verified"]),
            local_client_tested=bool(r["local_client_tested"]),
            uploaded_as=r.get("uploaded_as"),
            summary=dict(r.get("summary", {})),
        )
        for r in rows
    ]
    return ExportAuditListResponse(exports=records)


@router.post(
    "/patch/exports/{export_id}/mark-tested",
    response_model=ExportAuditRecord,
    dependencies=[Depends(require_write_auth)],
)
async def mark_export_tested(export_id: int, body: MarkTestedRequest) -> ExportAuditRecord:
    rt = _get_runtime()
    db = getattr(rt, "db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Audit database is unavailable.",
        )
    updated = db.mark_export_local_client_tested(
        export_id,
        tested=body.tested,
        notes=body.notes,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Export record not found: {export_id}",
        )
    return ExportAuditRecord(
        id=int(updated["id"]),
        created_at=str(updated["created_at"]),
        source_snapshot_id=int(updated["source_snapshot_id"]),
        source_save=str(updated["source_save"]),
        output_save_name=str(updated.get("output_save_name", "")),
        output_path=str(updated["output_path"]),
        backup_path=str(updated["backup_path"]),
        verified=bool(updated["verified"]),
        local_client_tested=bool(updated["local_client_tested"]),
        uploaded_as=updated.get("uploaded_as"),
        summary=dict(updated.get("summary", {})),
    )
