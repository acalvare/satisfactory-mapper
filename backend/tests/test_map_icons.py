"""Tests for world-map factory output icons, wiki icon caching, and icon asset routes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.api.routes_world as routes_world
import app.infra.wiki_icons as wiki_icons
from app.config import Settings, reset_settings_cache
from app.main import app
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AppSettings,
    ItemIconsFetchResponse,
    ItemIconsStatusResponse,
    WorldMapResponse,
)

# Minimal valid 1x1 PNG bytes
VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)

# Minimal valid WebP header (>= 24 bytes for magic-byte validation)
VALID_WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"


@dataclass
class IconsTestEnv:
    client: TestClient
    runtime: AppRuntime
    data_dir: Path


@pytest.fixture(scope="module")
def icons_env(
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> IconsTestEnv:
    """Ingest real latest.sav into an isolated temp DATA_DIR."""
    data_dir = tmp_path_factory.mktemp("map_icons_data")
    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=data_dir,
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=None,
    )
    runtime = AppRuntime(settings=settings)
    runtime.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(runtime)

    client = TestClient(app)
    env = IconsTestEnv(client=client, runtime=runtime, data_dir=data_dir)
    try:
        yield env
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()


def test_world_map_factory_primary_secondary_and_power_plant(
    icons_env: IconsTestEnv,
) -> None:
    client = icons_env.client

    r_map = client.get("/api/world/map?hide_legacy=false")
    assert r_map.status_code == 200, r_map.text
    wm = WorldMapResponse.model_validate(r_map.json())
    assert len(wm.factories) >= 50

    # Every factory must resolve either a primary output icon or is_power_plant
    for fac in wm.factories:
        assert fac.primary_output_item_class is not None or fac.is_power_plant, (
            f"Factory {fac.name!r} has neither primary output nor is_power_plant"
        )
        if fac.primary_output_item_class is not None:
            assert fac.primary_output_item_name
            assert fac.primary_output_color and fac.primary_output_color.startswith("#")
        if fac.secondary_output_item_class is not None:
            assert fac.secondary_output_item_name
            assert fac.secondary_output_color and fac.secondary_output_color.startswith("#")

    by_id = {f.factory_id: f for f in wm.factories}

    # Rubber & Plastic must populate BOTH primary (Plastic) and secondary (Rubber), not power plant
    rp = by_id.get("fac-rubber-plastic")
    assert rp is not None
    assert rp.is_power_plant is False
    assert rp.primary_output_item_class == "Desc_Plastic_C"
    assert rp.primary_output_item_name == "Plastic"
    assert rp.secondary_output_item_class == "Desc_Rubber_C"
    assert rp.secondary_output_item_name == "Rubber"

    # Aluminum Casing & Alclad Aluminum Sheet should also populate both co-primary outputs
    ac = by_id.get("fac-aluminum-casing-alclad-alumi")
    assert ac is not None
    assert ac.primary_output_item_class == "Desc_AluminumCasing_C"
    assert ac.secondary_output_item_class == "Desc_AluminumPlate_C"

    # Pure coal/biomass power plants should be flagged as power plants
    power_plants = [f for f in wm.factories if f.is_power_plant]
    assert len(power_plants) >= 6
    assert any(f.name == "Power Plant" for f in power_plants)

    # Factory with empty net outputs (Biomass constructor) falls back to recipe output
    biomass = by_id.get("fac-biomass")
    assert biomass is not None
    assert biomass.primary_output_item_class == "Desc_GenericBiomass_C"
    assert biomass.primary_output_item_name == "Biomass"


def test_item_icons_status_and_path_traversal_rejection(
    icons_env: IconsTestEnv,
) -> None:
    client = icons_env.client

    # Plant a secret PNG in parent DATA_DIR to confirm path traversal can never escape item-icons/
    secret_file = icons_env.data_dir / "secret.png"
    secret_file.write_bytes(VALID_PNG_BYTES)

    # Status endpoint reports 0 cached icons initially
    r_status = client.get("/api/settings/item-icons/status")
    assert r_status.status_code == 200, r_status.text
    st = ItemIconsStatusResponse.model_validate(r_status.json())
    assert st.cached_count == 0
    assert st.total_catalog_items == len(icons_env.runtime.catalog.items)
    assert st.total_catalog_items >= 150
    assert st.cached_item_classes == []

    # AppSettings includes item_icons_count
    r_settings = client.get("/api/settings")
    assert r_settings.status_code == 200, r_settings.text
    cfg = AppSettings.model_validate(r_settings.json())
    assert cfg.item_icons_count == 0

    # Path traversal attempts MUST be rejected (400 or 404) and never serve secret.png
    for bad_url in (
        "/api/assets/item-icons/..%2Fsecret.png",
        "/api/assets/item-icons/..secret.png",
        "/api/assets/item-icons/foo..bar.png",
        "/api/assets/item-icons/sub%5Csecret.png",
    ):
        r_bad = client.get(bad_url)
        assert r_bad.status_code in (400, 404), f"Unexpected status for {bad_url}: {r_bad.status_code}"
        assert r_bad.content != VALID_PNG_BYTES

    # Non-existent valid item class returns 404
    r_missing = client.get("/api/assets/item-icons/Desc_Plastic_C.png")
    assert r_missing.status_code == 404


def test_mocked_fetch_wiki_icons_saves_and_serves_cached_images(
    icons_env: IconsTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = icons_env.client
    icons_dir = icons_env.data_dir / "item-icons"

    # Mock MediaWiki query + HTTP image downloads without touching the network
    def _fake_http_get(url: str, *, timeout: float = 20.0, retries: int = 2) -> bytes:
        if "api.php" in url:
            payload: dict[str, Any] = {
                "query": {
                    "normalized": [
                        {"from": "File:Plastic.png", "to": "File:Plastic.png"},
                        {"from": "File:Rubber.png", "to": "File:Rubber.png"},
                    ],
                    "pages": {
                        "101": {
                            "title": "File:Plastic.png",
                            "imageinfo": [
                                {"thumburl": "https://mock.wiki/thumbs/Plastic_128.png"}
                            ],
                        },
                        "102": {
                            "title": "File:Rubber.png",
                            "imageinfo": [
                                {"thumburl": "https://mock.wiki/thumbs/Rubber_128.webp"}
                            ],
                        },
                    },
                }
            }
            return json.dumps(payload).encode("utf-8")
        if url.endswith("Plastic_128.png"):
            return VALID_PNG_BYTES
        if url.endswith("Rubber_128.webp"):
            return VALID_WEBP_BYTES
        raise AssertionError(f"Unexpected mocked URL: {url}")

    monkeypatch.setattr(wiki_icons, "_http_get_bytes", _fake_http_get)

    # First POST /api/settings/item-icons/fetch downloads mocked Plastic & Rubber icons
    r_fetch1 = client.post("/api/settings/item-icons/fetch")
    assert r_fetch1.status_code == 200, r_fetch1.text
    res1 = ItemIconsFetchResponse.model_validate(r_fetch1.json())
    assert res1.downloaded == 2
    assert res1.skipped == 0
    assert res1.total_cached == 2
    assert res1.cached_item_classes == ["Desc_Plastic_C", "Desc_Rubber_C"]
    assert res1.failed == len(icons_env.runtime.catalog.items) - 2

    # Serve Plastic PNG with true MIME type and Cache-Control header
    r_png = client.get("/api/assets/item-icons/Desc_Plastic_C.png")
    assert r_png.status_code == 200, r_png.text
    assert r_png.headers.get("content-type") == "image/png"
    assert r_png.headers.get("cache-control") == "public, max-age=86400"
    assert r_png.content == VALID_PNG_BYTES

    # Serve Rubber WebP with true MIME type derived from magic bytes
    r_webp = client.get("/api/assets/item-icons/Desc_Rubber_C.png")
    assert r_webp.status_code == 200, r_webp.text
    assert r_webp.headers.get("content-type") == "image/webp"
    assert r_webp.headers.get("cache-control") == "public, max-age=86400"
    assert r_webp.content == VALID_WEBP_BYTES

    # Status and AppSettings reflect the 2 cached icons
    r_status = client.get("/api/settings/item-icons/status")
    assert r_status.status_code == 200
    st = ItemIconsStatusResponse.model_validate(r_status.json())
    assert st.cached_count == 2
    assert st.cached_item_classes == ["Desc_Plastic_C", "Desc_Rubber_C"]

    r_settings = client.get("/api/settings")
    assert r_settings.status_code == 200
    assert AppSettings.model_validate(r_settings.json()).item_icons_count == 2

    # Second fetch skips the 2 already-cached valid files
    r_fetch2 = client.post("/api/settings/item-icons/fetch")
    assert r_fetch2.status_code == 200, r_fetch2.text
    res2 = ItemIconsFetchResponse.model_validate(r_fetch2.json())
    assert res2.downloaded == 0
    assert res2.skipped == 2
    assert res2.total_cached == 2

    # Invalid/corrupt bytes written on disk are not served or counted as valid icons
    corrupt_path = icons_dir / "Desc_Corrupt_C.png"
    corrupt_path.write_bytes(b"<html>not an image</html>")
    r_corrupt = client.get("/api/assets/item-icons/Desc_Corrupt_C.png")
    assert r_corrupt.status_code == 404
    assert ItemIconsStatusResponse.model_validate(
        client.get("/api/settings/item-icons/status").json()
    ).cached_count == 2


def test_fetch_endpoint_requires_api_key_when_configured(
    icons_env: IconsTestEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = icons_env.client
    monkeypatch.setenv("MAPPER_API_KEY", "secret-test-key")
    reset_settings_cache()
    monkeypatch.setattr(
        routes_world,
        "fetch_wiki_icons",
        lambda items, out_dir, force=False: wiki_icons.IconFetchSummary(
            downloaded=0,
            skipped=0,
            failed=0,
            total_cached=0,
            cached_item_classes=[],
        ),
    )
    try:
        r_unauth = client.post("/api/settings/item-icons/fetch")
        assert r_unauth.status_code == 401

        r_auth = client.post(
            "/api/settings/item-icons/fetch",
            headers={"X-API-Key": "secret-test-key"},
        )
        assert r_auth.status_code == 200
    finally:
        monkeypatch.delenv("MAPPER_API_KEY", raising=False)
        reset_settings_cache()
