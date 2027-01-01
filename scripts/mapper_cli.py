#!/usr/bin/env python3
"""Zero-dependency CLI for Satisfactory Mapper.

Read-only / preview-only for `.sav` files and the Dedicated Server. Metadata
annotation subcommands (`set-factory`, `set-station`, `upload-plan`) and patch
proposal inbox subcommands (`propose-patch`, `proposals`, `dismiss-proposal`)
modify ONLY Satisfactory Mapper's own SQLite database and local
factory-plan.v1.json file.

Uses only Python 3 standard library modules so any system python3 can run it.
Environment variables:
  MAPPER_URL      Base URL of Satisfactory Mapper (default: http://localhost:8000)
  MAPPER_API_KEY  Optional API key sent as X-API-Key header
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any


DEFAULT_MAPPER_URL = "http://localhost:8000"
DEFAULT_TIMEOUT_SEC = 30.0


class MapperClientError(RuntimeError):
    """Raised when a Satisfactory Mapper HTTP request fails."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class MapperClient:
    """Minimal stdlib HTTP client for Satisfactory Mapper read/preview endpoints."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SEC,
    ) -> None:
        raw_url = base_url if base_url is not None else os.environ.get("MAPPER_URL", DEFAULT_MAPPER_URL)
        self.base_url = (raw_url or DEFAULT_MAPPER_URL).rstrip("/")
        raw_key = api_key if api_key is not None else os.environ.get("MAPPER_API_KEY", "")
        self.api_key = raw_key.strip() if raw_key else ""
        self.timeout = timeout

    def _build_url(self, path: str, params: dict[str, Any] | None = None) -> str:
        url = f"{self.base_url}{path}"
        if params:
            encoded_pairs: list[tuple[str, str]] = []
            for key, value in params.items():
                if value is None:
                    continue
                if isinstance(value, bool):
                    encoded_pairs.append((key, "true" if value else "false"))
                else:
                    encoded_pairs.append((key, str(value)))
            if encoded_pairs:
                url = f"{url}?{urllib.parse.urlencode(encoded_pairs)}"
        return url

    def request_raw(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        accept: str = "application/json",
    ) -> str:
        url = self._build_url(path, params)
        headers: dict[str, str] = {"Accept": accept}
        if self.api_key:
            headers["X-API-Key"] = self.api_key

        data: bytes | None = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw_bytes = resp.read()
                return raw_bytes.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body_text = exc.read().decode("utf-8", errors="replace").strip()
                if body_text:
                    try:
                        parsed = json.loads(body_text)
                        detail = str(parsed.get("detail") or body_text)
                    except json.JSONDecodeError:
                        detail = body_text
            except Exception:
                detail = str(exc.reason)
            raise MapperClientError(
                f"HTTP {exc.code} from {method} {url}: {detail}",
                status_code=exc.code,
            ) from exc
        except urllib.error.URLError as exc:
            raise MapperClientError(
                f"Cannot reach Satisfactory Mapper at {self.base_url}: {exc.reason}"
            ) from exc
        except TimeoutError as exc:
            raise MapperClientError(
                f"Request timed out contacting Satisfactory Mapper at {self.base_url}"
            ) from exc

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
    ) -> Any:
        text = self.request_raw(
            method,
            path,
            params=params,
            json_body=json_body,
            accept="application/json",
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise MapperClientError(
                f"Invalid JSON returned from {method} {path}: {exc}"
            ) from exc

    def request_multipart(
        self,
        method: str,
        path: str,
        *,
        field_name: str,
        filename: str,
        content: bytes,
        content_type: str = "application/json",
    ) -> Any:
        url = self._build_url(path)
        boundary = f"----SatisfactoryMapperCLIBoundary{uuid.uuid4().hex}"
        safe_filename = filename.replace('"', "")
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        if self.api_key:
            headers["X-API-Key"] = self.api_key

        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body_text = exc.read().decode("utf-8", errors="replace").strip()
                if body_text:
                    try:
                        parsed = json.loads(body_text)
                        detail = str(parsed.get("detail") or body_text)
                    except json.JSONDecodeError:
                        detail = body_text
            except Exception:
                detail = str(exc.reason)
            raise MapperClientError(
                f"HTTP {exc.code} from {method} {url}: {detail}",
                status_code=exc.code,
            ) from exc
        except urllib.error.URLError as exc:
            raise MapperClientError(
                f"Cannot reach Satisfactory Mapper at {self.base_url}: {exc.reason}"
            ) from exc
        except TimeoutError as exc:
            raise MapperClientError(
                f"Request timed out contacting Satisfactory Mapper at {self.base_url}"
            ) from exc

        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise MapperClientError(
                f"Invalid JSON returned from {method} {path}: {exc}"
            ) from exc


def resolve_factory_id(
    client: MapperClient, query: str, *, plan_only: bool = False
) -> str:
    """Resolve an exact factory ID or case-insensitive substring via /api/factories."""
    params: dict[str, Any] = {"hide_legacy": False}
    if plan_only:
        params["plan_only"] = True
    payload = client.request_json("GET", "/api/factories", params=params)
    factories = payload.get("factories", []) if isinstance(payload, dict) else []
    needle = query.strip().lower()
    if not needle:
        raise MapperClientError("Factory ID or query must not be empty.")

    # 1. Exact ID or name match
    for fac in factories:
        fid = str(fac.get("factory_id", ""))
        name = str(fac.get("name", ""))
        custom_name = str(fac.get("custom_name") or "")
        if needle in (fid.lower(), name.lower(), custom_name.lower()) and fid:
            return fid

    # 2. Substring match
    matches: list[dict[str, Any]] = []
    for fac in factories:
        fid = str(fac.get("factory_id", ""))
        name = str(fac.get("name", ""))
        custom_name = str(fac.get("custom_name") or "")
        haystack = f"{fid} {name} {custom_name}".lower()
        if needle in haystack:
            matches.append(fac)

    if len(matches) == 1:
        return str(matches[0]["factory_id"])
    if not matches:
        raise MapperClientError(f"No factory matched query '{query}'.")

    options = ", ".join(
        f"{m.get('factory_id')} ({m.get('name')})" for m in matches[:10]
    )
    raise MapperClientError(
        f"Multiple factories matched '{query}' ({len(matches)} matches): {options}. "
        "Please specify a more exact factory ID or name."
    )


def resolve_train_id(
    client: MapperClient, query: str, *, plan_only: bool = False
) -> str:
    """Resolve an exact train ID or case-insensitive substring via /api/trains."""
    params = {"plan_only": True} if plan_only else None
    payload = client.request_json("GET", "/api/trains", params=params)
    trains = payload.get("trains", []) if isinstance(payload, dict) else []
    needle = query.strip().lower()
    if not needle:
        raise MapperClientError("Train ID or query must not be empty.")

    for tr in trains:
        tid = str(tr.get("train_id", ""))
        actor_id = str(tr.get("actor_id", ""))
        name = str(tr.get("name", ""))
        if needle in (tid.lower(), actor_id.lower(), name.lower()) and tid:
            return tid

    matches: list[dict[str, Any]] = []
    for tr in trains:
        tid = str(tr.get("train_id", ""))
        name = str(tr.get("name", ""))
        if needle in f"{tid} {name}".lower():
            matches.append(tr)

    if len(matches) == 1:
        return str(matches[0]["train_id"])
    if not matches:
        raise MapperClientError(f"No train matched query '{query}'.")

    options = ", ".join(f"{m.get('train_id')} ({m.get('name')})" for m in matches[:10])
    raise MapperClientError(
        f"Multiple trains matched '{query}' ({len(matches)} matches): {options}. "
        "Please specify a more exact train ID or name."
    )


def resolve_station_id(client: MapperClient, query: str) -> str:
    """Resolve an exact station ID or case-insensitive substring via /api/stations."""
    payload = client.request_json("GET", "/api/stations")
    stations = payload.get("stations", []) if isinstance(payload, dict) else []
    needle = query.strip().lower()
    if not needle:
        raise MapperClientError("Station ID or query must not be empty.")

    for st in stations:
        sid = str(st.get("station_id", ""))
        actor_id = str(st.get("actor_id", ""))
        ident = str(st.get("identifier_path", ""))
        name = str(st.get("name", ""))
        raw_name = str(st.get("raw_name") or "")
        if needle in (sid.lower(), actor_id.lower(), ident.lower(), name.lower(), raw_name.lower()) and sid:
            return sid

    matches = [
        st for st in stations
        if needle
        in f"{st.get('station_id', '')} {st.get('name', '')} {st.get('raw_name') or ''} {st.get('concise_label') or ''}".lower()
    ]
    if len(matches) == 1:
        return str(matches[0]["station_id"])
    if not matches:
        raise MapperClientError(f"No station matched query '{query}'.")

    options = ", ".join(f"{m.get('station_id')} ({m.get('name')})" for m in matches[:10])
    raise MapperClientError(
        f"Multiple stations matched '{query}' ({len(matches)} matches): {options}. "
        "Please specify a more exact station ID or name."
    )


def _parse_bool_arg(raw: str) -> bool:
    val = raw.strip().lower()
    if val in ("true", "1", "yes", "y"):
        return True
    if val in ("false", "0", "no", "n"):
        return False
    raise argparse.ArgumentTypeError(f"Expected boolean true/false, got '{raw}'.")


def _fmt_num(val: Any, decimals: int = 1) -> str:
    if val is None:
        return "n/a"
    try:
        return f"{float(val):.{decimals}f}"
    except (TypeError, ValueError):
        return str(val)


def format_factory_detail(detail: dict[str, Any]) -> str:
    """Render concise human/LLM-friendly summary of FactoryDetail."""
    lines: list[str] = []
    fid = detail.get("factory_id", "unknown")
    name = detail.get("custom_name") or detail.get("name") or fid
    health = detail.get("health_status", "unknown")
    legacy_tag = " [LEGACY]" if detail.get("is_legacy") else ""
    lines.append(f"Factory: {name} ({fid}){legacy_tag}")

    eff = detail.get("avg_efficiency", 0.0)
    eff_pct = eff * 100.0 if isinstance(eff, (int, float)) and eff <= 1.0 else eff
    active = detail.get("active_machines", 0)
    total = detail.get("machine_count", 0)
    power = detail.get("power_mw", 0.0)
    centroid = detail.get("centroid_m") or {}
    pos_str = (
        f"({_fmt_num(centroid.get('x'), 0)}m, {_fmt_num(centroid.get('y'), 0)}m, {_fmt_num(centroid.get('z'), 0)}m)"
        if centroid
        else "n/a"
    )
    region_lbl = detail.get("region_label")
    region_part = f" | Region: {region_lbl}" if region_lbl else ""
    lines.append(
        f"Status: {health} | Machines: {active}/{total} active | Efficiency: {_fmt_num(eff_pct, 1)}% | "
        f"Power: {_fmt_num(power, 1)} MW | Pos: {pos_str}{region_part}"
    )

    inferred_flags = detail.get("inferred_flags") or []
    if inferred_flags:
        lines.append(f"Inferred flags: {', '.join(str(f) for f in inferred_flags)}")

    # Net flows (outputs and inputs)
    outputs = detail.get("outputs") or []
    inputs = detail.get("inputs") or []
    lines.append("")
    lines.append("Net Flows:")
    if outputs:
        for item in outputs:
            max_r = item.get("max_rate_per_min")
            max_str = f" / max {_fmt_num(max_r)}" if max_r is not None else ""
            inf = " [inferred]" if item.get("inferred") else ""
            lines.append(
                f"  OUT {item.get('display_name', item.get('item_class'))}: "
                f"{_fmt_num(item.get('rate_per_min'))}{max_str} {item.get('unit', 'items/min')}{inf}"
            )
    else:
        lines.append("  OUT: none")

    if inputs:
        for item in inputs:
            max_r = item.get("max_rate_per_min")
            max_str = f" / max {_fmt_num(max_r)}" if max_r is not None else ""
            inf = " [inferred]" if item.get("inferred") else ""
            lines.append(
                f"  IN  {item.get('display_name', item.get('item_class'))}: "
                f"{_fmt_num(item.get('rate_per_min'))}{max_str} {item.get('unit', 'items/min')}{inf}"
            )
    else:
        lines.append("  IN : none")

    # Extractors
    extractors = detail.get("extractors") or []
    lines.append("")
    lines.append(f"Extractors ({len(extractors)}):")
    if extractors:
        for ext in extractors:
            shared = int(ext.get("shared_factory_count", 1) or 1)
            shared_tag = f" [shared x{shared}]" if shared > 1 else ""
            inf_tag = " [rate inferred]" if ext.get("rate_inferred") else ""
            lines.append(
                f"  - {ext.get('building_name', 'Extractor')} ({ext.get('resource_name', 'Unknown')}, "
                f"{ext.get('purity', 'unknown')}): {_fmt_num(ext.get('rate_per_min'))}/min, "
                f"{_fmt_num(ext.get('clock_pct'), 0)}% clock, {ext.get('health_status', 'unknown')}, "
                f"{_fmt_num(ext.get('distance_m'), 0)}m away{shared_tag}{inf_tag}"
            )
    else:
        lines.append("  (none linked)")

    # Rail terminal / attached stations
    stations = detail.get("attached_stations") or []
    lines.append("")
    lines.append(f"Rail Terminal ({len(stations)} station(s)):")
    if stations:
        for st in stations:
            label = st.get("concise_label") or st.get("raw_name") or st.get("station_id")
            pdir = st.get("physical_direction", "empty")
            mismatch = " [DIRECTION MISMATCH]" if st.get("direction_mismatch") else ""
            lines.append(f"  - {label} ({pdir}){mismatch}")
            bays = st.get("bay_strip") or []
            if bays:
                bay_parts = []
                for b in bays:
                    item_lbl = b.get("item_name") or b.get("item_class") or "empty"
                    bay_parts.append(
                        f"B{b.get('bay_index')}:{b.get('mode')}/{b.get('kind')}({item_lbl} {_fmt_num(b.get('fill_pct'), 0)}%)"
                    )
                lines.append(f"    Bays: {' | '.join(bay_parts)}")
            visiting = st.get("visiting_trains") or []
            if visiting:
                tr_names = ", ".join(str(v.get("train_name") or v.get("train_id")) for v in visiting)
                lines.append(f"    Trains: {tr_names}")
    else:
        serving = detail.get("serving_stations") or []
        if serving:
            lines.append(f"  Serving stations: {', '.join(str(s) for s in serving)}")
        else:
            lines.append("  (none attached)")

    # Machines / recipes
    machines = detail.get("machines") or []
    recipe_summary = detail.get("recipe_summary") or []
    lines.append("")
    lines.append(f"Machines ({len(machines)} listed):")
    if recipe_summary:
        for rs in recipe_summary[:15]:
            rname = rs.get("recipe_name") or rs.get("recipe") or "No Recipe"
            bname = rs.get("building_name") or rs.get("building") or ""
            cnt = rs.get("count") or rs.get("machine_count") or 0
            b_part = f" ({bname})" if bname else ""
            lines.append(f"  - {cnt}x {rname}{b_part}")
    elif machines:
        by_recipe: dict[str, int] = {}
        for m in machines:
            key = f"{m.get('building_name', 'Machine')} :: {m.get('recipe_name') or 'No Recipe'}"
            by_recipe[key] = by_recipe.get(key, 0) + 1
        for key, cnt in sorted(by_recipe.items(), key=lambda kv: (-kv[1], kv[0]))[:15]:
            lines.append(f"  - {cnt}x {key}")

    unhealthy = [m for m in machines if m.get("health_status") not in (None, "healthy")]
    if unhealthy:
        status_counts: dict[str, int] = {}
        for m in unhealthy:
            st_key = str(m.get("health_status", "unknown"))
            status_counts[st_key] = status_counts.get(st_key, 0) + 1
        summary_str = ", ".join(f"{k}: {v}" for k, v in sorted(status_counts.items()))
        lines.append(f"  Non-healthy machines ({len(unhealthy)}): {summary_str}")

    # Alerts
    alerts = detail.get("alerts") or []
    if alerts:
        lines.append("")
        lines.append(f"Alerts ({len(alerts)}):")
        for al in alerts:
            inf = " [inferred]" if al.get("inferred") else ""
            lines.append(
                f"  - [{str(al.get('severity', 'info')).upper()}] {al.get('code')}: {al.get('title')}{inf}"
            )

    return "\n".join(lines)


def format_train_detail(detail: dict[str, Any]) -> str:
    """Render concise human/LLM-friendly summary of TrainDetail."""
    lines: list[str] = []
    tid = detail.get("train_id", "unknown")
    name = detail.get("name") or tid
    consist = detail.get("consist", "")
    lines.append(f"Train: {name} ({tid}) | Consist: {consist}")

    flags: list[str] = []
    if not detail.get("self_driving_enabled", True):
        flags.append("SELF_DRIVING_OFF")
    if detail.get("is_derailed"):
        flags.append("DERAILED")
    if detail.get("stalled_inferred"):
        flags.append("STALLED[inferred]")
    if detail.get("is_docked"):
        flags.append("DOCKED")
    if detail.get("is_push_pull"):
        flags.append("push-pull")
    flag_str = ", ".join(flags) if flags else "running"

    lines.append(
        f"State: {flag_str} | Locos: {detail.get('loco_count', 0)}, Wagons: {detail.get('wagon_count', 0)} | "
        f"Issues: {detail.get('issue_count', 0)}"
    )
    lines.append(
        f"Loop: {detail.get('stop_count', 0)} stops, {_fmt_num(detail.get('loop_distance_m'), 0)} m, "
        f"est {_fmt_num(detail.get('est_loop_min'), 2)} min, max car fill {_fmt_num(detail.get('max_car_fill_pct'), 0)}%"
    )

    vehicles = detail.get("vehicles") or []
    if vehicles:
        lines.append("")
        lines.append(f"Vehicles ({len(vehicles)}):")
        for v in vehicles:
            inv_items = ", ".join(
                f"{it.get('display_name')}={_fmt_num(it.get('quantity'), 0)}"
                for it in (v.get("inventory") or [])[:3]
            )
            inv_part = f" [{inv_items}]" if inv_items else ""
            rev_tag = " (reversed)" if v.get("is_orientation_reversed") else ""
            lines.append(
                f"  Slot {v.get('slot_index')}: {v.get('vehicle_kind')} ({v.get('cargo_type')}, "
                f"{_fmt_num(v.get('fill_pct'), 0)}%){rev_tag}{inv_part}"
            )

    stops = detail.get("stops") or []
    if stops:
        lines.append("")
        lines.append(f"Timetable Stops ({len(stops)}):")
        for st in stops:
            cur = " <-- CURRENT" if st.get("is_current_stop") else ""
            reach = "" if st.get("reachable_from_prev", True) else " [UNREACHABLE]"
            dist = st.get("distance_to_next_m")
            dist_part = f", next {_fmt_num(dist, 0)}m" if dist is not None else ""
            drs = st.get("docking_rule_set") or {}
            rule = drs.get("docking_definition", "TDD_LoadUnloadOnce")
            lines.append(
                f"  {st.get('stop_index')}. {st.get('station_name')} ({st.get('physical_direction', 'empty')}, "
                f"{rule}, {drs.get('dock_for_duration', 15)}s{dist_part}){reach}{cur}"
            )

    bay_alignments = detail.get("bay_alignments") or []
    if bay_alignments:
        mismatches = []
        for align in bay_alignments:
            for slot in align.get("slots") or []:
                if not slot.get("can_dock_compatible", True) or not slot.get("mode_matches_filters", True):
                    mismatches.append(
                        f"Stop {align.get('stop_index')} ({align.get('station_name')}) slot {slot.get('slot_index')}: "
                        f"{slot.get('platform_kind')}/{slot.get('platform_mode')} ({slot.get('notes') or 'mismatch'})"
                    )
        if mismatches:
            lines.append("")
            lines.append(f"Bay Alignment Issues ({len(mismatches)}):")
            for m in mismatches:
                lines.append(f"  - {m}")

    caps = detail.get("car_capacities") or []
    if caps:
        lines.append("")
        lines.append("Car Throughput Capacities:")
        for c in caps:
            demand = c.get("estimated_demand_per_min")
            dem_part = f" vs demand {_fmt_num(demand)}/min" if demand is not None else ""
            lines.append(
                f"  Slot {c.get('slot_index')}: {c.get('item_name') or c.get('cargo_type')} "
                f"max {_fmt_num(c.get('max_throughput_per_min'))} {c.get('unit', 'items')}/min{dem_part}"
            )

    diagnostics = detail.get("diagnostics") or []
    lines.append("")
    lines.append(f"Diagnostics ({len(diagnostics)}):")
    if diagnostics:
        for d in diagnostics:
            inf = " [inferred]" if d.get("inferred") else ""
            lines.append(
                f"  - [{str(d.get('severity', 'info')).upper()}] {d.get('code')}: {d.get('message')}{inf}"
            )
    else:
        lines.append("  (none)")

    return "\n".join(lines)


def format_optimize_train(resp: dict[str, Any]) -> str:
    """Render concise summary of OptimizeLoopResponse."""
    lines: list[str] = [
        f"Train Loop Optimization: {resp.get('train_id')} (mode: {resp.get('mode')}, algorithm: {resp.get('algorithm_used')})",
        f"Feasible: {resp.get('feasible')}",
    ]
    if resp.get("infeasibility_reason"):
        lines.append(f"Infeasibility reason: {resp.get('infeasibility_reason')}")
    lines.append(
        f"Order: {resp.get('current_order')} -> {resp.get('optimized_order')}"
    )
    lines.append(
        f"Distance: {_fmt_num(resp.get('current_distance_m'), 0)} m -> {_fmt_num(resp.get('optimized_distance_m'), 0)} m "
        f"(saved {_fmt_num(resp.get('distance_saved_m'), 0)} m)"
    )
    lines.append(
        f"Loop Time: {_fmt_num(resp.get('current_loop_min'), 2)} min -> {_fmt_num(resp.get('optimized_loop_min'), 2)} min "
        f"(saved {_fmt_num(resp.get('time_saved_min'), 2)} min)"
    )
    stops = resp.get("proposed_stops") or []
    if stops:
        lines.append("Proposed Stop Sequence:")
        for idx, st in enumerate(stops):
            lines.append(f"  {idx}. {st.get('station_name')} ({st.get('station_id')})")
    trace = resp.get("car_simulation_trace") or []
    hazards = [
        step for step in trace
        if step.get("overflow_detected") or step.get("contamination_detected")
    ]
    if hazards:
        lines.append(f"Simulation Hazards ({len(hazards)}):")
        for h in hazards:
            flags = []
            if h.get("overflow_detected"):
                flags.append("OVERFLOW")
            if h.get("contamination_detected"):
                flags.append("CONTAMINATION")
            lines.append(
                f"  - Stop {h.get('stop_index')} ({h.get('station_name')}): {', '.join(flags)}"
            )
    return "\n".join(lines)


def format_simulate_route(resp: dict[str, Any]) -> str:
    """Render concise summary of SimulateRouteResponse."""
    names = resp.get("ordered_station_names") or resp.get("ordered_station_ids") or []
    lines: list[str] = [
        f"Route Simulation ({resp.get('wagon_count', 4)} wagons, optimized={resp.get('optimized', False)}):",
        f"Stops ({len(names)}): {' -> '.join(str(n) for n in names)}",
        f"Loop: {_fmt_num(resp.get('total_distance_m'), 0)} m, est {_fmt_num(resp.get('est_loop_min'), 2)} min",
    ]
    saved_m = resp.get("distance_saved_m") or 0.0
    if saved_m and float(saved_m) > 0.0:
        lines.append(
            f"Saved vs input order: {_fmt_num(saved_m, 0)} m "
            f"(orig {_fmt_num(resp.get('original_distance_m'), 0)} m, "
            f"{_fmt_num(resp.get('original_est_loop_min'), 2)} min)"
        )
    unreachable = resp.get("unreachable_legs") or []
    if unreachable:
        lines.append(f"Unreachable Legs ({len(unreachable)}):")
        for leg in unreachable:
            lines.append(
                f"  - {leg.get('from_station_name')} -> {leg.get('to_station_name')}: "
                f"{leg.get('reason', 'no directed rail path')}"
            )
    legs = resp.get("legs") or []
    if legs:
        lines.append("Legs:")
        for leg in legs:
            dist_str = (
                f"{_fmt_num(leg.get('distance_m'), 0)} m"
                if leg.get("reachable", True) and leg.get("distance_m") is not None
                else "UNREACHABLE"
            )
            lines.append(
                f"  - {leg.get('from_station_name')} -> {leg.get('to_station_name')}: {dist_str}"
            )
    throughputs = resp.get("throughput_by_stack_size") or []
    if throughputs:
        lines.append("Max Throughput by Stack Size:")
        for tp in throughputs:
            lines.append(
                f"  - {tp.get('label')}: {_fmt_num(tp.get('per_car_per_min'), 1)}/car, "
                f"{_fmt_num(tp.get('fleet_per_min'), 1)} fleet {tp.get('unit', 'items/min')}"
            )
    return "\n".join(lines)


def format_balance(
    items: list[dict[str, Any]],
    locations: dict[str, Any] | None = None,
    *,
    deficits_only: bool = False,
) -> str:
    """Render concise summary of item balance sheet and optional locations."""
    header = "Global Item Balance (Deficits Only)" if deficits_only else "Global Item Balance"
    lines: list[str] = [f"{header}: {len(items)} item(s)"]
    if not items:
        lines.append("  (no matching items)")
    else:
        for row in items:
            unit = row.get("unit", "items/min")
            lines.append(
                f"  - {row.get('display_name', row.get('item_class'))} [{row.get('status', 'unknown')}]: "
                f"live prod {_fmt_num(row.get('live_prod'))} / cons {_fmt_num(row.get('live_cons'))} "
                f"(net {_fmt_num(row.get('net_live'))} {unit}) | "
                f"max net {_fmt_num(row.get('net_max'))} | stored {_fmt_num(row.get('stored_total'), 0)}"
            )

    if locations is not None:
        locs = locations.get("locations") or []
        lines.append("")
        lines.append(
            f"Locations for {locations.get('display_name', locations.get('item_class'))} ({len(locs)}):"
        )
        for loc in locs:
            fac = f" @ {loc.get('factory_name')}" if loc.get("factory_name") else ""
            lines.append(
                f"  - [{loc.get('kind')}] {loc.get('label')}{fac}: "
                f"rate {_fmt_num(loc.get('rate_per_min'))}/min, stored {_fmt_num(loc.get('stored_units'), 0)} {loc.get('unit', 'items')}"
            )
    return "\n".join(lines)


def format_power(power: dict[str, Any]) -> str:
    """Render concise summary of PowerGridResponse."""
    lines: list[str] = [
        f"Power Grid (snapshot {power.get('snapshot_id', 'n/a')}):",
        f"Total Capacity: {_fmt_num(power.get('total_capacity_mw'))} MW | "
        f"Production: {_fmt_num(power.get('total_production_mw'))} MW | "
        f"Consumption: {_fmt_num(power.get('total_consumption_mw'))} MW "
        f"(Max: {_fmt_num(power.get('total_max_consumption_mw'))} MW)",
        f"Batteries: {_fmt_num(power.get('total_battery_stored_mwh'))} / "
        f"{_fmt_num(power.get('total_battery_capacity_mwh'))} MWh",
    ]
    circuits = power.get("circuits") or []
    for c in circuits:
        deficit = " [DEFICIT INFERRED]" if c.get("deficit_inferred") else ""
        inf = " [inferred]" if c.get("inferred") else ""
        lines.append("")
        lines.append(
            f"Circuit {c.get('circuit_id')}{deficit}{inf}: "
            f"cap {_fmt_num(c.get('capacity_mw'))} MW, cons {_fmt_num(c.get('consumption_mw'))} MW, "
            f"headroom {_fmt_num(c.get('headroom_mw'))} MW ({_fmt_num(c.get('utilization_pct'))}% util)"
        )
        gens = c.get("generators") or []
        if gens:
            gen_parts = [
                f"{g.get('active_count')}/{g.get('count')} {g.get('building_name')} ({_fmt_num(g.get('capacity_mw'))} MW)"
                for g in gens
            ]
            lines.append(f"  Generators: {', '.join(gen_parts)}")
        fuels = c.get("fuel_supplies") or []
        if fuels:
            for f in fuels:
                buf_min = f.get("minutes_of_buffer")
                buf_part = f", {_fmt_num(buf_min)} min buffer" if buf_min is not None else ""
                lines.append(
                    f"  Fuel {f.get('fuel_item_name')} [{f.get('status')}]: "
                    f"supply {_fmt_num(f.get('supply_per_min'))} vs demand {_fmt_num(f.get('demand_per_min'))} "
                    f"{f.get('unit', 'items/min')}{buf_part}"
                )
        consumers = c.get("top_consumers") or []
        if consumers:
            top_parts = [
                f"{tc.get('label')} ({_fmt_num(tc.get('consumption_mw'))} MW)"
                for tc in consumers[:5]
            ]
            lines.append(f"  Top consumers: {', '.join(top_parts)}")
    return "\n".join(lines)


def format_plan_schema(payload: dict[str, Any]) -> str:
    """Render concise human/LLM-friendly summary of GET /api/plan/schema."""
    schema = payload.get("schema") or {}
    required = schema.get("required") or []
    defs = sorted((schema.get("$defs") or {}).keys())
    lines: list[str] = [
        f"Factory Plan Schema v{payload.get('schema_version', '1.0')} "
        f"(Satisfactory 1.2.6 Build {payload.get('game_build', 588266)})",
        f"Title: {schema.get('title', 'Satisfactory Mapper Factory Plan v1')}",
        f"Schema ID: {schema.get('$id', 'n/a')}",
        f"Required Top-Level Fields: {', '.join(str(r) for r in required)}",
        f"Definitions ({len(defs)}): {', '.join(defs)}",
    ]
    conventions = payload.get("conventions") or []
    if conventions:
        lines.append("")
        lines.append(f"Authoring Conventions ({len(conventions)}):")
        for idx, rule in enumerate(conventions, start=1):
            lines.append(f"  {idx}. {rule}")
    example = payload.get("example")
    if isinstance(example, dict):
        lines.append("")
        lines.append("Example Payload (factory-plan.v1.json):")
        lines.append(json.dumps(example, indent=2))
    return "\n".join(lines)


def format_plan_compare(plan: dict[str, Any]) -> str:
    """Render concise summary of PlanCompareResponse."""
    if not plan.get("plan_loaded"):
        return "Plan Comparison: No factory plan is currently loaded."

    lines: list[str] = [
        f"Plan Comparison: {plan.get('plan_name')} (Phase {plan.get('phase')}, tolerance +/-{_fmt_num(plan.get('tolerance_pct'))}%)"
    ]
    summary = plan.get("summary") or {}
    if summary:
        lines.append(
            "Summary: " + ", ".join(f"{k}={v}" for k, v in sorted(summary.items()))
        )

    targets = plan.get("global_targets") or []
    if targets:
        lines.append("")
        lines.append(f"Global Targets ({len(targets)}):")
        for t in targets:
            lines.append(
                f"  - [{t.get('status')}] {t.get('item_name')} ({t.get('priority')}/{t.get('purpose')}): "
                f"actual {_fmt_num(t.get('actual_net_per_min'))} vs target {_fmt_num(t.get('target_net_per_min'))} "
                f"{t.get('unit', 'items/min')} (delta {_fmt_num(t.get('delta_per_min'))})"
            )

    factories = plan.get("factories") or []
    if factories:
        lines.append("")
        lines.append(f"Planned Factories ({len(factories)}):")
        for f in factories:
            matched = f.get("matched_factory_name") or "unmatched"
            lines.append(
                f"  - [{f.get('status')}] {f.get('plan_name')} -> {matched}: "
                f"{_fmt_num(f.get('actual_per_min'))}/{_fmt_num(f.get('target_per_min'))} "
                f"{f.get('primary_item_name') or 'items'}/min"
            )

    trains = plan.get("trains") or []
    if trains:
        lines.append("")
        lines.append(f"Planned Train Routes ({len(trains)}):")
        for tr in trains:
            issues = f" | issues: {'; '.join(tr.get('issues') or [])}" if tr.get("issues") else ""
            lines.append(
                f"  - [{tr.get('status')}] {tr.get('plan_name')}: "
                f"fleet {tr.get('fleet_count_actual')}/{tr.get('fleet_count_planned')}{issues}"
            )

    stations = plan.get("stations") or []
    if stations:
        lines.append("")
        lines.append(f"Planned Stations ({len(stations)}):")
        for st in stations:
            mism = f" | bay mismatches: {'; '.join(st.get('bay_mismatches') or [])}" if st.get("bay_mismatches") else ""
            lines.append(
                f"  - [{st.get('status')}] {st.get('name_hint')} -> {st.get('matched_station_name') or 'unmatched'}{mism}"
            )

    return "\n".join(lines)


def format_patch_preview(preview: dict[str, Any]) -> str:
    """Render concise summary of PatchPreviewResponse (read-only preview)."""
    lines: list[str] = [
        f"Patch Preview (READ-ONLY): can_export={preview.get('can_export')}, "
        f"snapshot={preview.get('source_snapshot_id')} (latest={preview.get('latest_snapshot_id')}, "
        f"drifted={preview.get('snapshot_drifted')})"
    ]
    blockers = preview.get("blocking_errors") or []
    if blockers:
        lines.append(f"Blocking Errors ({len(blockers)}):")
        for err in blockers:
            lines.append(f"  - {err}")
    warnings = preview.get("warnings") or []
    if warnings:
        lines.append(f"Warnings ({len(warnings)}):")
        for w in warnings:
            lines.append(f"  - {w}")
    route_metrics = preview.get("route_metrics") or []
    if route_metrics:
        lines.append(f"Route Loop Impact ({len(route_metrics)}):")
        for rm in route_metrics:
            lines.append(
                f"  - {rm.get('train_name')}: {_fmt_num(float(rm.get('before_distance_m', 0)) / 1000.0, 2)} -> "
                f"{_fmt_num(float(rm.get('after_distance_m', 0)) / 1000.0, 2)} km, "
                f"{_fmt_num(rm.get('before_est_loop_min'), 1)} -> {_fmt_num(rm.get('after_est_loop_min'), 1)} min"
            )
            for uleg in rm.get("unreachable_legs") or []:
                lines.append(
                    f"    [UNREACHABLE] {uleg.get('from_station_name')} -> {uleg.get('to_station_name')}: "
                    f"{uleg.get('reason', 'no directed rail path')}"
                )
    consist_warns = preview.get("consist_alignment_warnings") or []
    if consist_warns:
        lines.append(f"Consist Alignment Warnings ({len(consist_warns)}):")
        for cw in consist_warns:
            lines.append(f"  - {cw.get('message')}")
    shortfalls = [
        imp for imp in (preview.get("item_throughput_impacts") or []) if imp.get("is_shortfall")
    ]
    if shortfalls:
        lines.append(f"Throughput Shortfalls ({len(shortfalls)}):")
        for imp in shortfalls:
            lines.append(
                f"  - {imp.get('item_name')}: {_fmt_num(imp.get('after_capacity_per_min'), 1)} "
                f"vs {_fmt_num(imp.get('required_per_min'), 1)} {imp.get('unit', 'items/min')}"
            )
    mainline_warns = preview.get("mainline_obstruction_warnings") or []
    if mainline_warns:
        lines.append(f"Mainline Blockage Risks ({len(mainline_warns)}):")
        for mw in mainline_warns:
            lines.append(f"  - {mw.get('message')}")
    diffs = preview.get("diffs") or []
    lines.append(f"Diffs ({len(diffs)}):")
    for d in diffs:
        w_part = f" [WARN: {d.get('warning')}]" if d.get("warning") else ""
        lines.append(
            f"  - {d.get('target_type')} {d.get('target_name')} ({d.get('target_id')}) "
            f".{d.get('field')}: {d.get('before')} -> {d.get('after')}{w_part}"
        )
    notice = preview.get("is_edited_save_notice")
    if notice:
        lines.append(f"Notice: {notice}")
    return "\n".join(lines)


def _load_patch_payload(client: MapperClient, ops_path: str) -> dict[str, Any]:
    if ops_path == "-":
        raw_text = sys.stdin.read()
    else:
        path = Path(ops_path)
        if not path.is_file():
            raise MapperClientError(f"Patch operations file not found: {ops_path}")
        raw_text = path.read_text(encoding="utf-8")

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MapperClientError(f"Invalid JSON in {ops_path}: {exc}") from exc

    if isinstance(parsed, dict) and "operations" in parsed:
        payload = dict(parsed)
        if "source_snapshot_id" not in payload or payload["source_snapshot_id"] is None:
            health = client.request_json("GET", "/api/health")
            snap_id = health.get("active_snapshot_id")
            if snap_id is None:
                raise MapperClientError(
                    "source_snapshot_id was omitted and no active snapshot is loaded."
                )
            payload["source_snapshot_id"] = int(snap_id)
        payload.setdefault("allow_docked_override", False)
        return payload

    if isinstance(parsed, list):
        health = client.request_json("GET", "/api/health")
        snap_id = health.get("active_snapshot_id")
        if snap_id is None:
            raise MapperClientError(
                "No active snapshot is loaded; cannot infer source_snapshot_id."
            )
        return {
            "source_snapshot_id": int(snap_id),
            "operations": parsed,
            "allow_docked_override": False,
        }

    raise MapperClientError(
        "Patch JSON must be either an object with 'operations' or a JSON array of operations."
    )


def format_factory_list(payload: dict[str, Any]) -> str:
    factories = payload.get("factories") or []
    scope_lbl = " (plan only)" if payload.get("plan_only") else ""
    lines = [
        f"Factories{scope_lbl}: {len(factories)} shown (in_plan total: {payload.get('in_plan_factory_count', 0)})"
    ]
    for f in factories:
        tags: list[str] = []
        if f.get("in_plan"):
            tags.append("IN PLAN")
        if f.get("is_legacy"):
            tags.append("LEGACY")
        tag_str = f" [{' | '.join(tags)}]" if tags else ""
        lines.append(
            f"  - {f.get('name')} ({f.get('factory_id')}){tag_str}: "
            f"{f.get('health_status', 'unknown')}, {f.get('active_machines', 0)}/{f.get('machine_count', 0)} machines, "
            f"{_fmt_num(f.get('power_mw'))} MW"
        )
    return "\n".join(lines)


def format_train_list(payload: dict[str, Any]) -> str:
    trains = payload.get("trains") or []
    scope_lbl = " (plan only)" if payload.get("plan_only") else ""
    lines = [f"Trains{scope_lbl}: {len(trains)} shown"]
    for tr in trains:
        lines.append(
            f"  - {tr.get('name')} ({tr.get('train_id')}): {tr.get('consist', '')}, "
            f"{tr.get('stop_count', 0)} stops, issues={tr.get('issue_count', 0)}"
        )
    return "\n".join(lines)


def format_factory_override(resp: dict[str, Any]) -> str:
    lines = [
        f"Updated factory override: {resp.get('factory_id')}",
        f"  custom_name: {resp.get('custom_name')}",
        f"  is_legacy: {resp.get('is_legacy')}",
        f"  linked_plan_id: {resp.get('linked_plan_id')}",
        f"  notes: {resp.get('notes')}",
    ]
    return "\n".join(lines)


def format_station_override(resp: dict[str, Any]) -> str:
    target = resp.get("factory_id") or "(detached)"
    lines = [
        f"Updated station override: {resp.get('station_id')}",
        f"  factory_id: {target}",
        f"  notes: {resp.get('notes')}",
    ]
    return "\n".join(lines)


def format_plan_upload(resp: dict[str, Any]) -> str:
    lines = [
        f"Uploaded plan: {resp.get('plan_name')} (phase {resp.get('phase')})",
        f"  factories={resp.get('factories_count', 0)}, "
        f"train_routes={resp.get('train_routes_count', 0)}, "
        f"stations={resp.get('stations_count', 0)}",
    ]
    warnings = resp.get("warnings") or []
    if warnings:
        lines.append(f"  warnings ({len(warnings)}): " + "; ".join(str(w) for w in warnings))
    return "\n".join(lines)


def format_patch_proposal(prop: dict[str, Any]) -> str:
    """Render concise human/LLM-friendly summary of a PatchProposalRecord."""
    ops = prop.get("operations") or []
    lines = [
        f"Proposal #{prop.get('id')} [{prop.get('status', 'unknown')}]: {prop.get('title')}",
        f"  by={prop.get('created_by', 'agent')} | snapshot={prop.get('source_snapshot_id')} | "
        f"ops={len(ops)} | updated={prop.get('updated_at', 'n/a')}",
    ]
    if prop.get("rationale"):
        lines.append(f"  rationale: {prop.get('rationale')}")
    if prop.get("resolution_note"):
        lines.append(f"  resolution_note: {prop.get('resolution_note')}")
    preview = prop.get("preview")
    if isinstance(preview, dict):
        lines.append(
            f"  preview: can_export={preview.get('can_export')}, "
            f"drifted={preview.get('snapshot_drifted')}, "
            f"diffs={len(preview.get('diffs') or [])}"
        )
        for err in preview.get("blocking_errors") or []:
            lines.append(f"    [BLOCKER] {err}")
        for w in preview.get("warnings") or []:
            lines.append(f"    [WARN] {w}")
        for d in preview.get("diffs") or []:
            w_part = f" [WARN: {d.get('warning')}]" if d.get("warning") else ""
            lines.append(
                f"    - {d.get('target_type')} {d.get('target_name')} ({d.get('target_id')}) "
                f".{d.get('field')}: {d.get('before')} -> {d.get('after')}{w_part}"
            )
    return "\n".join(lines)


def format_patch_proposal_list(payload: dict[str, Any]) -> str:
    """Render concise summary of PatchProposalListResponse."""
    proposals = payload.get("proposals") or []
    lines = [
        f"Patch Proposals: {len(proposals)} shown (pending total: {payload.get('pending_count', 0)})"
    ]
    if not proposals:
        lines.append("  (none)")
        return "\n".join(lines)
    for prop in proposals:
        lines.append("")
        lines.append(format_patch_proposal(prop))
    return "\n".join(lines)


def _load_proposal_ops_and_snapshot(
    client: MapperClient,
    ops_path: str,
    explicit_snapshot_id: int | None = None,
) -> tuple[list[Any], int]:
    if ops_path == "-":
        raw_text = sys.stdin.read()
    else:
        path = Path(ops_path)
        if not path.is_file():
            raise MapperClientError(f"Patch operations file not found: {ops_path}")
        raw_text = path.read_text(encoding="utf-8")

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MapperClientError(f"Invalid JSON in {ops_path}: {exc}") from exc

    file_snap_id: int | None = None
    if isinstance(parsed, dict) and "operations" in parsed:
        operations = parsed["operations"]
        if parsed.get("source_snapshot_id") is not None:
            file_snap_id = int(parsed["source_snapshot_id"])
    elif isinstance(parsed, list):
        operations = parsed
    else:
        raise MapperClientError(
            "Patch JSON must be either an object with 'operations' or a JSON array of operations."
        )

    if not isinstance(operations, list) or not operations:
        raise MapperClientError("operations must be a non-empty JSON array.")

    if explicit_snapshot_id is not None:
        snap_id = int(explicit_snapshot_id)
    elif file_snap_id is not None:
        snap_id = file_snap_id
    else:
        health = client.request_json("GET", "/api/health")
        active_snap = health.get("active_snapshot_id") if isinstance(health, dict) else None
        if active_snap is None:
            raise MapperClientError(
                "No active snapshot is loaded; cannot infer source_snapshot_id."
            )
        snap_id = int(active_snap)

    return operations, snap_id


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json",
        dest="raw_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print raw JSON output.",
    )

    parser = argparse.ArgumentParser(
        prog="mapper_cli.py",
        description="Zero-dependency read-only / preview-only CLI for Satisfactory Mapper.",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="Satisfactory Mapper base URL (overrides MAPPER_URL; default http://localhost:8000).",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Optional API key (overrides MAPPER_API_KEY; sent as X-API-Key header).",
    )
    parser.add_argument(
        "--json",
        dest="raw_json",
        action="store_true",
        default=False,
        help="Print raw JSON output.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_triage = sub.add_parser(
        "triage",
        parents=[common],
        help="Fetch prioritized factory/train/power triage summary.",
    )
    p_triage.add_argument(
        "--format",
        choices=("md", "json"),
        default="md",
        help="Output format: md (default) or json.",
    )
    p_triage.add_argument(
        "--include-legacy",
        action="store_true",
        default=False,
        help="Include legacy factories in triage (sets hide_legacy=false).",
    )
    p_triage.add_argument(
        "--include-muted",
        action="store_true",
        default=False,
        help="Include muted alerts in triage.",
    )
    p_triage.add_argument(
        "--plan-only",
        action="store_true",
        default=False,
        help="Scope triage to in-plan factories, their stations/trains, and serving power circuits.",
    )

    p_fac = sub.add_parser(
        "factory",
        parents=[common],
        help="Inspect a factory by ID/substring, or list factories when query is omitted.",
    )
    p_fac.add_argument(
        "query",
        nargs="?",
        default=None,
        help="Optional factory ID or name substring (omit to list factories).",
    )
    p_fac.add_argument(
        "--plan-only",
        action="store_true",
        default=False,
        help="Scope factory listing/lookup to in-plan factories.",
    )
    p_fac.add_argument(
        "--include-legacy",
        action="store_true",
        default=False,
        help="Include legacy factories when listing.",
    )
    p_fac.add_argument(
        "--detail-level",
        choices=("summary", "full"),
        default="summary",
        help="Factory detail payload verbosity (default: summary).",
    )

    p_train = sub.add_parser(
        "train",
        parents=[common],
        help="Inspect a train by ID/substring, or list trains when query is omitted.",
    )
    p_train.add_argument(
        "query",
        nargs="?",
        default=None,
        help="Optional train ID or name substring (omit to list trains).",
    )
    p_train.add_argument(
        "--plan-only",
        action="store_true",
        default=False,
        help="Scope train listing/lookup to trains serving in-plan factories.",
    )
    p_train.add_argument(
        "--include-polylines",
        action="store_true",
        default=False,
        help="Include raw 2D route_polyline coordinates when inspecting a train.",
    )

    p_opt = sub.add_parser(
        "optimize-train",
        parents=[common],
        help="Simulate and optimize a train's timetable loop (read-only).",
    )
    p_opt.add_argument("train_id", help="Train ID.")
    p_opt.add_argument(
        "--mode",
        choices=("cyclic", "car_simulated"),
        default="car_simulated",
        help="Optimization mode (default: car_simulated).",
    )
    p_opt.add_argument(
        "--include-polylines",
        action="store_true",
        default=False,
        help="Include raw 2D map_polyline_before/after coordinates.",
    )

    p_sim = sub.add_parser(
        "simulate-route",
        parents=[common],
        help="Simulate a train route across 2+ stations on the directed rail graph (read-only).",
    )
    p_sim.add_argument(
        "station_ids",
        nargs="+",
        help="At least 2 station IDs, actor IDs, identifier paths, or exact station names.",
    )
    p_sim.add_argument(
        "--wagons",
        "--wagon-count",
        dest="wagon_count",
        type=int,
        default=4,
        help="Number of freight/fluid cars in the simulated consist (default: 4).",
    )
    p_sim.add_argument(
        "--no-optimize",
        action="store_true",
        default=False,
        help="Keep exact input stop order instead of optimizing loop distance.",
    )
    p_sim.add_argument(
        "--load-cycle-sec",
        type=float,
        default=27.0,
        help="Estimated docking/loading dwell time per stop in seconds (default: 27.0).",
    )

    p_bal = sub.add_parser(
        "balance",
        parents=[common],
        help="Show global item balance sheet (and locations when --item matches 1 item).",
    )
    p_bal.add_argument(
        "--deficits-only",
        action="store_true",
        default=False,
        help="Show only items in deficit.",
    )
    p_bal.add_argument(
        "--item",
        default=None,
        help="Case-insensitive item name or class filter.",
    )
    p_bal.add_argument(
        "--include-legacy",
        action="store_true",
        default=False,
        help="Include legacy factories (sets hide_legacy=false).",
    )
    p_bal.add_argument(
        "--plan-only",
        action="store_true",
        default=False,
        help="Scope item balance exclusively to in-plan factories.",
    )

    sub.add_parser(
        "power",
        parents=[common],
        help="Show power grid capacity, consumption, batteries, and per-circuit telemetry.",
    )

    p_plan_schema = sub.add_parser(
        "plan-schema",
        parents=[common],
        help="Fetch the authoritative factory-plan.v1.json schema, conventions, and example.",
    )
    p_plan_schema.add_argument(
        "--schema-only",
        action="store_true",
        default=False,
        help="Print only the raw JSON Schema document.",
    )

    sub.add_parser(
        "plan-compare",
        parents=[common],
        help="Compare live save telemetry against the loaded Phase 4 factory plan.",
    )

    p_patch = sub.add_parser(
        "preview-patch",
        parents=[common],
        help="Preview surgical save patch operations (strictly read-only preview).",
    )
    p_patch.add_argument(
        "ops_json",
        help="Path to JSON file with PatchPreviewRequest or operations array (or '-' for stdin).",
    )

    p_set_fac = sub.add_parser(
        "set-factory",
        parents=[common],
        help="Update Mapper SQLite metadata override for a factory (never touches .sav files).",
    )
    p_set_fac.add_argument("query", help="Factory ID or name substring.")
    p_set_fac.add_argument("--name", dest="custom_name", default=None, help="Custom display name.")
    p_set_fac.add_argument(
        "--legacy",
        dest="is_legacy",
        type=_parse_bool_arg,
        default=None,
        help="Set legacy flag (true|false).",
    )
    p_set_fac.add_argument("--plan-id", dest="linked_plan_id", default=None, help="Linked plan_id.")
    p_set_fac.add_argument(
        "--clear-plan",
        dest="clear_linked_plan",
        action="store_true",
        default=False,
        help="Explicitly clear linked_plan_id back to null.",
    )
    p_set_fac.add_argument("--notes", default=None, help="Operator notes.")

    p_set_st = sub.add_parser(
        "set-station",
        parents=[common],
        help="Attach or detach a station to/from a factory in Mapper SQLite metadata.",
    )
    p_set_st.add_argument("query", help="Station ID or name substring.")
    st_grp = p_set_st.add_mutually_exclusive_group()
    st_grp.add_argument("--factory", default=None, help="Target factory ID or name substring.")
    st_grp.add_argument(
        "--detach",
        action="store_true",
        default=False,
        help="Explicitly detach station from any factory.",
    )
    p_set_st.add_argument("--notes", default=None, help="Operator notes.")

    p_upload_plan = sub.add_parser(
        "upload-plan",
        parents=[common],
        help="Upload a factory-plan.v1.json file to Satisfactory Mapper.",
    )
    p_upload_plan.add_argument("plan_path", help="Path to factory-plan.v1.json file.")

    p_propose = sub.add_parser(
        "propose-patch",
        parents=[common],
        help="Submit a validated surgical patch proposal to Mapper's human-approval inbox (never exports .sav).",
    )
    p_propose.add_argument(
        "ops_json",
        help="Path to JSON file with operations array or object containing 'operations' (or '-' for stdin).",
    )
    p_propose.add_argument(
        "--title",
        required=True,
        help="Concise human-readable title for the proposal.",
    )
    p_propose.add_argument(
        "--rationale",
        default="",
        help="Explanation of root cause, expected impact, and trade-offs.",
    )
    p_propose.add_argument(
        "--created-by",
        dest="created_by",
        default="agent",
        help="Author label (default: agent).",
    )
    p_propose.add_argument(
        "--snapshot-id",
        dest="snapshot_id",
        type=int,
        default=None,
        help="Optional base snapshot ID (auto-resolved from /api/health if omitted).",
    )

    p_proposals = sub.add_parser(
        "proposals",
        parents=[common],
        help="List surgical patch proposals in Mapper's human-approval inbox.",
    )
    p_proposals.add_argument(
        "--status",
        choices=("pending", "staged", "dismissed", "all"),
        default="pending",
        help="Filter by proposal status (default: pending).",
    )

    p_dismiss = sub.add_parser(
        "dismiss-proposal",
        parents=[common],
        help="Dismiss a patch proposal in Mapper's human-approval inbox.",
    )
    p_dismiss.add_argument(
        "proposal_id",
        type=int,
        help="Numeric ID of the proposal to dismiss.",
    )
    p_dismiss.add_argument(
        "--reason",
        default=None,
        help="Optional dismissal reason stored as resolution_note.",
    )

    return parser


def run_cli(argv: list[str] | None = None, client: MapperClient | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    raw_json = bool(getattr(args, "raw_json", False))
    api = client or MapperClient(base_url=args.url, api_key=args.api_key)

    try:
        if args.command == "triage":
            params: dict[str, Any] = {
                "hide_legacy": not args.include_legacy,
                "include_muted": bool(args.include_muted),
            }
            if args.plan_only:
                params["plan_only"] = True
            if raw_json or args.format == "json":
                data = api.request_json("GET", "/api/triage", params=params)
                print(json.dumps(data, indent=2))
            else:
                md = api.request_raw(
                    "GET",
                    "/api/triage/markdown",
                    params=params,
                    accept="text/markdown, text/plain, */*",
                )
                print(md.rstrip("\n"))
            return 0

        if args.command == "factory":
            if not args.query:
                params = {"hide_legacy": not args.include_legacy}
                if args.plan_only:
                    params["plan_only"] = True
                payload = api.request_json("GET", "/api/factories", params=params)
                if raw_json:
                    print(json.dumps(payload, indent=2))
                else:
                    print(format_factory_list(payload))
                return 0
            factory_id = resolve_factory_id(api, args.query, plan_only=bool(args.plan_only))
            quoted = urllib.parse.quote(factory_id, safe="")
            detail = api.request_json(
                "GET",
                f"/api/factories/{quoted}",
                params={"detail_level": args.detail_level},
            )
            if raw_json:
                print(json.dumps(detail, indent=2))
            else:
                print(format_factory_detail(detail))
            return 0

        if args.command == "train":
            if not args.query:
                params = {"plan_only": True} if args.plan_only else None
                payload = api.request_json("GET", "/api/trains", params=params)
                if raw_json:
                    print(json.dumps(payload, indent=2))
                else:
                    print(format_train_list(payload))
                return 0
            train_id = resolve_train_id(api, args.query, plan_only=bool(args.plan_only))
            quoted = urllib.parse.quote(train_id, safe="")
            detail = api.request_json(
                "GET",
                f"/api/trains/{quoted}",
                params={"include_polylines": bool(args.include_polylines)},
            )
            if raw_json:
                print(json.dumps(detail, indent=2))
            else:
                print(format_train_detail(detail))
            return 0

        if args.command == "optimize-train":
            quoted = urllib.parse.quote(args.train_id, safe="")
            result = api.request_json(
                "POST",
                f"/api/trains/{quoted}/optimize-loop",
                params={"include_polylines": bool(args.include_polylines)},
                json_body={"mode": args.mode},
            )
            if raw_json:
                print(json.dumps(result, indent=2))
            else:
                print(format_optimize_train(result))
            return 0

        if args.command == "simulate-route":
            if len(args.station_ids) < 2:
                raise MapperClientError("simulate-route requires at least 2 station IDs or names.")
            result = api.request_json(
                "POST",
                "/api/rail/simulate-route",
                json_body={
                    "station_ids": list(args.station_ids),
                    "wagon_count": int(args.wagon_count),
                    "optimize_order": not bool(args.no_optimize),
                    "load_cycle_sec": float(args.load_cycle_sec),
                },
            )
            if raw_json:
                print(json.dumps(result, indent=2))
            else:
                print(format_simulate_route(result))
            return 0

        if args.command == "balance":
            hide_legacy = not args.include_legacy
            params = {"hide_legacy": hide_legacy}
            if args.plan_only:
                params["plan_only"] = True
            bal = api.request_json(
                "GET",
                "/api/balance",
                params=params,
            )
            items = list(bal.get("items") or [])
            if args.deficits_only:
                items = [
                    r for r in items
                    if r.get("status") == "deficit"
                    or (r.get("status") is None and float(r.get("net_live", 0.0)) < 0.0)
                ]
            if args.item:
                q = args.item.strip().lower()
                items = [
                    r for r in items
                    if q in str(r.get("display_name", "")).lower()
                    or q in str(r.get("item_class", "")).lower()
                ]

            locations: dict[str, Any] | None = None
            if args.item and len(items) == 1:
                item_class = str(items[0].get("item_class", ""))
                if item_class:
                    quoted = urllib.parse.quote(item_class, safe="")
                    locations = api.request_json(
                        "GET",
                        f"/api/balance/{quoted}/locations",
                        params=params,
                    )

            if raw_json:
                out = dict(bal)
                out["items"] = items
                if locations is not None:
                    out["locations"] = locations
                print(json.dumps(out, indent=2))
            else:
                print(
                    format_balance(
                        items,
                        locations,
                        deficits_only=bool(args.deficits_only),
                    )
                )
            return 0

        if args.command == "power":
            power = api.request_json("GET", "/api/power")
            if raw_json:
                print(json.dumps(power, indent=2))
            else:
                print(format_power(power))
            return 0

        if args.command == "plan-schema":
            payload = api.request_json("GET", "/api/plan/schema")
            if args.schema_only:
                print(json.dumps(payload.get("schema", {}), indent=2))
            elif raw_json:
                print(json.dumps(payload, indent=2))
            else:
                print(format_plan_schema(payload))
            return 0

        if args.command == "plan-compare":
            plan = api.request_json("GET", "/api/plan/compare")
            if raw_json:
                print(json.dumps(plan, indent=2))
            else:
                print(format_plan_compare(plan))
            return 0

        if args.command == "preview-patch":
            payload = _load_patch_payload(api, args.ops_json)
            preview = api.request_json("POST", "/api/patch/preview", json_body=payload)
            if raw_json:
                print(json.dumps(preview, indent=2))
            else:
                print(format_patch_preview(preview))
            return 0

        if args.command == "set-factory":
            factory_id = resolve_factory_id(api, args.query)
            body: dict[str, Any] = {}
            if args.custom_name is not None:
                body["custom_name"] = args.custom_name
            if args.is_legacy is not None:
                body["is_legacy"] = args.is_legacy
            if args.clear_linked_plan:
                body["clear_linked_plan"] = True
            elif args.linked_plan_id is not None:
                body["linked_plan_id"] = args.linked_plan_id
            if args.notes is not None:
                body["notes"] = args.notes
            quoted = urllib.parse.quote(factory_id, safe="")
            resp = api.request_json("PATCH", f"/api/factories/{quoted}/override", json_body=body)
            if raw_json:
                print(json.dumps(resp, indent=2))
            else:
                print(format_factory_override(resp))
            return 0

        if args.command == "set-station":
            station_id = resolve_station_id(api, args.query)
            target_fid: str | None = None
            if args.factory and not args.detach:
                target_fid = resolve_factory_id(api, args.factory)
            body = {"factory_id": target_fid}
            if args.notes is not None:
                body["notes"] = args.notes
            quoted = urllib.parse.quote(station_id, safe="")
            resp = api.request_json("PATCH", f"/api/stations/{quoted}/override", json_body=body)
            if raw_json:
                print(json.dumps(resp, indent=2))
            else:
                print(format_station_override(resp))
            return 0

        if args.command == "upload-plan":
            plan_path = Path(args.plan_path)
            if not plan_path.is_file():
                raise MapperClientError(f"Plan file not found: {args.plan_path}")
            raw_text = plan_path.read_text(encoding="utf-8")
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise MapperClientError(f"Invalid JSON in {args.plan_path}: {exc}") from exc
            if not isinstance(parsed, dict):
                raise MapperClientError("Plan JSON root must be an object.")
            resp = api.request_multipart(
                "POST",
                "/api/settings/plan-file",
                field_name="file",
                filename=plan_path.name or "factory-plan.v1.json",
                content=raw_text.encode("utf-8"),
                content_type="application/json",
            )
            if raw_json:
                print(json.dumps(resp, indent=2))
            else:
                print(format_plan_upload(resp))
            return 0

        if args.command == "propose-patch":
            operations, snap_id = _load_proposal_ops_and_snapshot(
                api,
                args.ops_json,
                explicit_snapshot_id=args.snapshot_id,
            )
            body = {
                "title": args.title,
                "rationale": args.rationale or "",
                "created_by": args.created_by or "agent",
                "source_snapshot_id": snap_id,
                "operations": operations,
            }
            resp = api.request_json("POST", "/api/patch/proposals", json_body=body)
            if raw_json:
                print(json.dumps(resp, indent=2))
            else:
                print(format_patch_proposal(resp))
            return 0

        if args.command == "proposals":
            resp = api.request_json(
                "GET",
                "/api/patch/proposals",
                params={"status": args.status},
            )
            if raw_json:
                print(json.dumps(resp, indent=2))
            else:
                print(format_patch_proposal_list(resp))
            return 0

        if args.command == "dismiss-proposal":
            body: dict[str, Any] = {"status": "dismissed"}
            if args.reason is not None:
                body["resolution_note"] = args.reason
            resp = api.request_json(
                "PATCH",
                f"/api/patch/proposals/{args.proposal_id}",
                json_body=body,
            )
            if raw_json:
                print(json.dumps(resp, indent=2))
            else:
                print(format_patch_proposal(resp))
            return 0

        raise MapperClientError(f"Unsupported command: {args.command}")
    except MapperClientError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    sys.exit(run_cli())


if __name__ == "__main__":
    main()
