"""Observability suite routes: balance, power, rails, macro-graph, history, resources, alerts, plan."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse

from app.analysis.alerts import analyze_alerts
from app.analysis.balance import (
    BalanceAnalysisResult,
    analyze_balance,
    build_macro_graph,
    enrich_balance_with_history,
    get_item_locations as resolve_item_locations,
)
from app.analysis.diff import (
    annotate_alert_stability,
    compute_history_diff,
    compute_recent_fixes,
    get_history_trends,
)
from app.analysis.factories import PlanScope, compute_plan_scope
from app.analysis.triage import build_triage, render_triage_markdown
from app.infra.auth import require_api_key
from app.infra.plan_loader import DEFAULT_PLAN_SCHEMA_PATH, EXPECTED_GAME_BUILD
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
    RecentFixesResponse,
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
        resp = rt.get_alerts(hide_legacy=hide_legacy, include_muted=include_muted)
    elif rt.world is None:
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
    else:
        scope = _resolve_plan_scope(rt)
        resp = analyze_alerts(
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

    if resp.alerts and getattr(rt, "db", None) is not None:
        annotated = annotate_alert_stability(
            rt.db,
            resp.alerts,
            current_snapshot_id=getattr(rt, "active_snapshot_id", None),
        )
        return resp.model_copy(update={"alerts": annotated})
    return resp


@router.get("/balance", response_model=BalanceSheetResponse)
async def get_balance_sheet(
    hide_legacy: bool = Query(default=True),
    plan_only: bool = Query(default=False),
) -> BalanceSheetResponse:
    rt = get_runtime()
    resp = _compute_balance(rt, hide_legacy=hide_legacy, plan_only=plan_only).response
    try:
        return enrich_balance_with_history(
            resp, rt.db, hide_legacy=hide_legacy, plan_only=plan_only
        )
    except TypeError:
        return enrich_balance_with_history(resp, rt.db)


@router.get("/balance/{item_class}/locations", response_model=ItemLocationsResponse)
async def get_item_locations(
    item_class: str,
    hide_legacy: bool = Query(default=True),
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


@router.get("/rail/signals", response_model=RailDiagnosticsResponse)
async def get_rail_signals() -> RailDiagnosticsResponse:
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


@router.get("/history/recent-fixes", response_model=RecentFixesResponse)
async def get_recent_fixes_endpoint(
    window_snapshots: int = Query(default=12, ge=1, le=100),
    limit: int = Query(default=25, ge=1, le=100),
    hide_legacy: bool = Query(default=True),
    plan_only: bool = Query(default=False),
) -> RecentFixesResponse:
    rt = get_runtime()
    plan_factory_ids: set[str] | None = None
    if plan_only:
        scope = _resolve_plan_scope(rt)
        plan_factory_ids = set(scope.factory_ids)
    return compute_recent_fixes(
        rt.db,
        window_snapshots=window_snapshots,
        limit=limit,
        current_snapshot_id=rt.active_snapshot_id,
        hide_legacy=hide_legacy,
        plan_only=plan_only,
        plan_factory_ids=plan_factory_ids,
        include_muted=False,
    )


@router.get("/history/diff", response_model=HistoryDiffResponse)
async def get_history_diff_endpoint(
    from_id: int | None = Query(default=None),
    to_id: int | None = Query(default=None),
) -> HistoryDiffResponse:
    rt = get_runtime()
    snaps_by_play = rt.db.list_snapshots_by_play_duration(limit=2)
    if not snaps_by_play:
        now = datetime.now(timezone.utc).isoformat()
        empty_from = SnapshotSummary(
            id=from_id or 0,
            filename="",
            save_hash="",
            save_timestamp=now,
            ingested_at=now,
            build_version=0,
            play_duration_sec=0,
        )
        empty_to = SnapshotSummary(
            id=to_id or 0,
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

    resolved_to = to_id
    if resolved_to is None:
        resolved_to = (
            rt.active_snapshot_id
            if rt.active_snapshot_id is not None
            else int(snaps_by_play[0]["id"])
        )

    resolved_from = from_id
    if resolved_from is None:
        prev_row = rt.db.get_previous_snapshot(resolved_to)
        if prev_row is not None:
            resolved_from = int(prev_row["id"])
        elif len(snaps_by_play) >= 2:
            resolved_from = int(snaps_by_play[1]["id"])
        else:
            resolved_from = resolved_to

    try:
        return compute_history_diff(
            rt.db,
            rt.catalog,
            resolved_from,
            resolved_to,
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


PLAN_SCHEMA_VERSION = "1.0"

PLAN_SCHEMA_CONVENTIONS: list[str] = [
    "Strict JSON Schema Draft 2020-12 with additionalProperties: false on all objects; required top-level fields are schema_version ('1.0'), plan_name, and factories.",
    "Catalog-backed resolution (Satisfactory 1.2.6, Build 588266): item, recipe, and building fields accept either official 1.2.6 ClassNames (e.g. Desc_AluminumIngot_C) or exact display names resolved via catalog_1_2.json.",
    "Train stop load/unload filters (FilterSpec): explicit [] means None (FGNoneDescriptor), '*' means All items, or provide an explicit list of item display names or ClassNames.",
    "Merged stations: set stations[].is_merged and define 1-indexed stations[].bays[] (bay_index, direction in load/unload/empty, item, owner_train) to model shared multi-train or multi-item stations.",
    "Train route metadata: specify fleet_count (>=1), consist matching ^(L|Lr|W|Wr)(-(L|Lr|W|Wr))*$ (e.g. L-W-W), expected_loop_min (>=0.1), and locked (boolean).",
    "World coordinates: express match_hints.approx_coords_m in Unreal X, Y (and optional Z) meters (Unreal cm / 100), with optional match_hints.radius_m (default 250.0).",
    "Publishing plans: validate and upload factory-plan.v1.json via MCP upload_plan, CLI mapper_cli.py upload-plan, or HTTP multipart POST /api/settings/plan-file.",
]

PLAN_SCHEMA_EXAMPLE: dict[str, Any] = {
    "schema_version": "1.0",
    "game_build": EXPECTED_GAME_BUILD,
    "plan_name": "Phase 4 Example Plan",
    "phase": 4,
    "tolerance_pct": 5.0,
    "notes": "Compact valid factory-plan.v1.json example covering targets, merged stations, factories, and train routes.",
    "global_targets": [
        {
            "item": "Assembly Director System",
            "target_net_per_min": 4.0,
            "purpose": "space_elevator",
            "priority": "critical",
        }
    ],
    "stations": [
        {
            "station_id": "st-alum-out",
            "name_hint": "OUT: Aluminum Ingot",
            "is_merged": True,
            "bays": [
                {
                    "bay_index": 1,
                    "direction": "load",
                    "item": "Aluminum Ingot",
                    "owner_train": "Aluminum Express",
                },
                {
                    "bay_index": 2,
                    "direction": "empty",
                    "item": None,
                    "owner_train": None,
                },
            ],
        }
    ],
    "factories": [
        {
            "plan_id": "fac-aluminum-ingots",
            "name": "Aluminum Ingots",
            "category": "advanced",
            "priority": "high",
            "status": "built",
            "match_hints": {
                "station_names": ["OUT: Aluminum Ingot"],
                "primary_output_item": "Aluminum Ingot",
                "approx_coords_m": {"x": -1250.0, "y": 840.0, "z": 120.0},
                "radius_m": 250.0,
            },
            "outputs": [
                {
                    "item": "Aluminum Ingot",
                    "target_per_min": 600.0,
                    "is_primary": True,
                }
            ],
            "inputs": [
                {
                    "item": "Bauxite",
                    "target_per_min": 600.0,
                    "supply_mode": "train",
                }
            ],
            "byproducts": [
                {
                    "item": "Water",
                    "target_per_min": 180.0,
                    "disposition": "recycle",
                }
            ],
            "recipes": [
                {
                    "recipe": "Pure Aluminum Ingot",
                    "building": "Smelter",
                    "target_machine_count": 20,
                    "target_clock_sum": 20.0,
                    "somersloop_count": 0,
                    "power_shard_count": 0,
                }
            ],
            "target_power_mw": 80.0,
        }
    ],
    "train_routes": [
        {
            "route_id": "route-aluminum-express",
            "name": "Aluminum Express",
            "train_name_hint": "Aluminum Express",
            "locked": False,
            "fleet_count": 1,
            "consist": "L-W-W",
            "expected_loop_min": 6.5,
            "cars": [
                {
                    "slot_index": 1,
                    "item": "Aluminum Ingot",
                    "target_throughput_per_min": 600.0,
                    "cargo_type": "solid",
                }
            ],
            "stops": [
                {
                    "station_id": "st-alum-out",
                    "station_name_hint": "OUT: Aluminum Ingot",
                    "load": ["Aluminum Ingot"],
                    "unload": [],
                    "wait_rule": {
                        "mode": "fully_load_unload",
                        "duration_sec": 15.0,
                        "is_and_rule": False,
                        "ignore_if_blocked_by_filters": False,
                    },
                },
                {
                    "station_name_hint": "IN: Aluminum Ingot",
                    "load": [],
                    "unload": "*",
                    "wait_rule": {
                        "mode": "load_unload_once",
                        "duration_sec": 15.0,
                        "is_and_rule": False,
                        "ignore_if_blocked_by_filters": False,
                    },
                },
            ],
        }
    ],
}


def _resolve_plan_schema_path() -> Path:
    candidates = [
        DEFAULT_PLAN_SCHEMA_PATH,
        Path(__file__).resolve().parents[3] / "schemas" / "factory-plan.v1.schema.json",
        Path("/app/schemas/factory-plan.v1.schema.json"),
        Path.cwd() / "schemas" / "factory-plan.v1.schema.json",
        Path.cwd().parent / "schemas" / "factory-plan.v1.schema.json",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise HTTPException(
        status_code=500,
        detail="Plan schema file schemas/factory-plan.v1.schema.json not found on server.",
    )


@router.get("/plan/schema")
async def get_plan_schema() -> dict[str, Any]:
    schema_path = _resolve_plan_schema_path()
    try:
        schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to load plan schema from {schema_path}: {exc}",
        ) from exc
    return {
        "schema_version": PLAN_SCHEMA_VERSION,
        "game_build": EXPECTED_GAME_BUILD,
        "schema": schema_doc,
        "conventions": list(PLAN_SCHEMA_CONVENTIONS),
        "example": copy.deepcopy(PLAN_SCHEMA_EXAMPLE),
    }


def _compute_simulation_clock(rt) -> tuple[int, int | None, bool]:
    """Compute (play_duration_sec, delta_play_sec, simulation_paused) for active save."""
    world = getattr(rt, "world", None)
    header = getattr(world, "header", None) if world is not None else None
    has_world_clock = header is not None and getattr(header, "play_duration_seconds", None) is not None
    play_duration_sec = int(header.play_duration_seconds) if has_world_clock else 0

    snaps = rt.db.list_snapshots(limit=2) if getattr(rt, "db", None) is not None else []
    if not has_world_clock and snaps:
        play_duration_sec = int(snaps[0].get("play_duration_sec", 0))

    if len(snaps) >= 2:
        prev_play = int(snaps[1].get("play_duration_sec", 0))
        delta_play_sec: int | None = play_duration_sec - prev_play
        simulation_paused = delta_play_sec == 0
    else:
        delta_play_sec = None
        simulation_paused = False

    return play_duration_sec, delta_play_sec, simulation_paused


@router.get("/plan/compare", response_model=PlanCompareResponse)
async def get_plan_compare() -> PlanCompareResponse:
    rt = get_runtime()
    play_duration_sec, delta_play_sec, simulation_paused = _compute_simulation_clock(rt)
    resp = rt.get_plan_compare()
    return resp.model_copy(
        update={
            "play_duration_sec": play_duration_sec,
            "delta_play_sec": delta_play_sec,
            "simulation_paused": simulation_paused,
        }
    )


def _compute_triage(
    *, hide_legacy: bool, include_muted: bool, plan_only: bool = False
) -> TriageResponse:
    rt = get_runtime()
    play_duration_sec, delta_play_sec, simulation_paused = _compute_simulation_clock(rt)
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
            play_duration_sec=play_duration_sec,
            delta_play_sec=delta_play_sec,
            simulation_paused=simulation_paused,
        )
    plan_compare = rt.get_plan_compare() if rt.plan is not None else None
    missing_switches = rt.get_missing_switch_controls()
    if plan_only and missing_switches:
        scope = _resolve_plan_scope(rt)
        missing_switches = [
            sw
            for sw in missing_switches
            if any(tid in scope.train_ids for tid in sw.trapped_train_ids)
            or any(fid in scope.factory_ids for fid in sw.starved_factory_ids)
            or any(sid in scope.station_keys for sid in sw.cutoff_station_ids)
        ]
    rg = rt.get_rail_graph()
    switch_direct_fids = getattr(rg, "_switch_direct_factory_ids", None) if rg is not None else None
    return build_triage(
        alerts_res,
        factories_res=rt.get_factories(hide_legacy=False),
        trains_res=rt.get_trains(),
        balance_res=_compute_balance(rt, hide_legacy=hide_legacy, plan_only=plan_only),
        macro_graph=_compute_macro_graph(rt, hide_legacy=hide_legacy, plan_only=plan_only),
        power_res=rt.get_power(),
        plan_compare=plan_compare,
        missing_switch_controls=missing_switches,
        switch_direct_factory_ids=switch_direct_fids,
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
        play_duration_sec=play_duration_sec,
        delta_play_sec=delta_play_sec,
        simulation_paused=simulation_paused,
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
