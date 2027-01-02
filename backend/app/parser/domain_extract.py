"""Lazy per-class domain extractors for Satisfactory 1.2.6 (SaveVersion 60).

Decodes only the requested target classes from a `SaveWorld`, skipping heavy
native blobs (`FGLightweightBuildableSubsystem`, `FGConveyorChainActor`).

Key correctness guarantees:
- `mIsInLoadMode` defaults to TRUE (omitted = LOAD, flag 0x10 clear = UNLOAD).
- `DockForDuration` is parsed as FloatProperty (default 15.0).
- `InventoryItem` structs are parsed structurally (no regex); fluids in liters
  are converted to cubic meters by dividing by 1000.0.
- Railroad vehicle couplers are parsed structurally from trailing ObjRefs (no
  regex) and combined with `mIsOrientationReversed`.
- Never reads unsaved runtime fields (`mSmoothedInflowRate`,
  `mSmoothedOutflowRate`, `mTrainStatus`, `mSelfDrivingError`, `mDockingState`,
  `mDockedAtStation`, `mIsFuseTriggered`, `mHasPower`).
- Unreal-to-Three.js transform helper:
  `pos = (x, z, y) / 100.0`, `quat = (-qx, -qz, -qy, qw)`.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .reader import (
    FTextValue,
    ObjRef,
    PROP_FLAG_BOOL_TRUE,
    RawProperty,
    parse_properties,
    read_fstring,
    read_ftext,
    read_obj_ref,
    unpack_f32,
    unpack_i32,
    unpack_quat_f64,
    unpack_vec3_f64,
)
from .save_model import DecodedObject, SaveWorld

# ---------------------------------------------------------------------------
# Fluid item classification (auto-loaded from bundled 1.2.6 catalog)
# ---------------------------------------------------------------------------

_FALLBACK_FLUID_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_Water_C",
        "Desc_LiquidOil_C",
        "Desc_HeavyOilResidue_C",
        "Desc_LiquidFuel_C",
        "Desc_LiquidBiofuel_C",
        "Desc_LiquidTurboFuel_C",
        "Desc_AluminaSolution_C",
        "Desc_SulfuricAcid_C",
        "Desc_NitrogenGas_C",
        "Desc_NitricAcid_C",
        "Desc_RocketFuel_C",
        "Desc_IonizedFuel_C",
        "Desc_DissolvedSilica_C",
        "Desc_DarkMatter_C",
        "Desc_QuantumEnergy_C",
    }
)

_CACHED_FLUID_CLASSES: frozenset[str] | None = None


def short_class_name(path: str) -> str:
    """Return the trailing class name after the last dot."""
    if not path:
        return ""
    dot = path.rfind(".")
    return path[dot + 1 :] if dot >= 0 else path


def get_fluid_class_names() -> frozenset[str]:
    """Return the set of RF_LIQUID / RF_GAS item short class names from catalog_1_2.json."""
    global _CACHED_FLUID_CLASSES
    if _CACHED_FLUID_CLASSES is not None:
        return _CACHED_FLUID_CLASSES

    catalog_path = Path(__file__).resolve().parents[1] / "data" / "catalog_1_2.json"
    fluids = set(_FALLBACK_FLUID_CLASSES)
    if catalog_path.is_file():
        try:
            data = json.loads(catalog_path.read_text(encoding="utf-8"))
            items = data.get("items", {})
            if isinstance(items, dict):
                for cls_name, info in items.items():
                    if isinstance(info, dict) and info.get("form") in ("RF_LIQUID", "RF_GAS"):
                        fluids.add(short_class_name(cls_name))
            elif isinstance(items, list):
                for info in items:
                    if isinstance(info, dict) and info.get("form") in ("RF_LIQUID", "RF_GAS"):
                        cname = info.get("class_name") or info.get("ClassName") or ""
                        if cname:
                            fluids.add(short_class_name(cname))
        except Exception:
            pass
    _CACHED_FLUID_CLASSES = frozenset(fluids)
    return _CACHED_FLUID_CLASSES


def is_fluid_item(item_class: str, fluid_classes: frozenset[str] | None = None) -> bool:
    """Return True if `item_class` (full path or short name) is a liquid or gas."""
    short = short_class_name(item_class)
    lookup = fluid_classes if fluid_classes is not None else get_fluid_class_names()
    return short in lookup


# ---------------------------------------------------------------------------
# Unreal <-> Three.js & quaternion coordinate helpers
# ---------------------------------------------------------------------------


def unreal_to_three_pos(pos_cm: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert Unreal position (cm, X east, Y south, Z up) to Three.js (m, Y up)."""
    return (pos_cm[0] / 100.0, pos_cm[2] / 100.0, pos_cm[1] / 100.0)


