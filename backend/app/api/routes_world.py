"""World, snapshots, SSE events, settings, and Dedicated Server API routes.

Wave 0 stub returning realistic mock fixtures; replaced with real engines in Wave 2.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import AsyncGenerator

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import StreamingResponse

from app.api._mock_loader import load_mock_bundle
from app.schemas import (
    AppSettings,
    AppSettingsUpdate,
    CatalogUploadResponse,
    EventPayload,
    HealthResponse,
    PlanUploadResponse,
    RescanResponse,
    ResourceLookupUploadResponse,
    ServerSaveRequest,
    ServerSaveResponse,
    ServerStateResponse,
    ServerUploadRequest,
    ServerUploadResponse,
    SnapshotListResponse,
    TerrainCalibration,
    TerrainMapUploadResponse,
    WorldMapResponse,
)

router = APIRouter(prefix="/api", tags=["world"])


@router.get("/health", response_model=HealthResponse)
async def get_health() -> HealthResponse:
    return HealthResponse.model_validate(load_mock_bundle("world")["health"])


@router.get(
    "/events",
    responses={
        200: {
            "description": "Server-Sent Events stream of EventPayload JSON frames.",
            "model": EventPayload,
        }
    },
)
async def stream_events() -> StreamingResponse:
    async def _gen() -> AsyncGenerator[str, None]:
        payload = EventPayload(
            event_type="heartbeat",
            timestamp=datetime.now(timezone.utc).isoformat(),
            snapshot_id=2,
            save_hash="d3765babe7e7387ff84782f1c35184c9",
            message="connected",
        )
        yield f"event: heartbeat\ndata: {payload.model_dump_json()}\n\n"
        await asyncio.sleep(0.01)

    return StreamingResponse(_gen(), media_type="text/event-stream")


@router.get("/snapshots", response_model=SnapshotListResponse)
async def list_snapshots() -> SnapshotListResponse:
    return SnapshotListResponse.model_validate(load_mock_bundle("world")["snapshots"])


@router.post("/snapshots/rescan", response_model=RescanResponse)
async def rescan_snapshots() -> RescanResponse:
    return RescanResponse(
        status="unchanged",
        snapshot_id=2,
        save_hash="d3765babe7e7387ff84782f1c35184c9",
        filename="latest.sav",
        message="Mock rescan: active snapshot is up to date.",
    )


@router.get("/world/map", response_model=WorldMapResponse)
async def get_world_map(hide_legacy: bool = Query(default=True)) -> WorldMapResponse:
    data = json.loads(json.dumps(load_mock_bundle("world")["world_map"]))
    if hide_legacy:
        data["factories"] = [f for f in data["factories"] if not f.get("is_legacy")]
    return WorldMapResponse.model_validate(data)


@router.get("/settings", response_model=AppSettings)
async def get_settings() -> AppSettings:
    return AppSettings.model_validate(load_mock_bundle("world")["settings"])


@router.put("/settings", response_model=AppSettings)
async def update_settings(body: AppSettingsUpdate) -> AppSettings:
    current = AppSettings.model_validate(load_mock_bundle("world")["settings"])
    updated = current.model_copy(update=body.model_dump(exclude_none=True))
    return updated


@router.post("/settings/docs-json", response_model=CatalogUploadResponse)
async def upload_docs_json(file: UploadFile = File(...)) -> CatalogUploadResponse:
    _ = file
    return CatalogUploadResponse(
        items_count=195,
        recipes_count=872,
        buildings_count=77,
        saved_to="data/custom_docs.json",
    )


@router.post("/settings/terrain-map", response_model=TerrainMapUploadResponse)
async def upload_terrain_map(file: UploadFile = File(...)) -> TerrainMapUploadResponse:
    _ = file
    cal = TerrainCalibration(enabled=True, image_url="/api/settings/terrain-map/image")
    return TerrainMapUploadResponse(image_url=cal.image_url or "", calibration=cal)


@router.post("/settings/resource-lookup", response_model=ResourceLookupUploadResponse)
async def upload_resource_lookup(file: UploadFile = File(...)) -> ResourceLookupUploadResponse:
    _ = file
    return ResourceLookupUploadResponse(entries_loaded=459)


@router.post("/settings/plan-file", response_model=PlanUploadResponse)
async def upload_plan_file(file: UploadFile = File(...)) -> PlanUploadResponse:
    _ = file
    return PlanUploadResponse(
        plan_name="Phase 4 Modular Microfactories",
        phase=4,
        factories_count=1,
        train_routes_count=1,
        stations_count=1,
    )


@router.get("/server/state", response_model=ServerStateResponse)
async def get_server_state() -> ServerStateResponse:
    return ServerStateResponse.model_validate(load_mock_bundle("world")["server_state"])


@router.post("/server/save", response_model=ServerSaveResponse)
async def trigger_server_save(body: ServerSaveRequest) -> ServerSaveResponse:
    return ServerSaveResponse(
        status="error",
        save_name=body.save_name,
        message="Dedicated Server API is not configured in mock mode.",
    )


@router.post("/server/upload", response_model=ServerUploadResponse)
async def upload_save_to_server(body: ServerUploadRequest) -> ServerUploadResponse:
    if not body.confirm_local_client_tested:
        return ServerUploadResponse(
            status="blocked",
            message="Export must be verified offline in the local game client before upload.",
        )
    return ServerUploadResponse(
        status="blocked",
        message="Dedicated Server API is not configured in mock mode.",
    )
