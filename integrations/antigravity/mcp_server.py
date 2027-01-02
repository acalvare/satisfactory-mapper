#!/usr/bin/env python3
"""Zero-dependency JSON-RPC 2.0 Stdio MCP Server for Satisfactory Mapper.

Read-only/preview-only for `.sav` files and the Dedicated Server (never exports,
uploads, or loads saves). The 4 metadata/plan annotation tools and 3 patch
proposal inbox tools modify ONLY Satisfactory Mapper's own SQLite database and
local factory-plan.v1.json file.
Uses only Python 3 standard library modules so any system python3 can run it.

Environment variables:
  MAPPER_URL      Base URL of Satisfactory Mapper (default: http://localhost:8000)
  MAPPER_API_KEY  Optional API key sent as X-API-Key header
"""

from __future__ import annotations

import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, TextIO


SERVER_NAME = "satisfactory-mapper"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_MAPPER_URL = "http://localhost:8000"
DEFAULT_TIMEOUT_SEC = 30.0
LOCAL_PLAN_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "factory-plan.v1.schema.json"

FALLBACK_PLAN_SCHEMA_CONVENTIONS: list[str] = [
    "Strict JSON Schema Draft 2020-12 with additionalProperties: false on all objects; required top-level fields are schema_version ('1.0'), plan_name, and factories.",
    "Catalog-backed resolution (Satisfactory 1.2.6, Build 588266): item, recipe, and building fields accept either official 1.2.6 ClassNames (e.g. Desc_AluminumIngot_C) or exact display names resolved via catalog_1_2.json.",
    "Train stop load/unload filters (FilterSpec): explicit [] means None (FGNoneDescriptor), '*' means All items, or provide an explicit list of item display names or ClassNames.",
    "Merged stations: set stations[].is_merged and define 1-indexed stations[].bays[] (bay_index, direction in load/unload/empty, item, owner_train) to model shared multi-train or multi-item stations.",
    "Train route metadata: specify fleet_count (>=1), consist matching ^(L|Lr|W|Wr)(-(L|Lr|W|Wr))*$ (e.g. L-W-W), expected_loop_min (>=0.1), and locked (boolean).",
    "World coordinates: express match_hints.approx_coords_m in Unreal X, Y (and optional Z) meters (Unreal cm / 100), with optional match_hints.radius_m (default 250.0).",
    "Publishing plans: validate and upload factory-plan.v1.json via MCP upload_plan, CLI mapper_cli.py upload-plan, or HTTP multipart POST /api/settings/plan-file.",
]

