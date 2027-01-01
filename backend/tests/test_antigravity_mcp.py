"""Unit tests for Antigravity stdio MCP server and zero-dependency mapper CLI.

All HTTP calls are mocked via unittest.mock (zero live network access).
"""

from __future__ import annotations

import importlib.util
import io
import json
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import patch

import jsonschema
import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
MCP_SERVER_PATH = REPO_ROOT / "integrations" / "antigravity" / "mcp_server.py"
CLI_PATH = REPO_ROOT / "scripts" / "mapper_cli.py"
SKILL_PATH = REPO_ROOT / "integrations" / "antigravity" / "satisfactory-mapper-skill" / "SKILL.md"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mcp_server = _load_module("satisfactory_mapper_mcp_server", MCP_SERVER_PATH)
mapper_cli = _load_module("satisfactory_mapper_cli", CLI_PATH)


class _FakeHTTPResponse:
    """Minimal context-manager stand-in for urllib.request.urlopen responses."""

    def __init__(self, body: str | dict[str, Any], status: int = 200) -> None:
        if isinstance(body, str):
            self._bytes = body.encode("utf-8")
        else:
            self._bytes = json.dumps(body).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _MockRouter:
    """Routes mocked urllib.request.Request objects and records every call."""

    def __init__(self, routes: dict[tuple[str, str], Any]) -> None:
        self.routes = routes
        self.calls: list[dict[str, Any]] = []

    def __call__(self, req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
        method = req.get_method()
        full_url = req.full_url
        body_bytes = req.data if req.data else None
        headers = {k.lower(): v for k, v in req.header_items()}
        content_type = headers.get("content-type", "")
        parsed_body: Any = None
        raw_text: str | None = None
        if body_bytes is not None:
            raw_text = body_bytes.decode("utf-8", errors="replace")
            if "application/json" in content_type or not content_type.startswith("multipart/"):
                try:
                    parsed_body = json.loads(raw_text)
                except json.JSONDecodeError:
                    parsed_body = raw_text
            else:
                parsed_body = raw_text
        self.calls.append(
            {
                "method": method,
                "url": full_url,
                "headers": headers,
                "body": parsed_body,
                "raw_body": raw_text,
            }
        )
        # Match full URL suffix after host (path + query) first, then path only
        from urllib.parse import urlsplit

        parts = urlsplit(full_url)
        path_with_query = f"{parts.path}?{parts.query}" if parts.query else parts.path
        if (method, path_with_query) in self.routes:
            result = self.routes[(method, path_with_query)]
        elif (method, parts.path) in self.routes:
            result = self.routes[(method, parts.path)]
        else:
            raise AssertionError(f"Unexpected mocked HTTP request: {method} {path_with_query}")

        if isinstance(result, Exception):
            raise result
        return _FakeHTTPResponse(result)


EXPECTED_TOOL_NAMES = {
    "get_triage_summary",
    "list_factories",
    "inspect_factory",
    "list_trains",
    "inspect_train",
    "optimize_train_loop",
    "simulate_route",
    "get_item_balance",
    "get_power_grid",
    "get_plan_schema",
    "get_plan_comparison",
    "preview_patch",
    "set_factory_override",
    "bulk_set_factory_overrides",
    "set_station_override",
    "upload_plan",
    "propose_patch",
    "list_patch_proposals",
    "dismiss_patch_proposal",
}


# ---------------------------------------------------------------------------
# MCP Server Protocol & Tool Tests
# ---------------------------------------------------------------------------


def test_mcp_initialize_ping_and_notification() -> None:
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    init_resp = mcp_server.handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        },
        client,
    )
    assert init_resp is not None
    assert init_resp["id"] == 1
    assert init_resp["result"]["protocolVersion"] == "2024-11-05"
    assert "tools" in init_resp["result"]["capabilities"]
    assert init_resp["result"]["serverInfo"]["name"] == "satisfactory-mapper"

    notif_resp = mcp_server.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        client,
    )
    assert notif_resp is None

    ping_resp = mcp_server.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        client,
    )
    assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_mcp_tools_list_exposes_exact_19_safe_tools() -> None:
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")
    resp = mcp_server.handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        client,
    )
    assert resp is not None
    tools = resp["result"]["tools"]
    assert len(tools) == 19
    names = {t["name"] for t in tools}
    assert names == EXPECTED_TOOL_NAMES
    tools_by_name = {t["name"]: t for t in tools}
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        # Guardrail: no .sav export or Dedicated Server save-write tools exposed
        assert "export" not in tool["name"]
        assert "server" not in tool["name"]
        assert "save" not in tool["name"]
        if "upload" in tool["name"]:
            assert tool["name"] == "upload_plan"

    # Confirm plan_only parameter exists on the 4 scoped query tools
    for scoped_tool in ("get_triage_summary", "list_factories", "list_trains", "get_item_balance"):
        props = tools_by_name[scoped_tool]["inputSchema"]["properties"]
        assert "plan_only" in props
        assert props["plan_only"]["type"] == "boolean"

    # Confirm Item #6 payload trimming defaults in schemas
    assert tools_by_name["inspect_factory"]["inputSchema"]["properties"]["detail_level"]["default"] == "summary"
    assert tools_by_name["inspect_train"]["inputSchema"]["properties"]["include_polylines"]["default"] is False
    assert tools_by_name["optimize_train_loop"]["inputSchema"]["properties"]["include_polylines"]["default"] is False

    # Confirm Item #4 simulate_route schema
    sim_props = tools_by_name["simulate_route"]["inputSchema"]["properties"]
    assert "station_ids" in sim_props
    assert sim_props["wagon_count"]["default"] == 4
    assert sim_props["optimize_order"]["default"] is True
    assert sim_props["load_cycle_sec"]["default"] == 27.0


def test_mcp_call_get_triage_summary_markdown_and_json() -> None:
    md_text = "# Satisfactory Triage\n\n- Rank 1 (score 85): Starving Aluminum Ingots\n"
    json_triage = {
        "snapshot_id": 7,
        "save_hash": "abc123",
        "hide_legacy": False,
        "include_muted": True,
        "summary": {
            "raw_alert_count": 20,
            "action_required_count": 4,
            "collapsed_downstream_count": 6,
            "expected_backpressure_count": 7,
            "advisory_count": 3,
        },
        "top_fixes": [],
        "expected_backpressure": [],
        "advisory": [],
    }
    router = _MockRouter(
        {
            ("GET", "/api/triage/markdown?hide_legacy=true&include_muted=false"): md_text,
            ("GET", "/api/triage?hide_legacy=false&include_muted=true"): json_triage,
        }
    )
    client = mcp_server.MapperHttpClient(
        base_url="http://mock.local:8000",
        api_key="secret-key",
    )

    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        resp_md = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "get_triage_summary", "arguments": {}},
            },
            client,
        )
        assert resp_md is not None
        assert resp_md["result"]["isError"] is False
        assert "Starving Aluminum Ingots" in resp_md["result"]["content"][0]["text"]
        assert router.calls[0]["headers"].get("x-api-key") == "secret-key"

        resp_json = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "get_triage_summary",
                    "arguments": {
                        "format": "json",
                        "hide_legacy": False,
                        "include_muted": True,
                    },
                },
            },
            client,
        )
        assert resp_json is not None
        assert resp_json["result"]["isError"] is False
        parsed = json.loads(resp_json["result"]["content"][0]["text"])
        assert parsed["summary"]["action_required_count"] == 4


