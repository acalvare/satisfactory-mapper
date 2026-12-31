"""Factories, overrides, 3D layout, and 2D logical flow routes.

Wave 0 stub returning realistic mock fixtures; replaced by analysis-factories-3d in Wave 2.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Query

from app.api._mock_loader import load_mock_bundle
from app.schemas import (
    FactoryDetail,
    FactoryFlow2D,
    FactoryLayout3D,
    FactoryListResponse,
    FactoryOverrideRequest,
    FactoryOverrideResponse,
)

router = APIRouter(prefix="/api/factories", tags=["factories"])


@router.get("", response_model=FactoryListResponse)
async def list_factories(hide_legacy: bool = Query(default=True)) -> FactoryListResponse:
    data = json.loads(json.dumps(load_mock_bundle("factories")["factories_list"]))
    data["hide_legacy"] = hide_legacy
    if hide_legacy:
        data["factories"] = [f for f in data["factories"] if not f.get("is_legacy")]
    return FactoryListResponse.model_validate(data)


@router.get("/{factory_id}", response_model=FactoryDetail)
async def get_factory_detail(factory_id: str) -> FactoryDetail:
    data = json.loads(json.dumps(load_mock_bundle("factories")["factory_detail"]))
    data["factory_id"] = factory_id
    return FactoryDetail.model_validate(data)


@router.patch("/{factory_id}/override", response_model=FactoryOverrideResponse)
async def patch_factory_override(
    factory_id: str, body: FactoryOverrideRequest
) -> FactoryOverrideResponse:
    return FactoryOverrideResponse(
        factory_id=factory_id,
        custom_name=body.custom_name,
        is_legacy=bool(body.is_legacy) if body.is_legacy is not None else False,
        merged_into_key=body.merged_into_key,
        linked_plan_id=body.linked_plan_id,
        notes=body.notes,
        updated_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/{factory_id}/layout3d", response_model=FactoryLayout3D)
async def get_factory_layout3d(factory_id: str) -> FactoryLayout3D:
    data = json.loads(json.dumps(load_mock_bundle("factories")["layout3d"]))
    data["factory_id"] = factory_id
    return FactoryLayout3D.model_validate(data)


@router.get("/{factory_id}/flow2d", response_model=FactoryFlow2D)
async def get_factory_flow2d(factory_id: str) -> FactoryFlow2D:
    data = json.loads(json.dumps(load_mock_bundle("factories")["flow2d"]))
    data["factory_id"] = factory_id
    return FactoryFlow2D.model_validate(data)
