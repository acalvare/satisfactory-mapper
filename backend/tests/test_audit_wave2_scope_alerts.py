"""Regression tests for Audit Wave 2 fixes across schemas, factories, layout3d,
plan_compare, alerts, triage, diff, db, runtime, routes_world, and routes_observability.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.analysis.alerts import _build_factory_alerts
from app.analysis.diff import (
    _extract_generator_class_name,
    _format_recovered_generators_title,
    compute_factory_history,
    compute_history_diff,
    compute_recent_fixes,
)
from app.analysis.factories import (
    _build_machine_detail,
    _infer_unpowered_machines,
    compute_plan_scope,
)
from app.analysis.layout3d import build_factory_flow2d, build_factory_layout3d
from app.analysis.plan_compare import _compare_factories
from app.analysis.triage import _entity_display_name
from app.api.routes_world import _compute_factory_hover_bottlenecks
from app.config import Settings
from app.infra.catalog import get_catalog
from app.infra.db import Database
from app.infra.plan_loader import ResolvedFactoryPlan
from app.main import app
from app.parser.domain_extract import FactoryBuildingData, InventoryItemData, PowerInfoData
from app.runtime import AppRuntime, set_runtime
from app.schemas import (
    AlertItem,
    FactoryDetail,
    FactorySummary,
    FactoryTerminalStation,
    ItemRate,
    MachineDetail,
    MapFactoryFootprint,
    PlanCompareResponse,
    PlanStationComparison,
    PlanTrainComparison,
    PowerCircuitDetail,
    StationOverlay3D,
    Vec2M,
    Vec3M,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LATEST_SAV = REPO_ROOT / "data" / "test-saves" / "latest.sav"
OLDER_SAV = REPO_ROOT / "data" / "test-saves" / "older.sav"


def _make_building(
    *,
    actor_id: str,
    short_class: str,
    category: str = "production",
    recipe_class: str | None = None,
    current_potential: float = 1.0,
    current_production_boost: float = 1.0,
    is_producing: bool = False,
    is_production_paused: bool = False,
    input_inventory: list[InventoryItemData] | None = None,
    output_inventory: list[InventoryItemData] | None = None,
    current_fuel_class: str | None = None,
) -> FactoryBuildingData:
    return FactoryBuildingData(
        actor_id=actor_id,
        class_path=f"/Game/FactoryGame/Buildable/Factory/{short_class}.{short_class}",
        short_class=short_class,
        category=category,  # type: ignore[arg-type]
        pos_cm=(0.0, 0.0, 0.0),
        quat=(0.0, 0.0, 0.0, 1.0),
        recipe_class=recipe_class,
        current_potential=current_potential,
        current_production_boost=current_production_boost,
        is_producing=is_producing,
        is_production_paused=is_production_paused,
        last_prod_produce_dur=0.0,
        last_prod_dur=0.0,
        current_prod_produce_dur=0.0,
        current_prod_dur=0.0,
        power_info=None,
        input_inventory=input_inventory or [],
        output_inventory=output_inventory or [],
        potential_inventory=[],
        extractable_resource=None,
        current_fuel_class=current_fuel_class,
        current_fuel_amount=0.0,
        has_fuel_cached=False,
        fluid_box_m3=None,
        sort_rules=[],
        components=[],
    )


# ---------------------------------------------------------------------------
# 1. Schema checks
# ---------------------------------------------------------------------------


def test_schemas_map_footprint_and_optional_unit_fields() -> None:
    assert "region_label" in MapFactoryFootprint.model_fields
    fp = MapFactoryFootprint(
        factory_id="fac-test",
        name="Test",
        centroid_m=Vec2M(x=0.0, y=0.0),
        polygon_m=[Vec2M(x=0.0, y=0.0)],
        machine_count=1,
        active_machines=1,
        avg_efficiency=100.0,
        health_status="healthy",
        region_label="Grass Fields",
    )
    assert fp.region_label == "Grass Fields"

    st = StationOverlay3D(
        station_id="st-1",
        raw_name="Fuel Out",
        concise_label="EXPORT: Fuel",
        pos_m=[0.0, 0.0, 0.0],
        quat=[0.0, 0.0, 0.0, 1.0],
        rate_unit="m3/min",
    )
    assert st.rate_unit == "m3/min"

    st_default = StationOverlay3D(
        station_id="st-2",
        raw_name="Empty",
        concise_label="EMPTY",
        pos_m=[0.0, 0.0, 0.0],
        quat=[0.0, 0.0, 0.0, 1.0],
    )
    assert st_default.rate_unit is None

    circ = PowerCircuitDetail(
        circuit_id=12,
        capacity_mw=250.0,
        production_mw=250.0,
        consumption_mw=0.0,
        max_consumption_mw=0.0,
        headroom_mw=250.0,
        utilization_pct=0.0,
        is_isolated_dead=True,
        wasting_fuel_gens=1,
        wasted_fuel_per_min=20.0,
        wasted_capacity_mw=250.0,
        fuel_item_name="Fuel",
        fuel_unit="m3/min",
    )
    assert circ.fuel_item_name == "Fuel"
    assert circ.fuel_unit == "m3/min"


# ---------------------------------------------------------------------------
# 2. Unpowered machine detection & Biomass standby
# ---------------------------------------------------------------------------


def test_unpowered_detection_key_lookup_fracking_exclusion_and_standby_mw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = get_catalog()
    monkeypatch.setattr("app.analysis.factories.extract_power_circuits", lambda _w: [])

    unwired_assembler = _make_building(
        actor_id="Persistent_Level:PersistentLevel.Build_AssemblerMk1_C_1",
        short_class="Build_AssemblerMk1_C",
        category="production",
        recipe_class="/Game/FactoryGame/Recipes/Recipe_Motor_C.Recipe_Motor_C",
        is_producing=False,
        is_production_paused=False,
    )
    fracking_ext = _make_building(
        actor_id="Persistent_Level:PersistentLevel.Build_FrackingExtractor_C_2",
        short_class="Build_FrackingExtractor_C",
        category="extractor",
        is_producing=False,
        is_production_paused=False,
    )
    passed_from_power = _make_building(
        actor_id="Persistent_Level:PersistentLevel.Build_SmelterMk1_C_3",
        short_class="Build_SmelterMk1_C",
        category="production",
        recipe_class="/Game/FactoryGame/Recipes/Recipe_IngotIron_C.Recipe_IngotIron_C",
        is_producing=False,
        is_production_paused=False,
    )

    pinfo_standby = PowerInfoData(
        component_id="pinfo_1",
        outer_path=unwired_assembler.actor_id,
        target_consumption=0.1,
        base_production=0.0,
        dynamic_production_capacity=0.0,
        is_full_blast=False,
    )
    unpowered = _infer_unpowered_machines(
        world=SimpleNamespace(),  # type: ignore[arg-type]
        buildings=[unwired_assembler, fracking_ext, passed_from_power],
        power_info_by_id={},
        power_info_by_outer={unwired_assembler.actor_id: pinfo_standby},
        power_circuits_arg={
            "unpowered_actor_ids": {passed_from_power.actor_id, fracking_ext.actor_id}
        },
        catalog=catalog,
    )

    assert unwired_assembler.actor_id in unpowered
    assert passed_from_power.actor_id in unpowered
    assert fracking_ext.actor_id not in unpowered


def test_biomass_generators_standby_and_alert_suppression() -> None:
    catalog = get_catalog()
    hub_bio = _make_building(
        actor_id="hub_bio_1",
        short_class="Build_GeneratorIntegratedBiomass_C",
        category="generator",
        is_producing=False,
        is_production_paused=False,
    )
    auto_bio = _make_building(
        actor_id="auto_bio_1",
        short_class="Build_GeneratorBiomass_Automated_C",
        category="generator",
        is_producing=False,
        is_production_paused=False,
    )
    md_hub = _build_machine_detail(hub_bio, catalog, {}, {}, set(), primary_grid_capacity_mw=0.0)
    assert md_hub.health_status == "standby"

    md_auto_big_grid = _build_machine_detail(
        auto_bio, catalog, {}, {}, set(), primary_grid_capacity_mw=5000.0
    )
    assert md_auto_big_grid.health_status == "standby"

    md_auto_small_grid = _build_machine_detail(
        auto_bio, catalog, {}, {}, set(), primary_grid_capacity_mw=120.0
    )
    assert md_auto_small_grid.health_status == "starving"

    # alerts.py suppression for biomass-only factory on >= 1000 MW grid
    bio_machine = MachineDetail(
        actor_id="auto_bio_1",
        building_class="Build_GeneratorBiomass_Automated_C",
        building_name="Biomass Burner",
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        clock_pct=100.0,
        efficiency_5m=0.0,
        health_status="starving",
    )
    fac_bio = SimpleNamespace(
        factory_id="fac-power-plant-5",
        name="Power Plant #5",
        is_legacy=False,
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        health_status="critical",
        avg_efficiency=0.0,
        machine_count=1,
        inferred_flags=[],
        machines=[bio_machine],
        inputs=[],
        outputs=[],
        serving_stations=[],
    )
    power_big = SimpleNamespace(
        response=SimpleNamespace(circuits=[SimpleNamespace(circuit_id=1, capacity_mw=35000.0)]),
        starved_generators=[],
    )
    alerts_big = _build_factory_alerts(
        SimpleNamespace(factories=[fac_bio]),
        power_result=power_big,
        catalog=catalog,
    )
    assert not any(a.code == "FACTORY_STARVING" for a in alerts_big)

    power_small = SimpleNamespace(
        response=SimpleNamespace(circuits=[SimpleNamespace(circuit_id=1, capacity_mw=200.0)]),
        starved_generators=[],
    )
    alerts_small = _build_factory_alerts(
        SimpleNamespace(factories=[fac_bio]),
        power_result=power_small,
        catalog=catalog,
    )
    assert any(a.code == "FACTORY_STARVING" for a in alerts_small)


# ---------------------------------------------------------------------------
# 3. Plan compare station names, legacy skipping, and compute_plan_scope
# ---------------------------------------------------------------------------


def test_plan_compare_resolves_human_station_names_and_skips_legacy() -> None:
    catalog = get_catalog()
    plan = ResolvedFactoryPlan(
        schema_version="1.0",
        game_build=588266,
        plan_name="Test Plan",
        generated_at=None,
        phase=4,
        tolerance_pct=5.0,
        notes="",
        global_targets=[],
        factories=[
            {
                "plan_id": "plan-rubber",
                "name": "Rubber Plant",
                "priority": "high",
                "status": "built",
                "match_hints": {"station_names": ["Rubber Export Alpha"]},
                "outputs": [
                    {
                        "item_class": "Desc_Rubber_C",
                        "display_name": "Rubber",
                        "target_per_min": 100.0,
                        "is_primary": True,
                    }
                ],
            },
            {
                "plan_id": "plan-iron",
                "name": "Iron Plate Plan",
                "priority": "medium",
                "status": "built",
                "match_hints": {},
                "outputs": [
                    {
                        "item_class": "Desc_IronPlate_C",
                        "display_name": "Iron Plate",
                        "target_per_min": 120.0,
                        "is_primary": True,
                    }
                ],
            },
        ],
        stations=[],
        train_routes=[],
    )

    active_rubber = FactoryDetail(
        factory_id="fac-active-rubber",
        name="Unnamed Site",
        is_legacy=False,
        centroid_m=Vec3M(x=100.0, y=100.0, z=0.0),
        machine_count=5,
        active_machines=5,
        avg_efficiency=100.0,
        health_status="healthy",
        power_mw=50.0,
        serving_stations=["Persistent_Level:PersistentLevel.Build_TrainStation_C_999"],
        attached_station_ids=["Build_TrainStation_C_999"],
        attached_stations=[
            FactoryTerminalStation(
                station_id="Build_TrainStation_C_999",
                raw_name="Rubber Export Alpha",
                concise_label="EXPORT: Rubber",
                physical_direction="export",
            )
        ],
        outputs=[
            ItemRate(
                item_class="Desc_Rubber_C",
                display_name="Rubber",
                rate_per_min=100.0,
                max_rate_per_min=100.0,
            )
        ],
    )
    legacy_iron = FactorySummary(
        factory_id="fac-legacy-iron",
        name="Legacy Iron",
        is_legacy=True,
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=4,
        active_machines=4,
        avg_efficiency=100.0,
        health_status="healthy",
        power_mw=16.0,
        outputs=[
            ItemRate(
                item_class="Desc_IronPlate_C",
                display_name="Iron Plate",
                rate_per_min=120.0,
                max_rate_per_min=120.0,
            )
        ],
    )
    fac_res = SimpleNamespace(summaries=[active_rubber, legacy_iron], factories=[active_rubber, legacy_iron])

    comps, _stats = _compare_factories(plan, fac_res, overrides={}, catalog=catalog)
    by_pid = {c.plan_id: c for c in comps}
    assert by_pid["plan-rubber"].matched_factory_id == "fac-active-rubber"
    assert by_pid["plan-rubber"].match_confidence == "station"
    # Legacy factory must NOT be auto-matched in Priority 2-4
    assert by_pid["plan-iron"].matched_factory_id is None

    # Priority 1 explicit manual override still matches legacy if explicitly linked
    comps_manual, _ = _compare_factories(
        plan,
        fac_res,
        overrides={"fac-legacy-iron": {"linked_plan_id": "plan-iron"}},
        catalog=catalog,
    )
    by_pid_m = {c.plan_id: c for c in comps_manual}
    assert by_pid_m["plan-iron"].matched_factory_id == "fac-legacy-iron"
    assert by_pid_m["plan-iron"].match_confidence == "manual"


def test_compute_plan_scope_unions_plan_compare_and_excludes_obsolete_trains() -> None:
    fac = SimpleNamespace(
        factory_id="fac-plan-1",
        is_legacy=False,
        in_plan=True,
        linked_plan_id="plan-1",
        machines=[],
        extractors=[],
        attached_station_ids=["Build_TrainStation_C_1"],
        serving_stations=[],
    )
    tr_active = SimpleNamespace(
        train_id="BP_Train_C_1",
        actor_id="Persistent_Level:PersistentLevel.BP_Train_C_1",
        name="Rubber Express",
        stops=[SimpleNamespace(station_id="Build_TrainStation_C_1", station_identifier_path="id1")],
    )
    tr_obsolete = SimpleNamespace(
        train_id="BP_Train_C_2",
        actor_id="Persistent_Level:PersistentLevel.BP_Train_C_2",
        name="Obsolete Steel Train",
        stops=[SimpleNamespace(station_id="Build_TrainStation_C_1", station_identifier_path="id1")],
    )
    tr_plan_only = SimpleNamespace(
        train_id="BP_Train_C_3",
        actor_id="Persistent_Level:PersistentLevel.BP_Train_C_3",
        name="Aluminum Dedicated",
        stops=[],
    )
    trains_res = SimpleNamespace(
        trains=[tr_active, tr_obsolete, tr_plan_only],
        stations=[
            SimpleNamespace(
                station_id="Build_TrainStation_C_1",
                actor_id="Persistent_Level:PersistentLevel.Build_TrainStation_C_1",
                identifier_path="id1",
                parent_factory_id="fac-plan-1",
                serving_train_ids=["BP_Train_C_1", "BP_Train_C_2"],
            )
        ],
    )
    plan_cmp = PlanCompareResponse(
        snapshot_id=1,
        save_hash="abc",
        plan_loaded=True,
        stations=[
            PlanStationComparison(
                station_id="st-plan-2",
                name_hint="Alum Out",
                matched_station_id="Build_TrainStation_C_99",
                status="matched",
            )
        ],
        trains=[
            PlanTrainComparison(
                route_id="rt-1",
                plan_name="Alum",
                matched_train_ids=["BP_Train_C_3"],
                status="matched",
            )
        ],
    )

    scope = compute_plan_scope(
        SimpleNamespace(all_factories=[fac], machine_to_factory={}, factory_members={}, station_to_factory={}),
        trains_result=trains_res,
        plan_compare=plan_cmp,
    )
    assert "Build_TrainStation_C_99" in scope.station_keys
    assert "BP_Train_C_3" in scope.train_ids
    assert "BP_Train_C_1" in scope.train_ids
    assert "BP_Train_C_2" not in scope.train_ids


# ---------------------------------------------------------------------------
# 4. Triage entity display name (#C bug)
# ---------------------------------------------------------------------------


def test_triage_entity_display_name_only_appends_numeric_short_id() -> None:
    grouped_gen = AlertItem(
        fingerprint="fp-1",
        severity="critical",
        category="power",
        code="GENERATOR_STARVED",
        title="Rubber & Plastic: 4 Fuel Generator(s) inactive or out of fuel",
        detail="4 generators starved",
        entity_type="generator",
        entity_id="fac-rubber-plastic:Build_GeneratorFuel_C",
        related_factory_id=None,
    )
    name_grouped = _entity_display_name(grouped_gen, {}, {})
    assert "(#C)" not in (name_grouped or "")
    assert name_grouped == "Rubber & Plastic: 4 Fuel Generator(s)"

    single_gen = AlertItem(
        fingerprint="fp-2",
        severity="critical",
        category="power",
        code="GENERATOR_STARVED",
        title="Fuel Generator inactive or out of fuel",
        detail="1 generator starved",
        entity_type="generator",
        entity_id="Persistent_Level:PersistentLevel.Build_GeneratorFuel_C_2147123456",
        related_factory_id=None,
    )
    assert _entity_display_name(single_gen, {}, {}) == "Fuel Generator (#2147123456)"


# ---------------------------------------------------------------------------
# 5. Diff, DB stop_count, snapshot_alerts diff, rolling label, generator title, recent-fixes filters
# ---------------------------------------------------------------------------


def test_diff_db_stop_count_real_alerts_labels_and_recent_fixes_filters(tmp_path: Path) -> None:
    catalog = get_catalog()
    db = Database(tmp_path / "audit_wave2.db")

    s1, _ = db.insert_snapshot(
        filename="s1.sav",
        save_hash="hash1",
        save_timestamp="2026-12-01T10:00:00+00:00",
        play_duration_sec=1000,
    )
    s2, _ = db.insert_snapshot(
        filename="s2.sav",
        save_hash="hash2",
        save_timestamp="2026-12-01T12:00:00+00:00",
        play_duration_sec=8200,  # +7200s = 2h
    )
    s3, _ = db.insert_snapshot(
        filename="s3.sav",
        save_hash="hash3",
        save_timestamp="2026-12-01T12:05:00+00:00",
        play_duration_sec=8500,  # +300s = 5m
    )

    # Train metrics with stop_count
    db.save_train_metrics(
        s1,
        [{"train_id": "t1", "train_name": "Express", "loop_distance_m": 1000.0, "est_loop_min": 2.0, "issue_count": 0, "stop_count": 2}],
    )
    db.save_train_metrics(
        s2,
        [{"train_id": "t1", "train_name": "Express", "loop_distance_m": 1000.0, "est_loop_min": 2.0, "issue_count": 0, "stop_count": 4}],
    )

    # Real snapshot alerts (including power/rail alerts)
    db.save_snapshot_alerts(
        s1,
        [
            {
                "fingerprint": "fp-power-1",
                "code": "POWER_DEFICIT",
                "category": "power",
                "severity": "critical",
                "title": "Circuit #28 deficit",
                "entity_type": "circuit",
                "entity_id": "28",
                "related_factory_id": "fac-active",
            },
            {
                "fingerprint": "fp-legacy-1",
                "code": "FACTORY_STARVING",
                "category": "factory",
                "severity": "critical",
                "title": "Legacy Iron: starving",
                "entity_type": "factory",
                "entity_id": "fac-legacy",
                "related_factory_id": "fac-legacy",
            },
            {
                "fingerprint": "fp-muted-1",
                "code": "FACTORY_DEGRADED",
                "category": "factory",
                "severity": "warning",
                "title": "Muted Site: degraded",
                "entity_type": "factory",
                "entity_id": "fac-active",
                "related_factory_id": "fac-active",
            },
        ],
    )
    db.save_snapshot_alerts(
        s2,
        [
            {
                "fingerprint": "fp-rail-2",
                "code": "UNREACHABLE_STOP",
                "category": "rail",
                "severity": "warning",
                "title": "Stop unreachable",
                "entity_type": "station",
                "entity_id": "st-1",
            },
        ],
    )
    db.save_snapshot_alerts(s3, [])
    db.set_alert_mute("fp-muted-1", muted=True, reason="expected")

    for sid, eff in ((s1, 60.0), (s2, 95.0), (s3, 100.0)):
        db.save_factory_metrics(
            sid,
            [
                {
                    "factory_key": "fac-active",
                    "name": "Active Plant",
                    "is_legacy": False,
                    "machine_count": 4,
                    "active_machines": 4,
                    "avg_efficiency": eff,
                    "health_status": "healthy" if eff >= 90 else "degraded",
                },
                {
                    "factory_key": "fac-legacy",
                    "name": "Legacy Iron",
                    "is_legacy": True,
                    "machine_count": 2,
                    "active_machines": 2,
                    "avg_efficiency": 100.0,
                    "health_status": "healthy",
                },
            ],
        )

    diff = compute_history_diff(db, catalog, s1, s2)
    assert len(diff.train_deltas) == 1
    assert diff.train_deltas[0].stop_count_delta == 2
    assert any(a.code == "UNREACHABLE_STOP" for a in diff.new_alerts)
    assert any(a.code == "POWER_DEFICIT" for a in diff.resolved_alerts)

    # Rolling delta label reflects actual ~2h gap rather than hardcoded "vs ~30m ago"
    hist = compute_factory_history(db, "fac-active")
    labels = [rd.window_label for rd in hist.rolling_deltas]
    assert "vs ~30m ago" not in labels
    assert any("2h ago" in lbl for lbl in labels)

    # Generator title normalization never emits "Generator(s)s recovered"
    cls_name = _extract_generator_class_name(
        {"title": "Rubber & Plastic: 12 Fuel Generator(s) inactive or out of fuel"}
    )
    assert cls_name == "Fuel Generator"
    rec_title = _format_recovered_generators_title(cls_name, 2)
    assert "Generator(s)s" not in rec_title
    assert rec_title == "Fuel Generators recovered (2 gens)"

    # Recent fixes filtering: hide_legacy + include_muted=False + plan_only
    rf_filtered = compute_recent_fixes(
        db,
        hide_legacy=True,
        include_muted=False,
    )
    fps_filtered = {f.fingerprint for f in rf_filtered.resolved_fixes}
    assert "fp-power-1" in fps_filtered
    assert "fp-legacy-1" not in fps_filtered
    assert "fp-muted-1" not in fps_filtered

    rf_plan_empty = compute_recent_fixes(
        db,
        hide_legacy=True,
        plan_only=True,
        plan_factory_ids={"fac-other"},
        include_muted=False,
    )
    assert rf_plan_empty.resolved_fixes == []


# ---------------------------------------------------------------------------
# 6. Map hover Somersloop boost (while preserving relevant_warning_ids gate)
# ---------------------------------------------------------------------------


def test_map_hover_somersloop_boost_on_blocked_demand() -> None:
    catalog = get_catalog()
    # Constructor making Iron Plate (base 20/min) with 2.0x Somersloop boost -> 40/min
    rec_key = next(
        k for k, r in catalog.recipes.items()
        if any(p.get("item_class") == "Desc_IronPlate_C" for p in r.get("products", []))
        and "IronPlate" in k
    )
    base_per_min = float(
        next(
            p["per_min"]
            for p in catalog.recipes[rec_key]["products"]
            if p.get("item_class") == "Desc_IronPlate_C"
        )
    )
    ing_inv = [
        InventoryItemData(
            slot_index=idx,
            item_class_path=f"/Game/Items/{ing['item_class']}.{ing['item_class']}",
            item_short_class=str(ing["item_class"]),
            raw_num_items=100,
            quantity=100.0,
            unit="items",
            is_fluid=False,
        )
        for idx, ing in enumerate(catalog.recipes[rec_key].get("ingredients", []))
    ]
    bldg = _make_building(
        actor_id="m_boosted",
        short_class="Build_ConstructorMk1_C",
        category="production",
        recipe_class=f"/Game/Recipes/{rec_key}.{rec_key}",
        current_potential=1.0,
        current_production_boost=2.0,
        is_producing=False,
        is_production_paused=False,
        input_inventory=ing_inv,
        output_inventory=[
            InventoryItemData(
                slot_index=0,
                item_class_path="/Game/Items/Desc_IronPlate_C.Desc_IronPlate_C",
                item_short_class="Desc_IronPlate_C",
                raw_num_items=200,
                quantity=200.0,
                unit="items",
                is_fluid=False,
            )
        ],
    )
    m_det = MachineDetail(
        actor_id="m_boosted",
        building_class="Build_ConstructorMk1_C",
        building_name="Constructor",
        recipe_class=rec_key,
        recipe_name="Iron Plate",
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        clock_pct=100.0,
        production_boost_pct=200.0,
        efficiency_5m=0.0,
        is_producing=False,
        health_status="back_pressured",
    )
    fac_det = FactoryDetail(
        factory_id="fac-boost",
        name="Boosted Plant",
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=1,
        active_machines=0,
        avg_efficiency=0.0,
        health_status="warning",
        power_mw=4.0,
        machines=[m_det],
        outputs=[
            ItemRate(
                item_class="Desc_IronPlate_C",
                display_name="Iron Plate",
                rate_per_min=0.0,
                max_rate_per_min=base_per_min * 2.0,
            )
        ],
    )
    _missing, blocked, _unp, _paused = _compute_factory_hover_bottlenecks(
        "fac-boost",
        fac_det,
        {"m_boosted": bldg},
        set(),
        set(),
        catalog,
    )
    assert len(blocked) == 1
    assert blocked[0].item_class == "Desc_IronPlate_C"
    assert abs(blocked[0].demand_per_min - (base_per_min * 2.0)) < 0.05


# ---------------------------------------------------------------------------
# 7. Real-save integration tests (older.sav -> latest.sav)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not (LATEST_SAV.is_file() and OLDER_SAV.is_file()),
    reason="Real test saves not present",
)
def test_real_save_runtime_power_trains_activate_flow2d_and_routes(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        exports_dir=tmp_path / "exports",
        db_path=tmp_path / "mapper.db",
    )
    rt = AppRuntime(settings=settings)
    set_runtime(rt)

    # Ingest older.sav (#1) then latest.sav (#2)
    snap1 = rt.ingest_save(OLDER_SAV, filename="older.sav", stage_copy=True)
    snap2 = rt.ingest_save(LATEST_SAV, filename="latest.sav", stage_copy=True)
    assert snap1 != snap2
    assert rt.active_snapshot_id == snap2

    # 1. Power circular cache broken: top_consumers have real factory_ids
    power_res = rt.get_power()
    all_tcs = [tc for c in power_res.response.circuits for tc in c.top_consumers]
    assert any(tc.factory_id is not None for tc in all_tcs)

    # 2. Cross-save prev_train_snapshot wired: delta rates populated
    assert rt.prev_train_snapshot is not None
    trains_res = rt.get_trains()
    assert trains_res is not None
    assert any(
        (t.total_load_delta_rate is not None and t.total_load_delta_rate > 0)
        or (t.total_unload_delta_rate is not None and t.total_unload_delta_rate > 0)
        for t in trains_res.trains
    )

    # 3. Unpowered excludes FrackingExtractor and includes real unwired machines
    facs_all = rt.get_factories(hide_legacy=False)
    assert facs_all is not None
    extracted = facs_all.extracted
    unpowered_classes = {
        extracted.buildings_by_id[aid].short_class
        for aid in facs_all.unpowered_machine_ids
        if aid in extracted.buildings_by_id
    }
    assert "Build_FrackingExtractor_C" not in unpowered_classes
    assert len(facs_all.unpowered_machine_ids) >= 4

    # 4. Biomass-only plants do not emit CRITICAL FACTORY_STARVING alerts
    alerts_res = rt.get_alerts(hide_legacy=True, include_muted=False)
    biomass_starving = [
        a
        for a in alerts_res.alerts
        if a.code == "FACTORY_STARVING" and "Power Plant #" in a.title
    ]
    assert biomass_starving == []

    # 5. Generator 2D Flow has real incoming fuel edges (no fake 1,700 m3/min Fuel export)
    # and Coal plants include supplemental Water in inputs and 3D ports
    fuel_fac = next(
        (f for f in facs_all.factories if f.factory_id == "fac-rubber-plastic"),
        None,
    )
    if fuel_fac is not None:
        flow = build_factory_flow2d(rt.world, rt.catalog, fuel_fac.factory_id, facs_all)
        gen_nodes = [n for n in flow.nodes if "generator" in n.id]
        assert gen_nodes
        assert any(e.target == gen_nodes[0].id and e.theoretical_rate_per_min > 0 for e in flow.edges)

    coal_fac = next(
        (
            f
            for f in facs_all.factories
            if any(m.building_class == "Build_GeneratorCoal_C" for m in f.machines)
        ),
        None,
    )
    assert coal_fac is not None
    assert any(inp.item_class == "Desc_Water_C" and (inp.max_rate_per_min or 0.0) > 0 for inp in coal_fac.inputs)
    layout = build_factory_layout3d(
        rt.world,
        rt.catalog,
        rt.building_specs_3d,
        coal_fac.factory_id,
        facs_all,
        power_result=power_res,
    )
    coal_insts = [i for i in layout.instances if i.building_class == "Build_GeneratorCoal_C"]
    assert coal_insts
    assert any(io.item_class == "Desc_Water_C" and io.max_per_min > 0 for io in coal_insts[0].inputs_io)

    # Check local fluid extractor fallback in build_factory_flow2d divides L/min by 1000.0
    water_pump = next(
        (b for b in extracted.buildings if b.short_class == "Build_WaterPump_C"),
        None,
    )
    if water_pump is not None:
        # Temporarily simulate a factory with no attached extractors but a local water pump member
        fake_fid = coal_fac.factory_id
        saved_exts = coal_fac.extractors
        saved_members = facs_all.factory_members[fake_fid]
        try:
            coal_fac.extractors = []
            facs_all.factory_members[fake_fid] = set(saved_members) | {water_pump.actor_id}
            flow_wp = build_factory_flow2d(rt.world, rt.catalog, fake_fid, facs_all)
            wp_nodes = [n for n in flow_wp.nodes if n.id.startswith("ext-desc-water")]
            assert wp_nodes
            assert wp_nodes[0].theoretical_rate_per_min <= 600.0
        finally:
            coal_fac.extractors = saved_exts
            facs_all.factory_members[fake_fid] = saved_members

    # 6. SnapshotSummary.factory_count matches active non-legacy factories
    snap2_meta = rt.db.get_snapshot(snap2)
    assert snap2_meta is not None
    active_fac_count = sum(1 for f in facs_all.summaries if not f.is_legacy)
    assert snap2_meta["factory_count"] == active_fac_count

    # 7. API endpoints: balance locations default hide_legacy=True, map hide_legacy,
    #    history/diff default predecessor, recent-fixes scope, and snapshot activate
    client = TestClient(app)

    loc_default = client.get("/api/balance/Desc_IronIngot_C/locations")
    loc_true = client.get("/api/balance/Desc_IronIngot_C/locations?hide_legacy=true")
    assert loc_default.status_code == 200
    assert loc_true.status_code == 200
    assert loc_default.json()["locations"] == loc_true.json()["locations"]

    map_active = client.get("/api/world/map?hide_legacy=true").json()
    assert not any("obsolete" in t["name"].lower() for t in map_active["trains"])
    assert not any("(legacy)" in s["name"].lower() for s in map_active["stations"])

    diff_default = client.get("/api/history/diff")
    assert diff_default.status_code == 200
    diff_body = diff_default.json()
    assert diff_body["from_snapshot"]["id"] == snap1
    assert diff_body["to_snapshot"]["id"] == snap2

    rf_resp = client.get("/api/history/recent-fixes?hide_legacy=true&plan_only=false")
    assert rf_resp.status_code == 200

    # Activate snapshot #1 and verify active snapshot switched
    act_resp = client.post(f"/api/snapshots/{snap1}/activate")
    assert act_resp.status_code == 200
    assert act_resp.json()["id"] == snap1
    assert act_resp.json()["is_active"] is True
    assert rt.active_snapshot_id == snap1

    # Missing snapshot returns 404
    missing_resp = client.post("/api/snapshots/999999/activate")
    assert missing_resp.status_code == 404
