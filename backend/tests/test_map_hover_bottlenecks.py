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


def test_harmless_onsite_intermediates_filtered_on_real_save(
    hover_env: HoverBottleneckEnv,
) -> None:
    """Overbuilt on-site single-output intermediates must not trigger hover/health/alert noise."""
    map_resp = hover_env.client.get("/api/world/map?hide_legacy=false")
    assert map_resp.status_code == 200, map_resp.text
    wm = WorldMapResponse.model_validate(map_resp.json())
    by_id = {f.factory_id: f for f in wm.factories}

    # Rotor (fac-rotor--200_2100): healthy Rotor assemblers fed by overbuilt Wire constructors
    rotor = by_id.get("fac-rotor--200_2100")
    assert rotor is not None
    assert rotor.health_status == "healthy"
    assert not any(i.item_class == "Desc_Wire_C" for i in rotor.blocked_outputs)
    assert rotor.blocked_outputs == []
    assert rotor.alert_count == 0

    # Modular Frame (fac-modular-frame): overbuilt Wire + Copper Ingot must not appear as blocked
    mf = by_id.get("fac-modular-frame")
    assert mf is not None
    mf_blocked = {i.item_class for i in mf.blocked_outputs}
    assert "Desc_Wire_C" not in mf_blocked
    assert "Desc_CopperIngot_C" not in mf_blocked
    assert mf.blocked_outputs == []

    # True leaving-output backup (fac-rotor: Rotor itself backed up) MUST still be reported
    rotor_se = by_id.get("fac-rotor")
    assert rotor_se is not None
    assert any(i.item_class == "Desc_Rotor_C" for i in rotor_se.blocked_outputs)
    assert not any(
        i.item_class in {"Desc_IronIngot_C", "Desc_IronRod_C", "Desc_IronScrew_C"}
        for i in rotor_se.blocked_outputs
    )

    # Verify /api/alerts does NOT fire FACTORY_BACK_PRESSURED for Rotor or Modular Frame,
    # while STILL firing it for true leaving-output backups like Concrete and Rotor (SE).
    alerts_resp = hover_env.client.get("/api/alerts?hide_legacy=false&include_muted=true")
    assert alerts_resp.status_code == 200, alerts_resp.text
    bp_fids = {
        a["related_factory_id"]
        for a in alerts_resp.json()["alerts"]
        if a["code"] == "FACTORY_BACK_PRESSURED"
    }
    assert "fac-rotor--200_2100" not in bp_fids
    assert "fac-modular-frame" not in bp_fids
    assert "fac-concrete-1500_1200" in bp_fids
    assert "fac-rotor" in bp_fids


