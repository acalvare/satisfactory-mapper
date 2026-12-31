"""Snapshot trend series and Save-to-Save Regression Diff engine.

Queries SQLite snapshots and per-snapshot metrics (power, factories, items,
trains) to compute historical trend curves and structured side-by-side diffs
between any two ingested snapshots.
"""

from __future__ import annotations

from app.analysis.alerts import make_alert_fingerprint
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.schemas import (
    FactoryAlertRef,
    FactoryDelta,
    HistoryDiffResponse,
    HistoryTrendPoint,
    HistoryTrendsResponse,
    ItemDelta,
    SnapshotSummary,
    TrainDelta,
)

BAD_HEALTH_STATES = frozenset({"critical", "unpowered", "warning", "degraded"})


def _dict_to_snapshot_summary(
    row: dict, *, active_snapshot_id: int | None = None
) -> SnapshotSummary:
    return SnapshotSummary(
        id=int(row["id"]),
        filename=str(row["filename"]),
        save_hash=str(row["save_hash"]),
        save_timestamp=str(row["save_timestamp"]),
        ingested_at=str(row["ingested_at"]),
        build_version=int(row.get("build_version", 0)),
        play_duration_sec=int(row.get("play_duration_sec", 0)),
        is_edited_save=bool(row.get("is_edited_save", False)),
        total_power_capacity_mw=float(row.get("total_power_capacity_mw", 0.0)),
        total_power_consumption_mw=float(row.get("total_power_consumption_mw", 0.0)),
        factory_count=int(row.get("factory_count", 0)),
        train_count=int(row.get("train_count", 0)),
        alert_count_critical=int(row.get("alert_count_critical", 0)),
        alert_count_warning=int(row.get("alert_count_warning", 0)),
        is_active=(active_snapshot_id is not None and int(row["id"]) == active_snapshot_id),
    )


def get_history_trends(db: Database, *, limit: int = 100) -> HistoryTrendsResponse:
    """Return chronological trend points across stored snapshots."""
    rows = db.list_snapshots(limit=limit)
    # list_snapshots returns newest first; reverse to chronological ascending
    rows_asc = list(reversed(rows))
    points = [
        HistoryTrendPoint(
            snapshot_id=int(r["id"]),
            save_hash=str(r["save_hash"]),
            save_timestamp=str(r["save_timestamp"]),
            play_duration_sec=int(r.get("play_duration_sec", 0)),
            total_power_capacity_mw=round(float(r.get("total_power_capacity_mw", 0.0)), 2),
            total_power_consumption_mw=round(float(r.get("total_power_consumption_mw", 0.0)), 2),
            factory_count=int(r.get("factory_count", 0)),
            train_count=int(r.get("train_count", 0)),
            alert_count_critical=int(r.get("alert_count_critical", 0)),
            alert_count_warning=int(r.get("alert_count_warning", 0)),
        )
        for r in rows_asc
    ]
    return HistoryTrendsResponse(points=points)


