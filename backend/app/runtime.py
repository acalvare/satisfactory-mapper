"""Shared application runtime, lazy analysis cache, snapshot manager, and SSE broadcaster.

Provides the singleton `AppRuntime` accessed via `get_runtime()` by all route
modules (`routes_world`, `routes_observability`, `routes_factories`,
`routes_trains`). Sibling analysis engines (`factories`, `rail_graph`, `trains`)
are imported lazily so `AppRuntime` works cleanly both in isolated unit tests
and in full integrated deployments.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import logging
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.analysis.alerts import analyze_alerts
from app.analysis.balance import (
    BalanceAnalysisResult,
    analyze_balance,
    build_macro_graph,
)
from app.analysis.plan_compare import compare_plan
from app.analysis.power import PowerAnalysisResult, analyze_power
from app.analysis.resources import (
    DEFAULT_RESOURCE_LOOKUP_PATH,
    analyze_resources,
    load_resource_node_lookup,
)
from app.config import Settings, get_settings
from app.infra.catalog import GameCatalog, get_catalog, set_catalog
from app.infra.db import Database
from app.infra.plan_loader import ResolvedFactoryPlan, load_plan_file
from app.infra.server_api import DedicatedServerClient
from app.infra.watcher import (
    SavWatcherProvider,
    SaveCandidate,
    TelemetryEvent,
    validate_save_file,
)
from app.parser.domain_extract import (
    FactoryBuildingData,
    extract_factory_buildings,
    extract_rail_signals,
    extract_rail_tracks,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    AlertListResponse,
    EventPayload,
    MacroGraphResponse,
    MissingSwitchControlDetail,
    PlanCompareResponse,
    RailDiagnosticsResponse,
    ResourcesAuditResponse,
    TerrainCalibration,
    Vec2M,
)

logger = logging.getLogger(__name__)

BUILDING_SPECS_3D_PATH = (
    Path(__file__).resolve().parent / "data" / "building_specs_3d.json"
)


def _load_building_specs_3d() -> dict[str, Any]:
    if BUILDING_SPECS_3D_PATH.is_file():
        try:
            return json.loads(BUILDING_SPECS_3D_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to load building_specs_3d.json: %s", exc)
    return {"category_defaults": {}, "buildings": {}}


def _try_import_attr(module_path: str, attr_name: str) -> Any | None:
    try:
        mod = importlib.import_module(module_path)
        return getattr(mod, attr_name, None)
    except Exception:
        return None


_OVERLAY_NET_ID_RE = re.compile(r"net-(\d+)")


def build_snapshot_alert_rows(
    alerts_res: AlertListResponse,
    *,
    factories_res: Any | None = None,
    power_res: PowerAnalysisResult | None = None,
) -> list[dict[str, Any]]:
    """Serialize current AlertListResponse rows with compact diagnostic metrics for SQLite."""
    fac_by_id: dict[str, Any] = {}
    if factories_res is not None:
        fac_iter = (
            getattr(factories_res, "all_factories", None)
            or getattr(factories_res, "summaries", None)
            or getattr(factories_res, "factories", None)
            or []
        )
        for f in fac_iter:
            fac_by_id[str(f.factory_id)] = f

    rows: list[dict[str, Any]] = []
    for alert in alerts_res.alerts:
        metrics: dict[str, Any] = {}
        if alert.is_legacy:
            metrics["is_legacy"] = True

        # Fluid diagnostics (sloshing / Mk.1 bottleneck / headlift)
        if alert.manifold_heat_strip:
            effs = [float(h.efficiency_pct) for h in alert.manifold_heat_strip]
            metrics["min_hop_eff"] = round(min(effs), 1)
            metrics["max_hop_eff"] = round(max(effs), 1)
            metrics["tail_hop_eff"] = round(effs[-1], 1)
            metrics["hop_count"] = len(effs)
        if alert.fix_overlay_id:
            m_net = _OVERLAY_NET_ID_RE.search(alert.fix_overlay_id)
            if m_net:
                metrics["pipe_network_id"] = int(m_net.group(1))

        # Isolated dead-circuit fuel-burning generators
        if alert.fuel_budget_summary is not None:
            fb = alert.fuel_budget_summary
            metrics["wasted_fuel_per_min"] = round(float(fb.wasted_fuel_per_min), 2)
            metrics["wasted_capacity_mw"] = round(float(fb.wasted_capacity_mw), 2)
            metrics["isolated_burning_gens"] = int(fb.isolated_burning_gens)
            metrics["isolated_gens"] = int(fb.isolated_gens)
            metrics["starved_main_grid_gens"] = int(fb.starved_main_grid_gens)
            metrics["dismantle_count"] = int(fb.dismantle_count)
            metrics["wire_count"] = int(fb.wire_count)

        # Factory context metrics
        rel_fid = alert.related_factory_id
        if rel_fid and rel_fid in fac_by_id:
            fac = fac_by_id[rel_fid]
            metrics["avg_efficiency"] = round(float(getattr(fac, "avg_efficiency", 0.0)), 2)
            metrics["power_mw"] = round(float(getattr(fac, "power_mw", 0.0)), 2)
            outputs = getattr(fac, "outputs", None) or []
            if outputs:
                top_out = outputs[0]
                metrics["top_output_item"] = str(getattr(top_out, "display_name", ""))
                metrics["top_output_live"] = round(float(getattr(top_out, "rate_per_min", 0.0)), 2)

        # Power context metrics
        if alert.category == "power" and power_res is not None:
            resp = getattr(power_res, "response", None)
            if resp is not None:
                metrics["total_capacity_mw"] = round(float(resp.total_capacity_mw), 2)
                metrics["total_consumption_mw"] = round(float(resp.total_consumption_mw), 2)
            if alert.related_circuit_id is not None:
                metrics["circuit_id"] = int(alert.related_circuit_id)

        rows.append(
            {
                "fingerprint": alert.fingerprint,
                "code": alert.code,
                "category": alert.category,
                "severity": alert.severity,
                "title": alert.title,
                "entity_type": alert.entity_type or "",
                "entity_id": alert.entity_id or "",
                "related_factory_id": alert.related_factory_id,
                "metrics": metrics,
            }
        )
    return rows


def build_snapshot_train_runtime_rows(trains_res: Any | None) -> list[dict[str, Any]]:
    """Extract compact per-train runtime rows for snapshot_train_runtime persistence."""
    if trains_res is None:
        return []
    precomputed = getattr(trains_res, "train_runtime_rows", None)
    if precomputed:
        return list(precomputed)
    rows: list[dict[str, Any]] = []
    for tr in getattr(trains_res, "trains", None) or []:
        cargo: dict[str, float] = {}
        for veh in getattr(tr, "vehicles", None) or []:
            if getattr(veh, "vehicle_kind", None) != "freight_wagon":
                continue
            for entry in getattr(veh, "inventory", None) or []:
                if entry.quantity > 0:
                    cargo[entry.item_class] = cargo.get(entry.item_class, 0.0) + float(
                        entry.quantity
                    )
        cargo_sig = {k: round(v, 2) for k, v in sorted(cargo.items())}
        pos = getattr(tr, "pos_m", None)
        rows.append(
            {
                "train_id": str(tr.train_id),
                "current_stop_index": int(getattr(tr, "current_stop_index", 0) or 0),
                "pos_x_m": round(float(pos.x), 2) if pos is not None else 0.0,
                "pos_y_m": round(float(pos.y), 2) if pos is not None else 0.0,
                "cargo_signature": cargo_sig,
                "is_self_driving": bool(getattr(tr, "self_driving_enabled", False)),
                "is_docked": bool(getattr(tr, "is_docked", False)),
            }
        )
    return rows


def build_snapshot_topology_rows(
    factories_res: Any | None,
    power_res: PowerAnalysisResult | None = None,
) -> list[dict[str, Any]]:
    """Compute deterministic per-factory topology hashes and structural counts for SQLite."""
    if factories_res is None:
        return []

    fac_iter = (
        getattr(factories_res, "all_factories", None)
        or getattr(factories_res, "factories", None)
        or getattr(factories_res, "summaries", None)
        or []
    )
    factory_members: dict[str, set[str]] = (
        getattr(factories_res, "factory_members", None) or {}
    )
    extracted = getattr(factories_res, "extracted", None)
    pipes_by_id = getattr(extracted, "pipes_by_id", None) or {}
    buildings_by_id = getattr(extracted, "buildings_by_id", None) or {}
    actor_to_circuit: dict[str, int] = (
        getattr(power_res, "actor_to_circuit", None) or {}
        if power_res is not None
        else {}
    )

    rows: list[dict[str, Any]] = []
    for fac in fac_iter:
        fkey = str(fac.factory_id)
        members = factory_members.get(fkey, set())
        machine_count = int(getattr(fac, "machine_count", 0))

        pipe_count = sum(1 for m in members if m in pipes_by_id)
        generator_count = sum(
            1
            for m in members
            if m in buildings_by_id and buildings_by_id[m].category == "generator"
        )

        # Fallback generator count from FactoryDetail.machines when extracted cache absent
        machines_list = getattr(fac, "machines", None) or []
        if generator_count == 0 and not buildings_by_id and machines_list:
            generator_count = sum(
                1
                for m in machines_list
                if "Generator" in str(getattr(m, "building_class", ""))
            )

        recipe_counts: Counter[str] = Counter()
        for m in machines_list:
            rkey = str(getattr(m, "recipe_class", None) or getattr(m, "building_class", ""))
            recipe_counts[rkey] += 1
        if not recipe_counts and members and buildings_by_id:
            for mid in members:
                b = buildings_by_id.get(mid)
                if b is not None and b.category in ("production", "generator", "extractor"):
                    rkey = str(b.recipe_class or b.short_class)
                    recipe_counts[rkey] += 1

        circuit_set: set[int] = set()
        for mid in members:
            cid = actor_to_circuit.get(mid)
            if cid is not None:
                circuit_set.add(int(cid))
        for m in machines_list:
            aid = getattr(m, "actor_id", None)
            if aid and aid in actor_to_circuit:
                circuit_set.add(int(actor_to_circuit[aid]))
        circuit_ids = sorted(circuit_set)

        hash_payload = {
            "machine_count": machine_count,
            "recipes": sorted(recipe_counts.items()),
            "pipe_count": pipe_count,
            "generator_count": generator_count,
            "circuits": circuit_ids,
        }
        topo_hash = hashlib.sha256(
            json.dumps(hash_payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]

        rows.append(
            {
                "factory_key": fkey,
                "factory_name": str(getattr(fac, "name", fkey)),
                "topology_hash": topo_hash,
                "machine_count": machine_count,
                "pipe_count": pipe_count,
                "generator_count": generator_count,
                "circuit_ids": circuit_ids,
            }
        )
    return rows


class AppRuntime:
    """Central runtime state holding active SaveWorld, infra services, and cached analysis."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        db: Database | None = None,
        catalog: GameCatalog | None = None,
    ) -> None:
        self.settings: Settings = settings or get_settings()
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings.cache_dir.mkdir(parents=True, exist_ok=True)
        self.settings.exports_dir.mkdir(parents=True, exist_ok=True)

        self.db: Database = db or Database(self.settings.db_path)
        self.catalog: GameCatalog = catalog or get_catalog(
            custom_docs_path=self.settings.custom_docs_path
        )
        set_catalog(self.catalog)

        self.building_specs_3d: dict[str, Any] = _load_building_specs_3d()
        self.custom_resource_lookup_path: Path = (
            self.settings.data_dir / "custom_resource_nodes.json"
        )
        self.custom_plan_path: Path = self.settings.data_dir / "factory-plan.v1.json"
        self.terrain_image_path: Path = self.settings.data_dir / "terrain_map.png"
        self.staging_dir: Path = self.settings.data_dir / "staged-saves"

        self.resource_node_lookup: dict[str, dict[str, str]] = load_resource_node_lookup(
            default_path=DEFAULT_RESOURCE_LOOKUP_PATH,
            custom_path=(
                self.custom_resource_lookup_path
                if self.custom_resource_lookup_path.is_file()
                else None
            ),
        )

        # Optional Phase 4 plan
        self.plan: ResolvedFactoryPlan | None = None
        self._load_initial_plan()

        # Active snapshot / save state
        self.world: SaveWorld | None = None
        self.active_snapshot_id: int | None = None
        self.active_snapshot_meta: dict[str, Any] | None = None
        self.source_save_path: Path | None = None

        # Watcher and optional Dedicated Server API client
        self.watcher: SavWatcherProvider | None = None
        self.server_api: DedicatedServerClient | None = None
        self._rebuild_server_api()

        # Lazy analysis cache
        self._buildings_cache: list[FactoryBuildingData] | None = None
        self._factories_cache: dict[bool, Any] = {}
        self._rail_graph_cache: Any | None = None
        self._trains_cache: Any | None = None
        self._power_cache: PowerAnalysisResult | None = None
        self._resolving_power_factories: bool = False
        self._train_snapshots_by_id: dict[int, dict[str, Any]] = {}
        self.prev_train_snapshot: dict[str, Any] | None = None
        self._balance_cache: dict[bool, BalanceAnalysisResult] = {}
        self._resources_cache: ResourcesAuditResponse | None = None
        self._alerts_cache: dict[tuple[bool, bool], AlertListResponse] = {}
        self._macro_graph_cache: dict[bool, MacroGraphResponse] = {}
        self._plan_compare_cache: PlanCompareResponse | None = None

        # SSE subscriber queues
        self._event_subscribers: set[asyncio.Queue[EventPayload]] = set()
        self._watcher_forward_task: asyncio.Task[None] | None = None
        self._watcher_queue: asyncio.Queue[TelemetryEvent] | None = None

    def _load_initial_plan(self) -> None:
        candidate_paths = [self.custom_plan_path, self.settings.plan_path]
        for p in candidate_paths:
            if p is not None and p.is_file():
                try:
                    self.plan = load_plan_file(p, catalog=self.catalog, missing_ok=True)
                    if self.plan is not None:
                        return
                except Exception as exc:
                    logger.warning("Ignoring invalid plan file %s: %s", p, exc)

    def _rebuild_server_api(self) -> None:
        url = self.db.get_setting("server_api_url") or self.settings.server_api_url
        fp = (
            self.db.get_setting("server_tls_fingerprint")
            or self.settings.server_tls_fingerprint
        )
        token = self.settings.resolve_server_api_token()
        if not url:
            self.server_api = None
            return

        def _persist_pin(new_fp: str) -> None:
            try:
                self.db.set_setting("server_tls_fingerprint", new_fp)
            except Exception as exc:
                logger.warning("Failed to persist pinned TLS fingerprint: %s", exc)

        try:
            self.server_api = DedicatedServerClient(
                base_url=str(url),
                api_token=token,
                tls_fingerprint=str(fp) if fp else None,
                on_pin_fingerprint=_persist_pin,
            )
        except ValueError as exc:
            logger.warning("Invalid SERVER_API_URL %r: %s", url, exc)
            self.server_api = None

    # ------------------------------------------------------------------
    # Lifecycle (FastAPI lifespan)
    # ------------------------------------------------------------------

    async def startup(self) -> None:
        """Start SMB polling watcher when SAVE_DIR exists and ingest latest snapshot."""
        save_dir = self.settings.save_dir
        if save_dir is not None and save_dir.is_dir():
            known_hashes = {s["save_hash"] for s in self.db.list_snapshots(limit=500)}
            poll_sec = int(
                self.db.get_setting("poll_interval_sec") or self.settings.poll_interval_sec
            )

            async def _on_new_save(candidate: SaveCandidate) -> int | None:
                snap_id = await asyncio.to_thread(
                    self.ingest_save,
                    candidate.staged_path,
                    filename=candidate.filename,
                )
                return snap_id

            self.watcher = SavWatcherProvider(
                save_dir=save_dir,
                staging_dir=self.staging_dir,
                poll_interval_sec=float(poll_sec),
                known_hashes=known_hashes,
                on_new_save=_on_new_save,
            )
            self._watcher_queue = self.watcher.subscribe()
            self._watcher_forward_task = asyncio.create_task(
                self._forward_watcher_events(), name="watcher-sse-forwarder"
            )
            # Initial synchronous-style poll on startup to load latest save if available
            await self.watcher.poll_once()
            await self.watcher.start()

        # If no save was ingested from save_dir, try loading most recent snapshot from DB
        if self.world is None:
            latest = self.db.get_latest_snapshot()
            if latest is not None:
                self.select_snapshot(int(latest["id"]))

        # Backfill migration 4 alert/topology history for active snapshot on upgrade
        if self.world is not None and self.active_snapshot_id is not None:
            self._backfill_snapshot_history_if_needed(self.active_snapshot_id)

    async def shutdown(self) -> None:
        """Stop watcher and background forwarder tasks cleanly."""
        if self.watcher is not None:
            if self._watcher_queue is not None:
                self.watcher.unsubscribe(self._watcher_queue)
            await self.watcher.stop()
        if self._watcher_forward_task is not None:
            self._watcher_forward_task.cancel()
            try:
                await self._watcher_forward_task
            except asyncio.CancelledError:
                pass
            self._watcher_forward_task = None

    async def _forward_watcher_events(self) -> None:
        if self._watcher_queue is None:
            return
        while True:
            ev = await self._watcher_queue.get()
            payload = EventPayload(
                event_type=ev.event_type,
                timestamp=ev.timestamp,
                snapshot_id=ev.snapshot_id,
                save_hash=ev.save_hash,
                message=ev.message,
                data=dict(ev.data),
            )
            await self.broadcast_event(payload)

    # ------------------------------------------------------------------
    # SSE Event Broadcaster
    # ------------------------------------------------------------------

    def subscribe_events(self, maxsize: int = 64) -> asyncio.Queue[EventPayload]:
        q: asyncio.Queue[EventPayload] = asyncio.Queue(maxsize=maxsize)
        self._event_subscribers.add(q)
        return q

    def unsubscribe_events(self, queue: asyncio.Queue[EventPayload]) -> None:
        self._event_subscribers.discard(queue)

    async def broadcast_event(self, event: EventPayload) -> None:
        for q in list(self._event_subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def broadcast_event_sync(self, event: EventPayload) -> None:
        """Best-effort broadcast from synchronous code when an event loop is active."""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.broadcast_event(event))
        except RuntimeError:
            pass

    # ------------------------------------------------------------------
    # Cache Invalidation
    # ------------------------------------------------------------------

    def invalidate_analysis_cache(self) -> None:
        """Clear all derived analysis caches (e.g. after override, plan, or catalog change)."""
        self._buildings_cache = None
        self._factories_cache.clear()
        self._rail_graph_cache = None
        self._trains_cache = None
        self._power_cache = None
        self._balance_cache.clear()
        self._resources_cache = None
        self._alerts_cache.clear()
        self._macro_graph_cache.clear()
        self._plan_compare_cache = None

    # ------------------------------------------------------------------
    # Snapshot Ingestion & Selection
    # ------------------------------------------------------------------

    def _record_snapshot_path(self, snapshot_id: int, path: Path) -> None:
        path_map = dict(self.db.get_setting("snapshot_paths") or {})
        path_map[str(snapshot_id)] = str(path.resolve())
        self.db.set_setting("snapshot_paths", path_map)

    def _get_snapshot_path(self, snapshot_id: int) -> Path | None:
        path_map = self.db.get_setting("snapshot_paths") or {}
        raw = path_map.get(str(snapshot_id))
        if raw:
            p = Path(raw)
            if p.is_file():
                return p
        return None

    def _stage_save_readonly(self, src_path: Path, save_hash: str) -> Path:
        """Copy source save read-only to local staging_dir so active saves never touch source."""
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        staged = self.staging_dir / f"{save_hash}.sav"
        if not staged.is_file():
            with open(src_path, "rb") as src_fh, open(staged, "wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh, length=1024 * 1024)
        return staged

    def ingest_save(
        self,
        path: Path | str,
        *,
        filename: str | None = None,
        stage_copy: bool = True,
    ) -> int:
        """Parse a .sav file, persist snapshot + metrics to SQLite, and activate it."""
        src_path = Path(path)
        validation = validate_save_file(src_path, require_untouched_md5=False)
        if not validation.valid or validation.header is None:
            raise ValueError(
                f"Cannot ingest invalid save {src_path.name}: {validation.error}"
            )

        load_path = (
            self._stage_save_readonly(src_path, validation.actual_md5)
            if stage_copy
            else src_path
        )
        world = SaveWorld.from_file(load_path, cache_dir=self.settings.cache_dir)

        snap_id, _created = self.db.insert_snapshot(
            filename=filename or src_path.name,
            save_hash=world.md5_hex,
            save_timestamp=world.header.save_timestamp_iso,
            build_version=world.header.build_version,
            play_duration_sec=world.header.play_duration_seconds,
            is_edited_save=not world.md5_matches,
        )
        self._record_snapshot_path(snap_id, load_path)

        self.world = world
        self.active_snapshot_id = snap_id
        self.active_snapshot_meta = self.db.get_snapshot(snap_id)
        self.source_save_path = load_path
        self.invalidate_analysis_cache()

        # Run core observability analyses and persist snapshot metrics to SQLite
        # Compute factories first (with initial power pass) so power_res has real factory_ids
        factories_res = self.get_factories(hide_legacy=False)
        power_res = self.get_power()
        trains_res = self.get_trains()
        balance_res = self.get_balance(hide_legacy=False)
        alerts_res = self.get_alerts(hide_legacy=True, include_muted=False)

        # Persist power metrics
        self.db.save_power_metrics(
            snap_id,
            [
                {
                    "circuit_id": c.circuit_id,
                    "capacity_mw": c.capacity_mw,
                    "production_mw": c.production_mw,
                    "consumption_mw": c.consumption_mw,
                    "max_consumption_mw": c.max_consumption_mw,
                    "battery_pct": c.battery_pct,
                    "deficit_inferred": c.deficit_inferred,
                }
                for c in power_res.response.circuits
            ],
        )

        # Persist item metrics
        self.db.save_item_metrics(
            snap_id,
            [
                {
                    "item_class": row.item_class,
                    "max_prod": row.max_prod,
                    "live_prod": row.live_prod,
                    "max_cons": row.max_cons,
                    "live_cons": row.live_cons,
                    "rail_capacity": row.rail_capacity,
                    "sink_rate": row.sink_rate,
                    "stored_total": row.stored_total,
                }
                for row in balance_res.response.items
            ],
        )

        # Persist factory metrics when analysis/factories.py is available
        factory_count = 0
        if factories_res is not None:
            summaries = list(
                getattr(factories_res, "summaries", None)
                or getattr(factories_res, "factories", None)
                or []
            )
            factory_count = sum(
                1 for f in summaries if not bool(getattr(f, "is_legacy", False))
            )
            self.db.save_factory_metrics(
                snap_id,
                [
                    {
                        "factory_key": f.factory_id,
                        "name": f.name,
                        "is_legacy": f.is_legacy,
                        "machine_count": f.machine_count,
                        "active_machines": f.active_machines,
                        "avg_efficiency": f.avg_efficiency,
                        "health_status": f.health_status,
                        "inferred_flags": f.inferred_flags,
                        "power_mw": f.power_mw,
                        "outputs": [o.model_dump() for o in f.outputs],
                        "inputs": [i.model_dump() for i in f.inputs],
                    }
                    for f in summaries
                ],
            )

        # Persist train metrics (from trains_res or standalone domain extract)
        train_count = 0
        if trains_res is not None and getattr(trains_res, "trains", None) is not None:
            tr_list = trains_res.trains
            train_count = len(tr_list)
            self.db.save_train_metrics(
                snap_id,
                [
                    {
                        "train_id": t.train_id,
                        "train_name": t.name,
                        "loop_distance_m": t.loop_distance_m,
                        "est_loop_min": t.est_loop_min,
                        "total_load_delta_rate": t.total_load_delta_rate,
                        "total_unload_delta_rate": t.total_unload_delta_rate,
                        "max_car_fill_pct": t.max_car_fill_pct,
                        "issue_count": t.issue_count,
                        "stalled_inferred": t.stalled_inferred,
                        "stop_count": len(t.stops),
                    }
                    for t in tr_list
                ],
            )
            self.db.save_snapshot_train_runtime(
                snap_id, build_snapshot_train_runtime_rows(trains_res)
            )
            train_snap_payload = getattr(trains_res, "train_snapshots", None)
            if isinstance(train_snap_payload, dict):
                self._train_snapshots_by_id[snap_id] = train_snap_payload
                self.db.save_train_snapshot_payload(snap_id, train_snap_payload)
        else:
            raw_trains = extract_trains(world, include_inventories=False)
            train_count = len(raw_trains)
            self.db.save_train_metrics(
                snap_id,
                [
                    {
                        "train_id": t.actor_id,
                        "train_name": t.name,
                        "loop_distance_m": 0.0,
                        "est_loop_min": 0.0,
                        "total_load_delta_rate": None,
                        "total_unload_delta_rate": None,
                        "max_car_fill_pct": 0.0,
                        "issue_count": 1 if t.is_derailed else 0,
                        "stalled_inferred": False,
                        "stop_count": len(t.timetable.stops) if t.timetable else 0,
                    }
                    for t in raw_trains
                ],
            )

        # Persist snapshot alerts and factory topology for automatic fix verification
        alerts_all_res = self.get_alerts(hide_legacy=False, include_muted=True)
        self._persist_snapshot_history(
            snap_id,
            factories_res=factories_res,
            power_res=power_res,
            alerts_all_res=alerts_all_res,
        )

        self.db.update_snapshot_totals(
            snap_id,
            total_power_capacity_mw=power_res.response.total_capacity_mw,
            total_power_consumption_mw=power_res.response.total_consumption_mw,
            factory_count=factory_count,
            train_count=train_count,
            alert_count_critical=alerts_res.critical_count,
            alert_count_warning=alerts_res.warning_count,
        )
        self.active_snapshot_meta = self.db.get_snapshot(snap_id)

        self.broadcast_event_sync(
            EventPayload(
                event_type="snapshot_ingested",
                timestamp=datetime.now(timezone.utc).isoformat(),
                snapshot_id=snap_id,
                save_hash=world.md5_hex,
                message=f"Ingested {filename or src_path.name}",
                data={"filename": filename or src_path.name},
            )
        )
        return snap_id

    def activate_snapshot(self, snapshot_id: int) -> dict[str, Any]:
        """Switch active world to a previously ingested snapshot and clear derived caches."""
        meta = self.db.get_snapshot(snapshot_id)
        if meta is None:
            raise KeyError(f"Snapshot {snapshot_id} not found.")

        save_path = self._get_snapshot_path(snapshot_id)
        if save_path is None:
            fallback = self.staging_dir / f"{meta['save_hash']}.sav"
            if fallback.is_file():
                save_path = fallback
                self._record_snapshot_path(snapshot_id, save_path)
        if save_path is None or not save_path.is_file():
            raise FileNotFoundError(
                f"Staged save file for snapshot {snapshot_id} ({meta['filename']}) is unavailable."
            )

        world = SaveWorld.from_file(save_path, cache_dir=self.settings.cache_dir)
        self.world = world
        self.active_snapshot_id = int(snapshot_id)
        self.active_snapshot_meta = meta
        self.source_save_path = save_path
        self.invalidate_analysis_cache()
        self.prev_train_snapshot = self._resolve_prev_train_snapshot()

        self.broadcast_event_sync(
            EventPayload(
                event_type="snapshot_activated",
                timestamp=datetime.now(timezone.utc).isoformat(),
                snapshot_id=int(snapshot_id),
                save_hash=world.md5_hex,
                message=f"Activated snapshot #{snapshot_id} ({meta['filename']})",
                data={"filename": meta["filename"], "snapshot_id": int(snapshot_id)},
            )
        )
        return meta

    def _resolve_prev_train_snapshot(self) -> dict[str, Any] | None:
        """Resolve the chronologically preceding snapshot's train_snapshots payload."""
        if self.world is None:
            return None
        cur_play = int(self.world.header.play_duration_seconds)
        payload = self.db.get_previous_train_snapshot_payload(
            cur_play, exclude_snapshot_id=self.active_snapshot_id
        )
        if payload is not None:
            return payload
        best_play = -1
        best_payload: dict[str, Any] | None = None
        for sid, snap in self._train_snapshots_by_id.items():
            if self.active_snapshot_id is not None and int(sid) == int(self.active_snapshot_id):
                continue
            p_sec = int(snap.get("play_duration_sec", -1))
            if 0 <= p_sec < cur_play and p_sec > best_play:
                best_play = p_sec
                best_payload = snap
        return best_payload

    def _persist_snapshot_history(
        self,
        snapshot_id: int,
        *,
        factories_res: Any | None,
        power_res: PowerAnalysisResult | None,
        alerts_all_res: AlertListResponse,
    ) -> None:
        """Persist snapshot_alerts and snapshot_factory_topology rows for a snapshot."""
        alert_rows = build_snapshot_alert_rows(
            alerts_all_res,
            factories_res=factories_res,
            power_res=power_res,
        )
        self.db.save_snapshot_alerts(snapshot_id, alert_rows)
        topo_rows = build_snapshot_topology_rows(factories_res, power_res=power_res)
        self.db.save_snapshot_factory_topology(snapshot_id, topo_rows)

    def _backfill_snapshot_history_if_needed(self, snapshot_id: int) -> bool:
        """Populate snapshot_alerts, snapshot_factory_topology, and snapshot_train_runtime if missing."""
        if self.world is None:
            return False
        existing_topo = self.db.get_topology_for_snapshots([snapshot_id]).get(snapshot_id, {})
        existing_alerts = self.db.get_snapshot_alerts(snapshot_id)
        existing_train_rt = self.db.get_snapshot_train_runtime(snapshot_id)
        meta = self.db.get_snapshot(snapshot_id) or {}
        needs_topo = (not existing_topo) and (int(meta.get("factory_count", 0)) > 0 or not existing_alerts)
        needs_alerts = (not existing_alerts) and (
            int(meta.get("alert_count_critical", 0)) > 0
            or int(meta.get("alert_count_warning", 0)) > 0
            or needs_topo
        )
        needs_train_rt = (not existing_train_rt) and int(meta.get("train_count", 0)) > 0
        if not needs_topo and not needs_alerts and not needs_train_rt:
            return False
        if needs_topo or needs_alerts:
            power_res = self.get_power()
            factories_res = self.get_factories(hide_legacy=False)
            alerts_all_res = self.get_alerts(hide_legacy=False, include_muted=True)
            self._persist_snapshot_history(
                snapshot_id,
                factories_res=factories_res,
                power_res=power_res,
                alerts_all_res=alerts_all_res,
            )
        if needs_train_rt:
            trains_res = self.get_trains()
            rt_rows = build_snapshot_train_runtime_rows(trains_res)
            if rt_rows:
                self.db.save_snapshot_train_runtime(snapshot_id, rt_rows)
        return True

    def select_snapshot(self, snapshot_id: int) -> bool:
        """Activate a previously ingested snapshot by ID if its staged .sav is available."""
        meta = self.db.get_snapshot(snapshot_id)
        if meta is None:
            return False
        sav_path = self._get_snapshot_path(snapshot_id)
        if sav_path is None:
            candidate = self.staging_dir / f"{meta['save_hash']}.sav"
            if candidate.is_file():
                sav_path = candidate
        if sav_path is None or not sav_path.is_file():
            self.active_snapshot_id = snapshot_id
            self.active_snapshot_meta = meta
            return False

        self.world = SaveWorld.from_file(sav_path, cache_dir=self.settings.cache_dir)
        self.active_snapshot_id = snapshot_id
        self.active_snapshot_meta = meta
        self.source_save_path = sav_path
        self.invalidate_analysis_cache()
        self._backfill_snapshot_history_if_needed(snapshot_id)
        return True

    # ------------------------------------------------------------------
    # Cached Analysis Accessors (lazy sibling imports)
    # ------------------------------------------------------------------

    def _get_buildings(self) -> list[FactoryBuildingData]:
        if self.world is None:
            return []
        if self._buildings_cache is None:
            self._buildings_cache = extract_factory_buildings(
                self.world, include_inventories=True
            )
        return self._buildings_cache

    @property
    def active_save_hash(self) -> str:
        if self.world is not None:
            return self.world.md5_hex
        if self.active_snapshot_meta:
            return str(self.active_snapshot_meta.get("save_hash", ""))
        return ""

    def get_power(self) -> PowerAnalysisResult:
        if self._power_cache is None:
            if self.world is None:
                from app.schemas import PowerGridResponse

                return PowerAnalysisResult(
                    response=PowerGridResponse(
                        snapshot_id=self.active_snapshot_id or 0,
                        save_hash=self.active_save_hash,
                        total_capacity_mw=0.0,
                        total_production_mw=0.0,
                        total_consumption_mw=0.0,
                        total_max_consumption_mw=0.0,
                        total_battery_stored_mwh=0.0,
                        total_battery_capacity_mwh=0.0,
                        circuits=[],
                    )
                )
            self._power_cache = analyze_power(
                self.world,
                self.catalog,
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                factories_result=self._factories_cache.get(False),
                buildings=self._get_buildings(),
            )
            if False not in self._factories_cache and not self._resolving_power_factories:
                self._resolving_power_factories = True
                try:
                    self.get_factories(hide_legacy=False)
                finally:
                    self._resolving_power_factories = False
        return self._power_cache

    def get_factories(self, *, hide_legacy: bool = False) -> Any | None:
        if self.world is None:
            return None
        if hide_legacy in self._factories_cache:
            return self._factories_cache[hide_legacy]
        analyze_fn = _try_import_attr("app.analysis.factories", "analyze_factories")
        if analyze_fn is None:
            return None
        overrides = self.db.list_factory_overrides()
        prev_flag = self._resolving_power_factories
        self._resolving_power_factories = True
        try:
            power_res = self.get_power()
        finally:
            self._resolving_power_factories = prev_flag
        primary_cap_mw = max(
            (float(c.capacity_mw) for c in power_res.response.circuits),
            default=0.0,
        )
        power_ctx = {
            "unpowered_actor_ids": power_res.unpowered_actor_ids,
            "unpowered_machine_ids": power_res.unpowered_actor_ids,
            "actor_to_circuit": power_res.actor_to_circuit,
            "machine_power_mw": power_res.machine_power_mw,
            "primary_grid_capacity_mw": primary_cap_mw,
        }
        belt_cut = float(self.db.get_setting("belt_cut_threshold_m") or 120.0)
        try:
            result = analyze_fn(
                self.world,
                self.catalog,
                overrides=overrides,
                hide_legacy=hide_legacy,
                power_circuits=power_ctx,
                belt_cut_threshold_m=belt_cut,
            )
        except TypeError:
            try:
                result = analyze_fn(
                    self.world,
                    self.catalog,
                    overrides=overrides,
                    hide_legacy=hide_legacy,
                    power_circuits=power_ctx,
                )
            except TypeError:
                result = analyze_fn(self.world, self.catalog, overrides)
        self._factories_cache[hide_legacy] = result
        if hide_legacy is False:
            # Refresh power analysis with factory attribution so top_consumers and
            # starved_generators always carry real factory_ids.
            self._power_cache = analyze_power(
                self.world,
                self.catalog,
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                factories_result=result,
                buildings=self._get_buildings(),
            )
        return result

    def get_factory_analysis(self, *, hide_legacy: bool = False) -> Any | None:
        return self.get_factories(hide_legacy=hide_legacy)

    def get_rail_graph(self) -> Any | None:
        if self.world is None:
            return None
        if self._rail_graph_cache is not None:
            return self._rail_graph_cache
        build_fn = _try_import_attr("app.analysis.rail_graph", "build_rail_graph")
        if build_fn is None:
            return None
        try:
            self._rail_graph_cache = build_fn(
                self.world,
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
            )
        except TypeError:
            self._rail_graph_cache = build_fn(self.world)
        return self._rail_graph_cache

    def _load_train_runtime_history_by_train(self) -> dict[str, list[dict[str, Any]]]:
        """Load earlier snapshot_train_runtime rows grouped by train_id for looping checks."""
        if self.world is None:
            return {}
        active_id = self.active_snapshot_id
        current_play = int(self.world.header.play_duration_seconds)
        rows = self.db.get_train_runtime_history(train_id=None, limit=50)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            if active_id is not None and int(row["snapshot_id"]) == int(active_id):
                continue
            if int(row.get("play_duration_sec", current_play)) >= current_play:
                continue
            grouped.setdefault(str(row["train_id"]), []).append(row)
        return grouped

    def get_trains(self) -> Any | None:
        if self.world is None:
            return None
        if self._trains_cache is not None:
            return self._trains_cache
        analyze_fn = _try_import_attr("app.analysis.trains", "analyze_trains")
        rail_graph = self.get_rail_graph()
        if analyze_fn is None or rail_graph is None:
            return None
        factories_res = self.get_factories(hide_legacy=False)
        runtime_history = self._load_train_runtime_history_by_train()
        prev_snap = self._resolve_prev_train_snapshot()
        self.prev_train_snapshot = prev_snap
        try:
            self._trains_cache = analyze_fn(
                self.world,
                self.catalog,
                rail_graph,
                factories_result=factories_res,
                prev_train_snapshot=prev_snap,
                train_runtime_history=runtime_history,
                snapshot_id=self.active_snapshot_id or 0,
            )
        except TypeError:
            try:
                self._trains_cache = analyze_fn(
                    self.world,
                    self.catalog,
                    rail_graph,
                    factories_result=factories_res,
                    train_runtime_history=runtime_history,
                    snapshot_id=self.active_snapshot_id or 0,
                )
            except TypeError:
                try:
                    self._trains_cache = analyze_fn(
                        self.world,
                        self.catalog,
                        rail_graph,
                        factories_result=factories_res,
                        snapshot_id=self.active_snapshot_id or 0,
                    )
                except TypeError:
                    self._trains_cache = analyze_fn(self.world, self.catalog, rail_graph)
        if (
            self._trains_cache is not None
            and self.active_snapshot_id is not None
            and isinstance(getattr(self._trains_cache, "train_snapshots", None), dict)
        ):
            self._train_snapshots_by_id[self.active_snapshot_id] = (
                self._trains_cache.train_snapshots
            )
        return self._trains_cache

    def get_rail_diagnostics(self) -> RailDiagnosticsResponse:
        if self.world is None:
            return RailDiagnosticsResponse(
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                total_tracks=0,
                total_length_m=0.0,
                block_signals=0,
                path_signals=0,
                bidirectional_pairs=0,
                stations_count=0,
                issues=[],
                segments=[],
                missing_switch_controls=[],
            )
        rg = self.get_rail_graph()
        # Ensure trains & factories are analyzed so switch blast radius is populated
        self.get_trains()
        if rg is not None and hasattr(rg, "get_diagnostics"):
            diag = rg.get_diagnostics()
            if isinstance(diag, RailDiagnosticsResponse):
                return diag.model_copy(
                    update={
                        "snapshot_id": self.active_snapshot_id or diag.snapshot_id,
                        "save_hash": self.active_save_hash or diag.save_hash,
                    }
                )
        # Fallback basic summary directly from domain_extract
        tracks = extract_rail_tracks(self.world)
        signals = extract_rail_signals(self.world)
        stations = extract_train_stations(self.world)
        return RailDiagnosticsResponse(
            snapshot_id=self.active_snapshot_id or 0,
            save_hash=self.active_save_hash,
            total_tracks=len(tracks),
            total_length_m=0.0,
            block_signals=sum(1 for s in signals if not s.is_path_signal),
            path_signals=sum(1 for s in signals if s.is_path_signal),
            bidirectional_pairs=sum(1 for s in signals if s.is_bidirectional) // 2,
            stations_count=len(stations),
            issues=[],
            segments=[],
            missing_switch_controls=[],
        )

    def get_missing_switch_controls(self) -> list[MissingSwitchControlDetail]:
        """Return detected missing railroad switch controls for the active snapshot."""
        return list(self.get_rail_diagnostics().missing_switch_controls)

    def get_resources(self) -> ResourcesAuditResponse:
        if self.world is None:
            return ResourcesAuditResponse(
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                total_nodes=0,
                tapped_nodes=0,
                unmapped_purity_count=0,
                summary_by_resource=[],
                nodes=[],
            )
        if self._resources_cache is None:
            factories_res = self.get_factories(hide_legacy=False)
            try:
                self._resources_cache = analyze_resources(
                    self.world,
                    self.catalog,
                    snapshot_id=self.active_snapshot_id or 0,
                    save_hash=self.active_save_hash,
                    lookup=self.resource_node_lookup,
                    buildings=self._get_buildings(),
                    factories_result=factories_res,
                )
            except TypeError:
                self._resources_cache = analyze_resources(
                    self.world,
                    self.catalog,
                    snapshot_id=self.active_snapshot_id or 0,
                    save_hash=self.active_save_hash,
                    lookup=self.resource_node_lookup,
                    buildings=self._get_buildings(),
                )
        return self._resources_cache

    def get_balance(self, *, hide_legacy: bool = False) -> BalanceAnalysisResult:
        if self.world is None:
            from app.schemas import BalanceSheetResponse

            return BalanceAnalysisResult(
                response=BalanceSheetResponse(
                    snapshot_id=self.active_snapshot_id or 0,
                    save_hash=self.active_save_hash,
                    hide_legacy=hide_legacy,
                    items=[],
                ),
                locations_by_item={},
            )
        if hide_legacy not in self._balance_cache:
            self._balance_cache[hide_legacy] = analyze_balance(
                self.world,
                self.catalog,
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                hide_legacy=hide_legacy,
                factories_result=self.get_factories(hide_legacy=False),
                trains_result=self.get_trains(),
                resources_result=self.get_resources(),
                buildings=self._get_buildings(),
            )
        return self._balance_cache[hide_legacy]

    def get_macro_graph(self, *, hide_legacy: bool = False) -> MacroGraphResponse:
        if self.world is None:
            return MacroGraphResponse(
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                hide_legacy=hide_legacy,
                nodes=[],
                edges=[],
            )
        if hide_legacy not in self._macro_graph_cache:
            self._macro_graph_cache[hide_legacy] = build_macro_graph(
                self.world,
                self.catalog,
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                hide_legacy=hide_legacy,
                factories_result=self.get_factories(hide_legacy=False),
                trains_result=self.get_trains(),
            )
        return self._macro_graph_cache[hide_legacy]

    def get_alerts(
        self, *, hide_legacy: bool = True, include_muted: bool = False
    ) -> AlertListResponse:
        if self.world is None:
            return AlertListResponse(
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                hide_legacy=hide_legacy,
                include_muted=include_muted,
                critical_count=0,
                warning_count=0,
                info_count=0,
                alerts=[],
            )
        key = (hide_legacy, include_muted)
        if key not in self._alerts_cache:
            self._alerts_cache[key] = analyze_alerts(
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                hide_legacy=hide_legacy,
                include_muted=include_muted,
                power_result=self.get_power(),
                factories_result=self.get_factories(hide_legacy=False),
                trains_result=self.get_trains(),
                rail_diagnostics=self.get_rail_diagnostics(),
                db=self.db,
            )
        return self._alerts_cache[key]

    def get_plan_compare(self) -> PlanCompareResponse:
        if self._plan_compare_cache is None:
            self._plan_compare_cache = compare_plan(
                self.plan,
                self.catalog,
                snapshot_id=self.active_snapshot_id or 0,
                save_hash=self.active_save_hash,
                factories_result=self.get_factories(hide_legacy=False),
                trains_result=self.get_trains(),
                balance_result=self.get_balance(hide_legacy=False) if self.world else None,
                overrides=self.db.list_factory_overrides(),
            )
        return self._plan_compare_cache

    # Direct property aliases matching the shared runtime contract
    @property
    def factories(self) -> Any | None:
        return self.get_factories(hide_legacy=False)

    @factories.setter
    def factories(self, value: Any) -> None:
        self._factories_cache[False] = value

    @property
    def rail_graph(self) -> Any | None:
        return self.get_rail_graph()

    @rail_graph.setter
    def rail_graph(self, value: Any) -> None:
        self._rail_graph_cache = value

    @property
    def trains(self) -> Any | None:
        return self.get_trains()

    @trains.setter
    def trains(self, value: Any) -> None:
        self._trains_cache = value

    @property
    def power(self) -> PowerAnalysisResult:
        return self.get_power()

    @property
    def balance(self) -> BalanceAnalysisResult:
        return self.get_balance(hide_legacy=False)

    @property
    def resources(self) -> ResourcesAuditResponse:
        return self.get_resources()

    @property
    def alerts(self) -> AlertListResponse:
        return self.get_alerts(hide_legacy=True, include_muted=False)

    # ------------------------------------------------------------------
    # Terrain Calibration & Settings Persistence Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _official_terrain_bounds() -> dict[str, Vec2M]:
        return {
            "p1_img": Vec2M(x=0.0, y=0.0),
            "p1_world_m": Vec2M(x=-3246.0, y=-3750.0),
            "p2_img": Vec2M(x=1.0, y=1.0),
            "p2_world_m": Vec2M(x=4253.0, y=3750.0),
        }

    @staticmethod
    def _has_valid_bounds(cal: TerrainCalibration) -> bool:
        return (
            abs(cal.p2_img.x - cal.p1_img.x) > 1e-6
            and abs(cal.p2_img.y - cal.p1_img.y) > 1e-6
            and abs(cal.p2_world_m.x - cal.p1_world_m.x) > 1e-3
            and abs(cal.p2_world_m.y - cal.p1_world_m.y) > 1e-3
        )

    def get_terrain_calibration(self) -> TerrainCalibration:
        raw = self.db.get_setting("terrain_calibration")
        has_file = self.terrain_image_path.is_file()
        auto_url: str | None = None
        mtime_ms: int | None = None
        if has_file:
            mtime_ms = int(self.terrain_image_path.stat().st_mtime * 1000)
            auto_url = f"/api/settings/terrain-map/image?v={mtime_ms}"

        if isinstance(raw, dict):
            try:
                cal = TerrainCalibration.model_validate(raw)
                if (
                    cal.image_url
                    and cal.image_url.startswith("/api/settings/terrain-map/image")
                    and not has_file
                ):
                    return cal.model_copy(update={"image_url": None})

                if has_file and auto_url is not None:
                    # Auto-discover terrain_map.png when not explicitly disabled or when image_url is missing
                    explicitly_disabled = raw.get("enabled") is False
                    updates: dict[str, Any] = {}
                    if not cal.image_url and not explicitly_disabled:
                        updates["enabled"] = True
                        updates["image_url"] = auto_url
                        if not self._has_valid_bounds(cal):
                            updates.update(self._official_terrain_bounds())
                    elif (
                        cal.image_url
                        and cal.image_url.startswith("/api/settings/terrain-map/image?v=")
                        and mtime_ms is not None
                    ):
                        try:
                            saved_v = int(cal.image_url.split("?v=", 1)[1].split("&", 1)[0])
                        except ValueError:
                            saved_v = 0
                        if mtime_ms > saved_v:
                            updates["image_url"] = auto_url
                    if updates:
                        return cal.model_copy(update=updates)
                return cal
            except Exception:
                pass

        return TerrainCalibration(
            enabled=True,
            image_url=auto_url,
            **self._official_terrain_bounds(),
        )

    def set_terrain_calibration(self, cal: TerrainCalibration) -> TerrainCalibration:
        self.db.set_setting("terrain_calibration", cal.model_dump())
        return cal


_RUNTIME_SINGLETON: AppRuntime | None = None


def get_runtime() -> AppRuntime:
    """Return the process-wide AppRuntime singleton."""
    global _RUNTIME_SINGLETON
    if _RUNTIME_SINGLETON is None:
        _RUNTIME_SINGLETON = AppRuntime()
    return _RUNTIME_SINGLETON


def set_runtime(runtime: AppRuntime | None) -> None:
    """Replace the global AppRuntime singleton (primarily for isolated tests)."""
    global _RUNTIME_SINGLETON
    _RUNTIME_SINGLETON = runtime


def reset_runtime() -> None:
    """Reset the global AppRuntime singleton."""
    global _RUNTIME_SINGLETON
    _RUNTIME_SINGLETON = None
