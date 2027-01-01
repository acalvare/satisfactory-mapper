"""Tests for Automatic Fix Verification, Topology Edit Detection, and History Sparklines.

Covers:
1. SQLite migration 4 on both fresh DB and upgrading from a migration 3 DB.
2. Repository bulk and per-factory history methods.
3. Simulated multi-snapshot fix sequence (FLUID_MANIFOLD_SLOSHING +
   GENERATOR_ISOLATED_BURNING_FUEL -> looped pipe + dismantled/wired generators)
   verified via GET /api/history/recent-fixes, GET /api/factories/{id}/history,
   and GET /api/balance.
4. Multi-window rolling deltas (vs prev save, vs ~30m ago, vs last edit) and
   balance sparkline delta fallback when prev == latest.
5. Startup/selection backfill of migration 4 tables for pre-existing snapshots.
6. Real multi-save integration test against data/test-saves/older.sav and latest.sav.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.analysis.balance import BalanceAnalysisResult, enrich_balance_with_history
from app.analysis.diff import compute_factory_history, compute_recent_fixes
from app.config import Settings, reset_settings_cache
from app.infra.db import MIGRATIONS, Database
from app.main import app
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    BalanceSheetResponse,
    FactoryHistoryResponse,
    ItemBalanceRow,
    RecentFixesResponse,
)


def _make_topo_hash(
    *,
    machine_count: int,
    recipes: list[tuple[str, int]],
    pipe_count: int,
    generator_count: int,
    circuits: list[int],
) -> str:
    payload = {
        "machine_count": machine_count,
        "recipes": sorted(recipes),
        "pipe_count": pipe_count,
        "generator_count": generator_count,
        "circuits": sorted(circuits),
    }
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 1. SQLite Migration 4: Fresh DB & Upgrade from Migration 3
# ---------------------------------------------------------------------------


def test_migration_4_fresh_database(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.db"
    db = Database(db_path)

    with db.connect() as conn:
        versions = [
            int(r["version"])
            for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
        ]
        tables = {
            str(r["name"])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }

    assert versions == [1, 2, 3, 4]
    assert "snapshot_alerts" in tables
    assert "snapshot_factory_topology" in tables
    # Idempotent re-run
    assert db.migrate() == []


def test_migration_4_upgrade_from_v3(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v3.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        """
    )
    for version, sql in MIGRATIONS:
        if version <= 3:
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, "2026-01-01T00:00:00+00:00"),
            )
    # Seed a pre-existing v3 snapshot row to verify preservation across migration
    conn.execute(
        """
        INSERT INTO snapshots (
            filename, save_hash, save_timestamp, ingested_at,
            build_version, play_duration_sec
        ) VALUES ('v3.sav', 'abc123', '2026-01-01T10:00:00+00:00',
                  '2026-01-01T10:00:01+00:00', 588266, 1000)
        """
    )
    conn.commit()
    conn.close()

    # Opening via Database() must apply migration 4 automatically
    db = Database(db_path)
    assert db.migrate() == []

    snap = db.get_snapshot_by_hash("abc123")
    assert snap is not None
    sid = int(snap["id"])

    # New tables are immediately usable with foreign key references
    db.save_snapshot_alerts(
        sid,
        [
            {
                "fingerprint": "factory:test:111",
                "code": "FLUID_MANIFOLD_SLOSHING",
                "category": "factory",
                "severity": "critical",
                "title": "Sloshing test",
                "entity_type": "factory",
                "entity_id": "fac-1",
                "related_factory_id": "fac-1",
                "metrics": {"min_hop_eff": 31.0, "pipe_network_id": 7},
            }
        ],
    )
    db.save_snapshot_factory_topology(
        sid,
        [
            {
                "factory_key": "fac-1",
                "factory_name": "Rubber Plant",
                "topology_hash": "hash_v1",
                "machine_count": 40,
                "pipe_count": 88,
                "generator_count": 12,
                "circuit_ids": [28, 12],
            }
        ],
    )

    alerts = db.get_snapshot_alerts(sid)
    assert len(alerts) == 1
    assert alerts[0]["metrics"]["min_hop_eff"] == 31.0
    assert alerts[0]["metrics"]["pipe_network_id"] == 7

    topos = db.get_topology_for_snapshots([sid])
    assert topos[sid]["fac-1"]["pipe_count"] == 88
    assert topos[sid]["fac-1"]["circuit_ids"] == [12, 28]


