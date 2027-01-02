"""Tests for Wave 2 observability engines, AppRuntime, and world/observability API routes.

Operates exclusively on local read-only copies (data/test-saves/older.sav and
latest.sav) with temporary SQLite databases under tmp_path. Never touches
/mnt/unraid/satisfactory/, /mnt/c/, or any live Dedicated Server.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.analysis.alerts import analyze_alerts, make_alert_fingerprint
from app.analysis.balance import analyze_balance, build_macro_graph, get_item_locations
from app.analysis.diff import compute_history_diff, get_history_trends
from app.analysis.plan_compare import compare_plan
from app.analysis.power import analyze_power, compute_building_expected_power_mw
from app.analysis.resources import analyze_resources
from app.config import Settings, reset_settings_cache
from app.infra.catalog import GameCatalog
from app.infra.db import Database
from app.infra.plan_loader import parse_and_validate_plan
from app.infra.server_api import DedicatedServerClient
from app.main import create_app
from app.parser.domain_extract import FactoryBuildingData, InventoryItemData
from app.parser.save_model import SaveWorld
from app.runtime import AppRuntime, set_runtime
from app.schemas import (
    FactorySummary,
    ItemRate,
    PlatformBayDetail,
    StationDetail,
    TimetableStopDetail,
    DockingRuleSetSchema,
    TrainDetail,
    Vec3M,
)


@pytest.fixture(scope="module")
def catalog() -> GameCatalog:
    return GameCatalog.load()


@pytest.fixture(scope="module")
def latest_world(latest_sav_path: Path, tmp_path_factory: pytest.TempPathFactory) -> SaveWorld:
    cache_dir = tmp_path_factory.mktemp("sav_cache")
    return SaveWorld.from_file(latest_sav_path, cache_dir=cache_dir)


# ---------------------------------------------------------------------------
# 1. Power Grid Analysis
# ---------------------------------------------------------------------------


def test_power_analysis_real_save(latest_world: SaveWorld, catalog: GameCatalog) -> None:
    res = analyze_power(latest_world, catalog, snapshot_id=1, save_hash=latest_world.md5_hex)
    resp = res.response

    # Zero unsaved fuse_triggered fields anywhere in serialized output
    dumped = resp.model_dump_json()
    assert "fuse_triggered" not in dumped

    assert len(resp.circuits) == 10
    main = resp.circuits[0]
    assert main.circuit_id == 28
    assert main.capacity_mw > 30000.0
    assert main.consumption_mw > 20000.0
    assert main.headroom_mw > 0.0
    assert main.deficit_inferred is False
    assert main.inferred is True
    assert len(main.generators) >= 2
    assert len(main.fuel_supplies) >= 1
    assert len(main.top_consumers) >= 1

    # Circuit 3 in latest.sav has consumption > 0 and capacity == 0 -> deficit_inferred=True
    c3 = next(c for c in resp.circuits if c.circuit_id == 3)
    assert c3.deficit_inferred is True
    assert c3.inferred is True

    # Circuit 45 has an inactive/starved generator
    assert len(res.starved_generators) >= 1
    assert any(g["circuit_id"] == 45 for g in res.starved_generators)


def test_power_variable_and_somersloop_formula(catalog: GameCatalog) -> None:
    # Particle Accelerator running Nuclear Pasta (variable power) with 100% clock and 2x boost
    hadron_recipe = next(
        k for k, v in catalog.recipes.items() if float(v.get("avg_variable_power_mw", 0.0)) > 0
    )
    rec = catalog.recipes[hadron_recipe]
    b_cls = rec["produced_in"][0]
    b_data = FactoryBuildingData(
        actor_id="test_var_1",
        class_path=f"/Game/{b_cls}.{b_cls}",
        short_class=b_cls,
        category="production",
        pos_cm=(0.0, 0.0, 0.0),
        quat=(0.0, 0.0, 0.0, 1.0),
        recipe_class=f"/Game/{hadron_recipe}.{hadron_recipe}",
        current_potential=1.5,
        current_production_boost=2.0,
        is_producing=True,
        is_production_paused=False,
        last_prod_produce_dur=1.0,
        last_prod_dur=1.0,
        current_prod_produce_dur=1.0,
        current_prod_dur=1.0,
        power_info=None,
        input_inventory=[],
        output_inventory=[],
        potential_inventory=[],
        extractable_resource=None,
        current_fuel_class=None,
        current_fuel_amount=0.0,
        has_fuel_cached=False,
        fluid_box_m3=None,
        sort_rules=[],
        components=[],
    )
    mw = compute_building_expected_power_mw(b_data, catalog)
    base_avg = float(rec["variable_power_constant"]) + float(rec["variable_power_factor"]) / 2.0
    expected = base_avg * (1.5**1.321929) * (2.0**2.0)
    assert abs(mw - expected) < 0.5


# ---------------------------------------------------------------------------
# 2. Global Item Balance Sheet & Macro Logistics Graph
# ---------------------------------------------------------------------------


def test_balance_and_macro_graph_real_save(
    latest_world: SaveWorld, catalog: GameCatalog
) -> None:
    bal = analyze_balance(
        latest_world,
        catalog,
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=False,
    )
    assert len(bal.response.items) > 30

    # Fluid units must be m3/min and normalized from liters
    water_row = next((r for r in bal.response.items if r.item_class == "Desc_Water_C"), None)
    assert water_row is not None
    assert water_row.unit == "m3/min"
    assert water_row.max_prod > 0.0

    # Check per-item locations
    locs = get_item_locations(bal, "Desc_Water_C", catalog, snapshot_id=1)
    assert locs.item_class == "Desc_Water_C"
    assert len(locs.locations) > 0

    # Verify Hide Legacy excludes machines owned by legacy factories
    @dataclass
    class _FakeFactories:
        machine_to_factory: dict[str, str]
        summaries: list[FactorySummary]
        station_to_factory: dict[str, str] = field(default_factory=dict)

    # Mark all water producers as belonging to a legacy factory
    water_producers = [l.entity_id for l in locs.locations if l.kind == "producer"]
    assert len(water_producers) > 0
    fake_facs = _FakeFactories(
        machine_to_factory={aid: "fac-legacy-water" for aid in water_producers},
        summaries=[
            FactorySummary(
                factory_id="fac-legacy-water",
                name="Legacy Water",
                is_legacy=True,
                centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
                machine_count=len(water_producers),
                active_machines=len(water_producers),
                avg_efficiency=100.0,
                health_status="healthy",
                power_mw=100.0,
            )
        ],
    )
    bal_hidden = analyze_balance(
        latest_world,
        catalog,
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=True,
        factories_result=fake_facs,
    )
    water_hidden = next(
        (r for r in bal_hidden.response.items if r.item_class == "Desc_Water_C"), None
    )
    assert water_hidden is None or water_hidden.max_prod < water_row.max_prod

    # Macro logistics graph from real train routes
    macro = build_macro_graph(
        latest_world,
        catalog,
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=False,
    )
    assert len(macro.nodes) > 0
    assert len(macro.edges) > 0
    assert all(e.transport_mode == "train" for e in macro.edges)


def test_item_tier_classifier_and_balance_tiers(
    latest_world: SaveWorld, catalog: GameCatalog
) -> None:
    expected_tiers = [
        # T5 Space Elevator / Endgame
        ("Assembly Director System", "project", "T5", 6),
        ("Desc_SpaceElevatorPart_7_C", "project", "T5", 6),
        ("Desc_SingularityCell_C", "project", "T5", 6),
        ("Desc_TimeCrystal_C", "project", "T5", 6),
        ("Desc_SAMFluctuator_C", "project", "T5", 6),
        # T4 Advanced Components
        ("Heavy Modular Frame", "advanced", "T4", 5),
        ("Computer", "advanced", "T4", 5),
        ("High-Speed Connector", "advanced", "T4", 5),
        ("Fused Modular Frame", "advanced", "T4", 5),
        ("Cooling System", "advanced", "T4", 5),
        ("Pressure Conversion Cube", "advanced", "T4", 5),
        ("Electromagnetic Control Rod", "advanced", "T4", 5),
        # T3 Mid-Tier Intermediates
        ("Modular Frame", "mid_tier", "T3", 4),
        ("Motor", "mid_tier", "T3", 4),
        ("Plastic", "mid_tier", "T3", 4),
        ("Rubber", "mid_tier", "T3", 4),
        ("Circuit Board", "mid_tier", "T3", 4),
        ("Aluminum Casing", "mid_tier", "T3", 4),
        ("Nitric Acid", "mid_tier", "T3", 4),
        # T2 Basic Parts & Ingots
        ("Iron Ingot", "basic", "T2", 3),
        ("Steel Pipe", "basic", "T2", 3),
        ("Wire", "basic", "T2", 3),
        ("Cable", "basic", "T2", 3),
        ("Concrete", "basic", "T2", 3),
        ("Silica", "basic", "T2", 3),
        # T1 Raw Resources & Fluids
        ("Iron Ore", "raw", "T1", 2),
        ("Water", "raw", "T1", 2),
        ("Crude Oil", "raw", "T1", 2),
        ("Coal", "raw", "T1", 2),
        # FUEL Fuels, Power & Byproducts
        ("Fuel", "fuel", "FUEL", 1),
        ("Heavy Oil Residue", "fuel", "FUEL", 1),
        ("Polymer Resin", "fuel", "FUEL", 1),
        ("Petroleum Coke", "fuel", "FUEL", 1),
        ("Uranium Fuel Rod", "fuel", "FUEL", 1),
        ("Ficsonium Fuel Rod", "fuel", "FUEL", 1),
    ]
    for item_key, exp_tier, exp_code, exp_rank in expected_tiers:
        info = catalog.classify_item_tier(item_key)
        assert info.tier == exp_tier, f"{item_key}: got {info.tier}, expected {exp_tier}"
        assert info.code == exp_code, f"{item_key}: got {info.code}, expected {exp_code}"
        assert info.rank == exp_rank, f"{item_key}: got {info.rank}, expected {exp_rank}"
        assert info.label

    # Verify all live balance sheet items in latest.sav have valid tiers across all 6 tiers
    bal = analyze_balance(
        latest_world,
        catalog,
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=False,
    )
    valid_tiers = {"project", "advanced", "mid_tier", "basic", "raw", "fuel"}
    valid_codes = {"T5", "T4", "T3", "T2", "T1", "FUEL"}
    seen_tiers: set[str] = set()
    for row in bal.response.items:
        assert row.tier in valid_tiers
        assert row.tier_code in valid_codes
        assert 1 <= row.tier_rank <= 6
        assert len(row.tier_label) > 0
        seen_tiers.add(row.tier)
    assert seen_tiers == valid_tiers


# ---------------------------------------------------------------------------
# 3. Resource Node & Extraction Audit
# ---------------------------------------------------------------------------


def test_resources_audit_real_save(latest_world: SaveWorld, catalog: GameCatalog) -> None:
    audit = analyze_resources(
        latest_world,
        catalog,
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        lookup={},
    )
    # Golden counts: 459 nodes + 31 geysers + 17 fracking cores + 118 satellites = 625
    assert audit.total_nodes == 625
    assert audit.tapped_nodes > 50
    assert audit.unmapped_purity_count == 625

    untapped = [n for n in audit.nodes if not n.is_tapped and n.node_kind == "node"]
    assert len(untapped) > 300
    assert all(n.resource_name == "Untapped (purity unmapped)" for n in untapped)
    assert all(n.purity == "unmapped" for n in untapped)

    # Mk.1/Mk.2 miners in latest.sav must be highlighted as upgrade opportunities
    mk1_mk2 = [
        n for n in audit.nodes if n.miner_class in ("Build_MinerMk1_C", "Build_MinerMk2_C")
    ]
    assert len(mk1_mk2) > 0
    assert all(n.underutilized is True for n in mk1_mk2)

    # Test custom lookup enriches purity and max_possible_rate_per_min
    sample_node = untapped[0]
    custom_lookup = {
        sample_node.actor_id: {"resource_class": "Desc_OreIron_C", "purity": "pure"}
    }
    audit_mapped = analyze_resources(
        latest_world,
        catalog,
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        lookup=custom_lookup,
    )
    mapped_item = next(n for n in audit_mapped.nodes if n.actor_id == sample_node.actor_id)
    assert mapped_item.resource_class == "Desc_OreIron_C"
    assert mapped_item.resource_name == "Iron Ore"
    assert mapped_item.purity == "pure"
    assert mapped_item.max_possible_rate_per_min == 1200.0
    assert audit_mapped.unmapped_purity_count == 624


# ---------------------------------------------------------------------------
# 4. Unified Alert Engine (Fingerprints, Mutes, Legacy Filter)
# ---------------------------------------------------------------------------


def test_alerts_engine_mutes_and_legacy(
    latest_world: SaveWorld, catalog: GameCatalog, tmp_path: Path
) -> None:
    db = Database(tmp_path / "alerts.db")
    power_res = analyze_power(latest_world, catalog, snapshot_id=1, save_hash=latest_world.md5_hex)

    @dataclass
    class _FakeFactoriesForAlerts:
        summaries: list[FactorySummary]
        factories: list[FactorySummary]

    fac_active = FactorySummary(
        factory_id="fac-active-1",
        name="Active Smelter",
        is_legacy=False,
        centroid_m=Vec3M(x=10.0, y=20.0, z=0.0),
        machine_count=4,
        active_machines=1,
        avg_efficiency=25.0,
        health_status="critical",
        inferred_flags=[],
        power_mw=40.0,
    )
    fac_legacy = FactorySummary(
        factory_id="fac-legacy-1",
        name="Old Starter Base",
        is_legacy=True,
        centroid_m=Vec3M(x=0.0, y=0.0, z=0.0),
        machine_count=4,
        active_machines=0,
        avg_efficiency=0.0,
        health_status="unpowered",
        inferred_flags=["unpowered"],
        power_mw=0.0,
    )
    fake_facs = _FakeFactoriesForAlerts(
        summaries=[fac_active, fac_legacy],
        factories=[fac_active, fac_legacy],
    )

    alerts_hidden = analyze_alerts(
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=True,
        include_muted=False,
        power_result=power_res,
        factories_result=fake_facs,
        db=db,
    )
    assert alerts_hidden.critical_count >= 1  # fac-active-1 (0.5 MW circuit 3 demoted to info)
    assert not any(a.entity_id == "fac-legacy-1" for a in alerts_hidden.alerts)
    assert any(
        a.code == "POWER_DEFICIT_INFERRED" and a.inferred and a.severity == "info"
        for a in alerts_hidden.alerts
    )

    # Deterministic fingerprint check
    alerts_repeat = analyze_alerts(
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=True,
        include_muted=False,
        power_result=power_res,
        factories_result=fake_facs,
        db=db,
    )
    assert [a.fingerprint for a in alerts_hidden.alerts] == [
        a.fingerprint for a in alerts_repeat.alerts
    ]

    # Legacy included when hide_legacy=False
    alerts_all = analyze_alerts(
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=False,
        include_muted=False,
        power_result=power_res,
        factories_result=fake_facs,
        db=db,
    )
    assert any(a.entity_id == "fac-legacy-1" and a.is_legacy for a in alerts_all.alerts)

    # Mute one alert in SQLite and verify filtering
    target_fp = make_alert_fingerprint("power", "POWER_DEFICIT_INFERRED", "circuit:3")
    db.set_alert_mute(target_fp, muted=True, reason="Intentional isolated hyper tube")

    alerts_after_mute = analyze_alerts(
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=True,
        include_muted=False,
        power_result=power_res,
        factories_result=fake_facs,
        db=db,
    )
    assert not any(a.fingerprint == target_fp for a in alerts_after_mute.alerts)

    alerts_inc_muted = analyze_alerts(
        snapshot_id=1,
        save_hash=latest_world.md5_hex,
        hide_legacy=True,
        include_muted=True,
        power_result=power_res,
        factories_result=fake_facs,
        db=db,
    )
    muted_entry = next(a for a in alerts_inc_muted.alerts if a.fingerprint == target_fp)
    assert muted_entry.muted is True
    assert muted_entry.mute_reason == "Intentional isolated hyper tube"


def test_alerts_actionable_enrichment_real_save(
    latest_sav_path: Path, tmp_path: Path
) -> None:
    """Every alert on latest.sav populates data-backed diagnosis and recommended_actions."""
    settings = Settings(data_dir=tmp_path / "actionable_alerts_data")
    rt = AppRuntime(settings=settings)
    rt.ingest_save(latest_sav_path, filename="latest.sav")

    res = rt.get_alerts(hide_legacy=False, include_muted=True)
    assert len(res.alerts) > 20

    categories_seen = {a.category for a in res.alerts}
    assert {"power", "factory", "train", "rail"}.issubset(categories_seen)

    for alert in res.alerts:
        assert alert.diagnosis is not None and len(alert.diagnosis.strip()) > 15, (
            f"Missing diagnosis on {alert.category}/{alert.code}: {alert.title}"
        )
        assert len(alert.recommended_actions) >= 1, (
            f"Missing recommended_actions on {alert.category}/{alert.code}: {alert.title}"
        )
        assert "\u2014" not in alert.diagnosis
        assert all("\u2014" not in step for step in alert.recommended_actions)

    # Power deficit alert populates related_circuit_id and MW numbers
    power_deficit = next(a for a in res.alerts if a.code == "POWER_DEFICIT_INFERRED")
    assert power_deficit.related_circuit_id == 3
    assert "MW" in (power_deficit.diagnosis or "")

    # Starving and back-pressured factory alerts populate highlight_item_class + related_factory_id
    starving_alerts = [a for a in res.alerts if a.code == "FACTORY_STARVING"]
    assert len(starving_alerts) >= 1
    assert all(a.related_factory_id == a.entity_id for a in starving_alerts)
    assert any(a.highlight_item_class and a.highlight_item_name for a in starving_alerts)

    bp_alerts = [a for a in res.alerts if a.code == "FACTORY_BACK_PRESSURED"]
    assert len(bp_alerts) >= 1
    assert all(a.related_factory_id == a.entity_id for a in bp_alerts)
    assert any(a.highlight_item_class and a.highlight_item_name for a in bp_alerts)

    # Train flipped platform alert attaches safe 1-click PatchOpFlipPlatformMode
    flipped_alerts = [a for a in res.alerts if a.code == "FLIPPED_PLATFORM_MODE"]
    assert len(flipped_alerts) >= 1
    flipped = flipped_alerts[0]
    assert flipped.related_train_id == flipped.entity_id
    assert flipped.quick_fix_op is not None
    assert flipped.quick_fix_op.op == "flip_platform_mode"
    assert flipped.quick_fix_label is not None and "Flip" in flipped.quick_fix_label

    # Backtracking loop alerts quote exact km savings
    loop_alerts = [a for a in res.alerts if a.code == "BACKTRACKING_LOOP"]
    assert len(loop_alerts) >= 1
    assert all("km" in (a.diagnosis or "") for a in loop_alerts)

    # Rail signal audit gives concrete in-game placement instructions
    rail_alerts = [a for a in res.alerts if a.category == "rail"]
    assert len(rail_alerts) >= 1
    assert any("Path Signal" in " ".join(a.recommended_actions) for a in rail_alerts)

    # Safety check: fluid or docked platforms MUST NEVER attach quick_fix_op
    from app.schemas import TrainDiagnostic

    @dataclass
    class _FakeTrainsGuard:
        trains: list[TrainDetail]
        stations: list[StationDetail]

    st_unsafe = StationDetail(
        station_id="st-unsafe",
        actor_id="st-unsafe",
        identifier_path="st-unsafe",
        name="Unsafe Station",
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        heading_deg=0.0,
        platforms=[
            PlatformBayDetail(
                bay_index=1,
                actor_id="plat-fluid",
                class_name="Build_TrainDockingStationLiquid_C",
                platform_kind="fluid",
                is_load_mode=True,
                can_flip_safely=False,
                flip_block_reason="Fluid platform flip blocked.",
            ),
            PlatformBayDetail(
                bay_index=2,
                actor_id="plat-docked",
                class_name="Build_TrainDockingStation_C",
                platform_kind="freight",
                is_load_mode=False,
                has_docked_actor=True,
                can_flip_safely=False,
                flip_block_reason="Platform has a docked vehicle.",
            ),
        ],
    )
    tr_unsafe = TrainDetail(
        train_id="tr-guard",
        actor_id="tr-guard",
        name="Guard Train",
        consist="L-W-W",
        loco_count=1,
        wagon_count=2,
        self_driving_enabled=False,
        stop_count=2,
        est_loop_min=5.0,
        pos_m=Vec3M(x=0.0, y=0.0, z=0.0),
        diagnostics=[
            TrainDiagnostic(
                code="FLIPPED_PLATFORM_MODE",
                severity="critical",
                message="Fluid bay mismatch",
                stop_index=0,
                station_id="st-unsafe",
                platform_actor_id="plat-fluid",
                slot_index=1,
            ),
            TrainDiagnostic(
                code="FLIPPED_PLATFORM_MODE",
                severity="critical",
                message="Docked freight bay mismatch",
                stop_index=0,
                station_id="st-unsafe",
                platform_actor_id="plat-docked",
                slot_index=2,
            ),
            TrainDiagnostic(
                code="SELF_DRIVING_DISABLED",
                severity="warning",
                message="Self-driving off",
            ),
        ],
    )
    guard_res = analyze_alerts(
        snapshot_id=1,
        save_hash="guard",
        trains_result=_FakeTrainsGuard(trains=[tr_unsafe], stations=[st_unsafe]),
    )
    guard_flips = [a for a in guard_res.alerts if a.code == "FLIPPED_PLATFORM_MODE"]
    assert len(guard_flips) == 2
    assert all(a.quick_fix_op is None for a in guard_flips)

    sd_alert = next(a for a in guard_res.alerts if a.code == "SELF_DRIVING_DISABLED")
    assert sd_alert.quick_fix_op is not None
    assert sd_alert.quick_fix_op.op == "set_self_driving"
    assert sd_alert.quick_fix_op.enabled is True


# ---------------------------------------------------------------------------
# 5. Snapshot Trends & Save-to-Save Diff (real older.sav -> latest.sav)
# ---------------------------------------------------------------------------


def test_history_trends_and_diff_real_saves(
    older_sav_path: Path, latest_sav_path: Path, tmp_path: Path
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    rt = AppRuntime(settings=settings)

    older_id = rt.ingest_save(older_sav_path, filename="older.sav")
    latest_id = rt.ingest_save(latest_sav_path, filename="latest.sav")
    assert older_id != latest_id
    assert rt.active_snapshot_id == latest_id

    trends = get_history_trends(rt.db)
    assert len(trends.points) == 2
    assert trends.points[0].snapshot_id == older_id
    assert trends.points[1].snapshot_id == latest_id
    assert trends.points[1].play_duration_sec >= trends.points[0].play_duration_sec
    assert trends.points[1].total_power_capacity_mw > 0.0

    diff = compute_history_diff(
        rt.db,
        rt.catalog,
        older_id,
        latest_id,
        active_snapshot_id=rt.active_snapshot_id,
    )
    assert diff.from_snapshot.id == older_id
    assert diff.to_snapshot.id == latest_id
    assert diff.to_snapshot.is_active is True
    assert len(diff.item_deltas) > 0

    # Switching active snapshot back to older_id works cleanly
    assert rt.select_snapshot(older_id) is True
    assert rt.active_snapshot_id == older_id
    assert rt.world is not None
    assert rt.world.md5_hex == diff.from_snapshot.save_hash


# ---------------------------------------------------------------------------
# 6. Phase 4 Plan Comparison (unconfigured + valid factory-plan.v1.json)
# ---------------------------------------------------------------------------


def _sample_plan_dict() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "game_build": 588266,
        "plan_name": "Phase 4 Modular Microfactories",
        "phase": 4,
        "tolerance_pct": 5.0,
        "generated_at": "2026-12-31T00:00:00Z",
        "global_targets": [
            {
                "item": "Heavy Modular Frame",
                "target_net_per_min": 20.0,
                "purpose": "space_elevator",
                "priority": "high",
            },
            {
                "item": "Assembly Director System",
                "target_net_per_min": 4.0,
                "purpose": "space_elevator",
                "priority": "high",
            },
        ],
        "stations": [
            {
                "station_id": "st-hmf-export",
                "name_hint": "HMF Export",
                "is_merged": False,
                "bays": [
                    {
                        "bay_index": 1,
                        "direction": "load",
                        "item": "Heavy Modular Frame",
                        "owner_train": "HMF Main",
                    }
                ],
            }
        ],
        "factories": [
            {
                "plan_id": "mf-hmf-manual",
                "name": "HMF Main",
                "category": "intermediate",
                "priority": "high",
                "status": "planned",
                "match_hints": {
                    "station_names": ["HMF Export"],
                    "primary_output_item": "Heavy Modular Frame",
                    "approx_coords_m": {"x": -1200, "y": 850},
                    "radius_m": 250,
                },
                "outputs": [
                    {
                        "item": "Heavy Modular Frame",
                        "target_per_min": 20.0,
                        "is_primary": True,
                    }
                ],
                "target_power_mw": 450.0,
            },
            {
                "plan_id": "mf-steel-coords",
                "name": "Steel Coords Match",
                "category": "intermediate",
                "priority": "medium",
                "status": "planned",
                "match_hints": {
                    "primary_output_item": "Steel Pipe",
                    "approx_coords_m": {"x": 500, "y": -300},
                    "radius_m": 200,
                },
                "outputs": [
                    {"item": "Steel Pipe", "target_per_min": 180.0, "is_primary": True}
                ],
            },
            {
                "plan_id": "mf-missing-ads",
                "name": "ADS Final Assembly",
                "category": "endgame",
                "priority": "high",
                "status": "planned",
                "outputs": [
                    {
                        "item": "Assembly Director System",
                        "target_per_min": 4.0,
                        "is_primary": True,
                    }
                ],
            },
        ],
        "train_routes": [
            {
                "route_id": "tr-hmf-dist",
                "name": "HMF Main",
                "train_name_hint": "HMF Main",
                "locked": False,
                "fleet_count": 1,
                "consist": "L-W-L",
                "expected_loop_min": 8.0,
                "cars": [
                    {
                        "slot_index": 1,
                        "item": "Heavy Modular Frame",
                        "target_throughput_per_min": 20.0,
                    }
                ],
                "stops": [
                    {
                        "station_id": "st-hmf-export",
                        "station_name_hint": "HMF Export",
                        "load": ["Heavy Modular Frame"],
                        "unload": [],
                    }
                ],
            }
        ],
    }


def test_plan_compare_unconfigured_and_configured(catalog: GameCatalog) -> None:
    empty = compare_plan(None, catalog, snapshot_id=1, save_hash="abc")
    assert empty.plan_loaded is False
    assert empty.summary.get("configured") == 0

    resolved = parse_and_validate_plan(_sample_plan_dict(), catalog=catalog)

    @dataclass
    class _FakeBalanceRow:
        item_class: str
        net_live: float

    @dataclass
    class _FakeBalance:
        items: list[_FakeBalanceRow]

    @dataclass
    class _FakeFactories:
        summaries: list[FactorySummary]

    @dataclass
    class _FakeTrains:
        stations: list[StationDetail]
        trains: list[TrainDetail]

    fake_bal = _FakeBalance(items=[_FakeBalanceRow("Desc_ModularFrameHeavy_C", 20.0)])
    fake_facs = _FakeFactories(
        summaries=[
            FactorySummary(
                factory_id="live-hmf",
                name="Live HMF",
                centroid_m=Vec3M(x=-1200.0, y=850.0, z=0.0),
                machine_count=6,
                active_machines=6,
                avg_efficiency=100.0,
                health_status="healthy",
                power_mw=440.0,
                outputs=[
                    ItemRate(
                        item_class="Desc_ModularFrameHeavy_C",
                        display_name="Heavy Modular Frame",
                        rate_per_min=20.0,
                    )
                ],
                serving_stations=["HMF Export"],
            ),
            FactorySummary(
                factory_id="live-steel",
                name="Steel Plant",
                centroid_m=Vec3M(x=540.0, y=-290.0, z=0.0),
                machine_count=10,
                active_machines=10,
                avg_efficiency=80.0,
                health_status="degraded",
                power_mw=120.0,
                outputs=[
                    ItemRate(
                        item_class="Desc_SteelPipe_C",
                        display_name="Steel Pipe",
                        rate_per_min=140.0,
                    )
                ],
            ),
        ]
    )
    fake_trains = _FakeTrains(
        stations=[
            StationDetail(
                station_id="st-live-1",
                actor_id="st-live-1",
                identifier_path="st-live-1",
                name="HMF Export (<-HMF)",
                pos_m=Vec3M(x=-1200.0, y=850.0, z=0.0),
                heading_deg=0.0,
                platforms=[
                    PlatformBayDetail(
                        bay_index=1,
                        actor_id="plat-1",
                        class_name="Build_TrainDockingStation_C",
                        platform_kind="freight",
                        is_load_mode=False,  # Deliberate mismatch vs plan "load"
                    )
                ],
            )
        ],
        trains=[
            TrainDetail(
                train_id="tr-live-1",
                actor_id="tr-live-1",
                name="HMF Main",
                consist="L-W-L",
                loco_count=2,
                wagon_count=1,
                est_loop_min=7.5,
                pos_m=Vec3M(x=-1200.0, y=850.0, z=0.0),
                stops=[
                    TimetableStopDetail(
                        stop_index=0,
                        station_id="st-live-1",
                        station_identifier_path="st-live-1",
                        station_name="HMF Export (<-HMF)",
                        docking_rule_set=DockingRuleSetSchema(),
                    )
                ],
            )
        ],
    )

    overrides = {"live-hmf": {"linked_plan_id": "mf-hmf-manual"}}
    res = compare_plan(
        resolved,
        catalog,
        snapshot_id=2,
        save_hash="xyz",
        factories_result=fake_facs,
        trains_result=fake_trains,
        balance_result=fake_bal,
        overrides=overrides,
    )
    assert res.plan_loaded is True
    assert res.summary["targets_met"] == 1
    assert res.summary["factories_matched"] == 2
    assert res.summary["build_pct"] == 67

    by_pid = {f.plan_id: f for f in res.factories}
    assert by_pid["mf-hmf-manual"].match_confidence == "manual"
    assert by_pid["mf-hmf-manual"].status == "on_target"
    assert by_pid["mf-steel-coords"].match_confidence == "coords"
    assert by_pid["mf-steel-coords"].status == "under_producing"
    assert by_pid["mf-missing-ads"].status == "missing"

    # Station bay mode mismatch detected
    assert res.stations[0].status == "mismatch"
    assert any("UNLOAD" in m for m in res.stations[0].bay_mismatches)

    # Train matched cleanly
    assert res.trains[0].status == "matched"
    assert res.trains[0].fleet_count_actual == 1


# ---------------------------------------------------------------------------
# 7. FastAPI World & Observability Endpoints + Auth + Server Upload Safety Gates
# ---------------------------------------------------------------------------


def test_api_routes_auth_and_upload_safety_gates(
    latest_sav_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MAPPER_API_KEY", "test-secret-key")
    reset_settings_cache()

    settings = Settings(
        data_dir=tmp_path / "api_data",
        mapper_api_key="test-secret-key",
    )
    rt = AppRuntime(settings=settings)
    snap_id = rt.ingest_save(latest_sav_path, filename="latest.sav")
    set_runtime(rt)

    try:
        app = create_app()
        client = TestClient(app)

        # Read endpoints work without API key
        assert client.get("/api/health").json()["active_snapshot_id"] == snap_id
        assert len(client.get("/api/snapshots").json()["snapshots"]) == 1
        assert len(client.get("/api/world/map?hide_legacy=false").json()["stations"]) == 78
        assert len(client.get("/api/world/map").json()["stations"]) == 76
        assert len(client.get("/api/power").json()["circuits"]) == 10
        assert "fuse_triggered" not in client.get("/api/power").text
        assert len(client.get("/api/balance").json()["items"]) > 30
        assert client.get("/api/resources").json()["total_nodes"] == 625
        assert client.get("/api/alerts").status_code == 200
        assert client.get("/api/plan/compare").json()["plan_loaded"] is False
        assert client.get("/api/events?once=true").status_code == 200

        # Mutating route rejected without API key
        resp_unauth = client.put("/api/settings", json={"poll_interval_sec": 30})
        assert resp_unauth.status_code == 401

        headers = {"X-API-Key": "test-secret-key"}
        resp_auth = client.put(
            "/api/settings", json={"poll_interval_sec": 30}, headers=headers
        )
        assert resp_auth.status_code == 200
        assert resp_auth.json()["poll_interval_sec"] == 30

        # Upload a valid plan file
        plan_bytes = json.dumps(_sample_plan_dict()).encode("utf-8")
        resp_plan = client.post(
            "/api/settings/plan-file",
            files={"file": ("factory-plan.v1.json", plan_bytes, "application/json")},
            headers=headers,
        )
        assert resp_plan.status_code == 200
        assert client.get("/api/plan/compare").json()["plan_loaded"] is True

        # Server upload safety gate tests (mocked transport, NEVER live server)
        exports_dir = rt.settings.exports_dir
        exports_dir.mkdir(parents=True, exist_ok=True)
        export_file = exports_dir / "exported_test.sav"
        export_file.write_bytes(b"FAKE_PATCHED_SAV_PAYLOAD")
        export_id = rt.db.record_export(
            source_snapshot_id=snap_id,
            source_save="latest.sav",
            output_save_name="Grassy_Patched_v1",
            output_path=str(export_file),
            backup_path=str(export_file),
            verified=True,
            local_client_tested=False,
        )
        unverified_export_id = rt.db.record_export(
            source_snapshot_id=snap_id,
            source_save="latest.sav",
            output_save_name="Grassy_Unverified_v1",
            output_path=str(export_file),
            backup_path=str(export_file),
            verified=False,
            local_client_tested=False,
        )
        escaped_file = tmp_path / "outside_exports.sav"
        escaped_file.write_bytes(b"OUTSIDE_DIR")
        escaped_export_id = rt.db.record_export(
            source_snapshot_id=snap_id,
            source_save="latest.sav",
            output_save_name="Escaped_Save",
            output_path=str(escaped_file),
            backup_path=str(escaped_file),
            verified=True,
            local_client_tested=False,
        )

        uploaded_envelopes: list[dict[str, Any]] = []

        def _mock_handler(request: httpx.Request) -> httpx.Response:
            ctype = request.headers.get("content-type", "")
            if "multipart/form-data" in ctype:
                body_text = request.content.decode("utf-8", errors="replace")
                assert '"LoadSaveGame": false' in body_text
                uploaded_envelopes.append({"raw": body_text})
                return httpx.Response(200, json={"status": "ok"})
            payload = json.loads(request.content.decode("utf-8"))
            if payload.get("function") == "EnumerateSessions":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "sessions": [
                                {
                                    "sessionName": "Grassy Boi",
                                    "saveHeaders": [{"saveName": "Existing_Save"}],
                                }
                            ]
                        }
                    },
                )
            return httpx.Response(200, json={"data": {}})

        rt.server_api = DedicatedServerClient(
            base_url="https://mock.local:7777",
            api_token="mock-token",
            transport=httpx.MockTransport(_mock_handler),
        )

        # Gate 1: Blocked when confirm_server_write is False
        r_no_confirm = client.post(
            "/api/server/upload",
            json={
                "export_id": export_id,
                "target_save_name": "Brand_New_Save",
                "confirm_local_client_tested": False,
                "confirm_server_write": False,
            },
            headers=headers,
        )
        assert r_no_confirm.status_code == 200
        assert r_no_confirm.json()["status"] == "blocked"
        assert "confirm_server_write" in r_no_confirm.json()["message"]

        # Gate 2: Blocked when export is unverified (verified=False)
        r_unverified = client.post(
            "/api/server/upload",
            json={
                "export_id": unverified_export_id,
                "target_save_name": "Brand_New_Save",
                "confirm_local_client_tested": False,
                "confirm_server_write": True,
            },
            headers=headers,
        )
        assert r_unverified.status_code == 200
        assert r_unverified.json()["status"] == "blocked"
        assert "verification" in r_unverified.json()["message"].lower()

        # Gate 3: Blocked on EnumerateSessions save-name collision
        r_collision = client.post(
            "/api/server/upload",
            json={
                "export_id": export_id,
                "target_save_name": "Existing_Save",
                "confirm_local_client_tested": False,
                "confirm_server_write": True,
            },
            headers=headers,
        )
        assert r_collision.status_code == 200
        assert r_collision.json()["status"] == "blocked"
        assert "already exists" in r_collision.json()["message"]

        # Gate 4: 4-layer verified export uploads directly without local_client_tested
        r_ok = client.post(
            "/api/server/upload",
            json={
                "export_id": export_id,
                "target_save_name": "Brand_New_Save_2026",
                "confirm_local_client_tested": False,
                "confirm_server_write": True,
            },
            headers=headers,
        )
        assert r_ok.status_code == 200
        data_ok = r_ok.json()
        assert data_ok["status"] == "uploaded"
        assert data_ok["load_save_game"] is False
        assert data_ok["uploaded_as"] == "Brand_New_Save_2026"
        assert len(uploaded_envelopes) == 1

        # Download endpoint: valid export inside exports_dir returns bytes; outside path blocked
        r_dl = client.get(f"/api/patch/exports/{export_id}/download")
        assert r_dl.status_code == 200
        assert r_dl.content == b"FAKE_PATCHED_SAV_PAYLOAD"
        assert "Grassy_Patched_v1.sav" in r_dl.headers.get("content-disposition", "")

        r_dl_escaped = client.get(f"/api/patch/exports/{escaped_export_id}/download")
        assert r_dl_escaped.status_code == 403

        r_dl_missing = client.get("/api/patch/exports/999999/download")
        assert r_dl_missing.status_code == 404
    finally:
        set_runtime(None)
        monkeypatch.delenv("MAPPER_API_KEY", raising=False)
        reset_settings_cache()
