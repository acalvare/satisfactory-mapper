"""Snapshot trend series and Save-to-Save Regression Diff engine.

Queries SQLite snapshots and per-snapshot metrics (power, factories, items,
trains) to compute historical trend curves and structured side-by-side diffs
between any two ingested snapshots.
"""

from __future__ import annotations

import re
from typing import Literal

from app.analysis.alerts import SEVERITY_RANK, make_alert_fingerprint
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.schemas import (
    AlertItem,
    FactoryAlertRef,
    FactoryDelta,
    FactoryHistoryOutputPoint,
    FactoryHistoryPoint,
    FactoryHistoryResponse,
    FactoryRollingDelta,
    FixProofMetric,
    HistoryDiffResponse,
    HistoryTrendPoint,
    HistoryTrendsResponse,
    ItemDelta,
    RecentFixesResponse,
    ResolvedFixProof,
    SnapshotSummary,
    TopologyEditEvent,
    TrainDelta,
)

BAD_HEALTH_STATES = frozenset({"critical", "unpowered", "warning", "degraded"})

FACTORY_HEALTH_ALERT_CODES = frozenset(
    {
        "FACTORY_CRITICAL",
        "FACTORY_UNPOWERED",
        "FACTORY_STARVING",
        "FACTORY_DEGRADED",
        "FACTORY_WARNING",
        "FACTORY_BACK_PRESSURED",
    }
)
ACTIVE_UNHEALTHY_FACTORY_ALERT_CODES = FACTORY_HEALTH_ALERT_CODES - {"FACTORY_BACK_PRESSURED"}
BAD_FACTORY_HEALTH_STATES = frozenset(
    {
        "critical",
        "unpowered",
        "starving",
        "degraded",
        "warning",
    }
)


def _alert_factory_id(alert_row: dict) -> str | None:
    """Resolve the factory_id associated with a snapshot alert row."""
    rel_fid = alert_row.get("related_factory_id")
    if rel_fid:
        return str(rel_fid)
    if str(alert_row.get("entity_type") or "") == "factory" and alert_row.get("entity_id"):
        return str(alert_row["entity_id"])
    return None


def _extract_generator_class_name(alert_row: dict) -> str:
    """Extract the clean generator display class from a GENERATOR_STARVED title."""
    title = str(alert_row.get("title") or "").strip()
    lower = title.lower()
    prefix = title
    for sep in (" inactive", " out of fuel", " disconnected", " starved"):
        idx = lower.find(sep)
        if idx > 0:
            prefix = title[:idx].strip()
            break
    if ":" in prefix:
        prefix = prefix.rsplit(":", 1)[-1].strip()
    # Strip leading count (e.g. "12 Fuel Generator(s)" -> "Fuel Generator(s)")
    prefix = re.sub(r"^\d+\s+", "", prefix).strip()
    # Strip "(s)" plural marker so pluralization never emits "Generator(s)s"
    prefix = re.sub(r"\(s\)$", "", prefix, flags=re.IGNORECASE).strip()
    return prefix or "Generator"


def _format_recovered_generators_title(base_name: str, count: int) -> str:
    """Format a deduplicated recovery title for multiple generators of the same class."""
    cleaned = re.sub(r"\(s\)$", "", base_name.strip(), flags=re.IGNORECASE).strip() or "Generator"
    lower = cleaned.lower()
    if lower.endswith("generators"):
        plural = cleaned
    elif lower.endswith("generator"):
        plural = f"{cleaned}s"
    elif cleaned.endswith("s"):
        plural = cleaned
    else:
        plural = f"{cleaned}s"
    return f"{plural} recovered ({count} gens)"