# ---------------------------------------------------------------------------
# 2. Simulated Multi-Snapshot Fix Verification Sequence
# ---------------------------------------------------------------------------


def _seed_simulated_fix_sequence(db: Database) -> tuple[int, int]:
    """Seed Snapshot 1 (broken sloshing + isolated gens) -> Snapshot 2 (fixed)."""
    s1, _ = db.insert_snapshot(
        filename="autosave_1.sav",
        save_hash="sim_hash_1",
        save_timestamp="2026-06-01T12:00:00+00:00",
        build_version=588266,
        play_duration_sec=36000,
        total_power_capacity_mw=35000.0,
        total_power_consumption_mw=24000.0,
        factory_count=1,
        train_count=0,
        alert_count_critical=2,
        alert_count_warning=0,
    )
    db.save_factory_metrics(
        s1,
        [
            {
                "factory_key": "fac-rubber-plastic",
                "name": "Rubber & Plastic",
                "is_legacy": False,
                "machine_count": 80,
                "active_machines": 62,
                "avg_efficiency": 64.0,
                "health_status": "degraded",
                "inferred_flags": [],
                "power_mw": 1200.0,
                "outputs": [
                    {
                        "item_class": "Desc_Rubber_C",
                        "display_name": "Rubber",
                        "rate_per_min": 240.0,
                        "max_rate_per_min": 360.0,
                        "unit": "items/min",
                    },
                    {
                        "item_class": "Desc_Plastic_C",
                        "display_name": "Plastic",
                        "rate_per_min": 200.0,
                        "max_rate_per_min": 300.0,
                        "unit": "items/min",
                    },
                ],
                "inputs": [],
            }
        ],
    )
    db.save_item_metrics(
        s1,
        [
            {
                "item_class": "Desc_Rubber_C",
                "max_prod": 360.0,
                "live_prod": 240.0,
                "max_cons": 200.0,
                "live_cons": 200.0,
                "rail_capacity": 0.0,
                "sink_rate": 0.0,
                "stored_total": 1200.0,
            },
            {
                "item_class": "Desc_Plastic_C",
                "max_prod": 300.0,
                "live_prod": 200.0,
                "max_cons": 180.0,
                "live_cons": 180.0,
                "rail_capacity": 0.0,
                "sink_rate": 0.0,
                "stored_total": 900.0,
            },
        ],
    )
    db.save_snapshot_alerts(
        s1,
        [
            {
                "fingerprint": "factory:fluid_manifold_sloshing:net14",
                "code": "FLUID_MANIFOLD_SLOSHING",
                "category": "factory",
                "severity": "critical",
                "title": "Rubber & Plastic: Heavy Oil Residue manifold sloshing (Net #14)",
                "entity_type": "factory",
                "entity_id": "fac-rubber-plastic",
                "related_factory_id": "fac-rubber-plastic",
                "metrics": {
                    "min_hop_eff": 28.0,
                    "pipe_network_id": 14,
                    "avg_efficiency": 64.0,
                    "top_output_live": 240.0,
                },
            },
            {
                "fingerprint": "power:generator_isolated_burning_fuel:rp",
                "code": "GENERATOR_ISOLATED_BURNING_FUEL",
                "category": "power",
                "severity": "critical",
                "title": "Rubber & Plastic: 5 isolated generators burning fuel off main grid",
                "entity_type": "factory",
                "entity_id": "fac-rubber-plastic",
                "related_factory_id": "fac-rubber-plastic",
                "metrics": {
                    "wasted_fuel_per_min": 100.0,
                    "wasted_capacity_mw": 1250.0,
                    "isolated_burning_gens": 5,
                },
            },
        ],
    )
    db.save_snapshot_factory_topology(
        s1,
        [
            {
                "factory_key": "fac-rubber-plastic",
                "factory_name": "Rubber & Plastic",
                "topology_hash": _make_topo_hash(
                    machine_count=80,
                    recipes=[("Recipe_ResidualRubber_C", 60), ("Build_GeneratorFuel_C", 20)],
                    pipe_count=100,
                    generator_count=20,
                    circuits=[12, 13, 28],
                ),
                "machine_count": 80,
                "pipe_count": 100,
                "generator_count": 20,
                "circuit_ids": [12, 13, 28],
            }
        ],
    )

    # Snapshot 2: User looped the pipe (+2 pipes), dismantled 4 excess generators,
    # and wired the 1 remaining isolated generator onto main circuit 28.
    s2, _ = db.insert_snapshot(
        filename="autosave_2.sav",
        save_hash="sim_hash_2",
        save_timestamp="2026-06-01T12:10:00+00:00",
        build_version=588266,
        play_duration_sec=36600,
        total_power_capacity_mw=35250.0,
        total_power_consumption_mw=24250.0,
        factory_count=1,
        train_count=0,
        alert_count_critical=0,
        alert_count_warning=0,
    )
    db.save_factory_metrics(
        s2,
        [
            {
                "factory_key": "fac-rubber-plastic",
                "name": "Rubber & Plastic",
                "is_legacy": False,
                "machine_count": 76,
                "active_machines": 76,
                "avg_efficiency": 96.5,
                "health_status": "healthy",
                "inferred_flags": [],
                "power_mw": 1450.0,
                "outputs": [
                    {
                        "item_class": "Desc_Rubber_C",
                        "display_name": "Rubber",
                        "rate_per_min": 360.0,
                        "max_rate_per_min": 360.0,
                        "unit": "items/min",
                    },
                    {
                        "item_class": "Desc_Plastic_C",
                        "display_name": "Plastic",
                        "rate_per_min": 300.0,
                        "max_rate_per_min": 300.0,
                        "unit": "items/min",
                    },
                ],
                "inputs": [],
            }
        ],
    )
    db.save_item_metrics(
        s2,
        [
            {
                "item_class": "Desc_Rubber_C",
                "max_prod": 360.0,
                "live_prod": 360.0,
                "max_cons": 200.0,
                "live_cons": 200.0,
                "rail_capacity": 0.0,
                "sink_rate": 0.0,
                "stored_total": 1800.0,
            },
            {
                "item_class": "Desc_Plastic_C",
                "max_prod": 300.0,
                "live_prod": 300.0,
                "max_cons": 180.0,
                "live_cons": 180.0,
                "rail_capacity": 0.0,
                "sink_rate": 0.0,
                "stored_total": 1500.0,
            },
        ],
    )
    # Both alerts are resolved in Snapshot 2
    db.save_snapshot_alerts(s2, [])
    db.save_snapshot_factory_topology(
        s2,
        [
            {
                "factory_key": "fac-rubber-plastic",
                "factory_name": "Rubber & Plastic",
                "topology_hash": _make_topo_hash(
                    machine_count=76,
                    recipes=[("Recipe_ResidualRubber_C", 60), ("Build_GeneratorFuel_C", 16)],
                    pipe_count=102,
                    generator_count=16,
                    circuits=[28],
                ),
                "machine_count": 76,
                "pipe_count": 102,
                "generator_count": 16,
                "circuit_ids": [28],
            }
        ],
    )
    return s1, s2