def test_mcp_call_inspect_factory_resolves_substring() -> None:
    router = _MockRouter(
        {
            ("GET", "/api/factories?hide_legacy=false"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": False,
                "factories": [
                    {"factory_id": "fac-rubber-plastic", "name": "Rubber & Plastic"},
                    {"factory_id": "fac-hmf", "name": "Heavy Modular Frame"},
                ],
            },
            ("GET", "/api/factories/fac-rubber-plastic"): {
                "factory_id": "fac-rubber-plastic",
                "name": "Rubber & Plastic",
                "health_status": "healthy",
                "machine_count": 159,
                "active_machines": 150,
                "avg_efficiency": 0.94,
                "power_mw": 4200.0,
                "centroid_m": {"x": 100.0, "y": -200.0, "z": 10.0},
                "extractors": [
                    {
                        "actor_id": "ext-1",
                        "building_class": "Build_OilPump_C",
                        "building_name": "Oil Extractor",
                        "resource_name": "Crude Oil",
                        "purity": "pure",
                        "rate_per_min": 600.0,
                    }
                ],
                "attached_stations": [],
                "outputs": [],
                "inputs": [],
                "machines": [],
                "alerts": [],
            },
        }
    )
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        resp = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "inspect_factory",
                    "arguments": {"factory_id_or_query": "rubber"},
                },
            },
            client,
        )
    assert resp is not None
    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["factory_id"] == "fac-rubber-plastic"
    assert len(payload["extractors"]) == 1
    assert payload["extractors"][0]["resource_name"] == "Crude Oil"


def test_mcp_call_preview_patch_is_read_only_preview() -> None:
    preview_resp = {
        "source_snapshot_id": 5,
        "source_save_hash": "hash5",
        "latest_snapshot_id": 5,
        "snapshot_drifted": False,
        "can_export": True,
        "blocking_errors": [],
        "warnings": ["Train currently moving; verify timetable locally."],
        "diffs": [
            {
                "target_type": "train",
                "target_id": "tr-1",
                "target_name": "Rubber Express",
                "field": "name",
                "before": "Rubber Express",
                "after": "Rubber & Plastic Express",
            }
        ],
    }
    router = _MockRouter({("POST", "/api/patch/preview"): preview_resp})
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    ops = [{"op": "rename_train", "train_id": "tr-1", "new_name": "Rubber & Plastic Express"}]
    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        resp = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "preview_patch",
                    "arguments": {
                        "source_snapshot_id": 5,
                        "operations": ops,
                        "allow_docked_override": False,
                    },
                },
            },
            client,
        )
    assert resp is not None
    assert resp["result"]["isError"] is False
    assert len(router.calls) == 1
    assert router.calls[0]["method"] == "POST"
    assert router.calls[0]["url"].endswith("/api/patch/preview")
    assert router.calls[0]["body"] == {
        "source_snapshot_id": 5,
        "operations": ops,
        "allow_docked_override": False,
    }
    parsed = json.loads(resp["result"]["content"][0]["text"])
    assert parsed["can_export"] is True
    assert len(parsed["diffs"]) == 1


def test_mcp_unknown_tool_and_unreachable_server_errors() -> None:
    client = mcp_server.MapperHttpClient(base_url="http://unreachable.local:9999")

    # Unknown tool returns JSON-RPC -32602 error
    unknown_resp = mcp_server.handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {"name": "export_patch_live", "arguments": {}},
        },
        client,
    )
    assert unknown_resp is not None
    assert "error" in unknown_resp
    assert unknown_resp["error"]["code"] == -32602
    assert "Unknown tool" in unknown_resp["error"]["message"]

    # Unreachable Satisfactory Mapper returns clean MCP tool isError=True result
    with patch.object(
        mcp_server.urllib.request,
        "urlopen",
        side_effect=urllib.error.URLError("Connection refused"),
    ):
        conn_resp = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {"name": "get_power_grid", "arguments": {}},
            },
            client,
        )
    assert conn_resp is not None
    assert conn_resp["result"]["isError"] is True
    assert "unreachable" in conn_resp["result"]["content"][0]["text"].lower()


def test_mcp_stdio_roundtrip_stream() -> None:
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n"
    )
    stdout = io.StringIO()
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")
    mcp_server.run_stdio_server(stdin=stdin, stdout=stdout, client=client)

    lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 2  # notification emits no line
    first = json.loads(lines[0])
    second = json.loads(lines[1])
    assert first["id"] == 1
    assert first["result"]["serverInfo"]["name"] == "satisfactory-mapper"
    assert second["id"] == 2
    assert len(second["result"]["tools"]) == 19


def test_mcp_plan_only_query_params_passed() -> None:
    router = _MockRouter(
        {
            ("GET", "/api/triage/markdown?hide_legacy=true&include_muted=false&plan_only=true"): (
                "# Plan Triage\nplan_only=True"
            ),
            ("GET", "/api/factories?hide_legacy=true&plan_only=true"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": True,
                "plan_only": True,
                "in_plan_factory_count": 1,
                "factories": [{"factory_id": "fac-1", "name": "HMF", "in_plan": True}],
            },
            ("GET", "/api/trains?plan_only=true"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "plan_only": True,
                "trains": [{"train_id": "tr-1", "name": "HMF Express", "issue_count": 0}],
            },
            ("GET", "/api/balance?hide_legacy=true&plan_only=true"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": True,
                "plan_only": True,
                "items": [
                    {
                        "item_class": "Desc_ModularFrameHeavy_C",
                        "display_name": "Heavy Modular Frame",
                        "net_live": 10.0,
                        "status": "surplus",
                    }
                ],
            },
            ("GET", "/api/balance/Desc_ModularFrameHeavy_C/locations?hide_legacy=true&plan_only=true"): {
                "snapshot_id": 1,
                "item_class": "Desc_ModularFrameHeavy_C",
                "display_name": "Heavy Modular Frame",
                "locations": [],
            },
        }
    )
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        r1 = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {"name": "get_triage_summary", "arguments": {"plan_only": True}},
            },
            client,
        )
        assert r1 is not None and r1["result"]["isError"] is False
        assert "plan_only=True" in r1["result"]["content"][0]["text"]

        r2 = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "tools/call",
                "params": {"name": "list_factories", "arguments": {"plan_only": True}},
            },
            client,
        )
        assert r2 is not None and r2["result"]["isError"] is False
        assert json.loads(r2["result"]["content"][0]["text"])["plan_only"] is True

        r3 = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 32,
                "method": "tools/call",
                "params": {"name": "list_trains", "arguments": {"plan_only": True}},
            },
            client,
        )
        assert r3 is not None and r3["result"]["isError"] is False
        assert json.loads(r3["result"]["content"][0]["text"])["plan_only"] is True

        r4 = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 33,
                "method": "tools/call",
                "params": {
                    "name": "get_item_balance",
                    "arguments": {"plan_only": True, "item_query": "heavy modular"},
                },
            },
            client,
        )
        assert r4 is not None and r4["result"]["isError"] is False
        bal_parsed = json.loads(r4["result"]["content"][0]["text"])
        assert bal_parsed["plan_only"] is True
        assert "locations" in bal_parsed


