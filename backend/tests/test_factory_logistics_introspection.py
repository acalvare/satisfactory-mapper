"""Integration tests for factory logistics introspection, pipe topology summaries,
payload summary trimming, and region labels against real data/test-saves/latest.sav.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.main import app
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    FactoryDetail,
    FactoryListResponse,
    WorldMapResponse,
)


@dataclass
class LogisticsEnv:
    client: TestClient
    runtime: AppRuntime


@pytest.fixture(scope="module")
def logistics_env(
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> LogisticsEnv:
    """Ingest real latest.sav into an isolated temp DATA_DIR."""
    data_dir = tmp_path_factory.mktemp("factory_logistics_data")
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
    env = LogisticsEnv(client=client, runtime=runtime)
    try:
        yield env
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()


def test_modular_frame_input_sources_and_splitters(
    logistics_env: LogisticsEnv,
) -> None:
    client = logistics_env.client

    resp = client.get("/api/factories/fac-modular-frame")
    assert resp.status_code == 200, resp.text
    detail = FactoryDetail.model_validate(resp.json())

    # Region labels populated on factory and attached terminal stations
    assert detail.region_label and len(detail.region_label) > 3
    assert detail.attached_stations
    for st in detail.attached_stations:
        assert st.region_label and len(st.region_label) > 3

    inputs_by_name = {inp.display_name: inp for inp in detail.inputs}
    assert "Iron Plate" in inputs_by_name
    assert "Steel Pipe" in inputs_by_name
    assert "Copper Ore" in inputs_by_name

    # Both Iron Plate and Steel Pipe trace across clusters to Automated Wiring Bay 3 sushi bay
    for item_name in ("Iron Plate", "Steel Pipe"):
        sources = inputs_by_name[item_name].sources
        assert sources, f"Expected supply sources for {item_name}"
        bay_sources = [s for s in sources if s.source_type == "station_bay"]
        assert bay_sources, f"Expected station_bay source for {item_name}, got {sources}"
        aw_bay3 = [
            s
            for s in bay_sources
            if s.station_name == "Automated Wiring" and s.bay_index == 3
        ]
        assert aw_bay3, f"Expected Automated Wiring Bay 3 for {item_name}, got {bay_sources}"
        src = aw_bay3[0]
        assert src.station_id
        assert src.is_mixed_sushi_bay is True
        assert src.visiting_trains, f"Expected non-empty visiting_trains for {item_name}"
        assert "AC/HMF/Rm/AW" in src.visiting_trains
        assert src.upstream_factory_ids
        assert len(src.upstream_factory_ids) == len(src.upstream_factory_names)

    # Iron Plate specifically originates from legacy upstream factory fac-iron-plate
    iron_aw = [
        s
        for s in inputs_by_name["Iron Plate"].sources
        if s.station_name == "Automated Wiring" and s.bay_index == 3
    ][0]
    assert "fac-iron-plate" in iron_aw.upstream_factory_ids
    assert iron_aw.includes_legacy is True

    # Copper Ore traces to an extractor
    copper_sources = inputs_by_name["Copper Ore"].sources
    assert any(s.source_type == "extractor" for s in copper_sources)

    # Logistics sinks and smart splitters
    lss = detail.logistics_sinks_and_splitters
    assert lss is not None
    assert lss.awesome_sink_count >= 1
    assert len(lss.smart_splitters) >= 3
    assert "Modular Frame" in lss.overflow_protected_items
    assert "Iron Plate" in lss.overflow_protected_items
    assert "Steel Pipe" in lss.overflow_protected_items

    for sp in lss.smart_splitters:
        assert set(sp.rules.keys()) == {"left", "center", "right"}
    assert any(sp.feeds_sink for sp in lss.smart_splitters)
    assert any(sp.has_mixed_input for sp in lss.smart_splitters)


def test_cross_factory_direct_belt_source(logistics_env: LogisticsEnv) -> None:
    client = logistics_env.client

    resp = client.get("/api/factories/fac-heavy-modular-frame")
    assert resp.status_code == 200, resp.text
    detail = FactoryDetail.model_validate(resp.json())

    inputs_by_cls = {inp.item_class: inp for inp in detail.inputs}
    assert "Desc_Cement_C" in inputs_by_cls
    fac_sources = [
        s for s in inputs_by_cls["Desc_Cement_C"].sources if s.source_type == "factory"
    ]
    assert fac_sources, "Expected cross-cluster factory source for HMF Concrete"
    assert any(
        "fac-concrete-1400_1900" in s.upstream_factory_ids and s.includes_legacy
        for s in fac_sources
    )


def test_rubber_plastic_pipe_networks_region_and_summary_trim(
    logistics_env: LogisticsEnv,
) -> None:
    client = logistics_env.client

    resp_full = client.get("/api/factories/fac-rubber-plastic")
    assert resp_full.status_code == 200, resp_full.text
    full_bytes = len(resp_full.content)
    full_detail = FactoryDetail.model_validate(resp_full.json())

    assert full_detail.detail_level == "full"
    assert full_detail.healthy_machines_omitted == 0
    assert len(full_detail.machines) == full_detail.machine_count
    assert full_detail.region_label == "west coast (Gold Coast)"

    # Pipe networks include #209 dead-end sloshing manifold
    by_net = {pn.pipe_network_id: pn for pn in full_detail.pipe_networks}
    assert 209 in by_net
    net209 = by_net[209]
    assert net209.fluid_item_class == "Desc_LiquidOil_C"
    assert net209.fluid_item_name == "Crude Oil"
    assert net209.is_looped is False
    assert net209.has_recycled_byproduct_input is False
    assert net209.demand_m3_min == pytest.approx(600.0, abs=0.5)
    assert net209.min_cut_cap_m3_min == pytest.approx(600.0, abs=0.5)
    assert net209.extractor_avg_eff is not None
    assert net209.extractor_avg_eff == pytest.approx(84.6, abs=0.5)
    assert net209.tail_consumer_min_eff is not None
    assert net209.tail_consumer_min_eff == pytest.approx(20.0, abs=0.5)

    # Sinks and smart splitters on Rubber & Plastic
    lss = full_detail.logistics_sinks_and_splitters
    assert lss is not None
    assert lss.awesome_sink_count >= 3
    assert "Plastic" in lss.overflow_protected_items
    assert "Rubber" in lss.overflow_protected_items

    # Summary detail_level trims healthy machines and slashes JSON payload size
    resp_summary = client.get("/api/factories/fac-rubber-plastic?detail_level=summary")
    assert resp_summary.status_code == 200, resp_summary.text
    summary_bytes = len(resp_summary.content)
    summary_detail = FactoryDetail.model_validate(resp_summary.json())

    assert summary_detail.detail_level == "summary"
    assert summary_detail.healthy_machines_omitted > 0
    assert (
        len(summary_detail.machines) + summary_detail.healthy_machines_omitted
        == full_detail.machine_count
    )
    for m in summary_detail.machines:
        assert (
            m.health_status != "healthy"
            or m.efficiency_5m < 95.0
            or m.is_paused
            or bool(m.inferred_flags)
        )
    # Logistics metadata and pipe_networks remain intact in summary mode
    assert summary_detail.region_label == "west coast (Gold Coast)"
    assert summary_detail.logistics_sinks_and_splitters is not None
    assert any(pn.pipe_network_id == 209 for pn in summary_detail.pipe_networks)
    # Substantial JSON size reduction (> 50% smaller on 159-machine plant)
    assert summary_bytes < full_bytes * 0.5


def test_aluminum_ingot_recycled_byproduct_pipe_network(
    logistics_env: LogisticsEnv,
) -> None:
    client = logistics_env.client

    resp = client.get("/api/factories/fac-aluminum-ingot?detail_level=summary")
    assert resp.status_code == 200, resp.text
    detail = FactoryDetail.model_validate(resp.json())

    by_net = {pn.pipe_network_id: pn for pn in detail.pipe_networks}
    assert 44 in by_net
    net44 = by_net[44]
    assert net44.fluid_item_class == "Desc_Water_C"
    assert net44.has_recycled_byproduct_input is True
    assert net44.is_looped is True


def test_world_map_and_factory_list_populate_region_labels(
    logistics_env: LogisticsEnv,
) -> None:
    client = logistics_env.client

    r_list = client.get("/api/factories?hide_legacy=false")
    assert r_list.status_code == 200, r_list.text
    fac_list = FactoryListResponse.model_validate(r_list.json())
    assert fac_list.factories
    for fac in fac_list.factories:
        assert fac.region_label and len(fac.region_label) > 3
    rp_summary = next(f for f in fac_list.factories if f.factory_id == "fac-rubber-plastic")
    assert rp_summary.region_label == "west coast (Gold Coast)"

    r_map = client.get("/api/world/map?hide_legacy=false")
    assert r_map.status_code == 200, r_map.text
    wm = WorldMapResponse.model_validate(r_map.json())
    assert wm.factories
    assert wm.stations
    for mfac in wm.factories:
        assert mfac.region_label and len(mfac.region_label) > 3
    for mst in wm.stations:
        assert mst.region_label and len(mst.region_label) > 3

    rp_map = next(f for f in wm.factories if f.factory_id == "fac-rubber-plastic")
    assert rp_map.region_label == "west coast (Gold Coast)"
