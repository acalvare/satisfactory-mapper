"""Shared helper for Wave 0 mock-backed stub routes."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

MOCKS_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "mocks"


@lru_cache(maxsize=16)
def load_mock_bundle(name: str) -> dict[str, Any]:
    path = MOCKS_DIR / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))