def compute_history_diff(
    db: Database,
    catalog: GameCatalog,
    from_id: int,
    to_id: int,
    *,
    active_snapshot_id: int | None = None,
) -> HistoryDiffResponse:
    """Compare two snapshots in SQLite and return factories, items, trains, power, and alert deltas."""
    from_row = db.get_snapshot(from_id)
    if from_row is None:
        raise KeyError(f"Snapshot {from_id} not found.")
    to_row = db.get_snapshot(to_id)
    if to_row is None:
        raise KeyError(f"Snapshot {to_id} not found.")

    from_summary = _dict_to_snapshot_summary(from_row, active_snapshot_id=active_snapshot_id)
    to_summary = _dict_to_snapshot_summary(to_row, active_snapshot_id=active_snapshot_id)

    power_cap_delta = round(
        to_summary.total_power_capacity_mw - from_summary.total_power_capacity_mw, 2
    )
    power_cons_delta = round(
        to_summary.total_power_consumption_mw - from_summary.total_power_consumption_mw, 2
    )

    new_alerts: list[FactoryAlertRef] = []
    resolved_alerts: list[FactoryAlertRef] = []

    # 1. Factory deltas
    from_facs = {r["factory_key"]: r for r in db.get_factory_metrics(from_id)}
    to_facs = {r["factory_key"]: r for r in db.get_factory_metrics(to_id)}
    factory_deltas: list[FactoryDelta] = []

    for fkey in sorted(set(from_facs) | set(to_facs)):
        a = from_facs.get(fkey)
        b = to_facs.get(fkey)
        if a is None and b is not None:
            factory_deltas.append(
                FactoryDelta(
                    factory_id=fkey,
                    name=b["name"],
                    status="added",
                    machine_delta=int(b["machine_count"]),
                    efficiency_delta=round(float(b["avg_efficiency"]), 2),
                    power_delta_mw=round(float(b["power_mw"]), 2),
                    health_before=None,
                    health_after=b["health_status"],
                )
            )
            if b["health_status"] in BAD_HEALTH_STATES:
                new_alerts.append(
                    FactoryAlertRef(
                        fingerprint=make_alert_fingerprint(
                            "factory", f"FACTORY_{b['health_status'].upper()}", fkey
                        ),
                        severity="critical" if b["health_status"] in ("critical", "unpowered") else "warning",
                        code=f"FACTORY_{b['health_status'].upper()}",
                        title=f"{b['name']}: {b['health_status']}",
                        inferred=bool(b.get("inferred_flags")),
                    )
                )
        elif a is not None and b is None:
            factory_deltas.append(
                FactoryDelta(
                    factory_id=fkey,
                    name=a["name"],
                    status="removed",
                    machine_delta=-int(a["machine_count"]),
                    efficiency_delta=round(-float(a["avg_efficiency"]), 2),
                    power_delta_mw=round(-float(a["power_mw"]), 2),
                    health_before=a["health_status"],
                    health_after=None,
                )
            )
        elif a is not None and b is not None:
            m_delta = int(b["machine_count"]) - int(a["machine_count"])
            e_delta = round(float(b["avg_efficiency"]) - float(a["avg_efficiency"]), 2)
            p_delta = round(float(b["power_mw"]) - float(a["power_mw"]), 2)
            h_changed = a["health_status"] != b["health_status"]
            if m_delta != 0 or abs(e_delta) >= 0.5 or abs(p_delta) >= 0.5 or h_changed:
                factory_deltas.append(
                    FactoryDelta(
                        factory_id=fkey,
                        name=b["name"],
                        status="changed",
                        machine_delta=m_delta,
                        efficiency_delta=e_delta,
                        power_delta_mw=p_delta,
                        health_before=a["health_status"],
                        health_after=b["health_status"],
                    )
                )
            if a["health_status"] not in BAD_HEALTH_STATES and b["health_status"] in BAD_HEALTH_STATES:
                new_alerts.append(
                    FactoryAlertRef(
                        fingerprint=make_alert_fingerprint(
                            "factory", f"FACTORY_{b['health_status'].upper()}", fkey
                        ),
                        severity="critical" if b["health_status"] in ("critical", "unpowered") else "warning",
                        code=f"FACTORY_{b['health_status'].upper()}",
                        title=f"{b['name']} regressed to {b['health_status']}",
                        inferred=bool(b.get("inferred_flags")),
                    )
                )
            elif a["health_status"] in BAD_HEALTH_STATES and b["health_status"] not in BAD_HEALTH_STATES:
                resolved_alerts.append(
                    FactoryAlertRef(
                        fingerprint=make_alert_fingerprint(
                            "factory", f"FACTORY_{a['health_status'].upper()}", fkey
                        ),
                        severity="info",
                        code=f"FACTORY_{a['health_status'].upper()}",
                        title=f"{b['name']} recovered from {a['health_status']}",
                        inferred=bool(a.get("inferred_flags")),
                    )
                )

    # Sort regressions (negative efficiency deltas) first
    factory_deltas.sort(key=lambda d: (d.efficiency_delta, -abs(d.power_delta_mw), d.name))

    # 2. Item deltas
    from_items = {r["item_class"]: r for r in db.get_item_metrics(from_id)}
    to_items = {r["item_class"]: r for r in db.get_item_metrics(to_id)}
    item_deltas: list[ItemDelta] = []

    for ic in sorted(set(from_items) | set(to_items)):
        a = from_items.get(ic)
        b = to_items.get(ic)
        lp_delta = round(
            float(b["live_prod"] if b else 0.0) - float(a["live_prod"] if a else 0.0), 2
        )
        lc_delta = round(
            float(b["live_cons"] if b else 0.0) - float(a["live_cons"] if a else 0.0), 2
        )
        st_delta = round(
            float(b["stored_total"] if b else 0.0) - float(a["stored_total"] if a else 0.0), 2
        )
        if abs(lp_delta) < 0.05 and abs(lc_delta) < 0.05 and abs(st_delta) < 0.5:
            continue
        meta = catalog.items.get(ic, {})
        disp = meta.get("display_name", ic)
        unit = catalog.get_rate_unit(ic) if ic in catalog.items else "items/min"
        item_deltas.append(
            ItemDelta(
                item_class=ic,
                display_name=disp,
                unit=unit,
                live_prod_delta=lp_delta,
                live_cons_delta=lc_delta,
                stored_delta=st_delta,
            )
        )

    item_deltas.sort(key=lambda d: (-abs(d.live_prod_delta), -abs(d.live_cons_delta), d.display_name))

    # 3. Train deltas
    from_trains = {r["train_id"]: r for r in db.get_train_metrics(from_id)}
    to_trains = {r["train_id"]: r for r in db.get_train_metrics(to_id)}
    train_deltas: list[TrainDelta] = []

    for tid in sorted(set(from_trains) | set(to_trains)):
        a = from_trains.get(tid)
        b = to_trains.get(tid)
        if a is None and b is not None:
            train_deltas.append(
                TrainDelta(
                    train_id=tid,
                    train_name=b["train_name"],
                    status="added",
                    stop_count_delta=0,
                    issue_count_delta=int(b["issue_count"]),
                    loop_distance_delta_m=round(float(b["loop_distance_m"]), 2),
                )
            )
        elif a is not None and b is None:
            train_deltas.append(
                TrainDelta(
                    train_id=tid,
                    train_name=a["train_name"],
                    status="removed",
                    stop_count_delta=0,
                    issue_count_delta=-int(a["issue_count"]),
                    loop_distance_delta_m=round(-float(a["loop_distance_m"]), 2),
                )
            )
        elif a is not None and b is not None:
            issue_delta = int(b["issue_count"]) - int(a["issue_count"])
            dist_delta = round(
                float(b["loop_distance_m"]) - float(a["loop_distance_m"]), 2
            )
            name_changed = a["train_name"] != b["train_name"]
            if issue_delta != 0 or abs(dist_delta) >= 1.0 or name_changed:
                train_deltas.append(
                    TrainDelta(
                        train_id=tid,
                        train_name=b["train_name"],
                        status="changed",
                        stop_count_delta=0,
                        issue_count_delta=issue_delta,
                        loop_distance_delta_m=dist_delta,
                    )
                )
            if issue_delta > 0:
                new_alerts.append(
                    FactoryAlertRef(
                        fingerprint=make_alert_fingerprint("train", "TRAIN_REGRESSION", tid),
                        severity="warning",
                        code="TRAIN_REGRESSION",
                        title=f"{b['train_name']}: +{issue_delta} new diagnostic issue(s)",
                        inferred=bool(b.get("stalled_inferred")),
                    )
                )
            elif issue_delta < 0:
                resolved_alerts.append(
                    FactoryAlertRef(
                        fingerprint=make_alert_fingerprint("train", "TRAIN_REGRESSION", tid),
                        severity="info",
                        code="TRAIN_REGRESSION",
                        title=f"{b['train_name']}: {-issue_delta} diagnostic issue(s) resolved",
                        inferred=False,
                    )
                )

    train_deltas.sort(key=lambda d: (-abs(d.issue_count_delta), -abs(d.loop_distance_delta_m), d.train_name))

    return HistoryDiffResponse(
        from_snapshot=from_summary,
        to_snapshot=to_summary,
        power_capacity_delta_mw=power_cap_delta,
        power_consumption_delta_mw=power_cons_delta,
        factory_deltas=factory_deltas,
        item_deltas=item_deltas,
        train_deltas=train_deltas,
        new_alerts=new_alerts,
        resolved_alerts=resolved_alerts,
    )
