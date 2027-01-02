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
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.infra.catalog import GameCatalog
from app.schemas import (
    ConsistAlignmentWarning,
    DockingRuleSetSchema,
    ItemThroughputImpact,
    MainlineObstructionWarning,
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
    PatchTrainRouteMetrics,
    PatchVerificationCheck,
    TimetableStopDetail,
    UnreachableLegSchema,
    Vec2M,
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
    unreal_cm_to_m,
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

_NONE_FILTER_SHORTS: frozenset[str] = frozenset({"FGNoneDescriptor", "Desc_None_C"})

_VALID_UE_ITEM_ROOTS: tuple[str, ...] = (
    "/Game/FactoryGame/Resource/",
    "/Game/FactoryGame/Equipment/",
    "/Game/FactoryGame/Events/",
    "/Game/FactoryGame/Prototype/",
)


def _extract_catalog_ue_item_paths(world: SaveWorld, catalog: GameCatalog) -> dict[str, str]:
    """Extract canonical UE asset paths from `world.body` strictly for known catalog items."""
    mapping: dict[str, str] = {}
    for m in _UE_ASSET_PATH_RE.findall(world.body):
        full_path = m.decode("ascii")
        short = short_class_name(full_path)
        if short in catalog.items and short not in mapping:
            mapping[short] = full_path
    return mapping


def _has_mixed_none_filter(descriptors: list[str]) -> bool:
    """Return True if a filter list mixes FGNoneDescriptor/Desc_None_C with any other descriptor."""
    has_none = any(short_class_name(d) in _NONE_FILTER_SHORTS for d in descriptors if d)
    has_other = any(short_class_name(d) not in _NONE_FILTER_SHORTS for d in descriptors if d)
    return has_none and has_other


def _validate_ue_item_filter_path(
    token: str,
    catalog: GameCatalog,
    known_ue_paths: dict[str, str],
) -> str:
    """Validate a full `/Game/...` UE item descriptor path against catalog and known paths."""
    short = short_class_name(token)
    try:
        canonical_cls = catalog.resolve_item(short)
    except ValueError as exc:
        raise ValueError(
            f"Unknown filter descriptor {token!r}: {short!r} not in 1.2.6 catalog."
        ) from exc

    known_path = known_ue_paths.get(canonical_cls)
    if known_path is not None:
        if token != known_path:
            raise ValueError(
                f"Invalid UE asset path for {canonical_cls!r}: got {token!r}, "
                f"expected {known_path!r}."
            )
        return known_path

    # Catalog item not referenced in the current save body: verify strict UE asset path syntax
    if not token.startswith(_VALID_UE_ITEM_ROOTS):
        raise ValueError(
            f"Invalid or forged UE item filter path {token!r} for catalog item {canonical_cls!r}."
        )
    try:
        encoded = token.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError(f"Non-ASCII UE item filter path {token!r}.") from exc
    if _UE_ASSET_PATH_RE.fullmatch(encoded) is None:
        raise ValueError(
            f"Invalid UE asset path syntax {token!r} for catalog item {canonical_cls!r}."
        )
    stem = token.rsplit("/", 1)[-1]
    expected_base = canonical_cls[:-2] if canonical_cls.endswith("_C") else canonical_cls
    if stem != f"{expected_base}.{canonical_cls}":
        raise ValueError(
            f"Invalid UE asset stem in {token!r}: expected '{expected_base}.{canonical_cls}'."
        )
    return token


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
        self._ue_item_paths = _extract_catalog_ue_item_paths(self.world, self.catalog)
        return self._ue_item_paths

    def resolve_filter_descriptor(self, raw_descriptor: str) -> str:
        """Resolve and validate a filter descriptor path or item name.

        Accepts:
        - Special filter descriptors (FGNoneDescriptor, Desc_None_C, Wildcard, etc.)
        - Full UE item paths (`/Game/FactoryGame/...`) validated against catalog & known item paths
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
                return SPECIAL_FILTER_DESCRIPTORS[short]
            return _validate_ue_item_filter_path(token, self.catalog, self._get_ue_item_paths())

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


@dataclass(slots=True)
class _GuardrailBayInfo:
    bay_index: int
    platform_actor_id: str | None
    kind: str
    mode: str
    item_class: str | None
    item_name: str | None


def _build_station_bays_for_guardrails(
    world: SaveWorld,
    catalog: GameCatalog,
    ctx: _WorldPatchContext,
    trains_analysis: Any | None,
    working_platform_load_mode: dict[str, bool | None],
) -> tuple[dict[str, list[_GuardrailBayInfo]], dict[str, tuple[str, str]]]:
    """Build station identifier -> bay list and station identifier -> (station_id, name)."""
    bays_by_key: dict[str, list[_GuardrailBayInfo]] = {}
    sid_name_by_key: dict[str, tuple[str, str]] = {}

    if trains_analysis is not None and getattr(trains_analysis, "stations", None):
        for st in trains_analysis.stations:
            plat_by_idx = {p.bay_index: p for p in getattr(st, "platforms", [])}
            bays: list[_GuardrailBayInfo] = []
            for chip in getattr(st, "bay_strip", []):
                plat = plat_by_idx.get(chip.bay_index)
                p_aid = plat.actor_id if plat is not None else None
                mode = chip.mode
                if p_aid and p_aid in working_platform_load_mode and chip.kind != "empty":
                    w_mode = working_platform_load_mode[p_aid]
                    if w_mode is not None:
                        mode = "load" if w_mode else "unload"
                bays.append(
                    _GuardrailBayInfo(
                        bay_index=int(chip.bay_index),
                        platform_actor_id=p_aid,
                        kind=str(chip.kind),
                        mode=str(mode),
                        item_class=chip.item_class,
                        item_name=chip.item_name,
                    )
                )
            pair = (st.station_id, st.name)
            for k in (st.identifier_path, st.station_id, st.actor_id):
                if k:
                    bays_by_key[k] = bays
                    sid_name_by_key[k] = pair
                    short_k = short_class_name(k)
                    if short_k:
                        bays_by_key.setdefault(short_k, bays)
                        sid_name_by_key.setdefault(short_k, pair)
        return bays_by_key, sid_name_by_key

    # Lightweight fallback when trains_analysis is not passed: decode platform inventories directly
    raw_plats = extract_train_platforms(world, include_inventories=True)
    plat_by_id = {p.actor_id: p for p in raw_plats}
    for st in ctx.stations:
        sid = short_class_name(st.actor_id)
        pair = (sid, st.name)
        bays = []
        for bay_idx, plat_aid in enumerate(st.platform_chain, start=1):
            plat = plat_by_id.get(plat_aid)
            if plat is None:
                continue
            kind = "fluid" if plat.platform_kind == "liquid" else plat.platform_kind
            is_load = working_platform_load_mode.get(plat.actor_id, plat.is_in_load_mode)
            mode = (
                "empty"
                if (kind == "empty" or is_load is None)
                else ("load" if is_load else "unload")
            )
            item_cls: str | None = None
            item_name: str | None = None
            if kind != "empty" and plat.inventory:
                top = max(plat.inventory, key=lambda x: x.quantity)
                item_cls = top.item_short_class
                try:
                    item_name = str(catalog.get_item(item_cls).get("display_name", item_cls))
                except Exception:
                    item_name = item_cls
            bays.append(
                _GuardrailBayInfo(
                    bay_index=bay_idx,
                    platform_actor_id=plat.actor_id,
                    kind=kind,
                    mode=mode,
                    item_class=item_cls,
                    item_name=item_name,
                )
            )
        for k in (st.identifier_path, sid, st.actor_id):
            if k:
                bays_by_key[k] = bays
                sid_name_by_key[k] = pair
                short_k = short_class_name(k)
                if short_k:
                    bays_by_key.setdefault(short_k, bays)
                    sid_name_by_key.setdefault(short_k, pair)
    return bays_by_key, sid_name_by_key


def _has_forward_locomotive(train: TrainData) -> bool:
    """Return True if the consist has a lead locomotive at slot 0."""
    return bool(train.vehicles) and train.vehicles[0].vehicle_kind == "locomotive"


def _can_reverse_dock(train: TrainData) -> bool:
    """Return True if the consist has opposing locomotives at both ends (push-pull)."""
    return (
        bool(train.is_push_pull)
        and len(train.vehicles) >= 2
        and train.vehicles[0].vehicle_kind == "locomotive"
        and train.vehicles[-1].vehicle_kind == "locomotive"
        and (
            train.vehicles[0].is_orientation_reversed
            != train.vehicles[-1].is_orientation_reversed
        )
    )


def _reachable_wagon_bay_indices(train: TrainData) -> set[int]:
    """Return all station bay indices (>=1) reachable by a freight wagon on this train.

    Gates forward docking on having a lead locomotive at slot 0 and reverse docking on
    having opposing locomotives at both ends of the consist.
    """
    n_veh = len(train.vehicles)
    forward = (
        {
            idx
            for idx, v in enumerate(train.vehicles)
            if idx >= 1 and v.vehicle_kind == "freight_wagon"
        }
        if _has_forward_locomotive(train)
        else set()
    )
    if not _can_reverse_dock(train):
        return forward
    reverse = {
        n_veh - 1 - idx
        for idx, v in enumerate(train.vehicles)
        if v.vehicle_kind == "freight_wagon" and (n_veh - 1 - idx) >= 1
    }
    return forward | reverse


def _compute_stops_route_metrics(
    stops: list[TimetableStopData],
    rail_graph: Any,
    *,
    is_push_pull: bool,
    load_cycle_sec: float,
    sid_name_by_key: dict[str, tuple[str, str]],
) -> tuple[float, float, list[UnreachableLegSchema]]:
    """Compute directed loop distance (m), estimated loop time (min), and unreachable legs."""
    from app.analysis.trains import _estimate_loop_time_min, _schema_rule_from_data

    n = len(stops)
    if n < 2:
        return 0.0, 0.0, []

    leg_dists: list[float] = []
    unreachable: list[UnreachableLegSchema] = []
    total_m = 0.0
    rules: list[DockingRuleSetSchema] = [_schema_rule_from_data(s.docking_rule_set) for s in stops]

    for i in range(n):
        nxt = (i + 1) % n
        src_ident = stops[i].station_identifier_path
        dst_ident = stops[nxt].station_identifier_path
        src_sid, src_name = sid_name_by_key.get(
            src_ident, (short_class_name(src_ident), short_class_name(src_ident))
        )
        dst_sid, dst_name = sid_name_by_key.get(
            dst_ident, (short_class_name(dst_ident), short_class_name(dst_ident))
        )
        path = rail_graph.shortest_path(
            src_sid,
            dst_sid,
            allow_reverse_departure=is_push_pull,
            include_polyline=False,
        )
        if path is None:
            leg_dists.append(0.0)
            unreachable.append(
                UnreachableLegSchema(
                    from_station_id=src_sid,
                    from_station_name=src_name,
                    to_station_id=dst_sid,
                    to_station_name=dst_name,
                    reason="no directed rail path",
                )
            )
        else:
            total_m += path.distance_m
            leg_dists.append(path.distance_m)

    est_min = _estimate_loop_time_min(leg_dists, rules, load_cycle_sec)
    return round(total_m, 2), est_min, unreachable


def _check_consist_alignment_for_train(
    train: TrainData,
    train_name: str,
    stops: list[TimetableStopData],
    bays_by_key: dict[str, list[_GuardrailBayInfo]],
    sid_name_by_key: dict[str, tuple[str, str]],
    catalog: GameCatalog,
) -> list[ConsistAlignmentWarning]:
    """Run full vehicle-slot consist alignment against every stop's bays and active filters."""
    from app.analysis.trains import _classify_filter, _safe_item_display_name, canonical_train_id

    tid = canonical_train_id(train.actor_id)
    reachable_bays = _reachable_wagon_bay_indices(train)
    reachable_sorted = sorted(reachable_bays)
    emitted: list[ConsistAlignmentWarning] = []
    seen_keys: set[tuple[str, int, int, str | None]] = set()

    def describe_unreachability(bay_idx: int) -> str:
        if bay_idx < len(train.vehicles) and train.vehicles[bay_idx].vehicle_kind == "locomotive":
            return (
                f"slot {bay_idx} is occupied by a locomotive in consist {train.consist}, "
                "not a freight wagon"
            )
        if reachable_sorted:
            slots_str = ", ".join(str(s) for s in reachable_sorted)
            return f"consist {train.consist} only aligns freight wagons to bay slot(s) {slots_str}"
        return f"consist {train.consist} has no freight wagons"

    def record_warning(
        *,
        st_sid: str,
        st_name: str,
        stop_idx: int,
        bay_idx: int,
        item_cls: str | None,
        item_name: str | None,
        side: str,
    ) -> None:
        key = (st_sid, stop_idx, bay_idx, item_cls)
        if key in seen_keys:
            return
        seen_keys.add(key)
        item_label = item_name or (
            _safe_item_display_name(catalog, item_cls) if item_cls else "cargo"
        )
        reason = describe_unreachability(bay_idx)
        msg = (
            f"Train {train_name!r} ({train.consist}, {train.wagon_count} wagon(s)) "
            f"cannot {side} {item_label} at stop {stop_idx} ({st_name}) Bay {bay_idx}: {reason}."
        )
        emitted.append(
            ConsistAlignmentWarning(
                train_id=tid,
                train_name=train_name,
                station_id=st_sid,
                station_name=st_name,
                stop_index=stop_idx,
                wagon_count=train.wagon_count,
                bay_index=bay_idx,
                item_class=item_cls,
                item_name=item_label if item_cls else None,
                message=msg,
            )
        )

    for stop in stops:
        ident = stop.station_identifier_path
        st_sid, st_name = sid_name_by_key.get(
            ident, (short_class_name(ident), short_class_name(ident))
        )
        station_bays = bays_by_key.get(ident) or bays_by_key.get(st_sid) or []
        if not station_bays:
            continue

        rule = stop.docking_rule_set
        l_kind, l_items = _classify_filter(rule.load_filter_descriptors)
        u_kind, u_items = _classify_filter(rule.unload_filter_descriptors)

        for side, f_kind, f_items in (
            ("load", l_kind, l_items),
            ("unload", u_kind, u_items),
        ):
            if f_kind == "none":
                continue
            mode_bays = [b for b in station_bays if b.mode == side]
            if not mode_bays:
                continue
            reachable_mode_bays = [b for b in mode_bays if b.bay_index in reachable_bays]
            unreachable_mode_bays = [b for b in mode_bays if b.bay_index not in reachable_bays]
            if not unreachable_mode_bays:
                continue

            if f_kind == "explicit":
                for item_cls in f_items:
                    item_bays = [b for b in mode_bays if b.item_class == item_cls]
                    if item_bays:
                        if not any(b.bay_index in reachable_bays for b in item_bays):
                            for b in item_bays:
                                record_warning(
                                    st_sid=st_sid,
                                    st_name=st_name,
                                    stop_idx=stop.stop_index,
                                    bay_idx=b.bay_index,
                                    item_cls=item_cls,
                                    item_name=b.item_name,
                                    side=side,
                                )
                    elif not reachable_mode_bays:
                        # All active bays for this side are empty and outside reachable slots
                        for b in unreachable_mode_bays:
                            record_warning(
                                st_sid=st_sid,
                                st_name=st_name,
                                stop_idx=stop.stop_index,
                                bay_idx=b.bay_index,
                                item_cls=item_cls,
                                item_name=_safe_item_display_name(catalog, item_cls),
                                side=side,
                            )
            else:
                # Filter is ALL ([])
                reachable_items = {
                    b.item_class for b in reachable_mode_bays if b.item_class is not None
                }
                for b in unreachable_mode_bays:
                    if b.item_class is not None:
                        if b.item_class not in reachable_items:
                            record_warning(
                                st_sid=st_sid,
                                st_name=st_name,
                                stop_idx=stop.stop_index,
                                bay_idx=b.bay_index,
                                item_cls=b.item_class,
                                item_name=b.item_name,
                                side=side,
                            )
                    elif not reachable_mode_bays:
                        record_warning(
                            st_sid=st_sid,
                            st_name=st_name,
                            stop_idx=stop.stop_index,
                            bay_idx=b.bay_index,
                            item_cls=None,
                            item_name=None,
                            side=side,
                        )

    return emitted


def _extract_train_unload_deliveries(
    train: TrainData,
    stops: list[TimetableStopData],
    bays_by_key: dict[str, list[_GuardrailBayInfo]],
    sid_name_by_key: dict[str, tuple[str, str]],
    *,
    seed_slot_items: dict[int, set[str]] | None = None,
    require_load_source: bool = False,
) -> dict[str, tuple[int, set[str]]]:
    """Return `item_short_class -> (cars_for_item, set_of_unload_station_ids)` for a train's stops."""
    from app.analysis.trains import _classify_filter, _filter_allows_item

    if len(stops) < 2:
        return {}

    reachable_bays = _reachable_wagon_bay_indices(train)
    if not reachable_bays:
        return {}

    n_veh = len(train.vehicles)
    has_fwd = _has_forward_locomotive(train)
    can_rev = _can_reverse_dock(train)
    physical_wagon_count = sum(1 for v in train.vehicles if v.vehicle_kind == "freight_wagon")
    if physical_wagon_count <= 0:
        return {}

    def _bay_to_physical_wagons(bay_idx: int) -> set[int]:
        wagons: set[int] = set()
        if has_fwd and 1 <= bay_idx < n_veh and train.vehicles[bay_idx].vehicle_kind == "freight_wagon":
            wagons.add(bay_idx)
        if can_rev:
            rev_idx = n_veh - 1 - bay_idx
            if 1 <= rev_idx < n_veh and train.vehicles[rev_idx].vehicle_kind == "freight_wagon":
                wagons.add(rev_idx)
        return wagons

    # Pass 1: infer which items are loaded into each bay slot along this timetable
    slot_loaded_items: dict[int, set[str]] = {
        s: set(seed_slot_items.get(s, ())) if seed_slot_items else set()
        for s in reachable_bays
    }
    if seed_slot_items:
        # Also mirror seeded physical wagon slot items onto reversed bay index for push-pull
        for s_idx, items in seed_slot_items.items():
            if s_idx in slot_loaded_items:
                slot_loaded_items[s_idx].update(items)
            if can_rev:
                rev_s = n_veh - 1 - s_idx
                if rev_s in slot_loaded_items:
                    slot_loaded_items[rev_s].update(items)

    for stop in stops:
        ident = stop.station_identifier_path
        st_sid, _ = sid_name_by_key.get(
            ident, (short_class_name(ident), short_class_name(ident))
        )
        station_bays = bays_by_key.get(ident) or bays_by_key.get(st_sid) or []
        rule = stop.docking_rule_set
        l_kind, l_items = _classify_filter(rule.load_filter_descriptors)
        if l_kind == "none":
            continue
        for b in station_bays:
            if b.mode != "load" or b.bay_index not in reachable_bays:
                continue
            if b.item_class and _filter_allows_item(rule.load_filter_descriptors, b.item_class):
                slot_loaded_items[b.bay_index].add(b.item_class)
            elif b.item_class is None and l_kind == "explicit" and len(l_items) == 1:
                slot_loaded_items[b.bay_index].add(l_items[0])

    # Pass 2: collect consumer (UNLOAD) stations and freight car slots per unloaded item
    item_slots: dict[str, set[int]] = {}
    item_phys_wagons: dict[str, set[int]] = {}
    item_unload_sids: dict[str, set[str]] = {}
    for stop in stops:
        ident = stop.station_identifier_path
        st_sid, _ = sid_name_by_key.get(
            ident, (short_class_name(ident), short_class_name(ident))
        )
        station_bays = bays_by_key.get(ident) or bays_by_key.get(st_sid) or []
        rule = stop.docking_rule_set
        u_kind, u_items = _classify_filter(rule.unload_filter_descriptors)
        if u_kind == "none":
            continue
        for b in station_bays:
            if b.mode != "unload" or b.bay_index not in reachable_bays:
                continue
            carried = set(slot_loaded_items.get(b.bay_index, set()))
            if can_rev:
                rev_idx = n_veh - 1 - b.bay_index
                if rev_idx >= 1 and rev_idx in reachable_bays:
                    carried |= slot_loaded_items.get(rev_idx, set())

            unloaded: list[str] = []
            if b.item_class and _filter_allows_item(rule.unload_filter_descriptors, b.item_class):
                if not require_load_source or b.item_class in carried:
                    unloaded = [b.item_class]
            elif b.item_class is None:
                if u_kind == "explicit":
                    matched = [it for it in u_items if it in carried]
                    if matched:
                        unloaded = matched
                    elif not require_load_source and len(u_items) == 1:
                        unloaded = list(u_items)
                else:
                    unloaded = sorted(carried)

            phys_wagons = _bay_to_physical_wagons(b.bay_index)
            for item_cls in unloaded:
                item_slots.setdefault(item_cls, set()).add(b.bay_index)
                item_phys_wagons.setdefault(item_cls, set()).update(phys_wagons)
                item_unload_sids.setdefault(item_cls, set()).add(st_sid)

    result: dict[str, tuple[int, set[str]]] = {}
    for item_cls, slots in item_slots.items():
        if not slots or not item_unload_sids.get(item_cls):
            continue
        phys_count = len(item_phys_wagons.get(item_cls, set()))
        cars = min(len(slots), physical_wagon_count)
        if phys_count > 0:
            cars = min(cars, phys_count)
        result[item_cls] = (cars, item_unload_sids[item_cls])
    return result


def _filter_intact_seed_slot_items(
    train: TrainData,
    orig_stops: list[TimetableStopData],
    after_stops: list[TimetableStopData],
    before_bays_by_key: dict[str, list[_GuardrailBayInfo]],
    after_bays_by_key: dict[str, list[_GuardrailBayInfo]],
    sid_name_by_key: dict[str, tuple[str, str]],
    seed_items: dict[int, set[str]],
) -> dict[int, set[str]]:
    """Retain `seed_items` on slots whose load stop, bay mode, and load filter remain intact."""
    from app.analysis.trains import _classify_filter, _filter_allows_item

    if not seed_items:
        return {}

    n_veh = len(train.vehicles)
    can_rev = _can_reverse_dock(train)
    reachable = _reachable_wagon_bay_indices(train)

    def _find_load_stops(
        stops: list[TimetableStopData],
        bays_map: dict[str, list[_GuardrailBayInfo]],
        cand_bays: set[int],
        item_cls: str,
    ) -> tuple[set[str], set[str]]:
        concrete: set[str] = set()
        generic: set[str] = set()
        for stop in stops:
            ident = stop.station_identifier_path
            st_sid, _ = sid_name_by_key.get(
                ident, (short_class_name(ident), short_class_name(ident))
            )
            rule = stop.docking_rule_set
            l_kind, l_items = _classify_filter(rule.load_filter_descriptors)
            if l_kind == "none" or not _filter_allows_item(rule.load_filter_descriptors, item_cls):
                continue
            station_bays = bays_map.get(ident) or bays_map.get(st_sid) or []
            for b in station_bays:
                if b.mode != "load" or b.bay_index not in cand_bays:
                    continue
                if b.item_class == item_cls or (
                    b.item_class is None and l_kind == "explicit" and item_cls in l_items
                ):
                    concrete.add(ident)
                elif b.item_class is None:
                    generic.add(ident)
        return concrete, generic

    kept: dict[int, set[str]] = {}
    for slot_idx, items in seed_items.items():
        cand_bays: set[int] = set()
        if slot_idx in reachable:
            cand_bays.add(slot_idx)
        if can_rev:
            rev_s = n_veh - 1 - slot_idx
            if rev_s >= 1 and rev_s in reachable:
                cand_bays.add(rev_s)
        if not cand_bays:
            continue
        for item_cls in items:
            orig_concrete, orig_generic = _find_load_stops(
                orig_stops, before_bays_by_key, cand_bays, item_cls
            )
            after_concrete, after_generic = _find_load_stops(
                after_stops, after_bays_by_key, cand_bays, item_cls
            )
            if orig_concrete:
                if orig_concrete & after_concrete:
                    kept.setdefault(slot_idx, set()).add(item_cls)
            elif orig_generic:
                if orig_generic & after_generic:
                    kept.setdefault(slot_idx, set()).add(item_cls)
    return kept


def _compute_required_demand_for_consumer_stations(
    item_cls: str,
    consumer_sids: set[str],
    sid_name_by_key: dict[str, tuple[str, str]],
    factories_result: Any | None,
    plan_compare: Any | None,
) -> float:
    """Sum factory consumer demand (items/min or m3/min) for `item_cls` across `consumer_sids`.

    Deduplicates per unique factory so a factory with multiple attached stations is
    never double-counted, and supplements from `plan_compare` when available.
    """
    from app.analysis.trains import _extract_factory_demand_by_station

    required = 0.0
    if factories_result is not None:
        all_facs = (
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "factories", None)
        )
        if all_facs is None and isinstance(factories_result, list):
            all_facs = factories_result

        if all_facs:
            matched_fac_ids: set[str] = set()
            s2f = getattr(factories_result, "station_to_factory", None) or {}
            fac_by_id: dict[str, Any] = {}
            for fac in all_facs:
                fid = str(getattr(fac, "factory_id", "") or id(fac))
                fac_by_id[fid] = fac
                serving = list(getattr(fac, "serving_stations", None) or [])
                attached = list(getattr(fac, "attached_station_ids", None) or [])
                fac_sids = {short_class_name(str(ref)) for ref in serving + attached if ref}
                fac_sids.update(str(ref) for ref in serving + attached if ref)
                if fac_sids & consumer_sids:
                    matched_fac_ids.add(fid)

            for sid in consumer_sids:
                fid = s2f.get(sid) or s2f.get(short_class_name(sid))
                if fid and str(fid) in fac_by_id:
                    matched_fac_ids.add(str(fid))

            for fid in matched_fac_ids:
                fac = fac_by_id[fid]
                for ir in getattr(fac, "inputs", None) or []:
                    if short_class_name(getattr(ir, "item_class", "")) == item_cls:
                        rate = float(
                            getattr(ir, "max_rate_per_min", None)
                            or getattr(ir, "rate_per_min", 0.0)
                            or 0.0
                        )
                        if rate > 0.0:
                            required += rate
        else:
            dem_by_st = _extract_factory_demand_by_station(factories_result)
            for sid in consumer_sids:
                _, st_name = sid_name_by_key.get(sid, (sid, sid))
                st_dem = dem_by_st.get(sid) or dem_by_st.get(st_name) or {}
                required += float(st_dem.get(item_cls, 0.0))

    # Supplement with active plan targets if factory demand was unavailable
    if required <= 0.0 and plan_compare is not None:
        for gt in getattr(plan_compare, "global_targets", None) or []:
            if short_class_name(getattr(gt, "item_class", "")) == item_cls:
                target = float(getattr(gt, "target_net_per_min", 0.0) or 0.0)
                if target > required:
                    required = target

    return round(required, 2)


