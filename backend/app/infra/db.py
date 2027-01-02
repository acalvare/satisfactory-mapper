"""SQLite persistence layer, schema migrations, and repository methods.

Implements Section 6 of the architecture plan:
- snapshots (with save_hash UNIQUE and is_edited_save)
- snapshot_factory_metrics (with inferred_flags_json)
- snapshot_item_metrics
- snapshot_power_metrics (with deficit_inferred; NO fuse_triggered column)
- snapshot_train_metrics (with stalled_inferred)
- factory_overrides
- alert_mutes
- export_audit_log (with source_snapshot_id and local_client_tested)
- patch_proposals (agent-proposed surgical patches for human approval inbox)
- app_settings (forbids storing server API tokens or secrets)
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

FORBIDDEN_SETTING_KEYS: frozenset[str] = frozenset(
    {
        "server_api_token",
        "api_token",
        "mapper_api_key",
        "api_key",
        "password",
        "server_password",
        "bearer_token",
    }
)

MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            save_hash TEXT NOT NULL UNIQUE,
            save_timestamp TEXT NOT NULL,
            ingested_at TEXT NOT NULL,
            build_version INTEGER NOT NULL DEFAULT 0,
            play_duration_sec INTEGER NOT NULL DEFAULT 0,
            is_edited_save INTEGER NOT NULL DEFAULT 0,
            total_power_capacity_mw REAL NOT NULL DEFAULT 0.0,
            total_power_consumption_mw REAL NOT NULL DEFAULT 0.0,
            factory_count INTEGER NOT NULL DEFAULT 0,
            train_count INTEGER NOT NULL DEFAULT 0,
            alert_count_critical INTEGER NOT NULL DEFAULT 0,
            alert_count_warning INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_snapshots_timestamp
            ON snapshots (save_timestamp DESC);

        CREATE TABLE IF NOT EXISTS snapshot_factory_metrics (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
            factory_key TEXT NOT NULL,
            name TEXT NOT NULL,
            is_legacy INTEGER NOT NULL DEFAULT 0,
            machine_count INTEGER NOT NULL DEFAULT 0,
            active_machines INTEGER NOT NULL DEFAULT 0,
            avg_efficiency REAL NOT NULL DEFAULT 0.0,
            health_status TEXT NOT NULL DEFAULT 'healthy',
            inferred_flags_json TEXT NOT NULL DEFAULT '[]',
            power_mw REAL NOT NULL DEFAULT 0.0,
            outputs_json TEXT NOT NULL DEFAULT '[]',
            inputs_json TEXT NOT NULL DEFAULT '[]',
            PRIMARY KEY (snapshot_id, factory_key)
        );

        CREATE TABLE IF NOT EXISTS snapshot_item_metrics (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
            item_class TEXT NOT NULL,
            max_prod REAL NOT NULL DEFAULT 0.0,
            live_prod REAL NOT NULL DEFAULT 0.0,
            max_cons REAL NOT NULL DEFAULT 0.0,
            live_cons REAL NOT NULL DEFAULT 0.0,
            rail_capacity REAL NOT NULL DEFAULT 0.0,
            sink_rate REAL NOT NULL DEFAULT 0.0,
            stored_total REAL NOT NULL DEFAULT 0.0,
            PRIMARY KEY (snapshot_id, item_class)
        );

        CREATE TABLE IF NOT EXISTS snapshot_power_metrics (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
            circuit_id INTEGER NOT NULL,
            capacity_mw REAL NOT NULL DEFAULT 0.0,
            production_mw REAL NOT NULL DEFAULT 0.0,
            consumption_mw REAL NOT NULL DEFAULT 0.0,
            max_consumption_mw REAL NOT NULL DEFAULT 0.0,
            battery_pct REAL NOT NULL DEFAULT 0.0,
            deficit_inferred INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (snapshot_id, circuit_id)
        );

        CREATE TABLE IF NOT EXISTS snapshot_train_metrics (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
            train_id TEXT NOT NULL,
            train_name TEXT NOT NULL,
            loop_distance_m REAL NOT NULL DEFAULT 0.0,
            est_loop_min REAL NOT NULL DEFAULT 0.0,
            total_load_delta_rate REAL,
            total_unload_delta_rate REAL,
            max_car_fill_pct REAL NOT NULL DEFAULT 0.0,
            issue_count INTEGER NOT NULL DEFAULT 0,
            stalled_inferred INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (snapshot_id, train_id)
        );

        CREATE TABLE IF NOT EXISTS factory_overrides (
            factory_key TEXT PRIMARY KEY,
            custom_name TEXT,
            is_legacy INTEGER NOT NULL DEFAULT 0,
            merged_into_key TEXT,
            manual_actor_ids_json TEXT NOT NULL DEFAULT '[]',
            linked_plan_id TEXT,
            notes TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS alert_mutes (
            alert_fingerprint TEXT PRIMARY KEY,
            reason TEXT,
            muted_until TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS export_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            source_snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
            source_save TEXT NOT NULL,
            output_save_name TEXT NOT NULL DEFAULT '',
            output_path TEXT NOT NULL,
            backup_path TEXT NOT NULL,
            verified INTEGER NOT NULL DEFAULT 0,
            local_client_tested INTEGER NOT NULL DEFAULT 0,
            uploaded_as TEXT,
            summary_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE INDEX IF NOT EXISTS idx_export_audit_source_snapshot
            ON export_audit_log (source_snapshot_id);

        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        2,
        """
        CREATE TABLE IF NOT EXISTS station_overrides (
            station_id TEXT PRIMARY KEY,
            factory_id TEXT,
            notes TEXT,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        3,
        """
        CREATE TABLE IF NOT EXISTS patch_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            rationale TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT 'agent',
            source_snapshot_id INTEGER NOT NULL,
            operations_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            resolution_note TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_patch_proposals_status
            ON patch_proposals (status);
        """,
    ),
    (
        4,
        """
        CREATE TABLE IF NOT EXISTS snapshot_alerts (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
            fingerprint TEXT NOT NULL,
            code TEXT NOT NULL,
            category TEXT NOT NULL,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            entity_type TEXT NOT NULL DEFAULT '',
            entity_id TEXT NOT NULL DEFAULT '',
            related_factory_id TEXT,
            metrics_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (snapshot_id, fingerprint)
        );

        CREATE INDEX IF NOT EXISTS idx_snapshot_alerts_factory
            ON snapshot_alerts (related_factory_id, snapshot_id);

        CREATE TABLE IF NOT EXISTS snapshot_factory_topology (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
            factory_key TEXT NOT NULL,
            factory_name TEXT NOT NULL DEFAULT '',
            topology_hash TEXT NOT NULL,
            machine_count INTEGER NOT NULL DEFAULT 0,
            pipe_count INTEGER NOT NULL DEFAULT 0,
            generator_count INTEGER NOT NULL DEFAULT 0,
            circuit_ids_json TEXT NOT NULL DEFAULT '[]',
            PRIMARY KEY (snapshot_id, factory_key)
        );

        CREATE INDEX IF NOT EXISTS idx_snapshot_topology_factory
            ON snapshot_factory_topology (factory_key, snapshot_id);
        """,
    ),
    (
        5,
        """
        CREATE TABLE IF NOT EXISTS snapshot_train_runtime (
            snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
            train_id TEXT NOT NULL,
            current_stop_index INTEGER NOT NULL DEFAULT 0,
            pos_x_m REAL NOT NULL DEFAULT 0.0,
            pos_y_m REAL NOT NULL DEFAULT 0.0,
            cargo_signature_json TEXT NOT NULL DEFAULT '{}',
            is_self_driving INTEGER NOT NULL DEFAULT 0,
            is_docked INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (snapshot_id, train_id)
        );

        CREATE INDEX IF NOT EXISTS idx_snapshot_train_runtime_train
            ON snapshot_train_runtime (train_id, snapshot_id);
        """,
    ),
    (
        6,
        """
        CREATE TABLE IF NOT EXISTS snapshot_train_snapshots (
            snapshot_id INTEGER PRIMARY KEY REFERENCES snapshots(id) ON DELETE CASCADE,
            payload_json TEXT NOT NULL DEFAULT '{}'
        );
        """,
    ),
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