def test_simulated_multi_snapshot_endpoints(tmp_path: Path) -> None:
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=tmp_path / "sim_data",
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=None,
    )
    runtime = AppRuntime(settings=settings)
    s1, s2 = _seed_simulated_fix_sequence(runtime.db)
    runtime.active_snapshot_id = s2
    runtime.active_snapshot_meta = runtime.db.get_snapshot(s2)

    # Stub balance cache for GET /api/balance without requiring a parsed SaveWorld
    base_balance = BalanceSheetResponse(
        snapshot_id=s2,
        save_hash="sim_hash_2",
        hide_legacy=True,
        plan_only=False,
        items=[
            ItemBalanceRow(
                item_class="Desc_Rubber_C",
                display_name="Rubber",
                form="RF_SOLID",
                max_prod=360.0,
                live_prod=360.0,
                max_cons=200.0,
                live_cons=200.0,
                net_max=160.0,
                net_live=160.0,
                status="surplus",
            ),
            ItemBalanceRow(
                item_class="Desc_Plastic_C",
                display_name="Plastic",
                form="RF_SOLID",
                max_prod=300.0,
                live_prod=300.0,
                max_cons=180.0,
                live_cons=180.0,
                net_max=120.0,
                net_live=120.0,
                status="surplus",
            ),
        ],
    )
    runtime._balance_cache[True] = BalanceAnalysisResult(response=base_balance)
    runtime.get_balance = lambda *, hide_legacy=False: BalanceAnalysisResult(response=base_balance)  # type: ignore[method-assign]

    set_runtime(runtime)
    client = TestClient(app)
    try:
        # 1. GET /api/history/recent-fixes
        r_fixes = client.get("/api/history/recent-fixes?window_snapshots=12&limit=25")
        assert r_fixes.status_code == 200, r_fixes.text
        fixes_resp = RecentFixesResponse.model_validate(r_fixes.json())
        assert fixes_resp.current_snapshot_id == s2
        assert fixes_resp.compared_snapshots == 2

        by_code = {f.code: f for f in fixes_resp.resolved_fixes}
        assert "FLUID_MANIFOLD_SLOSHING" in by_code
        assert "GENERATOR_ISOLATED_BURNING_FUEL" in by_code

        slosh = by_code["FLUID_MANIFOLD_SLOSHING"]
        assert slosh.related_factory_id == "fac-rubber-plastic"
        assert slosh.factory_name == "Rubber & Plastic"
        assert slosh.last_seen_snapshot_id == s1
        assert slosh.resolved_at_snapshot_id == s2
        assert slosh.play_duration_delta_sec == 600
        slosh_labels = {m.label: m for m in slosh.metrics}
        assert "Avg Efficiency" in slosh_labels
        assert slosh_labels["Avg Efficiency"].before_value == "64.0%"
        assert slosh_labels["Avg Efficiency"].after_value == "96.5%"
        assert slosh_labels["Avg Efficiency"].improved is True
        assert "Tail Hop Eff" in slosh_labels
        assert slosh_labels["Tail Hop Eff"].before_value == "28%"

        iso = by_code["GENERATOR_ISOLATED_BURNING_FUEL"]
        iso_labels = {m.label: m for m in iso.metrics}
        assert "Wasted Fuel" in iso_labels
        assert iso_labels["Wasted Fuel"].before_value == "100.0"
        assert iso_labels["Wasted Fuel"].after_value == "0.0"
        assert "Isolated Gens" in iso_labels
        assert iso_labels["Isolated Gens"].before_value == "5"
        assert "Grid Capacity" in iso_labels
        assert "+250 MW" in iso_labels["Grid Capacity"].delta_text

        # Topology edit detection
        assert len(fixes_resp.recent_edits) == 1
        edit = fixes_resp.recent_edits[0]
        assert edit.factory_id == "fac-rubber-plastic"
        assert edit.before_snapshot_id == s1
        assert edit.after_snapshot_id == s2
        assert edit.pipe_delta == 2
        assert edit.generator_delta == -4
        assert edit.machine_delta == -4
        assert edit.circuits_changed is True
        assert "+2 pipes" in edit.change_summary
        assert "-4 generators" in edit.change_summary
        assert "power circuit changed" in edit.change_summary
        assert any(m.label == "Avg Efficiency" and m.improved for m in edit.impact_metrics)

        # 2. GET /api/factories/{id}/history
        r_hist = client.get("/api/factories/fac-rubber-plastic/history?limit=24")
        assert r_hist.status_code == 200, r_hist.text
        hist = FactoryHistoryResponse.model_validate(r_hist.json())
        assert hist.factory_id == "fac-rubber-plastic"
        assert hist.factory_name == "Rubber & Plastic"
        assert hist.snapshot_count == 2
        assert len(hist.points) == 2
        assert hist.points[0].snapshot_id == s1
        assert hist.points[0].edit_detected is False
        assert hist.points[1].snapshot_id == s2
        assert hist.points[1].edit_detected is True
        assert hist.points[1].edit_summary is not None
        assert "+2 pipes" in hist.points[1].edit_summary
        assert "-4 generators" in hist.points[1].edit_summary

        deltas_by_label = {d.window_label: d for d in hist.rolling_deltas}
        assert "vs prev save" in deltas_by_label
        assert "vs last edit" in deltas_by_label
        d_edit = deltas_by_label["vs last edit"]
        assert d_edit.baseline_snapshot_id == s1
        assert d_edit.efficiency_before == 64.0
        assert d_edit.efficiency_after == 96.5
        assert d_edit.efficiency_delta == 32.5
        assert d_edit.power_delta_mw == 250.0
        assert any(od.label == "Rubber" and od.delta_text == "+120.0/m" for od in d_edit.output_deltas)

        assert hist.last_edit_event is not None
        assert hist.last_edit_event.pipe_delta == 2
        assert len(hist.recent_fixes) == 2

        # 3. GET /api/balance sparklines
        r_bal = client.get("/api/balance?hide_legacy=true")
        assert r_bal.status_code == 200, r_bal.text
        bal = BalanceSheetResponse.model_validate(r_bal.json())
        rubber = next(i for i in bal.items if i.item_class == "Desc_Rubber_C")
        assert rubber.history_snapshot_count == 2
        assert rubber.sparkline_live_prod == [240.0, 360.0]
        assert rubber.sparkline_net == [40.0, 160.0]
        assert rubber.delta_live_prod == 120.0
        assert rubber.delta_net == 120.0

        plastic = next(i for i in bal.items if i.item_class == "Desc_Plastic_C")
        assert plastic.history_snapshot_count == 2
        assert plastic.sparkline_live_prod == [200.0, 300.0]
        assert plastic.sparkline_net == [20.0, 120.0]
        assert plastic.delta_live_prod == 100.0
        assert plastic.delta_net == 100.0
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()