def _expand_undirected_signal_block(
    rail_graph: Any,
    seed_tracks: set[str],
) -> set[str]:
    """Expand seed track actor IDs within the same signal block, bounded by rail signals."""
    if not seed_tracks:
        return set()
    sig_pairs: set[tuple[str, str]] = (
        set(getattr(rail_graph, "allowed_signal_transitions", ()))
        | set(getattr(rail_graph, "blocked_transitions", ()))
    )
    sig_pairs |= {(b, a) for a, b in list(sig_pairs)}

    tracks = getattr(rail_graph, "tracks", {})
    conns = getattr(rail_graph, "connections", {})
    conn_to_track = getattr(rail_graph, "_conn_to_track", {})

    visited: set[str] = set(seed_tracks)
    queue: deque[str] = deque(seed_tracks)
    while queue:
        tid = queue.popleft()
        tr_obj = tracks.get(tid)
        if tr_obj is None:
            continue
        for c_id in (tr_obj.connection_0, tr_obj.connection_1):
            if not c_id:
                continue
            c_obj = conns.get(c_id)
            if c_obj is None:
                continue
            for nb_c in c_obj.connected_components:
                if (c_id, nb_c) in sig_pairs:
                    continue
                nb_tid = conn_to_track.get(nb_c)
                if nb_tid and nb_tid not in visited:
                    visited.add(nb_tid)
                    queue.append(nb_tid)
    return visited


