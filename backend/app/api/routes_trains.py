"""Trains, stations, loop optimizer, and surgical .sav patcher FastAPI routes.

Lazily imports `app.runtime.get_runtime` and `app.parser.patcher.{preview_patches,
export_patched_save}` and protects all mutating endpoints with API key auth.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import TypeAdapter

from app.analysis.factories import compute_plan_scope
from app.analysis.rail_graph import RailGraph, build_rail_graph
from app.analysis.trains import (
    TrainAnalysisResult,
    analyze_trains,
    optimize_train_loop as run_optimize_train_loop,
    simulate_route as run_simulate_route,
)
from app.api._mock_loader import load_mock_bundle
from app.infra import auth as infra_auth
from app.parser.domain_extract import short_class_name
from app.schemas import (
    EventPayload,
    ExportAuditListResponse,
    ExportAuditRecord,
    MarkTestedRequest,
    OptimizeLoopRequest,
    OptimizeLoopResponse,
    PatchExportRequest,
    PatchExportResponse,
    PatchOperation,
    PatchPreviewRequest,
    PatchPreviewResponse,
    PatchProposalCreateRequest,
    PatchProposalListResponse,
    PatchProposalRecord,
    PatchProposalStatus,
    PatchProposalUpdateRequest,
    SimulateRouteRequest,
    SimulateRouteResponse,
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


def _get_simulation_clock(rt: Any, world: Any) -> tuple[int, int | None, bool]:
    """Return `(play_duration_sec, delta_play_sec, simulation_paused)` relative to active_snapshot_id."""
    header = getattr(world, "header", None)
    play_duration_sec = int(getattr(header, "play_duration_seconds", 0) or 0)
    delta_play_sec: int | None = None

    db = getattr(rt, "db", None)
    if db is not None and callable(getattr(db, "list_snapshots", None)):
        snaps = db.list_snapshots(limit=500)
        if snaps:
            ordered = sorted(
                snaps,
                key=lambda s: (int(s.get("play_duration_sec") or 0), int(s.get("id") or 0)),
                reverse=True,
            )
            active_id = getattr(rt, "active_snapshot_id", None)
            cur_idx: int | None = None
            if active_id is not None:
                for idx, s in enumerate(ordered):
                    if int(s.get("id") or 0) == int(active_id):
                        cur_idx = idx
                        break
            if cur_idx is None:
                cur_idx = 0

            cur_snap = ordered[cur_idx]
            cur_play_raw = cur_snap.get("play_duration_sec")
            if cur_play_raw is not None:
                cur_play = int(cur_play_raw)
                if cur_play > 0 or play_duration_sec == 0:
                    play_duration_sec = cur_play
            if cur_idx + 1 < len(ordered):
                prev_snap = ordered[cur_idx + 1]
                prev_play = int(prev_snap.get("play_duration_sec") or 0)
                delta_play_sec = play_duration_sec - prev_play

    simulation_paused = delta_play_sec == 0
    return play_duration_sec, delta_play_sec, simulation_paused


def _validate_requested_snapshot_id(rt: Any, snapshot_id: int) -> None:
    """Reject nonexistent source_snapshot_id when the snapshot DB is available."""
    db = getattr(rt, "db", None)
    if db is None:
        return
    if snapshot_id <= 0 or db.get_snapshot(snapshot_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source snapshot not found: {snapshot_id}",
        )


def _resolve_active_base_snapshot_id(rt: Any, fallback_snapshot_id: int) -> int:
    """Return the active snapshot ID corresponding to `rt.world`."""
    active_id = getattr(rt, "active_snapshot_id", None)
    if active_id is not None and int(active_id) > 0:
        return int(active_id)
    latest_id = _get_latest_snapshot_id(rt)
    if latest_id is not None and latest_id > 0:
        return latest_id
    return fallback_snapshot_id


def _name_is_legacy(name: str | None) -> bool:
    low = (name or "").strip().lower()
    return "legacy" in low or "obsolete" in low


def _compute_legacy_station_keys(
    factories_result: Any,
    stations: list[Any],
) -> set[str]:
    """Return station identifiers belonging exclusively to legacy factories or legacy-named stations."""
    legacy_factory_ids: set[str] = set()
    legacy_factory_station_keys: set[str] = set()
    active_factory_station_keys: set[str] = set()

    if factories_result is not None:
        all_facs = (
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "factories", None)
            or getattr(factories_result, "summaries", None)
            or []
        )
        for fac in all_facs:
            fid = str(getattr(fac, "factory_id", "") or "")
            is_leg = bool(getattr(fac, "is_legacy", False))
            if is_leg and fid:
                legacy_factory_ids.add(fid)
            bucket = legacy_factory_station_keys if is_leg else active_factory_station_keys
            for attr in ("attached_station_ids", "serving_stations"):
                for sk in getattr(fac, attr, None) or []:
                    if sk:
                        s = str(sk)
                        bucket.add(s)
                        bucket.add(short_class_name(s))

        st_to_fac = getattr(factories_result, "station_to_factory", None) or {}
        for sk, fid in st_to_fac.items():
            if not sk or not fid:
                continue
            s = str(sk)
            bucket = (
                legacy_factory_station_keys
                if str(fid) in legacy_factory_ids
                else active_factory_station_keys
            )
            bucket.add(s)
            bucket.add(short_class_name(s))

    legacy_station_keys: set[str] = set()
    for st in stations:
        keys = [
            k
            for k in (
                getattr(st, "station_id", None),
                getattr(st, "actor_id", None),
                getattr(st, "identifier_path", None),
                short_class_name(str(getattr(st, "actor_id", "") or "")),
            )
            if k
        ]
        pfid = getattr(st, "parent_factory_id", None)
        is_legacy_station = (
            _name_is_legacy(getattr(st, "name", None))
            or _name_is_legacy(getattr(st, "raw_name", None))
            or (pfid is not None and str(pfid) in legacy_factory_ids)
            or (
                any(k in legacy_factory_station_keys for k in keys)
                and not any(k in active_factory_station_keys for k in keys)
            )
        )
        if is_legacy_station:
            legacy_station_keys.update(keys)

    return legacy_station_keys


def _train_is_legacy(tr: Any, legacy_station_keys: set[str]) -> bool:
    """Return True if a train is legacy-named or visits only legacy stations."""
    if _name_is_legacy(getattr(tr, "name", None)):
        return True
    stops = list(getattr(tr, "stops", None) or [])
    if not stops or not legacy_station_keys:
        return False
    for stop in stops:
        sid = str(getattr(stop, "station_id", "") or "")
        ipath = str(getattr(stop, "station_identifier_path", "") or "")
        if sid not in legacy_station_keys and ipath not in legacy_station_keys:
            return False
    return True


def _get_preview_guardrail_context(rt: Any, world: Any) -> dict[str, Any]:
    """Gather optional rail_graph, trains_analysis, factories_result, and plan_compare for preview_patches."""
    rg = _get_or_build_rail_graph(rt, world)
    analysis = _get_or_build_trains_analysis(rt, world)
    get_facs = getattr(rt, "get_factories", None)
    factories_res = (
        get_facs(hide_legacy=False) if callable(get_facs) else getattr(rt, "factories", None)
    )
    plan_compare = (
        rt.get_plan_compare()
        if getattr(rt, "plan", None) is not None and callable(getattr(rt, "get_plan_compare", None))
        else None
    )
    return {
        "rail_graph": rg,
        "trains_analysis": analysis,
        "factories_result": factories_res,
        "plan_compare": plan_compare,
    }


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
async def list_trains(
    plan_only: bool = Query(default=False),
    hide_legacy: bool = Query(default=False),
) -> TrainListResponse:
    rt = _get_runtime()
    world = getattr(rt, "world", None)
    if world is None:
        mock = copy.deepcopy(load_mock_bundle("trains")["trains_list"])
        mock["plan_only"] = plan_only
        return TrainListResponse.model_validate(mock)
    analysis = _get_or_build_trains_analysis(rt, world)
    snap_id, save_hash = _get_snapshot_id_and_hash(rt, world)
    trains_list = list(analysis.trains)
    if plan_only or hide_legacy:
        get_facs = getattr(rt, "get_factories", None)
        factories_res = (
            get_facs(hide_legacy=False) if callable(get_facs) else getattr(rt, "factories", None)
        )
        if hide_legacy:
            legacy_station_keys = _compute_legacy_station_keys(factories_res, analysis.stations)
            trains_list = [
                tr for tr in trains_list if not _train_is_legacy(tr, legacy_station_keys)
            ]
        if plan_only:
            plan_compare = (
                rt.get_plan_compare()
                if getattr(rt, "plan", None) is not None
                and callable(getattr(rt, "get_plan_compare", None))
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
                if (tr.train_id in scope.train_ids or tr.actor_id in scope.train_ids)
                and not _name_is_legacy(tr.name)
            ]
    summaries = [
        TrainSummary.model_validate(tr.model_dump(include=set(TrainSummary.model_fields.keys())))
        for tr in trains_list
    ]
    play_duration_sec, delta_play_sec, simulation_paused = _get_simulation_clock(rt, world)
    return TrainListResponse(
        snapshot_id=snap_id,
        save_hash=save_hash,
        plan_only=plan_only,
        play_duration_sec=play_duration_sec,
        delta_play_sec=delta_play_sec,
        simulation_paused=simulation_paused,
        trains=summaries,
    )


@router.get("/trains/{train_id}", response_model=TrainDetail)
async def get_train_detail(
    train_id: str,
    include_polylines: bool = Query(default=True),
) -> TrainDetail:
    rt = _get_runtime()
    world = getattr(rt, "world", None)
    if world is None:
        data = copy.deepcopy(load_mock_bundle("trains")["train_detail"])
        data["train_id"] = train_id
        if not include_polylines:
            data["route_polyline"] = []
        return TrainDetail.model_validate(data)
    analysis = _get_or_build_trains_analysis(rt, world)
    target = _find_train(analysis, train_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Train not found: {train_id}",
        )
    play_duration_sec, delta_play_sec, simulation_paused = _get_simulation_clock(rt, world)
    updates: dict[str, Any] = {
        "play_duration_sec": play_duration_sec,
        "delta_play_sec": delta_play_sec if delta_play_sec is not None else target.delta_play_sec,
        "simulation_paused": (
            simulation_paused if delta_play_sec is not None else target.simulation_paused
        ),
    }
    if not include_polylines:
        updates["route_polyline"] = []
    return target.model_copy(update=updates)


@router.get("/stations", response_model=StationListResponse)
async def list_stations(
    hide_legacy: bool = Query(default=False),
    plan_only: bool = Query(default=False),
) -> StationListResponse:
    rt = _get_runtime()
    world = getattr(rt, "world", None)
    if world is None:
        return StationListResponse.model_validate(load_mock_bundle("trains")["stations_list"])
    analysis = _get_or_build_trains_analysis(rt, world)
    snap_id, save_hash = _get_snapshot_id_and_hash(rt, world)
    stations_list = list(analysis.stations)
    if hide_legacy or plan_only:
        get_facs = getattr(rt, "get_factories", None)
        factories_res = (
            get_facs(hide_legacy=False) if callable(get_facs) else getattr(rt, "factories", None)
        )
        if hide_legacy:
            legacy_station_keys = _compute_legacy_station_keys(factories_res, analysis.stations)
            stations_list = [
                st
                for st in stations_list
                if st.station_id not in legacy_station_keys
                and st.actor_id not in legacy_station_keys
                and (not st.identifier_path or st.identifier_path not in legacy_station_keys)
            ]
        if plan_only:
            plan_compare = (
                rt.get_plan_compare()
                if getattr(rt, "plan", None) is not None
                and callable(getattr(rt, "get_plan_compare", None))
                else None
            )
            scope = compute_plan_scope(
                factories_res,
                trains_result=analysis,
                plan_compare=plan_compare,
            )
            stations_list = [
                st
                for st in stations_list
                if (st.parent_factory_id and str(st.parent_factory_id) in scope.factory_ids)
                or st.station_id in scope.station_keys
                or st.actor_id in scope.station_keys
                or (st.identifier_path and st.identifier_path in scope.station_keys)
            ]
    return StationListResponse(
        snapshot_id=snap_id,
        save_hash=save_hash,
        stations=stations_list,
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
)
async def optimize_train_loop(
    train_id: str,
    body: OptimizeLoopRequest,
    include_polylines: bool = Query(default=True),
) -> OptimizeLoopResponse:
    rt = _get_runtime()
    world = _require_loaded_world(rt)
    rg = _get_or_build_rail_graph(rt, world)
    analysis = _get_or_build_trains_analysis(rt, world)
    try:
        resp = run_optimize_train_loop(
            world,
            rt.catalog,
            rg,
            train_id,
            body,
            analysis_result=analysis,
            include_polylines=include_polylines,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    if not include_polylines:
        return resp.model_copy(
            update={"map_polyline_before": [], "map_polyline_after": []}
        )
    return resp


@router.post(
    "/rail/simulate-route",
    response_model=SimulateRouteResponse,
)
async def simulate_rail_route(body: SimulateRouteRequest) -> SimulateRouteResponse:
    rt = _get_runtime()
    world = _require_loaded_world(rt)
    rg = _get_or_build_rail_graph(rt, world)
    analysis = _get_or_build_trains_analysis(rt, world)
    try:
        return run_simulate_route(rg, analysis, body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "/patch/preview",
    response_model=PatchPreviewResponse,
)
async def preview_patch(body: PatchPreviewRequest) -> PatchPreviewResponse:
    from app.parser.patcher import preview_patches

    rt = _get_runtime()
    world = _require_loaded_world(rt)
    _validate_requested_snapshot_id(rt, body.source_snapshot_id)
    latest_id = _get_latest_snapshot_id(rt)
    active_base_id = _resolve_active_base_snapshot_id(rt, body.source_snapshot_id)
    base_ts = _get_base_save_timestamp(rt, world, active_base_id)
    guard_ctx = _get_preview_guardrail_context(rt, world)
    try:
        return preview_patches(
            world,
            rt.catalog,
            body,
            latest_snapshot_id=latest_id,
            base_save_timestamp=base_ts,
            **guard_ctx,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


_PATCH_OPS_ADAPTER: TypeAdapter[list[PatchOperation]] = TypeAdapter(list[PatchOperation])


def _compute_proposal_preview(
    rt: Any,
    world: Any,
    source_snapshot_id: int,
    operations: list[PatchOperation],
    *,
    reject_structural_errors: bool = False,
) -> PatchPreviewResponse:
    """Validate and preview proposal operations, preserving docked and drift warnings.

    When `reject_structural_errors=True`, raises HTTP 400 if any operation has a
    structural or validation error (unknown train/station ID, >100 stops, forbidden
    liquid platform flip, missing timetable, invalid filter descriptor, etc.) while
    allowing docked-entity warnings and snapshot drift to pass through in the preview.
    """
    from app.parser.patcher import preview_patches

    latest_id = _get_latest_snapshot_id(rt)
    base_ts = _get_base_save_timestamp(rt, world, source_snapshot_id)
    guard_ctx = _get_preview_guardrail_context(rt, world)

    try:
        strict_preview = preview_patches(
            world,
            rt.catalog,
            PatchPreviewRequest(
                source_snapshot_id=source_snapshot_id,
                operations=operations,
                allow_docked_override=False,
            ),
            latest_snapshot_id=latest_id,
            base_save_timestamp=base_ts,
            **guard_ctx,
        )
    except ValueError as exc:
        if reject_structural_errors:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        snap_id_cur, save_hash_cur = _get_snapshot_id_and_hash(rt, world)
        return PatchPreviewResponse(
            source_snapshot_id=source_snapshot_id,
            source_save_hash=save_hash_cur,
            latest_snapshot_id=latest_id if latest_id is not None else snap_id_cur,
            snapshot_drifted=(latest_id is not None and latest_id != source_snapshot_id),
            can_export=False,
            blocking_errors=[str(exc)],
        )

    if not strict_preview.blocking_errors:
        return strict_preview

    # Re-run with allow_docked_override=True to separate docked warnings from structural errors
    try:
        override_preview = preview_patches(
            world,
            rt.catalog,
            PatchPreviewRequest(
                source_snapshot_id=source_snapshot_id,
                operations=operations,
                allow_docked_override=True,
            ),
            latest_snapshot_id=latest_id,
            base_save_timestamp=base_ts,
            **guard_ctx,
        )
    except ValueError as exc:
        if reject_structural_errors:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        return strict_preview

    if override_preview.blocking_errors:
        if reject_structural_errors:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="; ".join(override_preview.blocking_errors),
            )
        return strict_preview

    # All blocking errors were docked guards: preserve full diffs + docked warnings,
    # and mark can_export=False so the approval UI clearly surfaces docked status.
    return override_preview.model_copy(
        update={
            "can_export": False,
            "blocking_errors": list(strict_preview.blocking_errors),
        }
    )


async def _broadcast_proposal_event(
    rt: Any,
    world: Any | None,
    *,
    event_type: Literal["proposal_created", "proposal_updated"],
    message: str,
    data: dict[str, Any],
) -> None:
    broadcaster = getattr(rt, "broadcast_event", None)
    if not callable(broadcaster):
        return
    try:
        if world is not None:
            snap_id_ev, save_hash_ev = _get_snapshot_id_and_hash(rt, world)
        else:
            snap_id_ev = int(getattr(rt, "active_snapshot_id", None) or 0)
            save_hash_ev = ""
        ev = EventPayload(
            event_type=event_type,
            timestamp=datetime.now(timezone.utc).isoformat(),
            snapshot_id=snap_id_ev or None,
            save_hash=save_hash_ev or None,
            message=message,
            data=data,
        )
        res_b = broadcaster(ev)
        if hasattr(res_b, "__await__"):
            await res_b
    except Exception:
        pass


def _row_to_proposal_record(
    row: dict[str, Any],
    *,
    preview: PatchPreviewResponse | None = None,
) -> PatchProposalRecord:
    ops = _PATCH_OPS_ADAPTER.validate_python(row.get("operations", []))
    return PatchProposalRecord(
        id=int(row["id"]),
        title=str(row["title"]),
        rationale=str(row.get("rationale") or ""),
        created_by=str(row.get("created_by") or "agent"),
        source_snapshot_id=int(row["source_snapshot_id"]),
        operations=ops,
        status=row["status"],
        resolution_note=row.get("resolution_note"),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        preview=preview,
    )


@router.get("/patch/proposals", response_model=PatchProposalListResponse)
async def list_patch_proposals(
    status_filter: Literal["pending", "staged", "dismissed", "all"] = Query(
        default="pending",
        alias="status",
    ),
) -> PatchProposalListResponse:
    rt = _get_runtime()
    db = getattr(rt, "db", None)
    if db is None:
        return PatchProposalListResponse(pending_count=0, proposals=[])

    pending_count = db.count_pending_patch_proposals()
    rows = db.list_patch_proposals(
        status=None if status_filter == "all" else status_filter
    )
    world = getattr(rt, "world", None)

    records: list[PatchProposalRecord] = []
    for row in rows:
        ops = _PATCH_OPS_ADAPTER.validate_python(row.get("operations", []))
        live_preview: PatchPreviewResponse | None = None
        if row.get("status") == "pending" and world is not None:
            live_preview = _compute_proposal_preview(
                rt,
                world,
                int(row["source_snapshot_id"]),
                ops,
                reject_structural_errors=False,
            )
        records.append(
            PatchProposalRecord(
                id=int(row["id"]),
                title=str(row["title"]),
                rationale=str(row.get("rationale") or ""),
                created_by=str(row.get("created_by") or "agent"),
                source_snapshot_id=int(row["source_snapshot_id"]),
                operations=ops,
                status=row["status"],
                resolution_note=row.get("resolution_note"),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
                preview=live_preview,
            )
        )

    return PatchProposalListResponse(
        pending_count=pending_count,
        proposals=records,
    )


@router.post(
    "/patch/proposals",
    response_model=PatchProposalRecord,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_write_auth)],
)
async def create_patch_proposal(
    body: PatchProposalCreateRequest,
) -> PatchProposalRecord:
    rt = _get_runtime()
    db = getattr(rt, "db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        )
    world = _require_loaded_world(rt)

    if body.source_snapshot_id is not None:
        resolved_snap_id = int(body.source_snapshot_id)
    else:
        active_id = getattr(rt, "active_snapshot_id", None)
        if active_id is not None:
            resolved_snap_id = int(active_id)
        else:
            latest_id = _get_latest_snapshot_id(rt)
            if latest_id is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="No active snapshot is available to anchor this patch proposal.",
                )
            resolved_snap_id = int(latest_id)

    preview = _compute_proposal_preview(
        rt,
        world,
        resolved_snap_id,
        body.operations,
        reject_structural_errors=True,
    )

    clean_title = body.title.strip()
    if not clean_title:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Proposal title must not be blank.",
        )

    record = db.create_patch_proposal(
        title=clean_title,
        rationale=body.rationale,
        created_by=(body.created_by.strip() or "agent"),
        source_snapshot_id=resolved_snap_id,
        operations=[op.model_dump(mode="json") for op in body.operations],
        status="pending",
    )
    pending_count = db.count_pending_patch_proposals()

    await _broadcast_proposal_event(
        rt,
        world,
        event_type="proposal_created",
        message=f"Patch proposal #{record['id']} created: {record['title']}",
        data={"proposal_id": int(record["id"]), "pending_count": pending_count},
    )

    return _row_to_proposal_record(record, preview=preview)


@router.patch(
    "/patch/proposals/{proposal_id}",
    response_model=PatchProposalRecord,
    dependencies=[Depends(require_write_auth)],
)
async def update_patch_proposal(
    proposal_id: int,
    body: PatchProposalUpdateRequest,
) -> PatchProposalRecord:
    rt = _get_runtime()
    db = getattr(rt, "db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        )

    updated = db.update_patch_proposal(
        proposal_id,
        body.status,
        resolution_note=body.resolution_note,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Patch proposal not found: {proposal_id}",
        )

    pending_count = db.count_pending_patch_proposals()
    world = getattr(rt, "world", None)
    live_preview: PatchPreviewResponse | None = None
    if updated.get("status") == "pending" and world is not None:
        ops = _PATCH_OPS_ADAPTER.validate_python(updated.get("operations", []))
        live_preview = _compute_proposal_preview(
            rt,
            world,
            int(updated["source_snapshot_id"]),
            ops,
            reject_structural_errors=False,
        )

    await _broadcast_proposal_event(
        rt,
        world,
        event_type="proposal_updated",
        message=f"Patch proposal #{proposal_id} marked {body.status}",
        data={
            "proposal_id": int(proposal_id),
            "status": body.status,
            "pending_count": pending_count,
        },
    )

    return _row_to_proposal_record(updated, preview=live_preview)


@router.post(
    "/patch/export",
    response_model=PatchExportResponse,
    dependencies=[Depends(require_write_auth)],
)
async def export_patch(body: PatchExportRequest) -> PatchExportResponse:
    from app.parser.patcher import export_patched_save

    rt = _get_runtime()
    world = _require_loaded_world(rt)
    _validate_requested_snapshot_id(rt, body.source_snapshot_id)
    latest_id = _get_latest_snapshot_id(rt)
    active_base_id = _resolve_active_base_snapshot_id(rt, body.source_snapshot_id)
    base_ts = _get_base_save_timestamp(rt, world, active_base_id)
    guard_ctx = _get_preview_guardrail_context(rt, world)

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
            active_snapshot_id=active_base_id,
            base_save_timestamp=base_ts,
            **guard_ctx,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    db = getattr(rt, "db", None)
    if db is not None:
        snap_id = active_base_id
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
                    "requested_source_snapshot_id": body.source_snapshot_id,
                    "verification_checks": [c.model_dump() for c in result.verification_checks],
                },
            )
            result = result.model_copy(
                update={"export_id": export_id, "source_snapshot_id": snap_id}
            )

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


def _sanitize_download_save_filename(raw_name: str, fallback_stem: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name.strip()).strip("._")
    if not cleaned:
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", fallback_stem.strip()).strip("._")
    if not cleaned:
        cleaned = "patched_save"
    if cleaned.lower().endswith(".sav"):
        return cleaned
    return f"{cleaned}.sav"


@router.get("/patch/exports/{export_id}/download")
async def download_patch_export(export_id: int) -> FileResponse:
    """Download a patched .sav file from the exports directory with strict path containment."""
    rt = _get_runtime()
    db = getattr(rt, "db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Audit database is unavailable.",
        )
    export_rec = db.get_export(export_id)
    if export_rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Export record not found: {export_id}",
        )

    exports_root = Path(rt.settings.exports_dir).resolve()
    try:
        out_path = Path(str(export_rec["output_path"])).resolve()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid export file path.",
        ) from exc

    if out_path == exports_root or not out_path.is_relative_to(exports_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Export file path is outside the allowed exports directory.",
        )

    if not out_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Exported save file not found on disk for export {export_id}.",
        )

    filename = _sanitize_download_save_filename(
        str(export_rec.get("output_save_name") or ""),
        out_path.stem or f"export_{export_id}",
    )
    return FileResponse(
        path=str(out_path),
        media_type="application/octet-stream",
        filename=filename,
    )