def test_mcp_metadata_annotation_and_upload_plan_tools(tmp_path: Path) -> None:
    plan_file = tmp_path / "factory-plan.v1.json"
    plan_doc = {
        "schema_version": "1.0",
        "plan_name": "Phase 4 Test Plan",
        "phase": 4,
        "factories": [],
    }
    plan_file.write_text(json.dumps(plan_doc), encoding="utf-8")

    router = _MockRouter(
        {
            ("GET", "/api/factories?hide_legacy=false"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": False,
                "factories": [
                    {"factory_id": "fac-rubber", "name": "Rubber & Plastic"},
                    {"factory_id": "fac-hmf", "name": "Heavy Modular Frame"},
                ],
            },
            ("GET", "/api/stations"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "stations": [
                    {"station_id": "st-rubber-out", "name": "OUT: Rubber", "raw_name": "Rubber Out"},
                ],
            },
            ("PATCH", "/api/factories/fac-rubber/override"): {
                "factory_id": "fac-rubber",
                "custom_name": "Oil Hub",
                "is_legacy": False,
                "linked_plan_id": "plan-oil",
                "notes": "Main petrochemical site",
                "updated_at": "2026-01-01T00:00:00Z",
            },
            ("PATCH", "/api/factories/fac-hmf/override"): {
                "factory_id": "fac-hmf",
                "custom_name": None,
                "is_legacy": True,
                "linked_plan_id": None,
                "notes": None,
                "updated_at": "2026-01-01T00:00:00Z",
            },
            ("PATCH", "/api/stations/st-rubber-out/override"): {
                "station_id": "st-rubber-out",
                "factory_id": "fac-rubber",
                "notes": "Pinned via MCP",
                "updated_at": "2026-01-01T00:00:00Z",
            },
            ("POST", "/api/settings/plan-file"): {
                "status": "ok",
                "plan_name": "Phase 4 Test Plan",
                "phase": 4,
                "factories_count": 0,
                "train_routes_count": 0,
                "stations_count": 0,
                "warnings": [],
            },
        }
    )
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000", api_key="k1")

    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        # 1. set_factory_override
        r_set = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 40,
                "method": "tools/call",
                "params": {
                    "name": "set_factory_override",
                    "arguments": {
                        "factory_id_or_query": "rubber",
                        "custom_name": "Oil Hub",
                        "linked_plan_id": "plan-oil",
                        "notes": "Main petrochemical site",
                    },
                },
            },
            client,
        )
        assert r_set is not None and r_set["result"]["isError"] is False
        assert json.loads(r_set["result"]["content"][0]["text"])["linked_plan_id"] == "plan-oil"
        patch_call = [c for c in router.calls if c["method"] == "PATCH"][-1]
        assert patch_call["body"] == {
            "custom_name": "Oil Hub",
            "linked_plan_id": "plan-oil",
            "notes": "Main petrochemical site",
        }

        # 2. bulk_set_factory_overrides (2 valid + 1 unmatched -> partial errors reported cleanly)
        r_bulk = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 41,
                "method": "tools/call",
                "params": {
                    "name": "bulk_set_factory_overrides",
                    "arguments": {
                        "overrides": [
                            {"factory_id_or_query": "rubber", "linked_plan_id": "plan-oil"},
                            {"factory_id_or_query": "hmf", "is_legacy": True, "clear_linked_plan": True},
                            {"factory_id_or_query": "nonexistent-site", "is_legacy": True},
                        ]
                    },
                },
            },
            client,
        )
        assert r_bulk is not None and r_bulk["result"]["isError"] is False
        bulk_out = json.loads(r_bulk["result"]["content"][0]["text"])
        assert len(bulk_out["updated"]) == 2
        assert len(bulk_out["errors"]) == 1
        assert bulk_out["errors"][0]["factory_id_or_query"] == "nonexistent-site"

        # 3. set_station_override (attach) and (detach)
        r_st_attach = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {
                    "name": "set_station_override",
                    "arguments": {
                        "station_id_or_query": "Rubber Out",
                        "factory_id_or_query": "rubber",
                        "notes": "Pinned via MCP",
                    },
                },
            },
            client,
        )
        assert r_st_attach is not None and r_st_attach["result"]["isError"] is False
        assert router.calls[-1]["body"] == {"factory_id": "fac-rubber", "notes": "Pinned via MCP"}

        r_st_detach = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 43,
                "method": "tools/call",
                "params": {
                    "name": "set_station_override",
                    "arguments": {"station_id_or_query": "st-rubber-out"},
                },
            },
            client,
        )
        assert r_st_detach is not None and r_st_detach["result"]["isError"] is False
        assert router.calls[-1]["body"] == {"factory_id": None}

        # 4. upload_plan (from path AND inline object)
        r_up_path = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 44,
                "method": "tools/call",
                "params": {"name": "upload_plan", "arguments": {"plan_json_path": str(plan_file)}},
            },
            client,
        )
        assert r_up_path is not None and r_up_path["result"]["isError"] is False
        assert json.loads(r_up_path["result"]["content"][0]["text"])["plan_name"] == "Phase 4 Test Plan"
        assert "multipart/form-data" in router.calls[-1]["headers"]["content-type"]
        assert "Phase 4 Test Plan" in (router.calls[-1]["raw_body"] or "")

        r_up_inline = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 45,
                "method": "tools/call",
                "params": {"name": "upload_plan", "arguments": {"plan_json": plan_doc}},
            },
            client,
        )
        assert r_up_inline is not None and r_up_inline["result"]["isError"] is False
        assert json.loads(r_up_inline["result"]["content"][0]["text"])["status"] == "ok"