def _compute_train_traversed_tracks(
    rail_graph: Any,
    stops: list[TimetableStopData],
    *,
    is_push_pull: bool,
) -> set[str]:
    """Compute all track actor IDs traversed along a train's directed cyclic loop."""
    n = len(stops)
    if n < 2:
        return set()
    traversed: set[str] = set()
    for i in range(n):
        nxt = (i + 1) % n
        path = rail_graph.shortest_path(
            stops[i].station_identifier_path,
            stops[nxt].station_identifier_path,
            allow_reverse_departure=is_push_pull,
            include_polyline=False,
        )
        if path is not None:
            traversed.update(path.track_ids)
    return traversed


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
    rail_graph: Any | None = None,
    trains_analysis: Any | None = None,
    factories_result: Any | None = None,
    plan_compare: Any | None = None,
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
    original_timetables: dict[str, list[TimetableStopData]] = {
        tr.timetable.actor_id: list(tr.timetable.stops)
        for tr in ctx.trains
        if tr.timetable is not None
    }
    original_self_driving: dict[str, bool] = {
        tr.actor_id: tr.is_self_driving_enabled for tr in ctx.trains
    }
    timetable_mutated_trains: list[str] = []
    self_driving_mutated_trains: list[str] = []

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
    original_platform_load_mode: dict[str, bool | None] = {
        pl.actor_id: pl.is_in_load_mode for pl in ctx.platforms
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
            if _has_mixed_none_filter(load_filters):
                blocking_errors.append(
                    f"Train {train.name!r} stop[{idx}] LoadFilterDescriptors cannot mix "
                    f"FGNoneDescriptor/Desc_None_C with other filter descriptors."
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
            if _has_mixed_none_filter(unload_filters):
                blocking_errors.append(
                    f"Train {train.name!r} stop[{idx}] UnloadFilterDescriptors cannot mix "
                    f"FGNoneDescriptor/Desc_None_C with other filter descriptors."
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
        if train.actor_id not in timetable_mutated_trains:
            timetable_mutated_trains.append(train.actor_id)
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
            if train.actor_id not in self_driving_mutated_trains:
                self_driving_mutated_trains.append(train.actor_id)
            mark_train(train.actor_id)

        else:
            blocking_errors.append(f"Unsupported patch operation: {op!r}")

    # ------------------------------------------------------------------
    # Guardrails (#1 Route Metrics & Consist Alignment, #2 Throughput, #3 Mainline Blockage)
    # ------------------------------------------------------------------
    route_metrics: list[PatchTrainRouteMetrics] = []
    consist_alignment_warnings: list[ConsistAlignmentWarning] = []
    item_throughput_impacts: list[ItemThroughputImpact] = []
    mainline_obstruction_warnings: list[MainlineObstructionWarning] = []

    disabled_self_driving_trains = [
        tid
        for tid in self_driving_mutated_trains
        if working_self_driving.get(tid) is False
    ]

    # Include trains visiting any station whose freight platform mode was flipped
    mutated_platform_ids = set(expected_platforms.keys())
    platform_mutated_station_keys: set[str] = set()
    if mutated_platform_ids:
        for st in ctx.stations:
            if any(plat_aid in mutated_platform_ids for plat_aid in st.platform_chain):
                for key in (st.identifier_path, st.actor_id, short_class_name(st.actor_id)):
                    if key:
                        platform_mutated_station_keys.add(key)

    platform_mutated_trains: list[str] = []
    if platform_mutated_station_keys:
        for tr_obj in ctx.trains:
            tt_id = tr_obj.timetable_id
            if not tt_id:
                continue
            orig_s = original_timetables.get(tt_id, [])
            after_s = working_timetables[tt_id].stops if tt_id in working_timetables else orig_s
            if any(
                s.station_identifier_path in platform_mutated_station_keys
                for s in (orig_s + after_s)
            ):
                platform_mutated_trains.append(tr_obj.actor_id)

    needs_guardrails = (not build_payloads or rail_graph is not None) and bool(
        timetable_mutated_trains or self_driving_mutated_trains or platform_mutated_trains
    )

    if needs_guardrails:
        from app.analysis.rail_graph import build_rail_graph
        from app.analysis.trains import (
            FLUID_CAR_CAPACITY_M3,
            FREIGHT_WAGON_SLOTS,
            _safe_is_fluid,
            _safe_item_display_name,
            _safe_stack_size,
            canonical_train_id,
        )

        rg = rail_graph
        if rg is None:
            rg = build_rail_graph(world, snapshot_id=source_snapshot_id)

        load_cycle_sec = catalog.get_platform_load_cycle_sec()
        before_bays_by_key, sid_name_by_key = _build_station_bays_for_guardrails(
            world, catalog, ctx, trains_analysis, original_platform_load_mode
        )
        after_bays_by_key, _ = _build_station_bays_for_guardrails(
            world, catalog, ctx, trains_analysis, working_platform_load_mode
        )

        # Cached before loop time & car items from trains_analysis when available
        analysis_train_by_actor: dict[str, Any] = {}
        if trains_analysis is not None and getattr(trains_analysis, "trains", None):
            for td in trains_analysis.trains:
                analysis_train_by_actor[td.actor_id] = td

        # Cache per-train route metrics computed during Guardrail #1 for reuse in Guardrail #2
        mutated_before_loop_min: dict[str, float] = {}
        mutated_after_loop_min: dict[str, float] = {}

        # Guardrail #1: route_metrics + full vehicle-slot consist alignment
        for tr_actor_id in timetable_mutated_trains:
            tr_obj = ctx.resolve_train(tr_actor_id)
            if tr_obj is None or not tr_obj.timetable_id:
                continue
            tr_name = working_train_names.get(tr_actor_id, tr_obj.name)
            orig_stops = original_timetables.get(tr_obj.timetable_id, [])
            after_stops = working_timetables[tr_obj.timetable_id].stops

            before_dist, before_min, _ = _compute_stops_route_metrics(
                orig_stops,
                rg,
                is_push_pull=tr_obj.is_push_pull,
                load_cycle_sec=load_cycle_sec,
                sid_name_by_key=sid_name_by_key,
            )
            after_dist, after_min, after_unreach = _compute_stops_route_metrics(
                after_stops,
                rg,
                is_push_pull=tr_obj.is_push_pull,
                load_cycle_sec=load_cycle_sec,
                sid_name_by_key=sid_name_by_key,
            )
            mutated_before_loop_min[tr_actor_id] = before_min
            mutated_after_loop_min[tr_actor_id] = after_min

            route_metrics.append(
                PatchTrainRouteMetrics(
                    train_id=canonical_train_id(tr_actor_id),
                    train_name=tr_name,
                    before_distance_m=before_dist,
                    after_distance_m=after_dist,
                    before_est_loop_min=before_min,
                    after_est_loop_min=after_min,
                    unreachable_legs=after_unreach,
                )
            )
            if after_unreach:
                leg_strs = [
                    f"{u.from_station_name} -> {u.to_station_name}" for u in after_unreach[:4]
                ]
                suffix = f" (+{len(after_unreach) - 4} more)" if len(after_unreach) > 4 else ""
                warnings.append(
                    f"Route unreachable for train {tr_name!r}: {len(after_unreach)} leg(s) "
                    f"have no legal directed rail path ({', '.join(leg_strs)}{suffix})."
                )

            c_warns = _check_consist_alignment_for_train(
                tr_obj,
                tr_name,
                after_stops,
                after_bays_by_key,
                sid_name_by_key,
                catalog,
            )
            for cw in c_warns:
                consist_alignment_warnings.append(cw)
                warnings.append(cw.message)

        # Guardrail #2: fleet-wide item_throughput_impacts across all active self-driving trains
        mutated_fleet_ids = (
            set(timetable_mutated_trains)
            | set(self_driving_mutated_trains)
            | set(platform_mutated_trains)
        )
        if mutated_fleet_ids:
            # Build BEFORE and AFTER deliveries + loop times for every train in the fleet
            before_deliveries_by_train: dict[str, dict[str, tuple[int, set[str]]]] = {}
            after_deliveries_by_train: dict[str, dict[str, tuple[int, set[str]]]] = {}
            before_loop_by_train: dict[str, float] = {}
            after_loop_by_train: dict[str, float] = {}

            for tr_obj in ctx.trains:
                aid = tr_obj.actor_id
                tt_id = tr_obj.timetable_id
                orig_stops = original_timetables.get(tt_id, []) if tt_id else []
                after_stops = (
                    working_timetables[tt_id].stops
                    if (tt_id and tt_id in working_timetables)
                    else orig_stops
                )

                # Seed slot items from existing car_capacities (BEFORE, and symmetrically in AFTER
                # for slots whose load stop/bay/filter remained intact)
                seed_items: dict[int, set[str]] = {}
                td_existing = analysis_train_by_actor.get(aid)
                if td_existing is not None:
                    for cc in getattr(td_existing, "car_capacities", []):
                        if cc.item_class:
                            seed_items.setdefault(int(cc.slot_index), set()).add(cc.item_class)

                b_deliv = _extract_train_unload_deliveries(
                    tr_obj,
                    orig_stops,
                    before_bays_by_key,
                    sid_name_by_key,
                    seed_slot_items=seed_items,
                    require_load_source=False,
                )
                before_deliveries_by_train[aid] = b_deliv

                if aid in timetable_mutated_trains or aid in platform_mutated_trains:
                    after_seed_items = _filter_intact_seed_slot_items(
                        tr_obj,
                        orig_stops,
                        after_stops,
                        before_bays_by_key,
                        after_bays_by_key,
                        sid_name_by_key,
                        seed_items,
                    )
                    a_deliv = _extract_train_unload_deliveries(
                        tr_obj,
                        after_stops,
                        after_bays_by_key,
                        sid_name_by_key,
                        seed_slot_items=after_seed_items,
                        require_load_source=True,
                    )
                else:
                    a_deliv = b_deliv
                after_deliveries_by_train[aid] = a_deliv

                # Resolve BEFORE loop time
                if aid in mutated_before_loop_min:
                    b_min = mutated_before_loop_min[aid]
                elif td_existing is not None and float(getattr(td_existing, "est_loop_min", 0.0)) > 0:
                    b_min = float(td_existing.est_loop_min)
                elif len(orig_stops) >= 2 and (b_deliv or aid in mutated_fleet_ids):
                    _, b_min, _ = _compute_stops_route_metrics(
                        orig_stops,
                        rg,
                        is_push_pull=tr_obj.is_push_pull,
                        load_cycle_sec=load_cycle_sec,
                        sid_name_by_key=sid_name_by_key,
                    )
                else:
                    b_min = 0.0
                before_loop_by_train[aid] = b_min

                if aid in mutated_after_loop_min:
                    after_loop_by_train[aid] = mutated_after_loop_min[aid]
                else:
                    after_loop_by_train[aid] = b_min

            # Identify cargo items affected by mutated trains and their affected consumer stations
            affected_items_to_sids: dict[str, set[str]] = {}
            for aid in mutated_fleet_ids:
                b_d = before_deliveries_by_train.get(aid, {})
                a_d = after_deliveries_by_train.get(aid, {})
                for item_cls in set(b_d.keys()) | set(a_d.keys()):
                    sids = set()
                    if item_cls in b_d:
                        sids.update(b_d[item_cls][1])
                    if item_cls in a_d:
                        sids.update(a_d[item_cls][1])
                    if sids:
                        affected_items_to_sids.setdefault(item_cls, set()).update(sids)

            for item_cls in sorted(affected_items_to_sids.keys()):
                consumer_sids = affected_items_to_sids[item_cls]
                is_fl = _safe_is_fluid(catalog, item_cls)
                unit: str = "m3/min" if is_fl else "items/min"
                car_cap = (
                    FLUID_CAR_CAPACITY_M3
                    if is_fl
                    else float(FREIGHT_WAGON_SLOTS * _safe_stack_size(catalog, item_cls))
                )
                item_name = _safe_item_display_name(catalog, item_cls)

                before_cap = 0.0
                after_cap = 0.0
                serving_names: list[str] = []

                for tr_obj in ctx.trains:
                    aid = tr_obj.actor_id
                    if original_self_driving.get(aid, False):
                        b_entry = before_deliveries_by_train.get(aid, {}).get(item_cls)
                        b_min = before_loop_by_train.get(aid, 0.0)
                        if b_entry and b_min > 0.0 and (b_entry[1] & consumer_sids):
                            before_cap += (b_entry[0] * car_cap) / b_min

                    if working_self_driving.get(aid, False):
                        a_entry = after_deliveries_by_train.get(aid, {}).get(item_cls)
                        a_min = after_loop_by_train.get(aid, 0.0)
                        if a_entry and a_min > 0.0 and (a_entry[1] & consumer_sids):
                            after_cap += (a_entry[0] * car_cap) / a_min
                            serving_names.append(working_train_names.get(aid, tr_obj.name))

                before_cap_r = round(before_cap, 2)
                after_cap_r = round(after_cap, 2)
                required = _compute_required_demand_for_consumer_stations(
                    item_cls,
                    consumer_sids,
                    sid_name_by_key,
                    factories_result,
                    plan_compare,
                )
                margin_pct: float | None = (
                    round(((after_cap_r - required) / required) * 100.0, 1)
                    if required > 0.0
                    else None
                )
                is_shortfall = bool(required > 0.0 and after_cap_r < required * 1.05)

                st_names = sorted(
                    {
                        sid_name_by_key.get(sid, (sid, sid))[1]
                        for sid in consumer_sids
                    }
                )
                impact_warn: str | None = None
                if is_shortfall:
                    margin_str = f"{margin_pct:+.1f}%" if margin_pct is not None else "N/A"
                    impact_warn = (
                        f"Throughput shortfall for {item_name}: fleet rail capacity "
                        f"{before_cap_r:.1f} -> {after_cap_r:.1f} {unit} vs {required:.1f} {unit} "
                        f"required ({margin_str} margin, below 5% safety buffer) at "
                        f"{', '.join(st_names)}."
                    )
                    warnings.append(impact_warn)

                item_throughput_impacts.append(
                    ItemThroughputImpact(
                        item_class=item_cls,
                        item_name=item_name,
                        unit="m3/min" if is_fl else "items/min",
                        before_capacity_per_min=before_cap_r,
                        after_capacity_per_min=after_cap_r,
                        required_per_min=required,
                        margin_pct=margin_pct,
                        affected_station_names=st_names,
                        serving_train_names=serving_names,
                        is_shortfall=is_shortfall,
                        warning=impact_warn,
                    )
                )

        # Guardrail #3: MAINLINE_OBSTRUCTION_RISK when disabling self-driving
        if disabled_self_driving_trains:
            traversed_by_other: dict[str, set[str]] = {}
            for other in ctx.trains:
                o_aid = other.actor_id
                if not working_self_driving.get(o_aid, False):
                    continue
                if not other.timetable_id or other.timetable_id not in working_timetables:
                    continue
                o_stops = working_timetables[other.timetable_id].stops
                if len(o_stops) < 2:
                    continue
                traversed_by_other[o_aid] = _compute_train_traversed_tracks(
                    rg, o_stops, is_push_pull=other.is_push_pull
                )

            for tr_actor_id in disabled_self_driving_trains:
                tr_obj = ctx.resolve_train(tr_actor_id)
                if tr_obj is None:
                    continue
                seed_tracks = {
                    v.track_position.track_path
                    for v in tr_obj.vehicles
                    if v.track_position is not None and v.track_position.track_path
                }
                if not seed_tracks:
                    continue
                block_tracks = _expand_undirected_signal_block(rg, seed_tracks)
                blocked_ids: list[str] = []
                blocked_names: list[str] = []
                for other in ctx.trains:
                    o_aid = other.actor_id
                    if o_aid == tr_actor_id:
                        continue
                    o_tracks = traversed_by_other.get(o_aid)
                    if o_tracks and (block_tracks & o_tracks):
                        blocked_ids.append(canonical_train_id(o_aid))
                        blocked_names.append(working_train_names.get(o_aid, other.name))

                if blocked_ids:
                    if tr_obj.vehicles:
                        vx, vy, _ = unreal_cm_to_m(tr_obj.vehicles[0].pos_cm)
                    else:
                        vx, vy = 0.0, 0.0
                    pos_2d = Vec2M(x=round(vx, 1), y=round(vy, 1))
                    tr_name = working_train_names.get(tr_actor_id, tr_obj.name)
                    preview_names = ", ".join(blocked_names[:6])
                    extra = (
                        f" (+{len(blocked_names) - 6} more)"
                        if len(blocked_names) > 6
                        else ""
                    )
                    msg = (
                        f"[MAINLINE_OBSTRUCTION_RISK] Disabling self-driving on {tr_name!r} "
                        f"at ({pos_2d.x:.0f}m, {pos_2d.y:.0f}m) stops it on a shared signal block "
                        f"traversed by {len(blocked_ids)} active train(s): {preview_names}{extra}."
                    )
                    mainline_obstruction_warnings.append(
                        MainlineObstructionWarning(
                            code="MAINLINE_OBSTRUCTION_RISK",
                            train_id=canonical_train_id(tr_actor_id),
                            train_name=tr_name,
                            pos_m=pos_2d,
                            blocked_train_ids=blocked_ids,
                            blocked_train_names=blocked_names,
                            message=msg,
                        )
                    )
                    warnings.append(msg)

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
        route_metrics=route_metrics,
        consist_alignment_warnings=consist_alignment_warnings,
        item_throughput_impacts=item_throughput_impacts,
        mainline_obstruction_warnings=mainline_obstruction_warnings,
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

    re_ue_item_paths = _extract_catalog_ue_item_paths(re_world, catalog)

    for tt_id, tt in re_timetables.items():
        if tt_id not in plan.expected_timetables:
            continue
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
        for s in tt.stops:
            if s.station_identifier_path not in valid_re_idents:
                sem_errors.append(
                    f"Timetable {tt_id} stop[{s.stop_index}] invalid station ref "
                    f"{s.station_identifier_path!r}."
                )
            if _has_mixed_none_filter(s.docking_rule_set.load_filter_descriptors):
                sem_errors.append(
                    f"Timetable {tt_id} stop[{s.stop_index}] LoadFilterDescriptors mixes "
                    f"FGNoneDescriptor/Desc_None_C with other descriptors."
                )
            if _has_mixed_none_filter(s.docking_rule_set.unload_filter_descriptors):
                sem_errors.append(
                    f"Timetable {tt_id} stop[{s.stop_index}] UnloadFilterDescriptors mixes "
                    f"FGNoneDescriptor/Desc_None_C with other descriptors."
                )
            for flt in (
                s.docking_rule_set.load_filter_descriptors
                + s.docking_rule_set.unload_filter_descriptors
            ):
                if flt in SPECIAL_FILTER_DESCRIPTORS and (
                    flt.startswith("/Game/") or flt.startswith("/Script/")
                ):
                    continue
                try:
                    _validate_ue_item_filter_path(flt, catalog, re_ue_item_paths)
                except ValueError as exc:
                    sem_errors.append(
                        f"Timetable {tt_id} stop[{s.stop_index}] invalid filter descriptor {flt!r}: {exc}"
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
    rail_graph: Any | None = None,
    trains_analysis: Any | None = None,
    factories_result: Any | None = None,
    plan_compare: Any | None = None,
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
        rail_graph=rail_graph,
        trains_analysis=trains_analysis,
        factories_result=factories_result,
        plan_compare=plan_compare,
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
    active_snapshot_id: int | None = None,
    base_save_timestamp: str | None = None,
    rail_graph: Any | None = None,
    trains_analysis: Any | None = None,
    factories_result: Any | None = None,
    plan_compare: Any | None = None,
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
        rail_graph=rail_graph,
        trains_analysis=trains_analysis,
        factories_result=factories_result,
        plan_compare=plan_compare,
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

    exported_snapshot_id = (
        int(active_snapshot_id)
        if active_snapshot_id is not None and int(active_snapshot_id) > 0
        else (
            int(latest_snapshot_id)
            if (plan.preview.snapshot_drifted and latest_snapshot_id is not None)
            else req.source_snapshot_id
        )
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
        "source_snapshot_id": exported_snapshot_id,
        "requested_source_snapshot_id": req.source_snapshot_id,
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
        "route_metrics": [rm.model_dump() for rm in plan.preview.route_metrics],
        "consist_alignment_warnings": [
            cw.model_dump() for cw in plan.preview.consist_alignment_warnings
        ],
        "item_throughput_impacts": [
            imp.model_dump() for imp in plan.preview.item_throughput_impacts
        ],
        "mainline_obstruction_warnings": [
            mw.model_dump() for mw in plan.preview.mainline_obstruction_warnings
        ],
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
        source_snapshot_id=exported_snapshot_id,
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