def unreal_to_three_quat(
    quat: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Convert Unreal quaternion (x, y, z, w) to Three.js right-handed quaternion."""
    return (-quat[0], -quat[2], -quat[1], quat[3])


def unreal_cm_to_m(pos_cm: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert Unreal cm (x, y, z) to Unreal meters (x/100, y/100, z/100)."""
    return (pos_cm[0] / 100.0, pos_cm[1] / 100.0, pos_cm[2] / 100.0)


def unreal_to_map_2d(pos_cm: tuple[float, float, float]) -> tuple[float, float]:
    """Convert Unreal cm (X east, Y south) to 2D canvas map meters (north up: -Y is top, +Y is bottom)."""
    return (pos_cm[0] / 100.0, pos_cm[1] / 100.0)


def quat_rotate_vec(
    quat: tuple[float, float, float, float], vec: tuple[float, float, float]
) -> tuple[float, float, float]:
    """Rotate 3D vector `vec` by quaternion `quat = (qx, qy, qz, qw)`."""
    qx, qy, qz, qw = quat
    vx, vy, vz = vec
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    return (
        vx + qw * tx + (qy * tz - qz * ty),
        vy + qw * ty + (qz * tx - qx * tz),
        vz + qw * tz + (qx * ty - qy * tx),
    )


def quat_inverse(
    quat: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Return inverse (conjugate for unit quaternion) of `quat = (qx, qy, qz, qw)`."""
    qx, qy, qz, qw = quat
    norm_sq = qx * qx + qy * qy + qz * qz + qw * qw
    if norm_sq == 0.0:
        return (0.0, 0.0, 0.0, 1.0)
    inv = 1.0 / norm_sq
    return (-qx * inv, -qy * inv, -qz * inv, qw * inv)


def local_to_world_unreal(
    actor_pos_cm: tuple[float, float, float],
    actor_quat: tuple[float, float, float, float],
    local_cm: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Transform an actor-local Unreal vector (cm) into Unreal world coordinates (cm)."""
    rx, ry, rz = quat_rotate_vec(actor_quat, local_cm)
    return (actor_pos_cm[0] + rx, actor_pos_cm[1] + ry, actor_pos_cm[2] + rz)


def local_to_world_three(
    actor_pos_cm: tuple[float, float, float],
    actor_quat: tuple[float, float, float, float],
    local_cm: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Transform an actor-local Unreal vector directly into Three.js world meters."""
    pos_3 = unreal_to_three_pos(actor_pos_cm)
    quat_3 = unreal_to_three_quat(actor_quat)
    local_3 = unreal_to_three_pos(local_cm)
    rx, ry, rz = quat_rotate_vec(quat_3, local_3)
    return (pos_3[0] + rx, pos_3[1] + ry, pos_3[2] + rz)


def station_forward_unreal(
    quat: tuple[float, float, float, float],
) -> tuple[float, float, float]:
    """Compute a Build_TrainStation_C forward direction vector in Unreal world space.

    Verified on latest.sav: PlatformConnection0 (bay 1) sits at local (+1600, 0, 0) cm
    behind the station head, so the train forward/exit direction is local (-1, 0, 0).
    """
    return quat_rotate_vec(quat, (-1.0, 0.0, 0.0))


def heading_deg_from_xy(dx: float, dy: float) -> float:
    """Return heading angle in degrees in [0, 360) from Unreal (dx, dy)."""
    return math.degrees(math.atan2(dy, dx)) % 360.0


# ---------------------------------------------------------------------------
# Property value helpers
# ---------------------------------------------------------------------------


def prop_bool(props: dict[str, RawProperty], name: str, default: bool = False) -> bool:
    prop = props.get(name)
    if prop is None:
        return default
    return bool(prop.flags & PROP_FLAG_BOOL_TRUE)


def prop_int(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str, default: int = 0
) -> int:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return default
    return unpack_i32(buf, prop.value_start)


def prop_int_opt(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str
) -> int | None:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return None
    return unpack_i32(buf, prop.value_start)


def prop_float(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str, default: float = 0.0
) -> float:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return default
    return unpack_f32(buf, prop.value_start)


def prop_float_opt(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str
) -> float | None:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return None
    return unpack_f32(buf, prop.value_start)


def prop_str(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str, default: str = ""
) -> str:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return default
    val, _ = read_fstring(buf, prop.value_start)
    return val


def prop_enum(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str, default: str = ""
) -> str:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return default
    val, _ = read_fstring(buf, prop.value_start)
    return val


def prop_obj_ref(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str
) -> ObjRef | None:
    prop = props.get(name)
    if prop is None or prop.size < 8:
        return None
    ref, _ = read_obj_ref(buf, prop.value_start)
    return ref if (ref.level or ref.path) else None


def prop_obj_ref_path(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str
) -> str | None:
    ref = prop_obj_ref(buf, props, name)
    return ref.path if ref is not None and ref.path else None


def prop_obj_ref_array(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str
) -> list[ObjRef]:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return []
    count = unpack_i32(buf, prop.value_start)
    pos = prop.value_start + 4
    refs: list[ObjRef] = []
    for _ in range(count):
        if pos >= prop.value_end:
            break
        ref, pos = read_obj_ref(buf, pos)
        refs.append(ref)
    return refs


def prop_ftext(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str
) -> FTextValue | None:
    prop = props.get(name)
    if prop is None:
        return None
    return read_ftext(buf, prop.value_start, prop.value_end)


def prop_fluid_box_m3(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str = "mFluidBox"
) -> float | None:
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return None
    return unpack_f32(buf, prop.value_start)


# ---------------------------------------------------------------------------
# Struct & domain dataclasses
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SplinePointData:
    location: tuple[float, float, float]
    arrive_tangent: tuple[float, float, float]
    leave_tangent: tuple[float, float, float]


@dataclass(slots=True)
class TransformData:
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)


@dataclass(slots=True)
class InventoryItemData:
    slot_index: int
    item_class_path: str
    item_short_class: str
    raw_num_items: int
    is_fluid: bool
    quantity: float
    unit: Literal["items", "m3"]


@dataclass(slots=True)
class DockingRuleSetData:
    docking_definition: str = "ETrainDockingDefinition::TDD_LoadUnloadOnce"
    dock_for_duration: float = 15.0
    is_duration_and_rule: bool = False
    ignore_if_blocked_by_filters: bool = False
    load_filter_descriptors: list[str] = field(default_factory=list)
    unload_filter_descriptors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TimetableStopData:
    stop_index: int
    station_identifier_path: str
    docking_rule_set: DockingRuleSetData


@dataclass(slots=True)
class TimetableData:
    actor_id: str
    current_stop: int
    has_explicit_current_stop: bool
    stops: list[TimetableStopData]


@dataclass(slots=True)
class TrackPositionData:
    track_path: str
    offset: float
    forward: float


@dataclass(slots=True)
class TrainVehicleData:
    actor_id: str
    class_path: str
    vehicle_kind: Literal["locomotive", "freight_wagon"]
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    is_orientation_reversed: bool
    is_simulated: bool
    track_position: TrackPositionData | None
    coupler_0: str | None
    coupler_1: str | None
    storage_inventory_ref: str | None = None
    inventory: list[InventoryItemData] = field(default_factory=list)


@dataclass(slots=True)
class TrainData:
    actor_id: str
    name: str
    has_explicit_name: bool
    train_name_ftext: FTextValue | None
    is_self_driving_enabled: bool
    is_derailed: bool
    velocity: float
    first_vehicle: str | None
    last_vehicle: str | None
    timetable_id: str | None
    timetable: TimetableData | None
    vehicles: list[TrainVehicleData]
    consist: str
    loco_count: int
    wagon_count: int
    has_rear_loco: bool
    is_push_pull: bool


@dataclass(slots=True)
class PlatformConnectionData:
    component_id: str
    outer_path: str
    connected_to: str | None
    railroad_track_connection: str | None


@dataclass(slots=True)
class TrainPlatformData:
    actor_id: str
    class_path: str
    platform_kind: Literal["freight", "liquid", "empty"]
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    is_in_load_mode: bool | None
    is_in_load_mode_stored: bool
    is_orientation_reversed: bool
    has_docked_actor: bool
    is_load_unloading: bool
    docked_railroad_vehicle: str | None
    station_docking_master: str | None
    saved_docking_status: str | None
    smoothed_load_rate: float | None
    smoothed_unload_rate: float | None
    railroad_track: str | None
    power_info: str | None
    inventory_ref: str | None
    inventory: list[InventoryItemData]
    platform_connection_0: str | None
    platform_connection_1: str | None


@dataclass(slots=True)
class TrainStationData:
    identifier_path: str
    actor_id: str
    name: str
    station_name_ftext: FTextValue | None
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    forward_unreal: tuple[float, float, float]
    heading_deg: float
    is_orientation_reversed: bool
    railroad_track: str | None
    power_info: str | None
    docking_locomotive: str | None
    docked_platform_list: list[str]
    current_dock_for_duration: float | None
    current_docked_with_rule_set: DockingRuleSetData | None
    platform_connection_0: str | None
    platform_connection_1: str | None
    platform_chain: list[str]


@dataclass(slots=True)
class RailroadSubsystemData:
    actor_id: str
    train_station_identifiers: list[str]
    trains: list[str]


@dataclass(slots=True)
class RailTrackData:
    actor_id: str
    class_path: str
    is_integrated: bool
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    track_graph_id: int
    spline_data: list[SplinePointData]
    connection_0: str | None
    connection_1: str | None


@dataclass(slots=True)
class RailTrackConnectionData:
    component_id: str
    outer_path: str
    connected_components: list[str]


@dataclass(slots=True)
class RailSignalData:
    actor_id: str
    class_path: str
    is_path_signal: bool
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    guarded_connections: list[str]
    observed_connections: list[str]
    is_bidirectional: bool


@dataclass(slots=True)
class SplitterSortRuleData:
    item_class: str
    output_index: int


@dataclass(slots=True)
class FactoryBuildingData:
    actor_id: str
    class_path: str
    short_class: str
    category: Literal[
        "production",
        "extractor",
        "generator",
        "sink",
        "splitter",
        "merger",
        "storage",
        "fluid_buffer",
    ]
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    recipe_class: str | None
    current_potential: float
    current_production_boost: float
    is_producing: bool
    is_production_paused: bool
    last_prod_produce_dur: float
    last_prod_dur: float
    current_prod_produce_dur: float
    current_prod_dur: float
    power_info: str | None
    input_inventory: list[InventoryItemData]
    output_inventory: list[InventoryItemData]
    potential_inventory: list[InventoryItemData]
    extractable_resource: str | None
    current_fuel_class: str | None
    current_fuel_amount: float
    has_fuel_cached: bool
    fluid_box_m3: float | None
    sort_rules: list[SplitterSortRuleData]
    components: list[str]


@dataclass(slots=True)
class BeltData:
    actor_id: str
    class_path: str
    tier: int
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    spline_data: list[SplinePointData]
    components: list[str]


@dataclass(slots=True)
class LiftData:
    actor_id: str
    class_path: str
    tier: int
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    top_transform: TransformData
    snapped_passthroughs: list[str]
    is_belt_using_input_rotation: bool
    components: list[str]


@dataclass(slots=True)
class PipeData:
    actor_id: str
    class_path: str
    tier: int
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    spline_data: list[SplinePointData]
    fluid_box_m3: float | None
    snapped_passthroughs: list[str]
    components: list[str]


@dataclass(slots=True)
class ConduitConnectorData:
    actor_id: str
    class_path: str
    short_class: str
    category: Literal["connector", "passthrough"]
    subkind: Literal["pipe_junction", "pipe_pump_valve", "passthrough_hole", "conduit_support"]
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    fluid_box_m3: float | None = None
    bottom_snapped_connection: str | None = None
    top_snapped_connection: str | None = None
    components: list[str] = field(default_factory=list)


@dataclass(slots=True)
class FactoryDomainData:
    buildings: list[FactoryBuildingData]
    belts: list[BeltData]
    lifts: list[LiftData]
    pipes: list[PipeData]
    pipe_networks: list[PipeNetworkData]
    connectors: list[ConduitConnectorData]
    factory_connections: list[FactoryConnectionData]
    pipe_connections: list[PipeConnectionData]
    platforms: list[TrainPlatformData]
    stations: list[TrainStationData]
    trains: list[TrainData]
    power_info: list[PowerInfoData]
    resource_nodes: list[ResourceNodeData]


@dataclass(slots=True)
class PipeNetworkData:
    actor_id: str
    pipe_network_id: int
    fluid_descriptor: str | None
    integrant_refs: list[str]


@dataclass(slots=True)
class FactoryConnectionData:
    component_id: str
    outer_path: str
    connected_component: str | None


@dataclass(slots=True)
class PipeConnectionData:
    component_id: str
    outer_path: str
    connected_component: str | None
    pipe_network_id: int | None
    fluid_box_m3: float | None


@dataclass(slots=True)
class PowerCircuitData:
    actor_id: str
    circuit_id: int
    components: list[str]


@dataclass(slots=True)
class PowerInfoData:
    component_id: str
    outer_path: str
    target_consumption: float
    base_production: float
    dynamic_production_capacity: float
    is_full_blast: bool


@dataclass(slots=True)
class PowerStorageData:
    actor_id: str
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    power_store: float
    power_store_capacity: float
    power_info: str | None


@dataclass(slots=True)
class ResourceNodeData:
    actor_id: str
    class_path: str
    node_kind: Literal["node", "geyser", "fracking_core", "fracking_satellite"]
    pos_cm: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    resources_left: int | None
    purity_override: str | None
    resource_class_override: str | None
    state: str | None


# ---------------------------------------------------------------------------
# Struct parsers
# ---------------------------------------------------------------------------


def parse_spline_data(
    buf: bytes | memoryview, props: dict[str, RawProperty], name: str = "mSplineData"
) -> list[SplinePointData]:
    """Parse `ArrayProperty(StructProperty(SplinePointData))` with float64 vectors."""
    prop = props.get(name)
    if prop is None or prop.size < 4:
        return []
    count = unpack_i32(buf, prop.value_start)
    pos = prop.value_start + 4
    points: list[SplinePointData] = []
    for _ in range(count):
        sp, pos = parse_properties(buf, pos, prop.value_end)
        loc = (
            unpack_vec3_f64(buf, sp["Location"].value_start)
            if "Location" in sp and sp["Location"].size >= 24
            else (0.0, 0.0, 0.0)
        )
        arr = (
            unpack_vec3_f64(buf, sp["ArriveTangent"].value_start)
            if "ArriveTangent" in sp and sp["ArriveTangent"].size >= 24
            else (0.0, 0.0, 0.0)
        )
        lv = (
            unpack_vec3_f64(buf, sp["LeaveTangent"].value_start)
            if "LeaveTangent" in sp and sp["LeaveTangent"].size >= 24
            else (0.0, 0.0, 0.0)
        )
        points.append(SplinePointData(location=loc, arrive_tangent=arr, leave_tangent=lv))
    return points


def parse_transform_struct(
    buf: bytes | memoryview, start: int, end: int
) -> TransformData:
    """Parse `StructProperty(Transform(/Script/CoreUObject))` (double-precision UE5)."""
    tp, _ = parse_properties(buf, start, end)
    translation = (
        unpack_vec3_f64(buf, tp["Translation"].value_start)
        if "Translation" in tp and tp["Translation"].size >= 24
        else (0.0, 0.0, 0.0)
    )
    rotation = (
        unpack_quat_f64(buf, tp["Rotation"].value_start)
        if "Rotation" in tp and tp["Rotation"].size >= 32
        else (0.0, 0.0, 0.0, 1.0)
    )
    scale = (
        unpack_vec3_f64(buf, tp["Scale3D"].value_start)
        if "Scale3D" in tp and tp["Scale3D"].size >= 24
        else (1.0, 1.0, 1.0)
    )
    return TransformData(translation=translation, rotation=rotation, scale=scale)


def parse_docking_rule_set(
    buf: bytes | memoryview, start: int, end: int
) -> DockingRuleSetData:
    """Parse all 6 fields of `StructProperty(TrainDockingRuleSet(/Script/FactoryGame))`."""
    dp, _ = parse_properties(buf, start, end)
    return DockingRuleSetData(
        docking_definition=prop_enum(
            buf, dp, "DockingDefinition", "ETrainDockingDefinition::TDD_LoadUnloadOnce"
        ),
        dock_for_duration=prop_float(buf, dp, "DockForDuration", 15.0),
        is_duration_and_rule=prop_bool(dp, "IsDurationAndRule", False),
        ignore_if_blocked_by_filters=prop_bool(
            dp, "IgnoreFullLoadUnloadIfTransferBlockedByFilters", False
        ),
        load_filter_descriptors=[
            ref.path for ref in prop_obj_ref_array(buf, dp, "LoadFilterDescriptors") if ref.path
        ],
        unload_filter_descriptors=[
            ref.path
            for ref in prop_obj_ref_array(buf, dp, "UnloadFilterDescriptors")
            if ref.path
        ],
    )


def parse_inventory_item_struct(
    buf: bytes | memoryview, start: int, end: int
) -> str:
    """Parse `StructProperty(InventoryItem(/Script/FactoryGame))` -> item class path.

    Binary layout (SaveVersion 60):
      i32 zero (0), FString item_class_path, i32 has_properties, [optional state blob]
    """
    if end - start < 8:
        return ""
    pos = start + 4  # i32 zero
    item_class_path, _ = read_fstring(buf, pos)
    return item_class_path


def extract_inventory_items(
    world: SaveWorld,
    inventory_ref_path: str | None,
    *,
    fluid_classes: frozenset[str] | None = None,
) -> list[InventoryItemData]:
    """Parse an `FGInventoryComponent` object into typed `InventoryItemData` entries."""
    if not inventory_ref_path:
        return []
    span = world.get_span(inventory_ref_path)
    if span is None:
        return []
    decoded = world.decode_object(span.index, cache=False)
    stacks_prop = decoded.properties.get("mInventoryStacks")
    if stacks_prop is None or stacks_prop.size < 4:
        return []

    buf = world.body
    count = unpack_i32(buf, stacks_prop.value_start)
    pos = stacks_prop.value_start + 4
    fluids = fluid_classes if fluid_classes is not None else get_fluid_class_names()
    items: list[InventoryItemData] = []

    for slot_idx in range(count):
        if pos >= stacks_prop.value_end:
            break
        sp, pos = parse_properties(buf, pos, stacks_prop.value_end)
        item_prop = sp.get("Item")
        if item_prop is None:
            continue
        item_path = parse_inventory_item_struct(buf, item_prop.value_start, item_prop.value_end)
        raw_num = prop_int(buf, sp, "NumItems", 0)
        if not item_path or raw_num <= 0:
            continue
        short = short_class_name(item_path)
        fluid = short in fluids
        items.append(
            InventoryItemData(
                slot_index=slot_idx,
                item_class_path=item_path,
                item_short_class=short,
                raw_num_items=raw_num,
                is_fluid=fluid,
                quantity=(raw_num / 1000.0) if fluid else float(raw_num),
                unit="m3" if fluid else "items",
            )
        )
    return items


def _parse_vehicle_trailing_couplers(
    trailing: memoryview,
) -> tuple[str | None, str | None]:
    """Parse coupled-vehicle ObjRefs from locomotive/wagon trailing native bytes.

    Verified across all 49 locomotives and 87 wagons in latest.sav:
      i32(0), i32(0), ObjRef(coupler_0), ObjRef(coupler_1)
    """
    end = len(trailing)
    if end < 24:
        return None, None
    pos = 8  # two leading i32 zeros
    ref0, pos = read_obj_ref(trailing, pos)
    ref1: ObjRef | None = None
    if pos + 8 <= end:
        ref1, pos = read_obj_ref(trailing, pos)
    c0 = ref0.path if ref0.path else None
    c1 = ref1.path if (ref1 is not None and ref1.path) else None
    return c0, c1


def _parse_track_position(
    buf: bytes | memoryview, props: dict[str, RawProperty]
) -> TrackPositionData | None:
    prop = props.get("mTrackPosition")
    if prop is None or prop.size < 16:
        return None
    ref, pos = read_obj_ref(buf, prop.value_start)
    if pos + 8 > prop.value_end:
        return None
    offset = unpack_f32(buf, pos)
    forward = unpack_f32(buf, pos + 4)
    return TrackPositionData(track_path=ref.path, offset=offset, forward=forward)


# ---------------------------------------------------------------------------
# Domain extractors: Rail Subsystem, Stations, Platforms, Trains
# ---------------------------------------------------------------------------


def extract_railroad_subsystem(world: SaveWorld) -> RailroadSubsystemData | None:
    """Extract `BP_RailroadSubsystem_C` station identifier and train lists."""
    idxs = world.indices_for_class("BP_RailroadSubsystem_C")
    if not idxs:
        return None
    dec = world.decode_object(idxs[0], cache=False)
    buf = world.body
    return RailroadSubsystemData(
        actor_id=dec.instance_name,
        train_station_identifiers=[
            r.path for r in prop_obj_ref_array(buf, dec.properties, "mTrainStationIdentifiers") if r.path
        ],
        trains=[
            r.path for r in prop_obj_ref_array(buf, dec.properties, "mTrains") if r.path
        ],
    )


def extract_platform_connections(world: SaveWorld) -> dict[str, PlatformConnectionData]:
    """Extract all `FGTrainPlatformConnection` components keyed by component instance name."""
    buf = world.body
    result: dict[str, PlatformConnectionData] = {}
    for dec in world.decode_class("FGTrainPlatformConnection"):
        result[dec.instance_name] = PlatformConnectionData(
            component_id=dec.instance_name,
            outer_path=dec.span.outer_path or "",
            connected_to=prop_obj_ref_path(buf, dec.properties, "mConnectedTo"),
            railroad_track_connection=prop_obj_ref_path(
                buf, dec.properties, "mRailroadTrackConnection"
            ),
        )
    return result


def _find_platform_connections(components: list[ObjRef]) -> tuple[str | None, str | None]:
    pc0: str | None = None
    pc1: str | None = None
    for ref in components:
        if ref.path.endswith(".PlatformConnection0"):
            pc0 = ref.path
        elif ref.path.endswith(".PlatformConnection1"):
            pc1 = ref.path
    return pc0, pc1


def extract_train_platforms(
    world: SaveWorld,
    *,
    include_inventories: bool = True,
    fluid_classes: frozenset[str] | None = None,
) -> list[TrainPlatformData]:
    """Extract freight, liquid, and empty train platforms with corrected mIsInLoadMode default."""
    buf = world.body
    fluids = fluid_classes if fluid_classes is not None else get_fluid_class_names()
    platforms: list[TrainPlatformData] = []

    platform_classes: list[tuple[str, Literal["freight", "liquid", "empty"]]] = [
        ("Build_TrainDockingStation_C", "freight"),
        ("Build_TrainDockingStationLiquid_C", "liquid"),
        ("Build_TrainPlatformEmpty_C", "empty"),
        ("Build_TrainPlatformEmpty_02_C", "empty"),
    ]

    for short_cls, kind in platform_classes:
        for dec in world.decode_class(short_cls):
            props = dec.properties
            is_cargo = kind in ("freight", "liquid")
            # CRITICAL (C1): mIsInLoadMode defaults to TRUE (omitted = LOAD, 0x10 clear = UNLOAD)
            load_mode_stored = "mIsInLoadMode" in props
            is_in_load_mode: bool | None = (
                prop_bool(props, "mIsInLoadMode", default=True) if is_cargo else None
            )
            inv_ref = prop_obj_ref_path(buf, props, "mInventory") if is_cargo else None
            inv_items = (
                extract_inventory_items(world, inv_ref, fluid_classes=fluids)
                if (include_inventories and inv_ref)
                else []
            )
            pc0, pc1 = _find_platform_connections(dec.components)
            platforms.append(
                TrainPlatformData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    platform_kind=kind,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    is_in_load_mode=is_in_load_mode,
                    is_in_load_mode_stored=load_mode_stored,
                    is_orientation_reversed=prop_bool(props, "mIsOrientationReversed", False),
                    has_docked_actor=prop_bool(props, "mHasDockedActor", False),
                    is_load_unloading=prop_bool(props, "mIsLoadUnloading", False),
                    docked_railroad_vehicle=prop_obj_ref_path(buf, props, "mDockedRailroadVehicle"),
                    station_docking_master=prop_obj_ref_path(buf, props, "mStationDockingMaster"),
                    saved_docking_status=prop_enum(buf, props, "mSavedDockingStatus") or None,
                    smoothed_load_rate=prop_float_opt(buf, props, "mSmoothedLoadRate"),
                    smoothed_unload_rate=prop_float_opt(buf, props, "mSmoothedUnloadRate"),
                    railroad_track=prop_obj_ref_path(buf, props, "mRailroadTrack"),
                    power_info=prop_obj_ref_path(buf, props, "mPowerInfo"),
                    inventory_ref=inv_ref,
                    inventory=inv_items,
                    platform_connection_0=pc0,
                    platform_connection_1=pc1,
                )
            )
    return platforms


def _walk_platform_chain(
    station_actor_id: str,
    start_conn_id: str | None,
    platform_conns: dict[str, PlatformConnectionData],
    platform_by_actor: dict[str, TrainPlatformData],
    station_actor_ids: set[str],
) -> list[str]:
    """Walk platforms attached behind a station starting from PlatformConnection0."""
    chain: list[str] = []
    if not start_conn_id:
        return chain
    conn = platform_conns.get(start_conn_id)
    if conn is None or not conn.connected_to:
        return chain

    visited: set[str] = {station_actor_id}
    next_conn_id: str | None = conn.connected_to

    while next_conn_id:
        next_conn = platform_conns.get(next_conn_id)
        if next_conn is None:
            break
        owner = next_conn.outer_path
        if not owner or owner in visited or owner in station_actor_ids:
            break
        plat = platform_by_actor.get(owner)
        if plat is None:
            break
        visited.add(owner)
        chain.append(owner)

        # Exit through the opposite connection on this platform (handles reversed platforms automatically)
        if next_conn_id == plat.platform_connection_0:
            exit_conn_id = plat.platform_connection_1
        elif next_conn_id == plat.platform_connection_1:
            exit_conn_id = plat.platform_connection_0
        else:
            break
        exit_conn = platform_conns.get(exit_conn_id) if exit_conn_id else None
        next_conn_id = exit_conn.connected_to if exit_conn is not None else None

    return chain


def extract_train_stations(
    world: SaveWorld,
    *,
    platforms: list[TrainPlatformData] | None = None,
    platform_conns: dict[str, PlatformConnectionData] | None = None,
) -> list[TrainStationData]:
    """Extract all train stations joining FGTrainStationIdentifier and Build_TrainStation_C."""
    buf = world.body
    p_conns = (
        platform_conns if platform_conns is not None else extract_platform_connections(world)
    )
    plats = (
        platforms
        if platforms is not None
        else extract_train_platforms(world, include_inventories=False)
    )
    platform_by_actor = {p.actor_id: p for p in plats}

    # Map station actor -> identifier record
    ident_by_station: dict[str, tuple[str, FTextValue | None]] = {}
    for dec in world.decode_class("FGTrainStationIdentifier"):
        st_path = prop_obj_ref_path(buf, dec.properties, "mStation")
        ft = prop_ftext(buf, dec.properties, "mStationName")
        if st_path:
            ident_by_station[st_path] = (dec.instance_name, ft)

    station_decs = world.decode_class("Build_TrainStation_C")
    station_actor_ids = {d.instance_name for d in station_decs}
    stations: list[TrainStationData] = []

    for dec in station_decs:
        props = dec.properties
        pos_cm = dec.span.pos or (0.0, 0.0, 0.0)
        quat = dec.span.quat or (0.0, 0.0, 0.0, 1.0)
        fwd = station_forward_unreal(quat)
        heading = heading_deg_from_xy(fwd[0], fwd[1])

        ident_path, name_ft = ident_by_station.get(dec.instance_name, ("", None))
        name = name_ft.text if (name_ft is not None and name_ft.text) else short_class_name(dec.instance_name)

        rule_prop = props.get("mCurrentDockedWithRuleSet")
        docked_rule = (
            parse_docking_rule_set(buf, rule_prop.value_start, rule_prop.value_end)
            if rule_prop is not None
            else None
        )
        pc0, pc1 = _find_platform_connections(dec.components)
        chain = _walk_platform_chain(
            dec.instance_name, pc0, p_conns, platform_by_actor, station_actor_ids
        )

        stations.append(
            TrainStationData(
                identifier_path=ident_path,
                actor_id=dec.instance_name,
                name=name,
                station_name_ftext=name_ft,
                pos_cm=pos_cm,
                quat=quat,
                forward_unreal=fwd,
                heading_deg=heading,
                is_orientation_reversed=prop_bool(props, "mIsOrientationReversed", False),
                railroad_track=prop_obj_ref_path(buf, props, "mRailroadTrack"),
                power_info=prop_obj_ref_path(buf, props, "mPowerInfo"),
                docking_locomotive=prop_obj_ref_path(buf, props, "mDockingLocomotive"),
                docked_platform_list=[
                    r.path
                    for r in prop_obj_ref_array(buf, props, "mDockedPlatformList")
                    if r.path
                ],
                current_dock_for_duration=prop_float_opt(buf, props, "mCurrentDockForDuration"),
                current_docked_with_rule_set=docked_rule,
                platform_connection_0=pc0,
                platform_connection_1=pc1,
                platform_chain=chain,
            )
        )
    return stations


def extract_timetables(world: SaveWorld) -> dict[str, TimetableData]:
    """Extract all `FGRailroadTimeTable` actors keyed by actor_id."""
    buf = world.body
    result: dict[str, TimetableData] = {}
    for dec in world.decode_class("FGRailroadTimeTable"):
        props = dec.properties
        has_cs = "mCurrentStop" in props
        current_stop = prop_int(buf, props, "mCurrentStop", 0)
        stops: list[TimetableStopData] = []
        stops_prop = props.get("mStops")
        if stops_prop is not None and stops_prop.size >= 4:
            count = unpack_i32(buf, stops_prop.value_start)
            pos = stops_prop.value_start + 4
            for idx in range(count):
                sp, pos = parse_properties(buf, pos, stops_prop.value_end)
                st_path = prop_obj_ref_path(buf, sp, "Station") or ""
                dr_prop = sp.get("DockingRuleSet")
                rule = (
                    parse_docking_rule_set(buf, dr_prop.value_start, dr_prop.value_end)
                    if dr_prop is not None
                    else DockingRuleSetData()
                )
                stops.append(
                    TimetableStopData(
                        stop_index=idx,
                        station_identifier_path=st_path,
                        docking_rule_set=rule,
                    )
                )
        result[dec.instance_name] = TimetableData(
            actor_id=dec.instance_name,
            current_stop=current_stop,
            has_explicit_current_stop=has_cs,
            stops=stops,
        )
    return result


def extract_railroad_vehicles(
    world: SaveWorld,
    *,
    include_inventories: bool = True,
    fluid_classes: frozenset[str] | None = None,
) -> dict[str, TrainVehicleData]:
    """Extract all locomotives and freight wagons keyed by actor_id."""
    buf = world.body
    fluids = fluid_classes if fluid_classes is not None else get_fluid_class_names()
    vehicles: dict[str, TrainVehicleData] = {}

    for short_cls, kind in (
        ("BP_Locomotive_C", "locomotive"),
        ("BP_FreightWagon_C", "freight_wagon"),
    ):
        for dec in world.decode_class(short_cls):
            props = dec.properties
            c0, c1 = _parse_vehicle_trailing_couplers(dec.trailing_bytes)
            inv_ref = (
                prop_obj_ref_path(buf, props, "mStorageInventory")
                if kind == "freight_wagon"
                else None
            )
            inv_items = (
                extract_inventory_items(world, inv_ref, fluid_classes=fluids)
                if (include_inventories and inv_ref)
                else []
            )
            vehicles[dec.instance_name] = TrainVehicleData(
                actor_id=dec.instance_name,
                class_path=dec.class_path,
                vehicle_kind=kind,
                pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                is_orientation_reversed=prop_bool(props, "mIsOrientationReversed", False),
                is_simulated=prop_bool(props, "mIsSimulated", False),
                track_position=_parse_track_position(buf, props),
                coupler_0=c0,
                coupler_1=c1,
                storage_inventory_ref=inv_ref,
                inventory=inv_items,
            )
    return vehicles


def _walk_vehicle_consist(
    first_vehicle: str | None,
    vehicles_by_id: dict[str, TrainVehicleData],
) -> list[TrainVehicleData]:
    """Walk coupled vehicles starting from `FirstVehicle` using parsed trailing ObjRefs."""
    chain: list[TrainVehicleData] = []
    seen: set[str] = set()
    cur = first_vehicle
    while cur and cur in vehicles_by_id and cur not in seen:
        seen.add(cur)
        veh = vehicles_by_id[cur]
        chain.append(veh)
        nxt: str | None = None
        for candidate in (veh.coupler_0, veh.coupler_1):
            if candidate and candidate in vehicles_by_id and candidate not in seen:
                nxt = candidate
                break
        cur = nxt
    return chain


def extract_trains(
    world: SaveWorld,
    *,
    include_inventories: bool = True,
    fluid_classes: frozenset[str] | None = None,
) -> list[TrainData]:
    """Extract all `BP_Train_C` actors with timetables, consists, and vehicle cargo."""
    buf = world.body
    timetables = extract_timetables(world)
    vehicles_by_id = extract_railroad_vehicles(
        world, include_inventories=include_inventories, fluid_classes=fluid_classes
    )
    trains: list[TrainData] = []

    for dec in world.decode_class("BP_Train_C"):
        props = dec.properties
        ft = prop_ftext(buf, props, "mTrainName")
        has_name = ft is not None
        name = ft.text if (ft is not None and ft.text) else f"Unnamed Train ({dec.instance_name.rsplit('_', 1)[-1]})"

        velocity = 0.0
        sim_prop = props.get("mSimulationData")
        if sim_prop is not None:
            sp, _ = parse_properties(buf, sim_prop.value_start, sim_prop.value_end)
            velocity = prop_float(buf, sp, "Velocity", 0.0)

        first_veh = prop_obj_ref_path(buf, props, "FirstVehicle")
        last_veh = prop_obj_ref_path(buf, props, "LastVehicle")
        tt_id = prop_obj_ref_path(buf, props, "TimeTable")
        tt = timetables.get(tt_id) if tt_id else None

        chain = _walk_vehicle_consist(first_veh, vehicles_by_id)
        tokens: list[str] = []
        locos: list[TrainVehicleData] = []
        wagon_count = 0
        for veh in chain:
            is_loco = veh.vehicle_kind == "locomotive"
            if is_loco:
                locos.append(veh)
            else:
                wagon_count += 1
            tokens.append(("L" if is_loco else "W") + ("r" if veh.is_orientation_reversed else ""))

        consist = "-".join(tokens)
        has_rear_loco = len(chain) > 1 and chain[-1].vehicle_kind == "locomotive"
        # Push-pull: opposing locomotives at both ends of the consist (e.g. L-...-Lr)
        is_push_pull = (
            len(chain) >= 2
            and chain[0].vehicle_kind == "locomotive"
            and chain[-1].vehicle_kind == "locomotive"
            and (chain[0].is_orientation_reversed != chain[-1].is_orientation_reversed)
        )

        trains.append(
            TrainData(
                actor_id=dec.instance_name,
                name=name,
                has_explicit_name=has_name,
                train_name_ftext=ft,
                is_self_driving_enabled=prop_bool(props, "mIsSelfDrivingEnabled", False),
                is_derailed=prop_bool(props, "mIsDerailed", False),
                velocity=velocity,
                first_vehicle=first_veh,
                last_vehicle=last_veh,
                timetable_id=tt_id,
                timetable=tt,
                vehicles=chain,
                consist=consist,
                loco_count=len(locos),
                wagon_count=wagon_count,
                has_rear_loco=has_rear_loco,
                is_push_pull=is_push_pull,
            )
        )
    return trains


# ---------------------------------------------------------------------------
# Domain extractors: Rail Tracks, Connections, Signals
# ---------------------------------------------------------------------------


def extract_rail_tracks(world: SaveWorld) -> list[RailTrackData]:
    """Extract all standard and integrated railroad tracks with actor-local float64 splines."""
    buf = world.body
    tracks: list[RailTrackData] = []
    for short_cls, is_integrated in (
        ("Build_RailroadTrack_C", False),
        ("Build_RailroadTrackIntegrated_C", True),
    ):
        for dec in world.decode_class(short_cls):
            c0: str | None = None
            c1: str | None = None
            for ref in dec.components:
                if ref.path.endswith(".TrackConnection0"):
                    c0 = ref.path
                elif ref.path.endswith(".TrackConnection1"):
                    c1 = ref.path
            tracks.append(
                RailTrackData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    is_integrated=is_integrated,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    track_graph_id=prop_int(buf, dec.properties, "mTrackGraphID", 0),
                    spline_data=parse_spline_data(buf, dec.properties),
                    connection_0=c0,
                    connection_1=c1,
                )
            )
    return tracks


def extract_track_connections(world: SaveWorld) -> list[RailTrackConnectionData]:
    """Extract all `FGRailroadTrackConnectionComponent` objects."""
    buf = world.body
    conns: list[RailTrackConnectionData] = []
    for dec in world.decode_class("FGRailroadTrackConnectionComponent"):
        conns.append(
            RailTrackConnectionData(
                component_id=dec.instance_name,
                outer_path=dec.span.outer_path or "",
                connected_components=[
                    r.path
                    for r in prop_obj_ref_array(buf, dec.properties, "mConnectedComponents")
                    if r.path
                ],
            )
        )
    return conns


def extract_controlled_rail_connections(world: SaveWorld) -> set[str]:
    """Extract all track connection paths controlled by Build_RailroadSwitchControl_C actors."""
    buf = world.body
    controlled: set[str] = set()
    for dec in world.decode_class("Build_RailroadSwitchControl_C"):
        for ref in prop_obj_ref_array(buf, dec.properties, "mControlledConnections"):
            if ref.path:
                controlled.add(ref.path)
    return controlled


def extract_rail_signals(world: SaveWorld) -> list[RailSignalData]:
    """Extract all block and path rail signals with guarded/observed connections and mIsBiDirectional."""
    buf = world.body
    signals: list[RailSignalData] = []
    for short_cls, is_path in (
        ("Build_RailroadBlockSignal_C", False),
        ("Build_RailroadPathSignal_C", True),
    ):
        for dec in world.decode_class(short_cls):
            props = dec.properties
            signals.append(
                RailSignalData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    is_path_signal=is_path or prop_bool(props, "mIsPathSignal", False),
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    guarded_connections=[
                        r.path
                        for r in prop_obj_ref_array(buf, props, "mGuardedConnections")
                        if r.path
                    ],
                    observed_connections=[
                        r.path
                        for r in prop_obj_ref_array(buf, props, "mObservedConnections")
                        if r.path
                    ],
                    is_bidirectional=prop_bool(props, "mIsBiDirectional", False),
                )
            )
    return signals


# ---------------------------------------------------------------------------
# Domain extractors: Production Buildings, Logistics, Power, Resource Nodes
# ---------------------------------------------------------------------------

PRODUCTION_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_ConstructorMk1_C",
        "Build_SmelterMk1_C",
        "Build_FoundryMk1_C",
        "Build_AssemblerMk1_C",
        "Build_ManufacturerMk1_C",
        "Build_OilRefinery_C",
        "Build_Blender_C",
        "Build_Packager_C",
        "Build_HadronCollider_C",
        "Build_Converter_C",
        "Build_QuantumEncoder_C",
    }
)

EXTRACTOR_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_MinerMk1_C",
        "Build_MinerMk2_C",
        "Build_MinerMk3_C",
        "Build_WaterPump_C",
        "Build_OilPump_C",
        "Build_FrackingSmasher_C",
        "Build_FrackingExtractor_C",
    }
)

GENERATOR_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_GeneratorBiomass_C",
        "Build_GeneratorBiomass_Automated_C",
        "Build_GeneratorIntegratedBiomass_C",
        "Build_GeneratorCoal_C",
        "Build_GeneratorFuel_C",
        "Build_GeneratorNuclear_C",
        "Build_GeneratorGeoThermal_C",
        "Build_AlienPowerBuilding_C",
    }
)

SINK_SHORT_CLASSES: frozenset[str] = frozenset({"Build_ResourceSink_C"})

SPLITTER_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_ConveyorAttachmentSplitter_C",
        "Build_ConveyorAttachmentSplitterSmart_C",
        "Build_ConveyorAttachmentSplitterProgrammable_C",
    }
)

MERGER_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_ConveyorAttachmentMerger_C",
        "Build_ConveyorAttachmentMergerPriority_C",
    }
)

STORAGE_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_StorageContainerMk1_C",
        "Build_StorageContainerMk2_C",
        "Build_StoragePlayer_C",
        "Build_CentralStorage_C",
    }
)

FLUID_BUFFER_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_PipeStorageTank_C",
        "Build_IndustrialTank_C",
    }
)

PIPE_JUNCTION_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_PipelineJunction_Cross_C",
        "Build_PipelineJunction_T_C",
    }
)

PIPE_PUMP_VALVE_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_PipelinePump_C",
        "Build_PipelinePumpMk2_C",
        "Build_Valve_C",
    }
)

PASSTHROUGH_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_PipelineHoleWall_C",
        "Build_PipelineWallHole_C",
        "Build_PipelineFloorHole_C",
        "Build_FoundationPassthrough_Pipe_C",
        "Build_ConveyorBeltWallHole_C",
        "Build_ConveyorWallHole_C",
        "Build_ConveyorLiftFloorHole_C",
        "Build_FoundationPassthrough_Lift_C",
    }
)

CONDUIT_SUPPORT_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "Build_ConveyorPole_C",
        "Build_ConveyorPoleStackable_C",
        "Build_ConveyorPoleWall_C",
        "Build_ConveyorCeilingAttachment_C",
        "Build_PipelineSupport_C",
        "Build_PipelineSupportWall_C",
        "Build_PipelineSupportWallHole_C",
        "Build_Wall_Conveyor_8x4_01_C",
        "Build_Wall_Conveyor_8x4_02_C",
        "Build_Wall_Conveyor_8x4_03_C",
    }
)

_BELT_TIER_RE = re.compile(r"Build_ConveyorBeltMk(\d+)_C$")
_LIFT_TIER_RE = re.compile(r"Build_ConveyorLiftMk(\d+)_C$")


def _classify_factory_short_class(
    short: str,
) -> Literal[
    "production",
    "extractor",
    "generator",
    "sink",
    "splitter",
    "merger",
    "storage",
    "fluid_buffer",
] | None:
    if short in PRODUCTION_SHORT_CLASSES:
        return "production"
    if short in EXTRACTOR_SHORT_CLASSES:
        return "extractor"
    if short in GENERATOR_SHORT_CLASSES:
        return "generator"
    if short in SINK_SHORT_CLASSES:
        return "sink"
    if short in SPLITTER_SHORT_CLASSES:
        return "splitter"
    if short in MERGER_SHORT_CLASSES:
        return "merger"
    if short in STORAGE_SHORT_CLASSES:
        return "storage"
    if short in FLUID_BUFFER_SHORT_CLASSES:
        return "fluid_buffer"
    return None


def _parse_sort_rules(
    buf: bytes | memoryview, props: dict[str, RawProperty]
) -> list[SplitterSortRuleData]:
    prop = props.get("mSortRules")
    if prop is None or prop.size < 4:
        return []
    count = unpack_i32(buf, prop.value_start)
    pos = prop.value_start + 4
    rules: list[SplitterSortRuleData] = []
    for _ in range(count):
        sp, pos = parse_properties(buf, pos, prop.value_end)
        item_cls = prop_obj_ref_path(buf, sp, "ItemClass") or ""
        out_idx = prop_int(buf, sp, "OutputIndex", 0)
        rules.append(SplitterSortRuleData(item_class=item_cls, output_index=out_idx))
    return rules


def extract_factory_buildings(
    world: SaveWorld,
    *,
    include_inventories: bool = True,
    fluid_classes: frozenset[str] | None = None,
) -> list[FactoryBuildingData]:
    """Extract production buildings, extractors, generators, sinks, splitters/mergers, and storage."""
    buf = world.body
    fluids = fluid_classes if fluid_classes is not None else get_fluid_class_names()
    buildings: list[FactoryBuildingData] = []

    for short_cls, idxs in world.index.by_short_class.items():
        category = _classify_factory_short_class(short_cls)
        if category is None:
            continue
        for idx in idxs:
            dec = world.decode_object(idx, cache=False)
            props = dec.properties

            in_inv: list[InventoryItemData] = []
            out_inv: list[InventoryItemData] = []
            pot_inv: list[InventoryItemData] = []
            if include_inventories:
                in_ref = (
                    prop_obj_ref_path(buf, props, "mInputInventory")
                    or prop_obj_ref_path(buf, props, "mFuelInventory")
                )
                out_ref = (
                    prop_obj_ref_path(buf, props, "mOutputInventory")
                    or prop_obj_ref_path(buf, props, "mStorageInventory")
                    or prop_obj_ref_path(buf, props, "mBufferInventory")
                )
                if not out_ref and category in ("extractor", "storage"):
                    for comp_ref in dec.components:
                        cpath = comp_ref.path
                        if (
                            cpath.endswith(".OutputInventory")
                            or cpath.endswith(".StorageInventory")
                            or cpath.endswith(".BufferInventory")
                        ):
                            out_ref = cpath
                            break
                pot_ref = prop_obj_ref_path(buf, props, "mInventoryPotential")
                if in_ref:
                    in_inv = extract_inventory_items(world, in_ref, fluid_classes=fluids)
                if out_ref:
                    out_inv = extract_inventory_items(world, out_ref, fluid_classes=fluids)
                if pot_ref:
                    pot_inv = extract_inventory_items(world, pot_ref, fluid_classes=fluids)

            buildings.append(
                FactoryBuildingData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    short_class=short_cls,
                    category=category,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    recipe_class=prop_obj_ref_path(buf, props, "mCurrentRecipe"),
                    current_potential=prop_float(buf, props, "mCurrentPotential", 1.0),
                    current_production_boost=prop_float(buf, props, "mCurrentProductionBoost", 1.0),
                    is_producing=prop_bool(props, "mIsProducing", False),
                    is_production_paused=prop_bool(props, "mIsProductionPaused", False),
                    last_prod_produce_dur=prop_float(
                        buf, props, "mLastProductivityMeasurementProduceDuration", 0.0
                    ),
                    last_prod_dur=prop_float(
                        buf, props, "mLastProductivityMeasurementDuration", 0.0
                    ),
                    current_prod_produce_dur=prop_float(
                        buf, props, "mCurrentProductivityMeasurementProduceDuration", 0.0
                    ),
                    current_prod_dur=prop_float(
                        buf, props, "mCurrentProductivityMeasurementDuration", 0.0
                    ),
                    power_info=prop_obj_ref_path(buf, props, "mPowerInfo"),
                    input_inventory=in_inv,
                    output_inventory=out_inv,
                    potential_inventory=pot_inv,
                    extractable_resource=prop_obj_ref_path(buf, props, "mExtractableResource"),
                    current_fuel_class=prop_obj_ref_path(buf, props, "mCurrentFuelClass"),
                    current_fuel_amount=prop_float(buf, props, "mCurrentFuelAmount", 0.0),
                    has_fuel_cached=prop_bool(props, "mHasFuelCached", False),
                    fluid_box_m3=prop_fluid_box_m3(buf, props),
                    sort_rules=_parse_sort_rules(buf, props) if category == "splitter" else [],
                    components=[r.path for r in dec.components if r.path],
                )
            )
    return buildings


def extract_belts(world: SaveWorld) -> list[BeltData]:
    """Extract all conveyor belts (Mk.1 through Mk.6) with actor-local float64 mSplineData."""
    buf = world.body
    belts: list[BeltData] = []
    for short_cls, idxs in world.index.by_short_class.items():
        m = _BELT_TIER_RE.match(short_cls)
        if not m:
            continue
        tier = int(m.group(1))
        for idx in idxs:
            dec = world.decode_object(idx, cache=False)
            belts.append(
                BeltData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    tier=tier,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    spline_data=parse_spline_data(buf, dec.properties),
                    components=[r.path for r in dec.components if r.path],
                )
            )
    return belts


def extract_lifts(world: SaveWorld) -> list[LiftData]:
    """Extract all conveyor lifts (Mk.1 through Mk.6) with mTopTransform and mSnappedPassthroughs."""
    buf = world.body
    lifts: list[LiftData] = []
    for short_cls, idxs in world.index.by_short_class.items():
        m = _LIFT_TIER_RE.match(short_cls)
        if not m:
            continue
        tier = int(m.group(1))
        for idx in idxs:
            dec = world.decode_object(idx, cache=False)
            props = dec.properties
            tt_prop = props.get("mTopTransform")
            top_xform = (
                parse_transform_struct(buf, tt_prop.value_start, tt_prop.value_end)
                if tt_prop is not None
                else TransformData()
            )
            lifts.append(
                LiftData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    tier=tier,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    top_transform=top_xform,
                    snapped_passthroughs=[
                        r.path
                        for r in prop_obj_ref_array(buf, props, "mSnappedPassthroughs")
                        if r.path
                    ],
                    is_belt_using_input_rotation=prop_bool(
                        props, "mIsBeltUsingInputRotation", False
                    ),
                    components=[r.path for r in dec.components if r.path],
                )
            )
    return lifts


def extract_pipes(world: SaveWorld) -> list[PipeData]:
    """Extract all pipelines (Mk.1 and Mk.2) with mSplineData and mFluidBox."""
    buf = world.body
    pipes: list[PipeData] = []
    for short_cls, tier in (
        ("Build_Pipeline_C", 1),
        ("Build_PipelineMK2_C", 2),
        ("Build_Pipeline_NoIndicator_C", 1),
        ("Build_PipelineMK2_NoIndicator_C", 2),
    ):
        for dec in world.decode_class(short_cls):
            props = dec.properties
            pipes.append(
                PipeData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    tier=tier,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    spline_data=parse_spline_data(buf, props),
                    fluid_box_m3=prop_fluid_box_m3(buf, props),
                    snapped_passthroughs=[
                        r.path
                        for r in prop_obj_ref_array(buf, props, "mSnappedPassthroughs")
                        if r.path
                    ],
                    components=[r.path for r in dec.components if r.path],
                )
            )
    return pipes


def extract_conduit_connectors(
    world: SaveWorld,
    *,
    connected_actor_ids: set[str] | None = None,
) -> list[ConduitConnectorData]:
    """Extract pipeline junctions, pumps, valves, floor/wall holes, and connected conduit supports."""
    buf = world.body
    connectors: list[ConduitConnectorData] = []

    def _classify_connector(
        short_cls: str,
    ) -> tuple[
        Literal["connector", "passthrough"],
        Literal["pipe_junction", "pipe_pump_valve", "passthrough_hole", "conduit_support"],
        bool,
    ] | None:
        if short_cls in PIPE_JUNCTION_SHORT_CLASSES:
            return "connector", "pipe_junction", False
        if short_cls in PIPE_PUMP_VALVE_SHORT_CLASSES:
            return "connector", "pipe_pump_valve", False
        if short_cls in PASSTHROUGH_SHORT_CLASSES:
            return "passthrough", "passthrough_hole", False
        if short_cls in CONDUIT_SUPPORT_SHORT_CLASSES:
            return "connector", "conduit_support", True
        return None

    for short_cls, idxs in world.index.by_short_class.items():
        spec = _classify_connector(short_cls)
        if spec is None:
            continue
        category, subkind, require_connected = spec
        for idx in idxs:
            span = world.index.objects[idx]
            if require_connected:
                if connected_actor_ids is None or span.instance_name not in connected_actor_ids:
                    continue
            dec = world.decode_object(idx, cache=False)
            props = dec.properties
            connectors.append(
                ConduitConnectorData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    short_class=short_cls,
                    category=category,
                    subkind=subkind,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    fluid_box_m3=prop_fluid_box_m3(buf, props),
                    bottom_snapped_connection=prop_obj_ref_path(
                        buf, props, "mBottomSnappedConnection"
                    ),
                    top_snapped_connection=prop_obj_ref_path(
                        buf, props, "mTopSnappedConnection"
                    ),
                    components=[r.path for r in dec.components if r.path],
                )
            )
    return connectors


def extract_factory_domain(
    world: SaveWorld,
    *,
    include_inventories: bool = True,
    fluid_classes: frozenset[str] | None = None,
) -> FactoryDomainData:
    """Extract all factory buildings, conduits, intermediate connectors/passthroughs, stations, and power."""
    fluids = fluid_classes if fluid_classes is not None else get_fluid_class_names()
    buildings = extract_factory_buildings(
        world, include_inventories=include_inventories, fluid_classes=fluids
    )
    belts = extract_belts(world)
    lifts = extract_lifts(world)
    pipes = extract_pipes(world)
    pipe_networks = extract_pipe_networks(world)
    fconns = extract_factory_connections(world)
    pconns = extract_pipe_connections(world)

    connected_actors: set[str] = set()
    for fc in fconns:
        if fc.connected_component and fc.outer_path:
            connected_actors.add(fc.outer_path)
    for pc in pconns:
        if pc.connected_component and pc.outer_path:
            connected_actors.add(pc.outer_path)
    for lf in lifts:
        connected_actors.update(lf.snapped_passthroughs)
    for pp in pipes:
        connected_actors.update(pp.snapped_passthroughs)

    connectors = extract_conduit_connectors(world, connected_actor_ids=connected_actors)
    platforms = extract_train_platforms(
        world, include_inventories=include_inventories, fluid_classes=fluids
    )
    stations = extract_train_stations(world, platforms=platforms)
    trains = extract_trains(world, include_inventories=False, fluid_classes=fluids)
    power_info = extract_power_info(world)
    resource_nodes = extract_resource_nodes(world)

    return FactoryDomainData(
        buildings=buildings,
        belts=belts,
        lifts=lifts,
        pipes=pipes,
        pipe_networks=pipe_networks,
        connectors=connectors,
        factory_connections=fconns,
        pipe_connections=pconns,
        platforms=platforms,
        stations=stations,
        trains=trains,
        power_info=power_info,
        resource_nodes=resource_nodes,
    )


def extract_pipe_networks(world: SaveWorld) -> list[PipeNetworkData]:
    """Extract all `FGPipeNetwork` objects with fluid descriptor and network ID."""
    buf = world.body
    networks: list[PipeNetworkData] = []
    for dec in world.decode_class("FGPipeNetwork"):
        props = dec.properties
        networks.append(
            PipeNetworkData(
                actor_id=dec.instance_name,
                pipe_network_id=prop_int(buf, props, "mPipeNetworkID", 0),
                fluid_descriptor=prop_obj_ref_path(buf, props, "mFluidDescriptor"),
                integrant_refs=[
                    r.path
                    for r in prop_obj_ref_array(buf, props, "mFluidIntegrantScriptInterfaces")
                    if r.path
                ],
            )
        )
    return networks


def extract_factory_connections(world: SaveWorld) -> list[FactoryConnectionData]:
    """Extract all `FGFactoryConnectionComponent` objects."""
    buf = world.body
    conns: list[FactoryConnectionData] = []
    for dec in world.decode_class("FGFactoryConnectionComponent"):
        conns.append(
            FactoryConnectionData(
                component_id=dec.instance_name,
                outer_path=dec.span.outer_path or "",
                connected_component=prop_obj_ref_path(buf, dec.properties, "mConnectedComponent"),
            )
        )
    return conns


def extract_pipe_connections(world: SaveWorld) -> list[PipeConnectionData]:
    """Extract all `FGPipeConnectionComponent` and `FGPipeConnectionFactory` objects."""
    buf = world.body
    conns: list[PipeConnectionData] = []
    for short_cls in ("FGPipeConnectionComponent", "FGPipeConnectionFactory"):
        for dec in world.decode_class(short_cls):
            props = dec.properties
            conns.append(
                PipeConnectionData(
                    component_id=dec.instance_name,
                    outer_path=dec.span.outer_path or "",
                    connected_component=prop_obj_ref_path(buf, props, "mConnectedComponent"),
                    pipe_network_id=prop_int_opt(buf, props, "mPipeNetworkID"),
                    fluid_box_m3=prop_fluid_box_m3(buf, props),
                )
            )
    return conns


def extract_power_circuits(world: SaveWorld) -> list[PowerCircuitData]:
    """Extract all `FGPowerCircuit` / `FGCircuit` objects."""
    buf = world.body
    circuits: list[PowerCircuitData] = []
    for short_cls in ("FGPowerCircuit", "FGCircuit"):
        for dec in world.decode_class(short_cls):
            props = dec.properties
            circuits.append(
                PowerCircuitData(
                    actor_id=dec.instance_name,
                    circuit_id=prop_int(buf, props, "mCircuitID", 0),
                    components=[
                        r.path
                        for r in prop_obj_ref_array(buf, props, "mComponents")
                        if r.path
                    ],
                )
            )
    return circuits


def extract_power_info(world: SaveWorld) -> list[PowerInfoData]:
    """Extract all `FGPowerInfoComponent` objects (saved fields only; no unsaved mHasPower)."""
    buf = world.body
    infos: list[PowerInfoData] = []
    for dec in world.decode_class("FGPowerInfoComponent"):
        props = dec.properties
        infos.append(
            PowerInfoData(
                component_id=dec.instance_name,
                outer_path=dec.span.outer_path or "",
                target_consumption=prop_float(buf, props, "mTargetConsumption", 0.0),
                base_production=prop_float(buf, props, "mBaseProduction", 0.0),
                dynamic_production_capacity=prop_float(
                    buf, props, "mDynamicProductionCapacity", 0.0
                ),
                is_full_blast=prop_bool(props, "mIsFullBlast", False),
            )
        )
    return infos


def extract_power_storage(world: SaveWorld) -> list[PowerStorageData]:
    """Extract all `Build_PowerStorage_C` battery actors."""
    buf = world.body
    batteries: list[PowerStorageData] = []
    for dec in world.decode_class("Build_PowerStorage_C"):
        props = dec.properties
        batteries.append(
            PowerStorageData(
                actor_id=dec.instance_name,
                pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                power_store=prop_float(buf, props, "mPowerStore", 0.0),
                power_store_capacity=prop_float(buf, props, "mPowerStoreCapacity", 100.0),
                power_info=prop_obj_ref_path(buf, props, "mPowerInfo"),
            )
        )
    return batteries


def extract_resource_nodes(world: SaveWorld) -> list[ResourceNodeData]:
    """Extract all resource nodes, geysers, fracking cores, and fracking satellites."""
    buf = world.body
    nodes: list[ResourceNodeData] = []
    specs: list[tuple[str, Literal["node", "geyser", "fracking_core", "fracking_satellite"]]] = [
        ("BP_ResourceNode_C", "node"),
        ("BP_ResourceNodeGeyser_C", "geyser"),
        ("BP_FrackingCore_C", "fracking_core"),
        ("BP_FrackingSatellite_C", "fracking_satellite"),
    ]
    for short_cls, kind in specs:
        for dec in world.decode_class(short_cls):
            props = dec.properties
            nodes.append(
                ResourceNodeData(
                    actor_id=dec.instance_name,
                    class_path=dec.class_path,
                    node_kind=kind,
                    pos_cm=dec.span.pos or (0.0, 0.0, 0.0),
                    quat=dec.span.quat or (0.0, 0.0, 0.0, 1.0),
                    resources_left=prop_int_opt(buf, props, "mResourcesLeft"),
                    purity_override=prop_enum(buf, props, "mPurityOverride") or None,
                    resource_class_override=prop_obj_ref_path(
                        buf, props, "mResourceClassOverride"
                    ),
                    state=prop_enum(buf, props, "mState") or None,
                )
            )
    return nodes


def extract_world_summary_counts(world: SaveWorld) -> dict[str, int]:
    """Fast summary counts used by subprocess parser and diagnostics."""
    stations = extract_train_stations(world)
    platforms = extract_train_platforms(world, include_inventories=False)
    trains = extract_trains(world, include_inventories=False)
    signals = extract_rail_signals(world)
    nodes = extract_resource_nodes(world)

    freight = [p for p in platforms if p.platform_kind == "freight"]
    liquid = [p for p in platforms if p.platform_kind == "liquid"]
    locos = [v for t in trains for v in t.vehicles if v.vehicle_kind == "locomotive"]
    wagons = [v for t in trains for v in t.vehicles if v.vehicle_kind == "freight_wagon"]

    return {
        "stations": len(stations),
        "stations_docked": sum(1 for s in stations if s.docking_locomotive),
        "trains": len(trains),
        "trains_named": sum(1 for t in trains if t.has_explicit_name),
        "timetables_with_current_stop": sum(
            1 for t in trains if t.timetable and t.timetable.has_explicit_current_stop
        ),
        "timetable_stops": sum(len(t.timetable.stops) for t in trains if t.timetable),
        "locomotives": len(locos),
        "locomotives_reversed": sum(1 for v in locos if v.is_orientation_reversed),
        "wagons": len(wagons),
        "wagons_reversed": sum(1 for v in wagons if v.is_orientation_reversed),
        "trains_with_rear_loco": sum(1 for t in trains if t.has_rear_loco),
        "trains_push_pull": sum(1 for t in trains if t.is_push_pull),
        "freight_platforms": len(freight),
        "freight_platforms_unload": sum(1 for p in freight if p.is_in_load_mode is False),
        "freight_platforms_load": sum(1 for p in freight if p.is_in_load_mode is True),
        "freight_platforms_reversed": sum(1 for p in freight if p.is_orientation_reversed),
        "freight_platforms_docked": sum(1 for p in freight if p.has_docked_actor),
        "liquid_platforms": len(liquid),
        "block_signals": sum(1 for s in signals if not s.is_path_signal),
        "path_signals": sum(1 for s in signals if s.is_path_signal),
        "resource_nodes": sum(1 for n in nodes if n.node_kind == "node"),
        "geysers": sum(1 for n in nodes if n.node_kind == "geyser"),
        "fracking_cores": sum(1 for n in nodes if n.node_kind == "fracking_core"),
        "fracking_satellites": sum(1 for n in nodes if n.node_kind == "fracking_satellite"),
    }


__all__ = [
    "BeltData",
    "CONDUIT_SUPPORT_SHORT_CLASSES",
    "ConduitConnectorData",
    "DockingRuleSetData",
    "EXTRACTOR_SHORT_CLASSES",
    "FLUID_BUFFER_SHORT_CLASSES",
    "FactoryBuildingData",
    "FactoryConnectionData",
    "FactoryDomainData",
    "GENERATOR_SHORT_CLASSES",
    "InventoryItemData",
    "LiftData",
    "MERGER_SHORT_CLASSES",
    "PASSTHROUGH_SHORT_CLASSES",
    "PIPE_JUNCTION_SHORT_CLASSES",
    "PIPE_PUMP_VALVE_SHORT_CLASSES",
    "PRODUCTION_SHORT_CLASSES",
    "PipeConnectionData",
    "PipeData",
    "PipeNetworkData",
    "PlatformConnectionData",
    "PowerCircuitData",
    "PowerInfoData",
    "PowerStorageData",
    "RailSignalData",
    "RailTrackConnectionData",
    "RailTrackData",
    "RailroadSubsystemData",
    "ResourceNodeData",
    "SINK_SHORT_CLASSES",
    "SPLITTER_SHORT_CLASSES",
    "STORAGE_SHORT_CLASSES",
    "SplinePointData",
    "SplitterSortRuleData",
    "TimetableData",
    "TimetableStopData",
    "TrackPositionData",
    "TrainData",
    "TrainPlatformData",
    "TrainStationData",
    "TrainVehicleData",
    "TransformData",
    "extract_belts",
    "extract_conduit_connectors",
    "extract_factory_buildings",
    "extract_factory_connections",
    "extract_factory_domain",
    "extract_inventory_items",
    "extract_lifts",
    "extract_pipe_connections",
    "extract_pipe_networks",
    "extract_pipes",
    "extract_platform_connections",
    "extract_power_circuits",
    "extract_power_info",
    "extract_power_storage",
    "extract_rail_signals",
    "extract_rail_tracks",
    "extract_railroad_subsystem",
    "extract_railroad_vehicles",
    "extract_resource_nodes",
    "extract_timetables",
    "extract_track_connections",
    "extract_train_platforms",
    "extract_train_stations",
    "extract_trains",
    "extract_world_summary_counts",
    "get_fluid_class_names",
    "heading_deg_from_xy",
    "is_fluid_item",
    "local_to_world_three",
    "local_to_world_unreal",
    "parse_docking_rule_set",
    "parse_inventory_item_struct",
    "parse_spline_data",
    "parse_transform_struct",
    "prop_bool",
    "prop_enum",
    "prop_float",
    "prop_float_opt",
    "prop_fluid_box_m3",
    "prop_ftext",
    "prop_int",
    "prop_int_opt",
    "prop_obj_ref",
    "prop_obj_ref_array",
    "prop_obj_ref_path",
    "prop_str",
    "quat_inverse",
    "quat_rotate_vec",
    "short_class_name",
    "station_forward_unreal",
    "unreal_cm_to_m",
    "unreal_to_map_2d",
    "unreal_to_three_pos",
    "unreal_to_three_quat",
]
