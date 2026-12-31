"""Unified Alert Engine with deterministic fingerprints, Legacy filtering, and SQLite mutes.

Aggregates findings across:
- Power grid deficits (inferred=True, NO fuse_triggered) and starved/disconnected generators
- Factory health (unpowered [inferred], starving, back-pressured, degraded/critical)
- Train diagnostics (flipped platform mode, noop stops, car/bay mismatch, derailed, stalled [inferred], etc.)
- Rail signal diagnostics (missing path/block signals, unpaired two-way, unreachable stops)
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.infra.db import Database
from app.schemas import (
    AlertItem,
    AlertListResponse,
    AlertSeverity,
    Vec3M,
)

SEVERITY_RANK: dict[AlertSeverity, int] = {
    "critical": 0,
    "warning": 1,
    "info": 2,
}


def make_alert_fingerprint(category: str, code: str, entity_id: str) -> str:
    """Build a stable deterministic fingerprint across saves for the same entity + issue."""
    digest = hashlib.sha256(f"{category}|{code}|{entity_id}".encode("utf-8")).hexdigest()[:12]
    return f"{category}:{code.lower()}:{digest}"


def _build_power_alerts(power_result: Any) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if power_result is None:
        return alerts

    response = getattr(power_result, "response", None)
    centroids: dict[int, tuple[float, float]] = getattr(power_result, "circuit_centroids", {}) or {}
    drain_etas: dict[int, float | None] = getattr(power_result, "battery_drain_eta_min", {}) or {}

    if response is not None:
        for circuit in response.circuits:
            cx, cy = centroids.get(circuit.circuit_id, (0.0, 0.0))
            pos = Vec3M(x=cx, y=cy, z=0.0) if (cx != 0.0 or cy != 0.0) else None
            if circuit.deficit_inferred:
                eta = drain_etas.get(circuit.circuit_id)
                eta_note = f" Battery drain ETA: {eta:.1f} min." if eta is not None else ""
                alerts.append(
                    AlertItem(
                        fingerprint=make_alert_fingerprint(
                            "power", "POWER_DEFICIT_INFERRED", f"circuit:{circuit.circuit_id}"
                        ),
                        severity="critical",
                        category="power",
                        code="POWER_DEFICIT_INFERRED",
                        title=f"Power Circuit #{circuit.circuit_id} deficit inferred",
                        detail=(
                            f"Consumption {circuit.consumption_mw:.1f} MW exceeds capacity "
                            f"{circuit.capacity_mw:.1f} MW.{eta_note}"
                        ),
                        inferred=True,
                        is_legacy=False,
                        entity_type="power_circuit",
                        entity_id=str(circuit.circuit_id),
                        pos_m=pos,
                        deep_link=f"/power?circuit={circuit.circuit_id}",
                    )
                )

            for fuel in circuit.fuel_supplies:
                if fuel.status == "deficit":
                    alerts.append(
                        AlertItem(
                            fingerprint=make_alert_fingerprint(
                                "power",
                                "FUEL_SUPPLY_DEFICIT",
                                f"circuit:{circuit.circuit_id}:{fuel.fuel_item_class}",
                            ),
                            severity="warning",
                            category="power",
                            code="FUEL_SUPPLY_DEFICIT",
                            title=f"Circuit #{circuit.circuit_id} {fuel.fuel_item_name} supply shortfall",
                            detail=(
                                f"Demand {fuel.demand_per_min:.1f} {fuel.unit} exceeds "
                                f"live supply {fuel.supply_per_min:.1f} {fuel.unit}."
                            ),
                            inferred=True,
                            is_legacy=False,
                            entity_type="power_circuit",
                            entity_id=str(circuit.circuit_id),
                            pos_m=pos,
                            deep_link=f"/power?circuit={circuit.circuit_id}",
                        )
                    )

    for gen in getattr(power_result, "starved_generators", []) or []:
        actor_id = str(gen.get("actor_id", ""))
        b_name = str(gen.get("building_name", "Generator"))
        reason = str(gen.get("reason", "no_fuel"))
        cid = gen.get("circuit_id")
        pos_tuple = gen.get("pos_m")
        pos = (
            Vec3M(x=round(pos_tuple[0], 2), y=round(pos_tuple[1], 2), z=round(pos_tuple[2], 2))
            if pos_tuple
            else None
        )
        code = "GENERATOR_DISCONNECTED" if reason == "disconnected" else "GENERATOR_STARVED"
        title = (
            f"{b_name} disconnected from grid"
            if reason == "disconnected"
            else f"{b_name} inactive or out of fuel"
        )
        detail = (
            f"{b_name} ({actor_id.rsplit('.', 1)[-1]}) is not connected to a power circuit."
            if reason == "disconnected"
            else f"{b_name} on Circuit #{cid} has zero dynamic production or no cached fuel."
        )
        alerts.append(
            AlertItem(
                fingerprint=make_alert_fingerprint("power", code, actor_id),
                severity="warning",
                category="power",
                code=code,
                title=title,
                detail=detail,
                inferred=False,
                is_legacy=False,
                entity_type="generator",
                entity_id=actor_id,
                pos_m=pos,
                deep_link=f"/map?actor={actor_id}",
            )
        )

    return alerts


def _build_factory_alerts(factories_result: Any) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if factories_result is None:
        return alerts

    factories = getattr(factories_result, "factories", None) or getattr(
        factories_result, "summaries", []
    )
    for fac in factories:
        fid = fac.factory_id
        fname = fac.name
        is_legacy = bool(getattr(fac, "is_legacy", False))
        pos = getattr(fac, "centroid_m", None)
        health = getattr(fac, "health_status", "healthy")
        inferred_flags = list(getattr(fac, "inferred_flags", []) or [])
        machines = getattr(fac, "machines", None) or []

        starving_count = sum(1 for m in machines if getattr(m, "health_status", "") == "starving")
        back_pressured_count = sum(
            1 for m in machines if getattr(m, "health_status", "") == "back_pressured"
        )
        unpowered_count = sum(1 for m in machines if getattr(m, "health_status", "") == "unpowered")

        if health == "unpowered" or unpowered_count > 0 or "unpowered" in inferred_flags:
            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", "FACTORY_UNPOWERED", fid),
                    severity="critical",
                    category="factory",
                    code="FACTORY_UNPOWERED",
                    title=f"{fname}: unpowered machines inferred",
                    detail=(
                        f"{unpowered_count or fac.machine_count} machine(s) inferred unpowered "
                        f"from power circuit balance."
                    ),
                    inferred=True,
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/map?factory={fid}",
                )
            )

        if starving_count > 0:
            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", "FACTORY_STARVING", fid),
                    severity="warning" if starving_count < max(1, fac.machine_count // 2) else "critical",
                    category="factory",
                    code="FACTORY_STARVING",
                    title=f"{fname}: {starving_count} machine(s) starving for inputs",
                    detail=(
                        f"{starving_count}/{fac.machine_count} machines missing input batches "
                        f"(avg efficiency {fac.avg_efficiency:.1f}%)."
                    ),
                    inferred=False,
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/factories/{fid}/3d",
                )
            )

        if back_pressured_count > 0:
            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", "FACTORY_BACK_PRESSURED", fid),
                    severity="info" if back_pressured_count < max(1, fac.machine_count // 2) else "warning",
                    category="factory",
                    code="FACTORY_BACK_PRESSURED",
                    title=f"{fname}: {back_pressured_count} machine(s) back-pressured",
                    detail=(
                        f"{back_pressured_count}/{fac.machine_count} machines have output "
                        f"inventories >= 90% full."
                    ),
                    inferred=False,
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/factories/{fid}/3d",
                )
            )

        if (
            health in ("critical", "warning", "degraded")
            and starving_count == 0
            and back_pressured_count == 0
            and unpowered_count == 0
        ):
            sev: AlertSeverity = "critical" if health == "critical" else "warning"
            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", f"FACTORY_{health.upper()}", fid),
                    severity=sev,
                    category="factory",
                    code=f"FACTORY_{health.upper()}",
                    title=f"{fname}: factory health {health}",
                    detail=(
                        f"{fac.active_machines}/{fac.machine_count} machines active "
                        f"(avg efficiency {fac.avg_efficiency:.1f}%)."
                    ),
                    inferred=bool(inferred_flags),
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/map?factory={fid}",
                )
            )

    return alerts


def _build_train_alerts(trains_result: Any) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if trains_result is None:
        return alerts

    for tr in getattr(trains_result, "trains", []) or []:
        tid = tr.train_id
        tname = tr.name
        pos = getattr(tr, "pos_m", None)
        for diag in getattr(tr, "diagnostics", []) or []:
            # Skip informational DOCKED_AT_SAVE unless warning/critical
            if diag.code == "DOCKED_AT_SAVE" and diag.severity == "info":
                continue
            target_key = f"{tid}:{diag.stop_index}:{diag.platform_actor_id or diag.station_id or ''}"
            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("train", diag.code, target_key),
                    severity=diag.severity,
                    category="train",
                    code=diag.code,
                    title=f"{tname}: {diag.code.replace('_', ' ').title()}",
                    detail=diag.message,
                    inferred=bool(diag.inferred),
                    is_legacy=False,
                    entity_type="train",
                    entity_id=tid,
                    pos_m=pos,
                    deep_link=f"/trains?train={tid}",
                )
            )

    return alerts


def _build_rail_alerts(rail_diagnostics: Any) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if rail_diagnostics is None:
        return alerts

    for issue in getattr(rail_diagnostics, "issues", []) or []:
        entity_id = issue.actor_id or issue.station_id or issue.train_id or issue.title
        alerts.append(
            AlertItem(
                fingerprint=make_alert_fingerprint("rail", issue.code, str(entity_id)),
                severity=issue.severity,
                category="rail",
                code=issue.code,
                title=issue.title,
                detail=issue.detail,
                inferred=bool(issue.inferred),
                is_legacy=False,
                entity_type="rail_signal" if issue.actor_id else "station",
                entity_id=str(entity_id),
                pos_m=issue.pos_m,
                deep_link=f"/rails?actor={entity_id}" if issue.actor_id else "/rails",
            )
        )

    return alerts


def analyze_alerts(
    *,
    snapshot_id: int = 0,
    save_hash: str = "",
    hide_legacy: bool = True,
    include_muted: bool = False,
    power_result: Any | None = None,
    factories_result: Any | None = None,
    trains_result: Any | None = None,
    rail_diagnostics: Any | None = None,
    db: Database | None = None,
) -> AlertListResponse:
    """Aggregate, deduplicate, mute-filter, and sort alerts across all analysis engines."""
    raw_alerts: list[AlertItem] = []
    raw_alerts.extend(_build_power_alerts(power_result))
    raw_alerts.extend(_build_factory_alerts(factories_result))
    raw_alerts.extend(_build_train_alerts(trains_result))
    raw_alerts.extend(_build_rail_alerts(rail_diagnostics))

    # Deduplicate by fingerprint (preserving first occurrence)
    deduped: dict[str, AlertItem] = {}
    for item in raw_alerts:
        if item.fingerprint not in deduped:
            deduped[item.fingerprint] = item

    active_mutes = db.list_active_alert_mutes() if db is not None else {}

    filtered: list[AlertItem] = []
    for alert in deduped.values():
        if hide_legacy and alert.is_legacy:
            continue
        mute_row = active_mutes.get(alert.fingerprint)
        if mute_row is not None:
            alert = alert.model_copy(
                update={
                    "muted": True,
                    "muted_until": mute_row.get("muted_until"),
                    "mute_reason": mute_row.get("reason"),
                }
            )
            if not include_muted:
                continue
        filtered.append(alert)

    filtered.sort(
        key=lambda a: (
            a.muted,
            SEVERITY_RANK.get(a.severity, 9),
            a.category,
            a.code,
            a.fingerprint,
        )
    )

    critical_count = sum(1 for a in filtered if not a.muted and a.severity == "critical")
    warning_count = sum(1 for a in filtered if not a.muted and a.severity == "warning")
    info_count = sum(1 for a in filtered if not a.muted and a.severity == "info")

    return AlertListResponse(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        critical_count=critical_count,
        warning_count=warning_count,
        info_count=info_count,
        alerts=filtered,
    )