def test_mcp_patch_proposal_tools() -> None:
    ops = [
        {
            "op": "rename_train",
            "train_id": "tr-alum",
            "new_name": "Aluminum Express",
        }
    ]
    proposal_created = {
        "id": 42,
        "title": "Rename Aluminum Train",
        "rationale": "Match Phase 4 route naming",
        "created_by": "planner-agent",
        "source_snapshot_id": 7,
        "operations": ops,
        "status": "pending",
        "resolution_note": None,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "preview": {
            "source_snapshot_id": 7,
            "source_save_hash": "h7",
            "latest_snapshot_id": 7,
            "snapshot_drifted": False,
            "can_export": True,
            "blocking_errors": [],
            "warnings": [],
            "diffs": [
                {
                    "target_type": "train",
                    "target_id": "tr-alum",
                    "target_name": "Train 1",
                    "field": "mTrainName",
                    "before": "Train 1",
                    "after": "Aluminum Express",
                }
            ],
        },
    }
    proposal_dismissed = dict(proposal_created)
    proposal_dismissed["status"] = "dismissed"
    proposal_dismissed["resolution_note"] = "Superseded"
    proposal_dismissed["preview"] = None

    router = _MockRouter(
        {
            ("GET", "/api/health"): {"status": "ok", "active_snapshot_id": 7},
            ("POST", "/api/patch/proposals"): proposal_created,
            ("GET", "/api/patch/proposals?status=pending"): {
                "pending_count": 1,
                "proposals": [proposal_created],
            },
            ("PATCH", "/api/patch/proposals/42"): proposal_dismissed,
        }
    )
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000", api_key="k1")

    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        # 1. propose_patch auto-resolving source_snapshot_id from /api/health
        r_prop = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 50,
                "method": "tools/call",
                "params": {
                    "name": "propose_patch",
                    "arguments": {
                        "title": "Rename Aluminum Train",
                        "rationale": "Match Phase 4 route naming",
                        "created_by": "planner-agent",
                        "operations": ops,
                    },
                },
            },
            client,
        )
        assert r_prop is not None and r_prop["result"]["isError"] is False
        parsed_prop = json.loads(r_prop["result"]["content"][0]["text"])
        assert parsed_prop["id"] == 42
        assert parsed_prop["status"] == "pending"
        assert len(parsed_prop["preview"]["diffs"]) == 1
        assert router.calls[0]["method"] == "GET"
        assert router.calls[0]["url"].endswith("/api/health")
        assert router.calls[1]["method"] == "POST"
        assert router.calls[1]["body"]["source_snapshot_id"] == 7
        assert router.calls[1]["body"]["created_by"] == "planner-agent"

        # 2. list_patch_proposals
        r_list = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 51,
                "method": "tools/call",
                "params": {
                    "name": "list_patch_proposals",
                    "arguments": {"status": "pending"},
                },
            },
            client,
        )
        assert r_list is not None and r_list["result"]["isError"] is False
        parsed_list = json.loads(r_list["result"]["content"][0]["text"])
        assert parsed_list["pending_count"] == 1
        assert len(parsed_list["proposals"]) == 1

        # 3. dismiss_patch_proposal
        r_dis = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 52,
                "method": "tools/call",
                "params": {
                    "name": "dismiss_patch_proposal",
                    "arguments": {"proposal_id": 42, "reason": "Superseded"},
                },
            },
            client,
        )
        assert r_dis is not None and r_dis["result"]["isError"] is False
        parsed_dis = json.loads(r_dis["result"]["content"][0]["text"])
        assert parsed_dis["status"] == "dismissed"
        assert parsed_dis["resolution_note"] == "Superseded"
        assert router.calls[-1]["body"] == {
            "status": "dismissed",
            "resolution_note": "Superseded",
        }


def test_mcp_call_get_plan_schema_http_and_local_fallback() -> None:
    mock_payload = {
        "schema_version": "1.0",
        "game_build": 588266,
        "schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "Satisfactory Mapper Factory Plan v1",
            "type": "object",
            "required": ["schema_version", "plan_name", "factories"],
        },
        "conventions": ["Use 1.2.6 catalog names."],
        "example": {
            "schema_version": "1.0",
            "plan_name": "Mock Example",
            "factories": [],
        },
    }
    router = _MockRouter({("GET", "/api/plan/schema"): mock_payload})
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    # 1. Live HTTP path (default include_example=True and include_example=False)
    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        r_full = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 60,
                "method": "tools/call",
                "params": {"name": "get_plan_schema", "arguments": {}},
            },
            client,
        )
        assert r_full is not None and r_full["result"]["isError"] is False
        parsed_full = json.loads(r_full["result"]["content"][0]["text"])
        assert parsed_full["schema_version"] == "1.0"
        assert parsed_full["game_build"] == 588266
        assert parsed_full["example"]["plan_name"] == "Mock Example"

        r_no_ex = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 61,
                "method": "tools/call",
                "params": {"name": "get_plan_schema", "arguments": {"include_example": False}},
            },
            client,
        )
        assert r_no_ex is not None and r_no_ex["result"]["isError"] is False
        parsed_no_ex = json.loads(r_no_ex["result"]["content"][0]["text"])
        assert "example" not in parsed_no_ex
        assert parsed_no_ex["schema"]["title"] == "Satisfactory Mapper Factory Plan v1"

    # 2. Local fallback when server is older (HTTP 404)
    http_404 = urllib.error.HTTPError(
        url="http://mock.local:8000/api/plan/schema",
        code=404,
        msg="Not Found",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(b'{"detail":"Not Found"}'),
    )
    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=http_404):
        r_fb_404 = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 62,
                "method": "tools/call",
                "params": {"name": "get_plan_schema", "arguments": {}},
            },
            client,
        )
        assert r_fb_404 is not None and r_fb_404["result"]["isError"] is False
        parsed_fb = json.loads(r_fb_404["result"]["content"][0]["text"])
        assert parsed_fb["source"] == "local_fallback"
        assert parsed_fb["schema_version"] == "1.0"
        assert parsed_fb["game_build"] == 588266
        assert len(parsed_fb["conventions"]) >= 5
        jsonschema.validate(instance=parsed_fb["example"], schema=parsed_fb["schema"])

    # 3. Local fallback when server is unreachable (URLError) with include_example=False
    with patch.object(
        mcp_server.urllib.request,
        "urlopen",
        side_effect=urllib.error.URLError("Connection refused"),
    ):
        r_fb_down = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 63,
                "method": "tools/call",
                "params": {"name": "get_plan_schema", "arguments": {"include_example": False}},
            },
            client,
        )
        assert r_fb_down is not None and r_fb_down["result"]["isError"] is False
        parsed_down = json.loads(r_fb_down["result"]["content"][0]["text"])
        assert parsed_down["source"] == "local_fallback"
        assert "example" not in parsed_down
        assert "$defs" in parsed_down["schema"]


# ---------------------------------------------------------------------------
# Zero-Dependency CLI Tests
# ---------------------------------------------------------------------------


