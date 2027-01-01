"""Integration and unit tests for surgical patch proposals and auth boundaries.

Exercises:
- SQLite migration v3 and Database CRUD for `patch_proposals`
- Auth cleanup: read-only POST compute endpoints (`optimize-loop`, `patch/preview`)
  succeed WITHOUT an API key even when `MAPPER_API_KEY` is enforced, while mutating
  endpoints (`POST /api/patch/proposals`, `PATCH /api/patch/proposals/{id}`,
  `POST /api/patch/export`) return HTTP 401 without an API key
- Full proposal lifecycle (`POST` -> `GET` with live diff preview -> `PATCH` to
  `staged` / `dismissed`) and SSE `proposal_created` / `proposal_updated` broadcasts
- Rejection (HTTP 400) of structural/validation errors (invalid station IDs,
  invalid train IDs, forbidden liquid platform flips `Build_TrainDockingStationLiquid_C`)
- Preservation of docked warnings and `snapshot_drifted` in `preview` without rejecting
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.infra.db import Database
from app.main import app
from app.parser.domain_extract import TrainPlatformData, extract_train_platforms
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    OptimizeLoopResponse,
    PatchPreviewResponse,
    PatchProposalListResponse,
    PatchProposalRecord,
    StationListResponse,
    TrainDetail,
    TrainListResponse,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
API_KEY = "proposal-test-secret-key"


@dataclass
class AuthProposalsEnv:
    client: TestClient
    runtime: AppRuntime
    data_dir: Path
    older_snapshot_id: int
    latest_snapshot_id: int


@pytest.fixture(scope="module")
def auth_proposals_env(
    older_sav_path: Path,
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> AuthProposalsEnv:
    """Ingest real older.sav and latest.sav with MAPPER_API_KEY enforced."""
    data_dir = tmp_path_factory.mktemp("patch_proposals_data")
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=data_dir,
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=API_KEY,
    )
    runtime = AppRuntime(settings=settings)
    older_snap_id = runtime.ingest_save(older_sav_path, filename="older.sav")
    latest_snap_id = runtime.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(runtime)

    # Override get_settings via monkeypatch-style env for require_write_auth dependency
    mp = pytest.MonkeyPatch()
    mp.setenv("MAPPER_API_KEY", API_KEY)
    reset_settings_cache()

    client = TestClient(app)
    env = AuthProposalsEnv(
        client=client,
        runtime=runtime,
        data_dir=data_dir,
        older_snapshot_id=older_snap_id,
        latest_snapshot_id=latest_snap_id,
    )
    try:
        yield env
    finally:
        client.close()
        mp.undo()
        reset_runtime()
        reset_settings_cache()


# ---------------------------------------------------------------------------
# SQLite Database Migration v3 & CRUD Tests
# ---------------------------------------------------------------------------


def test_db_patch_proposals_migration_and_crud(tmp_path: Path) -> None:
    db = Database(tmp_path / "proposals.db")
    assert db.migrate() == []  # idempotent after __init__
    assert db.count_pending_patch_proposals() == 0

    ops = [{"op": "rename_train", "train_id": "tr-1", "new_name": "Alpha Express"}]
    created = db.create_patch_proposal(
        title="Rename Alpha Train",
        rationale="Standardize naming",
        created_by="agent",
        source_snapshot_id=3,
        operations=ops,
    )
    assert created["id"] > 0
    assert created["status"] == "pending"
    assert created["operations"] == ops
    assert created["resolution_note"] is None
    assert db.count_pending_patch_proposals() == 1

    fetched = db.get_patch_proposal(created["id"])
    assert fetched is not None
    assert fetched["title"] == "Rename Alpha Train"

    assert len(db.list_patch_proposals("pending")) == 1
    assert len(db.list_patch_proposals("staged")) == 0
    assert len(db.list_patch_proposals("all")) == 1

    updated = db.update_patch_proposal(
        created["id"],
        "dismissed",
        resolution_note="No longer needed",
    )
    assert updated is not None
    assert updated["status"] == "dismissed"
    assert updated["resolution_note"] == "No longer needed"
    assert db.count_pending_patch_proposals() == 0
    assert len(db.list_patch_proposals("dismissed")) == 1
    assert db.update_patch_proposal(999999, "staged") is None


# ---------------------------------------------------------------------------
# Auth Boundary Tests (MAPPER_API_KEY enforced)
# ---------------------------------------------------------------------------


def test_read_only_post_routes_allow_unauthenticated_while_mutating_routes_require_key(
    auth_proposals_env: AuthProposalsEnv,
) -> None:
    client = auth_proposals_env.client
    snap_id = auth_proposals_env.latest_snapshot_id

    trains = TrainListResponse.model_validate(client.get("/api/trains").json()).trains
    non_docked = next(t for t in trains if t.has_timetable and not t.is_docked and t.stop_count >= 2)

    # 1. POST /api/trains/{train_id}/optimize-loop MUST succeed WITHOUT API key
    r_opt = client.post(
        f"/api/trains/{non_docked.train_id}/optimize-loop",
        json={"mode": "car_simulated"},
    )
    assert r_opt.status_code == 200, r_opt.text
    opt = OptimizeLoopResponse.model_validate(r_opt.json())
    assert opt.train_id == non_docked.train_id

    # 2. POST /api/patch/preview MUST succeed WITHOUT API key
    ops = [
        {
            "op": "rename_train",
            "train_id": non_docked.train_id,
            "new_name": "Read Only Preview Train",
        }
    ]
    r_prev = client.post(
        "/api/patch/preview",
        json={
            "source_snapshot_id": snap_id,
            "operations": ops,
            "allow_docked_override": False,
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    prev = PatchPreviewResponse.model_validate(r_prev.json())
    assert prev.can_export is True
    assert len(prev.diffs) == 1

    # 3. GET /api/patch/proposals succeeds WITHOUT API key
    r_list = client.get("/api/patch/proposals")
    assert r_list.status_code == 200, r_list.text

    # 4. POST /api/patch/proposals MUST return 401 WITHOUT API key
    r_create_unauth = client.post(
        "/api/patch/proposals",
        json={
            "title": "Unauthenticated proposal",
            "operations": ops,
        },
    )
    assert r_create_unauth.status_code == 401

    # 5. PATCH /api/patch/proposals/{id} MUST return 401 WITHOUT API key
    r_patch_unauth = client.patch(
        "/api/patch/proposals/1",
        json={"status": "dismissed"},
    )
    assert r_patch_unauth.status_code == 401

    # 6. POST /api/patch/export MUST return 401 WITHOUT API key
    r_export_unauth = client.post(
        "/api/patch/export",
        json={
            "source_snapshot_id": snap_id,
            "output_save_name": "unauth_should_fail",
            "operations": ops,
        },
    )
    assert r_export_unauth.status_code == 401


# ---------------------------------------------------------------------------
# Full Proposal Lifecycle & SSE Event Tests
# ---------------------------------------------------------------------------


def test_patch_proposal_full_lifecycle_and_sse_events(
    auth_proposals_env: AuthProposalsEnv,
) -> None:
    client = auth_proposals_env.client
    rt = auth_proposals_env.runtime
    auth_headers = {"X-API-Key": API_KEY}

    trains = TrainListResponse.model_validate(client.get("/api/trains").json()).trains
    stations = StationListResponse.model_validate(client.get("/api/stations").json()).stations

    candidate_train = next(
        t for t in trains if t.has_timetable and not t.is_docked and t.stop_count >= 2
    )
    train_detail = TrainDetail.model_validate(
        client.get(f"/api/trains/{candidate_train.train_id}").json()
    )

    candidate_platform = next(
        p
        for st in stations
        for p in st.platforms
        if p.platform_kind == "freight"
        and p.can_flip_safely
        and not p.has_docked_actor
        and not p.is_load_unloading
        and p.is_load_mode is not None
    )

    # Rotate stops and flip freight platform mode
    rotated = list(train_detail.stops[1:]) + [train_detail.stops[0]]
    new_stops_payload: list[dict[str, Any]] = []
    for idx, stp in enumerate(rotated):
        d = stp.model_dump()
        d["stop_index"] = idx
        d["is_current_stop"] = False
        new_stops_payload.append(d)

    ops = [
        {
            "op": "set_timetable",
            "train_id": train_detail.train_id,
            "stops": new_stops_payload,
        },
        {
            "op": "flip_platform_mode",
            "platform_actor_id": candidate_platform.actor_id,
            "target_is_load_mode": not candidate_platform.is_load_mode,
        },
    ]

    sse_queue = rt.subscribe_events()
    try:
        # 1. POST /api/patch/proposals (omitting source_snapshot_id -> resolves to active snapshot)
        r_create = client.post(
            "/api/patch/proposals",
            headers=auth_headers,
            json={
                "title": "Optimize timetable and flip bay mode",
                "rationale": "Eliminate backtracking and fix flipped bay",
                "created_by": "test-agent",
                "operations": ops,
            },
        )
        assert r_create.status_code == 201, r_create.text
        created = PatchProposalRecord.model_validate(r_create.json())
        assert created.id > 0
        assert created.status == "pending"
        assert created.source_snapshot_id == auth_proposals_env.latest_snapshot_id
        assert created.created_by == "test-agent"
        assert created.preview is not None
        assert created.preview.can_export is True
        assert created.preview.snapshot_drifted is False
        assert len(created.preview.diffs) >= 2

        # Confirm SSE proposal_created event was broadcast
        ev_created = sse_queue.get_nowait()
        assert ev_created.event_type == "proposal_created"
        assert ev_created.data["proposal_id"] == created.id
        assert ev_created.data["pending_count"] >= 1

        # 2. GET /api/patch/proposals (default status=pending attaches live preview)
        r_get_pending = client.get("/api/patch/proposals")
        assert r_get_pending.status_code == 200, r_get_pending.text
        pending_list = PatchProposalListResponse.model_validate(r_get_pending.json())
        assert pending_list.pending_count >= 1
        found = next((p for p in pending_list.proposals if p.id == created.id), None)
        assert found is not None
        assert found.preview is not None
        assert found.preview.can_export is True
        assert len(found.preview.diffs) >= 2

        # 3. PATCH /api/patch/proposals/{id} -> staged
        r_stage = client.patch(
            f"/api/patch/proposals/{created.id}",
            headers=auth_headers,
            json={"status": "staged", "resolution_note": "Approved by operator"},
        )
        assert r_stage.status_code == 200, r_stage.text
        staged = PatchProposalRecord.model_validate(r_stage.json())
        assert staged.status == "staged"
        assert staged.resolution_note == "Approved by operator"
        assert staged.preview is None

        ev_updated = sse_queue.get_nowait()
        assert ev_updated.event_type == "proposal_updated"
        assert ev_updated.data["proposal_id"] == created.id
        assert ev_updated.data["status"] == "staged"

        # Confirm it appears in status=staged and status=all, not in status=pending
        r_get_staged = client.get("/api/patch/proposals?status=staged")
        assert r_get_staged.status_code == 200
        staged_list = PatchProposalListResponse.model_validate(r_get_staged.json())
        assert any(p.id == created.id for p in staged_list.proposals)

        # 4. Create a second proposal and dismiss it
        r_create2 = client.post(
            "/api/patch/proposals",
            headers=auth_headers,
            json={
                "title": "Rename candidate train",
                "rationale": "Cleanup label",
                "operations": [
                    {
                        "op": "rename_train",
                        "train_id": train_detail.train_id,
                        "new_name": "Clean Train Name",
                    }
                ],
            },
        )
        assert r_create2.status_code == 201, r_create2.text
        prop2 = PatchProposalRecord.model_validate(r_create2.json())
        _ = sse_queue.get_nowait()  # consume proposal_created

        r_dismiss = client.patch(
            f"/api/patch/proposals/{prop2.id}",
            headers=auth_headers,
            json={"status": "dismissed", "resolution_note": "Will rename in-game"},
        )
        assert r_dismiss.status_code == 200, r_dismiss.text
        dismissed = PatchProposalRecord.model_validate(r_dismiss.json())
        assert dismissed.status == "dismissed"
        assert dismissed.resolution_note == "Will rename in-game"
        ev_dis = sse_queue.get_nowait()
        assert ev_dis.event_type == "proposal_updated"
        assert ev_dis.data["status"] == "dismissed"

        r_get_dismissed = client.get("/api/patch/proposals?status=dismissed")
        assert r_get_dismissed.status_code == 200
        assert any(
            p.id == prop2.id
            for p in PatchProposalListResponse.model_validate(r_get_dismissed.json()).proposals
        )

        r_get_all = client.get("/api/patch/proposals?status=all")
        assert r_get_all.status_code == 200
        all_ids = {
            p.id for p in PatchProposalListResponse.model_validate(r_get_all.json()).proposals
        }
        assert {created.id, prop2.id}.issubset(all_ids)

        # 5. PATCH nonexistent proposal -> 404
        r_404 = client.patch(
            "/api/patch/proposals/999999",
            headers=auth_headers,
            json={"status": "dismissed"},
        )
        assert r_404.status_code == 404
    finally:
        rt.unsubscribe_events(sse_queue)


# ---------------------------------------------------------------------------
# Validation Rejection & Warning Preservation Tests
# ---------------------------------------------------------------------------


def test_patch_proposal_rejects_structural_errors_and_preserves_warnings(
    auth_proposals_env: AuthProposalsEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = auth_proposals_env.client
    auth_headers = {"X-API-Key": API_KEY}

    trains = TrainListResponse.model_validate(client.get("/api/trains").json()).trains

    candidate_train = next(t for t in trains if t.has_timetable and not t.is_docked)
    train_detail = TrainDetail.model_validate(
        client.get(f"/api/trains/{candidate_train.train_id}").json()
    )

    # 1. Invalid station identifier in set_timetable -> HTTP 400
    bad_stop = train_detail.stops[0].model_dump()
    bad_stop["station_id"] = "nonexistent-station-id"
    bad_stop["station_identifier_path"] = "Persistent_Level:PersistentLevel.FGTrainStationIdentifier_9999999"
    r_bad_station = client.post(
        "/api/patch/proposals",
        headers=auth_headers,
        json={
            "title": "Bad station reference",
            "operations": [
                {
                    "op": "set_timetable",
                    "train_id": train_detail.train_id,
                    "stops": [bad_stop],
                }
            ],
        },
    )
    assert r_bad_station.status_code == 400
    assert "station" in r_bad_station.json()["detail"].lower()

    # 2. Unknown train ID -> HTTP 400
    r_bad_train = client.post(
        "/api/patch/proposals",
        headers=auth_headers,
        json={
            "title": "Unknown train",
            "operations": [
                {
                    "op": "rename_train",
                    "train_id": "nonexistent-train-999",
                    "new_name": "Ghost Train",
                }
            ],
        },
    )
    assert r_bad_train.status_code == 400
    assert "train" in r_bad_train.json()["detail"].lower()

    # 3. Forbidden liquid platform flip (Build_TrainDockingStationLiquid_C) -> HTTP 400
    real_extract = extract_train_platforms
    synthetic_liquid_id = "Persistent_Level:PersistentLevel.Build_TrainDockingStationLiquid_C_999999"

    def _with_synthetic_liquid(world: Any, **kwargs: Any) -> list[TrainPlatformData]:
        plats = real_extract(world, **kwargs)
        plats.append(
            TrainPlatformData(
                actor_id=synthetic_liquid_id,
                class_path="/Game/FactoryGame/Buildable/Factory/Train/Station/Build_TrainDockingStationLiquid.Build_TrainDockingStationLiquid_C",
                platform_kind="liquid",
                pos_cm=(0.0, 0.0, 0.0),
                quat=(0.0, 0.0, 0.0, 1.0),
                is_in_load_mode=True,
                is_in_load_mode_stored=False,
                is_orientation_reversed=False,
                has_docked_actor=False,
                is_load_unloading=False,
                docked_railroad_vehicle=None,
                station_docking_master=None,
                saved_docking_status=None,
                smoothed_load_rate=None,
                smoothed_unload_rate=None,
                railroad_track=None,
                power_info=None,
                inventory_ref=None,
                inventory=[],
                platform_connection_0=None,
                platform_connection_1=None,
            )
        )
        return plats

    monkeypatch.setattr("app.parser.patcher.extract_train_platforms", _with_synthetic_liquid)
    r_liquid = client.post(
        "/api/patch/proposals",
        headers=auth_headers,
        json={
            "title": "Forbidden liquid flip",
            "operations": [
                {
                    "op": "flip_platform_mode",
                    "platform_actor_id": synthetic_liquid_id,
                    "target_is_load_mode": False,
                }
            ],
        },
    )
    assert r_liquid.status_code == 400
    assert "liquid" in r_liquid.json()["detail"].lower()
    monkeypatch.undo()

    # 4. Snapshot drift preserved in preview (NOT rejected!)
    r_drifted = client.post(
        "/api/patch/proposals",
        headers=auth_headers,
        json={
            "title": "Stale snapshot proposal",
            "rationale": "Anchored to older snapshot",
            "source_snapshot_id": auth_proposals_env.older_snapshot_id,
            "operations": [
                {
                    "op": "rename_train",
                    "train_id": train_detail.train_id,
                    "new_name": "Drifted Rename",
                }
            ],
        },
    )
    assert r_drifted.status_code == 201, r_drifted.text
    drifted = PatchProposalRecord.model_validate(r_drifted.json())
    assert drifted.preview is not None
    assert drifted.preview.snapshot_drifted is True
    assert any("drifted" in w.lower() for w in drifted.preview.warnings)

    # Clean up drifted pending proposal
    client.patch(
        f"/api/patch/proposals/{drifted.id}",
        headers=auth_headers,
        json={"status": "dismissed"},
    )

    # 5. Docked train warning preserved in preview (NOT rejected!)
    docked_train = next((t for t in trains if t.is_docked), None)
    if docked_train is not None:
        r_docked = client.post(
            "/api/patch/proposals",
            headers=auth_headers,
            json={
                "title": "Docked train rename proposal",
                "rationale": "Surface docked warning in UI rather than failing",
                "operations": [
                    {
                        "op": "rename_train",
                        "train_id": docked_train.train_id,
                        "new_name": "Docked Rename",
                    }
                ],
            },
        )
        assert r_docked.status_code == 201, r_docked.text
        docked_rec = PatchProposalRecord.model_validate(r_docked.json())
        assert docked_rec.preview is not None
        assert docked_rec.preview.can_export is False
        assert len(docked_rec.preview.diffs) == 1
        assert any("docked" in w.lower() for w in docked_rec.preview.warnings)
        assert any("docked" in e.lower() for e in docked_rec.preview.blocking_errors)

        # Clean up docked pending proposal
        client.patch(
            f"/api/patch/proposals/{docked_rec.id}",
            headers=auth_headers,
            json={"status": "dismissed"},
        )


def test_zero_em_dashes_in_backend_proposal_files() -> None:
    files = [
        REPO_ROOT / "backend" / "app" / "infra" / "db.py",
        REPO_ROOT / "backend" / "app" / "schemas.py",
        REPO_ROOT / "backend" / "app" / "api" / "routes_trains.py",
        Path(__file__),
    ]
    for fpath in files:
        text = fpath.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"Em-dash found in {fpath}"