def test_multi_output_byproduct_backup_is_strictly_preserved() -> None:
    """Multi-output recipes (e.g. Plastic + Heavy Oil Residue) MUST still warn when byproduct jams."""
    from dataclasses import dataclass as _dc
    from dataclasses import field as _field

    from app.analysis.alerts import analyze_alerts
    from app.analysis.factories import (
        _rollup_factory_health,
        find_harmless_internal_bp_machine_ids,
    )
    from app.api.routes_world import _compute_factory_hover_bottlenecks
    from app.infra.catalog import get_catalog
    from app.schemas import (
        FactoryDetail,
        InventoryEntry,
        ItemRate,
        MachineDetail,
        Vec3M,
    )

    @_dc
    class _FakeInv:
        item_short_class: str
        quantity: float

    @_dc
    class _FakeBuilding:
        actor_id: str
        category: str = "production"
        short_class: str = "Build_OilRefinery_C"
        recipe_class: str = "Recipe_Plastic_C"
        current_potential: float = 1.0
        is_producing: bool = False
        is_production_paused: bool = False
        input_inventory: list[_FakeInv] = _field(default_factory=list)
        output_inventory: list[_FakeInv] = _field(default_factory=list)

    @_dc
    class _FakeFactoriesRes:
        factories: list[FactoryDetail]
        all_factories: list[FactoryDetail]
        summaries: list[FactoryDetail]

    catalog = get_catalog()
    assert "Recipe_Plastic_C" in catalog.recipes
    assert len(catalog.recipes["Recipe_Plastic_C"]["products"]) >= 2

    # Plastic refinery jammed on Heavy Oil Residue byproduct, paired with a Residual Fuel refinery
    # consuming Heavy Oil Residue on-site (so HOR is in internally_consumed_items and NOT in outputs!)
    plastic_m = MachineDetail(
        actor_id="ref_plastic_1",
        building_class="Build_OilRefinery_C",
        building_name="Refinery",
        recipe_class="Recipe_Plastic_C",
        recipe_name="Plastic",
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        is_producing=False,
        efficiency_5m=20.0,
        health_status="back_pressured",
        input_inventory=[
            InventoryEntry(
                item_class="Desc_LiquidOil_C",
                display_name="Crude Oil",
                quantity=50.0,
                unit="m3",
                fill_pct=100.0,
            )
        ],
        output_inventory=[
            InventoryEntry(
                item_class="Desc_Plastic_C",
                display_name="Plastic",
                quantity=10.0,
                unit="items",
                fill_pct=5.0,
            ),
            InventoryEntry(
                item_class="Desc_HeavyOilResidue_C",
                display_name="Heavy Oil Residue",
                quantity=50.0,
                unit="m3",
                fill_pct=100.0,
            ),
        ],
    )
    fuel_m = MachineDetail(
        actor_id="ref_fuel_1",
        building_class="Build_OilRefinery_C",
        building_name="Refinery",
        recipe_class="Recipe_ResidualFuel_C",
        recipe_name="Residual Fuel",
        pos_m=Vec3M(x=10.0, y=0.0, z=0.0),
        is_producing=True,
        efficiency_5m=100.0,
        health_status="healthy",
        input_inventory=[
            InventoryEntry(
                item_class="Desc_HeavyOilResidue_C",
                display_name="Heavy Oil Residue",
                quantity=50.0,
                unit="m3",
                fill_pct=100.0,
            )
        ],
        output_inventory=[],
    )

    leaving_outputs = [
        ItemRate(
            item_class="Desc_Plastic_C",
            display_name="Plastic",
            rate_per_min=20.0,
            max_rate_per_min=20.0,
        ),
        ItemRate(
            item_class="Desc_LiquidFuel_C",
            display_name="Fuel",
            rate_per_min=40.0,
            max_rate_per_min=40.0,
            unit="m3/min",
        ),
    ]
    leaving_set = {o.item_class for o in leaving_outputs}

    # 1. Helper MUST NOT mark the multi-output Plastic refinery as harmless
    harmless_ids = find_harmless_internal_bp_machine_ids(
        [plastic_m, fuel_m], leaving_set, catalog
    )
    assert "ref_plastic_1" not in harmless_ids

    # 2. Health rollup MUST still flag warning
    health, _flags, avg_eff, _active = _rollup_factory_health(
        [plastic_m, fuel_m], harmless_internal_bp_ids=harmless_ids
    )
    assert avg_eff == 60.0
    assert health == "warning"

    fac_detail = FactoryDetail(
        factory_id="fac-synth-plastic",
        name="Synthetic Plastic",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=2,
        active_machines=1,
        avg_efficiency=avg_eff,
        health_status=health,
        power_mw=60.0,
        outputs=leaving_outputs,
        machines=[plastic_m, fuel_m],
    )

    # 3. Hover bottlenecks MUST still report Heavy Oil Residue in blocked_outputs
    bldgs_by_id = {
        "ref_plastic_1": _FakeBuilding(
            actor_id="ref_plastic_1",
            recipe_class="Recipe_Plastic_C",
            is_producing=False,
            input_inventory=[_FakeInv("Desc_LiquidOil_C", 50.0)],
            output_inventory=[
                _FakeInv("Desc_Plastic_C", 10.0),
                _FakeInv("Desc_HeavyOilResidue_C", 50.0),
            ],
        ),
        "ref_fuel_1": _FakeBuilding(
            actor_id="ref_fuel_1",
            recipe_class="Recipe_ResidualFuel_C",
            is_producing=True,
            input_inventory=[_FakeInv("Desc_HeavyOilResidue_C", 50.0)],
            output_inventory=[],
        ),
    }
    missing, blocked, _unp, _paused = _compute_factory_hover_bottlenecks(
        "fac-synth-plastic",
        fac_detail,
        bldgs_by_id,
        set(),
        set(),
        catalog,
        summary=fac_detail,
    )
    assert missing == []
    assert any(
        b.item_class == "Desc_HeavyOilResidue_C" and b.reason == "output full"
        for b in blocked
    )

    # 4. Alert engine MUST still emit FACTORY_BACK_PRESSURED for Heavy Oil Residue
    alerts_res = analyze_alerts(
        snapshot_id=1,
        save_hash="synth",
        hide_legacy=False,
        factories_result=_FakeFactoriesRes(
            factories=[fac_detail],
            all_factories=[fac_detail],
            summaries=[fac_detail],
        ),
        catalog=catalog,
    )
    bp_alerts = [a for a in alerts_res.alerts if a.code == "FACTORY_BACK_PRESSURED"]
    assert len(bp_alerts) == 1
    assert bp_alerts[0].related_factory_id == "fac-synth-plastic"
    assert bp_alerts[0].highlight_item_class == "Desc_HeavyOilResidue_C"


