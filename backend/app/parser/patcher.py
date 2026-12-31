"""Surgical `.sav` patcher with safety guards and mandatory round-trip verification.

Public API contract (consumed by `backend/app/api/routes_trains.py`):
- `preview_patches(world, catalog, req, *, latest_snapshot_id=None, base_save_timestamp=None) -> PatchPreviewResponse`
- `export_patched_save(world, catalog, req, *, exports_dir, source_save_path, latest_snapshot_id=None, base_save_timestamp=None) -> PatchExportResponse`

Supported operations (`schemas.PatchOperation`):
- `set_timetable`: reorder/add/remove stops, Load/Unload/FGNoneDescriptor filters,
  all 6 TrainDockingRuleSet fields always serialized (DockForDuration as FloatProperty),
  automatic `mCurrentStop` remapping to the train's previous target station.
- `clone_timetable`: clone stops only onto trains that already own an FGRailroadTimeTable.
- `flip_platform_mode`: corrected mIsInLoadMode default (LOAD = omit tag; UNLOAD = write
  BoolProperty with 0x10 clear); strictly blocks Build_TrainDockingStationLiquid_C flips.
- `rename_train`: preserves FText flags=2, historyType=255; supports inserting absent mTrainName.
- `rename_station`: updates FGTrainStationIdentifier.mStationName preserving flags=18, historyType=255.
- `set_self_driving`: toggles BP_Train_C.mIsSelfDrivingEnabled.

Safety invariants:
- Never writes under `/mnt/unraid/` or `/mnt/c/`.
- Enforces MAX_STOPS = 100 and validates Station refs against FGRailroadSubsystem.
- Blocks edits touching docked trains (mDockingLocomotive) or docked platforms
  (mHasDockedActor / mIsLoadUnloading) unless `req.allow_docked_override=True`.
- Flags `snapshot_drifted` when `latest_snapshot_id != req.source_snapshot_id`.
- Leaves SaveDataHash unmodified (Option A) and updates SaveName to output_save_name.
- Every export writes `original_backup.sav`, `patched_<timestamp>.sav`, and
  `diff_manifest.json` under a timestamped folder in `exports_dir`, then runs
  mandatory round-trip + SHA-256 untouched-object + semantic verification; deletes
  the candidate patched file on any failure.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.infra.catalog import GameCatalog
from app.schemas import (
    PatchDiffItem,
    PatchExportRequest,
    PatchExportResponse,
    PatchOpCloneTimetable,
    PatchOpFlipPlatformMode,
    PatchOpRenameStation,
    PatchOpRenameTrain,
    PatchOpSetSelfDriving,
    PatchOpSetTimetable,
    PatchOperation,
    PatchPreviewRequest,
    PatchPreviewResponse,
    PatchVerificationCheck,
    TimetableStopDetail,
)

from .domain_extract import (
    DockingRuleSetData,
    RailroadSubsystemData,
    TimetableData,
    TimetableStopData,
    TrainData,
    TrainPlatformData,
    TrainStationData,
    extract_railroad_subsystem,
    extract_timetables,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
    short_class_name,
)
from .reader import ObjRef
from .save_model import SaveWorld
from .writer import (
    FTEXT_HISTORY_NONE,
    STATION_NAME_FTEXT_FLAGS,
    TRAIN_NAME_FTEXT_FLAGS,
    normalize_docking_definition,
    rebuild_object_payload,
    write_bool_property,
    write_int_property,
    write_mstops_property,
    write_patched_sav_file,
    write_text_property,
)

MAX_STOPS = 100

FG_NONE_DESCRIPTOR_PATH = "/Script/FactoryGame.FGNoneDescriptor"
DESC_NONE_BLUEPRINT_PATH = "/Game/FactoryGame/Resource/FilteringRules/Desc_None.Desc_None_C"

SPECIAL_FILTER_DESCRIPTORS: dict[str, str] = {
    FG_NONE_DESCRIPTOR_PATH: FG_NONE_DESCRIPTOR_PATH,
    "FGNoneDescriptor": FG_NONE_DESCRIPTOR_PATH,
    DESC_NONE_BLUEPRINT_PATH: DESC_NONE_BLUEPRINT_PATH,
    "Desc_None_C": DESC_NONE_BLUEPRINT_PATH,
    "/Script/FactoryGame.FGWildCardDescriptor": "/Script/FactoryGame.FGWildCardDescriptor",
    "FGWildCardDescriptor": "/Script/FactoryGame.FGWildCardDescriptor",
    "/Game/FactoryGame/Resource/FilteringRules/Desc_Wildcard.Desc_Wildcard_C": (
        "/Game/FactoryGame/Resource/FilteringRules/Desc_Wildcard.Desc_Wildcard_C"
    ),
    "Desc_Wildcard_C": "/Game/FactoryGame/Resource/FilteringRules/Desc_Wildcard.Desc_Wildcard_C",
    "/Script/FactoryGame.FGAnyUndefinedDescriptor": "/Script/FactoryGame.FGAnyUndefinedDescriptor",
    "FGAnyUndefinedDescriptor": "/Script/FactoryGame.FGAnyUndefinedDescriptor",
    "/Game/FactoryGame/Resource/FilteringRules/Desc_AnyUndefined.Desc_AnyUndefined_C": (
        "/Game/FactoryGame/Resource/FilteringRules/Desc_AnyUndefined.Desc_AnyUndefined_C"
    ),
    "Desc_AnyUndefined_C": (
        "/Game/FactoryGame/Resource/FilteringRules/Desc_AnyUndefined.Desc_AnyUndefined_C"
    ),
    "/Script/FactoryGame.FGOverflowDescriptor": "/Script/FactoryGame.FGOverflowDescriptor",
    "FGOverflowDescriptor": "/Script/FactoryGame.FGOverflowDescriptor",
    "/Game/FactoryGame/Resource/FilteringRules/Desc_Overflow.Desc_Overflow_C": (
        "/Game/FactoryGame/Resource/FilteringRules/Desc_Overflow.Desc_Overflow_C"
    ),
    "Desc_Overflow_C": "/Game/FactoryGame/Resource/FilteringRules/Desc_Overflow.Desc_Overflow_C",
}

FORBIDDEN_WRITE_PREFIXES: tuple[Path, ...] = (
    Path("/mnt/unraid"),
    Path("/mnt/c"),
)

_UE_ASSET_PATH_RE = re.compile(rb"/Game/FactoryGame/[A-Za-z0-9_/]+\.[A-Za-z0-9_]+_C")


class PatchError(ValueError):
    """Base error raised by the surgical `.sav` patcher."""


class PatchBlockedError(PatchError):
    """Raised when a patch operation violates safety or validation guards."""

    def __init__(self, message: str, *, blocking_errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.blocking_errors = blocking_errors or [message]


class PatchVerificationError(PatchError):
    """Raised when mandatory round-trip or semantic verification fails on an export."""

    def __init__(
        self,
        message: str,
        *,
        checks: list[PatchVerificationCheck] | None = None,
    ) -> None:
        super().__init__(message)
        self.checks = checks or []


# ---------------------------------------------------------------------------
# Internal planning & state structures
# ---------------------------------------------------------------------------


@dataclass
class _ObjectPropEdits:
    replace_props: dict[str, bytes] = field(default_factory=dict)
    delete_props: set[str] = field(default_factory=set)


@dataclass
class _ExpectedTimetableMutation:
    timetable_actor_id: str
    train_actor_id: str
    expected_current_stop: int
    expected_stops: list[tuple[str, DockingRuleSetData]]


@dataclass
class _ExpectedPlatformMutation:
    platform_actor_id: str
    expected_is_load_mode: bool


@dataclass
class _ExpectedTrainNameMutation:
    train_actor_id: str
    expected_name: str
    expected_flags: int


@dataclass
class _ExpectedStationNameMutation:
    station_identifier_path: str
    station_actor_id: str
    expected_name: str
    expected_flags: int


@dataclass
class _ExpectedSelfDrivingMutation:
    train_actor_id: str
    expected_enabled: bool


@dataclass
class _CompiledPatchPlan:
    preview: PatchPreviewResponse
    modified_payloads: dict[int, bytes]
    expected_timetables: dict[str, _ExpectedTimetableMutation]
    expected_platforms: dict[str, _ExpectedPlatformMutation]
    expected_train_names: dict[str, _ExpectedTrainNameMutation]
    expected_station_names: dict[str, _ExpectedStationNameMutation]
    expected_self_driving: dict[str, _ExpectedSelfDrivingMutation]


class _WorldPatchContext:
    """Extracted rail/station/platform lookup tables for validating and compiling patches."""

    def __init__(self, world: SaveWorld, catalog: GameCatalog) -> None:
        self.world = world
        self.catalog = catalog
        self.railroad_sub: RailroadSubsystemData | None = extract_railroad_subsystem(world)
        self.platforms: list[TrainPlatformData] = extract_train_platforms(
            world, include_inventories=False
        )
        self.stations: list[TrainStationData] = extract_train_stations(
            world, platforms=self.platforms
        )
        self.trains: list[TrainData] = extract_trains(world, include_inventories=False)

        # Lookup maps supporting full actor_id or short instance suffix
        self.train_by_id: dict[str, TrainData] = {}
        for tr in self.trains:
            self.train_by_id[tr.actor_id] = tr
            self.train_by_id[short_class_name(tr.actor_id)] = tr

        self.station_by_id: dict[str, TrainStationData] = {}
        self.station_by_ident: dict[str, TrainStationData] = {}
        for st in self.stations:
            self.station_by_id[st.actor_id] = st
            self.station_by_id[short_class_name(st.actor_id)] = st
            if st.identifier_path:
                self.station_by_id[st.identifier_path] = st
                self.station_by_id[short_class_name(st.identifier_path)] = st
                self.station_by_ident[st.identifier_path] = st

        self.platform_by_id: dict[str, TrainPlatformData] = {}
        for pl in self.platforms:
            self.platform_by_id[pl.actor_id] = pl
            self.platform_by_id[short_class_name(pl.actor_id)] = pl

        # Valid station identifiers registered in FGRailroadSubsystem & present in world
        ident_in_world = {
            world.index.objects[idx].instance_name
            for idx in world.indices_for_class("FGTrainStationIdentifier")
        }
        if self.railroad_sub is not None and self.railroad_sub.train_station_identifiers:
            self.valid_station_identifiers: set[str] = (
                set(self.railroad_sub.train_station_identifiers) & ident_in_world
            )
        else:
            self.valid_station_identifiers = ident_in_world

        # Docked trains: any train with a vehicle referenced by a station's mDockingLocomotive
        # or a platform's mDockedRailroadVehicle
        veh_to_train: dict[str, str] = {}
        for tr in self.trains:
            for veh in tr.vehicles:
                veh_to_train[veh.actor_id] = tr.actor_id
            if tr.first_vehicle:
                veh_to_train.setdefault(tr.first_vehicle, tr.actor_id)
            if tr.last_vehicle:
                veh_to_train.setdefault(tr.last_vehicle, tr.actor_id)

        self.docked_train_reasons: dict[str, list[str]] = {}
        for st in self.stations:
            if st.docking_locomotive:
                tid = veh_to_train.get(st.docking_locomotive)
                if tid:
                    self.docked_train_reasons.setdefault(tid, []).append(
                        f"station {st.name!r} mDockingLocomotive={short_class_name(st.docking_locomotive)}"
                    )
        for pl in self.platforms:
            if pl.docked_railroad_vehicle and (pl.has_docked_actor or pl.is_load_unloading):
                tid = veh_to_train.get(pl.docked_railroad_vehicle)
                if tid:
                    self.docked_train_reasons.setdefault(tid, []).append(
                        f"platform {short_class_name(pl.actor_id)} has docked vehicle"
                    )

        # Lazy UE full asset path lookup for short item class names (e.g. Desc_IronIngot_C)
        self._ue_item_paths: dict[str, str] | None = None

    def resolve_train(self, train_id: str) -> TrainData | None:
        return self.train_by_id.get(train_id) or self.train_by_id.get(short_class_name(train_id))

    def resolve_station(self, station_id: str) -> TrainStationData | None:
        return self.station_by_id.get(station_id) or self.station_by_id.get(
            short_class_name(station_id)
        )

    def resolve_platform(self, platform_id: str) -> TrainPlatformData | None:
        return self.platform_by_id.get(platform_id) or self.platform_by_id.get(
            short_class_name(platform_id)
        )

    def _get_ue_item_paths(self) -> dict[str, str]:
        if self._ue_item_paths is not None:
            return self._ue_item_paths
        mapping: dict[str, str] = {}
        for m in _UE_ASSET_PATH_RE.findall(self.world.body):
            full_path = m.decode("ascii")
            short = short_class_name(full_path)
            if short not in mapping:
                mapping[short] = full_path
        self._ue_item_paths = mapping
        return mapping

    def resolve_filter_descriptor(self, raw_descriptor: str) -> str:
        """Resolve and validate a filter descriptor path or item name.

        Accepts:
        - Special filter descriptors (FGNoneDescriptor, Desc_None_C, Wildcard, etc.)
        - Full UE paths (`/Game/...` or `/Script/...`) validated against catalog/specials
        - Catalog ClassName, short name, or exact display name (resolved to UE path)
        """
        token = raw_descriptor.strip()
        if not token:
            raise ValueError("Empty filter descriptor is not allowed.")

        if token in SPECIAL_FILTER_DESCRIPTORS:
            return SPECIAL_FILTER_DESCRIPTORS[token]

        # Full UE asset/script path provided directly
        if token.startswith("/Game/") or token.startswith("/Script/"):
            short = short_class_name(token)
            if short in SPECIAL_FILTER_DESCRIPTORS:
                return token
            # Validate against catalog items (or known save item paths)
            try:
                self.catalog.resolve_item(short)
                return token
            except ValueError:
                if short in self._get_ue_item_paths():
                    return token
                raise ValueError(
                    f"Unknown filter descriptor {raw_descriptor!r}: {short!r} not in 1.2.6 catalog."
                )

        # Short class name or display name: resolve through catalog then map to UE asset path
        canonical_cls = self.catalog.resolve_item(token)
        ue_paths = self._get_ue_item_paths()
        if canonical_cls in ue_paths:
            return ue_paths[canonical_cls]
        raise ValueError(
            f"Cannot map catalog item {canonical_cls!r} to a full UE asset path in this save; "
            f"provide its full /Game/... asset path."
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assert_safe_export_path(path: Path) -> None:
    """Enforce hard safety invariant: NEVER write under /mnt/unraid/ or /mnt/c/."""
    resolved = path.resolve()
    for forbidden in FORBIDDEN_WRITE_PREFIXES:
        try:
            resolved.relative_to(forbidden)
        except ValueError:
            continue
        raise PatchBlockedError(
            f"Refusing to write inside forbidden mount {forbidden}: {resolved}"
        )


def _compute_rollback_window_sec(
    world: SaveWorld,
    base_save_timestamp: str | None = None,
) -> int:
    """Compute elapsed seconds since the base save timestamp."""
    now = datetime.now(timezone.utc)
    base_dt: datetime | None = None
    if base_save_timestamp:
        try:
            parsed = datetime.fromisoformat(base_save_timestamp.replace("Z", "+00:00"))
            base_dt = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            base_dt = None
    if base_dt is None:
        try:
            base_dt = world.header.save_datetime_utc
        except Exception:
            return 0
    delta = int((now - base_dt).total_seconds())
    return max(0, delta)


def _remap_current_stop(
    old_stops: list[TimetableStopData],
    old_current_stop: int,
    new_station_paths: list[str],
) -> tuple[int, str | None]:
    """Remap mCurrentStop to the new index of the train's previous target station.

    Returns (new_current_stop, optional_warning).
    """
    if not new_station_paths:
        return 0, None

    if 0 <= old_current_stop < len(old_stops):
        prev_target = old_stops[old_current_stop].station_identifier_path
        # If the same index still points to the same station, keep it.
        if old_current_stop < len(new_station_paths) and new_station_paths[old_current_stop] == prev_target:
            return old_current_stop, None
        # Otherwise locate the station's new index in the reordered timetable.
        for idx, st_path in enumerate(new_station_paths):
            if st_path == prev_target:
                return idx, None
        # Previous target station was removed; clamp cleanly to valid range.
        clamped = min(max(0, old_current_stop), len(new_station_paths) - 1)
        return (
            clamped,
            f"Previous target station {short_class_name(prev_target)} was removed; "
            f"mCurrentStop clamped from {old_current_stop} to {clamped}.",
        )

    return 0, None


def _summarize_stops_for_diff(stops: list[tuple[str, DockingRuleSetData]]) -> list[dict[str, Any]]:
    return [
        {
            "stop_index": i,
            "station_identifier_path": st_path,
            "docking_definition": rule.docking_definition,
            "dock_for_duration": rule.dock_for_duration,
            "is_duration_and_rule": rule.is_duration_and_rule,
            "ignore_if_blocked_by_filters": rule.ignore_if_blocked_by_filters,
            "load_filter_descriptors": list(rule.load_filter_descriptors),
            "unload_filter_descriptors": list(rule.unload_filter_descriptors),
        }
        for i, (st_path, rule) in enumerate(stops)
    ]


def _station_obj_ref(world: SaveWorld, identifier_path: str) -> ObjRef:
    span = world.get_span(identifier_path)
    level = span.root_object if (span is not None and span.root_object) else "Persistent_Level"
    return ObjRef(level=level, path=identifier_path)


def _rule_equal(a: DockingRuleSetData, b: DockingRuleSetData) -> bool:
    return (
        a.docking_definition == b.docking_definition
        and math.isclose(a.dock_for_duration, b.dock_for_duration, rel_tol=1e-6, abs_tol=1e-5)
        and a.is_duration_and_rule == b.is_duration_and_rule
        and a.ignore_if_blocked_by_filters == b.ignore_if_blocked_by_filters
        and list(a.load_filter_descriptors) == list(b.load_filter_descriptors)
        and list(a.unload_filter_descriptors) == list(b.unload_filter_descriptors)
    )


# ---------------------------------------------------------------------------
# Patch compilation (shared by preview_patches and export_patched_save)
# ---------------------------------------------------------------------------


def _compile_patch_plan(
    world: SaveWorld,
    catalog: GameCatalog,
    *,
    source_snapshot_id: int,
    operations: list[PatchOperation],
    allow_docked_override: bool,
    latest_snapshot_id: int | None = None,
    base_save_timestamp: str | None = None,
    build_payloads: bool = True,
) -> _CompiledPatchPlan:
    ctx = _WorldPatchContext(world, catalog)

    blocking_errors: list[str] = []
    warnings: list[str] = []
    diffs: list[PatchDiffItem] = []
    affected_trains: list[str] = []
    affected_stations: list[str] = []
    affected_platforms: list[str] = []

    def mark_train(actor_id: str) -> None:
        if actor_id not in affected_trains:
            affected_trains.append(actor_id)

    def mark_station(actor_id: str) -> None:
        if actor_id not in affected_stations:
            affected_stations.append(actor_id)

    def mark_platform(actor_id: str) -> None:
        if actor_id not in affected_platforms:
            affected_platforms.append(actor_id)

    # Snapshot drift check
    effective_latest = (
        latest_snapshot_id if latest_snapshot_id is not None else source_snapshot_id
    )
    snapshot_drifted = (
        latest_snapshot_id is not None and latest_snapshot_id != source_snapshot_id
    )
    if snapshot_drifted:
        warnings.append(
            f"Snapshot drifted: staged against snapshot {source_snapshot_id}, "
            f"but latest snapshot is {latest_snapshot_id}. Rebase or acknowledge drift before export."
        )

    rollback_window_sec = _compute_rollback_window_sec(world, base_save_timestamp)

    # Per-object accumulated property edits
    edits_by_obj_idx: dict[int, _ObjectPropEdits] = {}

    def get_edits(obj_idx: int) -> _ObjectPropEdits:
        ed = edits_by_obj_idx.get(obj_idx)
        if ed is None:
            ed = _ObjectPropEdits()
            edits_by_obj_idx[obj_idx] = ed
        return ed

    # Working state so chained ops (e.g. set_timetable then clone_timetable) see updated state
    working_timetables: dict[str, TimetableData] = {
        tr.timetable.actor_id: TimetableData(
            actor_id=tr.timetable.actor_id,
            current_stop=tr.timetable.current_stop,
            has_explicit_current_stop=tr.timetable.has_explicit_current_stop,
            stops=list(tr.timetable.stops),
        )
        for tr in ctx.trains
        if tr.timetable is not None
    }
    working_platform_load_mode: dict[str, bool | None] = {
        pl.actor_id: pl.is_in_load_mode for pl in ctx.platforms
    }
    working_train_names: dict[str, str] = {tr.actor_id: tr.name for tr in ctx.trains}
    working_station_names: dict[str, str] = {st.actor_id: st.name for st in ctx.stations}
    working_self_driving: dict[str, bool] = {
        tr.actor_id: tr.is_self_driving_enabled for tr in ctx.trains
    }

    expected_timetables: dict[str, _ExpectedTimetableMutation] = {}
    expected_platforms: dict[str, _ExpectedPlatformMutation] = {}
    expected_train_names: dict[str, _ExpectedTrainNameMutation] = {}
    expected_station_names: dict[str, _ExpectedStationNameMutation] = {}
    expected_self_driving: dict[str, _ExpectedSelfDrivingMutation] = {}

    def check_train_docked_guard(train: TrainData, op_label: str) -> str | None:
        reasons = ctx.docked_train_reasons.get(train.actor_id)
        if not reasons:
            return None
        msg = (
            f"Train {train.name!r} ({short_class_name(train.actor_id)}) is docked at save time "
            f"({'; '.join(reasons)}) during {op_label}."
        )
        if allow_docked_override:
            warn = f"[DOCKED OVERRIDE] {msg}"
            warnings.append(warn)
            return warn
        blocking_errors.append(
            f"{msg} Refused unless allow_docked_override=True."
        )
        return msg

    def validate_and_compile_stops(
        raw_stops: list[TimetableStopDetail],
        train: TrainData,
    ) -> list[tuple[str, DockingRuleSetData]] | None:
        if len(raw_stops) > MAX_STOPS:
            blocking_errors.append(
                f"Train {train.name!r} timetable has {len(raw_stops)} stops, "
                f"exceeding MAX_STOPS={MAX_STOPS}."
            )
            return None

        compiled: list[tuple[str, DockingRuleSetData]] = []
        op_valid = True
        for idx, stop in enumerate(raw_stops):
            ident_path = (stop.station_identifier_path or "").strip()
            if not ident_path and stop.station_id:
                st = ctx.resolve_station(stop.station_id)
                if st is not None:
                    ident_path = st.identifier_path
            if not ident_path or ident_path not in ctx.valid_station_identifiers:
                blocking_errors.append(
                    f"Train {train.name!r} stop[{idx}] references invalid or unregistered "
                    f"station identifier {ident_path or stop.station_id!r}."
                )
                op_valid = False
                continue

            dr = stop.docking_rule_set
            try:
                docking_def = normalize_docking_definition(dr.docking_definition)
            except ValueError as exc:
                blocking_errors.append(f"Train {train.name!r} stop[{idx}]: {exc}")
                op_valid = False
                continue

            duration = float(dr.dock_for_duration)
            if not math.isfinite(duration) or duration < 0.0:
                blocking_errors.append(
                    f"Train {train.name!r} stop[{idx}] has invalid DockForDuration={duration}."
                )
                op_valid = False
                continue

            load_filters: list[str] = []
            for raw_f in dr.load_filter_descriptors:
                try:
                    load_filters.append(ctx.resolve_filter_descriptor(raw_f))
                except ValueError as exc:
                    blocking_errors.append(
                        f"Train {train.name!r} stop[{idx}] LoadFilterDescriptors: {exc}"
                    )
                    op_valid = False

            unload_filters: list[str] = []
            for raw_f in dr.unload_filter_descriptors:
                try:
                    unload_filters.append(ctx.resolve_filter_descriptor(raw_f))
                except ValueError as exc:
                    blocking_errors.append(
                        f"Train {train.name!r} stop[{idx}] UnloadFilterDescriptors: {exc}"
                    )
                    op_valid = False

            compiled.append(
                (
                    ident_path,
                    DockingRuleSetData(
                        docking_definition=docking_def,
                        dock_for_duration=duration,
                        is_duration_and_rule=bool(dr.is_duration_and_rule),
                        ignore_if_blocked_by_filters=bool(dr.ignore_if_blocked_by_filters),
                        load_filter_descriptors=load_filters,
                        unload_filter_descriptors=unload_filters,
                    ),
                )
            )
        return compiled if op_valid else None

    def apply_timetable_stops(
        train: TrainData,
        compiled_stops: list[tuple[str, DockingRuleSetData]],
        docked_warn: str | None,
    ) -> None:
        assert train.timetable_id is not None
        tt_span = world.get_span(train.timetable_id)
        if tt_span is None:
            blocking_errors.append(
                f"Train {train.name!r} references missing timetable object {train.timetable_id!r}."
            )
            return

        cur_tt = working_timetables[train.timetable_id]
        old_stops_pairs = [
            (s.station_identifier_path, s.docking_rule_set) for s in cur_tt.stops
        ]
        new_station_paths = [st_path for st_path, _ in compiled_stops]
        new_current_stop, remap_warn = _remap_current_stop(
            cur_tt.stops, cur_tt.current_stop, new_station_paths
        )
        if remap_warn:
            warnings.append(f"Train {train.name!r}: {remap_warn}")

        diffs.append(
            PatchDiffItem(
                target_type="timetable",
                target_id=train.actor_id,
                target_name=working_train_names.get(train.actor_id, train.name),
                field="mStops",
                before=_summarize_stops_for_diff(old_stops_pairs),
                after=_summarize_stops_for_diff(compiled_stops),
                warning=docked_warn,
            )
        )
        if new_current_stop != cur_tt.current_stop:
            diffs.append(
                PatchDiffItem(
                    target_type="timetable",
                    target_id=train.actor_id,
                    target_name=working_train_names.get(train.actor_id, train.name),
                    field="mCurrentStop",
                    before=cur_tt.current_stop,
                    after=new_current_stop,
                    warning=remap_warn,
                )
            )

        # Serialize mStops + mCurrentStop edits
        obj_edits = get_edits(tt_span.index)
        stop_refs_and_rules = [
            (_station_obj_ref(world, st_path), rule) for st_path, rule in compiled_stops
        ]
        obj_edits.replace_props["mStops"] = write_mstops_property(stop_refs_and_rules)
        obj_edits.delete_props.discard("mStops")

        # UE delta serialization for mCurrentStop: default is 0 (omitted)
        if new_current_stop == 0:
            obj_edits.delete_props.add("mCurrentStop")
            obj_edits.replace_props.pop("mCurrentStop", None)
        else:
            obj_edits.replace_props["mCurrentStop"] = write_int_property(
                "mCurrentStop", new_current_stop
            )
            obj_edits.delete_props.discard("mCurrentStop")

        # Update working state and expected readback
        working_timetables[train.timetable_id] = TimetableData(
            actor_id=train.timetable_id,
            current_stop=new_current_stop,
            has_explicit_current_stop=(new_current_stop != 0),
            stops=[
                TimetableStopData(
                    stop_index=i,
                    station_identifier_path=st_path,
                    docking_rule_set=rule,
                )
                for i, (st_path, rule) in enumerate(compiled_stops)
            ],
        )
        expected_timetables[train.timetable_id] = _ExpectedTimetableMutation(
            timetable_actor_id=train.timetable_id,
            train_actor_id=train.actor_id,
            expected_current_stop=new_current_stop,
            expected_stops=compiled_stops,
        )
        mark_train(train.actor_id)

    # Process every operation in order
    for op in operations:
        if isinstance(op, PatchOpSetTimetable):
            train = ctx.resolve_train(op.train_id)
            if train is None:
                blocking_errors.append(f"Unknown train_id {op.train_id!r} in set_timetable.")
                continue
            if not train.timetable_id or train.timetable_id not in working_timetables:
                blocking_errors.append(
                    f"Train {train.name!r} ({short_class_name(train.actor_id)}) does not own an "
                    f"FGRailroadTimeTable; patcher cannot create new objects."
                )
                continue
            docked_warn = check_train_docked_guard(train, "set_timetable")
            compiled_stops = validate_and_compile_stops(op.stops, train)
            if compiled_stops is not None:
                apply_timetable_stops(train, compiled_stops, docked_warn)

        elif isinstance(op, PatchOpCloneTimetable):
            src_train = ctx.resolve_train(op.source_train_id)
            dst_train = ctx.resolve_train(op.target_train_id)
            if src_train is None:
                blocking_errors.append(
                    f"Unknown source_train_id {op.source_train_id!r} in clone_timetable."
                )
                continue
            if dst_train is None:
                blocking_errors.append(
                    f"Unknown target_train_id {op.target_train_id!r} in clone_timetable."
                )
                continue
            if not src_train.timetable_id or src_train.timetable_id not in working_timetables:
                blocking_errors.append(
                    f"Source train {src_train.name!r} has no FGRailroadTimeTable to clone."
                )
                continue
            if not dst_train.timetable_id or dst_train.timetable_id not in working_timetables:
                blocking_errors.append(
                    f"Target train {dst_train.name!r} does not already own an FGRailroadTimeTable; "
                    f"cloning is only allowed onto trains that own a timetable."
                )
                continue
            docked_warn = check_train_docked_guard(dst_train, "clone_timetable")
            src_tt = working_timetables[src_train.timetable_id]
            if len(src_tt.stops) > MAX_STOPS:
                blocking_errors.append(
                    f"Source timetable has {len(src_tt.stops)} stops, exceeding MAX_STOPS={MAX_STOPS}."
                )
                continue
            cloned_stops: list[tuple[str, DockingRuleSetData]] = []
            clone_ok = True
            for s in src_tt.stops:
                if s.station_identifier_path not in ctx.valid_station_identifiers:
                    blocking_errors.append(
                        f"Source timetable stop[{s.stop_index}] has invalid station ref "
                        f"{s.station_identifier_path!r}."
                    )
                    clone_ok = False
                    break
                r = s.docking_rule_set
                cloned_stops.append(
                    (
                        s.station_identifier_path,
                        DockingRuleSetData(
                            docking_definition=normalize_docking_definition(r.docking_definition),
                            dock_for_duration=float(r.dock_for_duration),
                            is_duration_and_rule=bool(r.is_duration_and_rule),
                            ignore_if_blocked_by_filters=bool(r.ignore_if_blocked_by_filters),
                            load_filter_descriptors=list(r.load_filter_descriptors),
                            unload_filter_descriptors=list(r.unload_filter_descriptors),
                        ),
                    )
                )
            if clone_ok:
                apply_timetable_stops(dst_train, cloned_stops, docked_warn)

        elif isinstance(op, PatchOpFlipPlatformMode):
            plat = ctx.resolve_platform(op.platform_actor_id)
            if plat is None:
                blocking_errors.append(
                    f"Unknown platform_actor_id {op.platform_actor_id!r} in flip_platform_mode."
                )
                continue

            # Hard safety block: NEVER flip liquid freight platforms (C1)
            if plat.platform_kind == "liquid" or "Build_TrainDockingStationLiquid_C" in plat.class_path:
                blocking_errors.append(
                    f"Blocked surgical mode flip on liquid platform {short_class_name(plat.actor_id)} "
                    f"(Build_TrainDockingStationLiquid_C default mIsInLoadMode is unverified)."
                )
                continue

            if plat.platform_kind != "freight":
                blocking_errors.append(
                    f"Platform {short_class_name(plat.actor_id)} ({plat.platform_kind}) "
                    f"is not a freight cargo platform and has no load/unload mode."
                )
                continue

            # Docked platform guard (C7)
            plat_warn: str | None = None
            if plat.has_docked_actor or plat.is_load_unloading or plat.docked_railroad_vehicle:
                msg = (
                    f"Freight platform {short_class_name(plat.actor_id)} is actively docked/loading "
                    f"(mHasDockedActor={plat.has_docked_actor}, mIsLoadUnloading={plat.is_load_unloading})."
                )
                if allow_docked_override:
                    plat_warn = f"[DOCKED OVERRIDE] {msg}"
                    warnings.append(plat_warn)
                else:
                    blocking_errors.append(
                        f"{msg} Refused unless allow_docked_override=True."
                    )
                    continue

            plat_span = world.get_span(plat.actor_id)
            if plat_span is None:
                blocking_errors.append(f"Missing span for platform {plat.actor_id!r}.")
                continue

            before_mode = working_platform_load_mode.get(plat.actor_id, True)
            target_mode = bool(op.target_is_load_mode)
            diffs.append(
                PatchDiffItem(
                    target_type="platform",
                    target_id=plat.actor_id,
                    target_name=short_class_name(plat.actor_id),
                    field="mIsInLoadMode",
                    before="LOAD" if before_mode else "UNLOAD",
                    after="LOAD" if target_mode else "UNLOAD",
                    warning=plat_warn,
                )
            )

            # C1 rule: default is TRUE (LOAD).
            # LOAD -> omit mIsInLoadMode tag; UNLOAD -> write BoolProperty size=0 with 0x10 clear.
            obj_edits = get_edits(plat_span.index)
            if target_mode:
                obj_edits.delete_props.add("mIsInLoadMode")
                obj_edits.replace_props.pop("mIsInLoadMode", None)
            else:
                obj_edits.replace_props["mIsInLoadMode"] = write_bool_property(
                    "mIsInLoadMode", False
                )
                obj_edits.delete_props.discard("mIsInLoadMode")

            working_platform_load_mode[plat.actor_id] = target_mode
            expected_platforms[plat.actor_id] = _ExpectedPlatformMutation(
                platform_actor_id=plat.actor_id,
                expected_is_load_mode=target_mode,
            )
            mark_platform(plat.actor_id)

        elif isinstance(op, PatchOpRenameTrain):
            train = ctx.resolve_train(op.train_id)
            if train is None:
                blocking_errors.append(f"Unknown train_id {op.train_id!r} in rename_train.")
                continue
            docked_warn = check_train_docked_guard(train, "rename_train")
            train_span = world.get_span(train.actor_id)
            if train_span is None:
                blocking_errors.append(f"Missing span for train {train.actor_id!r}.")
                continue

            # Preserve per-object FText flags (trains use flags=2, historyType=255)
            ft_flags = (
                train.train_name_ftext.flags
                if train.train_name_ftext is not None
                else TRAIN_NAME_FTEXT_FLAGS
            )
            before_name = working_train_names.get(train.actor_id, train.name)
            diffs.append(
                PatchDiffItem(
                    target_type="train",
                    target_id=train.actor_id,
                    target_name=before_name,
                    field="mTrainName",
                    before=before_name if train.has_explicit_name else None,
                    after=op.new_name,
                    warning=docked_warn,
                )
            )
            obj_edits = get_edits(train_span.index)
            obj_edits.replace_props["mTrainName"] = write_text_property(
                "mTrainName",
                op.new_name,
                flags=ft_flags,
                history_type=FTEXT_HISTORY_NONE,
                has_culture_invariant=1,
            )
            obj_edits.delete_props.discard("mTrainName")

            working_train_names[train.actor_id] = op.new_name
            expected_train_names[train.actor_id] = _ExpectedTrainNameMutation(
                train_actor_id=train.actor_id,
                expected_name=op.new_name,
                expected_flags=ft_flags,
            )
            mark_train(train.actor_id)

        elif isinstance(op, PatchOpRenameStation):
            station = ctx.resolve_station(op.station_id)
            if station is None:
                blocking_errors.append(f"Unknown station_id {op.station_id!r} in rename_station.")
                continue
            if not station.identifier_path:
                blocking_errors.append(
                    f"Station {station.name!r} has no associated FGTrainStationIdentifier."
                )
                continue
            ident_span = world.get_span(station.identifier_path)
            if ident_span is None:
                blocking_errors.append(
                    f"Missing span for station identifier {station.identifier_path!r}."
                )
                continue

            st_warn: str | None = None
            if station.docking_locomotive:
                st_warn = (
                    f"Station {station.name!r} currently has docked locomotive "
                    f"{short_class_name(station.docking_locomotive)}."
                )
                warnings.append(st_warn)

            # Preserve per-object FText flags (stations use flags=18, historyType=255)
            ft_flags = (
                station.station_name_ftext.flags
                if station.station_name_ftext is not None
                else STATION_NAME_FTEXT_FLAGS
            )
            before_name = working_station_names.get(station.actor_id, station.name)
            diffs.append(
                PatchDiffItem(
                    target_type="station",
                    target_id=station.actor_id,
                    target_name=before_name,
                    field="mStationName",
                    before=before_name,
                    after=op.new_name,
                    warning=st_warn,
                )
            )
            obj_edits = get_edits(ident_span.index)
            obj_edits.replace_props["mStationName"] = write_text_property(
                "mStationName",
                op.new_name,
                flags=ft_flags,
                history_type=FTEXT_HISTORY_NONE,
                has_culture_invariant=1,
            )
            obj_edits.delete_props.discard("mStationName")

            working_station_names[station.actor_id] = op.new_name
            expected_station_names[station.identifier_path] = _ExpectedStationNameMutation(
                station_identifier_path=station.identifier_path,
                station_actor_id=station.actor_id,
                expected_name=op.new_name,
                expected_flags=ft_flags,
            )
            mark_station(station.actor_id)

        elif isinstance(op, PatchOpSetSelfDriving):
            train = ctx.resolve_train(op.train_id)
            if train is None:
                blocking_errors.append(
                    f"Unknown train_id {op.train_id!r} in set_self_driving."
                )
                continue
            docked_warn = check_train_docked_guard(train, "set_self_driving")
            train_span = world.get_span(train.actor_id)
            if train_span is None:
                blocking_errors.append(f"Missing span for train {train.actor_id!r}.")
                continue

            before_sd = working_self_driving.get(train.actor_id, False)
            target_sd = bool(op.enabled)
            diffs.append(
                PatchDiffItem(
                    target_type="train",
                    target_id=train.actor_id,
                    target_name=working_train_names.get(train.actor_id, train.name),
                    field="mIsSelfDrivingEnabled",
                    before=before_sd,
                    after=target_sd,
                    warning=docked_warn,
                )
            )
            obj_edits = get_edits(train_span.index)
            obj_edits.replace_props["mIsSelfDrivingEnabled"] = write_bool_property(
                "mIsSelfDrivingEnabled", target_sd
            )
            obj_edits.delete_props.discard("mIsSelfDrivingEnabled")

            working_self_driving[train.actor_id] = target_sd
            expected_self_driving[train.actor_id] = _ExpectedSelfDrivingMutation(
                train_actor_id=train.actor_id,
                expected_enabled=target_sd,
            )
            mark_train(train.actor_id)

        else:
            blocking_errors.append(f"Unsupported patch operation: {op!r}")

    can_export = len(blocking_errors) == 0

    modified_payloads: dict[int, bytes] = {}
    if build_payloads and can_export:
        for obj_idx, obj_edits in edits_by_obj_idx.items():
            decoded = world.decode_object(obj_idx, cache=False)
            modified_payloads[obj_idx] = rebuild_object_payload(
                world.body,
                decoded.span,
                decoded.property_list,
                replace_props=obj_edits.replace_props,
                delete_props=obj_edits.delete_props,
            )

    preview = PatchPreviewResponse(
        source_snapshot_id=source_snapshot_id,
        source_save_hash=world.md5_hex,
        latest_snapshot_id=effective_latest,
        snapshot_drifted=snapshot_drifted,
        rollback_window_sec=rollback_window_sec,
        can_export=can_export,
        blocking_errors=blocking_errors,
        warnings=warnings,
        diffs=diffs,
        affected_trains=affected_trains,
        affected_stations=affected_stations,
        affected_platforms=affected_platforms,
    )

    return _CompiledPatchPlan(
        preview=preview,
        modified_payloads=modified_payloads,
        expected_timetables=expected_timetables,
        expected_platforms=expected_platforms,
        expected_train_names=expected_train_names,
        expected_station_names=expected_station_names,
        expected_self_driving=expected_self_driving,
    )


# ---------------------------------------------------------------------------
# Mandatory round-trip + SHA-256 + semantic verification
# ---------------------------------------------------------------------------


def verify_patched_save_file(
    original_world: SaveWorld,
    patched_path: Path,
    catalog: GameCatalog,
    plan: _CompiledPatchPlan,
    expected_save_name: str,
) -> list[PatchVerificationCheck]:
    """Re-parse a patched `.sav` from disk and verify every structural & semantic invariant."""
    checks: list[PatchVerificationCheck] = []

    # 1. Re-parse from disk + chunk EOF alignment
    try:
        re_world = SaveWorld.from_file(patched_path, use_cache=False)
        eof_ok = bool(re_world.eof_aligned and re_world.index.eof_exact)
        checks.append(
            PatchVerificationCheck(
                name="chunk_eof_alignment",
                passed=eof_ok,
                detail=(
                    f"{len(re_world.chunks)} chunks decompressed cleanly to exact EOF "
                    f"({len(re_world.body)} bytes)."
                    if eof_ok
                    else "Chunk or body walk did not reach exact EOF."
                ),
            )
        )
    except Exception as exc:
        checks.append(
            PatchVerificationCheck(
                name="chunk_eof_alignment",
                passed=False,
                detail=f"Failed to re-parse patched save from disk: {exc}",
            )
        )
        return checks

    # 2. SaveHeader verification (SaveName updated, SaveDataHash UNMODIFIED per Option A)
    name_ok = re_world.header.save_name == expected_save_name
    hash_unmodified = (
        re_world.header.save_data_hash_valid == original_world.header.save_data_hash_valid
        and re_world.header.save_data_hash_bytes == original_world.header.save_data_hash_bytes
    )
    hdr_ok = name_ok and hash_unmodified
    checks.append(
        PatchVerificationCheck(
            name="header_save_name_and_hash",
            passed=hdr_ok,
            detail=(
                f"SaveName={re_world.header.save_name!r}, SaveDataHash preserved unmodified "
                f"({re_world.header.save_data_hash_hex})."
                if hdr_ok
                else f"Header mismatch: save_name={re_world.header.save_name!r} "
                f"(expected {expected_save_name!r}), hash_unmodified={hash_unmodified}."
            ),
        )
    )

    # 3. Object count & persistent headersLen preserved
    count_ok = (
        re_world.index.persistent_object_count == original_world.index.persistent_object_count
        and re_world.index.persistent_header_len == original_world.index.persistent_header_len
    )
    checks.append(
        PatchVerificationCheck(
            name="object_count_preserved",
            passed=count_ok,
            detail=(
                f"{re_world.index.persistent_object_count} persistent objects and "
                f"headersLen={re_world.index.persistent_header_len} preserved."
                if count_ok
                else f"Count/headerLen mismatch: orig=({original_world.index.persistent_object_count}, "
                f"{original_world.index.persistent_header_len}), "
                f"new=({re_world.index.persistent_object_count}, {re_world.index.persistent_header_len})."
            ),
        )
    )

    # 4. SHA-256 byte-for-byte identity on EVERY untouched persistent object
    modified_indices = set(plan.modified_payloads.keys())
    orig_mv = memoryview(original_world.body)
    new_mv = memoryview(re_world.body)
    orig_objs = original_world.index.objects
    new_objs = re_world.index.objects

    sha_mismatches: list[str] = []
    untouched_checked = 0
    if len(orig_objs) == len(new_objs):
        for idx in range(len(orig_objs)):
            if idx in modified_indices:
                continue
            o_span = orig_objs[idx]
            n_span = new_objs[idx]
            o_digest = hashlib.sha256(
                orig_mv[o_span.obj_record_start : o_span.obj_record_end]
            ).digest()
            n_digest = hashlib.sha256(
                new_mv[n_span.obj_record_start : n_span.obj_record_end]
            ).digest()
            untouched_checked += 1
            if o_digest != n_digest:
                sha_mismatches.append(f"idx={idx} ({o_span.instance_name})")
                if len(sha_mismatches) >= 5:
                    break
    else:
        sha_mismatches.append("Object list length mismatch.")

    # Also verify prefix [8 : persistent_data_len_offset] and suffix [persistent_data_end :]
    prefix_match = (
        hashlib.sha256(orig_mv[8 : original_world.index.persistent_data_len_offset]).digest()
        == hashlib.sha256(new_mv[8 : re_world.index.persistent_data_len_offset]).digest()
    )
    suffix_match = (
        hashlib.sha256(orig_mv[original_world.index.persistent_data_end :]).digest()
        == hashlib.sha256(new_mv[re_world.index.persistent_data_end :]).digest()
    )
    if not prefix_match:
        sha_mismatches.append("Decompressed body prefix [8:persistent_data_len_offset] changed.")
    if not suffix_match:
        sha_mismatches.append("Decompressed body suffix [persistent_data_end:EOF] changed.")

    sha_ok = len(sha_mismatches) == 0
    checks.append(
        PatchVerificationCheck(
            name="untouched_objects_sha256",
            passed=sha_ok,
            detail=(
                f"{untouched_checked} untouched persistent objects + prefix/suffix verified "
                f"SHA-256 identical ({len(modified_indices)} object(s) mutated)."
                if sha_ok
                else f"SHA-256 mismatches: {', '.join(sha_mismatches)}"
            ),
        )
    )

    # 5. Exact readback on every mutated object
    readback_errors: list[str] = []
    re_timetables = extract_timetables(re_world)
    re_trains = {t.actor_id: t for t in extract_trains(re_world, include_inventories=False)}
    re_platforms = {
        p.actor_id: p for p in extract_train_platforms(re_world, include_inventories=False)
    }
    re_stations = {
        s.identifier_path: s
        for s in extract_train_stations(re_world, platforms=list(re_platforms.values()))
        if s.identifier_path
    }

    for tt_id, exp_tt in plan.expected_timetables.items():
        actual_tt = re_timetables.get(tt_id)
        if actual_tt is None:
            readback_errors.append(f"Timetable {tt_id} missing after re-parse.")
            continue
        if actual_tt.current_stop != exp_tt.expected_current_stop:
            readback_errors.append(
                f"Timetable {tt_id} mCurrentStop={actual_tt.current_stop}, "
                f"expected {exp_tt.expected_current_stop}."
            )
        if len(actual_tt.stops) != len(exp_tt.expected_stops):
            readback_errors.append(
                f"Timetable {tt_id} stop count={len(actual_tt.stops)}, "
                f"expected {len(exp_tt.expected_stops)}."
            )
        else:
            for i, (actual_s, (exp_st_path, exp_rule)) in enumerate(
                zip(actual_tt.stops, exp_tt.expected_stops)
            ):
                if actual_s.station_identifier_path != exp_st_path:
                    readback_errors.append(
                        f"Timetable {tt_id} stop[{i}] station={actual_s.station_identifier_path}, "
                        f"expected {exp_st_path}."
                    )
                if not _rule_equal(actual_s.docking_rule_set, exp_rule):
                    readback_errors.append(
                        f"Timetable {tt_id} stop[{i}] DockingRuleSet mismatch: "
                        f"got {actual_s.docking_rule_set}, expected {exp_rule}."
                    )

    for pl_id, exp_pl in plan.expected_platforms.items():
        actual_pl = re_platforms.get(pl_id)
        if actual_pl is None:
            readback_errors.append(f"Platform {pl_id} missing after re-parse.")
        elif actual_pl.is_in_load_mode != exp_pl.expected_is_load_mode:
            readback_errors.append(
                f"Platform {pl_id} mIsInLoadMode={actual_pl.is_in_load_mode}, "
                f"expected {exp_pl.expected_is_load_mode}."
            )

    for tr_id, exp_tn in plan.expected_train_names.items():
        actual_tr = re_trains.get(tr_id)
        if actual_tr is None:
            readback_errors.append(f"Train {tr_id} missing after re-parse.")
        elif actual_tr.name != exp_tn.expected_name or not actual_tr.has_explicit_name:
            readback_errors.append(
                f"Train {tr_id} mTrainName={actual_tr.name!r}, expected {exp_tn.expected_name!r}."
            )
        elif (
            actual_tr.train_name_ftext is None
            or actual_tr.train_name_ftext.flags != exp_tn.expected_flags
        ):
            readback_errors.append(
                f"Train {tr_id} FText flags mismatch: got "
                f"{actual_tr.train_name_ftext.flags if actual_tr.train_name_ftext else None}, "
                f"expected {exp_tn.expected_flags}."
            )

    for ident_path, exp_sn in plan.expected_station_names.items():
        actual_st = re_stations.get(ident_path)
        if actual_st is None:
            readback_errors.append(f"Station identifier {ident_path} missing after re-parse.")
        elif actual_st.name != exp_sn.expected_name:
            readback_errors.append(
                f"Station {ident_path} mStationName={actual_st.name!r}, "
                f"expected {exp_sn.expected_name!r}."
            )
        elif (
            actual_st.station_name_ftext is None
            or actual_st.station_name_ftext.flags != exp_sn.expected_flags
        ):
            readback_errors.append(
                f"Station {ident_path} FText flags mismatch: got "
                f"{actual_st.station_name_ftext.flags if actual_st.station_name_ftext else None}, "
                f"expected {exp_sn.expected_flags}."
            )

    for tr_id, exp_sd in plan.expected_self_driving.items():
        actual_tr = re_trains.get(tr_id)
        if actual_tr is None:
            readback_errors.append(f"Train {tr_id} missing after re-parse.")
        elif actual_tr.is_self_driving_enabled != exp_sd.expected_enabled:
            readback_errors.append(
                f"Train {tr_id} mIsSelfDrivingEnabled={actual_tr.is_self_driving_enabled}, "
                f"expected {exp_sd.expected_enabled}."
            )

    readback_ok = len(readback_errors) == 0
    checks.append(
        PatchVerificationCheck(
            name="mutated_objects_readback",
            passed=readback_ok,
            detail=(
                f"All {len(modified_indices)} mutated object(s) read back identically."
                if readback_ok
                else "; ".join(readback_errors[:5])
            ),
        )
    )

    # 6. Semantic validation on re-parsed save
    sem_errors: list[str] = []
    re_sub = extract_railroad_subsystem(re_world)
    re_ident_in_world = {
        re_world.index.objects[idx].instance_name
        for idx in re_world.indices_for_class("FGTrainStationIdentifier")
    }
    valid_re_idents = (
        (set(re_sub.train_station_identifiers) & re_ident_in_world)
        if (re_sub is not None and re_sub.train_station_identifiers)
        else re_ident_in_world
    )

    for tt_id, tt in re_timetables.items():
        if len(tt.stops) > MAX_STOPS:
            sem_errors.append(f"Timetable {tt_id} exceeds MAX_STOPS ({len(tt.stops)} > {MAX_STOPS}).")
        if tt.stops and not (0 <= tt.current_stop < len(tt.stops)):
            sem_errors.append(
                f"Timetable {tt_id} mCurrentStop={tt.current_stop} out of bounds [0, {len(tt.stops)})."
            )
        if not tt.stops and tt.current_stop != 0:
            sem_errors.append(
                f"Empty timetable {tt_id} has non-zero mCurrentStop={tt.current_stop}."
            )
        if tt_id in plan.expected_timetables:
            for s in tt.stops:
                if s.station_identifier_path not in valid_re_idents:
                    sem_errors.append(
                        f"Timetable {tt_id} stop[{s.stop_index}] invalid station ref "
                        f"{s.station_identifier_path!r}."
                    )
                for flt in (
                    s.docking_rule_set.load_filter_descriptors
                    + s.docking_rule_set.unload_filter_descriptors
                ):
                    short = short_class_name(flt)
                    if flt in SPECIAL_FILTER_DESCRIPTORS or short in SPECIAL_FILTER_DESCRIPTORS:
                        continue
                    try:
                        catalog.resolve_item(short)
                    except ValueError:
                        sem_errors.append(
                            f"Timetable {tt_id} stop[{s.stop_index}] unknown filter descriptor {flt!r}."
                        )

    sem_ok = len(sem_errors) == 0
    checks.append(
        PatchVerificationCheck(
            name="semantic_validation",
            passed=sem_ok,
            detail=(
                "Station refs, filter descriptors, stop count <= 100, and mCurrentStop verified."
                if sem_ok
                else "; ".join(sem_errors[:5])
            ),
        )
    )

    return checks


# ---------------------------------------------------------------------------
# Public API Contract
# ---------------------------------------------------------------------------


def preview_patches(
    world: SaveWorld,
    catalog: GameCatalog,
    req: PatchPreviewRequest,
    *,
    latest_snapshot_id: int | None = None,
    base_save_timestamp: str | None = None,
) -> PatchPreviewResponse:
    """Validate staged patch operations and return a structured preview with diffs and guards."""
    plan = _compile_patch_plan(
        world,
        catalog,
        source_snapshot_id=req.source_snapshot_id,
        operations=req.operations,
        allow_docked_override=req.allow_docked_override,
        latest_snapshot_id=latest_snapshot_id,
        base_save_timestamp=base_save_timestamp,
        build_payloads=False,
    )
    return plan.preview


def export_patched_save(
    world: SaveWorld,
    catalog: GameCatalog,
    req: PatchExportRequest,
    *,
    exports_dir: Path,
    source_save_path: Path,
    latest_snapshot_id: int | None = None,
    base_save_timestamp: str | None = None,
) -> PatchExportResponse:
    """Apply surgical patches to a local `.sav` export and run mandatory verification.

    Creates a timestamped folder under `exports_dir` containing:
    - `original_backup.sav` (read-only copy of `source_save_path`)
    - `patched_<timestamp>.sav`
    - `diff_manifest.json`

    On any verification failure, deletes `patched_<timestamp>.sav` and raises
    `PatchVerificationError`.
    """
    exports_root = Path(exports_dir)
    _assert_safe_export_path(exports_root)

    src_path = Path(source_save_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Source save file not found: {src_path}")

    plan = _compile_patch_plan(
        world,
        catalog,
        source_snapshot_id=req.source_snapshot_id,
        operations=req.operations,
        allow_docked_override=req.allow_docked_override,
        latest_snapshot_id=latest_snapshot_id,
        base_save_timestamp=base_save_timestamp,
        build_payloads=True,
    )

    if not plan.preview.can_export:
        raise PatchBlockedError(
            "Patch export blocked: " + "; ".join(plan.preview.blocking_errors),
            blocking_errors=plan.preview.blocking_errors,
        )

    if plan.preview.snapshot_drifted and not req.acknowledge_snapshot_drift:
        raise PatchBlockedError(
            f"Patch export blocked due to snapshot drift (source={req.source_snapshot_id}, "
            f"latest={plan.preview.latest_snapshot_id}); set acknowledge_snapshot_drift=True "
            f"or rebase onto the latest snapshot.",
            blocking_errors=["Snapshot drifted without acknowledgement."],
        )

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    export_folder = exports_root / f"export_{ts}"
    _assert_safe_export_path(export_folder)
    export_folder.mkdir(parents=True, exist_ok=True)

    backup_path = export_folder / "original_backup.sav"
    patched_path = export_folder / f"patched_{ts}.sav"
    manifest_path = export_folder / "diff_manifest.json"

    # Strictly read-only copy of source_save_path to backup_path
    with open(src_path, "rb") as src_fh, open(backup_path, "wb") as dst_fh:
        shutil.copyfileobj(src_fh, dst_fh, length=1024 * 1024)

    # Stream-write patched save to disk
    write_patched_sav_file(
        patched_path,
        world,
        plan.modified_payloads,
        new_save_name=req.output_save_name,
    )

    # Mandatory round-trip + SHA-256 + semantic verification
    checks = verify_patched_save_file(
        world,
        patched_path,
        catalog,
        plan,
        expected_save_name=req.output_save_name,
    )
    all_passed = all(c.passed for c in checks)

    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_snapshot_id": req.source_snapshot_id,
        "latest_snapshot_id": plan.preview.latest_snapshot_id,
        "snapshot_drifted": plan.preview.snapshot_drifted,
        "source_save_path": str(src_path),
        "source_save_hash": world.md5_hex,
        "output_save_name": req.output_save_name,
        "output_path": str(patched_path),
        "backup_path": str(backup_path),
        "verified": all_passed,
        "rollback_window_sec": plan.preview.rollback_window_sec,
        "is_edited_save_notice": plan.preview.is_edited_save_notice,
        "warnings": plan.preview.warnings,
        "affected_trains": plan.preview.affected_trains,
        "affected_stations": plan.preview.affected_stations,
        "affected_platforms": plan.preview.affected_platforms,
        "modified_object_indices": sorted(plan.modified_payloads.keys()),
        "verification_checks": [c.model_dump() for c in checks],
        "diffs": [d.model_dump() for d in plan.preview.diffs],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if not all_passed:
        # Delete candidate patched file on any verification failure
        patched_path.unlink(missing_ok=True)
        failed_summary = "; ".join(
            f"{c.name}: {c.detail}" for c in checks if not c.passed
        )
        raise PatchVerificationError(
            f"Patched save verification failed (candidate deleted): {failed_summary}",
            checks=checks,
        )

    return PatchExportResponse(
        export_id=0,
        source_snapshot_id=req.source_snapshot_id,
        output_save_name=req.output_save_name,
        output_path=str(patched_path),
        backup_path=str(backup_path),
        verified=True,
        verification_checks=checks,
        local_client_tested=False,
        rollback_window_sec=plan.preview.rollback_window_sec,
        diffs=plan.preview.diffs,
    )


__all__ = [
    "DESC_NONE_BLUEPRINT_PATH",
    "FG_NONE_DESCRIPTOR_PATH",
    "MAX_STOPS",
    "PatchBlockedError",
    "PatchError",
    "PatchVerificationError",
    "SPECIAL_FILTER_DESCRIPTORS",
    "export_patched_save",
    "preview_patches",
    "verify_patched_save_file",
]