def test_cli_triage_markdown_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    router = _MockRouter(
        {
            ("GET", "/api/triage/markdown?hide_legacy=true&include_muted=false"): (
                "# Triage Brief\n1. Fix power fuel supply"
            ),
            ("GET", "/api/triage?hide_legacy=false&include_muted=true"): {
                "snapshot_id": 2,
                "summary": {"raw_alert_count": 12, "action_required_count": 3},
                "top_fixes": [],
            },
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        rc1 = mapper_cli.run_cli(["triage", "--format", "md"], client=client)
        out1 = capsys.readouterr().out
        assert rc1 == 0
        assert "Fix power fuel supply" in out1

        rc2 = mapper_cli.run_cli(
            ["triage", "--format", "json", "--include-legacy", "--include-muted"],
            client=client,
        )
        out2 = capsys.readouterr().out
        assert rc2 == 0
        parsed = json.loads(out2)
        assert parsed["summary"]["action_required_count"] == 3


def test_cli_balance_deficits_only_and_single_item_locations(
    capsys: pytest.CaptureFixture[str],
) -> None:
    balance_payload = {
        "snapshot_id": 3,
        "save_hash": "h3",
        "hide_legacy": True,
        "items": [
            {
                "item_class": "Desc_AluminumIngot_C",
                "display_name": "Aluminum Ingot",
                "unit": "items/min",
                "live_prod": 480.0,
                "live_cons": 600.0,
                "net_live": -120.0,
                "net_max": -120.0,
                "stored_total": 350.0,
                "status": "deficit",
            },
            {
                "item_class": "Desc_IronPlate_C",
                "display_name": "Iron Plate",
                "unit": "items/min",
                "live_prod": 500.0,
                "live_cons": 200.0,
                "net_live": 300.0,
                "net_max": 300.0,
                "stored_total": 1200.0,
                "status": "surplus",
            },
        ],
    }
    locations_payload = {
        "snapshot_id": 3,
        "item_class": "Desc_AluminumIngot_C",
        "display_name": "Aluminum Ingot",
        "locations": [
            {
                "kind": "producer",
                "entity_id": "fac-alum",
                "label": "Aluminum Smelters",
                "factory_name": "Aluminum Ingot",
                "rate_per_min": 480.0,
                "stored_units": 200.0,
                "unit": "items",
            }
        ],
    }
    router = _MockRouter(
        {
            ("GET", "/api/balance?hide_legacy=true"): balance_payload,
            ("GET", "/api/balance/Desc_AluminumIngot_C/locations?hide_legacy=true"): locations_payload,
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        rc1 = mapper_cli.run_cli(["balance", "--deficits-only"], client=client)
        out1 = capsys.readouterr().out
        assert rc1 == 0
        assert "Aluminum Ingot" in out1
        assert "Iron Plate" not in out1

        rc2 = mapper_cli.run_cli(["balance", "--item", "aluminum"], client=client)
        out2 = capsys.readouterr().out
        assert rc2 == 0
        assert "Locations for Aluminum Ingot (1)" in out2
        assert "Aluminum Smelters" in out2


def test_cli_factory_summary_includes_extractors_terminal_and_flows(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = _MockRouter(
        {
            ("GET", "/api/factories?hide_legacy=false"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": False,
                "factories": [
                    {"factory_id": "fac-rubber-plastic", "name": "Rubber & Plastic"},
                ],
            },
            ("GET", "/api/factories/fac-rubber-plastic"): {
                "factory_id": "fac-rubber-plastic",
                "name": "Rubber & Plastic",
                "health_status": "healthy",
                "machine_count": 159,
                "active_machines": 155,
                "avg_efficiency": 0.96,
                "power_mw": 4100.0,
                "centroid_m": {"x": 120.0, "y": -50.0, "z": 12.0},
                "outputs": [
                    {
                        "item_class": "Desc_Rubber_C",
                        "display_name": "Rubber",
                        "rate_per_min": 900.0,
                        "max_rate_per_min": 900.0,
                        "unit": "items/min",
                    }
                ],
                "inputs": [
                    {
                        "item_class": "Desc_LiquidOil_C",
                        "display_name": "Crude Oil",
                        "rate_per_min": 600.0,
                        "max_rate_per_min": 600.0,
                        "unit": "m3/min",
                    }
                ],
                "extractors": [
                    {
                        "actor_id": "ext-oil-1",
                        "building_class": "Build_OilPump_C",
                        "building_name": "Oil Extractor",
                        "resource_name": "Crude Oil",
                        "purity": "pure",
                        "clock_pct": 250.0,
                        "health_status": "healthy",
                        "rate_per_min": 600.0,
                        "rate_inferred": False,
                        "shared_factory_count": 1,
                        "distance_m": 140.0,
                    }
                ],
                "attached_stations": [
                    {
                        "station_id": "st-rp-out",
                        "raw_name": "OUT: Rubber, Plastic x2",
                        "concise_label": "OUT: Rubber, Plastic x2",
                        "physical_direction": "export",
                        "direction_mismatch": False,
                        "bay_strip": [
                            {
                                "bay_index": 0,
                                "kind": "freight",
                                "mode": "load",
                                "item_name": "Rubber",
                                "fill_pct": 85.0,
                            }
                        ],
                        "visiting_trains": [{"train_id": "tr-1", "train_name": "Rubber Train"}],
                    }
                ],
                "machines": [
                    {
                        "actor_id": "m-1",
                        "building_name": "Refinery",
                        "recipe_name": "Recycled Rubber",
                        "health_status": "healthy",
                    }
                ],
                "alerts": [],
            },
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        rc = mapper_cli.run_cli(["factory", "rubber"], client=client)
    out = capsys.readouterr().out
    assert rc == 0
    assert "Rubber & Plastic (fac-rubber-plastic)" in out
    assert "Oil Extractor (Crude Oil, pure)" in out
    assert "OUT: Rubber, Plastic x2 (export)" in out
    assert "OUT Rubber: 900.0" in out


def test_cli_preview_patch_reads_ops_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ops_file = tmp_path / "ops.json"
    ops_file.write_text(
        json.dumps(
            {
                "source_snapshot_id": 9,
                "operations": [
                    {
                        "op": "set_self_driving",
                        "train_id": "tr-alum",
                        "enabled": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    router = _MockRouter(
        {
            ("POST", "/api/patch/preview"): {
                "source_snapshot_id": 9,
                "source_save_hash": "h9",
                "latest_snapshot_id": 9,
                "snapshot_drifted": False,
                "can_export": True,
                "blocking_errors": [],
                "warnings": [],
                "diffs": [
                    {
                        "target_type": "train",
                        "target_id": "tr-alum",
                        "target_name": "Aluminum Loop",
                        "field": "self_driving_enabled",
                        "before": False,
                        "after": True,
                    }
                ],
                "is_edited_save_notice": "SaveDataHash unmodified.",
            }
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        rc = mapper_cli.run_cli(["preview-patch", str(ops_file)], client=client)
    out = capsys.readouterr().out
    assert rc == 0
    assert "Patch Preview (READ-ONLY): can_export=True" in out
    assert "Aluminum Loop" in out
    assert "False -> True" in out
    assert router.calls[0]["url"].endswith("/api/patch/preview")


def test_cli_power_plan_compare_and_optimize_train(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = _MockRouter(
        {
            ("GET", "/api/power"): {
                "snapshot_id": 4,
                "total_capacity_mw": 25000.0,
                "total_production_mw": 24000.0,
                "total_consumption_mw": 18000.0,
                "total_max_consumption_mw": 21000.0,
                "total_battery_stored_mwh": 1000.0,
                "total_battery_capacity_mwh": 1000.0,
                "circuits": [
                    {
                        "circuit_id": 1,
                        "capacity_mw": 25000.0,
                        "consumption_mw": 18000.0,
                        "headroom_mw": 7000.0,
                        "utilization_pct": 72.0,
                        "deficit_inferred": False,
                        "inferred": True,
                    }
                ],
            },
            ("GET", "/api/plan/compare"): {
                "snapshot_id": 4,
                "plan_loaded": True,
                "plan_name": "Phase 4 Mega Plan",
                "phase": 4,
                "tolerance_pct": 5.0,
                "summary": {"factories_on_target": 5, "factories_under_producing": 2},
                "global_targets": [],
                "factories": [],
                "trains": [],
                "stations": [],
            },
            ("POST", "/api/trains/tr-1/optimize-loop"): {
                "train_id": "tr-1",
                "mode": "car_simulated",
                "algorithm_used": "held_karp_exact",
                "feasible": True,
                "current_order": [0, 1, 2],
                "optimized_order": [0, 2, 1],
                "current_distance_m": 4500.0,
                "optimized_distance_m": 3800.0,
                "distance_saved_m": 700.0,
                "current_loop_min": 6.5,
                "optimized_loop_min": 5.4,
                "time_saved_min": 1.1,
                "proposed_stops": [],
                "car_simulation_trace": [],
            },
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        assert mapper_cli.run_cli(["power"], client=client) == 0
        assert "25000.0 MW" in capsys.readouterr().out

        assert mapper_cli.run_cli(["plan-compare"], client=client) == 0
        assert "Phase 4 Mega Plan" in capsys.readouterr().out

        assert mapper_cli.run_cli(["optimize-train", "tr-1", "--mode", "car_simulated"], client=client) == 0
        opt_out = capsys.readouterr().out
        assert "saved 700 m" in opt_out
        assert "saved 1.10 min" in opt_out


def test_cli_plan_only_and_metadata_subcommands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan_file = tmp_path / "my-plan.json"
    plan_file.write_text(
        json.dumps({"schema_version": "1.0", "plan_name": "CLI Plan", "phase": 4, "factories": []}),
        encoding="utf-8",
    )

    router = _MockRouter(
        {
            ("GET", "/api/triage/markdown?hide_legacy=true&include_muted=false&plan_only=true"): (
                "# Triage Plan Only"
            ),
            ("GET", "/api/balance?hide_legacy=true&plan_only=true"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": True,
                "plan_only": True,
                "items": [],
            },
            ("GET", "/api/factories?hide_legacy=true&plan_only=true"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": True,
                "plan_only": True,
                "in_plan_factory_count": 1,
                "factories": [
                    {
                        "factory_id": "fac-steel",
                        "name": "Steel Works",
                        "in_plan": True,
                        "is_legacy": False,
                        "health_status": "healthy",
                        "active_machines": 10,
                        "machine_count": 10,
                        "power_mw": 200.0,
                    }
                ],
            },
            ("GET", "/api/trains?plan_only=true"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "plan_only": True,
                "trains": [
                    {
                        "train_id": "tr-steel",
                        "name": "Steel Hauler",
                        "consist": "L-W-W",
                        "stop_count": 2,
                        "issue_count": 0,
                    }
                ],
            },
            ("GET", "/api/factories?hide_legacy=false"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "hide_legacy": False,
                "factories": [{"factory_id": "fac-steel", "name": "Steel Works"}],
            },
            ("GET", "/api/stations"): {
                "snapshot_id": 1,
                "save_hash": "h1",
                "stations": [{"station_id": "st-steel", "name": "Steel Out"}],
            },
            ("PATCH", "/api/factories/fac-steel/override"): {
                "factory_id": "fac-steel",
                "custom_name": "North Steel",
                "is_legacy": False,
                "linked_plan_id": None,
                "notes": "Updated via CLI",
                "updated_at": "2026-01-01T00:00:00Z",
            },
            ("PATCH", "/api/stations/st-steel/override"): {
                "station_id": "st-steel",
                "factory_id": None,
                "notes": None,
                "updated_at": "2026-01-01T00:00:00Z",
            },
            ("POST", "/api/settings/plan-file"): {
                "status": "ok",
                "plan_name": "CLI Plan",
                "phase": 4,
                "factories_count": 0,
                "train_routes_count": 0,
                "stations_count": 0,
                "warnings": [],
            },
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        assert mapper_cli.run_cli(["triage", "--plan-only"], client=client) == 0
        assert "Triage Plan Only" in capsys.readouterr().out

        assert mapper_cli.run_cli(["balance", "--plan-only"], client=client) == 0
        assert "0 item(s)" in capsys.readouterr().out

        assert mapper_cli.run_cli(["factory", "--plan-only"], client=client) == 0
        assert "Steel Works" in capsys.readouterr().out

        assert mapper_cli.run_cli(["train", "--plan-only"], client=client) == 0
        assert "Steel Hauler" in capsys.readouterr().out

        assert (
            mapper_cli.run_cli(
                [
                    "set-factory",
                    "steel",
                    "--name",
                    "North Steel",
                    "--legacy",
                    "false",
                    "--clear-plan",
                    "--notes",
                    "Updated via CLI",
                ],
                client=client,
            )
            == 0
        )
        assert "Updated factory override: fac-steel" in capsys.readouterr().out
        assert router.calls[-1]["body"] == {
            "custom_name": "North Steel",
            "is_legacy": False,
            "clear_linked_plan": True,
            "notes": "Updated via CLI",
        }

        assert mapper_cli.run_cli(["set-station", "Steel Out", "--detach"], client=client) == 0
        assert "(detached)" in capsys.readouterr().out
        assert router.calls[-1]["body"] == {"factory_id": None}

        assert mapper_cli.run_cli(["upload-plan", str(plan_file)], client=client) == 0
        assert "Uploaded plan: CLI Plan" in capsys.readouterr().out
        assert "multipart/form-data" in router.calls[-1]["headers"]["content-type"]


def test_cli_patch_proposal_subcommands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ops_file = tmp_path / "proposal_ops.json"
    ops_list = [
        {
            "op": "set_self_driving",
            "train_id": "tr-steel",
            "enabled": True,
        }
    ]
    ops_file.write_text(json.dumps(ops_list), encoding="utf-8")

    proposal_rec = {
        "id": 11,
        "title": "Enable Steel Train Self-Driving",
        "rationale": "Train was left manual after debugging",
        "created_by": "cli-agent",
        "source_snapshot_id": 5,
        "operations": ops_list,
        "status": "pending",
        "resolution_note": None,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "preview": {
            "source_snapshot_id": 5,
            "source_save_hash": "h5",
            "latest_snapshot_id": 5,
            "snapshot_drifted": False,
            "can_export": True,
            "blocking_errors": [],
            "warnings": [],
            "diffs": [
                {
                    "target_type": "train",
                    "target_id": "tr-steel",
                    "target_name": "Steel Hauler",
                    "field": "mIsSelfDrivingEnabled",
                    "before": False,
                    "after": True,
                }
            ],
        },
    }
    dismissed_rec = dict(proposal_rec)
    dismissed_rec["status"] = "dismissed"
    dismissed_rec["resolution_note"] = "Handled in-game"
    dismissed_rec["preview"] = None

    router = _MockRouter(
        {
            ("GET", "/api/health"): {"status": "ok", "active_snapshot_id": 5},
            ("POST", "/api/patch/proposals"): proposal_rec,
            ("GET", "/api/patch/proposals?status=all"): {
                "pending_count": 1,
                "proposals": [proposal_rec],
            },
            ("PATCH", "/api/patch/proposals/11"): dismissed_rec,
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000", api_key="k1")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        rc1 = mapper_cli.run_cli(
            [
                "propose-patch",
                str(ops_file),
                "--title",
                "Enable Steel Train Self-Driving",
                "--rationale",
                "Train was left manual after debugging",
                "--created-by",
                "cli-agent",
            ],
            client=client,
        )
        out1 = capsys.readouterr().out
        assert rc1 == 0
        assert "Proposal #11 [pending]: Enable Steel Train Self-Driving" in out1
        assert "False -> True" in out1
        assert router.calls[1]["body"]["source_snapshot_id"] == 5

        rc2 = mapper_cli.run_cli(["proposals", "--status", "all"], client=client)
        out2 = capsys.readouterr().out
        assert rc2 == 0
        assert "Patch Proposals: 1 shown (pending total: 1)" in out2
        assert "Enable Steel Train Self-Driving" in out2

        rc3 = mapper_cli.run_cli(
            ["dismiss-proposal", "11", "--reason", "Handled in-game"],
            client=client,
        )
        out3 = capsys.readouterr().out
        assert rc3 == 0
        assert "Proposal #11 [dismissed]" in out3
        assert "Handled in-game" in out3
        assert router.calls[-1]["body"] == {
            "status": "dismissed",
            "resolution_note": "Handled in-game",
        }


def test_cli_plan_schema_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    schema_payload = {
        "schema_version": "1.0",
        "game_build": 588266,
        "schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "https://satisfactory-mapper.local/schemas/factory-plan.v1.schema.json",
            "title": "Satisfactory Mapper Factory Plan v1",
            "type": "object",
            "required": ["schema_version", "plan_name", "factories"],
            "$defs": {"PlanFactory": {"type": "object"}},
        },
        "conventions": [
            "Catalog-backed Display Name or 1.2.6 ClassName resolution.",
            "Explicit [] = None vs '*' = All stop filters.",
        ],
        "example": {
            "schema_version": "1.0",
            "plan_name": "CLI Schema Example",
            "factories": [],
        },
    }
    router = _MockRouter({("GET", "/api/plan/schema"): schema_payload})
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        # Default formatted output
        rc1 = mapper_cli.run_cli(["plan-schema"], client=client)
        out1 = capsys.readouterr().out
        assert rc1 == 0
        assert "Factory Plan Schema v1.0" in out1
        assert "Authoring Conventions (2):" in out1
        assert "CLI Schema Example" in out1

        # --schema-only prints raw JSON Schema object
        rc2 = mapper_cli.run_cli(["plan-schema", "--schema-only"], client=client)
        out2 = capsys.readouterr().out
        assert rc2 == 0
        parsed_schema = json.loads(out2)
        assert parsed_schema["title"] == "Satisfactory Mapper Factory Plan v1"
        assert "conventions" not in parsed_schema

        # --json prints full API payload
        rc3 = mapper_cli.run_cli(["plan-schema", "--json"], client=client)
        out3 = capsys.readouterr().out
        assert rc3 == 0
        parsed_full = json.loads(out3)
        assert parsed_full["schema_version"] == "1.0"
        assert parsed_full["game_build"] == 588266
        assert parsed_full["example"]["plan_name"] == "CLI Schema Example"


def test_mcp_payload_trimming_defaults_and_simulate_route() -> None:
    sim_resp = {
        "ordered_station_ids": ["st-a", "st-b"],
        "ordered_station_names": ["OUT: Steel", "IN: Frames"],
        "optimized": True,
        "wagon_count": 4,
        "total_distance_m": 3200.0,
        "est_loop_min": 4.8,
        "original_distance_m": 3200.0,
        "original_est_loop_min": 4.8,
        "distance_saved_m": 0.0,
        "legs": [
            {
                "from_station_id": "st-a",
                "from_station_name": "OUT: Steel",
                "to_station_id": "st-b",
                "to_station_name": "IN: Frames",
                "distance_m": 1600.0,
                "reachable": True,
            },
            {
                "from_station_id": "st-b",
                "from_station_name": "IN: Frames",
                "to_station_id": "st-a",
                "to_station_name": "OUT: Steel",
                "distance_m": 1600.0,
                "reachable": True,
            },
        ],
        "unreachable_legs": [],
        "throughput_by_stack_size": [
            {
                "stack_size": 100,
                "label": "Stack 100",
                "per_car_per_min": 666.7,
                "fleet_per_min": 2666.7,
                "unit": "items/min",
            }
        ],
    }
    router = _MockRouter(
        {
            ("GET", "/api/factories?hide_legacy=false"): {
                "factories": [{"factory_id": "fac-mod", "name": "Modular Frame"}]
            },
            ("GET", "/api/factories/fac-mod?detail_level=summary"): {
                "factory_id": "fac-mod",
                "name": "Modular Frame",
                "detail_level": "summary",
                "region_label": "southeast (Grass Fields)",
                "machines": [],
            },
            ("GET", "/api/factories/fac-mod?detail_level=full"): {
                "factory_id": "fac-mod",
                "name": "Modular Frame",
                "detail_level": "full",
                "machines": [{"actor_id": "m-1", "health_status": "healthy"}],
            },
            ("GET", "/api/trains"): {
                "trains": [{"train_id": "tr-1", "name": "Steel Express"}]
            },
            ("GET", "/api/trains/tr-1?include_polylines=false"): {
                "train_id": "tr-1",
                "name": "Steel Express",
                "route_polyline": [],
            },
            ("GET", "/api/trains/tr-1?include_polylines=true"): {
                "train_id": "tr-1",
                "name": "Steel Express",
                "route_polyline": [{"x": 0.0, "y": 0.0}],
            },
            ("POST", "/api/trains/tr-1/optimize-loop?include_polylines=false"): {
                "train_id": "tr-1",
                "mode": "car_simulated",
                "feasible": True,
                "map_polyline_before": [],
                "map_polyline_after": [],
            },
            ("POST", "/api/trains/tr-1/optimize-loop?include_polylines=true"): {
                "train_id": "tr-1",
                "mode": "cyclic",
                "feasible": True,
                "map_polyline_before": [{"x": 1.0, "y": 2.0}],
                "map_polyline_after": [{"x": 1.0, "y": 2.0}],
            },
            ("POST", "/api/rail/simulate-route"): sim_resp,
        }
    )
    client = mcp_server.MapperHttpClient(base_url="http://mock.local:8000")

    with patch.object(mcp_server.urllib.request, "urlopen", side_effect=router):
        # inspect_factory defaults to detail_level=summary
        r_fac_sum = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {"name": "inspect_factory", "arguments": {"factory_id_or_query": "modular"}},
            },
            client,
        )
        assert r_fac_sum is not None and r_fac_sum["result"]["isError"] is False
        assert json.loads(r_fac_sum["result"]["content"][0]["text"])["detail_level"] == "summary"
        assert router.calls[-1]["url"].endswith("/api/factories/fac-mod?detail_level=summary")

        # inspect_factory with detail_level=full
        r_fac_full = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 102,
                "method": "tools/call",
                "params": {
                    "name": "inspect_factory",
                    "arguments": {"factory_id_or_query": "modular", "detail_level": "full"},
                },
            },
            client,
        )
        assert r_fac_full is not None and r_fac_full["result"]["isError"] is False
        assert router.calls[-1]["url"].endswith("/api/factories/fac-mod?detail_level=full")

        # inspect_train defaults to include_polylines=false
        r_tr_no = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 103,
                "method": "tools/call",
                "params": {"name": "inspect_train", "arguments": {"train_id_or_query": "steel"}},
            },
            client,
        )
        assert r_tr_no is not None and r_tr_no["result"]["isError"] is False
        assert router.calls[-1]["url"].endswith("/api/trains/tr-1?include_polylines=false")

        # inspect_train with include_polylines=true
        r_tr_yes = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 104,
                "method": "tools/call",
                "params": {
                    "name": "inspect_train",
                    "arguments": {"train_id_or_query": "steel", "include_polylines": True},
                },
            },
            client,
        )
        assert r_tr_yes is not None and r_tr_yes["result"]["isError"] is False
        assert router.calls[-1]["url"].endswith("/api/trains/tr-1?include_polylines=true")

        # optimize_train_loop defaults to include_polylines=false
        r_opt_no = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 105,
                "method": "tools/call",
                "params": {"name": "optimize_train_loop", "arguments": {"train_id": "tr-1"}},
            },
            client,
        )
        assert r_opt_no is not None and r_opt_no["result"]["isError"] is False
        assert router.calls[-1]["url"].endswith("/api/trains/tr-1/optimize-loop?include_polylines=false")

        # optimize_train_loop with include_polylines=true
        r_opt_yes = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 106,
                "method": "tools/call",
                "params": {
                    "name": "optimize_train_loop",
                    "arguments": {"train_id": "tr-1", "mode": "cyclic", "include_polylines": True},
                },
            },
            client,
        )
        assert r_opt_yes is not None and r_opt_yes["result"]["isError"] is False
        assert router.calls[-1]["url"].endswith("/api/trains/tr-1/optimize-loop?include_polylines=true")

        # simulate_route MCP tool
        r_sim = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 107,
                "method": "tools/call",
                "params": {
                    "name": "simulate_route",
                    "arguments": {
                        "station_ids": ["st-a", "st-b"],
                        "wagon_count": 4,
                        "optimize_order": True,
                        "load_cycle_sec": 27.0,
                    },
                },
            },
            client,
        )
        assert r_sim is not None and r_sim["result"]["isError"] is False
        assert router.calls[-1]["url"].endswith("/api/rail/simulate-route")
        assert router.calls[-1]["body"] == {
            "station_ids": ["st-a", "st-b"],
            "wagon_count": 4,
            "optimize_order": True,
            "load_cycle_sec": 27.0,
        }
        parsed_sim = json.loads(r_sim["result"]["content"][0]["text"])
        assert parsed_sim["est_loop_min"] == 4.8

        # simulate_route rejects < 2 stations
        r_sim_err = mcp_server.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 108,
                "method": "tools/call",
                "params": {
                    "name": "simulate_route",
                    "arguments": {"station_ids": ["st-a"]},
                },
            },
            client,
        )
        assert r_sim_err is not None and r_sim_err["result"]["isError"] is True


def test_cli_simulate_route_and_payload_trimming_flags(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = _MockRouter(
        {
            ("POST", "/api/rail/simulate-route"): {
                "ordered_station_ids": ["st-1", "st-2"],
                "ordered_station_names": ["OUT: Steel", "IN: Frames"],
                "optimized": False,
                "wagon_count": 3,
                "total_distance_m": 2400.0,
                "est_loop_min": 3.9,
                "original_distance_m": 2400.0,
                "original_est_loop_min": 3.9,
                "distance_saved_m": 0.0,
                "legs": [
                    {
                        "from_station_id": "st-1",
                        "from_station_name": "OUT: Steel",
                        "to_station_id": "st-2",
                        "to_station_name": "IN: Frames",
                        "distance_m": 1200.0,
                        "reachable": True,
                    }
                ],
                "unreachable_legs": [],
                "throughput_by_stack_size": [
                    {
                        "stack_size": 200,
                        "label": "Stack 200",
                        "per_car_per_min": 1641.0,
                        "fleet_per_min": 4923.1,
                        "unit": "items/min",
                    }
                ],
            },
        }
    )
    client = mapper_cli.MapperClient(base_url="http://mock.local:8000")

    with patch.object(mapper_cli.urllib.request, "urlopen", side_effect=router):
        rc = mapper_cli.run_cli(
            ["simulate-route", "st-1", "st-2", "--wagons", "3", "--no-optimize", "--load-cycle-sec", "20"],
            client=client,
        )
        out = capsys.readouterr().out
        assert rc == 0
        assert "Route Simulation (3 wagons, optimized=False):" in out
        assert "OUT: Steel -> IN: Frames" in out
        assert "est 3.90 min" in out
        assert "Stack 200" in out
        assert router.calls[-1]["body"] == {
            "station_ids": ["st-1", "st-2"],
            "wagon_count": 3,
            "optimize_order": False,
            "load_cycle_sec": 20.0,
        }


def test_skill_frontmatter_and_zero_em_dashes() -> None:
    """Verify Antigravity SKILL.md frontmatter and zero U+2014 across owned files."""
    skill_text = SKILL_PATH.read_text(encoding="utf-8")
    assert skill_text.startswith("---\n")
    assert "name: satisfactory-mapper" in skill_text
    assert "description:" in skill_text
    assert "19 tools total" in skill_text
    assert "get_plan_schema" in skill_text
    assert "simulate_route" in skill_text

    owned_files = [
        REPO_ROOT / "backend" / "app" / "api" / "routes_observability.py",
        MCP_SERVER_PATH,
        CLI_PATH,
        SKILL_PATH,
        REPO_ROOT / "frontend" / "src" / "views" / "trains" / "PatchReviewModal.tsx",
        REPO_ROOT / "scripts" / "install_antigravity_skill.sh",
        REPO_ROOT / ".github" / "workflows" / "docker.yml",
        REPO_ROOT / "docker-compose.yml",
        REPO_ROOT / "README.md",
        Path(__file__),
        REPO_ROOT / "backend" / "tests" / "test_api_integration.py",
    ]
    for fpath in owned_files:
        text = fpath.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"Em-dash found in {fpath}"
