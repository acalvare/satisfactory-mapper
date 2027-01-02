"""Locked shared API contract (Pydantic v2) for Satisfactory Mapper.

All backend routes and auto-generated frontend TypeScript types
(frontend/src/types/api.ts via openapi-typescript) derive from these models.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Common Geometry & Shared Primitives
# ---------------------------------------------------------------------------


class Vec2M(BaseModel):
    x: float
    y: float


class Vec3M(BaseModel):
    x: float
    y: float
    z: float


class Quat(BaseModel):
    x: float
    y: float
    z: float
    w: float


class Bounds2D(BaseModel):
    min_x: float
    min_y: float
    max_x: float
    max_y: float


class Bounds3D(BaseModel):
    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float


class InputSupplySource(BaseModel):
    source_type: Literal["station_bay", "extractor", "factory"]
    station_id: str | None = None
    station_name: str | None = None
    bay_index: int | None = None
    is_mixed_sushi_bay: bool = False
    visiting_trains: list[str] = Field(default_factory=list)
    upstream_factory_ids: list[str] = Field(default_factory=list)
    upstream_factory_names: list[str] = Field(default_factory=list)
    includes_legacy: bool = False


class ItemRate(BaseModel):
    item_class: str
    display_name: str
    rate_per_min: float
    max_rate_per_min: float | None = None
    unit: Literal["items/min", "m3/min"] = "items/min"
    color: str = "#94a3b8"
    inferred: bool = False
    sources: list[InputSupplySource] = Field(default_factory=list)


class InventoryEntry(BaseModel):
    item_class: str
    display_name: str
    quantity: float
    unit: Literal["items", "m3"] = "items"
    fill_pct: float | None = None


MachineHealthStatus = Literal[
    "healthy",
    "starving",
    "back_pressured",
    "degraded",
    "standby",
    "no_recipe",
    "unpowered",
]

FactoryHealthStatus = Literal[
    "healthy",
    "degraded",
    "warning",
    "critical",
    "idle",
    "unpowered",
]

HealthStatus = Literal[
    "healthy",
    "starving",
    "back_pressured",
    "degraded",
    "warning",
    "critical",
    "idle",
    "standby",
    "no_recipe",
    "unpowered",
]

AlertSeverity = Literal["critical", "warning", "info"]

DockingDefinition = Literal["TDD_LoadUnloadOnce", "TDD_FullyLoadUnload"]


# ---------------------------------------------------------------------------
# Health, SSE Events & Snapshots
# ---------------------------------------------------------------------------


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    version: str = "0.1.0"
    game_version: str = "1.2.6"
    active_snapshot_id: int | None = None
    active_save_hash: str | None = None
    watcher_running: bool = False
    catalog_items_count: int = 0
    catalog_recipes_count: int = 0
    api_key_required: bool = False


class EventPayload(BaseModel):
    event_type: Literal[
        "snapshot_ingested",
        "snapshot_activated",
        "alert_updated",
        "export_verified",
        "proposal_created",
        "proposal_updated",
        "watcher_error",
        "heartbeat",
    ]
    timestamp: str
    snapshot_id: int | None = None
    save_hash: str | None = None
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class SnapshotSummary(BaseModel):
    id: int
    filename: str
    save_hash: str
    save_timestamp: str
    ingested_at: str
    build_version: int
    play_duration_sec: int
    is_edited_save: bool = False
    total_power_capacity_mw: float = 0.0
    total_power_consumption_mw: float = 0.0
    factory_count: int = 0
    train_count: int = 0
    alert_count_critical: int = 0
    alert_count_warning: int = 0
    is_active: bool = False


class SnapshotListResponse(BaseModel):
    active_snapshot_id: int | None = None
    snapshots: list[SnapshotSummary] = Field(default_factory=list)


class RescanResponse(BaseModel):
    status: Literal["ingested", "unchanged", "error"]
    snapshot_id: int | None = None
    save_hash: str | None = None
    filename: str | None = None
    message: str = ""


# ---------------------------------------------------------------------------
# Settings, Uploads & Dedicated Server API
# ---------------------------------------------------------------------------


class TerrainCalibration(BaseModel):
    enabled: bool = True
    image_url: str | None = None
    opacity: float = Field(default=0.55, ge=0.0, le=1.0)
    p1_img: Vec2M = Field(default_factory=lambda: Vec2M(x=0.0, y=0.0))
    p1_world_m: Vec2M = Field(default_factory=lambda: Vec2M(x=-3246.0, y=-3750.0))
    p2_img: Vec2M = Field(default_factory=lambda: Vec2M(x=1.0, y=1.0))
    p2_world_m: Vec2M = Field(default_factory=lambda: Vec2M(x=4253.0, y=3750.0))


class AppSettings(BaseModel):
    save_dir: str = ""
    poll_interval_sec: int = Field(default=15, ge=5, le=3600)
    belt_cut_threshold_m: float = Field(default=120.0, ge=10.0, le=2000.0)
    hide_legacy_default: bool = True
    server_api_url: str | None = None
    server_tls_fingerprint: str | None = None
    server_api_token_configured: bool = False
    terrain_calibration: TerrainCalibration = Field(default_factory=TerrainCalibration)
    docs_override_active: bool = False
    resource_lookup_count: int = 0
    plan_loaded: bool = False
    plan_name: str | None = None
    item_icons_count: int = 0


class AppSettingsUpdate(BaseModel):
    poll_interval_sec: int | None = Field(default=None, ge=5, le=3600)
    belt_cut_threshold_m: float | None = Field(default=None, ge=10.0, le=2000.0)
    hide_legacy_default: bool | None = None
    server_api_url: str | None = None
    server_tls_fingerprint: str | None = None
    terrain_calibration: TerrainCalibration | None = None


class CatalogUploadResponse(BaseModel):
    status: Literal["ok"] = "ok"
    items_count: int
    recipes_count: int
    buildings_count: int
    saved_to: str


class TerrainMapUploadResponse(BaseModel):
    status: Literal["ok"] = "ok"
    image_url: str
    calibration: TerrainCalibration


class ResourceLookupUploadResponse(BaseModel):
    status: Literal["ok"] = "ok"
    entries_loaded: int


class ItemIconsStatusResponse(BaseModel):
    cached_count: int
    total_catalog_items: int
    cached_item_classes: list[str] = Field(default_factory=list)


class ItemIconsFetchResponse(BaseModel):
    downloaded: int
    skipped: int
    failed: int
    total_cached: int
    cached_item_classes: list[str] = Field(default_factory=list)


class PlanUploadResponse(BaseModel):
    status: Literal["ok"] = "ok"
    plan_name: str
    phase: int | None = None
    factories_count: int
    train_routes_count: int
    stations_count: int
    warnings: list[str] = Field(default_factory=list)


class ServerSessionInfo(BaseModel):
    session_name: str
    save_name: str
    save_date_time: str | None = None
    is_edited_save: bool = False
    play_duration_sec: int = 0


class ServerStateResponse(BaseModel):
    configured: bool = False
    reachable: bool = False
    server_name: str | None = None
    active_session_name: str | None = None
    num_connected_players: int = 0
    player_limit: int = 0
    average_tick_rate: float | None = None
    is_game_running: bool = False
    is_game_paused: bool = False
    tls_fingerprint_pinned: bool = False
    sessions: list[ServerSessionInfo] = Field(default_factory=list)
    error: str | None = None


class ServerSaveRequest(BaseModel):
    save_name: str = Field(..., min_length=1, max_length=128)
    confirm_server_write: bool = Field(
        ...,
        description="Explicit user confirmation that the server will write a save file.",
    )


class ServerSaveResponse(BaseModel):
    status: Literal["saved", "error"]
    save_name: str
    message: str = ""


class ServerUploadRequest(BaseModel):
    export_id: int
    target_save_name: str = Field(..., min_length=1, max_length=128)
    confirm_local_client_tested: bool = Field(
        default=False,
        description="Optional backwards-compatibility flag; 4-layer automated verification is enforced by the server.",
    )
    confirm_server_write: bool = True


class ServerUploadResponse(BaseModel):
    status: Literal["uploaded", "blocked", "error"]
    uploaded_as: str | None = None
    load_save_game: Literal[False] = False
    collision_checked: bool = True
    is_edited_save_notice: str = (
        "Uploaded save leaves SaveDataHash unmodified and will be marked IsEditedSave by the game."
    )
    message: str = ""


# ---------------------------------------------------------------------------
# World Map
# ---------------------------------------------------------------------------


class MapRailTrack(BaseModel):
    actor_id: str
    points: list[Vec2M]
    length_m: float
    traffic_count: int = 0
    has_signal_issue: bool = False


class MapRailSignal(BaseModel):
    actor_id: str
    pos_m: Vec2M
    heading_deg: float
    is_path_signal: bool = False
    is_bidirectional: bool = False
    aspect: Literal["clear", "occupied", "error", "unknown"] = "unknown"
    inferred: bool = True


class StationBayChip(BaseModel):
    bay_index: int
    kind: Literal["freight", "fluid", "empty"]
    mode: Literal["load", "unload", "empty"]
    item_class: str | None = None
    item_name: str | None = None
    fill_pct: float = 0.0
    is_reversed: bool = False
    belt_count: int = 0
    connected_belt_cap_per_min: float = 0.0
    imbalance_warning: str | None = None


class StationVisitingTrain(BaseModel):
    train_id: str
    train_name: str


class FactoryTerminalStation(BaseModel):
    station_id: str
    raw_name: str
    concise_label: str
    physical_direction: Literal["import", "export", "mixed", "empty"]
    direction_mismatch: bool = False
    station_override_active: bool = False
    region_label: str | None = None
    bay_strip: list[StationBayChip] = Field(default_factory=list)
    visiting_trains: list[StationVisitingTrain] = Field(default_factory=list)


class StationOverrideRequest(BaseModel):
    factory_id: str | None = None
    notes: str | None = None


class StationOverrideResponse(BaseModel):
    station_id: str
    factory_id: str | None = None
    notes: str | None = None
    updated_at: str


class MapTrainStation(BaseModel):
    station_id: str
    name: str
    pos_m: Vec2M
    heading_deg: float
    platform_count: int
    is_docked: bool = False
    direction_ambiguous: bool = False
    raw_name: str = ""
    concise_label: str = ""
    physical_direction: Literal["import", "export", "mixed", "empty"] = "empty"
    direction_mismatch: bool = False
    parent_factory_id: str | None = None
    parent_factory_name: str | None = None
    station_override_active: bool = False
    region_label: str | None = None
    bay_strip: list[StationBayChip] = Field(default_factory=list)
    visiting_trains: list[StationVisitingTrain] = Field(default_factory=list)


class MapActiveTrain(BaseModel):
    train_id: str
    name: str
    pos_m: Vec2M
    heading_deg: float
    consist: str
    speed_m_s: float = 0.0
    is_derailed: bool = False
    stalled_inferred: bool = False
    is_docked: bool = False
    next_station_name: str | None = None
    issue_count: int = 0


class FactoryHoverBottleneckItem(BaseModel):
    item_class: str
    item_name: str
    color: str
    affected_machines: int
    total_recipe_machines: int
    demand_per_min: float
    unit: Literal["items/min", "m3/min"]
    reason: str | None = None
    live_rate_per_min: float | None = None
    required_rate_per_min: float | None = None
    source_kind: Literal[
        "train",
        "belt_pipe",
        "extractor",
        "unconnected",
        "onsite_belt_bottleneck",
        "onsite_underbuilt",
        "onsite_standby",
        "onsite_unpowered",
        "hybrid",
        "pipe_sloshing",
    ] | None = None
    source_badge: str | None = None
    causal_chain: str | None = None


class MapFactoryFootprint(BaseModel):
    factory_id: str
    name: str
    centroid_m: Vec2M
    polygon_m: list[Vec2M]
    machine_count: int
    active_machines: int
    avg_efficiency: float
    health_status: FactoryHealthStatus
    inferred_flags: list[str] = Field(default_factory=list)
    is_legacy: bool = False
    in_plan: bool = False
    power_mw: float = 0.0
    primary_outputs: list[ItemRate] = Field(default_factory=list)
    primary_output_item_class: str | None = None
    primary_output_item_name: str | None = None
    primary_output_color: str | None = None
    secondary_output_item_class: str | None = None
    secondary_output_item_name: str | None = None
    secondary_output_color: str | None = None
    is_power_plant: bool = False
    alert_count: int = 0
    station_count: int = 0
    attached_station_ids: list[str] = Field(default_factory=list)
    region_label: str | None = None
    missing_inputs: list[FactoryHoverBottleneckItem] = Field(default_factory=list)
    blocked_outputs: list[FactoryHoverBottleneckItem] = Field(default_factory=list)
    unpowered_machines: int = 0
    paused_machines: int = 0


class MapPowerCircuitSummary(BaseModel):
    circuit_id: int
    centroid_m: Vec2M
    capacity_mw: float
    consumption_mw: float
    deficit_inferred: bool = False


class MapResourceNode(BaseModel):
    actor_id: str
    node_kind: Literal["node", "geyser", "fracking_core", "fracking_satellite"]
    pos_m: Vec2M
    resource_class: str | None = None
    resource_name: str = "Unknown"
    purity: Literal["impure", "normal", "pure", "unmapped"] = "unmapped"
    is_tapped: bool = False
    miner_class: str | None = None
    extraction_rate_per_min: float = 0.0


class MissingSwitchBranchDetail(BaseModel):
    branch_index: int
    track_actor_id: str
    connection_id: str
    is_forced_default: bool
    is_blocked: bool
    polyline_m: list[Vec2M] = Field(default_factory=list)
    sample_station_names: list[str] = Field(default_factory=list)


class MissingSwitchControlDetail(BaseModel):
    switch_id: str
    connection_id: str
    parent_track_id: str
    pos_m: Vec3M
    region_label: str | None = None
    severity: AlertSeverity = "critical"
    nearby_signal_ids: list[str] = Field(default_factory=list)
    branches: list[MissingSwitchBranchDetail] = Field(default_factory=list)
    cutoff_station_ids: list[str] = Field(default_factory=list)
    cutoff_station_names: list[str] = Field(default_factory=list)
    trapped_train_ids: list[str] = Field(default_factory=list)
    trapped_train_names: list[str] = Field(default_factory=list)
    actively_targeting_train_names: list[str] = Field(default_factory=list)
    starved_factory_ids: list[str] = Field(default_factory=list)
    starved_factory_names: list[str] = Field(default_factory=list)
    summary: str


class WorldMapResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    save_timestamp: str
    plan_only: bool = False
    in_plan_factory_count: int = 0
    bounds_m: Bounds2D
    terrain_calibration: TerrainCalibration
    rail_tracks: list[MapRailTrack] = Field(default_factory=list)
    rail_signals: list[MapRailSignal] = Field(default_factory=list)
    missing_switch_controls: list[MissingSwitchControlDetail] = Field(default_factory=list)
    stations: list[MapTrainStation] = Field(default_factory=list)
    trains: list[MapActiveTrain] = Field(default_factory=list)
    factories: list[MapFactoryFootprint] = Field(default_factory=list)
    power_circuits: list[MapPowerCircuitSummary] = Field(default_factory=list)
    resource_nodes: list[MapResourceNode] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Factories, 3D Layout & 2D Logical Flow
# ---------------------------------------------------------------------------


class FactorySummary(BaseModel):
    factory_id: str
    name: str
    custom_name: str | None = None
    is_legacy: bool = False
    linked_plan_id: str | None = None
    in_plan: bool = False
    centroid_m: Vec3M
    machine_count: int
    active_machines: int
    avg_efficiency: float
    health_status: FactoryHealthStatus
    inferred_flags: list[str] = Field(default_factory=list)
    power_mw: float
    outputs: list[ItemRate] = Field(default_factory=list)
    inputs: list[ItemRate] = Field(default_factory=list)
    serving_stations: list[str] = Field(default_factory=list)
    alert_count: int = 0
    station_count: int = 0
    attached_station_ids: list[str] = Field(default_factory=list)
    region_label: str | None = None


class FactoryListResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    hide_legacy: bool
    plan_only: bool = False
    in_plan_factory_count: int = 0
    factories: list[FactorySummary] = Field(default_factory=list)


class MachineDetail(BaseModel):
    actor_id: str
    building_class: str
    building_name: str
    recipe_class: str | None = None
    recipe_name: str | None = None
    pos_m: Vec3M
    clock_pct: float = 100.0
    somersloop_count: int = 0
    production_boost_pct: float = 100.0
    power_mw: float = 0.0
    power_source: Literal["saved_target", "formula_inferred"] = "saved_target"
    is_producing: bool = False
    is_paused: bool = False
    efficiency_5m: float = 0.0
    health_status: MachineHealthStatus = "healthy"
    inferred_flags: list[str] = Field(default_factory=list)
    input_inventory: list[InventoryEntry] = Field(default_factory=list)
    output_inventory: list[InventoryEntry] = Field(default_factory=list)


class FactoryAlertRef(BaseModel):
    fingerprint: str
    severity: AlertSeverity
    code: str
    title: str
    inferred: bool = False


class FactoryExtractorDetail(BaseModel):
    actor_id: str
    building_class: str
    building_name: str
    resource_class: str | None = None
    resource_name: str = "Unknown"
    purity: str = "unknown"
    clock_pct: float = 100.0
    live_efficiency: float = 0.0
    health_status: HealthStatus = "healthy"
    power_mw: float = 0.0
    rate_per_min: float = 0.0
    rate_inferred: bool = False
    shared_factory_count: int = 1
    distance_m: float = 0.0
    pos_m: Vec3M


class ManifoldMachineHop3D(BaseModel):
    actor_id: str
    hop_index: int
    recipe_name: str | None = None
    efficiency_pct: float
    fluid_buffer_m3: float
    pos_local_m: Vec3M


class ManifoldHeatStripItem(BaseModel):
    actor_id: str
    hop_index: int
    recipe_name: str | None = None
    efficiency_pct: float
    fluid_buffer_m3: float


class FixBeacon3D(BaseModel):
    beacon_id: str
    actor_id: str | None = None
    pos_local_m: Vec3M
    label: str
    sublabel: str | None = None
    role: Literal[
        "entry_junction",
        "tail_junction",
        "dismantle_gen",
        "wire_gen",
        "mk1_upgrade",
        "headlift_pump",
        "backed_up_extractor",
    ]
    step_number: int | None = None


class FixGuideLine3D(BaseModel):
    line_id: str
    kind: Literal["bypass_pipe", "power_wire"]
    label: str
    points_local_m: list[Vec3M]


class FixStep3D(BaseModel):
    step_number: int
    title: str
    detail: str
    focus_pos_local_m: Vec3M | None = None


class GeneratorSiteFuelBudget(BaseModel):
    max_fuel_per_min: float
    fuel_item_name: str
    fuel_per_gen_per_min: float
    max_supported_gens: int
    total_built_gens: int
    main_grid_gens: int
    starved_main_grid_gens: int
    isolated_gens: int
    isolated_burning_gens: int
    excess_gens: int
    dismantle_count: int
    wire_count: int
    wasted_fuel_per_min: float
    wasted_capacity_mw: float
    shared_pipe_network_ids: list[int] = Field(default_factory=list)
    dead_circuit_ids: list[int] = Field(default_factory=list)


class DiagnosticFixOverlay3D(BaseModel):
    overlay_id: str
    kind: Literal[
        "fluid_sloshing",
        "mk1_pipe_bottleneck",
        "headlift_deficit",
        "isolated_generators",
    ]
    severity: AlertSeverity
    title: str
    summary: str
    pipe_network_id: int | None = None
    fluid_item_class: str | None = None
    fluid_item_name: str | None = None
    demand_m3_min: float | None = None
    min_cut_cap_m3_min: float | None = None
    machine_hops: list[ManifoldMachineHop3D] = Field(default_factory=list)
    highlighted_pipe_ids: list[str] = Field(default_factory=list)
    highlighted_pipe_role: Literal[
        "near_cap_trunk",
        "mk1_bottleneck",
        "headlift_climb",
        "shared_fuel_theft",
    ] | None = None
    highlighted_actor_ids: list[str] = Field(default_factory=list)
    beacons: list[FixBeacon3D] = Field(default_factory=list)
    guide_lines: list[FixGuideLine3D] = Field(default_factory=list)
    steps: list[FixStep3D] = Field(default_factory=list)
    fuel_budget: GeneratorSiteFuelBudget | None = None


class SmartSplitterSummary(BaseModel):
    actor_id: str
    building_class: str
    rules: dict[str, list[str]] = Field(default_factory=dict)
    feeds_sink: bool = False
    has_mixed_input: bool = False


class FactoryLogisticsSinksAndSplitters(BaseModel):
    awesome_sink_count: int = 0
    overflow_protected_items: list[str] = Field(default_factory=list)
    smart_splitters: list[SmartSplitterSummary] = Field(default_factory=list)


class FactoryPipeNetworkSummary(BaseModel):
    pipe_network_id: int
    fluid_item_class: str | None = None
    fluid_item_name: str | None = None
    demand_m3_min: float = 0.0
    min_cut_cap_m3_min: float = 0.0
    is_looped: bool = False
    has_recycled_byproduct_input: bool = False
    extractor_avg_eff: float | None = None
    tail_consumer_min_eff: float | None = None


class FactoryDetail(FactorySummary):
    notes: str | None = None
    merged_into_key: str | None = None
    detail_level: Literal["summary", "full"] = "full"
    healthy_machines_omitted: int = 0
    machines: list[MachineDetail] = Field(default_factory=list)
    recipe_summary: list[dict[str, Any]] = Field(default_factory=list)
    alerts: list[FactoryAlertRef] = Field(default_factory=list)
    attached_stations: list[FactoryTerminalStation] = Field(default_factory=list)
    extractors: list[FactoryExtractorDetail] = Field(default_factory=list)
    fix_overlays: list[DiagnosticFixOverlay3D] = Field(default_factory=list)
    logistics_sinks_and_splitters: FactoryLogisticsSinksAndSplitters | None = None
    pipe_networks: list[FactoryPipeNetworkSummary] = Field(default_factory=list)


class FactoryOverrideRequest(BaseModel):
    custom_name: str | None = None
    is_legacy: bool | None = None
    merged_into_key: str | None = None
    linked_plan_id: str | None = None
    clear_linked_plan: bool = False
    notes: str | None = None
    manual_actor_ids: list[str] | None = None


class FactoryOverrideResponse(BaseModel):
    factory_id: str
    custom_name: str | None = None
    is_legacy: bool = False
    merged_into_key: str | None = None
    linked_plan_id: str | None = None
    notes: str | None = None
    updated_at: str


class FloorLevel3D(BaseModel):
    level_index: int
    z_m: float
    machine_count: int
    label: str


class MachinePortIO3D(BaseModel):
    item_class: str
    item_name: str
    item_color: str
    live_per_min: float
    max_per_min: float
    fill_pct: float
    is_fluid: bool = False
    status: Literal["ok", "starving", "full"] = "ok"


class SplitterSortRule3D(BaseModel):
    output_index: int
    direction: Literal["Left", "Center", "Right"]
    item_class: str
    item_name: str
    color: str
    is_special: bool = False


class BuildingInstance3D(BaseModel):
    actor_id: str
    building_class: str
    building_name: str
    category: str
    pos_m: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    size_m: tuple[float, float, float]
    floor_index: int = 0
    health_status: MachineHealthStatus = "healthy"
    inferred_flags: list[str] = Field(default_factory=list)
    recipe_name: str | None = None
    clock_pct: float = 100.0
    somersloop_count: int = 0
    power_mw: float = 0.0
    efficiency_5m: float = 0.0
    output_item_class: str | None = None
    output_item_color: str | None = None
    inputs_io: list[MachinePortIO3D] = Field(default_factory=list)
    outputs_io: list[MachinePortIO3D] = Field(default_factory=list)
    is_smart_splitter: bool = False
    sort_rules: list[SplitterSortRule3D] = Field(default_factory=list)


class SplineControlPoint3D(BaseModel):
    pos_m: tuple[float, float, float]
    arrive_tangent_m: tuple[float, float, float]
    leave_tangent_m: tuple[float, float, float]


class SplineFlow3D(BaseModel):
    actor_id: str
    kind: Literal["belt", "pipe"]
    building_class: str
    tier: int = 1
    max_rate: float = 60.0
    control_points: list[SplineControlPoint3D]
    traced_item_class: str | None = None
    traced_item_name: str | None = None
    traced_color: str = "#64748b"
    inferred: bool = True


class LiftFlow3D(BaseModel):
    actor_id: str
    building_class: str
    tier: int = 1
    max_rate: float = 60.0
    bottom_m: tuple[float, float, float]
    top_m: tuple[float, float, float]
    quat: tuple[float, float, float, float]
    traced_item_class: str | None = None
    traced_item_name: str | None = None
    traced_color: str = "#64748b"
    inferred: bool = True


class ItemColorLegend(BaseModel):
    item_class: str
    display_name: str
    color: str
    unit: Literal["items/min", "m3/min"] = "items/min"


class StationBay3D(BaseModel):
    platform_id: str
    bay_index: int
    kind: Literal["freight", "fluid", "empty"]
    mode: Literal["load", "unload", "empty"]
    item_class: str | None = None
    item_name: str | None = None
    item_color: str | None = None
    fill_pct: float = 0.0
    live_rate_per_min: float = 0.0
    max_rate_per_min: float = 0.0
    pos_m: list[float]
    quat: list[float]
    connected_spline_ids: list[str] = Field(default_factory=list)


class StationVisitingTrain3D(BaseModel):
    train_id: str
    train_name: str
    is_docked: bool = False
    consist_slots: list[str] = Field(default_factory=list)


class StationOverlay3D(BaseModel):
    station_id: str
    raw_name: str
    concise_label: str
    physical_direction: Literal["import", "export", "mixed", "empty"] = "empty"
    direction_mismatch: bool = False
    pos_m: list[float]
    quat: list[float]
    total_live_rate_per_min: float = 0.0
    rate_unit: Literal["items/min", "m3/min", "mixed"] | None = None
    docked_train_id: str | None = None
    visiting_trains: list[StationVisitingTrain3D] = Field(default_factory=list)
    bays: list[StationBay3D] = Field(default_factory=list)


class RecipeBank3D(BaseModel):
    bank_id: str
    floor_index: int
    building_name: str
    recipe_name: str
    machine_count: int
    avg_efficiency: float
    health_status: HealthStatus
    pos_m: list[float]
    input_summary: str
    output_summary: str
    output_item_class: str | None = None
    output_item_color: str | None = None


class BoundaryCapItem(BaseModel):
    item_class: str
    item_name: str
    color: str


class BoundaryCap3D(BaseModel):
    cap_id: str
    pos_m: list[float]
    direction: list[float]
    flow_role: Literal["source", "sink"]
    kind: Literal["belt", "pipe"]
    item_class: str | None = None
    item_name: str | None = None
    item_color: str = "#94a3b8"
    label: str
    detail: str = ""
    items: list[BoundaryCapItem] = Field(default_factory=list)
    is_mixed: bool = False
    station_bay_label: str | None = None


class FactoryLayout3D(BaseModel):
    snapshot_id: int
    factory_id: str
    factory_name: str
    origin_m: Vec3M
    bounds_m: Bounds3D
    floors: list[FloorLevel3D] = Field(default_factory=list)
    instances: list[BuildingInstance3D] = Field(default_factory=list)
    splines: list[SplineFlow3D] = Field(default_factory=list)
    lifts: list[LiftFlow3D] = Field(default_factory=list)
    item_legend: list[ItemColorLegend] = Field(default_factory=list)
    stations_3d: list[StationOverlay3D] = Field(default_factory=list)
    recipe_banks: list[RecipeBank3D] = Field(default_factory=list)
    boundary_caps: list[BoundaryCap3D] = Field(default_factory=list)
    fix_overlays: list[DiagnosticFixOverlay3D] = Field(default_factory=list)


class Flow2DNode(BaseModel):
    id: str
    label: str
    kind: Literal["input", "recipe_stage", "output", "sink", "station", "storage"]
    building_name: str | None = None
    machine_count: int = 0
    avg_efficiency: float = 0.0
    health_status: FactoryHealthStatus = "healthy"
    power_mw: float = 0.0
    theoretical_rate_per_min: float = 0.0
    live_rate_per_min: float = 0.0


class Flow2DEdge(BaseModel):
    id: str
    source: str
    target: str
    item_class: str
    item_name: str
    color: str = "#94a3b8"
    unit: Literal["items/min", "m3/min"] = "items/min"
    theoretical_rate_per_min: float = 0.0
    live_rate_per_min: float = 0.0
    inferred: bool = True


class FactoryFlow2D(BaseModel):
    snapshot_id: int
    factory_id: str
    factory_name: str
    nodes: list[Flow2DNode] = Field(default_factory=list)
    edges: list[Flow2DEdge] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Trains, Stations, Loop Optimizer & Surgical Patcher
# ---------------------------------------------------------------------------


class TrainDiagnostic(BaseModel):
    code: Literal[
        "FLIPPED_PLATFORM_MODE",
        "NOOP_STOP",
        "MISSING_NONE_FILTER",
        "CAR_BAY_MISMATCH",
        "THROUGHPUT_SHORTFALL",
        "BACKTRACKING_LOOP",
        "UNREACHABLE_STOP",
        "SELF_DRIVING_DISABLED",
        "DERAILED",
        "STALLED",
        "DOCKED_AT_SAVE",
        "MISSING_RAILROAD_SWITCH_CONTROL",
        "TRAIN_LOOPING_WITHOUT_DOCKING",
    ]
    severity: AlertSeverity
    message: str
    inferred: bool = False
    stop_index: int | None = None
    station_id: str | None = None
    platform_actor_id: str | None = None
    slot_index: int | None = None


class TrainVehicleSlot(BaseModel):
    slot_index: int
    actor_id: str
    vehicle_kind: Literal["locomotive", "freight_wagon"]
    class_name: str
    is_orientation_reversed: bool = False
    cargo_type: Literal["empty", "solid", "fluid", "na"] = "na"
    fill_pct: float = 0.0
    inventory: list[InventoryEntry] = Field(default_factory=list)


class DockingRuleSetSchema(BaseModel):
    docking_definition: DockingDefinition = "TDD_LoadUnloadOnce"
    dock_for_duration: float = Field(default=15.0, ge=0.0)
    is_duration_and_rule: bool = False
    ignore_if_blocked_by_filters: bool = False
    load_filter_descriptors: list[str] = Field(default_factory=list)
    unload_filter_descriptors: list[str] = Field(default_factory=list)


class TimetableStopDetail(BaseModel):
    stop_index: int
    station_id: str
    station_identifier_path: str
    station_name: str
    is_current_stop: bool = False
    docking_rule_set: DockingRuleSetSchema
    distance_to_next_m: float | None = None
    reachable_from_prev: bool = True
    raw_name: str = ""
    concise_label: str = ""
    physical_direction: Literal["import", "export", "mixed", "empty"] = "empty"
    direction_mismatch: bool = False
    parent_factory_id: str | None = None
    parent_factory_name: str | None = None
    station_override_active: bool = False
    bay_strip: list[StationBayChip] = Field(default_factory=list)
    visiting_trains: list[StationVisitingTrain] = Field(default_factory=list)


class SlotBayMatch(BaseModel):
    slot_index: int
    vehicle_kind: Literal["locomotive", "freight_wagon"]
    vehicle_reversed: bool = False
    cargo_type: Literal["empty", "solid", "fluid", "na"] = "na"
    bay_index: int | None = None
    platform_actor_id: str | None = None
    platform_kind: Literal["station", "freight", "fluid", "empty", "none"] = "none"
    platform_mode: Literal["load", "unload", "na"] = "na"
    platform_reversed: bool = False
    mode_matches_filters: bool = True
    can_dock_compatible: bool = True
    notes: str | None = None


class StopBayAlignment(BaseModel):
    stop_index: int
    station_id: str
    station_name: str
    reversed_approach_possible: bool = False
    slots: list[SlotBayMatch] = Field(default_factory=list)


class CarCapacityDetail(BaseModel):
    slot_index: int
    item_class: str | None = None
    item_name: str | None = None
    cargo_type: Literal["empty", "solid", "fluid"] = "empty"
    stack_size: int | None = None
    car_capacity_units: float = 0.0
    unit: Literal["items", "m3"] = "items"
    max_throughput_per_min: float = 0.0
    estimated_demand_per_min: float | None = None
    fleet_train_count: int = 1
    fleet_max_throughput_per_min: float | None = None
    fleet_demand_per_min: float | None = None


class TrainSummary(BaseModel):
    train_id: str
    actor_id: str
    timetable_actor_id: str | None = None
    name: str
    has_explicit_name: bool = True
    consist: str
    loco_count: int
    wagon_count: int
    has_rear_loco: bool = False
    is_push_pull: bool = False
    self_driving_enabled: bool = True
    has_timetable: bool = True
    stop_count: int = 0
    current_stop_index: int = 0
    is_docked: bool = False
    docked_station_id: str | None = None
    is_derailed: bool = False
    stalled_inferred: bool = False
    looping_without_docking: bool = False
    loop_distance_m: float = 0.0
    est_loop_min: float = 0.0
    max_car_fill_pct: float = 0.0
    total_load_delta_rate: float | None = None
    total_unload_delta_rate: float | None = None
    issue_count: int = 0
    diagnostics: list[TrainDiagnostic] = Field(default_factory=list)


class TrainDetail(TrainSummary):
    pos_m: Vec3M
    play_duration_sec: int = 0
    delta_play_sec: int | None = None
    simulation_paused: bool = False
    vehicles: list[TrainVehicleSlot] = Field(default_factory=list)
    stops: list[TimetableStopDetail] = Field(default_factory=list)
    bay_alignments: list[StopBayAlignment] = Field(default_factory=list)
    car_capacities: list[CarCapacityDetail] = Field(default_factory=list)
    route_polyline: list[Vec2M] = Field(default_factory=list)


class TrainListResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    plan_only: bool = False
    play_duration_sec: int = 0
    delta_play_sec: int | None = None
    simulation_paused: bool = False
    trains: list[TrainSummary] = Field(default_factory=list)


class PlatformBayDetail(BaseModel):
    bay_index: int
    actor_id: str
    class_name: str
    platform_kind: Literal["freight", "fluid", "empty"]
    is_load_mode: bool | None = None
    is_orientation_reversed: bool = False
    has_docked_actor: bool = False
    is_load_unloading: bool = False
    can_flip_safely: bool = True
    flip_block_reason: str | None = None
    inventory: list[InventoryEntry] = Field(default_factory=list)
    fill_pct: float = 0.0
    smoothed_load_rate_raw: float | None = None
    smoothed_load_rate_unit_unverified: bool = True
    delta_rate_per_min: float | None = None
    belt_count: int = 0
    connected_belt_cap_per_min: float = 0.0
    imbalance_warning: str | None = None


class StationDetail(BaseModel):
    station_id: str
    actor_id: str
    identifier_path: str
    name: str
    pos_m: Vec3M
    heading_deg: float
    direction_ambiguous: bool = False
    is_docked: bool = False
    docking_locomotive: str | None = None
    platforms: list[PlatformBayDetail] = Field(default_factory=list)
    serving_train_ids: list[str] = Field(default_factory=list)
    serving_train_names: list[str] = Field(default_factory=list)
    raw_name: str = ""
    concise_label: str = ""
    physical_direction: Literal["import", "export", "mixed", "empty"] = "empty"
    direction_mismatch: bool = False
    parent_factory_id: str | None = None
    parent_factory_name: str | None = None
    station_override_active: bool = False
    region_label: str | None = None
    bay_strip: list[StationBayChip] = Field(default_factory=list)
    visiting_trains: list[StationVisitingTrain] = Field(default_factory=list)


class StationListResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    stations: list[StationDetail] = Field(default_factory=list)


class OptimizeLoopRequest(BaseModel):
    mode: Literal["cyclic", "car_simulated"] = "car_simulated"


class CarSimStep(BaseModel):
    stop_index: int
    station_name: str
    car_fills_pct: dict[int, float] = Field(default_factory=dict)
    overflow_detected: bool = False
    contamination_detected: bool = False


class OptimizeLoopResponse(BaseModel):
    train_id: str
    mode: Literal["cyclic", "car_simulated"]
    algorithm_used: Literal["held_karp_exact", "two_opt_annealing", "unchanged"]
    feasible: bool = True
    infeasibility_reason: str | None = None
    current_order: list[int]
    optimized_order: list[int]
    current_distance_m: float
    optimized_distance_m: float
    distance_saved_m: float
    current_loop_min: float
    optimized_loop_min: float
    time_saved_min: float
    proposed_stops: list[TimetableStopDetail] = Field(default_factory=list)
    car_simulation_trace: list[CarSimStep] = Field(default_factory=list)
    map_polyline_before: list[Vec2M] = Field(default_factory=list)
    map_polyline_after: list[Vec2M] = Field(default_factory=list)


# Patcher operations (discriminated union)


class PatchOpSetTimetable(BaseModel):
    op: Literal["set_timetable"] = "set_timetable"
    train_id: str
    stops: list[TimetableStopDetail] = Field(..., max_length=100)


class PatchOpCloneTimetable(BaseModel):
    op: Literal["clone_timetable"] = "clone_timetable"
    source_train_id: str
    target_train_id: str


class PatchOpFlipPlatformMode(BaseModel):
    op: Literal["flip_platform_mode"] = "flip_platform_mode"
    platform_actor_id: str
    target_is_load_mode: bool


class PatchOpRenameTrain(BaseModel):
    op: Literal["rename_train"] = "rename_train"
    train_id: str
    new_name: str = Field(..., min_length=1, max_length=128)


class PatchOpRenameStation(BaseModel):
    op: Literal["rename_station"] = "rename_station"
    station_id: str
    new_name: str = Field(..., min_length=1, max_length=128)


class PatchOpSetSelfDriving(BaseModel):
    op: Literal["set_self_driving"] = "set_self_driving"
    train_id: str
    enabled: bool


PatchOperation = Annotated[
    PatchOpSetTimetable
    | PatchOpCloneTimetable
    | PatchOpFlipPlatformMode
    | PatchOpRenameTrain
    | PatchOpRenameStation
    | PatchOpSetSelfDriving,
    Field(discriminator="op"),
]


class PatchDiffItem(BaseModel):
    target_type: Literal["train", "timetable", "station", "platform"]
    target_id: str
    target_name: str
    field: str
    before: Any
    after: Any
    warning: str | None = None


class PatchPreviewRequest(BaseModel):
    source_snapshot_id: int
    operations: list[PatchOperation] = Field(..., min_length=1)
    allow_docked_override: bool = False


class UnreachableLegSchema(BaseModel):
    from_station_id: str
    from_station_name: str
    to_station_id: str
    to_station_name: str
    reason: str = "no directed rail path"


class PatchTrainRouteMetrics(BaseModel):
    train_id: str
    train_name: str
    before_distance_m: float = 0.0
    after_distance_m: float = 0.0
    before_est_loop_min: float = 0.0
    after_est_loop_min: float = 0.0
    unreachable_legs: list[UnreachableLegSchema] = Field(default_factory=list)


class ConsistAlignmentWarning(BaseModel):
    train_id: str
    train_name: str
    station_id: str
    station_name: str
    stop_index: int
    wagon_count: int
    bay_index: int
    item_class: str | None = None
    item_name: str | None = None
    message: str


class ItemThroughputImpact(BaseModel):
    item_class: str
    item_name: str
    unit: Literal["items/min", "m3/min"] = "items/min"
    before_capacity_per_min: float = 0.0
    after_capacity_per_min: float = 0.0
    required_per_min: float = 0.0
    margin_pct: float | None = None
    affected_station_names: list[str] = Field(default_factory=list)
    serving_train_names: list[str] = Field(default_factory=list)
    is_shortfall: bool = False
    warning: str | None = None


class MainlineObstructionWarning(BaseModel):
    code: Literal["MAINLINE_OBSTRUCTION_RISK"] = "MAINLINE_OBSTRUCTION_RISK"
    train_id: str
    train_name: str
    pos_m: Vec2M
    blocked_train_ids: list[str] = Field(default_factory=list)
    blocked_train_names: list[str] = Field(default_factory=list)
    message: str


class SimulateRouteRequest(BaseModel):
    station_ids: list[str] = Field(..., min_length=2, max_length=100)
    wagon_count: int = Field(default=4, ge=1, le=20)
    optimize_order: bool = True
    load_cycle_sec: float = Field(default=27.0, ge=0.0, le=300.0)


class SimulatedLegDetail(BaseModel):
    from_station_id: str
    from_station_name: str
    to_station_id: str
    to_station_name: str
    distance_m: float | None = None
    reachable: bool = True


class SimulatedCarThroughput(BaseModel):
    stack_size: int
    label: str
    per_car_per_min: float
    fleet_per_min: float
    unit: Literal["items/min", "m3/min"] = "items/min"


class SimulateRouteResponse(BaseModel):
    ordered_station_ids: list[str]
    ordered_station_names: list[str]
    optimized: bool
    wagon_count: int
    total_distance_m: float
    est_loop_min: float
    original_distance_m: float | None = None
    original_est_loop_min: float | None = None
    distance_saved_m: float = 0.0
    legs: list[SimulatedLegDetail] = Field(default_factory=list)
    unreachable_legs: list[UnreachableLegSchema] = Field(default_factory=list)
    throughput_by_stack_size: list[SimulatedCarThroughput] = Field(default_factory=list)


class PatchPreviewResponse(BaseModel):
    source_snapshot_id: int
    source_save_hash: str
    latest_snapshot_id: int
    snapshot_drifted: bool = False
    rollback_window_sec: int = 0
    is_edited_save_notice: str = (
        "Exported save leaves SaveDataHash unmodified per Coffee Stain guidance and will be flagged IsEditedSave."
    )
    can_export: bool = True
    blocking_errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    diffs: list[PatchDiffItem] = Field(default_factory=list)
    affected_trains: list[str] = Field(default_factory=list)
    affected_stations: list[str] = Field(default_factory=list)
    affected_platforms: list[str] = Field(default_factory=list)
    route_metrics: list[PatchTrainRouteMetrics] = Field(default_factory=list)
    consist_alignment_warnings: list[ConsistAlignmentWarning] = Field(default_factory=list)
    item_throughput_impacts: list[ItemThroughputImpact] = Field(default_factory=list)
    mainline_obstruction_warnings: list[MainlineObstructionWarning] = Field(default_factory=list)


class PatchVerificationCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class PatchExportRequest(BaseModel):
    source_snapshot_id: int
    output_save_name: str = Field(..., min_length=1, max_length=128)
    operations: list[PatchOperation] = Field(..., min_length=1)
    allow_docked_override: bool = False
    acknowledge_snapshot_drift: bool = False


class PatchExportResponse(BaseModel):
    export_id: int
    source_snapshot_id: int
    output_save_name: str
    output_path: str
    backup_path: str
    verified: bool
    verification_checks: list[PatchVerificationCheck] = Field(default_factory=list)
    local_client_tested: bool = False
    rollback_window_sec: int = 0
    is_edited_save_notice: str = (
        "Exported save leaves SaveDataHash unmodified per Coffee Stain guidance and will be flagged IsEditedSave."
    )
    diffs: list[PatchDiffItem] = Field(default_factory=list)


class MarkTestedRequest(BaseModel):
    tested: bool = True
    notes: str | None = None


class ExportAuditRecord(BaseModel):
    id: int
    created_at: str
    source_snapshot_id: int
    source_save: str
    output_save_name: str
    output_path: str
    backup_path: str
    verified: bool
    local_client_tested: bool
    uploaded_as: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)


class ExportAuditListResponse(BaseModel):
    exports: list[ExportAuditRecord] = Field(default_factory=list)


PatchProposalStatus = Literal["pending", "staged", "dismissed"]


class PatchProposalCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    rationale: str = ""
    created_by: str = "agent"
    source_snapshot_id: int | None = None
    operations: list[PatchOperation] = Field(..., min_length=1)


class PatchProposalUpdateRequest(BaseModel):
    status: PatchProposalStatus
    resolution_note: str | None = None


class PatchProposalRecord(BaseModel):
    id: int
    title: str
    rationale: str
    created_by: str
    source_snapshot_id: int
    operations: list[PatchOperation]
    status: PatchProposalStatus
    resolution_note: str | None = None
    created_at: str
    updated_at: str
    preview: PatchPreviewResponse | None = None


class PatchProposalListResponse(BaseModel):
    pending_count: int
    proposals: list[PatchProposalRecord] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Observability Suite
# ---------------------------------------------------------------------------


ItemTierKey = Literal["project", "advanced", "mid_tier", "basic", "raw", "fuel"]


class ItemBalanceRow(BaseModel):
    item_class: str
    display_name: str
    form: str
    unit: Literal["items/min", "m3/min"] = "items/min"
    stack_size: int = 100
    color: str = "#94a3b8"
    tier: ItemTierKey = "basic"
    tier_code: str = "T2"
    tier_label: str = "Basic Parts & Ingots"
    tier_rank: int = 3
    max_prod: float = 0.0
    live_prod: float = 0.0
    max_cons: float = 0.0
    live_cons: float = 0.0
    net_max: float = 0.0
    net_live: float = 0.0
    rail_capacity: float = 0.0
    sink_rate: float = 0.0
    stored_total: float = 0.0
    producer_count: int = 0
    consumer_count: int = 0
    status: Literal["surplus", "balanced", "deficit", "unused"] = "balanced"
    sparkline_live_prod: list[float] = Field(default_factory=list)
    sparkline_net: list[float] = Field(default_factory=list)
    delta_live_prod: float | None = None
    delta_net: float | None = None
    history_snapshot_count: int = 0


class BalanceSheetResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    hide_legacy: bool
    plan_only: bool = False
    items: list[ItemBalanceRow] = Field(default_factory=list)


class ItemLocationEntry(BaseModel):
    kind: Literal["producer", "consumer", "storage", "platform", "freight_car", "sink"]
    entity_id: str
    label: str
    factory_id: str | None = None
    factory_name: str | None = None
    pos_m: Vec3M
    rate_per_min: float = 0.0
    stored_units: float = 0.0
    unit: Literal["items", "m3"] = "items"


class ItemLocationsResponse(BaseModel):
    snapshot_id: int
    item_class: str
    display_name: str
    locations: list[ItemLocationEntry] = Field(default_factory=list)


class GeneratorSummary(BaseModel):
    building_class: str
    building_name: str
    count: int
    active_count: int
    capacity_mw: float
    production_mw: float
    fuel_item_class: str | None = None
    fuel_item_name: str | None = None


class FuelSupplyStatus(BaseModel):
    fuel_item_class: str
    fuel_item_name: str
    unit: Literal["items/min", "m3/min"] = "items/min"
    demand_per_min: float
    supply_per_min: float
    buffer_units: float
    minutes_of_buffer: float | None = None
    status: Literal["healthy", "tight", "deficit"] = "healthy"


class PowerConsumerSummary(BaseModel):
    factory_id: str | None = None
    label: str
    consumption_mw: float
    max_consumption_mw: float
    machine_count: int


class PowerCircuitDetail(BaseModel):
    """Power circuit summary using computed circuit balance (deficit_inferred)."""

    circuit_id: int
    capacity_mw: float
    production_mw: float
    consumption_mw: float
    max_consumption_mw: float
    headroom_mw: float
    utilization_pct: float
    battery_count: int = 0
    battery_stored_mwh: float = 0.0
    battery_capacity_mwh: float = 0.0
    battery_pct: float = 0.0
    deficit_inferred: bool = False
    inferred: bool = True
    alien_power_boost_pct: float = 0.0
    is_isolated_dead: bool = False
    wasting_fuel_gens: int = 0
    wasted_fuel_per_min: float = 0.0
    wasted_capacity_mw: float = 0.0
    fuel_item_name: str | None = None
    fuel_unit: Literal["items/min", "m3/min"] | None = None
    generators: list[GeneratorSummary] = Field(default_factory=list)
    fuel_supplies: list[FuelSupplyStatus] = Field(default_factory=list)
    top_consumers: list[PowerConsumerSummary] = Field(default_factory=list)


class PowerGridResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    total_capacity_mw: float
    total_production_mw: float
    total_consumption_mw: float
    total_max_consumption_mw: float
    total_battery_stored_mwh: float
    total_battery_capacity_mwh: float
    circuits: list[PowerCircuitDetail] = Field(default_factory=list)


class RailSignalIssue(BaseModel):
    code: Literal[
        "MISSING_PATH_BEFORE_JUNCTION",
        "MISSING_BLOCK_AFTER_JUNCTION",
        "UNPAIRED_TWO_WAY_SIGNAL",
        "MISSING_STATION_EXIT_SIGNAL",
        "UNREACHABLE_STOP",
        "AMBIGUOUS_STATION_DIRECTION",
        "MISSING_RAILROAD_SWITCH_CONTROL",
    ]
    severity: AlertSeverity
    title: str
    detail: str
    inferred: bool = False
    pos_m: Vec3M | None = None
    actor_id: str | None = None
    station_id: str | None = None
    train_id: str | None = None


class RailSegmentSummary(BaseModel):
    actor_id: str
    length_m: float
    is_bidirectional: bool = False
    signal_count: int = 0
    traffic_trains: int = 0


class RailDiagnosticsResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    total_tracks: int
    total_length_m: float
    block_signals: int
    path_signals: int
    bidirectional_pairs: int
    stations_count: int
    issues: list[RailSignalIssue] = Field(default_factory=list)
    segments: list[RailSegmentSummary] = Field(default_factory=list)
    missing_switch_controls: list[MissingSwitchControlDetail] = Field(default_factory=list)


RailSignalsResponse = RailDiagnosticsResponse


class MacroGraphNode(BaseModel):
    id: str
    label: str
    kind: Literal["factory", "station", "resource_hub"]
    health_status: FactoryHealthStatus = "healthy"
    is_legacy: bool = False
    pos_m: Vec2M
    power_mw: float = 0.0
    machine_count: int = 0


class MacroGraphEdge(BaseModel):
    id: str
    source: str
    target: str
    transport_mode: Literal["train", "belt", "pipe", "drone"]
    train_id: str | None = None
    train_name: str | None = None
    source_station_name: str | None = None
    target_station_name: str | None = None
    item_class: str
    item_name: str
    color: str = "#94a3b8"
    rate_per_min: float = 0.0
    capacity_per_min: float = 0.0
    unit: Literal["items/min", "m3/min"] = "items/min"
    utilization_pct: float = 0.0


class MacroGraphResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    hide_legacy: bool
    plan_only: bool = False
    nodes: list[MacroGraphNode] = Field(default_factory=list)
    edges: list[MacroGraphEdge] = Field(default_factory=list)


class HistoryTrendPoint(BaseModel):
    snapshot_id: int
    save_hash: str
    save_timestamp: str
    play_duration_sec: int
    total_power_capacity_mw: float
    total_power_consumption_mw: float
    factory_count: int
    train_count: int
    alert_count_critical: int
    alert_count_warning: int


class HistoryTrendsResponse(BaseModel):
    points: list[HistoryTrendPoint] = Field(default_factory=list)


class FactoryDelta(BaseModel):
    factory_id: str
    name: str
    status: Literal["added", "removed", "changed"]
    machine_delta: int = 0
    efficiency_delta: float = 0.0
    power_delta_mw: float = 0.0
    health_before: str | None = None
    health_after: str | None = None


class ItemDelta(BaseModel):
    item_class: str
    display_name: str
    unit: Literal["items/min", "m3/min"] = "items/min"
    live_prod_delta: float = 0.0
    live_cons_delta: float = 0.0
    stored_delta: float = 0.0


class TrainDelta(BaseModel):
    train_id: str
    train_name: str
    status: Literal["added", "removed", "changed"]
    stop_count_delta: int = 0
    issue_count_delta: int = 0
    loop_distance_delta_m: float = 0.0


class HistoryDiffResponse(BaseModel):
    from_snapshot: SnapshotSummary
    to_snapshot: SnapshotSummary
    power_capacity_delta_mw: float
    power_consumption_delta_mw: float
    factory_deltas: list[FactoryDelta] = Field(default_factory=list)
    item_deltas: list[ItemDelta] = Field(default_factory=list)
    train_deltas: list[TrainDelta] = Field(default_factory=list)
    new_alerts: list[FactoryAlertRef] = Field(default_factory=list)
    resolved_alerts: list[FactoryAlertRef] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Automatic Fix Verification & Factory History Sparklines
# ---------------------------------------------------------------------------


class FixProofMetric(BaseModel):
    label: str
    before_value: str
    after_value: str
    delta_text: str
    unit: str = ""
    improved: bool = True


class ResolvedFixProof(BaseModel):
    fingerprint: str
    code: str
    category: str
    severity: AlertSeverity
    title: str
    related_factory_id: str | None = None
    factory_name: str | None = None
    last_seen_snapshot_id: int
    resolved_at_snapshot_id: int
    last_seen_timestamp: str
    resolved_at_timestamp: str
    play_duration_delta_sec: int = 0
    metrics: list[FixProofMetric] = Field(default_factory=list)


class TopologyEditEvent(BaseModel):
    factory_id: str
    factory_name: str
    before_snapshot_id: int
    after_snapshot_id: int
    detected_at_timestamp: str
    play_duration_delta_sec: int = 0
    change_summary: str
    machine_delta: int = 0
    pipe_delta: int = 0
    generator_delta: int = 0
    circuits_changed: bool = False
    impact_metrics: list[FixProofMetric] = Field(default_factory=list)


class RecentFixesResponse(BaseModel):
    current_snapshot_id: int | None = None
    compared_snapshots: int = 0
    resolved_fixes: list[ResolvedFixProof] = Field(default_factory=list)
    recent_edits: list[TopologyEditEvent] = Field(default_factory=list)


class FactoryHistoryOutputPoint(BaseModel):
    item_class: str
    item_name: str
    live_per_min: float
    max_per_min: float


class FactoryHistoryPoint(BaseModel):
    snapshot_id: int
    save_timestamp: str
    play_duration_sec: int
    avg_efficiency: float
    active_machines: int
    machine_count: int
    power_mw: float
    health_status: str
    outputs: list[FactoryHistoryOutputPoint] = Field(default_factory=list)
    edit_detected: bool = False
    edit_summary: str | None = None


class FactoryRollingDelta(BaseModel):
    window_label: str
    baseline_snapshot_id: int
    play_duration_delta_sec: int = 0
    efficiency_before: float
    efficiency_after: float
    efficiency_delta: float
    power_delta_mw: float
    output_deltas: list[FixProofMetric] = Field(default_factory=list)


class FactoryHistoryResponse(BaseModel):
    factory_id: str
    factory_name: str
    snapshot_count: int
    points: list[FactoryHistoryPoint] = Field(default_factory=list)
    rolling_deltas: list[FactoryRollingDelta] = Field(default_factory=list)
    last_edit_event: TopologyEditEvent | None = None
    recent_fixes: list[ResolvedFixProof] = Field(default_factory=list)
    efficiency_min: float | None = None
    efficiency_max: float | None = None
    stability_label: Literal[
        "steady", "oscillating", "batch_wave", "recovering", "degrading"
    ] = "steady"


class ResourceNodeDetail(BaseModel):
    actor_id: str
    instance_name: str
    node_kind: Literal["node", "geyser", "fracking_core", "fracking_satellite"]
    pos_m: Vec3M
    resource_class: str | None = None
    resource_name: str = "Untapped (purity unmapped)"
    purity: Literal["impure", "normal", "pure", "unmapped"] = "unmapped"
    is_tapped: bool = False
    miner_actor_id: str | None = None
    miner_class: str | None = None
    miner_name: str | None = None
    clock_pct: float = 0.0
    current_rate_per_min: float = 0.0
    max_possible_rate_per_min: float | None = None
    underutilized: bool = False


class ResourceSummaryRow(BaseModel):
    resource_class: str
    resource_name: str
    total_nodes: int
    tapped_nodes: int
    current_extraction_per_min: float
    max_extraction_per_min: float | None = None
    unit: Literal["items/min", "m3/min"] = "items/min"


class ResourcesAuditResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    total_nodes: int
    tapped_nodes: int
    unmapped_purity_count: int
    summary_by_resource: list[ResourceSummaryRow] = Field(default_factory=list)
    nodes: list[ResourceNodeDetail] = Field(default_factory=list)


class AlertItem(BaseModel):
    fingerprint: str
    severity: AlertSeverity
    category: Literal["factory", "train", "rail", "power", "balance", "resource", "plan"]
    code: str
    title: str
    detail: str
    inferred: bool = False
    is_legacy: bool = False
    muted: bool = False
    muted_until: str | None = None
    mute_reason: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    pos_m: Vec3M | None = None
    deep_link: str | None = None
    diagnosis: str | None = None
    recommended_actions: list[str] = Field(default_factory=list)
    highlight_item_class: str | None = None
    highlight_item_name: str | None = None
    quick_fix_op: PatchOperation | None = None
    quick_fix_label: str | None = None
    related_factory_id: str | None = None
    related_train_id: str | None = None
    related_circuit_id: int | None = None
    fix_overlay_id: str | None = None
    manifold_heat_strip: list[ManifoldHeatStripItem] | None = None
    fuel_budget_summary: GeneratorSiteFuelBudget | None = None
    stability_state: Literal["steady", "oscillating", "batch_wave"] = "steady"
    active_snapshots_count: int | None = None
    window_snapshots_count: int | None = None
    efficiency_range_min: float | None = None
    efficiency_range_max: float | None = None


class AlertListResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    hide_legacy: bool
    include_muted: bool
    plan_only: bool = False
    critical_count: int
    warning_count: int
    info_count: int
    alerts: list[AlertItem] = Field(default_factory=list)


class AlertMuteRequest(BaseModel):
    muted: bool = True
    reason: str | None = None
    duration_hours: int | None = Field(default=None, ge=1, le=8760)


class AlertMuteResponse(BaseModel):
    fingerprint: str
    muted: bool
    reason: str | None = None
    muted_until: str | None = None


class PlanTargetComparison(BaseModel):
    item_class: str
    item_name: str
    unit: Literal["items/min", "m3/min"] = "items/min"
    purpose: str
    priority: str
    target_net_per_min: float
    actual_net_per_min: float
    delta_per_min: float
    status: Literal["met", "shortfall", "surplus"]


class PlanOutputComparison(BaseModel):
    item_class: str
    item_name: str
    is_primary: bool = True
    target_per_min: float = 0.0
    actual_per_min: float = 0.0
    delta_per_min: float = 0.0
    delta_pct: float = 0.0
    status: Literal["on_target", "under_producing", "over_producing", "not_built"]


class PlanFactoryComparison(BaseModel):
    plan_id: str
    plan_name: str
    priority: str
    planned_status: str
    matched_factory_id: str | None = None
    matched_factory_name: str | None = None
    match_confidence: Literal["manual", "station", "coords", "output", "unmatched"] = "unmatched"
    primary_item_name: str | None = None
    target_per_min: float = 0.0
    actual_per_min: float = 0.0
    delta_per_min: float = 0.0
    target_power_mw: float | None = None
    actual_power_mw: float | None = None
    status: Literal["on_target", "under_producing", "over_producing", "missing", "unmatched"]
    output_comparisons: list[PlanOutputComparison] = Field(default_factory=list)
    all_outputs_on_target: bool = False


class PlanTrainComparison(BaseModel):
    route_id: str
    plan_name: str
    locked: bool = False
    fleet_count_planned: int = 1
    fleet_count_actual: int = 0
    matched_train_ids: list[str] = Field(default_factory=list)
    consist_planned: str | None = None
    consist_actual: str | None = None
    expected_loop_min: float | None = None
    actual_loop_min: float | None = None
    issues: list[str] = Field(default_factory=list)
    status: Literal["matched", "mismatch", "missing"]


class PlanStationComparison(BaseModel):
    station_id: str
    name_hint: str
    is_merged: bool = False
    matched_station_id: str | None = None
    matched_station_name: str | None = None
    bay_mismatches: list[str] = Field(default_factory=list)
    status: Literal["matched", "mismatch", "missing"]


class PlanCompareResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    plan_loaded: bool = False
    plan_name: str | None = None
    phase: int | None = None
    tolerance_pct: float = 5.0
    play_duration_sec: int = 0
    delta_play_sec: int | None = None
    simulation_paused: bool = False
    global_targets: list[PlanTargetComparison] = Field(default_factory=list)
    factories: list[PlanFactoryComparison] = Field(default_factory=list)
    trains: list[PlanTrainComparison] = Field(default_factory=list)
    stations: list[PlanStationComparison] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Actionable Triage & Root-Cause Collapse
# ---------------------------------------------------------------------------


TriageBucket = Literal[
    "action_required",
    "expected_backpressure",
    "expected_overbuild",
    "advisory",
]


class TriageDownstreamImpact(BaseModel):
    fingerprint: str
    title: str
    code: str
    severity: Literal["critical", "warning", "info"]
    entity_id: str | None = None
    entity_name: str | None = None
    missing_item: str | None = None
    detail: str = ""


class TriageIncident(BaseModel):
    rank: int
    bucket: TriageBucket
    priority_score: int = Field(..., ge=0, le=100)
    score_reasons: list[str] = Field(default_factory=list)
    alert: AlertItem
    downstream_count: int = 0
    downstream_impacts: list[TriageDownstreamImpact] = Field(default_factory=list)
    root_cause_summary: str = ""


class TriageSummary(BaseModel):
    raw_alert_count: int
    action_required_count: int
    collapsed_downstream_count: int
    expected_backpressure_count: int
    expected_overbuild_count: int = 0
    advisory_count: int


class TriageResponse(BaseModel):
    snapshot_id: int
    save_hash: str
    hide_legacy: bool
    include_muted: bool
    plan_only: bool = False
    play_duration_sec: int = 0
    delta_play_sec: int | None = None
    simulation_paused: bool = False
    summary: TriageSummary
    top_fixes: list[TriageIncident] = Field(default_factory=list)
    expected_backpressure: list[TriageIncident] = Field(default_factory=list)
    expected_overbuild: list[TriageIncident] = Field(default_factory=list)
    advisory: list[TriageIncident] = Field(default_factory=list)
    missing_switch_controls: list[MissingSwitchControlDetail] = Field(default_factory=list)
