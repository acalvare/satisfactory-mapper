"""Tests for 2D world map factory hover bottleneck diagnostics on real latest.sav."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.main import app
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import WorldMapResponse


@dataclass
class HoverBottleneckEnv:
    client: TestClient
    runtime: AppRuntime


@pytest.fixture(scope="module")
def hover_env(
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> HoverBottleneckEnv:
    """Ingest real latest.sav into an isolated temp DATA_DIR."""
    data_dir = tmp_path_factory.mktemp("map_hover_bottlenecks_data")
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
    env = HoverBottleneckEnv(client=client, runtime=runtime)
    try:
        yield env
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()


def test_rubber_plastic_surfaces_crude_oil_pipe_sloshing(
    hover_env: HoverBottleneckEnv,
) -> None:
    resp = hover_env.client.get("/api/world/map?hide_legacy=false")
    assert resp.status_code == 200, resp.text
    wm = WorldMapResponse.model_validate(resp.json())
    by_id = {f.factory_id: f for f in wm.factories}

    for fid in ("fac-rubber-plastic", "fac-rubber-plastic-1700_2100"):
        fac = by_id.get(fid)
        assert fac is not None, f"Missing expected factory {fid}"
        oil_items = [i for i in fac.missing_inputs if i.item_class == "Desc_LiquidOil_C"]
        assert len(oil_items) == 1, (
            f"Expected Desc_LiquidOil_C in missing_inputs for {fid}, got {fac.missing_inputs}"
        )
        oil = oil_items[0]
        assert oil.item_name == "Crude Oil"
        assert oil.unit == "m3/min"
        assert oil.reason == "pipe sloshing"
        assert oil.affected_machines >= 1
        assert oil.total_recipe_machines >= oil.affected_machines
        assert oil.demand_per_min > 0.0
        assert oil.color.startswith("#")


def test_starving_and_backed_up_factories_vs_healthy_factories(
    hover_env: HoverBottleneckEnv,
) -> None:
    resp = hover_env.client.get("/api/world/map?hide_legacy=false")
    assert resp.status_code == 200, resp.text
    wm = WorldMapResponse.model_validate(resp.json())
    by_id = {f.factory_id: f for f in wm.factories}

    # Verify structural invariants, sorting, and top-N limits across all factories
    for fac in wm.factories:
        assert len(fac.missing_inputs) <= 4
        assert len(fac.blocked_outputs) <= 3
        assert fac.unpowered_machines >= 0
        assert fac.paused_machines >= 0

        if len(fac.missing_inputs) >= 2:
            keys = [(-i.affected_machines, -i.demand_per_min) for i in fac.missing_inputs]
            assert keys == sorted(keys), f"missing_inputs not sorted for {fac.factory_id}"
        if len(fac.blocked_outputs) >= 2:
            keys = [(-i.affected_machines, -i.demand_per_min) for i in fac.blocked_outputs]
            assert keys == sorted(keys), f"blocked_outputs not sorted for {fac.factory_id}"

        for item in fac.missing_inputs:
            assert item.affected_machines >= 1
            assert item.total_recipe_machines >= item.affected_machines
            assert item.reason in ("pipe sloshing", "empty input")
        for item in fac.blocked_outputs:
            assert item.affected_machines >= 1
            assert item.total_recipe_machines >= item.affected_machines
            assert item.reason == "output full"

    # Concrete starving factories must surface expected missing inputs
    smart_plating = by_id.get("fac-smart-plating--200_2500")
    assert smart_plating is not None
    sp_classes = {i.item_class for i in smart_plating.missing_inputs}
    assert {"Desc_IronPlateReinforced_C", "Desc_Rotor_C"}.issubset(sp_classes)
    assert all(i.reason == "empty input" for i in smart_plating.missing_inputs)

    motor = by_id.get("fac-motor-800_1800")
    assert motor is not None
    assert any(i.item_class == "Desc_Stator_C" for i in motor.missing_inputs)

    # Backed-up factory must surface blocked outputs rather than missing inputs
    concrete = by_id.get("fac-concrete-1500_1200")
    assert concrete is not None
    assert concrete.missing_inputs == []
    assert any(
        i.item_class == "Desc_Cement_C" and i.reason == "output full"
        for i in concrete.blocked_outputs
    )

    # Healthy 100% factories must NOT emit bogus missing_inputs or blocked_outputs
    healthy_100 = [
        f
        for f in wm.factories
        if f.health_status == "healthy" and f.avg_efficiency >= 99.5
    ]
    assert len(healthy_100) >= 10
    for fac in healthy_100:
        assert fac.missing_inputs == [], (
            f"Healthy 100% factory {fac.factory_id} emitted missing_inputs: {fac.missing_inputs}"
        )
        assert fac.blocked_outputs == [], (
            f"Healthy 100% factory {fac.factory_id} emitted blocked_outputs: {fac.blocked_outputs}"
        )

    # Unpowered and paused counts are populated on factories that have them
    assert any(f.unpowered_machines > 0 for f in wm.factories)
    assert any(f.paused_machines > 0 for f in wm.factories)
