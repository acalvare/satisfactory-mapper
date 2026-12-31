"""Observability suite routes: balance, power, rails, macro-graph, history, resources, alerts, plan.

Wave 0 stub returning realistic mock fixtures; replaced by analysis-observability in Wave 2.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Query

from app.api._mock_loader import load_mock_bundle
from app.schemas import (
    AlertListResponse,
    AlertMuteRequest,
    AlertMuteResponse,
    BalanceSheetResponse,
    HistoryDiffResponse,
    HistoryTrendsResponse,
    ItemLocationsResponse,
    MacroGraphResponse,
    PlanCompareResponse,
    PowerGridResponse,
    RailDiagnosticsResponse,
    ResourcesAuditResponse,
)

router = APIRouter(prefix="/api", tags=["observability"])


@router.get("/balance", response_model=BalanceSheetResponse)
async def get_balance_sheet(hide_legacy: bool = Query(default=True)) -> BalanceSheetResponse:
    data = json.loads(json.dumps(load_mock_bundle("observability")["balance"]))
    data["hide_legacy"] = hide_legacy
    return BalanceSheetResponse.model_validate(data)


@router.get("/balance/{item_class}/locations", response_model=ItemLocationsResponse)
async def get_item_locations(item_class: str) -> ItemLocationsResponse:
    data = json.loads(json.dumps(load_mock_bundle("observability")["item_locations"]))
    data["item_class"] = item_class
    return ItemLocationsResponse.model_validate(data)


@router.get("/power", response_model=PowerGridResponse)
async def get_power_grid() -> PowerGridResponse:
    return PowerGridResponse.model_validate(load_mock_bundle("observability")["power"])


@router.get("/rails/diagnostics", response_model=RailDiagnosticsResponse)
async def get_rail_diagnostics() -> RailDiagnosticsResponse:
    return RailDiagnosticsResponse.model_validate(
        load_mock_bundle("observability")["rails_diagnostics"]
    )


@router.get("/macro-graph", response_model=MacroGraphResponse)
async def get_macro_graph(hide_legacy: bool = Query(default=True)) -> MacroGraphResponse:
    data = json.loads(json.dumps(load_mock_bundle("observability")["macro_graph"]))
    data["hide_legacy"] = hide_legacy
    if hide_legacy:
        data["nodes"] = [n for n in data["nodes"] if not n.get("is_legacy")]
    return MacroGraphResponse.model_validate(data)


@router.get("/history/trends", response_model=HistoryTrendsResponse)
async def get_history_trends() -> HistoryTrendsResponse:
    return HistoryTrendsResponse.model_validate(
        load_mock_bundle("observability")["history_trends"]
    )


@router.get("/history/diff", response_model=HistoryDiffResponse)
async def get_history_diff(
    from_id: int = Query(default=1),
    to_id: int = Query(default=2),
) -> HistoryDiffResponse:
    data = json.loads(json.dumps(load_mock_bundle("observability")["history_diff"]))
    data["from_snapshot"]["id"] = from_id
    data["to_snapshot"]["id"] = to_id
    return HistoryDiffResponse.model_validate(data)


@router.get("/resources", response_model=ResourcesAuditResponse)
async def get_resources_audit() -> ResourcesAuditResponse:
    return ResourcesAuditResponse.model_validate(load_mock_bundle("observability")["resources"])


@router.get("/alerts", response_model=AlertListResponse)
async def get_alerts(
    hide_legacy: bool = Query(default=True),
    include_muted: bool = Query(default=False),
) -> AlertListResponse:
    data = json.loads(json.dumps(load_mock_bundle("observability")["alerts"]))
    data["hide_legacy"] = hide_legacy
    data["include_muted"] = include_muted
    alerts = data["alerts"]
    if hide_legacy:
        alerts = [a for a in alerts if not a.get("is_legacy")]
    if not include_muted:
        alerts = [a for a in alerts if not a.get("muted")]
    data["alerts"] = alerts
    return AlertListResponse.model_validate(data)


@router.post("/alerts/{fingerprint}/mute", response_model=AlertMuteResponse)
async def mute_alert(fingerprint: str, body: AlertMuteRequest) -> AlertMuteResponse:
    muted_until = None
    if body.muted and body.duration_hours is not None:
        muted_until = (
            datetime.now(timezone.utc) + timedelta(hours=body.duration_hours)
        ).isoformat()
    return AlertMuteResponse(
        fingerprint=fingerprint,
        muted=body.muted,
        reason=body.reason,
        muted_until=muted_until,
    )


@router.get("/plan/compare", response_model=PlanCompareResponse)
async def get_plan_compare() -> PlanCompareResponse:
    return PlanCompareResponse.model_validate(load_mock_bundle("observability")["plan_compare"])
