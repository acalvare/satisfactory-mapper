"""Tests for Alert Signal-to-Noise, Hysteresis, and Oscillation Handling Overhaul.

Covers:
1. Legacy/plan scoping & grouping of GENERATOR_STARVED by site + generator class,
   including hide_legacy and plan_only filtering (no circuit-ID leak for off-plan plants)
   and non-plan legacy train hygiene filtering.
2. Biomass Burner suppression on >= 1000 MW grids and <= 5.0 MW stray circuit demotion
   to severity="info" / triage advisory bucket.
3. Tiny off-plan manual-feed personal processor demotion (Alien DNA Capsule, Power Shard,
   Solid Biofuel) to severity="info" / triage advisory bucket.
4. Near-100% hysteresis floor (>= 97.5%) in factory health rollup and FACTORY_STARVING suppression.
5. 2-snapshot sustained recovery, paused-clock guard, flapper suppression, and
   topology-edit immediate recovery in compute_recent_fixes.
6. Explicit oscillating and batch_wave classification on alerts (annotate_alert_stability),
   triage markdown rendering, and factory history (compute_factory_history), plus real
   latest.sav API verification.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.analysis.alerts import analyze_alerts
from app.analysis.diff import (
    annotate_alert_stability,
    compute_factory_history,
    compute_recent_fixes,
)
from app.analysis.factories import PlanScope, _rollup_factory_health
from app.analysis.power import PowerAnalysisResult, analyze_power
from app.analysis.triage import build_triage, render_triage_markdown
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.main import app
from app.parser.save_model import SaveWorld
from app.runtime import AppRuntime, reset_runtime, set_runtime
from app.schemas import (
    AlertItem,
    AlertListResponse,
    DockingRuleSetSchema,
    FactoryDetail,
    FactoryHistoryResponse,
    FactorySummary,
    InventoryEntry,
    ItemRate,
    MachineDetail,
    PowerCircuitDetail,
    PowerGridResponse,
    StationDetail,
    TimetableStopDetail,
    TrainDetail,
    TrainDiagnostic,
    TriageResponse,
    Vec3M,
)


@dataclass
class _FakeFactories:
    all_factories: list[FactoryDetail]
    factories: list[FactoryDetail] = field(default_factory=list)
    summaries: list[FactorySummary] = field(default_factory=list)
    machine_to_factory: dict[str, str] = field(default_factory=dict)
    station_to_factory: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.factories:
            self.factories = list(self.all_factories)
        if not self.summaries:
            self.summaries = list(self.all_factories)


@dataclass
class _FakeTrains:
    trains: list[TrainDetail]
    stations: list[StationDetail] = field(default_factory=list)


def _make_machine(
    actor_id: str,
    *,
    health_status: str = "healthy",
    efficiency_5m: float = 100.0,
    is_producing: bool = True,
    recipe_class: str | None = "Recipe_Plastic_C",
    recipe_name: str | None = "Plastic",
    input_inventory: list[InventoryEntry] | None = None,
) -> MachineDetail:
    return MachineDetail(
        actor_id=actor_id,
        building_class="Build_OilRefinery_C",
        building_name="Refinery",
        recipe_class=recipe_class,
        recipe_name=recipe_name,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        is_producing=is_producing,
        efficiency_5m=efficiency_5m,
        health_status=health_status,  # type: ignore[arg-type]
        input_inventory=input_inventory or [],
    )


def _make_factory(
    fid: str,
    name: str,
    *,
    is_legacy: bool = False,
    in_plan: bool = False,
    linked_plan_id: str | None = None,
    machine_count: int = 10,
    active_machines: int = 10,
    avg_efficiency: float = 100.0,
    health_status: str = "healthy",
    outputs: list[ItemRate] | None = None,
    machines: list[MachineDetail] | None = None,
) -> FactoryDetail:
    return FactoryDetail(
        factory_id=fid,
        name=name,
        is_legacy=is_legacy,
        in_plan=in_plan,
        linked_plan_id=linked_plan_id,
        centroid_m=Vec3M(x=100.0, y=200.0, z=0.0),
        machine_count=machine_count,
        active_machines=active_machines,
        avg_efficiency=avg_efficiency,
        health_status=health_status,  # type: ignore[arg-type]
        power_mw=50.0,
        outputs=outputs or [],
        machines=machines or [],
    )


def _make_circuit(
    cid: int,
    *,
    capacity_mw: float,
    consumption_mw: float,
    deficit_inferred: bool = False,
) -> PowerCircuitDetail:
    return PowerCircuitDetail(
        circuit_id=cid,
        capacity_mw=capacity_mw,
        production_mw=min(capacity_mw, consumption_mw),
        consumption_mw=consumption_mw,
        max_consumption_mw=consumption_mw,
        headroom_mw=round(capacity_mw - consumption_mw, 2),
        utilization_pct=round((consumption_mw / capacity_mw) * 100.0, 2) if capacity_mw > 0 else 100.0,
        deficit_inferred=deficit_inferred,
    )


def _insert_snap(
    db: Database,
    idx: int,
    *,
    play_duration_sec: int | None = None,
    cap_mw: float = 35000.0,
) -> int:
    sid, _ = db.insert_snapshot(
        filename=f"hygiene_{idx}.sav",
        save_hash=f"hygiene_hash_{idx}",
        save_timestamp=f"2026-07-01T12:{idx:02d}:00+00:00",
        build_version=588266,
        play_duration_sec=(40000 + idx * 300) if play_duration_sec is None else play_duration_sec,
        total_power_capacity_mw=cap_mw,
        total_power_consumption_mw=24000.0,
        factory_count=2,
    )
    return sid


# ---------------------------------------------------------------------------
# 1. Legacy Coal GENERATOR_STARVED Grouping & Legacy/Plan Scoping
# ---------------------------------------------------------------------------


def test_generator_starved_grouping_legacy_and_plan_scoping() -> None:
    fac_legacy_coal = _make_factory(
        "fac-power-plant-legacy",
        "Power Plant #3",
        is_legacy=True,
        in_plan=False,
        machine_count=8,
    )
    fac_offplan_coal = _make_factory(
        "fac-power-plant-offplan",
        "Power Plant",
        is_legacy=False,
        in_plan=False,
        machine_count=8,
    )
    fac_plan_fuel = _make_factory(
        "fac-rubber-plastic",
        "Rubber & Plastic",
        is_legacy=False,
        in_plan=True,
        linked_plan_id="plan-rp",
        machine_count=40,
    )
    fake_facs = _FakeFactories(
        all_factories=[fac_legacy_coal, fac_offplan_coal, fac_plan_fuel],
        machine_to_factory={
            "coal_1": "fac-power-plant-legacy",
            "coal_2": "fac-power-plant-legacy",
            "coal_off_1": "fac-power-plant-offplan",
            "fuel_1": "fac-rubber-plastic",
            "fuel_2": "fac-rubber-plastic",
            "fuel_3": "fac-rubber-plastic",
        },
    )

    main_circuit = _make_circuit(28, capacity_mw=35000.0, consumption_mw=25000.0)
    power_res = PowerAnalysisResult(
        response=PowerGridResponse(
            snapshot_id=1,
            save_hash="test",
            total_capacity_mw=35000.0,
            total_production_mw=25000.0,
            total_consumption_mw=25000.0,
            total_max_consumption_mw=25000.0,
            total_battery_stored_mwh=0.0,
            total_battery_capacity_mwh=0.0,
            circuits=[main_circuit],
        ),
        starved_generators=[
            {
                "actor_id": "coal_1",
                "building_class": "Build_GeneratorCoal_C",
                "building_name": "Coal-Powered Generator",
                "circuit_id": 28,
                "pos_m": (10.0, 20.0, 0.0),
                "reason": "no_fuel",
                "factory_id": "fac-power-plant-legacy",
                "factory_name": "Power Plant #3",
                "is_legacy": True,
                "in_plan": False,
            },
            {
                "actor_id": "coal_2",
                "building_class": "Build_GeneratorCoal_C",
                "building_name": "Coal-Powered Generator",
                "circuit_id": 28,
                "pos_m": (12.0, 20.0, 0.0),
                "reason": "no_fuel",
                "factory_id": "fac-power-plant-legacy",
                "factory_name": "Power Plant #3",
                "is_legacy": True,
                "in_plan": False,
            },
            {
                "actor_id": "coal_off_1",
                "building_class": "Build_GeneratorCoal_C",
                "building_name": "Coal-Powered Generator",
                "circuit_id": 28,
                "pos_m": (30.0, 40.0, 0.0),
                "reason": "no_fuel",
                "factory_id": "fac-power-plant-offplan",
                "factory_name": "Power Plant",
                "is_legacy": False,
                "in_plan": False,
            },
            {
                "actor_id": "fuel_1",
                "building_class": "Build_GeneratorFuel_C",
                "building_name": "Fuel-Powered Generator",
                "circuit_id": 28,
                "pos_m": (100.0, 200.0, 0.0),
                "reason": "no_fuel",
                "factory_id": None,  # Verify fallback resolution via factories_result
            },
            {
                "actor_id": "fuel_2",
                "building_class": "Build_GeneratorFuel_C",
                "building_name": "Fuel-Powered Generator",
                "circuit_id": 28,
                "pos_m": (104.0, 200.0, 0.0),
                "reason": "no_fuel",
                "factory_id": "fac-rubber-plastic",
                "factory_name": "Rubber & Plastic",
                "is_legacy": False,
                "in_plan": True,
            },
            {
                "actor_id": "fuel_3",
                "building_class": "Build_GeneratorFuel_C",
                "building_name": "Fuel-Powered Generator",
                "circuit_id": 28,
                "pos_m": (108.0, 200.0, 0.0),
                "reason": "zero_output",
                "factory_id": "fac-rubber-plastic",
                "factory_name": "Rubber & Plastic",
                "is_legacy": False,
                "in_plan": True,
            },
        ],
    )

    # Unfiltered: 6 starved generators collapse into 3 grouped site+class alerts
    all_alerts = analyze_alerts(
        snapshot_id=1,
        save_hash="test",
        hide_legacy=False,
        power_result=power_res,
        factories_result=fake_facs,
    )
    gen_all = [a for a in all_alerts.alerts if a.code == "GENERATOR_STARVED"]
    assert len(gen_all) == 3

    by_fid = {a.related_factory_id: a for a in gen_all}
    legacy_alert = by_fid["fac-power-plant-legacy"]
    assert legacy_alert.is_legacy is True
    assert legacy_alert.fingerprint == "power:generator_starved:fac-power-plant-legacy:Build_GeneratorCoal_C"
    assert "Power Plant #3: 2 Coal-Powered Generator(s)" in legacy_alert.title

    rp_alert = by_fid["fac-rubber-plastic"]
    assert rp_alert.is_legacy is False
    assert rp_alert.fingerprint == "power:generator_starved:fac-rubber-plastic:Build_GeneratorFuel_C"
    assert "Rubber & Plastic: 3 Fuel-Powered Generator(s)" in rp_alert.title

    # hide_legacy=True drops Power Plant #3
    hidden_alerts = analyze_alerts(
        snapshot_id=1,
        save_hash="test",
        hide_legacy=True,
        power_result=power_res,
        factories_result=fake_facs,
    )
    gen_hidden = [a for a in hidden_alerts.alerts if a.code == "GENERATOR_STARVED"]
    assert {a.related_factory_id for a in gen_hidden} == {
        "fac-power-plant-offplan",
        "fac-rubber-plastic",
    }

    # plan_only=True drops BOTH legacy Power Plant #3 AND off-plan Power Plant even though both share Circuit #28!
    scope = PlanScope(
        factory_ids={"fac-rubber-plastic"},
        circuit_ids={28},
        actor_ids={"fuel_1", "fuel_2", "fuel_3"},
    )
    plan_alerts = analyze_alerts(
        snapshot_id=1,
        save_hash="test",
        hide_legacy=False,
        plan_only=True,
        plan_scope=scope,
        power_result=power_res,
        factories_result=fake_facs,
    )
    gen_plan = [a for a in plan_alerts.alerts if a.code == "GENERATOR_STARVED"]
    assert len(gen_plan) == 1
    assert gen_plan[0].related_factory_id == "fac-rubber-plastic"


def test_plan_only_filters_non_plan_and_obsolete_trains() -> None:
    st_plan = StationDetail(
        station_id="st-plan",
        actor_id="st-plan",
        identifier_path="st-plan",
        name="Plan Export",
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        heading_deg=0.0,
        parent_factory_id="fac-plan",
    )
    st_other = StationDetail(
        station_id="st-other",
        actor_id="st-other",
        identifier_path="st-other",
        name="Other Station",
        pos_m=Vec3M(x=50.0, y=0.0, z=0.0),
        heading_deg=0.0,
        parent_factory_id="fac-other",
    )
    tr_obsolete = TrainDetail(
        train_id="tr-obsolete",
        actor_id="tr-obsolete",
        name="Obsolete",
        consist="L-W",
        loco_count=1,
        wagon_count=1,
        stop_count=1,
        est_loop_min=4.0,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        stops=[
            TimetableStopDetail(
                stop_index=0,
                station_id="st-plan",
                station_identifier_path="st-plan",
                station_name="Plan Export",
                docking_rule_set=DockingRuleSetSchema(),
            )
        ],
        diagnostics=[
            TrainDiagnostic(
                code="MISSING_NONE_FILTER",
                severity="warning",
                message="Unload filter empty",
                stop_index=0,
                station_id="st-plan",
            )
        ],
    )
    tr_offplan = TrainDetail(
        train_id="tr-offplan",
        actor_id="tr-offplan",
        name="Starter Shuttle",
        consist="L-W",
        loco_count=1,
        wagon_count=1,
        stop_count=1,
        est_loop_min=3.0,
        pos_m=Vec3M(x=50.0, y=0.0, z=0.0),
        stops=[
            TimetableStopDetail(
                stop_index=0,
                station_id="st-other",
                station_identifier_path="st-other",
                station_name="Other Station",
                docking_rule_set=DockingRuleSetSchema(),
            )
        ],
        diagnostics=[
            TrainDiagnostic(
                code="NOOP_STOP",
                severity="warning",
                message="Both load and unload set to None",
                stop_index=0,
                station_id="st-other",
            ),
            TrainDiagnostic(
                code="BACKTRACKING_LOOP",
                severity="info",
                message="Route can be shortened by 1.2 km (20%)",
            ),
        ],
    )
    tr_active_plan = TrainDetail(
        train_id="tr-plan",
        actor_id="tr-plan",
        name="Aluminum Express",
        consist="L-W-W",
        loco_count=1,
        wagon_count=2,
        stop_count=1,
        est_loop_min=5.0,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        stops=[
            TimetableStopDetail(
                stop_index=0,
                station_id="st-plan",
                station_identifier_path="st-plan",
                station_name="Plan Export",
                docking_rule_set=DockingRuleSetSchema(),
            )
        ],
        diagnostics=[
            TrainDiagnostic(
                code="MISSING_NONE_FILTER",
                severity="warning",
                message="Unload filter empty",
                stop_index=0,
                station_id="st-plan",
            )
        ],
    )

    fake_facs = _FakeFactories(
        all_factories=[
            _make_factory("fac-plan", "Aluminum Factory", in_plan=True, linked_plan_id="p-alum"),
            _make_factory("fac-other", "Starter Hub", in_plan=False),
        ]
    )
    fake_trains = _FakeTrains(
        trains=[tr_obsolete, tr_offplan, tr_active_plan],
        stations=[st_plan, st_other],
    )

    po_alerts = analyze_alerts(
        snapshot_id=1,
        save_hash="test",
        hide_legacy=False,
        plan_only=True,
        factories_result=fake_facs,
        trains_result=fake_trains,
    )
    train_ids = {a.related_train_id for a in po_alerts.alerts if a.category == "train"}
    assert train_ids == {"tr-plan"}


# ---------------------------------------------------------------------------
# 2. Biomass Burner Suppression & Tiny Stray Circuit Demotion
# ---------------------------------------------------------------------------


def test_biomass_suppression_and_tiny_circuit_demotion() -> None:
    c_main = _make_circuit(28, capacity_mw=35000.0, consumption_mw=29000.0)
    c_stray = _make_circuit(3, capacity_mw=0.0, consumption_mw=0.5, deficit_inferred=True)
    c_real_deficit = _make_circuit(9, capacity_mw=0.0, consumption_mw=120.0, deficit_inferred=True)

    power_big = PowerAnalysisResult(
        response=PowerGridResponse(
            snapshot_id=1,
            save_hash="big",
            total_capacity_mw=35000.0,
            total_production_mw=29000.0,
            total_consumption_mw=29120.5,
            total_max_consumption_mw=29120.5,
            total_battery_stored_mwh=0.0,
            total_battery_capacity_mwh=0.0,
            circuits=[c_main, c_stray, c_real_deficit],
        ),
        starved_generators=[
            {
                "actor_id": "bio_1",
                "building_class": "Build_GeneratorBiomass_Automated_C",
                "building_name": "Biomass Burner",
                "circuit_id": 28,
                "pos_m": (0.0, 0.0, 0.0),
                "reason": "no_fuel",
            },
            {
                "actor_id": "bio_hub",
                "building_class": "Build_GeneratorIntegratedBiomass_C",
                "building_name": "HUB Biomass Burner",
                "circuit_id": 28,
                "pos_m": (1.0, 0.0, 0.0),
                "reason": "no_fuel",
            },
        ],
    )

    alerts_res = analyze_alerts(snapshot_id=1, save_hash="big", power_result=power_big)
    # Biomass burners suppressed on >= 1000 MW grid
    assert not any(a.code == "GENERATOR_STARVED" for a in alerts_res.alerts)

    c3_alert = next(
        a for a in alerts_res.alerts if a.code == "POWER_DEFICIT_INFERRED" and a.related_circuit_id == 3
    )
    assert c3_alert.severity == "info"
    assert c3_alert.title == "Minor isolated Circuit #3 (0.5 MW)"

    c9_alert = next(
        a for a in alerts_res.alerts if a.code == "POWER_DEFICIT_INFERRED" and a.related_circuit_id == 9
    )
    assert c9_alert.severity == "critical"

    triage = build_triage(alerts_res)
    top_fps = {inc.alert.fingerprint for inc in triage.top_fixes}
    adv_fps = {inc.alert.fingerprint for inc in triage.advisory}
    assert c3_alert.fingerprint in adv_fps
    assert c3_alert.fingerprint not in top_fps
    assert c9_alert.fingerprint in top_fps

    # On an early-game < 1000 MW grid, Biomass Burner alerts ARE still emitted
    c_early = _make_circuit(1, capacity_mw=120.0, consumption_mw=60.0)
    power_small = PowerAnalysisResult(
        response=PowerGridResponse(
            snapshot_id=1,
            save_hash="small",
            total_capacity_mw=120.0,
            total_production_mw=60.0,
            total_consumption_mw=60.0,
            total_max_consumption_mw=60.0,
            total_battery_stored_mwh=0.0,
            total_battery_capacity_mwh=0.0,
            circuits=[c_early],
        ),
        starved_generators=[
            {
                "actor_id": "bio_early",
                "building_class": "Build_GeneratorBiomass_Automated_C",
                "building_name": "Biomass Burner",
                "circuit_id": 1,
                "pos_m": (0.0, 0.0, 0.0),
                "reason": "no_fuel",
            }
        ],
    )
    early_alerts = analyze_alerts(snapshot_id=1, save_hash="small", power_result=power_small)
    assert any(a.code == "GENERATOR_STARVED" for a in early_alerts.alerts)


# ---------------------------------------------------------------------------
# 3. Tiny Off-Plan Manual-Feed Personal Processors Demotion
# ---------------------------------------------------------------------------


def test_manual_personal_processors_demoted_to_info_advisory() -> None:
    dna_fac = _make_factory(
        "fac-alien-dna",
        "Alien DNA Capsule",
        is_legacy=False,
        in_plan=False,
        machine_count=1,
        active_machines=0,
        avg_efficiency=0.0,
        health_status="critical",
        outputs=[
            ItemRate(
                item_class="Desc_AlienDNACapsule_C",
                display_name="Alien DNA Capsule",
                rate_per_min=0.0,
                max_rate_per_min=10.0,
            )
        ],
        machines=[
            _make_machine(
                "dna_m1",
                health_status="starving",
                efficiency_5m=0.0,
                is_producing=False,
                recipe_class="Recipe_AlienDNACapsule_C",
                recipe_name="Alien DNA Capsule",
            )
        ],
    )
    shard_fac = _make_factory(
        "fac-power-shard",
        "Power Shard",
        is_legacy=False,
        in_plan=False,
        machine_count=3,
        active_machines=0,
        avg_efficiency=0.0,
        health_status="critical",
        outputs=[
            ItemRate(
                item_class="Desc_CrystalShard_C",
                display_name="Power Shard",
                rate_per_min=0.0,
                max_rate_per_min=15.0,
            )
        ],
        machines=[],  # Triggers FACTORY_CRITICAL path (starving_count == 0)
    )
    # Large automated Explosive Rebar factory (> 3 machines) must NOT be demoted
    big_rebar = _make_factory(
        "fac-explosive-rebar",
        "Explosive Rebar",
        is_legacy=False,
        in_plan=False,
        machine_count=12,
        active_machines=2,
        avg_efficiency=15.0,
        health_status="critical",
        outputs=[
            ItemRate(
                item_class="Desc_Rebar_Explosive_C",
                display_name="Explosive Rebar",
                rate_per_min=5.0,
                max_rate_per_min=30.0,
            )
        ],
        machines=[
            _make_machine(f"reb_{i}", health_status="starving", efficiency_5m=15.0)
            for i in range(8)
        ],
    )
    fake_facs = _FakeFactories(all_factories=[dna_fac, shard_fac, big_rebar])

    alerts_res = analyze_alerts(snapshot_id=1, save_hash="pers", factories_result=fake_facs)
    by_fid = {a.related_factory_id: a for a in alerts_res.alerts}

    assert by_fid["fac-alien-dna"].code == "FACTORY_STARVING"
    assert by_fid["fac-alien-dna"].severity == "info"
    assert by_fid["fac-power-shard"].code == "FACTORY_CRITICAL"
    assert by_fid["fac-power-shard"].severity == "info"
    assert by_fid["fac-explosive-rebar"].severity == "critical"

    triage = build_triage(alerts_res, factories_res=fake_facs)
    adv_fids = {inc.alert.related_factory_id for inc in triage.advisory}
    top_fids = {inc.alert.related_factory_id for inc in triage.top_fixes}
    assert "fac-alien-dna" in adv_fids
    assert "fac-power-shard" in adv_fids
    assert "fac-alien-dna" not in top_fids
    assert "fac-power-shard" not in top_fids
    assert "fac-explosive-rebar" in top_fids


# ---------------------------------------------------------------------------
# 4. Near-100% Hysteresis Floor (>= 97.5%)
# ---------------------------------------------------------------------------


def test_near_100_hysteresis_floor() -> None:
    # 159 machines: 157 healthy at 100%, 2 starving at 28.5% -> avg_eff = 99.1%
    machines_99 = [
        _make_machine(f"m_{i}", health_status="healthy", efficiency_5m=100.0)
        for i in range(157)
    ] + [
        _make_machine("m_s1", health_status="starving", efficiency_5m=28.5),
        _make_machine("m_s2", health_status="starving", efficiency_5m=28.5),
    ]
    health, _flags, avg_eff, _active = _rollup_factory_health(machines_99)
    assert avg_eff >= 99.0
    assert health == "healthy"

    # With an unpowered machine, hysteresis MUST NOT mark the factory healthy
    machines_unp = [
        _make_machine(f"u_{i}", health_status="healthy", efficiency_5m=100.0)
        for i in range(99)
    ] + [_make_machine("u_bad", health_status="unpowered", efficiency_5m=0.0, is_producing=False)]
    health_unp, flags_unp, avg_unp, _ = _rollup_factory_health(machines_unp)
    assert avg_unp >= 97.5
    assert health_unp != "healthy"
    assert "unpowered_inferred" in flags_unp

    # Alert engine suppresses FACTORY_STARVING at 99.1% efficiency, emits at 94.0%
    fac_99 = _make_factory(
        "fac-rp-99",
        "Rubber & Plastic",
        machine_count=159,
        active_machines=157,
        avg_efficiency=99.1,
        health_status="healthy",
        machines=machines_99,
    )
    fac_94 = _make_factory(
        "fac-rp-94",
        "Rubber & Plastic Low",
        machine_count=10,
        active_machines=9,
        avg_efficiency=94.0,
        health_status="warning",
        machines=[
            _make_machine(f"l_{i}", health_status="healthy", efficiency_5m=100.0)
            for i in range(9)
        ]
        + [_make_machine("l_s1", health_status="starving", efficiency_5m=40.0)],
    )
    alerts_res = analyze_alerts(
        snapshot_id=1,
        save_hash="hyst",
        factories_result=_FakeFactories(all_factories=[fac_99, fac_94]),
    )
    starv_fids = {a.related_factory_id for a in alerts_res.alerts if a.code == "FACTORY_STARVING"}
    assert "fac-rp-99" not in starv_fids
    assert "fac-rp-94" in starv_fids


# ---------------------------------------------------------------------------
# 5. Flapper Suppression, 2-Save Sustained Recovery & Topology-Edit Promotion
# ---------------------------------------------------------------------------


def test_flapper_suppression_sustained_recovery_and_topo_edit(tmp_path: Path) -> None:
    db = Database(tmp_path / "flappers.db")
    snaps = [_insert_snap(db, i) for i in range(1, 7)]  # 6 snapshots with +300s play time each

    flap_fp = "factory:factory_starving:flapper"
    sustained_fp = "factory:factory_starving:sustained"
    single_clean_fp = "factory:factory_starving:oneclean"
    topo_fix_fp = "factory:fluid_manifold_sloshing:topofix"

    flap_pattern = [1, 0, 1, 0, 1, 0]
    sustained_pattern = [1, 1, 1, 1, 0, 0]  # 2 consecutive clean saves
    single_clean_pattern = [1, 1, 1, 1, 1, 0]  # Only 1 clean save, no topo edit
    topo_fix_pattern = [1, 1, 1, 1, 1, 0]  # 1 clean save WITH topology_hash change

    for idx, sid in enumerate(snaps):
        rows = []
        if flap_pattern[idx]:
            rows.append(
                {
                    "fingerprint": flap_fp,
                    "code": "FACTORY_STARVING",
                    "category": "factory",
                    "severity": "warning",
                    "title": "Flapper Mill: starving",
                    "entity_type": "factory",
                    "entity_id": "fac-flap",
                    "related_factory_id": "fac-flap",
                    "metrics": {},
                }
            )
        if sustained_pattern[idx]:
            rows.append(
                {
                    "fingerprint": sustained_fp,
                    "code": "FACTORY_STARVING",
                    "category": "factory",
                    "severity": "warning",
                    "title": "Sustained Mill: starving",
                    "entity_type": "factory",
                    "entity_id": "fac-sustained",
                    "related_factory_id": "fac-sustained",
                    "metrics": {},
                }
            )
        if single_clean_pattern[idx]:
            rows.append(
                {
                    "fingerprint": single_clean_fp,
                    "code": "FACTORY_STARVING",
                    "category": "factory",
                    "severity": "warning",
                    "title": "Single Clean Mill: starving",
                    "entity_type": "factory",
                    "entity_id": "fac-oneclean",
                    "related_factory_id": "fac-oneclean",
                    "metrics": {},
                }
            )
        if topo_fix_pattern[idx]:
            rows.append(
                {
                    "fingerprint": topo_fix_fp,
                    "code": "FLUID_MANIFOLD_SLOSHING",
                    "category": "factory",
                    "severity": "critical",
                    "title": "Oil Plant: sloshing",
                    "entity_type": "factory",
                    "entity_id": "fac-topofix",
                    "related_factory_id": "fac-topofix",
                    "metrics": {"min_hop_eff": 30.0},
                }
            )
        db.save_snapshot_alerts(sid, rows)

        db.save_factory_metrics(
            sid,
            [
                {
                    "factory_key": "fac-flap",
                    "name": "Flapper Mill",
                    "machine_count": 10,
                    "active_machines": 10 if not flap_pattern[idx] else 8,
                    "avg_efficiency": 99.0 if not flap_pattern[idx] else 92.0,
                    "health_status": "healthy" if not flap_pattern[idx] else "warning",
                    "power_mw": 100.0,
                },
                {
                    "factory_key": "fac-sustained",
                    "name": "Sustained Mill",
                    "machine_count": 10,
                    "active_machines": 10 if not sustained_pattern[idx] else 7,
                    "avg_efficiency": 99.0 if not sustained_pattern[idx] else 70.0,
                    "health_status": "healthy" if not sustained_pattern[idx] else "warning",
                    "power_mw": 100.0,
                },
                {
                    "factory_key": "fac-oneclean",
                    "name": "Single Clean Mill",
                    "machine_count": 10,
                    "active_machines": 10 if not single_clean_pattern[idx] else 7,
                    "avg_efficiency": 99.0 if not single_clean_pattern[idx] else 70.0,
                    "health_status": "healthy" if not single_clean_pattern[idx] else "warning",
                    "power_mw": 100.0,
                },
                {
                    "factory_key": "fac-topofix",
                    "name": "Oil Plant",
                    "machine_count": 20,
                    "active_machines": 20 if not topo_fix_pattern[idx] else 14,
                    "avg_efficiency": 99.0 if not topo_fix_pattern[idx] else 65.0,
                    "health_status": "healthy" if not topo_fix_pattern[idx] else "degraded",
                    "power_mw": 400.0,
                },
            ],
        )
        db.save_snapshot_factory_topology(
            sid,
            [
                {
                    "factory_key": "fac-topofix",
                    "factory_name": "Oil Plant",
                    "topology_hash": "hash_after_loop" if idx == 5 else "hash_before_loop",
                    "machine_count": 20,
                    "pipe_count": 52 if idx == 5 else 50,
                    "generator_count": 0,
                    "circuit_ids": [28],
                },
                {
                    "factory_key": "fac-oneclean",
                    "factory_name": "Single Clean Mill",
                    "topology_hash": "unchanged_hash",
                    "machine_count": 10,
                    "pipe_count": 0,
                    "generator_count": 0,
                    "circuit_ids": [28],
                },
            ],
        )

    fixes = compute_recent_fixes(db, window_snapshots=10, limit=25)
    resolved_fps = {r.fingerprint for r in fixes.resolved_fixes}
    assert flap_fp not in resolved_fps
    assert single_clean_fp not in resolved_fps
    assert sustained_fp in resolved_fps
    assert topo_fix_fp in resolved_fps

    # Annotate stability on the flapping alert -> oscillating with 3/6 active snapshots
    flap_alert = AlertItem(
        fingerprint=flap_fp,
        severity="warning",
        category="factory",
        code="FACTORY_STARVING",
        title="Flapper Mill: starving",
        detail="Starving",
        entity_type="factory",
        entity_id="fac-flap",
        related_factory_id="fac-flap",
    )
    annotated = annotate_alert_stability(db, [flap_alert], window_snapshots=10)
    assert len(annotated) == 1
    assert annotated[0].stability_state == "oscillating"
    assert annotated[0].active_snapshots_count == 3
    assert annotated[0].window_snapshots_count == 6
    assert annotated[0].efficiency_range_min == 92.0
    assert annotated[0].efficiency_range_max == 99.0

    # Paused server check: 2 consecutive saves with identical play_duration_sec must NOT promote
    paused_db = Database(tmp_path / "paused.db")
    p1 = _insert_snap(paused_db, 1, play_duration_sec=50000)
    p2 = _insert_snap(paused_db, 2, play_duration_sec=50300)
    p3 = _insert_snap(paused_db, 3, play_duration_sec=50300)  # Paused: dt == 0!
    paused_db.save_snapshot_alerts(
        p1,
        [
            {
                "fingerprint": "factory:factory_starving:paused",
                "code": "FACTORY_STARVING",
                "category": "factory",
                "severity": "warning",
                "title": "Paused Mill: starving",
                "entity_type": "factory",
                "entity_id": "fac-paused",
                "related_factory_id": "fac-paused",
                "metrics": {},
            }
        ],
    )
    paused_db.save_snapshot_alerts(p2, [])
    paused_db.save_snapshot_alerts(p3, [])
    paused_fixes = compute_recent_fixes(paused_db, window_snapshots=10)
    assert paused_fixes.resolved_fixes == []


# ---------------------------------------------------------------------------
# 6. Batch Wave & Stability Labels on Alerts, Triage Markdown & Factory History
# ---------------------------------------------------------------------------


def test_batch_wave_and_stability_classification(tmp_path: Path) -> None:
    db = Database(tmp_path / "waves.db")
    snaps = [_insert_snap(db, i) for i in range(1, 5)]

    fmf_effs = [96.8, 50.1, 5.3, 95.8]
    rec_effs = [40.0, 68.0, 86.0, 98.0]
    deg_effs = [98.0, 82.0, 60.0, 40.0]
    osc_effs = [92.0, 99.0, 93.0, 99.0]
    std_effs = [99.0, 99.2, 99.1, 99.0]

    fmf_fp = "factory:factory_critical:fmf"
    for idx, sid in enumerate(snaps):
        db.save_factory_metrics(
            sid,
            [
                {
                    "factory_key": "fac-fmf",
                    "name": "Fused Modular Frame",
                    "machine_count": 20,
                    "active_machines": 19 if fmf_effs[idx] > 80 else 2,
                    "avg_efficiency": fmf_effs[idx],
                    "health_status": "healthy" if fmf_effs[idx] > 90 else "critical",
                    "power_mw": 400.0,
                },
                {
                    "factory_key": "fac-rec",
                    "name": "Recovering Plant",
                    "machine_count": 10,
                    "active_machines": 9,
                    "avg_efficiency": rec_effs[idx],
                    "health_status": "healthy" if rec_effs[idx] > 85 else "degraded",
                    "power_mw": 100.0,
                },
                {
                    "factory_key": "fac-deg",
                    "name": "Degrading Plant",
                    "machine_count": 10,
                    "active_machines": 5,
                    "avg_efficiency": deg_effs[idx],
                    "health_status": "healthy" if deg_effs[idx] > 90 else "degraded",
                    "power_mw": 100.0,
                },
                {
                    "factory_key": "fac-osc",
                    "name": "Oscillating Plant",
                    "machine_count": 10,
                    "active_machines": 10,
                    "avg_efficiency": osc_effs[idx],
                    "health_status": "healthy" if osc_effs[idx] > 95 else "warning",
                    "power_mw": 100.0,
                },
                {
                    "factory_key": "fac-std",
                    "name": "Steady Plant",
                    "machine_count": 10,
                    "active_machines": 10,
                    "avg_efficiency": std_effs[idx],
                    "health_status": "healthy",
                    "power_mw": 100.0,
                },
            ],
        )
        db.save_snapshot_alerts(
            sid,
            [
                {
                    "fingerprint": fmf_fp,
                    "code": "FACTORY_CRITICAL",
                    "category": "factory",
                    "severity": "critical",
                    "title": "Fused Modular Frame: factory health critical",
                    "entity_type": "factory",
                    "entity_id": "fac-fmf",
                    "related_factory_id": "fac-fmf",
                    "metrics": {},
                }
            ]
            if fmf_effs[idx] < 60.0
            else [],
        )

    # Alert stability annotation
    fmf_alert = AlertItem(
        fingerprint=fmf_fp,
        severity="critical",
        category="factory",
        code="FACTORY_CRITICAL",
        title="Fused Modular Frame: factory health critical",
        detail="Low efficiency",
        entity_type="factory",
        entity_id="fac-fmf",
        related_factory_id="fac-fmf",
    )
    ann_list = annotate_alert_stability(db, [fmf_alert], window_snapshots=10)
    ann = ann_list[0]
    assert ann.stability_state == "batch_wave"
    assert ann.efficiency_range_min == 5.3
    assert ann.efficiency_range_max == 96.8
    assert ann.active_snapshots_count == 2
    assert ann.window_snapshots_count == 4

    # Triage markdown surfaces [Batch Wave ...] and [Oscillating ...] cleanly without em-dashes
    osc_alert = AlertItem(
        fingerprint="factory:factory_starving:osc",
        severity="warning",
        category="factory",
        code="FACTORY_STARVING",
        title="Oscillating Plant: starving",
        detail="Flapping",
        entity_type="factory",
        entity_id="fac-osc",
        related_factory_id="fac-osc",
        stability_state="oscillating",
        active_snapshots_count=6,
        window_snapshots_count=10,
    )
    triage = build_triage(
        AlertListResponse(
            snapshot_id=4,
            save_hash="waves",
            hide_legacy=True,
            include_muted=False,
            critical_count=1,
            warning_count=1,
            info_count=0,
            alerts=[ann, osc_alert],
        )
    )
    md = render_triage_markdown(triage)
    assert "[Batch Wave 5-97%]" in md
    assert "[Oscillating 6/10]" in md
    assert "\u2014" not in md

    # Factory history stability labels and min/max ranges
    h_fmf = compute_factory_history(db, "fac-fmf", limit=24)
    assert h_fmf.stability_label == "batch_wave"
    assert h_fmf.efficiency_min == 5.3
    assert h_fmf.efficiency_max == 96.8

    h_rec = compute_factory_history(db, "fac-rec", limit=24)
    assert h_rec.stability_label == "recovering"
    assert h_rec.efficiency_min == 40.0
    assert h_rec.efficiency_max == 98.0

    h_deg = compute_factory_history(db, "fac-deg", limit=24)
    assert h_deg.stability_label == "degrading"

    h_osc = compute_factory_history(db, "fac-osc", limit=24)
    assert h_osc.stability_label == "oscillating"

    h_std = compute_factory_history(db, "fac-std", limit=24)
    assert h_std.stability_label == "steady"


# ---------------------------------------------------------------------------
# 7. Real latest.sav Signal Hygiene Integration Check
# ---------------------------------------------------------------------------


def test_real_latest_sav_alert_signal_hygiene(
    latest_sav_path: Path, tmp_path: Path
) -> None:
    if not latest_sav_path.is_file():
        pytest.skip("latest.sav not present")

    reset_settings_cache()
    settings = Settings(
        save_dir=None,
        data_dir=tmp_path / "real_hygiene",
        bind_host="127.0.0.1",
        bind_port=8000,
        mapper_api_key=None,
    )
    rt = AppRuntime(settings=settings)
    rt.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(rt)
    client = TestClient(app)
    try:
        # 1. analyze_power with factories_result populates parent factory metadata on starved_generators
        world = rt.world
        assert world is not None
        facs = rt.get_factories(hide_legacy=False)
        pwr_with_facs = analyze_power(
            world,
            rt.catalog,
            snapshot_id=rt.active_snapshot_id or 1,
            save_hash=rt.active_save_hash,
            factories_result=facs,
            buildings=rt._get_buildings(),
        )
        assert len(pwr_with_facs.starved_generators) > 0
        assert all("factory_id" in g and "is_legacy" in g and "in_plan" in g for g in pwr_with_facs.starved_generators)
        assert any(g["factory_id"] is not None for g in pwr_with_facs.starved_generators)

        # 2. /api/alerts?hide_legacy=true: Biomass suppressed, Circuit #3 info, grouped GENERATOR_STARVED
        r_alerts = client.get("/api/alerts", params={"hide_legacy": True})
        assert r_alerts.status_code == 200, r_alerts.text
        alerts_resp = AlertListResponse.model_validate(r_alerts.json())
        assert "\u2014" not in r_alerts.text

        gen_alerts = [a for a in alerts_resp.alerts if a.code == "GENERATOR_STARVED"]
        assert not any("Biomass" in a.title for a in gen_alerts)
        assert len(gen_alerts) <= 6  # Collapsed from 25+ individual generators to per-site groups
        assert all(a.fingerprint.startswith("power:generator_starved:") for a in gen_alerts)

        c3 = next(
            a
            for a in alerts_resp.alerts
            if a.code == "POWER_DEFICIT_INFERRED" and a.related_circuit_id == 3
        )
        assert c3.severity == "info"
        assert "Minor isolated Circuit #3" in c3.title

        # 3. /api/triage: Circuit #3 sits in advisory, never action_required
        r_tri = client.get("/api/triage", params={"hide_legacy": True})
        assert r_tri.status_code == 200, r_tri.text
        triage = TriageResponse.model_validate(r_tri.json())
        assert "\u2014" not in r_tri.text
        assert not any(
            inc.alert.code == "POWER_DEFICIT_INFERRED" and inc.alert.related_circuit_id == 3
            for inc in triage.top_fixes
        )
        assert any(
            inc.alert.code == "POWER_DEFICIT_INFERRED" and inc.alert.related_circuit_id == 3
            for inc in triage.advisory
        )

        # 4. /api/factories/{id}/history returns new additive fields cleanly
        sample_fid = facs.all_factories[0].factory_id
        r_hist = client.get(f"/api/factories/{sample_fid}/history")
        assert r_hist.status_code == 200, r_hist.text
        hist = FactoryHistoryResponse.model_validate(r_hist.json())
        assert hist.stability_label == "steady"
        assert hist.efficiency_min is not None
        assert hist.efficiency_max is not None
    finally:
        client.close()
        reset_runtime()
        reset_settings_cache()
