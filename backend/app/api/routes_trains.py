"""Trains, stations, loop optimizer, and surgical .sav patcher routes.

Wave 0 stub returning realistic mock fixtures; replaced by analysis-rail-trains in Wave 2.
"""

from __future__ import annotations

import json

from fastapi import APIRouter

from app.api._mock_loader import load_mock_bundle
from app.schemas import (
    ExportAuditListResponse,
    ExportAuditRecord,
    MarkTestedRequest,
    OptimizeLoopRequest,
    OptimizeLoopResponse,
    PatchExportRequest,
    PatchExportResponse,
    PatchPreviewRequest,
    PatchPreviewResponse,
    StationListResponse,
    TrainDetail,
    TrainListResponse,
)

router = APIRouter(prefix="/api", tags=["trains"])


@router.get("/trains", response_model=TrainListResponse)
async def list_trains() -> TrainListResponse:
    return TrainListResponse.model_validate(load_mock_bundle("trains")["trains_list"])


@router.get("/trains/{train_id}", response_model=TrainDetail)
async def get_train_detail(train_id: str) -> TrainDetail:
    data = json.loads(json.dumps(load_mock_bundle("trains")["train_detail"]))
    data["train_id"] = train_id
    return TrainDetail.model_validate(data)


@router.get("/stations", response_model=StationListResponse)
async def list_stations() -> StationListResponse:
    return StationListResponse.model_validate(load_mock_bundle("trains")["stations_list"])


@router.post("/trains/{train_id}/optimize-loop", response_model=OptimizeLoopResponse)
async def optimize_train_loop(
    train_id: str, body: OptimizeLoopRequest
) -> OptimizeLoopResponse:
    data = json.loads(json.dumps(load_mock_bundle("trains")["optimize_loop"]))
    data["train_id"] = train_id
    data["mode"] = body.mode
    return OptimizeLoopResponse.model_validate(data)


@router.post("/patch/preview", response_model=PatchPreviewResponse)
async def preview_patch(body: PatchPreviewRequest) -> PatchPreviewResponse:
    data = json.loads(json.dumps(load_mock_bundle("trains")["patch_preview"]))
    data["source_snapshot_id"] = body.source_snapshot_id
    return PatchPreviewResponse.model_validate(data)


@router.post("/patch/export", response_model=PatchExportResponse)
async def export_patch(body: PatchExportRequest) -> PatchExportResponse:
    data = json.loads(json.dumps(load_mock_bundle("trains")["patch_export"]))
    data["source_snapshot_id"] = body.source_snapshot_id
    data["output_save_name"] = body.output_save_name
    return PatchExportResponse.model_validate(data)


@router.get("/patch/exports", response_model=ExportAuditListResponse)
async def list_patch_exports() -> ExportAuditListResponse:
    return ExportAuditListResponse.model_validate(load_mock_bundle("trains")["exports_list"])


@router.post("/patch/exports/{export_id}/mark-tested", response_model=ExportAuditRecord)
async def mark_export_tested(export_id: int, body: MarkTestedRequest) -> ExportAuditRecord:
    data = json.loads(json.dumps(load_mock_bundle("trains")["exports_list"]["exports"][0]))
    data["id"] = export_id
    data["local_client_tested"] = body.tested
    return ExportAuditRecord.model_validate(data)
