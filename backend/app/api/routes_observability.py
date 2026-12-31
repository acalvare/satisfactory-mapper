"""Observability suite routes: balance, power, rails, macro-graph, history, resources, alerts, plan."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse

from app.analysis.alerts import analyze_alerts
from app.analysis.balance import (
    BalanceAnalysisResult,
    analyze_balance,
    build_macro_graph,
    get_item_locations as resolve_item_locations,
)
from app.analysis.diff import compute_history_diff, get_history_trends
from app.analysis.factories import PlanScope, compute_plan_scope
from app.analysis.triage import build_triage, render_triage_markdown
from app.infra.auth import require_api_key
from app.runtime import get_runtime
from app.schemas import (
    AlertListResponse,
    AlertMuteRequest,
    AlertMuteResponse,
    BalanceSheetResponse,
    EventPayload,
    HistoryDiffResponse,
    HistoryTrendsResponse,
    ItemLocationsResponse,
    MacroGraphResponse,
    PlanCompareResponse,
    PowerGridResponse,
    RailDiagnosticsResponse,
    ResourcesAuditResponse,
    SnapshotSummary,
    TriageResponse,
)

router = APIRouter(prefix="/api", tags=["observability"])


def _resolve_plan_scope(rt) -> PlanScope:
    factories_res = rt.get_factories(hide_legacy=False)
    trains_res = rt.get_trains()
    power_res = rt.get_power()
    plan_compare = rt.get_plan_compare() if rt.plan is not None else None
    return compute_plan_scope(
        factories_res,
        trains_result=trains_res,
        power_result=power_res,
        plan_compare=plan_compare,
    )


def _compute_balance(rt, *, hide_legacy: bool, plan_only: bool) -> BalanceAnalysisResult:
    if not plan_only:
        return rt.get_balance(hide_legacy=hide_legacy)
    if rt.world is None:
        return BalanceAnalysisResult(
            response=BalanceSheetResponse(
                snapshot_id=rt.active_snapshot_id or 0,
                save_hash=rt.active_save_hash,
                hide_legacy=hide_legacy,
                plan_only=True,
                items=[],
            ),
            locations_by_item={},
        )
    scope = _resolve_plan_scope(rt)
    return analyze_balance(
        rt.world,
        rt.catalog,
        snapshot_id=rt.active_snapshot_id or 0,
        save_hash=rt.active_save_hash,
        hide_legacy=hide_legacy,
        plan_only=True,
        plan_scope=scope,
        factories_result=rt.get_factories(hide_legacy=False),
        trains_result=rt.get_trains(),
        resources_result=rt.get_resources(),
        buildings=rt._get_buildings(),
    )


def _compute_macro_graph(rt, *, hide_legacy: bool, plan_only: bool) -> MacroGraphResponse:
    if not plan_only:
        return rt.get_macro_graph(hide_legacy=hide_legacy)
    if rt.world is None:
        return MacroGraphResponse(
            snapshot_id=rt.active_snapshot_id or 0,
            save_hash=rt.active_save_hash,
            hide_legacy=hide_legacy,
            plan_only=True,
            nodes=[],
            edges=[],
        )
    scope = _resolve_plan_scope(rt)
    return build_macro_graph(
        rt.world,
        rt.catalog,
        snapshot_id=rt.active_snapshot_id or 0,
        save_hash=rt.active_save_hash,
        hide_legacy=hide_legacy,
        plan_only=True,
        plan_scope=scope,
        factories_result=rt.get_factories(hide_legacy=False),
        trains_result=rt.get_trains(),
    )


def _compute_alerts(
    rt, *, hide_legacy: bool, include_muted: bool, plan_only: bool
) -> AlertListResponse:
    if not plan_only:
        return rt.get_alerts(hide_legacy=hide_legacy, include_muted=include_muted)
    if rt.world is None:
        return AlertListResponse(
            snapshot_id=rt.active_snapshot_id or 0,
            save_hash=rt.active_save_hash,
            hide_legacy=hide_legacy,
            include_muted=include_muted,
            plan_only=True,
            critical_count=0,
            warning_count=0,
            info_count=0,
            alerts=[],
        )
    scope = _resolve_plan_scope(rt)
    return analyze_alerts(
        snapshot_id=rt.active_snapshot_id or 0,
        save_hash=rt.active_save_hash,
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=True,
        plan_scope=scope,
        power_result=rt.get_power(),
        factories_result=rt.get_factories(hide_legacy=False),
        trains_result=rt.get_trains(),
        rail_diagnostics=rt.get_rail_diagnostics(),
        db=rt.db,
    )


@router.get("/balance", response_model=BalanceSheetResponse)
async def get_balance_sheet(
    hide_legacy: bool = Query(default=True),
    plan_only: bool = Query(default=False),
) -> BalanceSheetResponse:
    rt = get_runtime()
    return _compute_balance(rt, hide_legacy=hide_legacy, plan_only=plan_only).response


@router.get("/balance/{item_class}/locations", response_model=ItemLocationsResponse)
async def get_item_locations(
    item_class: str,
    hide_legacy: bool = Query(default=False),
    plan_only: bool = Query(default=False),
) -> ItemLocationsResponse:
    rt = get_runtime()
    bal = _compute_balance(rt, hide_legacy=hide_legacy, plan_only=plan_only)
    return resolve_item_locations(
        bal,
        item_class,
        rt.catalog,
        snapshot_id=rt.active_snapshot_id or 0,
    )


@router.get("/power", response_model=PowerGridResponse)
async def get_power_grid() -> PowerGridResponse:
    rt = get_runtime()
    return rt.get_power().response


@router.get("/rails/diagnostics", response_model=RailDiagnosticsResponse)
async def get_rail_diagnostics() -> RailDiagnosticsResponse:
    rt = get_runtime()
    return rt.get_rail_diagnostics()


@router.get("/macro-graph", response_model=MacroGraphResponse)
async def get_macro_graph(
    hide_legacy: bool = Query(default=True),
    plan_only: bool = Query(default=False),
) -> MacroGraphResponse:
    rt = get_runtime()
    return _compute_macro_graph(rt, hide_legacy=hide_legacy, plan_only=plan_only)


@router.get("/history/trends", response_model=HistoryTrendsResponse)
async def get_history_trends_endpoint(
    limit: int = Query(default=100, ge=1, le=500),
) -> HistoryTrendsResponse:
    rt = get_runtime()
    return get_history_trends(rt.db, limit=limit)


@router.get("/history/diff", response_model=HistoryDiffResponse)
async def get_history_diff_endpoint(
    from_id: int = Query(...),
    to_id: int = Query(...),
) -> HistoryDiffResponse:
    rt = get_runtime()
    snapshots = rt.db.list_snapshots(limit=1)
    if not snapshots:
        now = datetime.now(timezone.utc).isoformat()
        empty_from = SnapshotSummary(
            id=from_id,
            filename="",
            save_hash="",
            save_timestamp=now,
            ingested_at=now,
            build_version=0,
            play_duration_sec=0,
        )
        empty_to = SnapshotSummary(
            id=to_id,
            filename="",
            save_hash="",
            save_timestamp=now,
            ingested_at=now,
            build_version=0,
            play_duration_sec=0,
        )
        return HistoryDiffResponse(
            from_snapshot=empty_from,
            to_snapshot=empty_to,
            power_capacity_delta_mw=0.0,
            power_consumption_delta_mw=0.0,
        )
    try:
        return compute_history_diff(
            rt.db,
            rt.catalog,
            from_id,
            to_id,
            active_snapshot_id=rt.active_snapshot_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/resources", response_model=ResourcesAuditResponse)
async def get_resources_audit() -> ResourcesAuditResponse:
    rt = get_runtime()
    return rt.get_resources()


@router.get("/alerts", response_model=AlertListResponse)
async def get_alerts(
    hide_legacy: bool = Query(default=True),
    include_muted: bool = Query(default=False),
    plan_only: bool = Query(default=False),
) -> AlertListResponse:
    rt = get_runtime()
    return _compute_alerts(
        rt,
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
    )


@router.post(
    "/alerts/{fingerprint}/mute",
    response_model=AlertMuteResponse,
    dependencies=[Depends(require_api_key)],
)
async def mute_alert(fingerprint: str, body: AlertMuteRequest) -> AlertMuteResponse:
    rt = get_runtime()
    muted_until: str | None = None
    if body.muted and body.duration_hours is not None:
        muted_until = (
            datetime.now(timezone.utc) + timedelta(hours=body.duration_hours)
        ).isoformat()
    rt.db.set_alert_mute(
        fingerprint,
        muted=body.muted,
        reason=body.reason,
        muted_until=muted_until,
    )
    rt._alerts_cache.clear()
    await rt.broadcast_event(
        EventPayload(
            event_type="alert_updated",
            timestamp=datetime.now(timezone.utc).isoformat(),
            snapshot_id=rt.active_snapshot_id,
            save_hash=rt.active_save_hash or None,
            message=f"Alert {fingerprint} {'muted' if body.muted else 'unmuted'}",
            data={"fingerprint": fingerprint, "muted": body.muted},
        )
    )
    return AlertMuteResponse(
        fingerprint=fingerprint,
        muted=body.muted,
        reason=body.reason,
        muted_until=muted_until,
    )


@router.get("/plan/compare", response_model=PlanCompareResponse)
async def get_plan_compare() -> PlanCompareResponse:
    rt = get_runtime()
    return rt.get_plan_compare()


def _compute_triage(
    *, hide_legacy: bool, include_muted: bool, plan_only: bool = False
) -> TriageResponse:
    rt = get_runtime()
    alerts_res = _compute_alerts(
        rt,
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
    )
    if rt.world is None:
        return build_triage(
            alerts_res,
            hide_legacy=hide_legacy,
            include_muted=include_muted,
            plan_only=plan_only,
        )
    return build_triage(
        alerts_res,
        factories_res=rt.get_factories(hide_legacy=False),
        trains_res=rt.get_trains(),
        balance_res=_compute_balance(rt, hide_legacy=hide_legacy, plan_only=plan_only),
        macro_graph=_compute_macro_graph(rt, hide_legacy=hide_legacy, plan_only=plan_only),
        power_res=rt.get_power(),
        plan_compare=rt.get_plan_compare(),
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
    )


@router.get("/triage", response_model=TriageResponse)
async def get_triage(
    hide_legacy: bool = Query(default=True),
    include_muted: bool = Query(default=False),
    plan_only: bool = Query(default=False),
) -> TriageResponse:
    return _compute_triage(
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
    )


@router.get("/triage/markdown", response_class=PlainTextResponse)
async def get_triage_markdown(
    hide_legacy: bool = Query(default=True),
    include_muted: bool = Query(default=False),
    plan_only: bool = Query(default=False),
) -> PlainTextResponse:
    triage = _compute_triage(
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
    )
    md = render_triage_markdown(triage)
    return PlainTextResponse(content=md, media_type="text/markdown; charset=utf-8")
