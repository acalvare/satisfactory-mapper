"""Shared pytest fixtures for Satisfactory Mapper backend tests.

Resolves TEST_SAVES_DIR from the environment variable or falls back to the
shared local workspace path so workspace:share swarm workers can access
latest.sav and older.sav without copying or ever touching /mnt/unraid.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

DEFAULT_TEST_SAVES_DIR = Path("/home/alexc/src/satsifactory-mapper/data/test-saves")
REPO_ROOT = Path(__file__).resolve().parents[2]
MOCKS_DIR = Path(__file__).resolve().parent / "fixtures" / "mocks"
CATALOG_PATH = REPO_ROOT / "backend" / "app" / "data" / "catalog_1_2.json"
PLAN_SCHEMA_PATH = REPO_ROOT / "schemas" / "factory-plan.v1.schema.json"


def resolve_test_saves_dir() -> Path:
    env_dir = os.environ.get("TEST_SAVES_DIR")
    if env_dir:
        return Path(env_dir)
    local_dir = REPO_ROOT / "data" / "test-saves"
    if local_dir.is_dir():
        return local_dir
    return DEFAULT_TEST_SAVES_DIR


@pytest.fixture(scope="session")
def test_saves_dir() -> Path:
    return resolve_test_saves_dir()


@pytest.fixture(scope="session")
def latest_sav_path(test_saves_dir: Path) -> Path:
    path = test_saves_dir / "latest.sav"
    if not path.is_file():
        pytest.skip(f"Missing read-only local test fixture: {path}")
    return path


@pytest.fixture(scope="session")
def older_sav_path(test_saves_dir: Path) -> Path:
    path = test_saves_dir / "older.sav"
    if not path.is_file():
        pytest.skip(f"Missing read-only local test fixture: {path}")
    return path


@pytest.fixture(scope="session")
def catalog_data() -> dict[str, Any]:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def plan_schema() -> dict[str, Any]:
    return json.loads(PLAN_SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def mock_fixtures() -> dict[str, dict[str, Any]]:
    bundles: dict[str, dict[str, Any]] = {}
    for path in sorted(MOCKS_DIR.glob("*.json")):
        bundles[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return bundles