class Database:
    """SQLite database repository for Satisfactory Mapper."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def migrate(self) -> list[int]:
        """Apply pending schema migrations idempotently and return applied versions."""
        applied_now: list[int] = []
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                """
            )
            existing = {
                int(row["version"])
                for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            for version, sql in MIGRATIONS:
                if version in existing:
                    continue
                conn.executescript(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, _utc_now_iso()),
                )
                applied_now.append(version)

            # Safe idempotent column migration for snapshot_train_metrics.stop_count
            cols = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(snapshot_train_metrics)").fetchall()
            }
            if cols and "stop_count" not in cols:
                conn.execute(
                    "ALTER TABLE snapshot_train_metrics ADD COLUMN stop_count INTEGER NOT NULL DEFAULT 0"
                )
        return applied_now

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------

    def insert_snapshot(
        self,
        *,
        filename: str,
        save_hash: str,
        save_timestamp: str,
        build_version: int = 0,
        play_duration_sec: int = 0,
        is_edited_save: bool = False,
        total_power_capacity_mw: float = 0.0,
        total_power_consumption_mw: float = 0.0,
        factory_count: int = 0,
        train_count: int = 0,
        alert_count_critical: int = 0,
        alert_count_warning: int = 0,
        ingested_at: str | None = None,
    ) -> tuple[int, bool]:
        """Insert a snapshot deduplicated by save_hash.

        Returns (snapshot_id, created). If save_hash already exists, returns the
        existing snapshot_id and created=False without duplicating rows.
        """
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM snapshots WHERE save_hash = ?",
                (save_hash,),
            ).fetchone()
            if existing is not None:
                return int(existing["id"]), False

            cur = conn.execute(
                """
                INSERT INTO snapshots (
                    filename, save_hash, save_timestamp, ingested_at,
                    build_version, play_duration_sec, is_edited_save,
                    total_power_capacity_mw, total_power_consumption_mw,
                    factory_count, train_count, alert_count_critical, alert_count_warning
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    filename,
                    save_hash,
                    save_timestamp,
                    ingested_at or _utc_now_iso(),
                    int(build_version),
                    int(play_duration_sec),
                    1 if is_edited_save else 0,
                    float(total_power_capacity_mw),
                    float(total_power_consumption_mw),
                    int(factory_count),
                    int(train_count),
                    int(alert_count_critical),
                    int(alert_count_warning),
                ),
            )
            return int(cur.lastrowid), True

    @staticmethod
    def _row_to_snapshot(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["is_edited_save"] = bool(d["is_edited_save"])
        return d

    def get_snapshot(self, snapshot_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
            return self._row_to_snapshot(row) if row else None

    def get_snapshot_by_hash(self, save_hash: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE save_hash = ?", (save_hash,)
            ).fetchone()
            return self._row_to_snapshot(row) if row else None

    def get_latest_snapshot(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM snapshots ORDER BY save_timestamp DESC, id DESC LIMIT 1"
            ).fetchone()
            return self._row_to_snapshot(row) if row else None

    def list_snapshots(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM snapshots ORDER BY save_timestamp DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_snapshot(r) for r in rows]

    def list_snapshots_by_play_duration(self, limit: int = 100) -> list[dict[str, Any]]:
        """List snapshots ordered by in-game play_duration_sec DESC, id DESC."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM snapshots ORDER BY play_duration_sec DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_snapshot(r) for r in rows]

    def get_previous_snapshot(self, snapshot_id: int) -> dict[str, Any] | None:
        """Return the chronologically preceding snapshot ordered by play_duration_sec DESC, id DESC."""
        target = self.get_snapshot(snapshot_id)
        if target is None:
            return None
        cur_play = int(target.get("play_duration_sec", 0))
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM snapshots
                WHERE id != ?
                  AND (
                      play_duration_sec < ?
                      OR (play_duration_sec = ? AND id < ?)
                  )
                ORDER BY play_duration_sec DESC, id DESC
                LIMIT 1
                """,
                (int(snapshot_id), cur_play, cur_play, int(snapshot_id)),
            ).fetchone()
            return self._row_to_snapshot(row) if row else None

    def update_snapshot_totals(
        self,
        snapshot_id: int,
        *,
        total_power_capacity_mw: float | None = None,
        total_power_consumption_mw: float | None = None,
        factory_count: int | None = None,
        train_count: int | None = None,
        alert_count_critical: int | None = None,
        alert_count_warning: int | None = None,
    ) -> None:
        fields: dict[str, Any] = {}
        if total_power_capacity_mw is not None:
            fields["total_power_capacity_mw"] = float(total_power_capacity_mw)
        if total_power_consumption_mw is not None:
            fields["total_power_consumption_mw"] = float(total_power_consumption_mw)
        if factory_count is not None:
            fields["factory_count"] = int(factory_count)
        if train_count is not None:
            fields["train_count"] = int(train_count)
        if alert_count_critical is not None:
            fields["alert_count_critical"] = int(alert_count_critical)
        if alert_count_warning is not None:
            fields["alert_count_warning"] = int(alert_count_warning)
        if not fields:
            return
        set_clause = ", ".join(f"{col} = ?" for col in fields)
        params = list(fields.values()) + [snapshot_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE snapshots SET {set_clause} WHERE id = ?", params)

    # ------------------------------------------------------------------
    # Snapshot Factory Metrics
    # ------------------------------------------------------------------

    def save_factory_metrics(self, snapshot_id: int, rows: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM snapshot_factory_metrics WHERE snapshot_id = ?", (snapshot_id,)
            )
            conn.executemany(
                """
                INSERT INTO snapshot_factory_metrics (
                    snapshot_id, factory_key, name, is_legacy, machine_count,
                    active_machines, avg_efficiency, health_status,
                    inferred_flags_json, power_mw, outputs_json, inputs_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        snapshot_id,
                        r["factory_key"],
                        r["name"],
                        1 if r.get("is_legacy", False) else 0,
                        int(r.get("machine_count", 0)),
                        int(r.get("active_machines", 0)),
                        float(r.get("avg_efficiency", 0.0)),
                        str(r.get("health_status", "healthy")),
                        _dumps(r.get("inferred_flags", [])),
                        float(r.get("power_mw", 0.0)),
                        _dumps(r.get("outputs", [])),
                        _dumps(r.get("inputs", [])),
                    )
                    for r in rows
                ],
            )

    def get_factory_metrics(self, snapshot_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM snapshot_factory_metrics
                WHERE snapshot_id = ?
                ORDER BY factory_key
                """,
                (snapshot_id,),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                d["is_legacy"] = bool(d["is_legacy"])
                d["inferred_flags"] = json.loads(d["inferred_flags_json"])
                d["outputs"] = json.loads(d["outputs_json"])
                d["inputs"] = json.loads(d["inputs_json"])
                result.append(d)
            return result

    def get_factory_metric_history(
        self, factory_key: str, limit: int = 24
    ) -> list[dict[str, Any]]:
        """Return chronological ascending factory metrics joined with snapshot timestamps."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT m.*, s.save_timestamp, s.play_duration_sec
                FROM snapshot_factory_metrics m
                JOIN snapshots s ON s.id = m.snapshot_id
                WHERE m.factory_key = ?
                ORDER BY s.save_timestamp DESC, s.id DESC
                LIMIT ?
                """,
                (factory_key, int(limit)),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in reversed(rows):
                d = dict(row)
                d["is_legacy"] = bool(d["is_legacy"])
                d["inferred_flags"] = json.loads(d["inferred_flags_json"])
                d["outputs"] = json.loads(d["outputs_json"])
                d["inputs"] = json.loads(d["inputs_json"])
                result.append(d)
            return result

    def get_factory_metrics_for_snapshots(
        self, snapshot_ids: list[int]
    ) -> dict[int, dict[str, dict[str, Any]]]:
        """Bulk-load factory metrics keyed by snapshot_id -> factory_key."""
        if not snapshot_ids:
            return {}
        clean_ids = [int(sid) for sid in snapshot_ids]
        placeholders = ",".join("?" for _ in clean_ids)
        result: dict[int, dict[str, dict[str, Any]]] = {sid: {} for sid in clean_ids}
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM snapshot_factory_metrics
                WHERE snapshot_id IN ({placeholders})
                """,
                clean_ids,
            ).fetchall()
            for row in rows:
                d = dict(row)
                d["is_legacy"] = bool(d["is_legacy"])
                d["inferred_flags"] = json.loads(d["inferred_flags_json"])
                d["outputs"] = json.loads(d["outputs_json"])
                d["inputs"] = json.loads(d["inputs_json"])
                sid = int(d["snapshot_id"])
                result.setdefault(sid, {})[str(d["factory_key"])] = d
        return result

    # ------------------------------------------------------------------
    # Snapshot Alerts (Automatic Fix Verification)
    # ------------------------------------------------------------------

    def save_snapshot_alerts(self, snapshot_id: int, rows: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM snapshot_alerts WHERE snapshot_id = ?", (int(snapshot_id),)
            )
            conn.executemany(
                """
                INSERT INTO snapshot_alerts (
                    snapshot_id, fingerprint, code, category, severity,
                    title, entity_type, entity_id, related_factory_id, metrics_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(snapshot_id),
                        str(r["fingerprint"]),
                        str(r["code"]),
                        str(r["category"]),
                        str(r["severity"]),
                        str(r["title"]),
                        str(r.get("entity_type") or ""),
                        str(r.get("entity_id") or ""),
                        r.get("related_factory_id"),
                        (
                            r["metrics_json"]
                            if isinstance(r.get("metrics_json"), str)
                            else _dumps(r.get("metrics") or {})
                        ),
                    )
                    for r in rows
                ],
            )

    @staticmethod
    def _row_to_snapshot_alert(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["snapshot_id"] = int(d["snapshot_id"])
        try:
            d["metrics"] = json.loads(d.get("metrics_json") or "{}")
        except json.JSONDecodeError:
            d["metrics"] = {}
        return d

    def get_snapshot_alerts(self, snapshot_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM snapshot_alerts
                WHERE snapshot_id = ?
                ORDER BY fingerprint
                """,
                (int(snapshot_id),),
            ).fetchall()
            return [self._row_to_snapshot_alert(r) for r in rows]

    def get_alerts_for_snapshots(
        self, snapshot_ids: list[int]
    ) -> dict[int, list[dict[str, Any]]]:
        """Bulk-load alerts for multiple snapshots in a single SQL query."""
        if not snapshot_ids:
            return {}
        clean_ids = [int(sid) for sid in snapshot_ids]
        placeholders = ",".join("?" for _ in clean_ids)
        result: dict[int, list[dict[str, Any]]] = {sid: [] for sid in clean_ids}
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM snapshot_alerts
                WHERE snapshot_id IN ({placeholders})
                ORDER BY snapshot_id, fingerprint
                """,
                clean_ids,
            ).fetchall()
            for row in rows:
                d = self._row_to_snapshot_alert(row)
                result.setdefault(d["snapshot_id"], []).append(d)
        return result

    # ------------------------------------------------------------------
    # Snapshot Factory Topology (Automatic Build Edit Detection)
    # ------------------------------------------------------------------

    def save_snapshot_factory_topology(
        self, snapshot_id: int, rows: list[dict[str, Any]]
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM snapshot_factory_topology WHERE snapshot_id = ?",
                (int(snapshot_id),),
            )
            conn.executemany(
                """
                INSERT INTO snapshot_factory_topology (
                    snapshot_id, factory_key, factory_name, topology_hash,
                    machine_count, pipe_count, generator_count, circuit_ids_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(snapshot_id),
                        str(r["factory_key"]),
                        str(r.get("factory_name") or ""),
                        str(r["topology_hash"]),
                        int(r.get("machine_count", 0)),
                        int(r.get("pipe_count", 0)),
                        int(r.get("generator_count", 0)),
                        (
                            r["circuit_ids_json"]
                            if isinstance(r.get("circuit_ids_json"), str)
                            else _dumps(sorted(int(c) for c in (r.get("circuit_ids") or [])))
                        ),
                    )
                    for r in rows
                ],
            )

    @staticmethod
    def _row_to_topology(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["snapshot_id"] = int(d["snapshot_id"])
        d["machine_count"] = int(d.get("machine_count", 0))
        d["pipe_count"] = int(d.get("pipe_count", 0))
        d["generator_count"] = int(d.get("generator_count", 0))
        try:
            d["circuit_ids"] = [int(c) for c in json.loads(d.get("circuit_ids_json") or "[]")]
        except (json.JSONDecodeError, TypeError, ValueError):
            d["circuit_ids"] = []
        return d

    def get_factory_topology_history(
        self, factory_key: str, limit: int = 24
    ) -> list[dict[str, Any]]:
        """Return chronological ascending topology snapshots for one factory."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT t.*, s.save_timestamp, s.play_duration_sec
                FROM snapshot_factory_topology t
                JOIN snapshots s ON s.id = t.snapshot_id
                WHERE t.factory_key = ?
                ORDER BY s.save_timestamp DESC, s.id DESC
                LIMIT ?
                """,
                (factory_key, int(limit)),
            ).fetchall()
            return [self._row_to_topology(r) for r in reversed(rows)]

    def get_topology_for_snapshots(
        self, snapshot_ids: list[int]
    ) -> dict[int, dict[str, dict[str, Any]]]:
        """Bulk-load factory topology keyed by snapshot_id -> factory_key."""
        if not snapshot_ids:
            return {}
        clean_ids = [int(sid) for sid in snapshot_ids]
        placeholders = ",".join("?" for _ in clean_ids)
        result: dict[int, dict[str, dict[str, Any]]] = {sid: {} for sid in clean_ids}
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM snapshot_factory_topology
                WHERE snapshot_id IN ({placeholders})
                ORDER BY snapshot_id, factory_key
                """,
                clean_ids,
            ).fetchall()
            for row in rows:
                d = self._row_to_topology(row)
                result.setdefault(d["snapshot_id"], {})[str(d["factory_key"])] = d
        return result

    # ------------------------------------------------------------------
    # Snapshot Item Metrics
    # ------------------------------------------------------------------

    def save_item_metrics(self, snapshot_id: int, rows: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM snapshot_item_metrics WHERE snapshot_id = ?", (snapshot_id,)
            )
            conn.executemany(
                """
                INSERT INTO snapshot_item_metrics (
                    snapshot_id, item_class, max_prod, live_prod, max_cons,
                    live_cons, rail_capacity, sink_rate, stored_total
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        snapshot_id,
                        r["item_class"],
                        float(r.get("max_prod", 0.0)),
                        float(r.get("live_prod", 0.0)),
                        float(r.get("max_cons", 0.0)),
                        float(r.get("live_cons", 0.0)),
                        float(r.get("rail_capacity", 0.0)),
                        float(r.get("sink_rate", 0.0)),
                        float(r.get("stored_total", 0.0)),
                    )
                    for r in rows
                ],
            )

    def get_item_metrics(self, snapshot_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM snapshot_item_metrics
                WHERE snapshot_id = ?
                ORDER BY item_class
                """,
                (snapshot_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_item_metric_history_bulk(
        self, snapshot_ids: list[int]
    ) -> dict[str, list[dict[str, Any]]]:
        """Bulk-load item metrics across snapshots in one query for balance sparklines.

        Returns {item_class: [row_dicts]} ordered chronologically according to snapshot_ids.
        """
        if not snapshot_ids:
            return {}
        clean_ids = [int(sid) for sid in snapshot_ids]
        order_map = {sid: idx for idx, sid in enumerate(clean_ids)}
        placeholders = ",".join("?" for _ in clean_ids)
        grouped: dict[str, list[dict[str, Any]]] = {}
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT snapshot_id, item_class, max_prod, live_prod, max_cons,
                       live_cons, rail_capacity, sink_rate, stored_total
                FROM snapshot_item_metrics
                WHERE snapshot_id IN ({placeholders})
                """,
                clean_ids,
            ).fetchall()
            for row in rows:
                d = dict(row)
                d["snapshot_id"] = int(d["snapshot_id"])
                grouped.setdefault(str(d["item_class"]), []).append(d)
        for item_rows in grouped.values():
            item_rows.sort(key=lambda r: order_map.get(int(r["snapshot_id"]), 0))
        return grouped

    # ------------------------------------------------------------------
    # Snapshot Power Metrics (NO fuse_triggered; uses deficit_inferred)
    # ------------------------------------------------------------------

    def save_power_metrics(self, snapshot_id: int, rows: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM snapshot_power_metrics WHERE snapshot_id = ?", (snapshot_id,)
            )
            conn.executemany(
                """
                INSERT INTO snapshot_power_metrics (
                    snapshot_id, circuit_id, capacity_mw, production_mw,
                    consumption_mw, max_consumption_mw, battery_pct, deficit_inferred
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        snapshot_id,
                        int(r["circuit_id"]),
                        float(r.get("capacity_mw", 0.0)),
                        float(r.get("production_mw", 0.0)),
                        float(r.get("consumption_mw", 0.0)),
                        float(r.get("max_consumption_mw", 0.0)),
                        float(r.get("battery_pct", 0.0)),
                        1 if r.get("deficit_inferred", False) else 0,
                    )
                    for r in rows
                ],
            )

    def get_power_metrics(self, snapshot_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM snapshot_power_metrics
                WHERE snapshot_id = ?
                ORDER BY circuit_id
                """,
                (snapshot_id,),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                d["deficit_inferred"] = bool(d["deficit_inferred"])
                result.append(d)
            return result

    # ------------------------------------------------------------------
    # Snapshot Train Metrics
    # ------------------------------------------------------------------

    def save_train_metrics(self, snapshot_id: int, rows: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM snapshot_train_metrics WHERE snapshot_id = ?", (snapshot_id,)
            )
            conn.executemany(
                """
                INSERT INTO snapshot_train_metrics (
                    snapshot_id, train_id, train_name, loop_distance_m,
                    est_loop_min, total_load_delta_rate, total_unload_delta_rate,
                    max_car_fill_pct, issue_count, stalled_inferred, stop_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        snapshot_id,
                        r["train_id"],
                        r["train_name"],
                        float(r.get("loop_distance_m", 0.0)),
                        float(r.get("est_loop_min", 0.0)),
                        (
                            float(r["total_load_delta_rate"])
                            if r.get("total_load_delta_rate") is not None
                            else None
                        ),
                        (
                            float(r["total_unload_delta_rate"])
                            if r.get("total_unload_delta_rate") is not None
                            else None
                        ),
                        float(r.get("max_car_fill_pct", 0.0)),
                        int(r.get("issue_count", 0)),
                        1 if r.get("stalled_inferred", False) else 0,
                        int(r.get("stop_count", 0)),
                    )
                    for r in rows
                ],
            )

    def get_train_metrics(self, snapshot_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM snapshot_train_metrics
                WHERE snapshot_id = ?
                ORDER BY train_id
                """,
                (snapshot_id,),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                d["stalled_inferred"] = bool(d["stalled_inferred"])
                d["stop_count"] = int(d.get("stop_count", 0) or 0)
                result.append(d)
            return result

    def save_train_snapshot_payload(
        self, snapshot_id: int, payload: dict[str, Any]
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO snapshot_train_snapshots (snapshot_id, payload_json)
                VALUES (?, ?)
                ON CONFLICT(snapshot_id) DO UPDATE SET
                    payload_json = excluded.payload_json
                """,
                (int(snapshot_id), _dumps(payload)),
            )

    def get_train_snapshot_payload(self, snapshot_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM snapshot_train_snapshots WHERE snapshot_id = ?",
                (int(snapshot_id),),
            ).fetchone()
            if row is None:
                return None
            try:
                val = json.loads(row["payload_json"])
                return val if isinstance(val, dict) else None
            except (json.JSONDecodeError, TypeError):
                return None

    def get_previous_train_snapshot_payload(
        self,
        current_play_duration_sec: int,
        *,
        exclude_snapshot_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Return the train snapshot payload from the most recent earlier snapshot."""
        with self.connect() as conn:
            if exclude_snapshot_id is not None:
                row = conn.execute(
                    """
                    SELECT ts.payload_json
                    FROM snapshot_train_snapshots ts
                    JOIN snapshots s ON s.id = ts.snapshot_id
                    WHERE s.id != ? AND s.play_duration_sec < ?
                    ORDER BY s.play_duration_sec DESC, s.id DESC
                    LIMIT 1
                    """,
                    (int(exclude_snapshot_id), int(current_play_duration_sec)),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT ts.payload_json
                    FROM snapshot_train_snapshots ts
                    JOIN snapshots s ON s.id = ts.snapshot_id
                    WHERE s.play_duration_sec < ?
                    ORDER BY s.play_duration_sec DESC, s.id DESC
                    LIMIT 1
                    """,
                    (int(current_play_duration_sec),),
                ).fetchone()
            if row is None:
                return None
            try:
                val = json.loads(row["payload_json"])
                return val if isinstance(val, dict) else None
            except (json.JSONDecodeError, TypeError):
                return None

    # ------------------------------------------------------------------
    # Snapshot Train Runtime (Multi-Snapshot Looping-Without-Docking)
    # ------------------------------------------------------------------

    def save_snapshot_train_runtime(
        self, snapshot_id: int, rows: list[dict[str, Any]]
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM snapshot_train_runtime WHERE snapshot_id = ?",
                (int(snapshot_id),),
            )
            conn.executemany(
                """
                INSERT INTO snapshot_train_runtime (
                    snapshot_id, train_id, current_stop_index,
                    pos_x_m, pos_y_m, cargo_signature_json,
                    is_self_driving, is_docked
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(snapshot_id),
                        str(r["train_id"]),
                        int(r.get("current_stop_index", 0)),
                        float(r.get("pos_x_m", 0.0)),
                        float(r.get("pos_y_m", 0.0)),
                        (
                            r["cargo_signature_json"]
                            if isinstance(r.get("cargo_signature_json"), str)
                            else _dumps(r.get("cargo_signature") or {})
                        ),
                        1 if r.get("is_self_driving", False) else 0,
                        1 if r.get("is_docked", False) else 0,
                    )
                    for r in rows
                ],
            )

    @staticmethod
    def _row_to_train_runtime(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["snapshot_id"] = int(d["snapshot_id"])
        d["current_stop_index"] = int(d.get("current_stop_index", 0))
        d["pos_x_m"] = float(d.get("pos_x_m", 0.0))
        d["pos_y_m"] = float(d.get("pos_y_m", 0.0))
        d["is_self_driving"] = bool(d.get("is_self_driving", 0))
        d["is_docked"] = bool(d.get("is_docked", 0))
        if "play_duration_sec" in d and d["play_duration_sec"] is not None:
            d["play_duration_sec"] = int(d["play_duration_sec"])
        try:
            d["cargo_signature"] = json.loads(d.get("cargo_signature_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            d["cargo_signature"] = {}
        return d

    def get_snapshot_train_runtime(self, snapshot_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT r.*, s.play_duration_sec, s.save_timestamp
                FROM snapshot_train_runtime r
                JOIN snapshots s ON s.id = r.snapshot_id
                WHERE r.snapshot_id = ?
                ORDER BY r.train_id
                """,
                (int(snapshot_id),),
            ).fetchall()
            return [self._row_to_train_runtime(r) for r in rows]

    def get_train_runtime_history(
        self,
        train_id: str | None = None,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return chronological train runtime rows joined with snapshots.play_duration_sec."""
        with self.connect() as conn:
            if train_id is not None:
                rows = conn.execute(
                    """
                    SELECT r.*, s.play_duration_sec, s.save_timestamp
                    FROM snapshot_train_runtime r
                    JOIN snapshots s ON s.id = r.snapshot_id
                    WHERE r.train_id = ?
                    ORDER BY s.play_duration_sec DESC, s.id DESC
                    LIMIT ?
                    """,
                    (str(train_id), int(limit)),
                ).fetchall()
                return [self._row_to_train_runtime(r) for r in reversed(rows)]

            rows = conn.execute(
                """
                SELECT r.*, s.play_duration_sec, s.save_timestamp
                FROM snapshot_train_runtime r
                JOIN snapshots s ON s.id = r.snapshot_id
                WHERE r.snapshot_id IN (
                    SELECT id FROM snapshots
                    ORDER BY play_duration_sec DESC, id DESC
                    LIMIT ?
                )
                ORDER BY s.play_duration_sec ASC, s.id ASC, r.train_id ASC
                """,
                (int(limit),),
            ).fetchall()
            return [self._row_to_train_runtime(r) for r in rows]

    # ------------------------------------------------------------------
    # Factory Overrides
    # ------------------------------------------------------------------

    def upsert_factory_override(
        self,
        factory_key: str,
        *,
        custom_name: str | None = None,
        is_legacy: bool | None = None,
        merged_into_key: str | None = None,
        manual_actor_ids: list[str] | None = None,
        linked_plan_id: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now_iso()
        existing = self.get_factory_override(factory_key)
        final_custom_name = custom_name if custom_name is not None else (existing["custom_name"] if existing else None)
        final_is_legacy = is_legacy if is_legacy is not None else (existing["is_legacy"] if existing else False)
        final_merged = merged_into_key if merged_into_key is not None else (existing["merged_into_key"] if existing else None)
        final_actors = manual_actor_ids if manual_actor_ids is not None else (existing["manual_actor_ids"] if existing else [])
        final_plan = linked_plan_id if linked_plan_id is not None else (existing["linked_plan_id"] if existing else None)
        final_notes = notes if notes is not None else (existing["notes"] if existing else None)

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO factory_overrides (
                    factory_key, custom_name, is_legacy, merged_into_key,
                    manual_actor_ids_json, linked_plan_id, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(factory_key) DO UPDATE SET
                    custom_name = excluded.custom_name,
                    is_legacy = excluded.is_legacy,
                    merged_into_key = excluded.merged_into_key,
                    manual_actor_ids_json = excluded.manual_actor_ids_json,
                    linked_plan_id = excluded.linked_plan_id,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (
                    factory_key,
                    final_custom_name,
                    1 if final_is_legacy else 0,
                    final_merged,
                    _dumps(final_actors),
                    final_plan,
                    final_notes,
                    now,
                ),
            )
        result = self.get_factory_override(factory_key)
        assert result is not None
        return result

    @staticmethod
    def _row_to_override(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["is_legacy"] = bool(d["is_legacy"])
        d["manual_actor_ids"] = json.loads(d["manual_actor_ids_json"])
        return d

    def get_factory_override(self, factory_key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM factory_overrides WHERE factory_key = ?", (factory_key,)
            ).fetchone()
            return self._row_to_override(row) if row else None

    def list_factory_overrides(self) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM factory_overrides ORDER BY factory_key").fetchall()
            return {row["factory_key"]: self._row_to_override(row) for row in rows}

    def delete_factory_override(self, factory_key: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM factory_overrides WHERE factory_key = ?", (factory_key,)
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Station Overrides
    # ------------------------------------------------------------------

    def upsert_station_override(
        self,
        station_id: str,
        factory_id: str | None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Insert or update a station-to-factory override.

        Storing factory_id=None explicitly detaches the station from auto-assignment.
        """
        now = _utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO station_overrides (station_id, factory_id, notes, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(station_id) DO UPDATE SET
                    factory_id = excluded.factory_id,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (station_id, factory_id, notes, now),
            )
        result = self.get_station_override(station_id)
        assert result is not None
        return result

    def get_station_override(self, station_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM station_overrides WHERE station_id = ?", (station_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_station_overrides(self) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM station_overrides ORDER BY station_id"
            ).fetchall()
            return {row["station_id"]: dict(row) for row in rows}

    def delete_station_override(self, station_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM station_overrides WHERE station_id = ?", (station_id,)
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Alert Mutes
    # ------------------------------------------------------------------

    def set_alert_mute(
        self,
        alert_fingerprint: str,
        *,
        muted: bool = True,
        reason: str | None = None,
        muted_until: str | None = None,
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            if not muted:
                conn.execute(
                    "DELETE FROM alert_mutes WHERE alert_fingerprint = ?",
                    (alert_fingerprint,),
                )
                return None
            now = _utc_now_iso()
            conn.execute(
                """
                INSERT INTO alert_mutes (alert_fingerprint, reason, muted_until, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(alert_fingerprint) DO UPDATE SET
                    reason = excluded.reason,
                    muted_until = excluded.muted_until,
                    created_at = excluded.created_at
                """,
                (alert_fingerprint, reason, muted_until, now),
            )
        return self.get_alert_mute(alert_fingerprint)

    def get_alert_mute(self, alert_fingerprint: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM alert_mutes WHERE alert_fingerprint = ?",
                (alert_fingerprint,),
            ).fetchone()
            return dict(row) if row else None

    def list_active_alert_mutes(self, now_iso: str | None = None) -> dict[str, dict[str, Any]]:
        cutoff = now_iso or _utc_now_iso()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM alert_mutes
                WHERE muted_until IS NULL OR muted_until > ?
                ORDER BY created_at DESC
                """,
                (cutoff,),
            ).fetchall()
            return {row["alert_fingerprint"]: dict(row) for row in rows}

    # ------------------------------------------------------------------
    # Export Audit Log
    # ------------------------------------------------------------------

    def record_export(
        self,
        *,
        source_snapshot_id: int,
        source_save: str,
        output_save_name: str,
        output_path: str,
        backup_path: str,
        verified: bool,
        local_client_tested: bool = False,
        uploaded_as: str | None = None,
        summary: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO export_audit_log (
                    created_at, source_snapshot_id, source_save, output_save_name,
                    output_path, backup_path, verified, local_client_tested,
                    uploaded_as, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at or _utc_now_iso(),
                    int(source_snapshot_id),
                    source_save,
                    output_save_name,
                    output_path,
                    backup_path,
                    1 if verified else 0,
                    1 if local_client_tested else 0,
                    uploaded_as,
                    _dumps(summary or {}),
                ),
            )
            return int(cur.lastrowid)

    @staticmethod
    def _row_to_export(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["verified"] = bool(d["verified"])
        d["local_client_tested"] = bool(d["local_client_tested"])
        d["summary"] = json.loads(d["summary_json"])
        return d

    def get_export(self, export_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM export_audit_log WHERE id = ?", (export_id,)
            ).fetchone()
            return self._row_to_export(row) if row else None

    def list_exports(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM export_audit_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_export(r) for r in rows]

    def mark_export_local_client_tested(
        self, export_id: int, *, tested: bool = True, notes: str | None = None
    ) -> dict[str, Any] | None:
        record = self.get_export(export_id)
        if record is None:
            return None
        summary = dict(record["summary"])
        if notes is not None:
            summary["local_client_test_notes"] = notes
        summary["local_client_tested_at"] = _utc_now_iso() if tested else None
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE export_audit_log
                SET local_client_tested = ?, summary_json = ?
                WHERE id = ?
                """,
                (1 if tested else 0, _dumps(summary), export_id),
            )
        return self.get_export(export_id)

    def mark_export_uploaded(self, export_id: int, uploaded_as: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE export_audit_log SET uploaded_as = ? WHERE id = ?",
                (uploaded_as, export_id),
            )
            if cur.rowcount == 0:
                return None
        return self.get_export(export_id)

    # ------------------------------------------------------------------
    # Patch Proposals (Human Approval Inbox)
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_patch_proposal(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["id"] = int(d["id"])
        d["source_snapshot_id"] = int(d["source_snapshot_id"])
        d["operations"] = json.loads(d["operations_json"])
        return d

    def create_patch_proposal(
        self,
        *,
        title: str,
        rationale: str = "",
        created_by: str = "agent",
        source_snapshot_id: int,
        operations: list[dict[str, Any]],
        status: str = "pending",
        resolution_note: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO patch_proposals (
                    title, rationale, created_by, source_snapshot_id,
                    operations_json, status, resolution_note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title,
                    rationale,
                    created_by,
                    int(source_snapshot_id),
                    _dumps(operations),
                    status,
                    resolution_note,
                    now,
                    now,
                ),
            )
            proposal_id = int(cur.lastrowid)
        result = self.get_patch_proposal(proposal_id)
        assert result is not None
        return result

    def list_patch_proposals(self, status: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if status is None or status == "all":
                rows = conn.execute(
                    "SELECT * FROM patch_proposals ORDER BY id DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM patch_proposals WHERE status = ? ORDER BY id DESC",
                    (status,),
                ).fetchall()
            return [self._row_to_patch_proposal(r) for r in rows]

    def get_patch_proposal(self, proposal_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM patch_proposals WHERE id = ?",
                (int(proposal_id),),
            ).fetchone()
            return self._row_to_patch_proposal(row) if row else None

    def update_patch_proposal(
        self,
        proposal_id: int,
        status: str,
        resolution_note: str | None = None,
    ) -> dict[str, Any] | None:
        now = _utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE patch_proposals
                SET status = ?, resolution_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, resolution_note, now, int(proposal_id)),
            )
            if cur.rowcount == 0:
                return None
        return self.get_patch_proposal(proposal_id)

    def count_pending_patch_proposals(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM patch_proposals WHERE status = 'pending'"
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0

    # ------------------------------------------------------------------
    # App Settings (strictly forbids storing server API tokens)
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_setting_key(key: str) -> None:
        norm = key.strip().lower()
        if not norm:
            raise ValueError("Setting key cannot be empty.")
        if norm in FORBIDDEN_SETTING_KEYS or "token" in norm or "secret" in norm:
            raise ValueError(
                f"Refusing to persist secret setting {key!r} in SQLite app_settings; "
                "use environment variables or a secret file instead."
            )

    def set_setting(self, key: str, value: Any) -> None:
        self._validate_setting_key(key)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, _dumps(value), _utc_now_iso()),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                return default
            return json.loads(row["value_json"])

    def get_all_settings(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM app_settings ORDER BY key").fetchall()
            return {row["key"]: json.loads(row["value_json"]) for row in rows}

    def delete_setting(self, key: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
            return cur.rowcount > 0