FALLBACK_PLAN_SCHEMA_EXAMPLE: dict[str, Any] = {
    "schema_version": "1.0",
    "game_build": 588266,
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
        boundary = f"----SatisfactoryMapperBoundary{uuid.uuid4().hex}"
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
                "plan_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Scope triage exclusively to in-plan factories, their stations/trains, and serving power circuits.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_factories",
        "description": (
            "List clustered factories in the active snapshot with health status, "
            "efficiency, power draw, outputs, region_label, and alert counts (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hide_legacy": {
                    "type": "boolean",
                    "default": True,
                    "description": "Hide legacy factories.",
                },
                "plan_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Return only factories marked in_plan (non-legacy and linked or plan-matched).",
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
            "name substring, including region_label, extractors, attached rail stations, "
            "cross-cluster input_sources, logistics_sinks_and_splitters, pipe_networks, "
            "recipe_summary, net flows, and alerts (read-only). Defaults to detail_level='summary' "
            "which omits healthy individual machines to keep payloads compact; pass 'full' for all machines."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "factory_id_or_query": {
                    "type": "string",
                    "description": "Exact factory_id or case-insensitive name substring.",
                },
                "detail_level": {
                    "type": "string",
                    "enum": ["summary", "full"],
                    "default": "summary",
                    "description": (
                        "Payload verbosity: 'summary' (default, returns recipe_summary and only "
                        "non-healthy machines) or 'full' (includes every individual machine)."
                    ),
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
            "in-game simulation clock (play_duration_sec/delta_play_sec), and diagnostics (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "only_issues": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, return only trains with diagnostics or derailment/stall flags.",
                },
                "plan_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Return only trains visiting at least one station attached to an in-plan factory.",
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
            "simulation clock, and diagnostics (read-only). Omits heavy route_polyline arrays by "
            "default (include_polylines=false)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "train_id_or_query": {
                    "type": "string",
                    "description": "Exact train_id or case-insensitive name substring.",
                },
                "include_polylines": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include raw 2D route_polyline coordinates (default: false to keep payloads compact).",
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
            "distance and loop time savings without modifying any save. Omits heavy "
            "map_polyline_before/after arrays by default (include_polylines=false)."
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
                "include_polylines": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include raw 2D map_polyline_before/after coordinates (default: false to keep payloads compact).",
                },
            },
            "required": ["train_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "simulate_route",
        "description": (
            "Simulate a read-only train route across 2+ existing stations on the directed rail "
            "graph before building or patching a train. Returns optimal stop order, leg-by-leg "
            "distances, est_loop_min, unreachable legs, and per-car/fleet max throughput by stack size."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "station_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 2,
                    "maxItems": 100,
                    "description": "List of at least 2 station IDs, actor IDs, identifier paths, or exact station names.",
                },
                "wagon_count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 4,
                    "description": "Number of freight/fluid cars in the simulated consist (default: 4).",
                },
                "optimize_order": {
                    "type": "boolean",
                    "default": True,
                    "description": "Optimize stop sequence for shortest directed loop distance (default: true).",
                },
                "load_cycle_sec": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 300.0,
                    "default": 27.0,
                    "description": "Estimated docking/loading dwell time per stop in seconds (default: 27.0).",
                },
            },
            "required": ["station_ids"],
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
                "plan_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Scope item balance exclusively to in-plan factories.",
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
        "name": "get_plan_schema",
        "description": (
            "Fetch the authoritative factory-plan.v1.json JSON Schema, Satisfactory 1.2.6 catalog "
            "authoring conventions, and an optional validated example payload from Satisfactory Mapper "
            "(GET /api/plan/schema, falling back gracefully to local schemas/factory-plan.v1.schema.json "
            "if the server is older or unreachable; read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_example": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include a compact validated factory-plan.v1.json example payload (default: true).",
                },
            },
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
            "(timetable edits, platform mode flips, renames, self-driving). Returns "
            "before/after diffs plus directed rail route_metrics, consist_alignment_warnings, "
            "item_throughput_impacts, and mainline_obstruction_warnings. Never exports "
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
    {
        "name": "set_factory_override",
        "description": (
            "Update Mapper SQLite metadata for a single factory (custom name, legacy flag, "
            "linked_plan_id, clear_linked_plan, notes). Modifies ONLY Satisfactory Mapper's "
            "local SQLite metadata; never touches .sav files or the game server."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "factory_id_or_query": {
                    "type": "string",
                    "description": "Exact factory_id or case-insensitive name substring.",
                },
                "custom_name": {
                    "type": "string",
                    "description": "Optional custom display name for the factory.",
                },
                "is_legacy": {
                    "type": "boolean",
                    "description": "Optional legacy flag (true marks factory as legacy and excludes it from in_plan).",
                },
                "linked_plan_id": {
                    "type": "string",
                    "description": "Optional plan_id from factory-plan.v1.json to link this factory to.",
                },
                "clear_linked_plan": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, explicitly clears linked_plan_id back to null.",
                },
                "notes": {
                    "type": "string",
                    "description": "Optional operator notes stored in Mapper SQLite.",
                },
            },
            "required": ["factory_id_or_query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "bulk_set_factory_overrides",
        "description": (
            "Batch-update Mapper SQLite metadata overrides across multiple factories in one call. "
            "Returns {updated: [...], errors: [...]}. Modifies ONLY Satisfactory Mapper's local "
            "SQLite metadata; never touches .sav files or the game server."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "overrides": {
                    "type": "array",
                    "minItems": 1,
                    "description": "List of factory override entries to apply.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "factory_id_or_query": {"type": "string"},
                            "custom_name": {"type": "string"},
                            "is_legacy": {"type": "boolean"},
                            "linked_plan_id": {"type": "string"},
                            "clear_linked_plan": {"type": "boolean", "default": False},
                            "notes": {"type": "string"},
                        },
                        "required": ["factory_id_or_query"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["overrides"],
            "additionalProperties": False,
        },
    },
    {
        "name": "set_station_override",
        "description": (
            "Attach a train station to a specific factory or detach it (omit/null factory_id_or_query) "
            "in Mapper SQLite metadata. Modifies ONLY Satisfactory Mapper's local SQLite metadata; "
            "never touches .sav files or the game server."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "station_id_or_query": {
                    "type": "string",
                    "description": "Exact station_id or case-insensitive station name substring.",
                },
                "factory_id_or_query": {
                    "type": ["string", "null"],
                    "description": "Target factory ID or name substring, or null/omitted to detach.",
                },
                "notes": {
                    "type": "string",
                    "description": "Optional operator notes stored in Mapper SQLite.",
                },
            },
            "required": ["station_id_or_query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "upload_plan",
        "description": (
            "Validate and upload a factory-plan.v1.json file (from plan_json_path or inline plan_json) "
            "to Satisfactory Mapper's local plan store (POST /api/settings/plan-file). Never touches "
            ".sav files or the game server."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan_json_path": {
                    "type": "string",
                    "description": "Local filesystem path to a factory-plan.v1.json file.",
                },
                "plan_json": {
                    "type": ["object", "string"],
                    "description": "Inline factory-plan.v1.json object or JSON string.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "propose_patch",
        "description": (
            "Submit a validated surgical save patch proposal to Satisfactory Mapper's human-approval "
            "inbox (POST /api/patch/proposals). Auto-resolves source_snapshot_id from /api/health if "
            "omitted and returns proposal ID, status, verified diffs, and any docked/drift warnings. "
            "Stored ONLY in Mapper's SQLite DB; NEVER writes, exports, or uploads .sav files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 200,
                    "description": "Concise human-readable title for the proposed patch.",
                },
                "rationale": {
                    "type": "string",
                    "default": "",
                    "description": "Explanation of root cause, expected impact, and trade-offs for human review.",
                },
                "operations": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "object"},
                    "description": "Non-empty list of PatchOperation objects to validate and propose.",
                },
                "source_snapshot_id": {
                    "type": "integer",
                    "description": "Optional base snapshot ID (auto-resolved from /api/health if omitted).",
                },
                "created_by": {
                    "type": "string",
                    "default": "agent",
                    "description": "Optional author identifier (default: 'agent').",
                },
            },
            "required": ["title", "operations"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_patch_proposals",
        "description": (
            "List surgical save patch proposals in Satisfactory Mapper's human-approval inbox "
            "(GET /api/patch/proposals), including pending_count and live preview diffs for pending "
            "proposals (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["pending", "staged", "dismissed", "all"],
                    "default": "pending",
                    "description": "Filter proposals by status (default: 'pending').",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "dismiss_patch_proposal",
        "description": (
            "Dismiss a patch proposal in Satisfactory Mapper's approval inbox "
            "(PATCH /api/patch/proposals/{proposal_id} with status='dismissed'). "
            "Modifies ONLY Mapper's SQLite DB; never touches .sav files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "proposal_id": {
                    "type": "integer",
                    "description": "Numeric ID of the patch proposal to dismiss.",
                },
                "reason": {
                    "type": "string",
                    "description": "Optional dismissal reason stored as resolution_note.",
                },
            },
            "required": ["proposal_id"],
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES = {tool["name"] for tool in TOOLS}


def _parse_bool(value: Any, *, default: bool = False, field_name: str = "boolean") -> bool:
    """Strictly parse a boolean argument without truthy-coercing 'false'/'0'/'no'."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in ("true", "1", "yes", "on"):
            return True
        if norm in ("false", "0", "no", "off"):
            return False
    raise ValueError(f"{field_name} must be a boolean (got {value!r}).")


def _parse_int(value: Any, *, field_name: str = "integer") -> int:
    """Strictly parse an integer argument, rejecting booleans."""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer, not a boolean.")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and (
            stripped.isdigit() or (stripped[0] in "+-" and len(stripped) > 1 and stripped[1:].isdigit())
        ):
            return int(stripped)
    raise ValueError(f"{field_name} must be an integer (got {value!r}).")


def _parse_finite_float(value: Any, *, field_name: str = "number") -> float:
    """Strictly parse a finite float argument, rejecting booleans and NaN/Inf."""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a finite number, not a boolean.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite number (got {value!r}).") from exc
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be a finite number (got {value!r}).")
    return num


def _resolve_factory_id_from_list(factories: list[dict[str, Any]], query: str) -> str:
    needle = query.strip().lower()
    if not needle:
        raise MapperAPIError("factory_id_or_query must not be empty.")

    exact_name_matches: list[dict[str, Any]] = []
    for fac in factories:
        fid = str(fac.get("factory_id", ""))
        if not fid:
            continue
        if fid.lower() == needle:
            return fid
        name = str(fac.get("name", ""))
        custom_name = str(fac.get("custom_name") or "")
        if needle in (name.lower(), custom_name.lower()):
            exact_name_matches.append(fac)

    if len(exact_name_matches) == 1:
        return str(exact_name_matches[0]["factory_id"])
    if len(exact_name_matches) > 1:
        options = ", ".join(
            f"{m.get('factory_id')} ({m.get('name')})" for m in exact_name_matches[:10]
        )
        raise ValueError(
            f"Ambiguous factory name '{query}' matched {len(exact_name_matches)} factories: {options}."
        )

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


def _resolve_factory_id(client: MapperHttpClient, query: str) -> str:
    payload = client.request_json("GET", "/api/factories", params={"hide_legacy": False})
    factories = payload.get("factories", []) if isinstance(payload, dict) else []
    return _resolve_factory_id_from_list(factories, query)


def _resolve_station_id(client: MapperHttpClient, query: str) -> str:
    payload = client.request_json("GET", "/api/stations")
    stations = payload.get("stations", []) if isinstance(payload, dict) else []
    needle = query.strip().lower()
    if not needle:
        raise MapperAPIError("station_id_or_query must not be empty.")

    exact_name_matches: list[dict[str, Any]] = []
    for st in stations:
        sid = str(st.get("station_id", ""))
        if not sid:
            continue
        actor_id = str(st.get("actor_id", ""))
        ident = str(st.get("identifier_path", ""))
        if needle in (sid.lower(), actor_id.lower(), ident.lower()):
            return sid
        name = str(st.get("name", ""))
        raw_name = str(st.get("raw_name") or "")
        if needle in (name.lower(), raw_name.lower()):
            exact_name_matches.append(st)

    if len(exact_name_matches) == 1:
        return str(exact_name_matches[0]["station_id"])
    if len(exact_name_matches) > 1:
        options = ", ".join(
            f"{m.get('station_id')} ({m.get('name')})" for m in exact_name_matches[:10]
        )
        raise ValueError(
            f"Ambiguous station name '{query}' matched {len(exact_name_matches)} stations: {options}."
        )

    matches = [
        st for st in stations
        if needle
        in f"{st.get('station_id', '')} {st.get('name', '')} {st.get('raw_name') or ''} {st.get('concise_label') or ''}".lower()
    ]
    if len(matches) == 1:
        return str(matches[0]["station_id"])
    if not matches:
        raise MapperAPIError(f"No station matched '{query}'.")
    options = ", ".join(f"{m.get('station_id')} ({m.get('name')})" for m in matches[:10])
    raise MapperAPIError(
        f"Multiple stations matched '{query}' ({len(matches)} matches): {options}."
    )


def _build_factory_override_body(arguments: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if arguments.get("custom_name") is not None:
        body["custom_name"] = str(arguments["custom_name"])
    if arguments.get("is_legacy") is not None:
        body["is_legacy"] = _parse_bool(arguments["is_legacy"], field_name="is_legacy")
    clear_linked = _parse_bool(
        arguments.get("clear_linked_plan"),
        default=False,
        field_name="clear_linked_plan",
    )
    if clear_linked:
        body["clear_linked_plan"] = True
    elif arguments.get("linked_plan_id") is not None:
        body["linked_plan_id"] = str(arguments["linked_plan_id"])
    if arguments.get("notes") is not None:
        body["notes"] = str(arguments["notes"])
    return body


def _load_plan_bytes_for_upload(arguments: dict[str, Any]) -> tuple[bytes, str]:
    plan_path = arguments.get("plan_json_path")
    plan_inline = arguments.get("plan_json")
    if plan_path is None and plan_inline is None:
        raise MapperAPIError("Either plan_json_path or plan_json must be provided.")

    filename = "factory-plan.v1.json"
    if plan_path is not None:
        path = Path(str(plan_path))
        if not path.is_file():
            raise MapperAPIError(f"Plan file not found: {plan_path}")
        filename = path.name or filename
        try:
            raw_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise MapperAPIError(f"Failed to read plan file {plan_path}: {exc}") from exc
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise MapperAPIError(f"Invalid JSON in {plan_path}: {exc}") from exc
        raw_bytes = raw_text.encode("utf-8")
    else:
        if isinstance(plan_inline, str):
            try:
                parsed = json.loads(plan_inline)
            except json.JSONDecodeError as exc:
                raise MapperAPIError(f"Invalid JSON string in plan_json: {exc}") from exc
            raw_bytes = plan_inline.encode("utf-8")
        elif isinstance(plan_inline, dict):
            parsed = plan_inline
            raw_bytes = json.dumps(plan_inline, indent=2).encode("utf-8")
        else:
            raise MapperAPIError("plan_json must be a JSON object or JSON string.")

    if not isinstance(parsed, dict):
        raise MapperAPIError("Plan JSON root must be an object.")
    missing = [k for k in ("schema_version", "plan_name", "factories") if k not in parsed]
    if missing:
        raise MapperAPIError(
            f"Plan JSON is missing required field(s): {', '.join(missing)}."
        )
    if not isinstance(parsed.get("factories"), list):
        raise MapperAPIError("Plan JSON 'factories' field must be an array.")
    return raw_bytes, filename


def _resolve_train_id(client: MapperHttpClient, query: str) -> str:
    payload = client.request_json("GET", "/api/trains")
    trains = payload.get("trains", []) if isinstance(payload, dict) else []
    needle = query.strip().lower()
    if not needle:
        raise MapperAPIError("train_id_or_query must not be empty.")

    exact_name_matches: list[dict[str, Any]] = []
    for tr in trains:
        tid = str(tr.get("train_id", ""))
        if not tid:
            continue
        actor_id = str(tr.get("actor_id", ""))
        if needle in (tid.lower(), actor_id.lower()):
            return tid
        name = str(tr.get("name", ""))
        if needle == name.lower():
            exact_name_matches.append(tr)

    if len(exact_name_matches) == 1:
        return str(exact_name_matches[0]["train_id"])
    if len(exact_name_matches) > 1:
        options = ", ".join(
            f"{m.get('train_id')} ({m.get('name')})" for m in exact_name_matches[:10]
        )
        raise ValueError(
            f"Ambiguous train name '{query}' matched {len(exact_name_matches)} trains: {options}."
        )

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


def _load_local_plan_schema_fallback(
    *,
    include_example: bool,
    fallback_reason: str,
) -> dict[str, Any]:
    path = LOCAL_PLAN_SCHEMA_PATH
    if not path.is_file():
        raise MapperAPIError(
            f"{fallback_reason} (local fallback schema not found at {path})"
        )
    try:
        schema_doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MapperAPIError(
            f"{fallback_reason} (failed to read local fallback schema at {path}: {exc})"
        ) from exc

    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "game_build": 588266,
        "schema": schema_doc,
        "conventions": list(FALLBACK_PLAN_SCHEMA_CONVENTIONS),
        "source": "local_fallback",
        "fallback_reason": fallback_reason,
    }
    if include_example:
        payload["example"] = json.loads(json.dumps(FALLBACK_PLAN_SCHEMA_EXAMPLE))
    return payload


def execute_tool(
    name: str,
    arguments: dict[str, Any],
    client: MapperHttpClient,
) -> tuple[str, bool]:
    """Execute one of the 19 Mapper telemetry, preview, metadata, or proposal tools.

    Returns (text, is_error).
    """
    try:
        if name == "get_triage_summary":
            fmt = str(arguments.get("format", "markdown")).lower()
            hide_legacy = _parse_bool(arguments.get("hide_legacy"), default=True, field_name="hide_legacy")
            include_muted = _parse_bool(arguments.get("include_muted"), default=False, field_name="include_muted")
            plan_only = _parse_bool(arguments.get("plan_only"), default=False, field_name="plan_only")
            params: dict[str, Any] = {
                "hide_legacy": hide_legacy,
                "include_muted": include_muted,
            }
            if plan_only:
                params["plan_only"] = True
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
            hide_legacy = _parse_bool(arguments.get("hide_legacy"), default=True, field_name="hide_legacy")
            plan_only = _parse_bool(arguments.get("plan_only"), default=False, field_name="plan_only")
            health_filter = arguments.get("health_filter")
            params = {"hide_legacy": hide_legacy}
            if plan_only:
                params["plan_only"] = True
            data = client.request_json(
                "GET",
                "/api/factories",
                params=params,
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
            detail_level = str(arguments.get("detail_level", "summary")).strip().lower()
            if detail_level not in ("summary", "full"):
                return f"Invalid detail_level '{detail_level}'. Expected 'summary' or 'full'.", True
            fid = _resolve_factory_id(client, query)
            quoted = urllib.parse.quote(fid, safe="")
            detail = client.request_json(
                "GET",
                f"/api/factories/{quoted}",
                params={"detail_level": detail_level},
            )
            return json.dumps(detail, indent=2), False

        if name == "list_trains":
            only_issues = _parse_bool(arguments.get("only_issues"), default=False, field_name="only_issues")
            plan_only = _parse_bool(arguments.get("plan_only"), default=False, field_name="plan_only")
            params = {"plan_only": True} if plan_only else None
            data = client.request_json("GET", "/api/trains", params=params)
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
            include_polylines = _parse_bool(
                arguments.get("include_polylines"),
                default=False,
                field_name="include_polylines",
            )
            tid = _resolve_train_id(client, query)
            quoted = urllib.parse.quote(tid, safe="")
            detail = client.request_json(
                "GET",
                f"/api/trains/{quoted}",
                params={"include_polylines": include_polylines},
            )
            return json.dumps(detail, indent=2), False

        if name == "optimize_train_loop":
            train_query = str(arguments.get("train_id", "")).strip()
            if not train_query:
                return "train_id is required.", True
            mode = str(arguments.get("mode", "car_simulated"))
            if mode not in ("cyclic", "car_simulated"):
                return f"Invalid mode '{mode}'. Expected 'cyclic' or 'car_simulated'.", True
            include_polylines = _parse_bool(
                arguments.get("include_polylines"),
                default=False,
                field_name="include_polylines",
            )
            resolved_tid = _resolve_train_id(client, train_query)
            quoted = urllib.parse.quote(resolved_tid, safe="")
            result = client.request_json(
                "POST",
                f"/api/trains/{quoted}/optimize-loop",
                params={"include_polylines": include_polylines},
                json_body={"mode": mode},
            )
            return json.dumps(result, indent=2), False

        if name == "simulate_route":
            raw_station_ids = arguments.get("station_ids")
            if not isinstance(raw_station_ids, list) or len(raw_station_ids) < 2:
                return "station_ids must be an array with at least 2 station identifiers or names.", True
            station_ids = [str(s).strip() for s in raw_station_ids if str(s).strip()]
            if len(station_ids) < 2:
                return "station_ids must contain at least 2 non-empty station identifiers or names.", True
            try:
                wagon_count = _parse_int(arguments.get("wagon_count", 4), field_name="wagon_count")
            except ValueError:
                return "wagon_count must be an integer between 1 and 20.", True
            if wagon_count < 1 or wagon_count > 20:
                return "wagon_count must be an integer between 1 and 20.", True
            optimize_order = _parse_bool(
                arguments.get("optimize_order"),
                default=True,
                field_name="optimize_order",
            )
            try:
                load_cycle_sec = _parse_finite_float(
                    arguments.get("load_cycle_sec", 27.0),
                    field_name="load_cycle_sec",
                )
            except ValueError:
                return "load_cycle_sec must be a finite number between 0 and 300.", True
            if load_cycle_sec < 0.0 or load_cycle_sec > 300.0:
                return "load_cycle_sec must be a finite number between 0 and 300.", True
            result = client.request_json(
                "POST",
                "/api/rail/simulate-route",
                json_body={
                    "station_ids": station_ids,
                    "wagon_count": wagon_count,
                    "optimize_order": optimize_order,
                    "load_cycle_sec": load_cycle_sec,
                },
            )
            return json.dumps(result, indent=2), False

        if name == "get_item_balance":
            deficits_only = _parse_bool(
                arguments.get("deficits_only"),
                default=False,
                field_name="deficits_only",
            )
            item_query = arguments.get("item_query")
            hide_legacy = _parse_bool(arguments.get("hide_legacy"), default=True, field_name="hide_legacy")
            plan_only = _parse_bool(arguments.get("plan_only"), default=False, field_name="plan_only")
            params = {"hide_legacy": hide_legacy}
            if plan_only:
                params["plan_only"] = True
            data = client.request_json(
                "GET",
                "/api/balance",
                params=params,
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
                exact_items = [
                    r for r in items
                    if str(r.get("display_name", "")).strip().lower() == q
                    or str(r.get("item_class", "")).strip().lower() == q
                ]
                if exact_items:
                    items = exact_items
                else:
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
                        params=params,
                    )
            return json.dumps(out, indent=2), False

        if name == "get_power_grid":
            data = client.request_json("GET", "/api/power")
            return json.dumps(data, indent=2), False

        if name == "get_plan_schema":
            include_example = _parse_bool(
                arguments.get("include_example"),
                default=True,
                field_name="include_example",
            )
            try:
                data = client.request_json("GET", "/api/plan/schema")
                if isinstance(data, dict) and not include_example and "example" in data:
                    data = dict(data)
                    data.pop("example", None)
                return json.dumps(data, indent=2), False
            except MapperAPIError as exc:
                fallback = _load_local_plan_schema_fallback(
                    include_example=include_example,
                    fallback_reason=str(exc),
                )
                return json.dumps(fallback, indent=2), False

        if name == "get_plan_comparison":
            data = client.request_json("GET", "/api/plan/compare")
            return json.dumps(data, indent=2), False

        if name == "preview_patch":
            if "source_snapshot_id" not in arguments or "operations" not in arguments:
                return "source_snapshot_id and operations are required.", True
            try:
                snap_id = _parse_int(arguments["source_snapshot_id"], field_name="source_snapshot_id")
            except ValueError:
                return "source_snapshot_id must be an integer.", True
            operations = arguments["operations"]
            if not isinstance(operations, list) or not operations:
                return "operations must be a non-empty array.", True
            allow_docked_override = _parse_bool(
                arguments.get("allow_docked_override"),
                default=False,
                field_name="allow_docked_override",
            )
            payload = {
                "source_snapshot_id": snap_id,
                "operations": operations,
                "allow_docked_override": allow_docked_override,
            }
            data = client.request_json("POST", "/api/patch/preview", json_body=payload)
            return json.dumps(data, indent=2), False

        if name == "set_factory_override":
            query = str(arguments.get("factory_id_or_query", ""))
            fid = _resolve_factory_id(client, query)
            body = _build_factory_override_body(arguments)
            quoted = urllib.parse.quote(fid, safe="")
            data = client.request_json(
                "PATCH", f"/api/factories/{quoted}/override", json_body=body
            )
            return json.dumps(data, indent=2), False

        if name == "bulk_set_factory_overrides":
            overrides = arguments.get("overrides")
            if not isinstance(overrides, list) or not overrides:
                return "overrides must be a non-empty array.", True
            fac_payload = client.request_json(
                "GET", "/api/factories", params={"hide_legacy": False}
            )
            factories = fac_payload.get("factories", []) if isinstance(fac_payload, dict) else []
            updated: list[Any] = []
            errors: list[dict[str, Any]] = []
            for idx, item in enumerate(overrides):
                if not isinstance(item, dict):
                    errors.append(
                        {"index": idx, "factory_id_or_query": "", "error": "Override entry must be an object."}
                    )
                    continue
                query = str(item.get("factory_id_or_query", ""))
                try:
                    fid = _resolve_factory_id_from_list(factories, query)
                    body = _build_factory_override_body(item)
                    quoted = urllib.parse.quote(fid, safe="")
                    res = client.request_json(
                        "PATCH", f"/api/factories/{quoted}/override", json_body=body
                    )
                    updated.append(res)
                except (MapperAPIError, ValueError) as exc:
                    errors.append(
                        {"index": idx, "factory_id_or_query": query, "error": str(exc)}
                    )
            return json.dumps({"updated": updated, "errors": errors}, indent=2), False

        if name == "set_station_override":
            st_query = str(arguments.get("station_id_or_query", ""))
            sid = _resolve_station_id(client, st_query)
            raw_fac = arguments.get("factory_id_or_query")
            target_fid: str | None = None
            if raw_fac is not None and str(raw_fac).strip():
                target_fid = _resolve_factory_id(client, str(raw_fac))
            body: dict[str, Any] = {"factory_id": target_fid}
            if arguments.get("notes") is not None:
                body["notes"] = str(arguments["notes"])
            quoted = urllib.parse.quote(sid, safe="")
            data = client.request_json(
                "PATCH", f"/api/stations/{quoted}/override", json_body=body
            )
            return json.dumps(data, indent=2), False

        if name == "upload_plan":
            raw_bytes, filename = _load_plan_bytes_for_upload(arguments)
            data = client.request_multipart(
                "POST",
                "/api/settings/plan-file",
                field_name="file",
                filename=filename,
                content=raw_bytes,
                content_type="application/json",
            )
            return json.dumps(data, indent=2), False

        if name == "propose_patch":
            title = str(arguments.get("title", "")).strip()
            if not title:
                return "title is required and must not be empty.", True
            operations = arguments.get("operations")
            if not isinstance(operations, list) or not operations:
                return "operations must be a non-empty array.", True

            raw_snap = arguments.get("source_snapshot_id")
            if raw_snap is not None:
                try:
                    snap_id = _parse_int(raw_snap, field_name="source_snapshot_id")
                except ValueError:
                    return "source_snapshot_id must be an integer.", True
            else:
                health = client.request_json("GET", "/api/health")
                active_snap = health.get("active_snapshot_id") if isinstance(health, dict) else None
                if active_snap is None:
                    return (
                        "source_snapshot_id was omitted and no active snapshot is loaded.",
                        True,
                    )
                snap_id = _parse_int(active_snap, field_name="active_snapshot_id")

            payload: dict[str, Any] = {
                "title": title,
                "rationale": str(arguments.get("rationale") or ""),
                "created_by": str(arguments.get("created_by") or "agent").strip() or "agent",
                "source_snapshot_id": snap_id,
                "operations": operations,
            }
            data = client.request_json("POST", "/api/patch/proposals", json_body=payload)
            return json.dumps(data, indent=2), False

        if name == "list_patch_proposals":
            status_val = str(arguments.get("status", "pending")).strip().lower()
            if status_val not in ("pending", "staged", "dismissed", "all"):
                return (
                    f"Invalid status '{status_val}'. Expected 'pending', 'staged', 'dismissed', or 'all'.",
                    True,
                )
            data = client.request_json(
                "GET",
                "/api/patch/proposals",
                params={"status": status_val},
            )
            return json.dumps(data, indent=2), False

        if name == "dismiss_patch_proposal":
            if "proposal_id" not in arguments or arguments["proposal_id"] is None:
                return "proposal_id is required.", True
            try:
                proposal_id = _parse_int(arguments["proposal_id"], field_name="proposal_id")
            except ValueError:
                return "proposal_id must be an integer.", True
            body: dict[str, Any] = {"status": "dismissed"}
            if arguments.get("reason") is not None:
                body["resolution_note"] = str(arguments["reason"])
            data = client.request_json(
                "PATCH",
                f"/api/patch/proposals/{proposal_id}",
                json_body=body,
            )
            return json.dumps(data, indent=2), False

        return f"Unknown tool: {name}", True
    except (MapperAPIError, ValueError) as exc:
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

        try:
            response = handle_jsonrpc_message(message, api)
        except Exception as exc:
            req_id = message.get("id") if isinstance(message, dict) else None
            response = _jsonrpc_error(req_id, -32603, f"Internal error: {exc}")
        if response is not None:
            try:
                encoded = json.dumps(response, allow_nan=False)
            except (TypeError, ValueError) as exc:
                req_id = message.get("id") if isinstance(message, dict) else None
                encoded = json.dumps(
                    _jsonrpc_error(req_id, -32603, f"Internal serialization error: {exc}")
                )
            stdout.write(encoded + "\n")
            stdout.flush()


def main() -> None:
    run_stdio_server()


if __name__ == "__main__":
    main()
