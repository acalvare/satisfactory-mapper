"""Wave 0 foundation smoke tests for contracts, catalog, fixtures, and mock routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import jsonschema
from fastapi.testclient import TestClient

from app.main import app


def test_local_test_saves_exist(latest_sav_path: Path, older_sav_path: Path) -> None:
    assert latest_sav_path.is_file()
    assert latest_sav_path.stat().st_size > 1_000_000
    assert older_sav_path.is_file()
    assert older_sav_path.stat().st_size > 1_000_000


def test_catalog_1_2_invariants(catalog_data: dict[str, Any]) -> None:
    assert catalog_data["game_version"] == "1.2.6"
    assert catalog_data["game_build"] == 588266
    assert catalog_data["constants"]["platform_load_cycle_sec"] == 27.0
    assert catalog_data["constants"]["fluid_car_capacity_m3"] == 1600.0
    assert catalog_data["buildings"]["Build_ConveyorBeltMk6_C"]["max_items_per_min"] == 1200.0
    assert catalog_data["buildings"]["Build_PipelineMK2_C"]["max_m3_per_min"] == 600.0
    assert catalog_data["items"]["Desc_Water_C"]["stack_size"] == 50000
    assert catalog_data["items"]["Desc_IronPlate_C"]["stack_size"] == 200
    assert len(catalog_data["items"]) >= 150
    assert len(catalog_data["recipes"]) >= 500


def test_plan_schema_validates_example(plan_schema: dict[str, Any]) -> None:
    jsonschema.Draft202012Validator.check_schema(plan_schema)
    sample = {
        "schema_version": "1.0",
        "game_build": 588266,
        "plan_name": "Phase 4 Modular Microfactories",
        "phase": 4,
        "tolerance_pct": 5.0,
        "generated_at": "2026-12-31T00:00:00Z",
        "global_targets": [
            {
                "item": "Assembly Director System",
                "target_net_per_min": 4.0,
                "purpose": "space_elevator",
                "priority": "high",
            }
        ],
        "stations": [
            {
                "station_id": "st-steel-export",
                "name_hint": "Steel Export (<-Steel, <-Steel)",
                "is_merged": False,
                "bays": [
                    {"bay_index": 1, "direction": "load", "item": "Steel Ingot", "owner_train": "Steel Main"}
                ],
            }
        ],
        "factories": [
            {
                "plan_id": "mf-hmf-main",
                "name": "Heavy Modular Frames Microfactory",
                "category": "intermediate",
                "priority": "high",
                "status": "planned",
                "match_hints": {
                    "station_names": ["HMF Export"],
                    "primary_output_item": "Heavy Modular Frame",
                    "approx_coords_m": {"x": -1200, "y": 850},
                    "radius_m": 250,
                },
                "outputs": [{"item": "Heavy Modular Frame", "target_per_min": 20.0, "is_primary": True}],
                "inputs": [{"item": "Steel Pipe", "target_per_min": 180.0, "supply_mode": "train"}],
                "byproducts": [{"item": "Polymer Resin", "target_per_min": 0.0, "disposition": "sink"}],
                "sinks": [{"item": "Polymer Resin", "expected_overflow_only": True}],
                "recipes": [
                    {
                        "recipe": "Heavy Encased Frame",
                        "building": "Manufacturer",
                        "target_machine_count": 6,
                        "target_clock_sum": 5.333,
                        "somersloop_count": 0,
                        "power_shard_count": 0,
                    }
                ],
                "target_power_mw": 450.0,
            }
        ],
        "train_routes": [
            {
                "route_id": "tr-hmf-dist",
                "name": "HMF Distribution",
                "train_name_hint": "HMF",
                "locked": False,
                "fleet_count": 1,
                "consist": "L-W-W-L",
                "expected_loop_min": 9.0,
                "cars": [{"slot_index": 1, "item": "Heavy Modular Frame", "target_throughput_per_min": 20.0}],
                "stops": [
                    {
                        "station_id": "st-hmf-export",
                        "station_name_hint": "HMF Export",
                        "load": ["Heavy Modular Frame"],
                        "unload": [],
                        "wait_rule": {"mode": "load_unload_once", "duration_sec": 15.0, "is_and_rule": False},
                    }
                ],
            }
        ],
    }
    jsonschema.validate(instance=sample, schema=plan_schema)


def test_openapi_schema_and_stub_routes() -> None:
    spec = app.openapi()
    spec_text = str(spec)
    assert "fuse_triggered" not in spec_text
    assert "/api/health" in spec["paths"]
    assert "/api/world/map" in spec["paths"]
    assert "/api/factories/{factory_id}/layout3d" in spec["paths"]
    assert "/api/factories/{factory_id}/flow2d" in spec["paths"]
    assert "/api/trains/{train_id}/optimize-loop" in spec["paths"]
    assert "/api/patch/preview" in spec["paths"]
    assert "/api/patch/export" in spec["paths"]
    assert "/api/power" in spec["paths"]
    assert "/api/plan/compare" in spec["paths"]

    client = TestClient(app)
    get_endpoints = [
        "/api/health",
        "/api/snapshots",
        "/api/world/map",
        "/api/settings",
        "/api/server/state",
        "/api/factories",
        "/api/factories/fac-hmf-main",
        "/api/factories/fac-hmf-main/layout3d",
        "/api/factories/fac-hmf-main/flow2d",
        "/api/trains",
        "/api/trains/train-hmf-01",
        "/api/stations",
        "/api/patch/exports",
        "/api/balance",
        "/api/balance/Desc_ModularFrameHeavy_C/locations",
        "/api/power",
        "/api/rails/diagnostics",
        "/api/macro-graph",
        "/api/history/trends",
        "/api/history/diff?from_id=1&to_id=2",
        "/api/resources",
        "/api/alerts",
        "/api/plan/compare",
    ]
    for ep in get_endpoints:
        resp = client.get(ep)
        assert resp.status_code == 200, f"{ep} failed: {resp.text}"
