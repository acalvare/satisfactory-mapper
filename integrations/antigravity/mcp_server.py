#!/usr/bin/env python3
"""Zero-dependency JSON-RPC 2.0 Stdio MCP Server for Satisfactory Mapper.

Strictly read-only and preview-only: never exports, uploads, or loads saves.
Uses only Python 3 standard library modules so any system python3 can run it.

Environment variables:
  MAPPER_URL      Base URL of Satisfactory Mapper (default: http://localhost:8000)
  MAPPER_API_KEY  Optional API key sent as X-API-Key header
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, TextIO


SERVER_NAME = "satisfactory-mapper"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_MAPPER_URL = "http://localhost:8000"
DEFAULT_TIMEOUT_SEC = 30.0


class MapperAPIError(RuntimeError):
    """Raised when Satisfactory Mapper is unreachable or returns an HTTP error."""


class MapperHttpClient:
    """Minimal stdlib HTTP client for read-only/preview Satisfactory Mapper endpoints."""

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
            pairs: list[tuple[str, str]] = []
            for key, value in params.items():
                if value is None:
                    continue
                if isinstance(value, bool):
                    pairs.append((key, "true" if value else "false"))
                else:
                    pairs.append((key, str(value)))
            if pairs:
                url = f"{url}?{urllib.parse.urlencode(pairs)}"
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
                return resp.read().decode("utf-8", errors="replace")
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
            raise MapperAPIError(
                f"Satisfactory Mapper returned HTTP {exc.code} for {method} {path}: {detail}"
            ) from exc
        except urllib.error.URLError as exc:
            raise MapperAPIError(
                f"Satisfactory Mapper is unreachable at {self.base_url}: {exc.reason}"
            ) from exc
        except TimeoutError as exc:
            raise MapperAPIError(
                f"Timed out connecting to Satisfactory Mapper at {self.base_url}"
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
            raise MapperAPIError(
                f"Invalid JSON returned from Satisfactory Mapper ({method} {path}): {exc}"
            ) from exc


TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_triage_summary",
        "description": (
            "Fetch prioritized root-cause triage summary of live Satisfactory factory, "
            "train, rail, and power issues with blast-radius scores (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {
                    "type": "string",
                    "enum": ["markdown", "json"],
                    "default": "markdown",
                    "description": "Output format: concise LLM-ready markdown or structured JSON.",
                },
                "hide_legacy": {
                    "type": "boolean",
                    "default": True,
                    "description": "Hide factories marked as legacy.",
                },
                "include_muted": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include muted alerts.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_factories",
        "description": (
            "List clustered factories in the active snapshot with health status, "
            "efficiency, power draw, outputs, and alert counts (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hide_legacy": {
                    "type": "boolean",
                    "default": True,
                    "description": "Hide legacy factories.",
                },
                "health_filter": {
                    "type": "string",
                    "description": (
                        "Optional health_status filter (e.g., critical, warning, degraded, "
                        "healthy, idle, unpowered)."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "inspect_factory",
        "description": (
            "Inspect detailed telemetry for a single factory by exact ID or case-insensitive "
            "name substring, including extractors, attached rail stations, machines, net flows, "
            "and alerts (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "factory_id_or_query": {
                    "type": "string",
                    "description": "Exact factory_id or case-insensitive name substring.",
                },
            },
            "required": ["factory_id_or_query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_trains",
        "description": (
            "List trains in the active snapshot with consist, stop counts, loop metrics, "
            "and diagnostics (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "only_issues": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, return only trains with diagnostics or derailment/stall flags.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "inspect_train",
        "description": (
            "Inspect detailed telemetry for a single train by exact ID or case-insensitive "
            "name substring, including vehicles, timetable stops, bay alignments, car capacities, "
            "and diagnostics (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "train_id_or_query": {
                    "type": "string",
                    "description": "Exact train_id or case-insensitive name substring.",
                },
            },
            "required": ["train_id_or_query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "optimize_train_loop",
        "description": (
            "Run read-only loop optimization simulation for a train timetable to evaluate "
            "distance and loop time savings without modifying any save."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "train_id": {
                    "type": "string",
                    "description": "Exact train_id to optimize.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["cyclic", "car_simulated"],
                    "default": "car_simulated",
                    "description": "Optimization simulation mode.",
                },
            },
            "required": ["train_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_item_balance",
        "description": (
            "Fetch global item production vs consumption balance sheet; automatically fetches "
            "per-item locations when item_query matches a single item (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "deficits_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Return only items currently in deficit.",
                },
                "item_query": {
                    "type": "string",
                    "description": "Optional case-insensitive item display name or ClassName filter.",
                },
                "hide_legacy": {
                    "type": "boolean",
                    "default": True,
                    "description": "Hide legacy factories from balance calculations.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_power_grid",
        "description": (
            "Fetch global and per-circuit power capacity, consumption, headroom, batteries, "
            "generators, fuel supply buffers, and top consumers (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_plan_comparison",
        "description": (
            "Compare live save factory production, global item targets, stations, and train "
            "routes against the loaded Phase 4 factory plan (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "preview_patch",
        "description": (
            "Strictly read-only dry-run preview of surgical save patch operations "
            "(timetable edits, platform mode flips, renames, self-driving). Never exports "
            "or uploads any save file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_snapshot_id": {
                    "type": "integer",
                    "description": "Base snapshot ID to preview patches against.",
                },
                "operations": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of PatchOperation objects to validate and diff.",
                },
                "allow_docked_override": {
                    "type": "boolean",
                    "default": False,
                    "description": "Whether to allow previewing edits on docked trains/platforms.",
                },
            },
            "required": ["source_snapshot_id", "operations"],
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES = {tool["name"] for tool in TOOLS}


def _resolve_factory_id(client: MapperHttpClient, query: str) -> str:
    payload = client.request_json("GET", "/api/factories", params={"hide_legacy": False})
    factories = payload.get("factories", []) if isinstance(payload, dict) else []
    needle = query.strip().lower()
    if not needle:
        raise MapperAPIError("factory_id_or_query must not be empty.")

    for fac in factories:
        fid = str(fac.get("factory_id", ""))
        name = str(fac.get("name", ""))
        custom_name = str(fac.get("custom_name") or "")
        if needle in (fid.lower(), name.lower(), custom_name.lower()) and fid:
            return fid

    matches = [
        fac for fac in factories
        if needle in f"{fac.get('factory_id', '')} {fac.get('name', '')} {fac.get('custom_name') or ''}".lower()
    ]
    if len(matches) == 1:
        return str(matches[0]["factory_id"])
    if not matches:
        raise MapperAPIError(f"No factory matched '{query}'.")
    options = ", ".join(f"{m.get('factory_id')} ({m.get('name')})" for m in matches[:10])
    raise MapperAPIError(
        f"Multiple factories matched '{query}' ({len(matches)} matches): {options}."
    )


def _resolve_train_id(client: MapperHttpClient, query: str) -> str:
    payload = client.request_json("GET", "/api/trains")
    trains = payload.get("trains", []) if isinstance(payload, dict) else []
    needle = query.strip().lower()
    if not needle:
        raise MapperAPIError("train_id_or_query must not be empty.")

    for tr in trains:
        tid = str(tr.get("train_id", ""))
        actor_id = str(tr.get("actor_id", ""))
        name = str(tr.get("name", ""))
        if needle in (tid.lower(), actor_id.lower(), name.lower()) and tid:
            return tid

    matches = [
        tr for tr in trains
        if needle in f"{tr.get('train_id', '')} {tr.get('name', '')}".lower()
    ]
    if len(matches) == 1:
        return str(matches[0]["train_id"])
    if not matches:
        raise MapperAPIError(f"No train matched '{query}'.")
    options = ", ".join(f"{m.get('train_id')} ({m.get('name')})" for m in matches[:10])
    raise MapperAPIError(
        f"Multiple trains matched '{query}' ({len(matches)} matches): {options}."
    )


def execute_tool(
    name: str,
    arguments: dict[str, Any],
    client: MapperHttpClient,
) -> tuple[str, bool]:
    """Execute one of the 10 read-only/preview tools. Returns (text, is_error)."""
    try:
        if name == "get_triage_summary":
            fmt = str(arguments.get("format", "markdown")).lower()
            hide_legacy = bool(arguments.get("hide_legacy", True))
            include_muted = bool(arguments.get("include_muted", False))
            params = {"hide_legacy": hide_legacy, "include_muted": include_muted}
            if fmt == "json":
                data = client.request_json("GET", "/api/triage", params=params)
                return json.dumps(data, indent=2), False
            if fmt in ("markdown", "md"):
                md = client.request_raw(
                    "GET",
                    "/api/triage/markdown",
                    params=params,
                    accept="text/markdown, text/plain, */*",
                )
                return md, False
            return f"Invalid format '{fmt}'. Expected 'markdown' or 'json'.", True

        if name == "list_factories":
            hide_legacy = bool(arguments.get("hide_legacy", True))
            health_filter = arguments.get("health_filter")
            data = client.request_json(
                "GET",
                "/api/factories",
                params={"hide_legacy": hide_legacy},
            )
            if health_filter:
                wanted = str(health_filter).strip().lower()
                filtered = [
                    f for f in (data.get("factories") or [])
                    if str(f.get("health_status", "")).lower() == wanted
                ]
                data = dict(data)
                data["factories"] = filtered
            return json.dumps(data, indent=2), False

        if name == "inspect_factory":
            query = str(arguments.get("factory_id_or_query", ""))
            fid = _resolve_factory_id(client, query)
            quoted = urllib.parse.quote(fid, safe="")
            detail = client.request_json("GET", f"/api/factories/{quoted}")
            return json.dumps(detail, indent=2), False

        if name == "list_trains":
            only_issues = bool(arguments.get("only_issues", False))
            data = client.request_json("GET", "/api/trains")
            if only_issues:
                filtered = [
                    t for t in (data.get("trains") or [])
                    if int(t.get("issue_count", 0) or 0) > 0
                    or bool(t.get("is_derailed"))
                    or bool(t.get("stalled_inferred"))
                    or bool(t.get("diagnostics"))
                ]
                data = dict(data)
                data["trains"] = filtered
            return json.dumps(data, indent=2), False

        if name == "inspect_train":
            query = str(arguments.get("train_id_or_query", ""))
            tid = _resolve_train_id(client, query)
            quoted = urllib.parse.quote(tid, safe="")
            detail = client.request_json("GET", f"/api/trains/{quoted}")
            return json.dumps(detail, indent=2), False

        if name == "optimize_train_loop":
            train_id = str(arguments.get("train_id", "")).strip()
            if not train_id:
                return "train_id is required.", True
            mode = str(arguments.get("mode", "car_simulated"))
            if mode not in ("cyclic", "car_simulated"):
                return f"Invalid mode '{mode}'. Expected 'cyclic' or 'car_simulated'.", True
            quoted = urllib.parse.quote(train_id, safe="")
            result = client.request_json(
                "POST",
                f"/api/trains/{quoted}/optimize-loop",
                json_body={"mode": mode},
            )
            return json.dumps(result, indent=2), False

        if name == "get_item_balance":
            deficits_only = bool(arguments.get("deficits_only", False))
            item_query = arguments.get("item_query")
            hide_legacy = bool(arguments.get("hide_legacy", True))
            data = client.request_json(
                "GET",
                "/api/balance",
                params={"hide_legacy": hide_legacy},
            )
            items = list(data.get("items") or [])
            if deficits_only:
                items = [
                    r for r in items
                    if r.get("status") == "deficit"
                    or (r.get("status") is None and float(r.get("net_live", 0.0)) < 0.0)
                ]
            if item_query:
                q = str(item_query).strip().lower()
                items = [
                    r for r in items
                    if q in str(r.get("display_name", "")).lower()
                    or q in str(r.get("item_class", "")).lower()
                ]
            out = dict(data)
            out["items"] = items
            if item_query and len(items) == 1:
                item_class = str(items[0].get("item_class", ""))
                if item_class:
                    quoted = urllib.parse.quote(item_class, safe="")
                    out["locations"] = client.request_json(
                        "GET",
                        f"/api/balance/{quoted}/locations",
                        params={"hide_legacy": hide_legacy},
                    )
            return json.dumps(out, indent=2), False

        if name == "get_power_grid":
            data = client.request_json("GET", "/api/power")
            return json.dumps(data, indent=2), False

        if name == "get_plan_comparison":
            data = client.request_json("GET", "/api/plan/compare")
            return json.dumps(data, indent=2), False

        if name == "preview_patch":
            if "source_snapshot_id" not in arguments or "operations" not in arguments:
                return "source_snapshot_id and operations are required.", True
            try:
                snap_id = int(arguments["source_snapshot_id"])
            except (TypeError, ValueError):
                return "source_snapshot_id must be an integer.", True
            operations = arguments["operations"]
            if not isinstance(operations, list) or not operations:
                return "operations must be a non-empty array.", True
            payload = {
                "source_snapshot_id": snap_id,
                "operations": operations,
                "allow_docked_override": bool(arguments.get("allow_docked_override", False)),
            }
            data = client.request_json("POST", "/api/patch/preview", json_body=payload)
            return json.dumps(data, indent=2), False

        return f"Unknown tool: {name}", True
    except MapperAPIError as exc:
        return str(exc), True


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def handle_jsonrpc_message(
    message: dict[str, Any],
    client: MapperHttpClient,
) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 message and return a response dict or None."""
    if not isinstance(message, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")

    req_id = message.get("id")
    is_notification = "id" not in message
    method = message.get("method")
    params = message.get("params") or {}

    if not isinstance(method, str):
        if is_notification:
            return None
        return _jsonrpc_error(req_id, -32600, "Invalid Request: missing method")

    if method == "notifications/initialized":
        return None

    if is_notification:
        # Ignore unknown JSON-RPC notifications cleanly without replying
        return None

    if method == "initialize":
        req_version = (
            params.get("protocolVersion")
            if isinstance(params, dict) and params.get("protocolVersion")
            else DEFAULT_PROTOCOL_VERSION
        )
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": str(req_version),
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": TOOLS})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid params: expected object")
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or tool_name not in TOOL_NAMES:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid params: arguments must be an object")

        text, is_error = execute_tool(tool_name, arguments, client)
        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        )

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


def run_stdio_server(
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    client: MapperHttpClient | None = None,
) -> None:
    """Run newline-delimited JSON-RPC 2.0 MCP loop on stdin/stdout."""
    api = client or MapperHttpClient()
    for raw_line in stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
            stdout.write(json.dumps(err_resp) + "\n")
            stdout.flush()
            continue

        response = handle_jsonrpc_message(message, api)
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()


def main() -> None:
    run_stdio_server()


if __name__ == "__main__":
    main()