def test_root_cause_hover_badges_and_hmf_screw_belt_bottleneck(
    hover_env: HoverBottleneckEnv,
) -> None:
    """Hover missing_inputs must collapse intermediate symptoms into leaf root causes
    with supply-source badges, and detect internal belt bottlenecks (backed-up outputs
    while downstream starves) while ignoring dead unrelated legacy stages."""
    from dataclasses import dataclass as _dc
    from dataclasses import field as _field

    from app.api.routes_world import _compute_factory_hover_bottlenecks
    from app.infra.catalog import GameCatalog
    from app.schemas import FactoryDetail, InventoryEntry, ItemRate, MachineDetail, Vec3M

    # 1. Real-save spot-checks for root-cause badges
    wm = WorldMapResponse.model_validate(
        hover_env.client.get("/api/world/map?hide_legacy=false").json()
    )
    by_id = {f.factory_id: f for f in wm.factories}

    mf = by_id["fac-modular-frame"]
    assert any(
        i.item_class == "Desc_IronPlate_C"
        and i.source_kind == "train"
        and i.source_badge
        and i.source_badge.startswith("TRAIN:")
        for i in mf.missing_inputs
    ), f"Expected Modular Frame leaf root cause Iron Plate (train), got {mf.missing_inputs}"

    sp2 = next(f for f in wm.factories if f.name == "Steel Pipe #2")
    assert any(
        i.item_class == "Desc_SteelIngot_C"
        and i.source_kind == "onsite_underbuilt"
        and i.source_badge
        and "ON-SITE UNDERBUILT" in i.source_badge
        for i in sp2.missing_inputs
    ), f"Expected Steel Pipe #2 on-site underbuilt Steel Ingot, got {sp2.missing_inputs}"

    rp = by_id["fac-rubber-plastic"]
    assert any(
        i.item_class == "Desc_LiquidOil_C"
        and i.source_kind == "pipe_sloshing"
        and i.source_badge == "PIPE SLOSHING"
        for i in rp.missing_inputs
    )

    # 2. Synthetic live-HMF scenario:
    # 7 HMF Manufacturers (4 healthy, 3 starving for Screws; MF/SP/EIB all 100% full),
    # 6 Steel Screw Constructors (Steel Beam 100% full, Screws output backed up at 85%),
    # 6 dead legacy Coke Steel Foundries (0%, missing Petroleum Coke).
    catalog = GameCatalog.load()

    @_dc
    class _FakeInv:
        item_short_class: str
        quantity: float

    @_dc
    class _FakeBldg:
        actor_id: str
        recipe_class: str
        is_producing: bool
        input_inventory: list[_FakeInv] = _field(default_factory=list)
        output_inventory: list[_FakeInv] = _field(default_factory=list)
        category: str = "production"
        short_class: str = "Build_ManufacturerMk1_C"
        current_potential: float = 1.0
        is_production_paused: bool = False

    def _ie(ic: str, name: str, qty: float, fill: float) -> InventoryEntry:
        return InventoryEntry(
            item_class=ic, display_name=name, quantity=qty, unit="items", fill_pct=fill
        )

    machines: list[MachineDetail] = []
    bldgs_by_id: dict[str, _FakeBldg] = {}

    for i in range(7):
        starved = i >= 4
        aid = f"hmf_{i}"
        screws_qty = 10.0 if starved else 500.0
        screws_fill = 2.0 if starved else 100.0
        machines.append(
            MachineDetail(
                actor_id=aid,
                building_class="Build_ManufacturerMk1_C",
                building_name="Manufacturer",
                recipe_class="Recipe_ModularFrameHeavy_C",
                recipe_name="Heavy Modular Frame",
                pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
                clock_pct=100.0,
                somersloop_count=0,
                production_boost_pct=100.0,
                is_producing=not starved,
                efficiency_5m=52.0 if starved else 100.0,
                power_mw=55.0,
                health_status="starving" if starved else "healthy",
                input_inventory=[
                    _ie("Desc_ModularFrame_C", "Modular Frame", 50.0, 100.0),
                    _ie("Desc_SteelPipe_C", "Steel Pipe", 200.0, 100.0),
                    _ie("Desc_SteelPlateReinforced_C", "Encased Industrial Beam", 100.0, 100.0),
                    _ie("Desc_IronScrew_C", "Screws", screws_qty, screws_fill),
                ],
                output_inventory=[],
            )
        )
        bldgs_by_id[aid] = _FakeBldg(
            actor_id=aid,
            recipe_class="Recipe_ModularFrameHeavy_C",
            is_producing=not starved,
            input_inventory=[
                _FakeInv("Desc_ModularFrame_C", 50.0),
                _FakeInv("Desc_SteelPipe_C", 200.0),
                _FakeInv("Desc_SteelPlateReinforced_C", 100.0),
                _FakeInv("Desc_IronScrew_C", screws_qty),
            ],
        )

    for i in range(6):
        aid = f"screw_{i}"
        machines.append(
            MachineDetail(
                actor_id=aid,
                building_class="Build_ConstructorMk1_C",
                building_name="Constructor",
                recipe_class="Recipe_Alternate_Screw_2_C",
                recipe_name="Alternate: Steel Screw",
                pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
                clock_pct=100.0,
                somersloop_count=0,
                production_boost_pct=100.0,
                is_producing=True,
                efficiency_5m=86.0,
                power_mw=4.0,
                health_status="back_pressured",
                input_inventory=[_ie("Desc_SteelPlate_C", "Steel Beam", 200.0, 100.0)],
                output_inventory=[_ie("Desc_IronScrew_C", "Screws", 425.0, 85.0)],
            )
        )
        bldgs_by_id[aid] = _FakeBldg(
            actor_id=aid,
            recipe_class="Recipe_Alternate_Screw_2_C",
            is_producing=True,
            short_class="Build_ConstructorMk1_C",
            input_inventory=[_FakeInv("Desc_SteelPlate_C", 200.0)],
            output_inventory=[_FakeInv("Desc_IronScrew_C", 425.0)],
        )

    for i in range(6):
        aid = f"coke_{i}"
        machines.append(
            MachineDetail(
                actor_id=aid,
                building_class="Build_FoundryMk1_C",
                building_name="Foundry",
                recipe_class="Recipe_Alternate_CokeSteelIngot_C",
                recipe_name="Alternate: Coke Steel Ingot",
                pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
                clock_pct=100.0,
                somersloop_count=0,
                production_boost_pct=100.0,
                is_producing=False,
                efficiency_5m=0.0,
                power_mw=0.0,
                health_status="starving",
                input_inventory=[_ie("Desc_OreIron_C", "Iron Ore", 100.0, 100.0)],
                output_inventory=[],
            )
        )
        bldgs_by_id[aid] = _FakeBldg(
            actor_id=aid,
            recipe_class="Recipe_Alternate_CokeSteelIngot_C",
            is_producing=False,
            short_class="Build_FoundryMk1_C",
            input_inventory=[_FakeInv("Desc_OreIron_C", 100.0)],
        )

    hmf_detail = FactoryDetail(
        factory_id="fac-synth-hmf",
        name="Heavy Modular Frame (HMF)",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=len(machines),
        active_machines=10,
        avg_efficiency=79.4,
        health_status="warning",
        power_mw=409.0,
        outputs=[
            ItemRate(
                item_class="Desc_ModularFrameHeavy_C",
                display_name="Heavy Modular Frame",
                rate_per_min=11.1,
                max_rate_per_min=14.0,
            )
        ],
        machines=machines,
    )

    missing, _blocked, _unp, _paused = _compute_factory_hover_bottlenecks(
        "fac-synth-hmf",
        hmf_detail,
        bldgs_by_id,
        set(),
        set(),
        catalog,
        summary=hmf_detail,
    )
    classes = [m.item_class for m in missing]
    assert classes == ["Desc_IronScrew_C"], f"Expected ONLY Screws root cause, got {missing}"
    screw_rc = missing[0]
    assert screw_rc.source_kind == "onsite_belt_bottleneck"
    assert screw_rc.source_badge and "BELT BOTTLENECK" in screw_rc.source_badge
    assert screw_rc.causal_chain and "+120/m underbuilt" in screw_rc.causal_chain