# ---------------------------------------------------------------------------
# 3. Multi-Window Rolling Deltas & Balance Earliest-Window Fallback
# ---------------------------------------------------------------------------


def test_rolling_windows_and_sparkline_fallback(tmp_path: Path) -> None:
    db = Database(tmp_path / "windows.db")
    s1, s2 = _seed_simulated_fix_sequence(db)

    # Add Snapshot 3 (~35 min after s1, steady after s2 with no further edit)
    s3, _ = db.insert_snapshot(
        filename="autosave_3.sav",
        save_hash="sim_hash_3",
        save_timestamp="2026-06-01T12:35:00+00:00",
        build_version=588266,
        play_duration_sec=38100,  # 2100 sec (35 min) after s1
        total_power_capacity_mw=35250.0,
        total_power_consumption_mw=24250.0,
        factory_count=1,
    )
    db.save_factory_metrics(
        s3,
        [
            {
                "factory_key": "fac-rubber-plastic",
                "name": "Rubber & Plastic",
                "is_legacy": False,
                "machine_count": 76,
                "active_machines": 76,
                "avg_efficiency": 98.0,
                "health_status": "healthy",
                "power_mw": 1460.0,
                "outputs": [
                    {
                        "item_class": "Desc_Rubber_C",
                        "display_name": "Rubber",
                        "rate_per_min": 360.0,
                        "max_rate_per_min": 360.0,
                        "unit": "items/min",
                    }
                ],
                "inputs": [],
            }
        ],
    )
    db.save_item_metrics(
        s3,
        [
            {
                "item_class": "Desc_Rubber_C",
                "max_prod": 360.0,
                "live_prod": 360.0,
                "max_cons": 200.0,
                "live_cons": 200.0,
                "rail_capacity": 0.0,
                "sink_rate": 0.0,
                "stored_total": 2100.0,
            }
        ],
    )
    db.save_snapshot_alerts(s3, [])
    db.save_snapshot_factory_topology(
        s3,
        [
            {
                "factory_key": "fac-rubber-plastic",
                "factory_name": "Rubber & Plastic",
                "topology_hash": _make_topo_hash(
                    machine_count=76,
                    recipes=[("Recipe_ResidualRubber_C", 60), ("Build_GeneratorFuel_C", 16)],
                    pipe_count=102,
                    generator_count=16,
                    circuits=[28],
                ),
                "machine_count": 76,
                "pipe_count": 102,
                "generator_count": 16,
                "circuit_ids": [28],
            }
        ],
    )

    hist = compute_factory_history(db, "fac-rubber-plastic", limit=24)
    assert hist.snapshot_count == 3
    labels = [d.window_label for d in hist.rolling_deltas]
    assert "vs prev save" in labels
    assert "vs ~30m ago" in labels
    assert "vs last edit" in labels
    assert hist.points[1].edit_detected is True
    assert hist.points[2].edit_detected is False

    # When prev == latest (360.0 == 360.0), balance delta falls back to earliest in window (360 - 240 = +120)
    bal_resp = BalanceSheetResponse(
        snapshot_id=s3,
        save_hash="sim_hash_3",
        hide_legacy=False,
        items=[
            ItemBalanceRow(
                item_class="Desc_Rubber_C",
                display_name="Rubber",
                form="RF_SOLID",
                live_prod=360.0,
                live_cons=200.0,
                net_live=160.0,
            )
        ],
    )
    enriched = enrich_balance_with_history(bal_resp, db)
    r = enriched.items[0]
    assert r.history_snapshot_count == 3
    assert r.sparkline_live_prod == [240.0, 360.0, 360.0]
    assert r.delta_live_prod == 120.0
    assert r.delta_net == 120.0

    # Single-snapshot safety check
    single_db = Database(tmp_path / "single.db")
    single_db.insert_snapshot(
        filename="only.sav",
        save_hash="only_hash",
        save_timestamp="2026-06-01T12:00:00+00:00",
    )
    single_rf = compute_recent_fixes(single_db)
    assert single_rf.compared_snapshots == 1
    assert single_rf.resolved_fixes == []
    assert single_rf.recent_edits == []


