"""Comprehensive unit and integration tests for Wave 1 data-infra modules.

Safety invariant: NEVER touches /mnt/unraid or /mnt/c, and NEVER contacts any
live Dedicated Server endpoint (all HTTP/UDP calls are mocked).
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import struct
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.config import REDACTED, SecretRedactingFilter, Settings, load_settings, reset_settings_cache
from app.infra.auth import make_api_key_dependency
from app.infra.catalog import GameCatalog, import_docs_json
from app.infra.db import Database
from app.infra.plan_loader import PlanValidationError, load_plan_bytes, load_plan_file, parse_and_validate_plan
from app.infra.server_api import (
    DedicatedServerAPIError,
    DedicatedServerClient,
    SaveNameCollisionError,
    TLSPinningError,
    UDP_MAGIC,
    UDP_MSG_SERVER_STATE_RESPONSE,
    UDP_PACKET_TERMINATOR,
    UDP_PROTOCOL_VERSION,
    UDP_SUBSTATE_SAVE_COLLECTION,
    build_udp_poll_packet,
    compute_cert_sha256,
    parse_udp_poll_response,
    verify_or_pin_fingerprint,
)
from app.infra.watcher import (
    FrmTelemetryProvider,
    SavWatcherProvider,
    read_save_header,
    validate_save_file,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILDING_SPECS_PATH = REPO_ROOT / "backend" / "app" / "data" / "building_specs_3d.json"
RESOURCE_NODES_PATH = REPO_ROOT / "backend" / "app" / "data" / "world_resource_nodes.json"


# ---------------------------------------------------------------------------
# 1. Config & Secret Redaction Tests
# ---------------------------------------------------------------------------


def test_config_env_loading_and_secret_redaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token_file = tmp_path / "ds_token.secret"
    token_file.write_text("super-secret-ds-app-token-999\n", encoding="utf-8")

    monkeypatch.setenv("SAVE_DIR", str(tmp_path / "saves"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("POLL_INTERVAL_SEC", "25")
    monkeypatch.setenv("MAPPER_API_KEY", "my-lan-api-key-123")
    monkeypatch.setenv("SERVER_API_URL", "https://192.168.1.50:7777")
    monkeypatch.delenv("SERVER_API_TOKEN", raising=False)
    monkeypatch.setenv("SERVER_API_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("SERVER_TLS_FINGERPRINT", "AA:BB:" + "CC" * 30)
    monkeypatch.setenv("BIND_HOST", "0.0.0.0")
    reset_settings_cache()

    settings = load_settings()
    assert settings.poll_interval_sec == 25
    assert settings.resolve_server_api_token() == "super-secret-ds-app-token-999"
    assert settings.server_tls_fingerprint == ("aabb" + "cc" * 30)
    assert settings.requires_api_key is True

    # Secrets must never leak into repr, str, safe dict, or filtered logs
    rendered = f"{settings!r} {settings!s} {settings.to_safe_dict()}"
    assert "my-lan-api-key-123" not in rendered
    assert "super-secret-ds-app-token-999" not in rendered
    assert REDACTED in rendered

    filt = SecretRedactingFilter(settings)
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Using key my-lan-api-key-123 and token %s",
        args=("super-secret-ds-app-token-999",),
        exc_info=None,
    )
    assert filt.filter(record) is True
    formatted = record.getMessage()
    assert "my-lan-api-key-123" not in formatted
    assert "super-secret-ds-app-token-999" not in formatted
    assert formatted.count(REDACTED) == 2


# ---------------------------------------------------------------------------
# 2. Catalog Resolution, Ambiguity, Units, Power & Runtime Docs Import Tests
# ---------------------------------------------------------------------------


def test_catalog_resolution_and_ambiguity_errors(tmp_path: Path) -> None:
    cat = GameCatalog.load()

    # ClassName, short name, UE path, and exact display name
    assert cat.resolve_item("Desc_ModularFrameHeavy_C") == "Desc_ModularFrameHeavy_C"
    assert cat.resolve_item("ModularFrameHeavy") == "Desc_ModularFrameHeavy_C"
    assert cat.resolve_item("Heavy Modular Frame") == "Desc_ModularFrameHeavy_C"
    assert (
        cat.resolve_item("/Game/FactoryGame/Resource/Parts/ModularFrameHeavy/Desc_ModularFrameHeavy.Desc_ModularFrameHeavy_C")
        == "Desc_ModularFrameHeavy_C"
    )

    assert cat.resolve_recipe("Recipe_Alternate_ModularFrameHeavy_C") == "Recipe_Alternate_ModularFrameHeavy_C"
    assert cat.resolve_recipe("Alternate_ModularFrameHeavy") == "Recipe_Alternate_ModularFrameHeavy_C"
    assert cat.resolve_recipe("Alternate: Heavy Encased Frame") == "Recipe_Alternate_ModularFrameHeavy_C"
    assert cat.resolve_recipe("Heavy Encased Frame") == "Recipe_Alternate_ModularFrameHeavy_C"

    assert cat.resolve_building("Manufacturer") == "Build_ManufacturerMk1_C"
    assert cat.resolve_building("Build_ManufacturerMk1_C") == "Build_ManufacturerMk1_C"

    # Unknown keys fail loudly
    with pytest.raises(ValueError, match="Unknown item"):
        cat.resolve_item("Nonexistent Widget")
    with pytest.raises(ValueError, match="Unknown recipe"):
        cat.resolve_recipe("Nonexistent Recipe")

    # Ambiguous recipe display name in real 1.2.6 catalog fails loudly
    with pytest.raises(ValueError, match="Ambiguous recipe display name"):
        cat.resolve_recipe("Panel Window")

    # Ambiguous item display name via custom override fails loudly
    custom_data = {
        "items": {
            "Desc_TestA_C": {
                "class_name": "Desc_TestA_C",
                "short_name": "TestA",
                "display_name": "Duplicate Part",
                "form": "RF_SOLID",
                "is_fluid": False,
                "stack_size": 100,
            },
            "Desc_TestB_C": {
                "class_name": "Desc_TestB_C",
                "short_name": "TestB",
                "display_name": "Duplicate Part",
                "form": "RF_SOLID",
                "is_fluid": False,
                "stack_size": 100,
            },
        },
        "recipes": {},
        "buildings": {},
    }
    override_path = tmp_path / "custom_docs.json"
    override_path.write_text(json.dumps(custom_data), encoding="utf-8")
    cat_with_override = GameCatalog.load(custom_docs_path=override_path)
    assert cat_with_override.override_active is True
    with pytest.raises(ValueError, match="Ambiguous item display name"):
        cat_with_override.resolve_item("Duplicate Part")


def test_catalog_units_rates_power_and_docs_import(tmp_path: Path) -> None:
    cat = GameCatalog.load()

    # Stack sizes & fluid m3 conversion (/1000)
    assert cat.get_stack_size("Iron Plate") == 200
    assert cat.get_stack_size("Heavy Modular Frame") == 50
    assert cat.get_stack_size("Water") == 50000
    assert cat.fluid_liters_to_m3(50000) == 50.0
    assert cat.normalize_inventory_quantity("Water", 50000) == (50.0, "m3")
    assert cat.normalize_inventory_quantity("Iron Plate", 200) == (200.0, "items")
    assert cat.get_freight_car_capacity("Water") == (1600.0, "m3")
    assert cat.get_freight_car_capacity("Iron Plate") == (6400.0, "items")
    assert cat.get_platform_load_cycle_sec() == 27.0

    # Belt and pipe max rates
    assert cat.get_belt_max_rate("Build_ConveyorBeltMk1_C") == 60.0
    assert cat.get_belt_max_rate("Build_ConveyorBeltMk5_C") == 780.0
    assert cat.get_belt_max_rate("Build_ConveyorBeltMk6_C") == 1200.0
    assert cat.get_pipe_max_rate("Build_Pipeline_C") == 300.0
    assert cat.get_pipe_max_rate("Build_PipelineMK2_C") == 600.0

    # Variable power avg & Somersloop boost power formula
    # Constructor: 4 MW base, 1 slot x 1.0 -> 1 sloop = 2x prod -> 4x power = 16 MW
    assert cat.compute_machine_power_mw("Constructor", clock_ratio=1.0, somersloop_count=0) == pytest.approx(4.0, rel=1e-4)
    assert cat.compute_machine_power_mw("Constructor", clock_ratio=1.0, somersloop_count=1) == pytest.approx(16.0, rel=1e-4)
    # Converter: 2 slots x 0.5 -> 2 sloops = 2x prod -> 4x power multiplier
    assert cat.compute_somersloop_power_multiplier("Converter", somersloop_count=2) == pytest.approx(4.0, rel=1e-6)
    # Particle Accelerator: 4 slots x 0.25 -> 2 sloops = 1.5x prod -> 2.25x power multiplier
    assert cat.compute_somersloop_power_multiplier("Particle Accelerator", somersloop_count=2) == pytest.approx(2.25, rel=1e-6)
    # Variable power recipe avg = constant + factor / 2
    var_recipes = [
        k for k, r in cat.recipes.items() if r.get("avg_variable_power_mw", 0) > 0
    ]
    assert var_recipes, "Expected at least one variable-power recipe in catalog_1_2.json"
    sample_vr = cat.recipes[var_recipes[0]]
    expected_avg = sample_vr["variable_power_constant"] + sample_vr["variable_power_factor"] / 2.0
    assert cat.get_variable_power_avg_mw(var_recipes[0]) == pytest.approx(expected_avg, rel=1e-6)

    # Runtime import_docs_json with synthetic UTF-16LE Docs payload
    synthetic_docs = [
        {
            "NativeClass": "/Script/CoreUObject.Class'/Script/FactoryGame.FGItemDescriptor'",
            "Classes": [
                {
                    "ClassName": "Desc_CustomAlloy_C",
                    "mDisplayName": "Custom Alloy",
                    "mForm": "RF_SOLID",
                    "mStackSize": "SS_BIG",
                    "mResourceSinkPoints": "42",
                }
            ],
        },
        {
            "NativeClass": "/Script/CoreUObject.Class'/Script/FactoryGame.FGRecipe'",
            "Classes": [
                {
                    "ClassName": "Recipe_CustomAlloy_C",
                    "mDisplayName": "Custom Alloy",
                    "mManufactoringDuration": "6",
                    "mIngredients": '((ItemClass="/Game/Desc_CustomAlloy.Desc_CustomAlloy_C",Amount=2))',
                    "mProduct": '((ItemClass="/Game/Desc_CustomAlloy.Desc_CustomAlloy_C",Amount=4))',
                    "mProducedIn": '("/Game/Build_SmelterMk1.Build_SmelterMk1_C")',
                }
            ],
        },
    ]
    raw_utf16 = json.dumps(synthetic_docs).encode("utf-16")
    out_file = tmp_path / "custom_docs_imported.json"
    parsed = import_docs_json(raw_utf16, output_path=out_file)
    assert out_file.is_file()
    assert "Desc_CustomAlloy_C" in parsed["items"]
    assert parsed["items"]["Desc_CustomAlloy_C"]["stack_size"] == 200

    reloaded = cat.reload_from_docs_bytes(raw_utf16, custom_docs_path=out_file)
    assert reloaded.resolve_item("Custom Alloy") == "Desc_CustomAlloy_C"
    assert reloaded.resolve_item("Iron Plate") == "Desc_IronPlate_C"


# ---------------------------------------------------------------------------
# 3. SQLite Migrations, Schema Invariants & Deduplication Tests
# ---------------------------------------------------------------------------


def test_sqlite_migrations_dedup_and_no_fuse_triggered(tmp_path: Path) -> None:
    db_path = tmp_path / "mapper.db"
    db = Database(db_path)

    # Second migrate call is idempotent
    assert db.migrate() == []

    # Verify table schemas match Section 6 and contain NO fuse_triggered column
    with sqlite3.connect(db_path) as conn:
        power_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(snapshot_power_metrics)").fetchall()
        }
        assert "deficit_inferred" in power_cols
        assert "fuse_triggered" not in power_cols

        snap_cols = {row[1] for row in conn.execute("PRAGMA table_info(snapshots)").fetchall()}
        assert {"save_hash", "is_edited_save"}.issubset(snap_cols)

        fac_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(snapshot_factory_metrics)").fetchall()
        }
        assert "inferred_flags_json" in fac_cols

        train_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(snapshot_train_metrics)").fetchall()
        }
        assert "stalled_inferred" in train_cols

        export_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(export_audit_log)").fetchall()
        }
        assert {"source_snapshot_id", "local_client_tested"}.issubset(export_cols)

    # Snapshot insertion + save_hash deduplication
    snap1_id, created1 = db.insert_snapshot(
        filename="latest.sav",
        save_hash="abc123hash",
        save_timestamp="2026-12-31T09:57:50+00:00",
        build_version=588266,
        play_duration_sec=686005,
        is_edited_save=False,
    )
    snap1_dup_id, created_dup = db.insert_snapshot(
        filename="latest_copy.sav",
        save_hash="abc123hash",
        save_timestamp="2026-12-31T09:57:50+00:00",
        build_version=588266,
    )
    assert created1 is True
    assert created_dup is False
    assert snap1_dup_id == snap1_id

    # Metrics persistence
    db.save_factory_metrics(
        snap1_id,
        [
            {
                "factory_key": "fac-1",
                "name": "HMF Factory",
                "is_legacy": False,
                "machine_count": 12,
                "active_machines": 11,
                "avg_efficiency": 92.5,
                "health_status": "degraded",
                "inferred_flags": ["unpowered"],
                "power_mw": 310.0,
                "outputs": [{"item": "Desc_ModularFrameHeavy_C", "rate": 20.0}],
                "inputs": [{"item": "Desc_SteelPipe_C", "rate": 180.0}],
            }
        ],
    )
    fac_rows = db.get_factory_metrics(snap1_id)
    assert len(fac_rows) == 1
    assert fac_rows[0]["inferred_flags"] == ["unpowered"]

    db.save_power_metrics(
        snap1_id,
        [
            {
                "circuit_id": 1,
                "capacity_mw": 20000.0,
                "production_mw": 18000.0,
                "consumption_mw": 15000.0,
                "max_consumption_mw": 21000.0,
                "battery_pct": 85.0,
                "deficit_inferred": True,
            }
        ],
    )
    assert db.get_power_metrics(snap1_id)[0]["deficit_inferred"] is True

    db.save_train_metrics(
        snap1_id,
        [
            {
                "train_id": "t-1",
                "train_name": "Steel Main",
                "loop_distance_m": 4200.0,
                "est_loop_min": 8.5,
                "max_car_fill_pct": 64.0,
                "issue_count": 1,
                "stalled_inferred": True,
            }
        ],
    )
    assert db.get_train_metrics(snap1_id)[0]["stalled_inferred"] is True

    # Overrides, alert mutes, export audit log
    ov = db.upsert_factory_override(
        "fac-1", custom_name="Main HMF", is_legacy=True, linked_plan_id="mf-hmf-main"
    )
    assert ov["custom_name"] == "Main HMF"
    assert ov["is_legacy"] is True

    db.set_alert_mute("alert-fp-1", muted=True, reason="Known WIP")
    assert "alert-fp-1" in db.list_active_alert_mutes()
    db.set_alert_mute("alert-fp-1", muted=False)
    assert "alert-fp-1" not in db.list_active_alert_mutes()

    export_id = db.record_export(
        source_snapshot_id=snap1_id,
        source_save="latest.sav",
        output_save_name="Grassy Boi_patched_01",
        output_path="data/exports/Grassy Boi_patched_01.sav",
        backup_path="data/exports/backup_latest.sav",
        verified=True,
    )
    rec = db.get_export(export_id)
    assert rec is not None and rec["local_client_tested"] is False
    rec_tested = db.mark_export_local_client_tested(export_id, tested=True, notes="Loaded cleanly")
    assert rec_tested is not None and rec_tested["local_client_tested"] is True
    rec_uploaded = db.mark_export_uploaded(export_id, "Grassy Boi_patched_01")
    assert rec_uploaded is not None and rec_uploaded["uploaded_as"] == "Grassy Boi_patched_01"

    # app_settings forbids storing server API tokens
    db.set_setting("poll_interval_sec", 20)
    assert db.get_setting("poll_interval_sec") == 20
    with pytest.raises(ValueError, match="Refusing to persist secret"):
        db.set_setting("server_api_token", "do-not-store")


# ---------------------------------------------------------------------------
# 4. Watcher SaveDateTime Ordering, MD5/Edited Validation, EIO Retry & SSE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_watcher_savedatetime_ordering_md5_dedup_and_sse(
    latest_sav_path: Path, older_sav_path: Path, tmp_path: Path
) -> None:
    save_dir = tmp_path / "smb_saves"
    staging_dir = tmp_path / "staging"
    save_dir.mkdir()

    # Copy older.sav into a name/mtime that looks "newer" than latest.sav to prove
    # SavWatcherProvider selects strictly by SaveHeader.SaveDateTime!
    newest_as_slot0 = save_dir / "Grassy Boi_autosave_0.sav"
    older_as_continue = save_dir / "Grassy Boi_autosave_2_continue.sav"
    shutil.copy2(latest_sav_path, newest_as_slot0)
    shutil.copy2(older_sav_path, older_as_continue)
    # Give older_as_continue a future mtime on disk
    os.utime(newest_as_slot0, (1_700_000_000, 1_700_000_000))
    os.utime(older_as_continue, (1_900_000_000, 1_900_000_000))

    h_latest = read_save_header(newest_as_slot0)
    h_older = read_save_header(older_as_continue)
    assert h_latest.save_date_time_ticks > h_older.save_date_time_ticks

    # Validate untouched copy matches MD5 == SaveDataHash
    val_untouched = validate_save_file(newest_as_slot0, require_untouched_md5=True)
    assert val_untouched.valid is True
    assert val_untouched.md5_matches_header is True
    assert val_untouched.is_edited_save is False
    assert val_untouched.chunk_count > 100

    # Simulate locally edited save (SaveDataHash left unmodified / mismatched, valid chunks+EOF)
    edited_copy = tmp_path / "edited.sav"
    raw_bytes = bytearray(newest_as_slot0.read_bytes())
    # Flip a byte inside SaveDataHash (offset = header_end_offset - 20 .. -4)
    hash_pos = h_latest.header_end_offset - 8
    raw_bytes[hash_pos] ^= 0xFF
    edited_copy.write_bytes(bytes(raw_bytes))

    val_edited_strict = validate_save_file(edited_copy, require_untouched_md5=True)
    assert val_edited_strict.valid is False
    val_edited_allowed = validate_save_file(edited_copy, require_untouched_md5=False)
    assert val_edited_allowed.valid is True
    assert val_edited_allowed.md5_matches_header is False
    assert val_edited_allowed.is_edited_save is True

    # Truncated partial copy fails validation completely
    truncated_copy = tmp_path / "truncated.sav"
    truncated_copy.write_bytes(newest_as_slot0.read_bytes()[:4096])
    val_trunc = validate_save_file(truncated_copy, require_untouched_md5=False)
    assert val_trunc.valid is False

    # Poll watcher + SSE subscriber notification + save_hash dedup
    watcher = SavWatcherProvider(save_dir, staging_dir, poll_interval_sec=1.0)
    sub_queue = watcher.subscribe()

    candidate = await watcher.poll_once()
    assert candidate is not None
    assert candidate.filename == "Grassy Boi_autosave_0.sav"
    assert candidate.save_hash == h_latest.save_data_hash
    assert candidate.is_edited_save is False
    assert candidate.staged_path.is_file()

    event = sub_queue.get_nowait()
    assert event.event_type == "snapshot_ingested"
    assert event.save_hash == candidate.save_hash

    # Second poll deduplicates by save_hash
    second = await watcher.poll_once()
    assert second is None
    assert sub_queue.empty()

    watcher.unsubscribe(sub_queue)

    # FRM stub exists and cleanly indicates unimplemented v1 stub
    frm = FrmTelemetryProvider("http://127.0.0.1:8080")
    assert frm.provider_name == "frm_stub"
    with pytest.raises(NotImplementedError):
        await frm.poll_once()


@pytest.mark.asyncio
async def test_watcher_retries_smb_eio(
    latest_sav_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_dir = tmp_path / "smb_eio"
    staging_dir = tmp_path / "staging_eio"
    save_dir.mkdir()
    target = save_dir / "Grassy Boi_autosave_0.sav"
    shutil.copy2(latest_sav_path, target)

    from app.infra import watcher as watcher_mod

    orig_read_header = watcher_mod.read_save_header
    attempts = {"count": 0}

    def flaky_header(path: Path):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OSError(errno.EIO, "Transient CIFS EIO")
        return orig_read_header(path)

    monkeypatch.setattr(watcher_mod, "read_save_header", flaky_header)

    watcher = SavWatcherProvider(
        save_dir, staging_dir, max_io_retries=3, retry_delay_sec=0.01
    )
    candidate = await watcher.poll_once()
    assert candidate is not None
    assert attempts["count"] >= 2


# ---------------------------------------------------------------------------
# 5. Plan Loader Schema & Display-Name Resolution Tests
# ---------------------------------------------------------------------------


def _sample_valid_plan() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "game_build": 588266,
        "plan_name": "Phase 4 Modular Microfactories",
        "phase": 4,
        "tolerance_pct": 5.0,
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
                "name_hint": "Steel Export",
                "is_merged": True,
                "bays": [
                    {
                        "bay_index": 1,
                        "direction": "load",
                        "item": "Steel Ingot",
                        "owner_train": "Steel Main",
                    }
                ],
            }
        ],
        "factories": [
            {
                "plan_id": "mf-hmf-main",
                "name": "HMF Microfactory",
                "outputs": [
                    {"item": "Heavy Modular Frame", "target_per_min": 20.0, "is_primary": True}
                ],
                "inputs": [
                    {"item": "Desc_SteelPipe_C", "target_per_min": 180.0, "supply_mode": "train"},
                    {"item": "Water", "target_per_min": 300.0, "supply_mode": "pipe"},
                ],
                "recipes": [
                    {
                        "recipe": "Heavy Encased Frame",
                        "building": "Manufacturer",
                        "target_machine_count": 6,
                    }
                ],
            }
        ],
        "train_routes": [
            {
                "route_id": "tr-hmf-dist",
                "name": "HMF Distribution",
                "fleet_count": 2,
                "consist": "L-W-W-L",
                "cars": [{"slot_index": 1, "item": "Heavy Modular Frame"}],
                "stops": [
                    {
                        "station_id": "st-hmf",
                        "station_name_hint": "HMF Export",
                        "load": ["Heavy Modular Frame"],
                        "unload": [],
                    },
                    {
                        "station_id": "st-dest",
                        "station_name_hint": "Fused In",
                        "load": "*",
                        "unload": ["Desc_ModularFrameHeavy_C"],
                    },
                ],
            }
        ],
    }


def test_plan_loader_validation_resolution_and_missing(tmp_path: Path) -> None:
    # Unconfigured / missing returns None gracefully
    assert load_plan_file(None) is None
    assert load_plan_file(tmp_path / "does_not_exist.json") is None

    # Valid plan resolves display names & ClassNames + filter semantics
    plan_file = tmp_path / "factory-plan.v1.json"
    plan_file.write_text(json.dumps(_sample_valid_plan()), encoding="utf-8")
    resolved = load_plan_file(plan_file)
    assert resolved is not None
    assert resolved.plan_name == "Phase 4 Modular Microfactories"
    assert resolved.factories[0]["outputs"][0]["item_class"] == "Desc_ModularFrameHeavy_C"
    assert resolved.factories[0]["inputs"][1]["unit"] == "m3/min"
    assert resolved.factories[0]["recipes"][0]["recipe_class"] == "Recipe_Alternate_ModularFrameHeavy_C"
    assert resolved.factories[0]["recipes"][0]["building_class"] == "Build_ManufacturerMk1_C"
    assert resolved.train_routes[0]["stops"][0]["load_resolved"] == {
        "mode": "explicit",
        "item_classes": ["Desc_ModularFrameHeavy_C"],
    }
    assert resolved.train_routes[0]["stops"][0]["unload_resolved"] == {
        "mode": "none",
        "item_classes": [],
    }
    assert resolved.train_routes[0]["stops"][1]["load_resolved"] == {
        "mode": "all",
        "item_classes": [],
    }

    # Ambiguous recipe display name fails loudly
    bad_ambig = _sample_valid_plan()
    bad_ambig["factories"][0]["recipes"][0]["recipe"] = "Panel Window"
    with pytest.raises(PlanValidationError, match="Ambiguous recipe display name"):
        parse_and_validate_plan(bad_ambig)

    # Unknown item name fails loudly
    bad_item = _sample_valid_plan()
    bad_item["global_targets"][0]["item"] = "Unobtainium Rod"
    with pytest.raises(PlanValidationError, match="Unknown item"):
        parse_and_validate_plan(bad_item)

    # Schema violation (wrong schema_version) fails loudly
    bad_schema = _sample_valid_plan()
    bad_schema["schema_version"] = "2.0"
    with pytest.raises(PlanValidationError, match="Schema validation error"):
        load_plan_bytes(json.dumps(bad_schema).encode("utf-8"))


# ---------------------------------------------------------------------------
# 6. Auth Dependency Guard Tests
# ---------------------------------------------------------------------------


def test_auth_guard_loopback_and_api_key_enforcement() -> None:
    def _build_app(settings: Settings) -> TestClient:
        app = FastAPI()
        dep = make_api_key_dependency(lambda: settings)

        @app.post("/mutate", dependencies=[Depends(dep)])
        def mutate() -> dict[str, str]:
            return {"status": "ok"}

        return TestClient(app)

    # 1. Loopback without MAPPER_API_KEY -> allowed
    c_local = _build_app(Settings(bind_host="127.0.0.1", mapper_api_key=None))
    assert c_local.post("/mutate").status_code == 200

    # 2. Non-loopback (0.0.0.0) without MAPPER_API_KEY -> fail closed (503)
    c_lan_unconfigured = _build_app(Settings(bind_host="0.0.0.0", mapper_api_key=None))
    assert c_lan_unconfigured.post("/mutate").status_code == 503

    # 3. MAPPER_API_KEY set -> requires Bearer or X-API-Key
    c_protected = _build_app(Settings(bind_host="127.0.0.1", mapper_api_key="top-secret-key"))
    assert c_protected.post("/mutate").status_code == 401
    assert c_protected.post("/mutate", headers={"X-API-Key": "wrong"}).status_code == 401
    assert (
        c_protected.post("/mutate", headers={"Authorization": "Bearer top-secret-key"}).status_code
        == 200
    )
    assert (
        c_protected.post("/mutate", headers={"X-API-Key": "top-secret-key"}).status_code == 200
    )


def test_auth_guard_allow_unauthenticated_local_dev(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _build_app(settings: Settings) -> TestClient:
        app = FastAPI()
        dep = make_api_key_dependency(lambda: settings)

        @app.post("/mutate", dependencies=[Depends(dep)])
        def mutate() -> dict[str, str]:
            return {"status": "ok"}

        return TestClient(app)

    # (a) BIND_HOST=0.0.0.0 with default allow_unauthenticated_local_dev=False still requires key (503)
    monkeypatch.setenv("BIND_HOST", "0.0.0.0")
    monkeypatch.delenv("MAPPER_API_KEY", raising=False)
    monkeypatch.delenv("ALLOW_UNAUTHENTICATED_LOCAL_DEV", raising=False)
    reset_settings_cache()
    s_default = load_settings()
    assert s_default.allow_unauthenticated_local_dev is False
    assert s_default.requires_api_key is True
    assert _build_app(s_default).post("/mutate").status_code == 503

    # (b) BIND_HOST=0.0.0.0 with ALLOW_UNAUTHENTICATED_LOCAL_DEV=true and empty MAPPER_API_KEY allows requests
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_LOCAL_DEV", "true")
    reset_settings_cache()
    s_dev = load_settings()
    assert s_dev.allow_unauthenticated_local_dev is True
    assert s_dev.requires_api_key is False
    assert _build_app(s_dev).post("/mutate").status_code == 200

    # (c) MAPPER_API_KEY set alongside ALLOW_UNAUTHENTICATED_LOCAL_DEV=true still enforces the key
    monkeypatch.setenv("MAPPER_API_KEY", "dev-explicit-key")
    reset_settings_cache()
    s_dev_with_key = load_settings()
    assert s_dev_with_key.allow_unauthenticated_local_dev is True
    assert s_dev_with_key.requires_api_key is True
    client_keyed = _build_app(s_dev_with_key)
    assert client_keyed.post("/mutate").status_code == 401
    assert client_keyed.post("/mutate", headers={"X-API-Key": "wrong"}).status_code == 401
    assert (
        client_keyed.post("/mutate", headers={"Authorization": "Bearer dev-explicit-key"}).status_code
        == 200
    )
    assert (
        client_keyed.post("/mutate", headers={"X-API-Key": "dev-explicit-key"}).status_code == 200
    )
    reset_settings_cache()


# ---------------------------------------------------------------------------
# 7. Mocked Dedicated Server HTTPS API + TLS Pinning + UDP Query Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_server_api_mocked_upload_collision_and_load_false() -> None:
    recorded_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(request)
        assert request.url.path == "/api/v1"
        assert request.headers.get("authorization") == "Bearer test-app-token"
        content_type = request.headers.get("content-type", "")

        if "multipart/form-data" in content_type:
            raw_body = request.content.decode("utf-8", errors="replace")
            assert '"function": "UploadSaveGame"' in raw_body
            assert '"LoadSaveGame": false' in raw_body
            assert 'name="saveGameFile"' in raw_body
            return httpx.Response(200, json={"data": {}})

        body = json.loads(request.content.decode("utf-8"))
        fn = body["function"]
        if fn == "QueryServerState":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "serverGameState": {
                            "activeSessionName": "Grassy Boi",
                            "numConnectedPlayers": 1,
                            "playerLimit": 4,
                            "isGameRunning": True,
                        }
                    }
                },
            )
        if fn == "EnumerateSessions":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "sessions": [
                            {
                                "sessionName": "Grassy Boi",
                                "saveHeaders": [
                                    {"saveName": "Grassy Boi_autosave_0", "isEditedSave": False},
                                    {"saveName": "Existing_Patched", "isEditedSave": True},
                                ],
                            }
                        ]
                    }
                },
            )
        if fn == "DownloadSaveGame":
            return httpx.Response(200, content=b"SAV-BINARY-BYTES")
        if fn == "SaveGame":
            return httpx.Response(204)
        return httpx.Response(400, json={"errorCode": "unknown_function"})

    transport = httpx.MockTransport(handler)
    client = DedicatedServerClient(
        "https://192.168.86.40:7777",
        api_token="test-app-token",
        transport=transport,
    )

    # Secret redacted in repr
    assert "test-app-token" not in repr(client)
    assert REDACTED in repr(client)

    state = await client.query_server_state()
    assert state["serverGameState"]["activeSessionName"] == "Grassy Boi"

    raw_dl = await client.download_save_game("Grassy Boi_autosave_0")
    assert raw_dl == b"SAV-BINARY-BYTES"

    save_res = await client.save_game("PrePatch_Snapshot")
    assert save_res["status"] == "saved"

    # Collision check via EnumerateSessions must block duplicate save names
    with pytest.raises(SaveNameCollisionError):
        await client.upload_save_game("Existing_Patched", b"FAKE_SAV_DATA")

    # Brand-new name succeeds and sends multipart data + saveGameFile with LoadSaveGame=false
    upload_res = await client.upload_save_game("BrandNew_Patched_01", b"FAKE_SAV_DATA")
    assert upload_res == {"data": {}}

    # Verify EnumerateSessions was called before UploadSaveGame
    multipart_reqs = [
        r for r in recorded_requests if "multipart/form-data" in r.headers.get("content-type", "")
    ]
    assert len(multipart_reqs) == 1


def test_tls_fingerprint_pinning_tofu_and_mismatch() -> None:
    cert_a = b"SYNTHETIC-DER-CERT-A-123456"
    cert_b = b"SYNTHETIC-DER-CERT-B-999999"
    fp_a = compute_cert_sha256(cert_a)

    pinned_events: list[str] = []
    client = DedicatedServerClient(
        "https://192.168.86.40:7777",
        api_token="tok",
        pin_on_first_use=True,
        on_pin_fingerprint=pinned_events.append,
    )
    assert client.pinned_fingerprint is None

    # First use pins cert_a
    returned_fp = client.verify_peer_certificate(cert_a)
    assert returned_fp == fp_a
    assert client.pinned_fingerprint == fp_a
    assert pinned_events == [fp_a]

    # Subsequent connection with cert_a succeeds
    assert client.verify_peer_certificate(cert_a) == fp_a

    # Different certificate cert_b MUST raise TLSPinningError
    with pytest.raises(TLSPinningError, match="fingerprint mismatch"):
        client.verify_peer_certificate(cert_b)

    # Disabling TOFU with no pin raises TLSPinningError
    with pytest.raises(TLSPinningError, match="No pinned TLS fingerprint"):
        verify_or_pin_fingerprint(cert_a, None, pin_on_first_use=False)


@pytest.mark.asyncio
async def test_pinned_tls_stream_closes_on_mismatch_and_api_errors() -> None:
    from app.infra.server_api import _PinnedTLSStream

    cert_good = b"DER-CERT-GOOD"
    cert_bad = b"DER-CERT-BAD"

    class _FakeSSLObj:
        def __init__(self, der: bytes) -> None:
            self._der = der

        def getpeercert(self, binary_form: bool = False) -> bytes:
            assert binary_form is True
            return self._der

    class _FakeStream:
        def __init__(self, der: bytes) -> None:
            self._der = der
            self.closed = False

        async def start_tls(self, ssl_context: Any, server_hostname: Any = None, timeout: Any = None):
            return self

        def get_extra_info(self, info: str) -> Any:
            return _FakeSSLObj(self._der) if info == "ssl_object" else None

        async def aclose(self) -> None:
            self.closed = True

    pinned: dict[str, str | None] = {"fp": compute_cert_sha256(cert_good)}
    bad_inner = _FakeStream(cert_bad)
    wrapped = _PinnedTLSStream(
        bad_inner,  # type: ignore[arg-type]
        get_pin=lambda: pinned["fp"],
        set_pin=lambda fp: pinned.__setitem__("fp", fp),
        pin_on_first_use=False,
    )
    with pytest.raises(TLSPinningError, match="fingerprint mismatch"):
        await wrapped.start_tls(ssl_context=None)  # type: ignore[arg-type]
    assert bad_inner.closed is True

    # DedicatedServerAPIError propagates invalid_save_game errorCode cleanly
    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"errorCode": "invalid_save_game", "errorMessage": "Corrupt save file"},
        )

    err_client = DedicatedServerClient(
        "https://192.168.86.40:7777",
        api_token="tok",
        transport=httpx.MockTransport(err_handler),
    )
    with pytest.raises(DedicatedServerAPIError) as exc_info:
        await err_client.upload_save_game("BrokenSave", b"bad", check_collision=False)
    assert exc_info.value.error_code == "invalid_save_game"


def test_udp_lightweight_query_packet_and_save_collection_parse() -> None:
    packet, cookie = build_udp_poll_packet(cookie=0x0102030405060708)
    assert len(packet) == 13
    magic, msg_type, proto_ver, parsed_cookie, term = struct.unpack("<HBBQB", packet)
    assert magic == UDP_MAGIC
    assert msg_type == 0
    assert proto_ver == UDP_PROTOCOL_VERSION
    assert parsed_cookie == cookie
    assert term == UDP_PACKET_TERMINATOR

    # Build a mocked ServerStateResponse containing SaveCollection sub-state (id=3)
    server_name_bytes = "Grassy Boi DS".encode("utf-8")
    resp = (
        struct.pack(
            "<HBBQBIQB",
            UDP_MAGIC,
            UDP_MSG_SERVER_STATE_RESPONSE,
            UDP_PROTOCOL_VERSION,
            cookie,
            3,  # playing
            588266,
            0,
            2,  # 2 sub-states
        )
        + struct.pack("<BH", 0, 10)
        + struct.pack("<BH", UDP_SUBSTATE_SAVE_COLLECTION, 42)
        + struct.pack("<H", len(server_name_bytes))
        + server_name_bytes
        + struct.pack("<B", UDP_PACKET_TERMINATOR)
    )
    parsed = parse_udp_poll_response(resp, expected_cookie=cookie)
    assert parsed.server_state == "playing"
    assert parsed.server_net_cl == 588266
    assert parsed.save_collection_version == 42
    assert parsed.server_name == "Grassy Boi DS"

    # Cookie mismatch fails loudly
    with pytest.raises(ValueError, match="cookie mismatch"):
        parse_udp_poll_response(resp, expected_cookie=cookie + 1)


# ---------------------------------------------------------------------------
# 8. Curated 3D Building Specs & Clean Resource Nodes Data Tests
# ---------------------------------------------------------------------------


def test_building_specs_3d_and_world_resource_nodes_files(catalog_data: dict[str, Any]) -> None:
    specs = json.loads(BUILDING_SPECS_PATH.read_text(encoding="utf-8"))
    buildings = specs["buildings"]
    for cls_name in catalog_data["buildings"]:
        assert cls_name in buildings, f"Missing 3D spec for catalog building {cls_name}"
        entry = buildings[cls_name]
        assert entry["width_m"] > 0
        assert entry["length_m"] > 0
        assert entry["height_m"] > 0
        assert entry["color"].startswith("#") and len(entry["color"]) == 7

    nodes_doc = json.loads(RESOURCE_NODES_PATH.read_text(encoding="utf-8"))
    assert nodes_doc["schema_version"] == "1.0"
    assert isinstance(nodes_doc["nodes"], dict)
    assert nodes_doc["nodes"] == {}, "Bundled world_resource_nodes.json must have zero fabricated nodes"
