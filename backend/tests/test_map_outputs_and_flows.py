"""Tests for true leaving factory outputs and enriched macro-graph flow edges on latest.sav."""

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
    MacroGraphResponse,
    WorldMapResponse,
)

_FORBIDDEN_SPECIAL_ITEMS = frozenset(
    {
        "Desc_None_C",
        "FGNoneDescriptor",
        "Desc_Wildcard_C",
        "FGWildCardDescriptor",
        "Desc_Overflow_C",
        "FGOverflowDescriptor",
        "Desc_AnyUndefined_C",
        "FGAnyUndefinedDescriptor",
    }
)


@dataclass
class OutputsFlowsEnv:
    client: TestClient
    runtime: AppRuntime


@pytest.fixture(scope="module")
def outputs_flows_env(
    latest_sav_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> OutputsFlowsEnv:
    """Ingest real latest.sav into an isolated temp DATA_DIR."""
    data_dir = tmp_path_factory.mktemp("map_outputs_flows_data")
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
    env = OutputsFlowsEnv(client=client, runtime=runtime)
    try:
        yield env
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()


def test_true_leaving_outputs_exclude_internal_intermediates(
    outputs_flows_env: OutputsFlowsEnv,
) -> None:
    client = outputs_flows_env.client

    r_list = client.get("/api/factories?hide_legacy=false")
    assert r_list.status_code == 200, r_list.text
    fac_list = FactoryListResponse.model_validate(r_list.json())
    by_id = {f.factory_id: f for f in fac_list.factories}

    # fac-modular-frame: Modular Frame ONLY (no Copper Ingot, no Wire)
    mf = by_id.get("fac-modular-frame")
    assert mf is not None
    mf_out_classes = [o.item_class for o in mf.outputs]
    assert mf_out_classes == ["Desc_ModularFrame_C"]
    assert "Desc_CopperIngot_C" not in mf_out_classes
    assert "Desc_Wire_C" not in mf_out_classes

    # Detail endpoint agrees with summary
    r_mf_detail = client.get("/api/factories/fac-modular-frame")
    assert r_mf_detail.status_code == 200, r_mf_detail.text
    mf_detail = FactoryDetail.model_validate(r_mf_detail.json())
    assert [o.item_class for o in mf_detail.outputs] == ["Desc_ModularFrame_C"]

    # fac-heavy-modular-frame: Heavy Modular Frame ONLY (no Steel Ingot, no EIB)
    hmf = by_id.get("fac-heavy-modular-frame")
    assert hmf is not None
    hmf_out_classes = [o.item_class for o in hmf.outputs]
    assert hmf_out_classes == ["Desc_ModularFrameHeavy_C"]
    assert "Desc_SteelIngot_C" not in hmf_out_classes
    assert "Desc_SteelPlateReinforced_C" not in hmf_out_classes

    # fac-modular-frame-1300_2100: Modular Frame ONLY (no Iron Ingot, Iron Rod, RIP)
    mf2 = by_id.get("fac-modular-frame-1300_2100")
    assert mf2 is not None
    mf2_out_classes = [o.item_class for o in mf2.outputs]
    assert mf2_out_classes == ["Desc_ModularFrame_C"]
    assert "Desc_IronIngot_C" not in mf2_out_classes
    assert "Desc_IronRod_C" not in mf2_out_classes
    assert "Desc_IronPlateReinforced_C" not in mf2_out_classes

    # fac-automated-wiring: Automated Wiring ONLY (no Cable, no Copper Ingot)
    aw = by_id.get("fac-automated-wiring")
    assert aw is not None
    assert [o.item_class for o in aw.outputs] == ["Desc_SpaceElevatorPart_3_C"]

    # Fallback check: fac-solid-biofuel retains its outputs instead of becoming empty
    bio = by_id.get("fac-solid-biofuel")
    assert bio is not None
    assert len(bio.outputs) >= 1


def test_rubber_plastic_retains_both_leaving_outputs_and_map_icons(
    outputs_flows_env: OutputsFlowsEnv,
) -> None:
    client = outputs_flows_env.client

    r_list = client.get("/api/factories?hide_legacy=false")
    assert r_list.status_code == 200, r_list.text
    fac_list = FactoryListResponse.model_validate(r_list.json())
    fac_by_id = {f.factory_id: f for f in fac_list.factories}

    for fid in ("fac-rubber-plastic", "fac-rubber-plastic-1700_2100"):
        fac = fac_by_id.get(fid)
        assert fac is not None, f"Missing {fid}"
        out_classes = {o.item_class for o in fac.outputs}
        assert "Desc_Plastic_C" in out_classes
        assert "Desc_Rubber_C" in out_classes
        assert "Desc_LiquidFuel_C" not in out_classes

    r_map = client.get("/api/world/map?hide_legacy=false")
    assert r_map.status_code == 200, r_map.text
    wm = WorldMapResponse.model_validate(r_map.json())
    map_by_id = {f.factory_id: f for f in wm.factories}

    for fid in ("fac-rubber-plastic", "fac-rubber-plastic-1700_2100"):
        mfac = map_by_id.get(fid)
        assert mfac is not None
        assert mfac.primary_output_item_class == "Desc_Plastic_C"
        assert mfac.secondary_output_item_class == "Desc_Rubber_C"
        assert {o.item_class for o in mfac.primary_outputs} == {
            "Desc_Plastic_C",
            "Desc_Rubber_C",
        }

    map_mf = map_by_id.get("fac-modular-frame")
    assert map_mf is not None
    assert map_mf.primary_output_item_class == "Desc_ModularFrame_C"
    assert map_mf.secondary_output_item_class is None
    assert [o.item_class for o in map_mf.primary_outputs] == ["Desc_ModularFrame_C"]


def test_macro_graph_enriched_train_and_cross_factory_belt_edges(
    outputs_flows_env: OutputsFlowsEnv,
) -> None:
    client = outputs_flows_env.client

    r_mg = client.get("/api/macro-graph?hide_legacy=false&plan_only=false")
    assert r_mg.status_code == 200, r_mg.text
    mg = MacroGraphResponse.model_validate(r_mg.json())
    node_ids = {n.id for n in mg.nodes}
    assert len(node_ids) >= 50
    assert len(mg.edges) >= 100

    # No special/placeholder filter descriptors should ever appear as edge items
    for edge in mg.edges:
        assert edge.item_class not in _FORBIDDEN_SPECIAL_ITEMS, f"Bogus edge item: {edge}"
        assert edge.source in node_ids
        assert edge.target in node_ids
        assert edge.source != edge.target

    # Every train edge must populate train_id, train_name, source_station_name, target_station_name
    train_edges = [e for e in mg.edges if e.transport_mode == "train"]
    assert len(train_edges) >= 80
    for te in train_edges:
        assert te.train_id and te.train_id.startswith("BP_Train_C_")
        assert te.train_name
        assert te.source_station_name
        assert te.target_station_name

    # Cross-factory belt edges are present
    belt_edges = [e for e in mg.edges if e.transport_mode == "belt"]
    assert len(belt_edges) >= 15

    # fac-modular-frame has BOTH incoming sushi belt edges and outgoing train edges
    mf_in = [e for e in mg.edges if e.target == "fac-modular-frame"]
    mf_out = [e for e in mg.edges if e.source == "fac-modular-frame"]

    mf_in_belts = [e for e in mf_in if e.transport_mode == "belt"]
    mf_in_items = {(e.source, e.item_class, e.source_station_name) for e in mf_in_belts}
    assert ("fac-automated-wiring", "Desc_IronPlate_C", "Automated Wiring") in mf_in_items
    assert ("fac-automated-wiring", "Desc_SteelPipe_C", "Automated Wiring") in mf_in_items

    mf_out_trains = [e for e in mf_out if e.transport_mode == "train"]
    mf_out_targets = {(e.target, e.item_class) for e in mf_out_trains}
    assert ("fac-heavy-modular-frame", "Desc_ModularFrame_C") in mf_out_targets
    assert ("fac-versatile-framework", "Desc_ModularFrame_C") in mf_out_targets
    for te in mf_out_trains:
        assert te.train_id
        assert te.train_name
        assert te.source_station_name
        assert te.target_station_name

    # Direct belt from Motor factory into Modular Engine carries Motor (not mislabeled as Rubber)
    motor_to_me = [
        e
        for e in belt_edges
        if e.source == "fac-motor--500_2300" and e.target == "fac-modular-engine"
    ]
    assert any(e.item_class == "Desc_Motor_C" for e in motor_to_me)
    assert all(e.item_class != "Desc_Rubber_C" for e in motor_to_me)

    # Consistent with hide_legacy=true as well
    r_mg_active = client.get("/api/macro-graph?hide_legacy=true")
    assert r_mg_active.status_code == 200, r_mg_active.text
    mg_active = MacroGraphResponse.model_validate(r_mg_active.json())
    active_node_ids = {n.id for n in mg_active.nodes}
    for edge in mg_active.edges:
        assert edge.source in active_node_ids
        assert edge.target in active_node_ids
        assert edge.item_class not in _FORBIDDEN_SPECIAL_ITEMS