# ---------------------------------------------------------------------------
# 4. Real Multi-Save Integration & Backfill Test (older.sav -> latest.sav)
# ---------------------------------------------------------------------------


def test_real_saves_auto_fix_verification_and_backfill(
    older_sav_path: Path,
    latest_sav_path: Path,
    tmp_path: Path,
) -> None:
    if not older_sav_path.is_file() or not latest_sav_path.is_file():
        pytest.skip("Real test saves not present")

    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=tmp_path / "real_auto_verify",
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=None,
    )
    runtime = AppRuntime(settings=settings)
    s_old = runtime.ingest_save(older_sav_path, filename="older.sav")
    s_new = runtime.ingest_save(latest_sav_path, filename="latest.sav")

    # Verify ingestion persisted snapshot_alerts and snapshot_factory_topology for both saves
    assert len(runtime.db.get_snapshot_alerts(s_old)) > 0
    assert len(runtime.db.get_snapshot_alerts(s_new)) > 0
    topos = runtime.db.get_topology_for_snapshots([s_old, s_new])
    assert len(topos[s_old]) > 50
    assert len(topos[s_new]) > 50

    # Verify upgrade backfill: wipe migration 4 rows for s_new and re-select s_new
    with runtime.db.connect() as conn:
        conn.execute("DELETE FROM snapshot_alerts WHERE snapshot_id = ?", (s_new,))
        conn.execute("DELETE FROM snapshot_factory_topology WHERE snapshot_id = ?", (s_new,))
    assert runtime.db.get_snapshot_alerts(s_new) == []
    assert runtime.db.get_topology_for_snapshots([s_new])[s_new] == {}

    assert runtime.select_snapshot(s_new) is True
    assert len(runtime.db.get_snapshot_alerts(s_new)) > 0
    assert len(runtime.db.get_topology_for_snapshots([s_new])[s_new]) > 50

    set_runtime(runtime)
    client = TestClient(app)
    try:
        # GET /api/history/recent-fixes across real older.sav -> latest.sav
        r_rf = client.get("/api/history/recent-fixes?window_snapshots=12&limit=25")
        assert r_rf.status_code == 200, r_rf.text
        rf = RecentFixesResponse.model_validate(r_rf.json())
        assert rf.current_snapshot_id == s_new
        assert rf.compared_snapshots == 2
        assert len(rf.resolved_fixes) >= 1

        # GET /api/factories/{id}/history on a real factory present in both saves
        sample_fid = next(iter(topos[s_new].keys()))
        r_fh = client.get(f"/api/factories/{sample_fid}/history?limit=24")
        assert r_fh.status_code == 200, r_fh.text
        fh = FactoryHistoryResponse.model_validate(r_fh.json())
        assert fh.factory_id == sample_fid
        assert fh.snapshot_count == 2
        assert len(fh.points) == 2
        assert any(d.window_label == "vs prev save" for d in fh.rolling_deltas)

        # GET /api/balance has populated 2-point sparklines
        r_bal = client.get("/api/balance?hide_legacy=false")
        assert r_bal.status_code == 200, r_bal.text
        bal = BalanceSheetResponse.model_validate(r_bal.json())
        assert len(bal.items) > 10
        assert all(item.history_snapshot_count == 2 for item in bal.items)
        assert all(len(item.sparkline_live_prod) == 2 for item in bal.items)
        assert all(len(item.sparkline_net) == 2 for item in bal.items)
        assert all(item.delta_live_prod is not None for item in bal.items)
        assert all(item.delta_net is not None for item in bal.items)
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()