def _format_play_delta_label(delta_sec: int) -> str:
    """Format a human-readable rolling baseline label from actual play_duration_delta_sec."""
    if delta_sec <= 0:
        return "vs earlier save"
    mins = max(1, round(delta_sec / 60.0))
    if mins < 60:
        return f"vs ~{mins}m ago"
    hours = delta_sec / 3600.0
    if abs(hours - round(hours)) < 0.15:
        return f"vs ~{int(round(hours))}h ago"
    return f"vs ~{hours:.1f}h ago"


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

    synthetic_new_alerts: list[FactoryAlertRef] = []
    synthetic_resolved_alerts: list[FactoryAlertRef] = []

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
                synthetic_new_alerts.append(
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
                synthetic_new_alerts.append(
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
                synthetic_resolved_alerts.append(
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
                    stop_count_delta=int(b.get("stop_count", 0) or 0),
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
                    stop_count_delta=-int(a.get("stop_count", 0) or 0),
                    issue_count_delta=-int(a["issue_count"]),
                    loop_distance_delta_m=round(-float(a["loop_distance_m"]), 2),
                )
            )
        elif a is not None and b is not None:
            stop_delta = int(b.get("stop_count", 0) or 0) - int(a.get("stop_count", 0) or 0)
            issue_delta = int(b["issue_count"]) - int(a["issue_count"])
            dist_delta = round(
                float(b["loop_distance_m"]) - float(a["loop_distance_m"]), 2
            )
            name_changed = a["train_name"] != b["train_name"]
            if issue_delta != 0 or stop_delta != 0 or abs(dist_delta) >= 1.0 or name_changed:
                train_deltas.append(
                    TrainDelta(
                        train_id=tid,
                        train_name=b["train_name"],
                        status="changed",
                        stop_count_delta=stop_delta,
                        issue_count_delta=issue_delta,
                        loop_distance_delta_m=dist_delta,
                    )
                )
            if issue_delta > 0:
                synthetic_new_alerts.append(
                    FactoryAlertRef(
                        fingerprint=make_alert_fingerprint("train", "TRAIN_REGRESSION", tid),
                        severity="warning",
                        code="TRAIN_REGRESSION",
                        title=f"{b['train_name']}: +{issue_delta} new diagnostic issue(s)",
                        inferred=bool(b.get("stalled_inferred")),
                    )
                )
            elif issue_delta < 0:
                synthetic_resolved_alerts.append(
                    FactoryAlertRef(
                        fingerprint=make_alert_fingerprint("train", "TRAIN_REGRESSION", tid),
                        severity="info",
                        code="TRAIN_REGRESSION",
                        title=f"{b['train_name']}: {-issue_delta} diagnostic issue(s) resolved",
                        inferred=False,
                    )
                )

    train_deltas.sort(key=lambda d: (-abs(d.issue_count_delta), -abs(d.loop_distance_delta_m), d.train_name))

    # 4. Alert deltas: prefer real persisted snapshot_alerts; fallback to synthetic when empty
    from_snap_alerts = db.get_snapshot_alerts(from_id)
    to_snap_alerts = db.get_snapshot_alerts(to_id)
    if from_snap_alerts or to_snap_alerts:
        from_by_fp = {str(r["fingerprint"]): r for r in from_snap_alerts}
        to_by_fp = {str(r["fingerprint"]): r for r in to_snap_alerts}

        def _row_to_alert_ref(row: dict) -> FactoryAlertRef:
            sev = str(row.get("severity") or "warning")
            if sev not in ("critical", "warning", "info"):
                sev = "warning"
            metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
            return FactoryAlertRef(
                fingerprint=str(row["fingerprint"]),
                severity=sev,  # type: ignore[arg-type]
                code=str(row.get("code") or ""),
                title=str(row.get("title") or ""),
                inferred=bool(metrics.get("inferred", False)),
            )

        new_alerts = [
            _row_to_alert_ref(row) for fp, row in to_by_fp.items() if fp not in from_by_fp
        ]
        resolved_alerts = [
            _row_to_alert_ref(row) for fp, row in from_by_fp.items() if fp not in to_by_fp
        ]
        new_alerts.sort(key=lambda a: (SEVERITY_RANK.get(a.severity, 9), a.code, a.title))
        resolved_alerts.sort(key=lambda a: (SEVERITY_RANK.get(a.severity, 9), a.code, a.title))
    else:
        new_alerts = synthetic_new_alerts
        resolved_alerts = synthetic_resolved_alerts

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


# ---------------------------------------------------------------------------
# Automatic Fix Verification & Factory History Sparklines
# ---------------------------------------------------------------------------


def _format_topology_change_summary(
    prev_topo: dict,
    curr_topo: dict,
) -> tuple[str, int, int, int, bool]:
    """Build a concise human-readable summary of a factory topology edit."""
    machine_delta = int(curr_topo.get("machine_count", 0)) - int(prev_topo.get("machine_count", 0))
    pipe_delta = int(curr_topo.get("pipe_count", 0)) - int(prev_topo.get("pipe_count", 0))
    generator_delta = int(curr_topo.get("generator_count", 0)) - int(
        prev_topo.get("generator_count", 0)
    )
    prev_circuits = sorted(int(c) for c in (prev_topo.get("circuit_ids") or []))
    curr_circuits = sorted(int(c) for c in (curr_topo.get("circuit_ids") or []))
    circuits_changed = prev_circuits != curr_circuits

    parts: list[str] = []
    # Generators are counted inside machine_count; avoid double-reporting pure generator edits
    non_gen_machine_delta = machine_delta - generator_delta
    if non_gen_machine_delta != 0:
        noun = "machine" if abs(non_gen_machine_delta) == 1 else "machines"
        parts.append(f"{non_gen_machine_delta:+d} {noun}")
    if pipe_delta != 0:
        noun = "pipe" if abs(pipe_delta) == 1 else "pipes"
        parts.append(f"{pipe_delta:+d} {noun}")
    if generator_delta != 0:
        noun = "generator" if abs(generator_delta) == 1 else "generators"
        parts.append(f"{generator_delta:+d} {noun}")
    if circuits_changed:
        parts.append("power circuit changed")
    if not parts:
        parts.append("recipes updated")

    return ", ".join(parts), machine_delta, pipe_delta, generator_delta, circuits_changed


def _extract_output_rate_map(outputs: list[dict] | None) -> dict[str, tuple[str, float, float, str]]:
    """Return {item_class: (display_name, live_per_min, max_per_min, unit)}."""
    out: dict[str, tuple[str, float, float, str]] = {}
    for item in outputs or []:
        ic = str(item.get("item_class") or "")
        if not ic:
            continue
        name = str(item.get("display_name") or item.get("item_name") or ic)
        live = float(item.get("rate_per_min", item.get("live_per_min", 0.0)) or 0.0)
        max_raw = item.get("max_rate_per_min")
        if max_raw is None:
            max_raw = item.get("max_per_min", live)
        max_r = float(max_raw or 0.0)
        unit = str(item.get("unit") or "items/min")
        out[ic] = (name, live, max_r, unit)
    return out


def _build_factory_comparison_metrics(
    fac_before: dict | None,
    fac_after: dict | None,
    *,
    snap_before: dict | None = None,
    snap_after: dict | None = None,
    include_power_capacity: bool = False,
    max_outputs: int = 2,
) -> list[FixProofMetric]:
    """Build automatic Before -> After FixProofMetric rows for a factory."""
    metrics: list[FixProofMetric] = []
    seen_labels: set[str] = set()

    def _add(m: FixProofMetric) -> None:
        if m.label not in seen_labels:
            seen_labels.add(m.label)
            metrics.append(m)

    eff_delta_val = 0.0
    if fac_before is not None and fac_after is not None:
        eff_b = float(fac_before.get("avg_efficiency", 0.0))
        eff_a = float(fac_after.get("avg_efficiency", 0.0))
        eff_d = round(eff_a - eff_b, 1)
        eff_delta_val = eff_d
        if abs(eff_d) >= 0.1 or (eff_b == 0.0 and eff_a == 0.0):
            _add(
                FixProofMetric(
                    label="Avg Efficiency",
                    before_value=f"{eff_b:.1f}%",
                    after_value=f"{eff_a:.1f}%",
                    delta_text=f"{eff_d:+.1f}%",
                    unit="%",
                    improved=(eff_d >= 0.0),
                )
            )

        out_b = _extract_output_rate_map(fac_before.get("outputs"))
        out_a = _extract_output_rate_map(fac_after.get("outputs"))
        ordered_items: list[str] = list(out_a.keys()) + [
            ic for ic in out_b.keys() if ic not in out_a
        ]
        added_outputs = 0
        for ic in ordered_items:
            if added_outputs >= max_outputs:
                break
            name_a, live_a, _max_a, unit_a = out_a.get(ic, ("", 0.0, 0.0, "items/min"))
            name_b, live_b, _max_b, unit_b = out_b.get(ic, (name_a, 0.0, 0.0, unit_a))
            disp_name = name_a or name_b or ic
            unit_label = "m3/min" if (unit_a == "m3/min" or unit_b == "m3/min") else "items/min"
            delta_r = round(live_a - live_b, 1)
            if abs(delta_r) >= 0.1 or added_outputs == 0:
                _add(
                    FixProofMetric(
                        label=disp_name,
                        before_value=f"{live_b:.1f}",
                        after_value=f"{live_a:.1f}",
                        delta_text=f"{delta_r:+.1f}/m",
                        unit=unit_label,
                        improved=(delta_r >= 0.0),
                    )
                )
                added_outputs += 1

        active_b = int(fac_before.get("active_machines", 0))
        active_a = int(fac_after.get("active_machines", 0))
        total_b = int(fac_before.get("machine_count", 0))
        total_a = int(fac_after.get("machine_count", 0))
        active_d = active_a - active_b
        if active_d != 0 and (total_b > 0 or total_a > 0):
            _add(
                FixProofMetric(
                    label="Active Machines",
                    before_value=f"{active_b}/{total_b}",
                    after_value=f"{active_a}/{total_a}",
                    delta_text=f"{active_d:+d}",
                    unit="machines",
                    improved=(active_d >= 0),
                )
            )

        pow_b = float(fac_before.get("power_mw", 0.0))
        pow_a = float(fac_after.get("power_mw", 0.0))
        pow_d = round(pow_a - pow_b, 1)
        if pow_d >= 1.0:
            _add(
                FixProofMetric(
                    label="Power",
                    before_value=f"{pow_b:.0f}",
                    after_value=f"{pow_a:.0f}",
                    delta_text=f"{pow_d:+.0f} MW",
                    unit="MW",
                    improved=True,
                )
            )
        elif pow_d <= -1.0 and active_d == 0 and eff_delta_val < 0.0:
            _add(
                FixProofMetric(
                    label="Power",
                    before_value=f"{pow_b:.0f}",
                    after_value=f"{pow_a:.0f}",
                    delta_text=f"{pow_d:+.0f} MW",
                    unit="MW",
                    improved=False,
                )
            )

    if include_power_capacity and snap_before is not None and snap_after is not None:
        cap_b = float(snap_before.get("total_power_capacity_mw", 0.0))
        cap_a = float(snap_after.get("total_power_capacity_mw", 0.0))
        cap_d = round(cap_a - cap_b, 1)
        if abs(cap_d) >= 0.5 or not metrics:
            _add(
                FixProofMetric(
                    label="Grid Capacity",
                    before_value=f"{cap_b:,.0f}",
                    after_value=f"{cap_a:,.0f}",
                    delta_text=f"{cap_d:+,.0f} MW",
                    unit="MW",
                    improved=(cap_d >= 0.0),
                )
            )

    return metrics


def _build_resolved_fix_metrics(
    alert_row: dict,
    *,
    fac_before: dict | None,
    fac_after: dict | None,
    snap_before: dict,
    snap_after: dict,
) -> list[FixProofMetric]:
    """Assemble automatic Before -> After proof metrics for a resolved alert."""
    code = str(alert_row.get("code") or "")
    category = str(alert_row.get("category") or "")
    alert_metrics = alert_row.get("metrics") or {}

    metrics: list[FixProofMetric] = []
    seen_labels: set[str] = set()

    def _add(m: FixProofMetric) -> None:
        if m.label not in seen_labels:
            seen_labels.add(m.label)
            metrics.append(m)

    # Diagnostic-specific metrics captured when alert was last active
    if code == "GENERATOR_ISOLATED_BURNING_FUEL":
        wasted_fuel = float(alert_metrics.get("wasted_fuel_per_min", 0.0) or 0.0)
        if wasted_fuel > 0.0:
            _add(
                FixProofMetric(
                    label="Wasted Fuel",
                    before_value=f"{wasted_fuel:.1f}",
                    after_value="0.0",
                    delta_text=f"-{wasted_fuel:.1f}/m",
                    unit="/min",
                    improved=True,
                )
            )
        iso_gens = int(alert_metrics.get("isolated_burning_gens", 0) or 0)
        if iso_gens > 0:
            _add(
                FixProofMetric(
                    label="Isolated Gens",
                    before_value=str(iso_gens),
                    after_value="0",
                    delta_text=f"-{iso_gens}",
                    unit="gens",
                    improved=True,
                )
            )

    if code in ("FLUID_MANIFOLD_SLOSHING", "MK1_PIPE_BOTTLENECK", "HEADLIFT_DEFICIT"):
        min_hop = alert_metrics.get("min_hop_eff")
        if min_hop is not None:
            min_hop_val = float(min_hop)
            after_eff = (
                float(fac_after.get("avg_efficiency", 100.0))
                if fac_after is not None
                else 100.0
            )
            delta_hop = round(after_eff - min_hop_val, 1)
            _add(
                FixProofMetric(
                    label="Tail Hop Eff",
                    before_value=f"{min_hop_val:.0f}%",
                    after_value=f"{after_eff:.0f}%",
                    delta_text=f"{delta_hop:+.0f}%",
                    unit="%",
                    improved=(delta_hop >= 0.0),
                )
            )

    is_power_related = (
        category == "power"
        or "GENERATOR" in code
        or "POWER" in code
        or "SLOSHING" in code
    )

    # For power and generator alerts, prioritize Main Grid Capacity right up front
    if category == "power" or "GENERATOR" in code or "POWER" in code:
        cap_b = float(snap_before.get("total_power_capacity_mw", 0.0))
        cap_a = float(snap_after.get("total_power_capacity_mw", 0.0))
        cap_d = round(cap_a - cap_b, 1)
        if abs(cap_d) >= 0.5:
            _add(
                FixProofMetric(
                    label="Grid Capacity",
                    before_value=f"{cap_b:,.0f}",
                    after_value=f"{cap_a:,.0f}",
                    delta_text=f"{cap_d:+,.0f} MW",
                    unit="MW",
                    improved=(cap_d >= 0.0),
                )
            )

    fac_metrics = _build_factory_comparison_metrics(
        fac_before,
        fac_after,
        snap_before=snap_before,
        snap_after=snap_after,
        include_power_capacity=is_power_related,
        max_outputs=2,
    )
    for m in fac_metrics:
        _add(m)

    # Guarantee at least one proof metric for power alerts if capacity didn't shift
    if not metrics and is_power_related:
        cap_b = float(snap_before.get("total_power_capacity_mw", 0.0))
        cap_a = float(snap_after.get("total_power_capacity_mw", 0.0))
        cap_d = round(cap_a - cap_b, 1)
        _add(
            FixProofMetric(
                label="Grid Capacity",
                before_value=f"{cap_b:,.0f}",
                after_value=f"{cap_a:,.0f}",
                delta_text=f"{cap_d:+,.0f} MW",
                unit="MW",
                improved=(cap_d >= 0.0),
            )
        )

    return metrics[:4]


def compute_recent_fixes(
    db: Database,
    *,
    window_snapshots: int = 12,
    limit: int = 25,
    factory_id: str | None = None,
    current_snapshot_id: int | None = None,
    hide_legacy: bool = False,
    plan_only: bool = False,
    plan_factory_ids: set[str] | None = None,
    include_muted: bool = True,
) -> RecentFixesResponse:
    """Automatically detect resolved alerts and factory topology edits across recent snapshots."""
    snaps_desc = db.list_snapshots(limit=window_snapshots)
    if not snaps_desc:
        return RecentFixesResponse(
            current_snapshot_id=None,
            compared_snapshots=0,
            resolved_fixes=[],
            recent_edits=[],
        )

    snaps_asc = list(reversed(snaps_desc))
    if current_snapshot_id is not None:
        for idx, s in enumerate(snaps_asc):
            if int(s["id"]) == int(current_snapshot_id):
                snaps_asc = snaps_asc[: idx + 1]
                break

    s_now = snaps_asc[-1]
    now_id = int(s_now["id"])
    compared_snapshots = len(snaps_asc)

    if compared_snapshots < 2:
        return RecentFixesResponse(
            current_snapshot_id=now_id,
            compared_snapshots=compared_snapshots,
            resolved_fixes=[],
            recent_edits=[],
        )

    snap_ids = [int(s["id"]) for s in snaps_asc]
    snap_by_id = {int(s["id"]): s for s in snaps_asc}

    alerts_by_snap = db.get_alerts_for_snapshots(snap_ids)
    topo_by_snap = db.get_topology_for_snapshots(snap_ids)
    fac_metrics_by_snap = db.get_factory_metrics_for_snapshots(snap_ids)

    legacy_fids: set[str] = set()
    if hide_legacy:
        for sid_metrics in fac_metrics_by_snap.values():
            for fkey, frow in sid_metrics.items():
                if frow.get("is_legacy"):
                    legacy_fids.add(str(fkey))
        for fkey, ov in (db.list_factory_overrides() or {}).items():
            if ov.get("is_legacy"):
                legacy_fids.add(str(fkey))
            else:
                legacy_fids.discard(str(fkey))

    active_muted_fps: set[str] = (
        set(db.list_active_alert_mutes().keys()) if not include_muted else set()
    )

    def _alert_is_excluded(alert_row: dict, rel_fid: str | None) -> bool:
        fp = str(alert_row.get("fingerprint") or "")
        if not include_muted and fp in active_muted_fps:
            return True
        if hide_legacy:
            if rel_fid and rel_fid in legacy_fids:
                return True
            low_title = str(alert_row.get("title") or "").lower()
            if "obsolete" in low_title or "(legacy)" in low_title:
                return True
        if plan_only:
            allowed = plan_factory_ids if plan_factory_ids is not None else set()
            if not rel_fid or rel_fid not in allowed:
                return True
        return False

    # 1. Resolved fixes: present in an earlier snapshot inside the window, absent in S_now
    now_alerts = alerts_by_snap.get(now_id, [])
    now_fps = {str(a["fingerprint"]) for a in now_alerts}
    now_active_unhealthy_fids: set[str] = set()
    now_starved_gen_fids: set[str] = set()
    now_starved_gen_titles: set[str] = set()
    now_starved_gen_classes: set[str] = set()
    now_has_fuel_supply_deficit = False

    for a in now_alerts:
        acode = str(a.get("code") or "")
        afid = _alert_factory_id(a)
        if acode in ACTIVE_UNHEALTHY_FACTORY_ALERT_CODES and afid:
            now_active_unhealthy_fids.add(afid)
        if acode == "GENERATOR_STARVED":
            if afid:
                now_starved_gen_fids.add(afid)
            atitle = str(a.get("title") or "").strip().lower()
            if atitle:
                now_starved_gen_titles.add(atitle)
            gcls = _extract_generator_class_name(a).lower()
            if gcls:
                now_starved_gen_classes.add(gcls)
        elif acode == "FUEL_SUPPLY_DEFICIT":
            now_has_fuel_supply_deficit = True

    last_seen: dict[str, tuple[int, int, dict]] = {}
    fps_by_snap: dict[int, set[str]] = {
        sid: {str(a["fingerprint"]) for a in alerts_by_snap.get(sid, [])}
        for sid in snap_ids
    }
    has_play_clock = any(int(s.get("play_duration_sec", 0)) > 0 for s in snaps_asc)

    for idx, snap in enumerate(snaps_asc[:-1]):
        sid = int(snap["id"])
        for alert_row in alerts_by_snap.get(sid, []):
            fp = str(alert_row["fingerprint"])
            if fp in now_fps:
                continue
            rel_fid = _alert_factory_id(alert_row)
            if factory_id is not None and rel_fid != factory_id:
                continue
            if _alert_is_excluded(alert_row, rel_fid):
                continue
            last_seen[fp] = (idx, sid, alert_row)

    other_resolved_fixes: list[ResolvedFixProof] = []
    factory_health_by_fid: dict[str, list[ResolvedFixProof]] = {}
    gen_starved_groups: dict[tuple[str, str], list[tuple[ResolvedFixProof, str]]] = {}

    for fp, (idx, last_sid, alert_row) in last_seen.items():
        s_last = snap_by_id[last_sid]
        s_resolved = snaps_asc[idx + 1]
        code = str(alert_row.get("code") or "")
        rel_fid = _alert_factory_id(alert_row)

        # 2-snapshot sustained recovery & flapper suppression when >= 3 snapshots exist
        if compared_snapshots >= 3:
            presence = [1 if fp in fps_by_snap.get(sid, set()) else 0 for sid in snap_ids]
            active_episodes = sum(
                1
                for k in range(len(presence))
                if presence[k] == 1 and (k == 0 or presence[k - 1] == 0)
            )
            # An alert that cleared and later re-appeared (episodes >= 2 / transitions >= 3)
            # is actively flapping rather than fixed.
            if active_episodes >= 2:
                continue

            absent_consecutive = (compared_snapshots - 1) - idx
            if absent_consecutive >= 2:
                if has_play_clock:
                    prev_clean_play = int(snaps_asc[-2].get("play_duration_sec", 0))
                    now_play = int(s_now.get("play_duration_sec", 0))
                    last_play = int(s_last.get("play_duration_sec", 0))
                    sustained_clean = now_play > prev_clean_play and now_play > last_play
                else:
                    sustained_clean = True
            else:
                sustained_clean = False

            has_topo_edit = False
            if rel_fid:
                prev_t = topo_by_snap.get(last_sid, {}).get(rel_fid)
                if prev_t is not None:
                    prev_hash = str(prev_t["topology_hash"])
                    for k in range(idx + 1, compared_snapshots):
                        curr_t = topo_by_snap.get(snap_ids[k], {}).get(rel_fid)
                        if curr_t is not None and str(curr_t["topology_hash"]) != prev_hash:
                            has_topo_edit = True
                            break

            if not (sustained_clean or has_topo_edit):
                continue

        fac_before = fac_metrics_by_snap.get(last_sid, {}).get(rel_fid) if rel_fid else None
        fac_after = fac_metrics_by_snap.get(now_id, {}).get(rel_fid) if rel_fid else None

        # Suppress false-positive factory health transitions and regressions
        if code in FACTORY_HEALTH_ALERT_CODES:
            if rel_fid and rel_fid in now_active_unhealthy_fids:
                continue
            if (
                fac_after is not None
                and str(fac_after.get("health_status") or "").strip().lower()
                in BAD_FACTORY_HEALTH_STATES
            ):
                continue
            if fac_before is not None and fac_after is not None:
                eff_before = float(fac_before.get("avg_efficiency", 0.0))
                eff_after = float(fac_after.get("avg_efficiency", 0.0))
                if eff_after < eff_before - 1.0:
                    continue
        # Suppress flickering individual GENERATOR_STARVED alerts while starvation persists
        elif code == "GENERATOR_STARVED":
            if rel_fid is not None:
                if rel_fid in now_starved_gen_fids:
                    continue
            else:
                norm_title = str(alert_row.get("title") or "").strip().lower()
                gen_cls = _extract_generator_class_name(alert_row).lower()
                if (
                    now_has_fuel_supply_deficit
                    or norm_title in now_starved_gen_titles
                    or (gen_cls and gen_cls in now_starved_gen_classes)
                ):
                    continue

        factory_name: str | None = None
        if rel_fid:
            factory_name = (
                (fac_after or fac_before or {}).get("name")
                or (
                    topo_by_snap.get(now_id, {}).get(rel_fid)
                    or topo_by_snap.get(last_sid, {}).get(rel_fid)
                    or {}
                ).get("factory_name")
                or rel_fid
            )

        proof_metrics = _build_resolved_fix_metrics(
            alert_row,
            fac_before=fac_before,
            fac_after=fac_after,
            snap_before=s_last,
            snap_after=s_now,
        )

        play_delta = max(
            0, int(s_now.get("play_duration_sec", 0)) - int(s_last.get("play_duration_sec", 0))
        )
        sev = str(alert_row.get("severity") or "warning")
        if sev not in ("critical", "warning", "info"):
            sev = "warning"

        proof = ResolvedFixProof(
            fingerprint=str(alert_row["fingerprint"]),
            code=code,
            category=str(alert_row["category"]),
            severity=sev,  # type: ignore[arg-type]
            title=str(alert_row["title"]),
            related_factory_id=alert_row.get("related_factory_id"),
            factory_name=factory_name,
            last_seen_snapshot_id=last_sid,
            resolved_at_snapshot_id=int(s_resolved["id"]),
            last_seen_timestamp=str(s_last["save_timestamp"]),
            resolved_at_timestamp=str(s_resolved["save_timestamp"]),
            play_duration_delta_sec=play_delta,
            metrics=proof_metrics,
        )

        if code in FACTORY_HEALTH_ALERT_CODES and rel_fid is not None:
            factory_health_by_fid.setdefault(rel_fid, []).append(proof)
        elif code == "GENERATOR_STARVED":
            group_key = (code, rel_fid or proof.title)
            gen_starved_groups.setdefault(group_key, []).append(
                (proof, _extract_generator_class_name(alert_row))
            )
        else:
            other_resolved_fixes.append(proof)

    resolved_fixes: list[ResolvedFixProof] = list(other_resolved_fixes)

    # Deduplicate factory health recoveries to at most one card per factory
    for proofs in factory_health_by_fid.values():
        winner = min(
            proofs,
            key=lambda r: (
                SEVERITY_RANK.get(r.severity, 9),
                -r.resolved_at_snapshot_id,
                -r.last_seen_snapshot_id,
                r.code,
            ),
        )
        resolved_fixes.append(winner)

    # Deduplicate genuinely recovered GENERATOR_STARVED alerts by (code, factory_id or title)
    for items in gen_starved_groups.values():
        winner, winner_gen_class = min(
            items,
            key=lambda pair: (
                SEVERITY_RANK.get(pair[0].severity, 9),
                -pair[0].resolved_at_snapshot_id,
                -pair[0].last_seen_snapshot_id,
                pair[0].fingerprint,
            ),
        )
        if len(items) > 1:
            winner = winner.model_copy(
                update={"title": _format_recovered_generators_title(winner_gen_class, len(items))}
            )
        resolved_fixes.append(winner)

    resolved_fixes.sort(
        key=lambda r: (
            -r.resolved_at_snapshot_id,
            SEVERITY_RANK.get(r.severity, 9),
            r.title,
        )
    )

    # 2. Topology edit events across consecutive snapshots
    recent_edits: list[TopologyEditEvent] = []
    for k in range(1, len(snaps_asc)):
        s_prev = snaps_asc[k - 1]
        s_curr = snaps_asc[k]
        prev_id = int(s_prev["id"])
        curr_id = int(s_curr["id"])
        prev_topos = topo_by_snap.get(prev_id, {})
        curr_topos = topo_by_snap.get(curr_id, {})

        candidate_keys = (
            [factory_id]
            if factory_id is not None
            else sorted(set(prev_topos.keys()) & set(curr_topos.keys()))
        )
        for fkey in candidate_keys:
            if fkey is None:
                continue
            if hide_legacy and fkey in legacy_fids:
                continue
            if plan_only and (plan_factory_ids is None or fkey not in plan_factory_ids):
                continue
            t_prev = prev_topos.get(fkey)
            t_curr = curr_topos.get(fkey)
            if t_prev is None or t_curr is None:
                continue
            if str(t_prev["topology_hash"]) == str(t_curr["topology_hash"]):
                continue

            summary, m_delta, p_delta, g_delta, c_changed = _format_topology_change_summary(
                t_prev, t_curr
            )
            fac_before = fac_metrics_by_snap.get(prev_id, {}).get(fkey)
            fac_after = fac_metrics_by_snap.get(now_id, {}).get(fkey)
            fname = (
                (fac_after or {}).get("name")
                or t_curr.get("factory_name")
                or (fac_before or {}).get("name")
                or t_prev.get("factory_name")
                or fkey
            )

            impact_metrics = _build_factory_comparison_metrics(
                fac_before,
                fac_after,
                snap_before=s_prev,
                snap_after=s_now,
                include_power_capacity=(g_delta != 0 or c_changed),
                max_outputs=2,
            )[:4]

            play_delta = max(
                0,
                int(s_now.get("play_duration_sec", 0)) - int(s_prev.get("play_duration_sec", 0)),
            )

            recent_edits.append(
                TopologyEditEvent(
                    factory_id=fkey,
                    factory_name=str(fname),
                    before_snapshot_id=prev_id,
                    after_snapshot_id=curr_id,
                    detected_at_timestamp=str(s_curr["save_timestamp"]),
                    play_duration_delta_sec=play_delta,
                    change_summary=summary,
                    machine_delta=m_delta,
                    pipe_delta=p_delta,
                    generator_delta=g_delta,
                    circuits_changed=c_changed,
                    impact_metrics=impact_metrics,
                )
            )

    recent_edits.sort(
        key=lambda e: (-e.after_snapshot_id, e.factory_name.lower(), e.factory_id)
    )

    return RecentFixesResponse(
        current_snapshot_id=now_id,
        compared_snapshots=compared_snapshots,
        resolved_fixes=resolved_fixes[:limit],
        recent_edits=recent_edits[:limit],
    )


def _build_rolling_delta(
    window_label: str,
    base_pt: FactoryHistoryPoint,
    latest_pt: FactoryHistoryPoint,
) -> FactoryRollingDelta:
    eff_b = round(float(base_pt.avg_efficiency), 2)
    eff_a = round(float(latest_pt.avg_efficiency), 2)
    eff_d = round(eff_a - eff_b, 2)
    pow_d = round(float(latest_pt.power_mw) - float(base_pt.power_mw), 2)
    play_d = max(0, int(latest_pt.play_duration_sec) - int(base_pt.play_duration_sec))

    base_out = {o.item_class: o for o in base_pt.outputs}
    latest_out = {o.item_class: o for o in latest_pt.outputs}
    ordered_classes = list(latest_out.keys()) + [
        ic for ic in base_out.keys() if ic not in latest_out
    ]

    output_deltas: list[FixProofMetric] = []
    for ic in ordered_classes[:3]:
        o_a = latest_out.get(ic)
        o_b = base_out.get(ic)
        name = (o_a.item_name if o_a else (o_b.item_name if o_b else ic))
        val_b = float(o_b.live_per_min) if o_b else 0.0
        val_a = float(o_a.live_per_min) if o_a else 0.0
        delta = round(val_a - val_b, 1)
        output_deltas.append(
            FixProofMetric(
                label=name,
                before_value=f"{val_b:.1f}",
                after_value=f"{val_a:.1f}",
                delta_text=f"{delta:+.1f}/m",
                unit="/min",
                improved=(delta >= 0.0),
            )
        )

    return FactoryRollingDelta(
        window_label=window_label,
        baseline_snapshot_id=base_pt.snapshot_id,
        play_duration_delta_sec=play_d,
        efficiency_before=eff_b,
        efficiency_after=eff_a,
        efficiency_delta=eff_d,
        power_delta_mw=pow_d,
        output_deltas=output_deltas,
    )


def compute_factory_history(
    db: Database,
    factory_id: str,
    *,
    limit: int = 24,
    fallback_factory_name: str | None = None,
    current_snapshot_id: int | None = None,
) -> FactoryHistoryResponse:
    """Return chronological sparkline history, rolling deltas, and auto-verified fixes for a factory."""
    metric_rows = db.get_factory_metric_history(factory_id, limit=limit)
    topo_rows = db.get_factory_topology_history(factory_id, limit=limit)

    if current_snapshot_id is not None and metric_rows:
        for idx, m in enumerate(metric_rows):
            if int(m["snapshot_id"]) == int(current_snapshot_id):
                metric_rows = metric_rows[: idx + 1]
                break

    topo_by_snap = {int(t["snapshot_id"]): t for t in topo_rows}

    points: list[FactoryHistoryPoint] = []
    prev_topo: dict | None = None

    for m in metric_rows:
        sid = int(m["snapshot_id"])
        curr_topo = topo_by_snap.get(sid)
        edit_detected = False
        edit_summary: str | None = None
        if (
            prev_topo is not None
            and curr_topo is not None
            and str(curr_topo["topology_hash"]) != str(prev_topo["topology_hash"])
        ):
            edit_detected = True
            edit_summary, _md, _pd, _gd, _cc = _format_topology_change_summary(
                prev_topo, curr_topo
            )
        if curr_topo is not None:
            prev_topo = curr_topo

        outputs: list[FactoryHistoryOutputPoint] = []
        for raw_out in m.get("outputs") or []:
            ic = str(raw_out.get("item_class") or "")
            if not ic:
                continue
            item_name = str(raw_out.get("display_name") or raw_out.get("item_name") or ic)
            live_val = float(raw_out.get("rate_per_min", raw_out.get("live_per_min", 0.0)) or 0.0)
            max_raw = raw_out.get("max_rate_per_min")
            if max_raw is None:
                max_raw = raw_out.get("max_per_min", live_val)
            max_val = float(max_raw or 0.0)
            outputs.append(
                FactoryHistoryOutputPoint(
                    item_class=ic,
                    item_name=item_name,
                    live_per_min=round(live_val, 2),
                    max_per_min=round(max_val, 2),
                )
            )

        points.append(
            FactoryHistoryPoint(
                snapshot_id=sid,
                save_timestamp=str(m["save_timestamp"]),
                play_duration_sec=int(m.get("play_duration_sec", 0)),
                avg_efficiency=round(float(m.get("avg_efficiency", 0.0)), 2),
                active_machines=int(m.get("active_machines", 0)),
                machine_count=int(m.get("machine_count", 0)),
                power_mw=round(float(m.get("power_mw", 0.0)), 2),
                health_status=str(m.get("health_status") or "healthy"),
                outputs=outputs,
                edit_detected=edit_detected,
                edit_summary=edit_summary,
            )
        )

    recent = compute_recent_fixes(
        db,
        window_snapshots=max(limit, 12),
        limit=25,
        factory_id=factory_id,
        current_snapshot_id=current_snapshot_id,
    )
    last_edit_event = recent.recent_edits[0] if recent.recent_edits else None

    rolling_deltas: list[FactoryRollingDelta] = []
    if len(points) >= 2:
        latest_pt = points[-1]
        prev_pt = points[-2]
        rolling_deltas.append(_build_rolling_delta("vs prev save", prev_pt, latest_pt))

        # Find a ~30m-60m ago baseline (or window start if distinct from prev)
        if len(points) >= 3:
            target_sec = latest_pt.play_duration_sec - 1800
            candidates = points[:-1]
            # Prefer a point within 20-60 min ago if available, else earliest point in window
            in_band = [
                p
                for p in candidates
                if 900 <= (latest_pt.play_duration_sec - p.play_duration_sec) <= 3600
            ]
            if in_band:
                mid_pt = min(in_band, key=lambda p: abs(p.play_duration_sec - target_sec))
                mid_label = "vs ~30m ago"
            else:
                mid_pt = points[0]
                mid_label = _format_play_delta_label(
                    latest_pt.play_duration_sec - mid_pt.play_duration_sec
                )
            if mid_pt.snapshot_id != prev_pt.snapshot_id:
                rolling_deltas.append(
                    _build_rolling_delta(mid_label, mid_pt, latest_pt)
                )

        # Automatic pre-edit baseline when an edit event was detected
        if last_edit_event is not None:
            pre_edit_pt = next(
                (p for p in points if p.snapshot_id == last_edit_event.before_snapshot_id),
                None,
            )
            if pre_edit_pt is not None:
                rolling_deltas.append(_build_rolling_delta("vs last edit", pre_edit_pt, latest_pt))

    factory_name = (
        str(metric_rows[-1]["name"])
        if metric_rows
        else (fallback_factory_name or factory_id)
    )

    eff_min_out: float | None = None
    eff_max_out: float | None = None
    stability_label: Literal[
        "steady", "oscillating", "batch_wave", "recovering", "degrading"
    ] = "steady"

    if points:
        effs = [float(p.avg_efficiency) for p in points]
        eff_min_val = min(effs)
        eff_max_val = max(effs)
        eff_min_out = round(eff_min_val, 1)
        eff_max_out = round(eff_max_val, 1)
        if len(points) >= 3:
            span = eff_max_val - eff_min_val
            health_transitions = sum(
                1
                for k in range(1, len(points))
                if points[k].health_status != points[k - 1].health_status
            )
            is_mono_up = all(effs[k] >= effs[k - 1] - 1.5 for k in range(1, len(effs)))
            is_mono_down = all(effs[k] <= effs[k - 1] + 1.5 for k in range(1, len(effs)))
            if is_mono_up and effs[-1] >= effs[0] + 8.0:
                stability_label = "recovering"
            elif is_mono_down and effs[-1] <= effs[0] - 8.0:
                stability_label = "degrading"
            elif span >= 25.0 and eff_max_val >= 70.0:
                stability_label = "batch_wave"
            elif health_transitions >= 2 or (not is_mono_up and not is_mono_down and span >= 5.0):
                stability_label = "oscillating"
            else:
                stability_label = "steady"

    return FactoryHistoryResponse(
        factory_id=factory_id,
        factory_name=factory_name,
        snapshot_count=len(points),
        points=points,
        rolling_deltas=rolling_deltas,
        last_edit_event=last_edit_event,
        recent_fixes=recent.resolved_fixes,
        efficiency_min=eff_min_out,
        efficiency_max=eff_max_out,
        stability_label=stability_label,
    )


def annotate_alert_stability(
    db: Database | None,
    alerts: list[AlertItem],
    *,
    window_snapshots: int = 10,
    current_snapshot_id: int | None = None,
) -> list[AlertItem]:
    """Annotate alerts with oscillation and batch-wave stability metadata over recent snapshots."""
    if db is None or not alerts:
        return list(alerts)

    snaps_desc = db.list_snapshots(limit=max(window_snapshots, 1) * 2 if current_snapshot_id is not None else max(window_snapshots, 1))
    if not snaps_desc:
        return list(alerts)

    snaps_asc = list(reversed(snaps_desc))
    if current_snapshot_id is not None:
        for idx, s in enumerate(snaps_asc):
            if int(s["id"]) == int(current_snapshot_id):
                snaps_asc = snaps_asc[: idx + 1]
                break
    snaps_asc = snaps_asc[-max(window_snapshots, 1) :]

    snap_ids = [int(s["id"]) for s in snaps_asc]
    if len(snap_ids) < 3:
        return list(alerts)

    alerts_by_snap = db.get_alerts_for_snapshots(snap_ids)
    fac_metrics_by_snap = db.get_factory_metrics_for_snapshots(snap_ids)
    fps_by_snap: dict[int, set[str]] = {
        sid: {str(r["fingerprint"]) for r in alerts_by_snap.get(sid, [])}
        for sid in snap_ids
    }

    annotated: list[AlertItem] = []
    win_len = len(snap_ids)
    for alert in alerts:
        fp = alert.fingerprint
        presence = [1 if fp in fps_by_snap.get(sid, set()) else 0 for sid in snap_ids]
        active_count = sum(presence)
        transitions = sum(
            1 for k in range(1, len(presence)) if presence[k] != presence[k - 1]
        )

        rel_fid = alert.related_factory_id or (
            alert.entity_id if alert.entity_type == "factory" else None
        )
        effs: list[float] = []
        if rel_fid:
            for sid in snap_ids:
                row = fac_metrics_by_snap.get(sid, {}).get(rel_fid)
                if row is not None:
                    effs.append(float(row.get("avg_efficiency", 0.0)))

        eff_range_min: float | None = None
        eff_range_max: float | None = None
        span = 0.0
        eff_max = 0.0
        if len(effs) >= 3:
            eff_min = min(effs)
            eff_max = max(effs)
            span = eff_max - eff_min
            if span >= 2.0:
                eff_range_min = round(eff_min, 1)
                eff_range_max = round(eff_max, 1)

        stability_state: Literal["steady", "oscillating", "batch_wave"]
        if len(effs) >= 3 and span >= 25.0 and eff_max >= 70.0:
            stability_state = "batch_wave"
        elif transitions >= 2:
            stability_state = "oscillating"
        else:
            stability_state = "steady"

        annotated.append(
            alert.model_copy(
                update={
                    "stability_state": stability_state,
                    "active_snapshots_count": active_count,
                    "window_snapshots_count": win_len,
                    "efficiency_range_min": eff_range_min,
                    "efficiency_range_max": eff_range_max,
                }
            )
        )

    return annotated
