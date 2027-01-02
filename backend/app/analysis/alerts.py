"""Unified Alert Engine with deterministic fingerprints, Legacy filtering, and SQLite mutes.

Aggregates findings across:
- Power grid deficits (inferred=True, NO fuse_triggered) and starved/disconnected generators
- Factory health (unpowered [inferred], starving, back-pressured, degraded/critical)
- Train diagnostics (flipped platform mode, noop stops, car/bay mismatch, derailed, stalled [inferred], etc.)
- Rail signal diagnostics (missing path/block signals, unpaired two-way, unreachable stops)

Every alert includes data-backed root-cause `diagnosis`, concrete step-by-step
`recommended_actions`, and optional cross-view navigation / 1-click surgical
patch actions.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Any

from app.analysis.factories import (
    PlanScope,
    compute_plan_scope,
    find_causal_internal_machine_ids,
    find_harmless_internal_bp_machine_ids,
    find_terminal_machine_ids,
)
from app.analysis.fluid_diagnostics import (
    analyze_fluid_and_power_diagnostics,
    build_manifold_heat_strip,
)
from app.infra.catalog import get_catalog
from app.infra.db import Database
from app.parser.domain_extract import short_class_name
from app.schemas import (
    AlertItem,
    AlertListResponse,
    AlertSeverity,
    PatchOpFlipPlatformMode,
    PatchOpSetSelfDriving,
    PatchOperation,
    Vec3M,
)

SEVERITY_RANK: dict[AlertSeverity, int] = {
    "critical": 0,
    "warning": 1,
    "info": 2,
}

BELT_TIER_RATE_PER_MIN: dict[int, float] = {
    1: 60.0,
    2: 120.0,
    3: 270.0,
    4: 480.0,
    5: 780.0,
    6: 1200.0,
}

PIPE_TIER_RATE_M3_MIN: dict[int, float] = {
    1: 300.0,
    2: 600.0,
}

# Match effective cruise speed in analysis/trains.py (~26.0 m/s)
_EFFECTIVE_CRUISE_SPEED_M_S = 26.0

_LOOP_SAVINGS_RE = re.compile(r"shortened by ([0-9]+(?:\.[0-9]+)?)\s*km\s*\(([0-9]+(?:\.[0-9]+)?)%\)")

# Signal hygiene thresholds
_BIOMASS_GENERATOR_CLASSES: frozenset[str] = frozenset(
    {
        "Build_GeneratorBiomass_C",
        "Build_GeneratorBiomass_Automated_C",
        "Build_GeneratorIntegratedBiomass_C",
    }
)
_BIOMASS_SUPPRESSION_GRID_MW: float = 1000.0
_MINOR_ISOLATED_CIRCUIT_MAX_MW: float = 5.0
_NEAR_100_HYSTERESIS_EFF_PCT: float = 97.5

# Off-plan manual-feed personal processor classification (<= 3 machines)
_PERSONAL_BATCH_ITEM_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_AlienDNACapsule_C",
        "Desc_AlienProtein_C",
        "Desc_CrystalShard_C",
        "Desc_GenericBiomass_C",
        "Desc_Biofuel_C",
        "Desc_LiquidBiofuel_C",
        "Desc_PackagedBiofuel_C",
        "Desc_SpikedRebar_C",
        "Desc_Rebar_Explosive_C",
        "Desc_Rebar_Spreadshot_C",
        "Desc_Rebar_Stunshot_C",
        "Desc_Parachute_C",
        "Desc_Filter_C",
        "Desc_HazmatFilter_C",
        "Desc_GasMask_C",
        "Desc_Medkit_C",
    }
)
_PERSONAL_BATCH_CLASS_PREFIXES: tuple[str, ...] = (
    "Desc_Nobelisk",
    "Desc_Cartridge",
    "Desc_Rebar_",
    "Desc_AlienProtein",
    "Desc_AlienDNA",
    "Desc_CrystalShard",
)
_PERSONAL_BATCH_RECIPE_TOKENS: tuple[str, ...] = (
    "aliendnacapsule",
    "alienprotein",
    "powercrystalshard",
    "crystalshard",
    "biomass",
    "biofuel",
    "spikedrebar",
    "rebar_",
    "nobelisk",
    "cartridge",
    "parachute",
    "hazmatfilter",
    "gasfilter",
    "filter",
)
_PERSONAL_BATCH_NAME_TOKENS: tuple[str, ...] = (
    "alien dna capsule",
    "alien protein",
    "power shard",
    "solid biofuel",
    "liquid biofuel",
    "biomass",
    "iron rebar",
    "explosive rebar",
    "shatter rebar",
    "stun rebar",
    "nobelisk",
    "rifle ammo",
    "homing rifle ammo",
    "turbo rifle ammo",
    "parachute",
    "gas filter",
    "iodine-infused filter",
)

_TRAIN_HYGIENE_CODES: frozenset[str] = frozenset(
    {
        "MISSING_NONE_FILTER",
        "NOOP_STOP",
        "BACKTRACKING_LOOP",
    }
)


def _is_personal_batch_item(item_class: str | None, display_name: str | None = None) -> bool:
    cls = str(item_class or "")
    if cls in _PERSONAL_BATCH_ITEM_CLASSES:
        return True
    if any(cls.startswith(pref) for pref in _PERSONAL_BATCH_CLASS_PREFIXES):
        return True
    disp_l = str(display_name or "").lower()
    if disp_l and any(tok in disp_l for tok in _PERSONAL_BATCH_NAME_TOKENS):
        return True
    return False


def _is_personal_batch_recipe(recipe_class: str | None, recipe_name: str | None = None) -> bool:
    rc_l = str(recipe_class or "").lower()
    rn_l = str(recipe_name or "").lower()
    if rc_l and any(tok in rc_l for tok in _PERSONAL_BATCH_RECIPE_TOKENS):
        return True
    if rn_l and any(tok in rn_l for tok in _PERSONAL_BATCH_NAME_TOKENS):
        return True
    return False


def _is_manual_personal_processor(fac: Any) -> bool:
    """Return True for tiny off-plan manual-feed personal builds (<= 3 machines)."""
    if bool(getattr(fac, "in_plan", False)) or bool(getattr(fac, "linked_plan_id", None)):
        return False
    mcount = int(getattr(fac, "machine_count", 0) or 0)
    if mcount <= 0 or mcount > 3:
        return False

    outputs = list(getattr(fac, "outputs", None) or [])
    if outputs:
        return all(
            _is_personal_batch_item(
                getattr(o, "item_class", None), getattr(o, "display_name", None)
            )
            for o in outputs
        )

    machines = list(getattr(fac, "machines", None) or [])
    configured_recipes = [
        (getattr(m, "recipe_class", None), getattr(m, "recipe_name", None))
        for m in machines
        if getattr(m, "recipe_class", None) or getattr(m, "recipe_name", None)
    ]
    if configured_recipes:
        return all(_is_personal_batch_recipe(rc, rn) for rc, rn in configured_recipes)

    fname_l = str(getattr(fac, "name", "") or "").lower()
    return any(tok in fname_l for tok in _PERSONAL_BATCH_NAME_TOKENS)


def _train_is_legacy_name(train_name: str) -> bool:
    low = train_name.strip().lower()
    return "obsolete" in low or "legacy" in low


def make_alert_fingerprint(category: str, code: str, entity_id: str) -> str:
    """Build a stable deterministic fingerprint across saves for the same entity + issue."""
    digest = hashlib.sha256(f"{category}|{code}|{entity_id}".encode("utf-8")).hexdigest()[:12]
    return f"{category}:{code.lower()}:{digest}"


def _build_power_alerts(
    power_result: Any,
    factories_result: Any | None = None,
) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if power_result is None:
        return alerts

    response = getattr(power_result, "response", None)
    centroids: dict[int, tuple[float, float]] = getattr(power_result, "circuit_centroids", {}) or {}
    drain_etas: dict[int, float | None] = getattr(power_result, "battery_drain_eta_min", {}) or {}
    raw_starved_gens: list[dict[str, Any]] = list(
        getattr(power_result, "starved_generators", []) or []
    )

    circuits_list = list(getattr(response, "circuits", None) or []) if response is not None else []
    primary_grid_capacity_mw = max(
        (float(c.capacity_mw) for c in circuits_list),
        default=0.0,
    )

    # Resolve factory metadata fallback when power_result was computed before factories_result
    m2f: dict[str, str] = {}
    fac_meta: dict[str, tuple[str, bool, bool]] = {}
    if factories_result is not None:
        m2f = dict(getattr(factories_result, "machine_to_factory", None) or {})
        all_facs = (
            getattr(factories_result, "all_factories", None)
            or getattr(factories_result, "factories", None)
            or getattr(factories_result, "summaries", None)
            or []
        )
        for fac in all_facs:
            fid_val = getattr(fac, "factory_id", None)
            if fid_val:
                fac_meta[str(fid_val)] = (
                    str(getattr(fac, "name", fid_val)),
                    bool(getattr(fac, "is_legacy", False)),
                    bool(getattr(fac, "in_plan", False)),
                )

    # Suppress Biomass Burner GENERATOR_STARVED alerts on >= 1000 MW primary grids
    starved_gens: list[dict[str, Any]] = []
    for g in raw_starved_gens:
        b_cls = str(g.get("building_class", ""))
        reason = str(g.get("reason", "no_fuel"))
        if (
            reason != "disconnected"
            and primary_grid_capacity_mw >= _BIOMASS_SUPPRESSION_GRID_MW
            and b_cls in _BIOMASS_GENERATOR_CLASSES
        ):
            continue
        starved_gens.append(g)

    starved_by_circuit: Counter[int] = Counter()
    for g in starved_gens:
        gcid = g.get("circuit_id")
        if gcid is not None:
            starved_by_circuit[int(gcid)] += 1

    circuits_by_id: dict[int, Any] = {}
    if response is not None:
        for circuit in circuits_list:
            circuits_by_id[circuit.circuit_id] = circuit
            cx, cy = centroids.get(circuit.circuit_id, (0.0, 0.0))
            pos = Vec3M(x=cx, y=cy, z=0.0) if (cx != 0.0 or cy != 0.0) else None
            if circuit.deficit_inferred:
                eta = drain_etas.get(circuit.circuit_id)
                eta_note = f" Battery drain ETA: {eta:.1f} min." if eta is not None else ""
                deficit_mw = max(0.0, float(circuit.consumption_mw) - float(circuit.capacity_mw))
                inactive_from_summary = sum(
                    max(0, int(g.count) - int(g.active_count))
                    for g in (getattr(circuit, "generators", None) or [])
                )
                offline_gens = max(starved_by_circuit.get(circuit.circuit_id, 0), inactive_from_summary)
                top_consumers = list(getattr(circuit, "top_consumers", None) or [])
                top_consumer = top_consumers[0] if top_consumers else None

                if circuit.capacity_mw <= 0.0:
                    gen_clause = (
                        f" {offline_gens} generator(s) on this circuit are offline or starved."
                        if offline_gens > 0
                        else " Zero active generators are connected to this isolated circuit."
                    )
                    diagnosis = (
                        f"Circuit #{circuit.circuit_id} has {circuit.consumption_mw:.1f} MW of connected load "
                        f"against 0.0 MW of generation capacity (deficit {deficit_mw:.1f} MW).{gen_clause}{eta_note}"
                    )
                    actions = [
                        (
                            f"Connect Circuit #{circuit.circuit_id} to your main power grid via a Power Pole "
                            "or Power Tower, or inspect nearby lines for a disconnected pole or open Power Switch."
                        ),
                    ]
                    if offline_gens > 0:
                        actions.append(
                            f"Restore the {offline_gens} offline/starved generator(s) on Circuit #{circuit.circuit_id}: "
                            "check fuel belts, pipe junctions, and water/fuel pipe headlift."
                        )
                    actions.append(
                        f"If Circuit #{circuit.circuit_id} is intentionally isolated, add dedicated generators "
                        "or Power Storage batteries (or mute this alert)."
                    )
                else:
                    gen_clause = (
                        f" {offline_gens} generator(s) on this circuit are currently starved or offline."
                        if offline_gens > 0
                        else ""
                    )
                    load_clause = (
                        f" Largest draw is {top_consumer.label} ({top_consumer.consumption_mw:.1f} MW)."
                        if top_consumer is not None
                        else ""
                    )
                    diagnosis = (
                        f"Circuit #{circuit.circuit_id} consumption ({circuit.consumption_mw:.1f} MW) exceeds "
                        f"generation capacity ({circuit.capacity_mw:.1f} MW) by {deficit_mw:.1f} MW."
                        f"{gen_clause}{load_clause}{eta_note}"
                    )
                    actions = []
                    if offline_gens > 0:
                        actions.append(
                            f"Inspect the {offline_gens} starved/offline generator(s) on Circuit #{circuit.circuit_id}: "
                            "verify fuel belts, Pipeline Pump headlift, and water extractor flow."
                        )
                    actions.append(
                        f"Add at least {math.ceil(deficit_mw)} MW of net generation capacity or expand Power Storage "
                        f"batteries on Circuit #{circuit.circuit_id} to restore positive headroom."
                    )
                    actions.append(
                        "Check for disconnected power poles or tripped Power Switches that may have split "
                        "a generator bank off this circuit."
                    )
                    if top_consumer is not None:
                        actions.append(
                            f"Review peak consumption on {top_consumer.label} ({top_consumer.consumption_mw:.1f} MW) "
                            "and verify no overclocked Somersloop machines spiked demand unexpectedly."
                        )

                is_minor_isolated = (
                    float(circuit.consumption_mw) <= _MINOR_ISOLATED_CIRCUIT_MAX_MW
                    and float(circuit.capacity_mw) <= 0.0
                )
                deficit_sev: AlertSeverity = "info" if is_minor_isolated else "critical"
                deficit_title = (
                    f"Minor isolated Circuit #{circuit.circuit_id} ({circuit.consumption_mw:.1f} MW)"
                    if is_minor_isolated
                    else f"Power Circuit #{circuit.circuit_id} deficit inferred"
                )

                alerts.append(
                    AlertItem(
                        fingerprint=make_alert_fingerprint(
                            "power", "POWER_DEFICIT_INFERRED", f"circuit:{circuit.circuit_id}"
                        ),
                        severity=deficit_sev,
                        category="power",
                        code="POWER_DEFICIT_INFERRED",
                        title=deficit_title,
                        detail=(
                            f"Consumption {circuit.consumption_mw:.1f} MW exceeds capacity "
                            f"{circuit.capacity_mw:.1f} MW.{eta_note}"
                        ),
                        inferred=True,
                        is_legacy=False,
                        entity_type="power_circuit",
                        entity_id=str(circuit.circuit_id),
                        pos_m=pos,
                        deep_link=f"/power?circuit={circuit.circuit_id}",
                        diagnosis=diagnosis,
                        recommended_actions=actions,
                        related_circuit_id=circuit.circuit_id,
                    )
                )

            for fuel in circuit.fuel_supplies:
                if fuel.status == "deficit":
                    shortfall = max(0.0, float(fuel.demand_per_min) - float(fuel.supply_per_min))
                    buf_note = (
                        f" Current generator buffer holds {fuel.buffer_units:.1f} units "
                        f"(~{fuel.minutes_of_buffer:.1f} min of runtime)."
                        if fuel.minutes_of_buffer is not None
                        else ""
                    )
                    is_fluid = fuel.unit == "m3/min"
                    diagnosis = (
                        f"Generators on Circuit #{circuit.circuit_id} demand {fuel.demand_per_min:.1f} {fuel.unit} "
                        f"of {fuel.fuel_item_name}, but live upstream production supplies {fuel.supply_per_min:.1f} "
                        f"{fuel.unit} (shortfall of {shortfall:.1f} {fuel.unit}).{buf_note}"
                    )
                    actions = [
                        (
                            f"Expand {fuel.fuel_item_name} production by at least {shortfall:.1f} {fuel.unit} "
                            "(overclock extractors/refineries or add another fuel production stage)."
                        ),
                        (
                            "Inspect Mk.1/Mk.2 pipeline capacity limits (300 / 600 m3/min), fluid buffers, "
                            "and Pipeline Pump headlift feeding generators on this circuit."
                            if is_fluid
                            else (
                                f"Verify conveyor belt tier throughput caps and manifold distribution feeding "
                                f"{fuel.fuel_item_name} into generators on Circuit #{circuit.circuit_id}."
                            )
                        ),
                        (
                            f"Add Power Storage batteries on Circuit #{circuit.circuit_id} to cushion fuel "
                            "buffer dips while scaling upstream supply."
                        ),
                    ]
                    alerts.append(
                        AlertItem(
                            fingerprint=make_alert_fingerprint(
                                "power",
                                "FUEL_SUPPLY_DEFICIT",
                                f"circuit:{circuit.circuit_id}:{fuel.fuel_item_class}",
                            ),
                            severity="warning",
                            category="power",
                            code="FUEL_SUPPLY_DEFICIT",
                            title=f"Circuit #{circuit.circuit_id} {fuel.fuel_item_name} supply shortfall",
                            detail=(
                                f"Demand {fuel.demand_per_min:.1f} {fuel.unit} exceeds "
                                f"live supply {fuel.supply_per_min:.1f} {fuel.unit}."
                            ),
                            inferred=True,
                            is_legacy=False,
                            entity_type="power_circuit",
                            entity_id=str(circuit.circuit_id),
                            pos_m=pos,
                            deep_link=f"/power?circuit={circuit.circuit_id}",
                            diagnosis=diagnosis,
                            recommended_actions=actions,
                            highlight_item_class=fuel.fuel_item_class,
                            highlight_item_name=fuel.fuel_item_name,
                            related_circuit_id=circuit.circuit_id,
                        )
                    )

    # Group GENERATOR_STARVED by (factory_id or f"circuit:{circuit_id}", building_class)
    starved_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    disconnected_gens: list[dict[str, Any]] = []

    for gen in starved_gens:
        actor_id = str(gen.get("actor_id", ""))
        reason = str(gen.get("reason", "no_fuel"))
        b_cls = str(gen.get("building_class", ""))
        cid = gen.get("circuit_id")
        cid_int = int(cid) if cid is not None else None

        fid = gen.get("factory_id") or m2f.get(actor_id)
        if fid and str(fid) in fac_meta:
            fname, fac_legacy, fac_in_plan = fac_meta[str(fid)]
        else:
            fname = gen.get("factory_name")
            fac_legacy = bool(gen.get("is_legacy", False))
            fac_in_plan = bool(gen.get("in_plan", False))

        enriched = {
            **gen,
            "factory_id": str(fid) if fid else None,
            "factory_name": str(fname) if fname else None,
            "is_legacy": fac_legacy,
            "in_plan": fac_in_plan,
        }

        if reason == "disconnected":
            disconnected_gens.append(enriched)
        else:
            site_key = str(fid) if fid else f"circuit:{cid_int if cid_int is not None else 'none'}"
            starved_groups.setdefault((site_key, b_cls), []).append(enriched)

    for (site_key, b_cls), group in sorted(starved_groups.items()):
        count = len(group)
        b_name = str(group[0].get("building_name", "Generator"))
        fid = group[0].get("factory_id")
        fname = group[0].get("factory_name")
        fac_legacy = bool(group[0].get("is_legacy", False))
        cids = [int(g["circuit_id"]) for g in group if g.get("circuit_id") is not None]
        cid_int = Counter(cids).most_common(1)[0][0] if cids else None

        pts = [g.get("pos_m") for g in group if g.get("pos_m")]
        if pts:
            pos = Vec3M(
                x=round(sum(p[0] for p in pts) / len(pts), 2),
                y=round(sum(p[1] for p in pts) / len(pts), 2),
                z=round(sum(p[2] for p in pts) / len(pts), 2),
            )
        else:
            pos = None

        no_fuel_cnt = sum(1 for g in group if str(g.get("reason", "")) == "no_fuel")
        zero_out_cnt = count - no_fuel_cnt
        site_label = fname or (f"Circuit #{cid_int}" if cid_int is not None else "Power Site")
        title = f"{site_label}: {count} {b_name}(s) inactive or out of fuel"
        circ_label = f"Circuit #{cid_int}" if cid_int is not None else "unassigned circuit"
        detail = (
            f"{count} {b_name}(s) at {site_label} ({circ_label}) have zero dynamic production "
            f"or no cached fuel ({no_fuel_cnt} no fuel, {zero_out_cnt} zero output)."
        )

        circ = circuits_by_id.get(cid_int) if cid_int is not None else None
        circ_ctx = (
            f" Circuit #{cid_int} currently has {circ.headroom_mw:.1f} MW headroom "
            f"({circ.consumption_mw:.1f} MW load / {circ.capacity_mw:.1f} MW capacity)."
            if circ is not None
            else ""
        )
        needs_fluid = any(tok in b_cls for tok in ("Fuel", "Coal", "Nuclear"))
        diagnosis = (
            f"{count} {b_name}(s) at {site_label} on {circ_label} are starved or offline "
            f"({no_fuel_cnt} without cached fuel, {zero_out_cnt} reporting 0.0 MW output)."
            f"{circ_ctx}"
        )
        actions = [
            f"Inspect the fuel input lines at {site_label} for empty belts/pipes, missing splitters, or unprimed manifolds.",
        ]
        if needs_fluid:
            actions.append(
                "Check fluid pipe headlift (add or reposition Pipeline Pumps) and verify the feeding pipe "
                "is not exceeding Mk.1 (300 m3/min) or Mk.2 (600 m3/min) flow limits."
            )
        actions.append(
            "Verify the upstream fuel refinery or extractor is powered and not back-pressured on a byproduct "
            "(such as Polymer Resin or Heavy Oil Residue)."
        )

        first_actor = str(group[0].get("actor_id", ""))
        alerts.append(
            AlertItem(
                fingerprint=f"power:generator_starved:{site_key}:{b_cls}",
                severity="warning",
                category="power",
                code="GENERATOR_STARVED",
                title=title,
                detail=detail,
                inferred=False,
                is_legacy=fac_legacy,
                entity_type="generator",
                entity_id=f"{site_key}:{b_cls}",
                pos_m=pos,
                deep_link=f"/factories/{fid}/3d" if fid else f"/map?actor={first_actor}",
                diagnosis=diagnosis,
                recommended_actions=actions,
                related_factory_id=fid,
                related_circuit_id=cid_int,
            )
        )

    for gen in disconnected_gens:
        actor_id = str(gen.get("actor_id", ""))
        b_name = str(gen.get("building_name", "Generator"))
        fid = gen.get("factory_id")
        fname = gen.get("factory_name")
        fac_legacy = bool(gen.get("is_legacy", False))
        pos_tuple = gen.get("pos_m")
        pos = (
            Vec3M(x=round(pos_tuple[0], 2), y=round(pos_tuple[1], 2), z=round(pos_tuple[2], 2))
            if pos_tuple
            else None
        )
        prefix = f"{fname}: " if fname else ""
        title = f"{prefix}{b_name} disconnected from grid"
        detail = f"{b_name} ({actor_id.rsplit('.', 1)[-1]}) is not connected to a power circuit."
        diagnosis = (
            f"{b_name} ({actor_id.rsplit('.', 1)[-1]}) has no wire connecting it to any power circuit, "
            "so its generation capacity is stranded off-grid."
        )
        actions = [
            f"Wire {b_name} to the nearest Power Pole or Power Tower on your main grid.",
            "Verify fuel and water feeds are primed before tying the generator into a loaded circuit.",
        ]
        alerts.append(
            AlertItem(
                fingerprint=make_alert_fingerprint("power", "GENERATOR_DISCONNECTED", actor_id),
                severity="warning",
                category="power",
                code="GENERATOR_DISCONNECTED",
                title=title,
                detail=detail,
                inferred=False,
                is_legacy=fac_legacy,
                entity_type="generator",
                entity_id=actor_id,
                pos_m=pos,
                deep_link=f"/factories/{fid}/3d" if fid else f"/map?actor={actor_id}",
                diagnosis=diagnosis,
                recommended_actions=actions,
                related_factory_id=fid,
                related_circuit_id=None,
            )
        )

    return alerts


def _index_stations_and_trains(
    trains_result: Any | None,
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """Build station lookup (by actor_id and station_id) and station_id -> serving trains."""
    station_lookup: dict[str, Any] = {}
    trains_by_station: dict[str, list[Any]] = {}
    if trains_result is None:
        return station_lookup, trains_by_station

    for st in getattr(trains_result, "stations", []) or []:
        station_lookup[st.station_id] = st
        station_lookup[st.actor_id] = st
        if getattr(st, "identifier_path", None):
            station_lookup[st.identifier_path] = st

    for tr in getattr(trains_result, "trains", []) or []:
        seen_sids: set[str] = set()
        for stop in getattr(tr, "stops", []) or []:
            sid = stop.station_id
            if sid not in seen_sids:
                seen_sids.add(sid)
                trains_by_station.setdefault(sid, []).append(tr)

    return station_lookup, trains_by_station


def _check_local_conduit_cap(
    factories_result: Any,
    factory_id: str,
    item_class: str,
    required_rate: float,
    is_fluid: bool,
) -> tuple[int, float] | None:
    """Return (max_tier, max_rate) if all local traced conduits for item_class are capped below required_rate."""
    if factories_result is None or required_rate <= 0.0:
        return None
    extracted = getattr(factories_result, "extracted", None)
    belt_item_map: dict[str, str] = getattr(factories_result, "belt_item_map", None) or {}
    members_map: dict[str, set[str]] = getattr(factories_result, "factory_members", None) or {}
    members = members_map.get(factory_id)
    if extracted is None or not belt_item_map or not members:
        return None

    belts_by_id = getattr(extracted, "belts_by_id", {}) or {}
    lifts_by_id = getattr(extracted, "lifts_by_id", {}) or {}
    pipes_by_id = getattr(extracted, "pipes_by_id", {}) or {}

    tiers: list[tuple[int, float]] = []
    for aid in members:
        if belt_item_map.get(aid) != item_class:
            continue
        if is_fluid:
            pipe = pipes_by_id.get(aid)
            if pipe is not None:
                t = int(getattr(pipe, "tier", 1) or 1)
                tiers.append((t, PIPE_TIER_RATE_M3_MIN.get(t, 300.0)))
        else:
            belt = belts_by_id.get(aid)
            if belt is not None:
                t = int(getattr(belt, "tier", 1) or 1)
                tiers.append((t, BELT_TIER_RATE_PER_MIN.get(t, 60.0)))
            lift = lifts_by_id.get(aid)
            if lift is not None:
                t = int(getattr(lift, "tier", 1) or 1)
                tiers.append((t, BELT_TIER_RATE_PER_MIN.get(t, 60.0)))

    if not tiers:
        return None
    max_tier, max_cap = max(tiers, key=lambda kv: kv[1])
    if max_cap < required_rate * 0.98:
        return max_tier, max_cap
    return None


def _find_supplying_station_and_train(
    serving_stations: list[str],
    item_class: str,
    station_lookup: dict[str, Any],
    trains_by_station: dict[str, list[Any]],
) -> tuple[str | None, float | None, str | None, str | None]:
    """Return (station_name, platform_fill_pct, train_id, train_name) if a serving station unloads item_class."""
    best_station_name: str | None = None
    best_fill: float | None = None
    best_train_id: str | None = None
    best_train_name: str | None = None

    for st_ref in serving_stations:
        st = station_lookup.get(st_ref)
        if st is None:
            continue
        # Check unload platforms holding or matching this item
        for plat in getattr(st, "platforms", []) or []:
            if plat.is_load_mode is False:
                inv_match = any(e.item_class == item_class for e in (plat.inventory or []))
                if inv_match:
                    best_station_name = st.name
                    best_fill = plat.fill_pct
                    break
        # Also check serving trains carrying this item in car_capacities or vehicle inventories
        for tr in trains_by_station.get(st.station_id, []):
            carries = any(
                c.item_class == item_class for c in (getattr(tr, "car_capacities", None) or [])
            ) or any(
                e.item_class == item_class
                for v in (getattr(tr, "vehicles", None) or [])
                for e in (getattr(v, "inventory", None) or [])
            )
            if carries:
                best_train_id = tr.train_id
                best_train_name = tr.name
                if best_station_name is None:
                    best_station_name = st.name
                    unload_bays = [
                        p for p in (getattr(st, "platforms", []) or []) if p.is_load_mode is False
                    ]
                    if unload_bays:
                        best_fill = min(p.fill_pct for p in unload_bays)
                break
        if best_train_id is not None:
            break

    return best_station_name, best_fill, best_train_id, best_train_name


def _find_factory_circuit_id(
    machines: list[Any],
    power_result: Any | None,
    *,
    prefer_unpowered: bool = False,
) -> int | None:
    if power_result is None or not machines:
        return None
    actor_to_circuit: dict[str, int] = getattr(power_result, "actor_to_circuit", None) or {}
    if not actor_to_circuit:
        return None

    counts: Counter[int] = Counter()
    subset = (
        [m for m in machines if getattr(m, "health_status", "") == "unpowered"]
        if prefer_unpowered
        else []
    )
    target_machines = subset if subset else machines
    for m in target_machines:
        cid = actor_to_circuit.get(getattr(m, "actor_id", ""))
        if cid is not None:
            counts[int(cid)] += 1
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def _build_factory_alerts(
    factories_result: Any,
    *,
    power_result: Any | None = None,
    trains_result: Any | None = None,
    catalog: Any | None = None,
) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if factories_result is None:
        return alerts

    resolved_catalog = catalog if catalog is not None else get_catalog()

    factories = getattr(factories_result, "factories", None) or getattr(
        factories_result, "summaries", []
    )
    station_lookup, trains_by_station = _index_stations_and_trains(trains_result)

    power_resp = getattr(power_result, "response", None) if power_result is not None else None
    circuits_list = list(getattr(power_resp, "circuits", None) or [])
    circuits_by_id: dict[int, Any] = {c.circuit_id: c for c in circuits_list}
    primary_grid_capacity_mw = max(
        (float(c.capacity_mw) for c in circuits_list),
        default=0.0,
    )
    starved_gens_by_circuit: Counter[int] = Counter()
    if power_result is not None:
        for g in getattr(power_result, "starved_generators", []) or []:
            if g.get("circuit_id") is not None:
                starved_gens_by_circuit[int(g["circuit_id"])] += 1

    for fac in factories:
        fid = fac.factory_id
        fname = fac.name
        is_legacy = bool(getattr(fac, "is_legacy", False))
        pos = getattr(fac, "centroid_m", None)
        health = getattr(fac, "health_status", "healthy")
        inferred_flags = list(getattr(fac, "inferred_flags", []) or [])
        machines = list(getattr(fac, "machines", None) or [])
        fac_inputs = list(getattr(fac, "inputs", None) or [])
        fac_outputs = list(getattr(fac, "outputs", None) or [])
        serving_stations = list(getattr(fac, "serving_stations", None) or [])

        leaving_output_items = {
            short_class_name(str(getattr(ir, "item_class", "")))
            for ir in fac_outputs
            if getattr(ir, "item_class", None)
        }
        harmless_internal_bp_ids = find_harmless_internal_bp_machine_ids(
            machines,
            leaving_output_items,
            resolved_catalog,
        )
        terminal_ids = find_terminal_machine_ids(
            machines,
            leaving_output_items,
            resolved_catalog,
        )
        fac_avg_eff = float(getattr(fac, "avg_efficiency", 0.0))
        # Internal (non-terminal) machines only raise warnings when top-level
        # efficiency is dropping (< 97.5%) AND they are actually on the causal
        # upstream shortage chain for an underperforming terminal output.
        if terminal_ids:
            causal_internal_ids = find_causal_internal_machine_ids(
                machines,
                terminal_ids,
                resolved_catalog,
                harmless_internal_bp_ids=harmless_internal_bp_ids,
                top_level_eff_pct=fac_avg_eff,
            )
            allowed_ids = (
                terminal_ids
                if fac_avg_eff >= _NEAR_100_HYSTERESIS_EFF_PCT
                else (terminal_ids | causal_internal_ids)
            )
            eval_machines = [
                m for m in machines if str(getattr(m, "actor_id", "")) in allowed_ids
            ]
        else:
            eval_machines = machines

        starving_machines = [m for m in eval_machines if getattr(m, "health_status", "") == "starving"]
        bp_machines = [
            m
            for m in eval_machines
            if getattr(m, "health_status", "") == "back_pressured"
            and str(getattr(m, "actor_id", "")) not in harmless_internal_bp_ids
        ]
        unpowered_machines = [m for m in eval_machines if getattr(m, "health_status", "") == "unpowered"]

        starving_count = len(starving_machines)
        back_pressured_count = len(bp_machines)
        unpowered_count = len(unpowered_machines)
        is_personal_manual = _is_manual_personal_processor(fac)

        # 1. Unpowered Factory
        if health == "unpowered" or unpowered_count > 0 or "unpowered" in inferred_flags:
            cid = _find_factory_circuit_id(machines, power_result, prefer_unpowered=True)
            circ = circuits_by_id.get(cid) if cid is not None else None
            count_shown = unpowered_count or fac.machine_count

            if circ is not None:
                deficit_mw = max(0.0, float(circ.consumption_mw) - float(circ.capacity_mw))
                inactive_from_summary = sum(
                    max(0, int(g.count) - int(g.active_count))
                    for g in (getattr(circ, "generators", None) or [])
                )
                offline_gens = max(starved_gens_by_circuit.get(cid, 0), inactive_from_summary)
                gen_note = (
                    f" {offline_gens} generator(s) on Circuit #{cid} are offline or starved."
                    if offline_gens > 0
                    else ""
                )
                diagnosis = (
                    f"{count_shown}/{fac.machine_count} machine(s) in {fname} are inferred unpowered on "
                    f"Circuit #{cid}: consumption {circ.consumption_mw:.1f} MW vs capacity "
                    f"{circ.capacity_mw:.1f} MW (deficit {deficit_mw:.1f} MW).{gen_note}"
                )
                actions = [
                    f"Inspect Circuit #{cid} in Power Grid view to verify generation capacity vs load.",
                ]
                if offline_gens > 0:
                    actions.append(
                        f"Restore the {offline_gens} offline/starved generator(s) on Circuit #{cid} "
                        "(check fuel belts, water extractors, and Pipeline Pump headlift)."
                    )
                actions.append(
                    f"Check Power Poles and Power Switches connecting {fname} to ensure no line was accidentally dismantled."
                )
                actions.append(
                    f"Add at least {max(1, math.ceil(deficit_mw))} MW of generation or Power Storage batteries "
                    "to recover positive headroom."
                )
            else:
                diagnosis = (
                    f"{count_shown}/{fac.machine_count} machine(s) in {fname} are inferred unpowered "
                    "(disconnected from any powered circuit or sitting on a zero-capacity isolated grid)."
                )
                actions = [
                    f"Check Power Poles, Wall Outlets, and Power Switches inside {fname} for disconnected lines.",
                    "Connect this factory's power grid to a powered main circuit or nearby Power Tower.",
                    "Inspect generators supplying this site for missing fuel or water pipe headlift.",
                ]

            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", "FACTORY_UNPOWERED", fid),
                    severity="critical",
                    category="factory",
                    code="FACTORY_UNPOWERED",
                    title=f"{fname}: unpowered machines inferred",
                    detail=(
                        f"{count_shown} machine(s) inferred unpowered "
                        f"from power circuit balance."
                    ),
                    inferred=True,
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/map?factory={fid}",
                    diagnosis=diagnosis,
                    recommended_actions=actions,
                    related_factory_id=fid,
                    related_circuit_id=cid,
                )
            )

        # 2. Starving Factory (near-100% hysteresis floor suppresses >= 97.5% cycle-boundary blips)
        is_biomass_only_factory = bool(machines) and all(
            str(getattr(m, "building_class", "")) in _BIOMASS_GENERATOR_CLASSES for m in machines
        )
        is_integrated_biomass_only = bool(machines) and all(
            str(getattr(m, "building_class", "")) == "Build_GeneratorIntegratedBiomass_C"
            for m in machines
        )
        suppress_biomass_starving = is_integrated_biomass_only or (
            is_biomass_only_factory and primary_grid_capacity_mw >= _BIOMASS_SUPPRESSION_GRID_MW
        )
        if (
            starving_count > 0
            and not suppress_biomass_starving
            and float(getattr(fac, "avg_efficiency", 0.0)) < _NEAR_100_HYSTERESIS_EFF_PCT
        ):
            # Tally low-fill input items across starving machines
            low_item_counts: Counter[str] = Counter()
            item_fill_sums: dict[str, list[float]] = {}
            item_names: dict[str, str] = {}
            item_units: dict[str, str] = {}

            for m in starving_machines:
                in_inv = list(getattr(m, "input_inventory", None) or [])
                if not in_inv:
                    continue
                low_entries = [e for e in in_inv if (e.fill_pct is not None and e.fill_pct < 25.0)]
                if not low_entries:
                    low_entries = [min(in_inv, key=lambda e: e.fill_pct if e.fill_pct is not None else 100.0)]
                for e in low_entries:
                    low_item_counts[e.item_class] += 1
                    item_names[e.item_class] = e.display_name
                    item_units[e.item_class] = "m3/min" if e.unit == "m3" else "items/min"
                    if e.fill_pct is not None:
                        item_fill_sums.setdefault(e.item_class, []).append(float(e.fill_pct))

            # Map factory net inputs by item_class and compute live vs required shortfalls
            input_by_cls: dict[str, Any] = {ir.item_class: ir for ir in fac_inputs}
            shortfall_inputs: list[tuple[Any, float]] = []
            for ir in fac_inputs:
                req = float(ir.max_rate_per_min) if ir.max_rate_per_min is not None else float(ir.rate_per_min)
                live = float(ir.rate_per_min)
                gap = max(0.0, req - live)
                if req > 0.05 and gap > 0.1:
                    shortfall_inputs.append((ir, gap))
                item_names.setdefault(ir.item_class, ir.display_name)
                item_units.setdefault(ir.item_class, ir.unit)
            shortfall_inputs.sort(key=lambda pair: (-pair[1], -(pair[0].max_rate_per_min or 0.0)))

            # Choose primary starving item: prefer item seen low in machines AND short in net inflows
            primary_cls: str | None = None
            for cls_cand, _cnt in low_item_counts.most_common():
                ir_match = input_by_cls.get(cls_cand)
                if ir_match is not None and ((ir_match.max_rate_per_min or 0.0) - ir_match.rate_per_min) > 0.1:
                    primary_cls = cls_cand
                    break
            if primary_cls is None and low_item_counts:
                primary_cls = low_item_counts.most_common(1)[0][0]
            if primary_cls is None and shortfall_inputs:
                primary_cls = shortfall_inputs[0][0].item_class

            primary_name = item_names.get(primary_cls, primary_cls) if primary_cls else None
            primary_unit = item_units.get(primary_cls, "items/min") if primary_cls else "items/min"
            primary_ir = input_by_cls.get(primary_cls) if primary_cls else None
            is_fluid = primary_unit == "m3/min"

            # Check train supply and local belt/pipe cap for primary starving item
            st_name: str | None = None
            st_fill: float | None = None
            rel_train_id: str | None = None
            rel_train_name: str | None = None
            conduit_cap: tuple[int, float] | None = None

            if primary_cls is not None:
                st_name, st_fill, rel_train_id, rel_train_name = _find_supplying_station_and_train(
                    serving_stations, primary_cls, station_lookup, trains_by_station
                )
                req_for_cap = (
                    float(primary_ir.max_rate_per_min)
                    if (primary_ir is not None and primary_ir.max_rate_per_min is not None)
                    else 0.0
                )
                conduit_cap = _check_local_conduit_cap(
                    factories_result, fid, primary_cls, req_for_cap, is_fluid
                )

            # Build concise data-backed diagnosis
            diag_parts: list[str] = []
            if primary_cls is not None and primary_name is not None:
                if primary_ir is not None and primary_ir.max_rate_per_min is not None:
                    req = float(primary_ir.max_rate_per_min)
                    live = float(primary_ir.rate_per_min)
                    gap = max(0.0, req - live)
                    diag_parts.append(
                        f"{starving_count}/{fac.machine_count} machine(s) in {fname} are starved of "
                        f"{primary_name}: live inflow {live:.1f} {primary_unit} vs required {req:.1f} {primary_unit} "
                        f"(shortfall {gap:.1f} {primary_unit})."
                    )
                else:
                    fills = item_fill_sums.get(primary_cls, [])
                    avg_fill = (sum(fills) / len(fills)) if fills else 0.0
                    diag_parts.append(
                        f"{starving_count}/{fac.machine_count} machine(s) in {fname} are starved of "
                        f"{primary_name} (internal buffers averaging {avg_fill:.1f}% full across "
                        f"{low_item_counts.get(primary_cls, starving_count)} starving machine(s))."
                    )
                # Mention secondary short input if present
                other_shorts = [
                    ir for ir, _g in shortfall_inputs if ir.item_class != primary_cls
                ][:2]
                if other_shorts:
                    extras = ", ".join(
                        f"{ir.display_name} ({ir.rate_per_min:.1f}/{ir.max_rate_per_min or ir.rate_per_min:.1f} {ir.unit})"
                        for ir in other_shorts
                    )
                    diag_parts.append(f"Other short inputs: {extras}.")
            else:
                diag_parts.append(
                    f"{starving_count}/{fac.machine_count} machine(s) in {fname} lack a full input batch "
                    f"(factory average efficiency {fac.avg_efficiency:.1f}%)."
                )

            if st_name is not None:
                fill_txt = f" (unload bay {st_fill:.0f}% full)" if st_fill is not None else ""
                tr_txt = f" via train {rel_train_name}" if rel_train_name else ""
                diag_parts.append(f"Supplied by station {st_name}{fill_txt}{tr_txt}.")
            if conduit_cap is not None:
                c_tier, c_rate = conduit_cap
                conduit_word = f"Mk.{c_tier} pipe" if is_fluid else f"Mk.{c_tier} belt/lift"
                diag_parts.append(
                    f"Local {conduit_word} capacity ({c_rate:.0f} {primary_unit}) is below required demand."
                )

            actions = []
            if primary_name:
                actions.append(
                    f"Highlight {primary_name} in 3D view to trace the starving input manifold inside {fname}."
                )
            if conduit_cap is not None and primary_name:
                c_tier, c_rate = conduit_cap
                req_val = (
                    float(primary_ir.max_rate_per_min)
                    if (primary_ir and primary_ir.max_rate_per_min is not None)
                    else c_rate
                )
                if is_fluid:
                    actions.append(
                        f"Upgrade Mk.{c_tier} pipelines carrying {primary_name} (max {c_rate:.0f} m3/min) "
                        f"or split into parallel pipes to deliver {req_val:.1f} m3/min."
                    )
                else:
                    actions.append(
                        f"Upgrade local Mk.{c_tier} belts/lifts carrying {primary_name} (max {c_rate:.0f} items/min) "
                        f"to a higher tier or dual feed lines for {req_val:.1f} items/min."
                    )
            if st_name is not None and primary_name:
                actions.append(
                    f"Inspect station {st_name}"
                    + (f" and train {rel_train_name}" if rel_train_name else "")
                    + ": verify platform mode is UNLOAD, output belts are buffered, and rail throughput covers demand."
                )
            if is_fluid and primary_name:
                actions.append(
                    f"Check Pipeline Pump headlift, pipe junction sloshing, and upstream extractors/refineries supplying {primary_name}."
                )
            elif primary_name:
                actions.append(
                    f"Increase upstream supply of {primary_name} (or check earlier on-site recipe stages inside {fname}) "
                    "so manifold buffers fill to 100%."
                )
            else:
                actions.append(
                    f"Open {fname} in 3D view and inspect starving machines' input belts and upstream suppliers."
                )

            starv_sev: AlertSeverity = (
                "info"
                if is_personal_manual
                else ("warning" if starving_count < max(1, fac.machine_count // 2) else "critical")
            )
            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", "FACTORY_STARVING", fid),
                    severity=starv_sev,
                    category="factory",
                    code="FACTORY_STARVING",
                    title=f"{fname}: {starving_count} machine(s) starving for inputs",
                    detail=(
                        f"{starving_count}/{fac.machine_count} machines missing input batches "
                        f"(avg efficiency {fac.avg_efficiency:.1f}%)."
                    ),
                    inferred=False,
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/factories/{fid}/3d",
                    diagnosis=" ".join(diag_parts),
                    recommended_actions=actions,
                    highlight_item_class=primary_cls,
                    highlight_item_name=primary_name,
                    related_factory_id=fid,
                    related_train_id=rel_train_id,
                )
            )

        # 3. Back-pressured Factory
        if back_pressured_count > 0:
            full_item_counts: Counter[str] = Counter()
            out_names: dict[str, str] = {}
            out_units: dict[str, str] = {}

            for m in bp_machines:
                out_inv = list(getattr(m, "output_inventory", None) or [])
                high_entries = [e for e in out_inv if (e.fill_pct is not None and e.fill_pct >= 90.0)]
                if not high_entries and out_inv:
                    high_entries = [max(out_inv, key=lambda e: e.fill_pct if e.fill_pct is not None else 0.0)]
                for e in high_entries:
                    full_item_counts[e.item_class] += 1
                    out_names[e.item_class] = e.display_name
                    out_units[e.item_class] = "m3/min" if e.unit == "m3" else "items/min"

            for ir in fac_outputs:
                out_names.setdefault(ir.item_class, ir.display_name)
                out_units.setdefault(ir.item_class, ir.unit)

            primary_out_cls = (
                full_item_counts.most_common(1)[0][0]
                if full_item_counts
                else (fac_outputs[0].item_class if fac_outputs else None)
            )
            primary_out_name = out_names.get(primary_out_cls, primary_out_cls) if primary_out_cls else None

            # Check serving station bays >= 90% full
            full_bays: list[tuple[str, int, float, str | None]] = []
            rel_out_train_id: str | None = None
            for st_ref in serving_stations:
                st = station_lookup.get(st_ref)
                if st is None:
                    continue
                for plat in getattr(st, "platforms", []) or []:
                    if plat.fill_pct >= 90.0:
                        bay_item = plat.inventory[0].display_name if plat.inventory else None
                        full_bays.append((st.name, plat.bay_index, plat.fill_pct, bay_item))
                        if rel_out_train_id is None:
                            tr_list = trains_by_station.get(st.station_id, [])
                            if tr_list:
                                rel_out_train_id = tr_list[0].train_id

            if primary_out_name:
                extra_outs = [
                    out_names.get(c, c)
                    for c, _cnt in full_item_counts.most_common(3)
                    if c != primary_out_cls
                ]
                extra_txt = f" (also backed up: {', '.join(extra_outs)})" if extra_outs else ""
                diagnosis = (
                    f"{back_pressured_count}/{fac.machine_count} machine(s) in {fname} are stalled with "
                    f"{primary_out_name} output buffers >= 90% full{extra_txt}."
                )
            else:
                diagnosis = (
                    f"{back_pressured_count}/{fac.machine_count} machine(s) in {fname} have output buffers "
                    f">= 90% full, throttling production to {fac.avg_efficiency:.1f}% average efficiency."
                )

            if full_bays:
                bays_txt = ", ".join(
                    f"{sname} Bay {bidx} ({bfill:.0f}% full)"
                    for sname, bidx, bfill, _bitem in full_bays[:2]
                )
                diagnosis += f" Outgoing station bay saturation detected at {bays_txt}."

            target_label = primary_out_name or "the backed-up product"
            actions = [
                f"Check downstream demand for {target_label} in the Balance Sheet and verify consuming factories are running.",
                (
                    f"Add a Smart Splitter set to Overflow feeding an AWESOME Sink on the {target_label} output "
                    "belt so byproducts or temporary surpluses do not halt upstream machines."
                ),
            ]
            if full_bays:
                actions.append(
                    "Increase outgoing train capacity on the saturated station (add a freight car, add a second train, "
                    "or optimize the train loop) and verify platform belts are Mk.5/Mk.6."
                )
            else:
                actions.append(
                    f"Highlight {target_label} in 3D view to check for disconnected output belts, full storage "
                    "containers, or undersized merger belt tiers."
                )

            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", "FACTORY_BACK_PRESSURED", fid),
                    severity="info" if back_pressured_count < max(1, fac.machine_count // 2) else "warning",
                    category="factory",
                    code="FACTORY_BACK_PRESSURED",
                    title=f"{fname}: {back_pressured_count} machine(s) back-pressured",
                    detail=(
                        f"{back_pressured_count}/{fac.machine_count} machines have output "
                        f"inventories >= 90% full."
                    ),
                    inferred=False,
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/factories/{fid}/3d",
                    diagnosis=diagnosis,
                    recommended_actions=actions,
                    highlight_item_class=primary_out_cls,
                    highlight_item_name=primary_out_name,
                    related_factory_id=fid,
                    related_train_id=rel_out_train_id,
                )
            )

        # 4. Generic Degraded / Warning / Critical Factory
        if (
            health in ("critical", "warning", "degraded")
            and starving_count == 0
            and back_pressured_count == 0
            and unpowered_count == 0
        ):
            sev: AlertSeverity = (
                "info"
                if is_personal_manual
                else ("critical" if health == "critical" else "warning")
            )
            low_machines = sorted(
                [m for m in machines if getattr(m, "health_status", "") not in ("standby", "no_recipe")],
                key=lambda m: float(getattr(m, "efficiency_5m", 100.0)),
            )
            standby_cnt = sum(1 for m in machines if getattr(m, "health_status", "") == "standby")
            no_recipe_cnt = sum(1 for m in machines if getattr(m, "health_status", "") == "no_recipe")

            # Find biggest input or output rate gap for highlighting
            hl_cls: str | None = None
            hl_name: str | None = None
            best_gap = 0.0
            for ir in fac_inputs + fac_outputs:
                req = float(ir.max_rate_per_min) if ir.max_rate_per_min is not None else float(ir.rate_per_min)
                gap = max(0.0, req - float(ir.rate_per_min))
                if gap > best_gap:
                    best_gap = gap
                    hl_cls = ir.item_class
                    hl_name = ir.display_name

            detail_bits: list[str] = [
                f"{fname} is operating at {fac.avg_efficiency:.1f}% average efficiency "
                f"({fac.active_machines}/{fac.machine_count} machines actively producing)."
            ]
            if low_machines:
                worst = low_machines[0]
                stage_label = worst.recipe_name or worst.building_name
                detail_bits.append(
                    f"Lowest-efficiency stage: {stage_label} at {worst.efficiency_5m:.1f}%."
                )
            if standby_cnt > 0:
                detail_bits.append(f"{standby_cnt} machine(s) are paused on standby.")
            if no_recipe_cnt > 0:
                detail_bits.append(f"{no_recipe_cnt} machine(s) have no recipe selected.")

            actions = [
                f"Open {fname} in 3D or 2D Flow view to inspect low-efficiency recipe stages and manifold balance.",
            ]
            if hl_name:
                actions.append(
                    f"Highlight {hl_name} in 3D to check for intermittent belt/pipe starvation or brief output stalls."
                )
            if standby_cnt > 0 or no_recipe_cnt > 0:
                actions.append(
                    "Resume paused machines or assign missing recipes so all stages run at matched clock ratios."
                )
            actions.append(
                "Verify upstream supply rates and downstream export buffers match this factory's target clock speed."
            )

            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("factory", f"FACTORY_{health.upper()}", fid),
                    severity=sev,
                    category="factory",
                    code=f"FACTORY_{health.upper()}",
                    title=f"{fname}: factory health {health}",
                    detail=(
                        f"{fac.active_machines}/{fac.machine_count} machines active "
                        f"(avg efficiency {fac.avg_efficiency:.1f}%)."
                    ),
                    inferred=bool(inferred_flags),
                    is_legacy=is_legacy,
                    entity_type="factory",
                    entity_id=fid,
                    pos_m=pos,
                    deep_link=f"/map?factory={fid}",
                    diagnosis=" ".join(detail_bits),
                    recommended_actions=actions,
                    highlight_item_class=hl_cls,
                    highlight_item_name=hl_name,
                    related_factory_id=fid,
                )
            )

    return alerts


def _enrich_train_diagnostic(
    tr: Any,
    diag: Any,
    station_lookup: dict[str, Any],
) -> tuple[str, list[str], str | None, str | None, PatchOperation | None, str | None]:
    """Return (diagnosis, actions, highlight_item_class, highlight_item_name, quick_fix_op, quick_fix_label)."""
    tid: str = tr.train_id
    tname: str = tr.name
    code: str = diag.code
    stops = list(getattr(tr, "stops", None) or [])
    car_caps = list(getattr(tr, "car_capacities", None) or [])
    pos = getattr(tr, "pos_m", None)

    stop_obj = (
        stops[diag.stop_index]
        if (diag.stop_index is not None and 0 <= diag.stop_index < len(stops))
        else None
    )
    station = station_lookup.get(diag.station_id) if diag.station_id else None
    st_name = (
        station.name
        if station is not None
        else (stop_obj.station_name if stop_obj is not None else (diag.station_id or "station"))
    )

    hl_cls: str | None = None
    hl_name: str | None = None
    quick_op: PatchOperation | None = None
    quick_label: str | None = None

    if code == "FLIPPED_PLATFORM_MODE":
        plat = None
        if station is not None and diag.platform_actor_id:
            plat = next(
                (p for p in (getattr(station, "platforms", None) or []) if p.actor_id == diag.platform_actor_id),
                None,
            )
        bay_idx = plat.bay_index if plat is not None else (diag.slot_index or 1)
        cur_load = plat.is_load_mode if plat is not None else None
        if cur_load is not None:
            target_load = not cur_load
            cur_str = "LOAD" if cur_load else "UNLOAD"
            tgt_str = "LOAD" if target_load else "UNLOAD"
        else:
            target_load = None
            cur_str = "current mode"
            tgt_str = "opposite mode"

        # Strictly guard 1-click surgical flip: non-docked FREIGHT platform ONLY (never fluid or docked!)
        safe_to_flip = (
            plat is not None
            and plat.platform_kind == "freight"
            and cur_load is not None
            and target_load is not None
            and not plat.has_docked_actor
            and not plat.is_load_unloading
            and bool(getattr(plat, "can_flip_safely", False))
        )
        if safe_to_flip and plat is not None and target_load is not None:
            quick_op = PatchOpFlipPlatformMode(
                platform_actor_id=plat.actor_id,
                target_is_load_mode=target_load,
            )
            quick_label = f"Stage Bay {bay_idx} Flip ({cur_str} -> {tgt_str})"

        block_reason = getattr(plat, "flip_block_reason", None) if plat is not None else None
        diagnosis = (
            f"Station {st_name} Bay {bay_idx} is configured as {cur_str}, which conflicts with "
            + ("its station naming convention (no connected belts found)." if diag.inferred else "its physically wired conveyor belt direction.")
            + (
                f" Safe 1-click surgical flip to {tgt_str} is available."
                if safe_to_flip
                else (f" Automated flip blocked: {block_reason}" if block_reason else "")
            )
        )
        actions = []
        if safe_to_flip:
            actions.append(
                f"Click '{quick_label}' to stage the Freight Platform mode flip in the Surgical Patcher, "
                "then review and export the patched save."
            )
        else:
            actions.append(
                f"Wait until no train is docked at {st_name} and toggle Bay {bay_idx} to {tgt_str} in-game."
            )
        actions.append(
            f"Verify conveyor belts at {st_name} Bay {bay_idx} connect to the {tgt_str} ports "
            f"and confirm train {tname} timetable filters permit the transfer."
        )
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "SELF_DRIVING_DISABLED":
        if not getattr(tr, "is_derailed", False):
            quick_op = PatchOpSetSelfDriving(train_id=tid, enabled=True)
            quick_label = f"Stage Enable Self-Driving ({tname})"
        diagnosis = (
            f"Train {tname} ({tr.consist}) has {tr.stop_count} timetable stop(s) configured "
            f"(estimated {tr.est_loop_min:.1f} min loop), but self-driving autopilot is disabled so the train is parked idle."
        )
        actions = []
        if quick_op is not None:
            actions.append(
                f"Click '{quick_label}' to re-enable autopilot via the Surgical Patcher, "
                "or enable Self-Driving from the locomotive cab in-game."
            )
        else:
            actions.append(
                f"Re-rail {tname} first in-game, then turn Self-Driving back ON from the locomotive cab."
            )
        actions.append(
            "Verify the signal block ahead and destination station are clear so the train resumes smoothly."
        )
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "MISSING_NONE_FILTER":
        missing_side = "Unload" if "Unload" in diag.message else "Load"
        active_side = "Load" if missing_side == "Unload" else "Unload"
        diagnosis = (
            f"At stop {diag.stop_index} ({st_name}), train {tname} specifies an explicit {active_side} filter "
            f"but leaves the {missing_side} filter empty (which Satisfactory treats as ALL items). "
            "If another bay at this station is in the opposite mode, unintended cargo may contaminate wagons."
        )
        actions = [
            f"Open {tname}'s timetable in-game at stop {diag.stop_index} ({st_name}) and set the {missing_side} filter to None.",
            f"Inspect all platform bays at {st_name} in the Trains view to confirm no other bay accidentally loads/unloads into {tname}.",
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "NOOP_STOP":
        diagnosis = (
            f"Stop {diag.stop_index} ({st_name}) on {tname} has both Load and Unload filters set to None, "
            f"forcing a wasted stop and extending the {tr.est_loop_min:.1f} min loop without moving any cargo."
        )
        actions = [
            f"Remove stop {diag.stop_index} ({st_name}) from {tname}'s timetable if obsolete, or assign the intended Load/Unload item filters.",
            f"Run the Loop Optimizer on {tname} afterwards to reclaim cycle time and boost freight car throughput.",
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "CAR_BAY_MISMATCH":
        slot_idx = diag.slot_index or 1
        needed_plat = "Fluid Freight Platform" if "fluid freight wagon" in diag.message.lower() else "solid Freight Platform"
        diagnosis = (
            f"At stop {diag.stop_index} ({st_name}), wagon slot {slot_idx} on {tname} ({tr.consist}) aligns with an "
            f"incompatible platform type, preventing any loading or unloading for that car."
        )
        actions = [
            f"Replace Bay {slot_idx} at {st_name} with a {needed_plat}, or insert Empty Platforms to offset the bay alignment.",
            f"Alternatively, reorder freight wagons in {tname}'s consist ({tr.consist}) so solid and fluid slots align consistently across all stops.",
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "THROUGHPUT_SHORTFALL":
        cap = next((c for c in car_caps if c.slot_index == diag.slot_index), None)
        if cap is not None:
            hl_cls = cap.item_class
            hl_name = cap.item_name
            unit_rate = "m3/min" if cap.unit == "m3" else "items/min"
            dem = float(cap.estimated_demand_per_min or 0.0)
            max_tp = float(cap.max_throughput_per_min or 0.0)
            shortfall = max(0.0, dem - max_tp)
            extra_cars = max(1, math.ceil(dem / max_tp) - 1) if max_tp > 0.0 else 1
            diagnosis = (
                f"Wagon slot {cap.slot_index} carrying {cap.item_name or cap.item_class} delivers at most "
                f"{max_tp:.1f} {unit_rate} over {tname}'s {tr.est_loop_min:.1f} min loop "
                f"({cap.car_capacity_units:.0f} {cap.unit}/car), falling short of {dem:.1f} {unit_rate} demand "
                f"by {shortfall:.1f} {unit_rate}."
            )
            actions = [
                (
                    f"Add at least {extra_cars} additional freight car(s) (with matching platforms) OR add a second train "
                    f"to {tname}'s route to exceed {dem:.1f} {unit_rate}."
                ),
                f"Run the Loop Optimizer on {tname} to shorten its {tr.est_loop_min:.1f} min cycle time and raise per-car throughput.",
                (
                    "Buffer each Freight/Fluid Platform with an Industrial Storage Container or Fluid Buffer using dual "
                    "high-tier belts/pipes so the 27-second docking pause does not starve throughput."
                ),
            ]
        else:
            diagnosis = f"{diag.message} Loop time is currently {tr.est_loop_min:.1f} min."
            actions = [
                f"Add an extra freight car or a second train on {tname}'s route to increase items/min capacity.",
                f"Run the Loop Optimizer on {tname} to reduce round-trip travel time.",
            ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "BACKTRACKING_LOOP":
        m = _LOOP_SAVINGS_RE.search(diag.message)
        if m:
            saved_km = float(m.group(1))
            pct_saved = float(m.group(2))
            est_min_saved = (saved_km * 1000.0) / _EFFECTIVE_CRUISE_SPEED_M_S / 60.0
            cur_km = float(getattr(tr, "loop_distance_m", 0.0) or 0.0) / 1000.0
            diagnosis = (
                f"Train {tname}'s {tr.stop_count}-stop timetable currently travels {cur_km:.2f} km "
                f"(~{tr.est_loop_min:.1f} min). Reordering stops in the Loop Optimizer saves {saved_km:.2f} km "
                f"({pct_saved:.1f}%, approx. {est_min_saved:.1f} min saved per loop) while preserving cargo safety."
            )
            actions = [
                f"Open {tname} in the Trains view and run the Loop Optimizer (Car-Simulated mode) to preview the {saved_km:.2f} km savings.",
                "Stage the optimized timetable into the Surgical Patcher to apply the new stop order cleanly, or reorder stops in-game.",
            ]
        else:
            diagnosis = f"{diag.message} Current loop distance is {tr.loop_distance_m / 1000.0:.2f} km (~{tr.est_loop_min:.1f} min)."
            actions = [
                f"Open {tname} in the Trains view and run the Loop Optimizer to reorder stops.",
                "Stage the optimized timetable in the Surgical Patcher and export the updated save.",
            ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "UNREACHABLE_STOP":
        prev_name = "previous stop"
        if diag.stop_index is not None and stops:
            prev_idx = (diag.stop_index - 1) % len(stops)
            prev_name = stops[prev_idx].station_name
        mode_note = "push-pull" if getattr(tr, "is_push_pull", False) else "single-headed"
        diagnosis = (
            f"Directed rail pathfinding found no legal path for {mode_note} train {tname} from {prev_name} "
            f"to {st_name}. Common causes are a backward one-way signal, an unsnapped switch, or a reversed station heading."
        )
        actions = [
            f"Trace the track corridor from {prev_name} to {st_name} on the World Map and Rail Signals view for facing one-way signals or broken joints.",
            f"Confirm station {st_name}'s curved roof arrow faces the forward direction of travel into its exit track.",
            (
                "Verify dead-end spurs are signaled bidirectionally (paired signals on both sides of the rail)."
                if getattr(tr, "is_push_pull", False)
                else "If this station is a dead-end terminus, add a turnaround loop or attach a rear-facing locomotive."
            ),
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "DERAILED":
        loc = f"({pos.x:.0f}m, {pos.y:.0f}m)" if pos is not None else "its last recorded coordinates"
        diagnosis = (
            f"Train {tname} ({tr.consist}) is derailed near {loc}, halting its deliveries and occupying its track block."
        )
        actions = [
            f"Go to {loc} in-game and interact (E) with the derailed locomotive to re-rail {tname}.",
            "Inspect the nearby junction in Rail Signals view and ensure every entry has a Path Signal and every exit has a Block Signal.",
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "STALLED":
        diagnosis = (
            f"Train {tname} made zero progress across consecutive saves despite having self-driving enabled and not being docked. "
            "It is likely deadlocked at a signal, blocked behind a stationary train, or stranded on an unpowered rail segment."
        )
        actions = [
            f"Jump to {tname} on the World Map and inspect the signal immediately ahead of its lead locomotive.",
            "Check for a head-to-head deadlock on a two-way track, a Path Signal missing a clearing Block Signal, or an unpowered railway circuit.",
            "Confirm the next destination station is not indefinitely occupied by another train set to 'Fully Load/Unload'.",
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "TRAIN_LOOPING_WITHOUT_DOCKING":
        diagnosis = (
            f"Train {tname} has been actively moving across extended unpaused in-game play time without "
            f"advancing past stop {diag.stop_index} ({st_name}) or changing freight car cargo. "
            "This usually indicates a diverging Y-switch missing its Railroad Switch Control (forcing the train down Branch 0), "
            "a reversed station head, or a signal forcing endless detours."
        )
        actions = [
            f"Check the Broken Y-Switches panel in Rail Signals or World Map for any missing Railroad Switch Control along {tname}'s route to {st_name}.",
            f"Verify station {st_name} faces forward in the direction of arrival and that all diverging switches leading into it display lighted switch arrows.",
            f"Inspect {tname}'s timetable stop {diag.stop_index} ({st_name}) and confirm nearby signals do not sit directly on top of a 3-way split joint.",
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    if code == "MISSING_RAILROAD_SWITCH_CONTROL":
        diagnosis = diag.message
        actions = [
            "Delete the Block or Path Signal sitting directly on top of the Y-fork.",
            "Dismantle the two short branching track pieces leaving the fork.",
            "Rebuild both branching tracks first and confirm the Railroad Switch Control lighted arrow post appears at the fork.",
            "Place signals slightly past (or before) the fork rather than directly on the 3-way split joint.",
        ]
        return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label

    # Fallback for any other train diagnostic
    diagnosis = diag.message
    actions = [f"Inspect train {tname} in the Trains view for full timetable and bay alignment details."]
    return diagnosis, actions, hl_cls, hl_name, quick_op, quick_label


def _build_train_alerts(
    trains_result: Any,
    *,
    skip_missing_switch_codes: bool = False,
) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if trains_result is None:
        return alerts

    station_lookup, _ = _index_stations_and_trains(trains_result)

    for tr in getattr(trains_result, "trains", []) or []:
        tid = tr.train_id
        tname = tr.name
        pos = getattr(tr, "pos_m", None)
        tr_is_legacy = _train_is_legacy_name(str(tname or ""))
        for diag in getattr(tr, "diagnostics", []) or []:
            # Skip informational DOCKED_AT_SAVE unless warning/critical
            if diag.code == "DOCKED_AT_SAVE" and diag.severity == "info":
                continue
            if skip_missing_switch_codes and diag.code == "MISSING_RAILROAD_SWITCH_CONTROL":
                continue
            target_key = f"{tid}:{diag.stop_index}:{diag.platform_actor_id or diag.station_id or ''}"
            diagnosis, actions, hl_cls, hl_name, quick_op, quick_label = _enrich_train_diagnostic(
                tr, diag, station_lookup
            )
            alerts.append(
                AlertItem(
                    fingerprint=make_alert_fingerprint("train", diag.code, target_key),
                    severity=diag.severity,
                    category="train",
                    code=diag.code,
                    title=f"{tname}: {diag.code.replace('_', ' ').title()}",
                    detail=diag.message,
                    inferred=bool(diag.inferred),
                    is_legacy=tr_is_legacy,
                    entity_type="train",
                    entity_id=tid,
                    pos_m=pos,
                    deep_link=f"/trains?train={tid}",
                    diagnosis=diagnosis,
                    recommended_actions=actions,
                    highlight_item_class=hl_cls,
                    highlight_item_name=hl_name,
                    quick_fix_op=quick_op,
                    quick_fix_label=quick_label,
                    related_train_id=tid,
                )
            )

    return alerts


def _enrich_rail_issue(issue: Any) -> tuple[str, list[str]]:
    code: str = issue.code
    if code == "MISSING_PATH_BEFORE_JUNCTION":
        diagnosis = (
            "A Block Signal currently guards entry into a multi-switch interlocking junction. "
            "Block Signals lock the entire junction for one train at a time, reducing throughput and risking deadlocks."
        )
        actions = [
            "Dismantle the existing Block Signal on the incoming track and place a Path Signal on entry before the junction (right-hand side of the rail).",
            "Place a Block Signal immediately after every outgoing exit branch leaving the junction so reservations clear quickly.",
            "Keep at least one full train length between each exit Block Signal and the next junction entry.",
        ]
        return diagnosis, actions

    if code == "MISSING_BLOCK_AFTER_JUNCTION":
        diagnosis = (
            "An outgoing track leaves a Path-signaled junction without a clearing Block Signal. "
            "Without an exit Block Signal, the Path Signal extends its reservation down the branch and can stall crossing traffic."
        )
        actions = [
            "Place a Block Signal on the right-hand side of this outgoing track immediately after the switch/junction exit.",
            "Verify the new Block Signal shows a clear aspect (not 'Signal loops into itself') and check all sibling exits from the junction.",
        ]
        return diagnosis, actions

    if code == "UNPAIRED_TWO_WAY_SIGNAL":
        diagnosis = (
            "A single-sided signal is placed on a two-way track section without a paired opposite-facing signal, "
            "making the segment one-way and blocking returning push-pull trains."
        )
        actions = [
            "Place a matching opposite-facing signal directly across the same track joint (both sides of the rail) to allow bidirectional travel.",
            "Signal only the entrances/exits of shared two-way corridors; remove intermediate one-way Block Signals inside the shared track to avoid head-on deadlocks.",
        ]
        return diagnosis, actions

    if code == "MISSING_STATION_EXIT_SIGNAL":
        diagnosis = (
            "This station's exit track merges directly into a rail junction before any outgoing signal. "
            "A docked or departing train occupies the junction block and stalls passing mainline trains."
        )
        actions = [
            "Place a Block Signal (or a Path Signal if entering an interlocking junction) immediately after the station head on the right-hand side of the exit rail.",
            "Place a Block Signal immediately before the station entrance so arriving trains wait clear of the mainline.",
        ]
        return diagnosis, actions

    if code == "UNREACHABLE_STOP":
        diagnosis = (
            "Directed rail pathfinding found no legal route between consecutive stops on this train's timetable. "
            "A backward one-way signal, disconnected rail joint, or reversed station orientation is blocking transit."
        )
        actions = [
            "Show this corridor on the World Map and verify all signals sit on the right-hand side in the direction of travel.",
            "Check switches along the route to ensure rail splines are properly snapped together.",
            "Confirm the destination station's roof arrow points forward into its exit track, or add a turnaround loop.",
        ]
        return diagnosis, actions

    if code == "AMBIGUOUS_STATION_DIRECTION":
        diagnosis = (
            "The station building's forward heading does not align cleanly with its integrated rail track spline, "
            "which can cause unexpected approach paths or reversed bay order."
        )
        actions = [
            "Inspect the station in-game and confirm the station roof arrow points in the intended travel direction.",
            "Rebuild entry/exit track connections cleanly off the rear and front of the station platform chain without sharp angles.",
        ]
        return diagnosis, actions

    return issue.detail, ["Inspect this rail location on the World Map and verify signal placement."]


_MISSING_SWITCH_FIX_ACTIONS: list[str] = [
    "Delete the Block or Path Signal sitting directly on top of the Y-fork.",
    "Dismantle the two short branching track pieces leaving the fork.",
    "Rebuild both branching tracks first and confirm the Railroad Switch Control lighted arrow post appears at the fork.",
    "Place signals slightly past (or before) the fork rather than directly on the 3-way split joint.",
]


def _build_rail_alerts(rail_diagnostics: Any) -> list[AlertItem]:
    alerts: list[AlertItem] = []
    if rail_diagnostics is None:
        return alerts

    missing_switches = list(getattr(rail_diagnostics, "missing_switch_controls", []) or [])
    for sw in missing_switches:
        loc_anchor = (
            sw.starved_factory_names[0]
            if sw.starved_factory_names
            else (
                sw.cutoff_station_names[0]
                if sw.cutoff_station_names
                else (sw.region_label or f"({sw.pos_m.x:.0f}m, {sw.pos_m.y:.0f}m)")
            )
        )
        sig_short = (
            sw.nearby_signal_ids[0].rsplit(".", 1)[-1]
            if sw.nearby_signal_ids
            else None
        )
        sig_note = (
            f"Signal {sig_short} sits directly on top of this 3-way split joint, suppressing the Railroad Switch Control."
            if sig_short
            else "No Build_RailroadSwitchControl_C actor exists on this diverging Y-split."
        )
        b0_names = (
            ", ".join(sw.branches[0].sample_station_names[:2])
            if sw.branches and sw.branches[0].sample_station_names
            else (sw.branches[0].track_actor_id.rsplit(".", 1)[-1] if sw.branches else "Branch 0")
        )
        b1_names = (
            ", ".join(sw.cutoff_station_names[:3])
            if sw.cutoff_station_names
            else (
                ", ".join(sw.branches[1].sample_station_names[:2])
                if len(sw.branches) > 1 and sw.branches[1].sample_station_names
                else "Branch 1+"
            )
        )
        diag_parts = [
            sig_note,
            f"Branch 0 (forced default lane) routes toward {b0_names}, while Branch 1+ ({b1_names}) is physically cut off.",
        ]
        if sw.trapped_train_names:
            target_note = (
                f" (actively targeting now: {', '.join(sw.actively_targeting_train_names[:4])})"
                if sw.actively_targeting_train_names
                else ""
            )
            diag_parts.append(
                f"Traps {len(sw.trapped_train_names)} self-driving train(s): "
                f"{', '.join(sw.trapped_train_names[:5])}{target_note}."
            )
        if sw.starved_factory_names:
            diag_parts.append(
                f"Starves {len(sw.starved_factory_names)} downstream factory(s): "
                f"{', '.join(sw.starved_factory_names[:5])}."
            )

        alerts.append(
            AlertItem(
                fingerprint=make_alert_fingerprint(
                    "rail", "MISSING_RAILROAD_SWITCH_CONTROL", sw.connection_id
                ),
                severity=sw.severity,
                category="rail",
                code="MISSING_RAILROAD_SWITCH_CONTROL",
                title=f"Missing Railroad Switch Control near {loc_anchor}",
                detail=sw.summary,
                inferred=False,
                is_legacy=False,
                entity_type="rail_switch",
                entity_id=sw.switch_id,
                pos_m=sw.pos_m,
                deep_link=f"/map?x={sw.pos_m.x:.1f}&y={sw.pos_m.y:.1f}",
                diagnosis=" ".join(diag_parts),
                recommended_actions=list(_MISSING_SWITCH_FIX_ACTIONS),
                related_factory_id=(
                    sw.starved_factory_ids[0] if sw.starved_factory_ids else None
                ),
                related_train_id=(
                    sw.trapped_train_ids[0] if sw.trapped_train_ids else None
                ),
            )
        )

    for issue in getattr(rail_diagnostics, "issues", []) or []:
        if issue.code == "MISSING_RAILROAD_SWITCH_CONTROL" and missing_switches:
            continue
        entity_id = issue.actor_id or issue.station_id or issue.train_id or issue.title
        diagnosis, actions = _enrich_rail_issue(issue)
        alerts.append(
            AlertItem(
                fingerprint=make_alert_fingerprint("rail", issue.code, str(entity_id)),
                severity=issue.severity,
                category="rail",
                code=issue.code,
                title=issue.title,
                detail=issue.detail,
                inferred=bool(issue.inferred),
                is_legacy=False,
                entity_type="rail_signal" if issue.actor_id else "station",
                entity_id=str(entity_id),
                pos_m=issue.pos_m,
                deep_link=f"/rails?actor={entity_id}" if issue.actor_id else "/rails",
                diagnosis=diagnosis,
                recommended_actions=actions,
                related_train_id=getattr(issue, "train_id", None),
            )
        )

    return alerts


def _build_fluid_and_isolated_power_alerts(
    factories_result: Any | None,
    power_result: Any | None,
) -> list[AlertItem]:
    """Build Diagnostic 1 (fluid sloshing / Mk.1 bottleneck / headlift) and
    Diagnostic 2 (isolated dead-circuit fuel-burning generators) alerts.
    """
    alerts: list[AlertItem] = []
    if factories_result is None:
        return alerts

    diag_res = analyze_fluid_and_power_diagnostics(factories_result, power_result)

    for d in diag_res.fluid_diagnostics:
        deep_link = (
            f"/factories/{d.factory_id}/3d?fix={d.overlay_id}"
            if d.factory_id
            else "/map"
        )
        alerts.append(
            AlertItem(
                fingerprint=make_alert_fingerprint(
                    "factory", d.code, f"pipe_net:{d.pipe_network_id}"
                ),
                severity=d.severity,
                category="factory",
                code=d.code,
                title=d.title,
                detail=d.detail,
                inferred=False,
                is_legacy=d.is_legacy,
                entity_type="factory" if d.factory_id else "pipe_network",
                entity_id=d.factory_id or str(d.pipe_network_id),
                pos_m=d.pos_m,
                deep_link=deep_link,
                diagnosis=d.diagnosis,
                recommended_actions=d.recommended_actions,
                highlight_item_class=d.fluid_item_class,
                highlight_item_name=d.fluid_item_name,
                related_factory_id=d.factory_id,
                fix_overlay_id=d.overlay_id,
                manifold_heat_strip=build_manifold_heat_strip(d),
            )
        )

    for s in diag_res.isolated_generator_sites:
        fb = s.fuel_budget
        alerts.append(
            AlertItem(
                fingerprint=make_alert_fingerprint(
                    "power", "GENERATOR_ISOLATED_BURNING_FUEL", s.factory_id
                ),
                severity=s.severity,
                category="power",
                code="GENERATOR_ISOLATED_BURNING_FUEL",
                title=s.title,
                detail=s.detail,
                inferred=False,
                is_legacy=s.is_legacy,
                entity_type="factory",
                entity_id=s.factory_id,
                pos_m=s.pos_m,
                deep_link=f"/factories/{s.factory_id}/3d?fix={s.overlay_id}",
                diagnosis=s.diagnosis,
                recommended_actions=s.recommended_actions,
                highlight_item_name=fb.fuel_item_name,
                related_factory_id=s.factory_id,
                related_circuit_id=fb.dead_circuit_ids[0] if fb.dead_circuit_ids else None,
                fix_overlay_id=s.overlay_id,
                fuel_budget_summary=fb,
            )
        )

    return alerts


def analyze_alerts(
    *,
    snapshot_id: int = 0,
    save_hash: str = "",
    hide_legacy: bool = True,
    include_muted: bool = False,
    plan_only: bool = False,
    plan_scope: PlanScope | None = None,
    power_result: Any | None = None,
    factories_result: Any | None = None,
    trains_result: Any | None = None,
    rail_diagnostics: Any | None = None,
    db: Database | None = None,
    catalog: Any | None = None,
) -> AlertListResponse:
    """Aggregate, deduplicate, mute-filter, and sort alerts across all analysis engines."""
    raw_alerts: list[AlertItem] = []
    raw_alerts.extend(_build_power_alerts(power_result, factories_result=factories_result))
    raw_alerts.extend(
        _build_fluid_and_isolated_power_alerts(factories_result, power_result)
    )
    raw_alerts.extend(
        _build_factory_alerts(
            factories_result,
            power_result=power_result,
            trains_result=trains_result,
            catalog=catalog,
        )
    )
    has_rail_missing_switches = bool(
        rail_diagnostics is not None
        and getattr(rail_diagnostics, "missing_switch_controls", None)
    )
    raw_alerts.extend(
        _build_train_alerts(
            trains_result,
            skip_missing_switch_codes=has_rail_missing_switches,
        )
    )
    raw_alerts.extend(_build_rail_alerts(rail_diagnostics))

    # Map rail alert fingerprints back to any originating station_id / switch metadata for plan_only filtering
    rail_station_by_fp: dict[str, str] = {}
    rail_switch_by_fp: dict[str, Any] = {}
    if plan_only and rail_diagnostics is not None:
        for sw in getattr(rail_diagnostics, "missing_switch_controls", []) or []:
            fp = make_alert_fingerprint("rail", "MISSING_RAILROAD_SWITCH_CONTROL", sw.connection_id)
            rail_switch_by_fp[fp] = sw
        for issue in getattr(rail_diagnostics, "issues", []) or []:
            st_id = getattr(issue, "station_id", None)
            if st_id:
                entity_id = issue.actor_id or issue.station_id or issue.train_id or issue.title
                fp = make_alert_fingerprint("rail", issue.code, str(entity_id))
                rail_station_by_fp[fp] = str(st_id)

    scope: PlanScope | None = None
    if plan_only:
        scope = plan_scope or compute_plan_scope(
            factories_result,
            trains_result=trains_result,
            power_result=power_result,
        )

    trains_by_id: dict[str, Any] = {}
    stations_by_key: dict[str, Any] = {}
    if plan_only and trains_result is not None:
        for tr in getattr(trains_result, "trains", []) or []:
            tid_k = getattr(tr, "train_id", None)
            if tid_k:
                trains_by_id[str(tid_k)] = tr
        for st in getattr(trains_result, "stations", []) or []:
            for k_attr in ("station_id", "actor_id", "identifier_path"):
                val = getattr(st, k_attr, None)
                if val:
                    stations_by_key[str(val)] = st

    def _train_serves_plan_factory(tid: str) -> bool:
        assert scope is not None
        tr = trains_by_id.get(tid)
        if tr is None:
            return tid in scope.train_ids
        if _train_is_legacy_name(str(getattr(tr, "name", "") or "")):
            return False
        stops = list(getattr(tr, "stops", None) or [])
        if not stops or not scope.station_keys:
            return tid in scope.train_ids
        for stop in stops:
            sid = str(getattr(stop, "station_id", "") or "")
            ipath = str(getattr(stop, "station_identifier_path", "") or "")
            if (sid and sid in scope.station_keys) or (ipath and ipath in scope.station_keys):
                return True
            st = stations_by_key.get(sid) or stations_by_key.get(ipath)
            if st is not None:
                pfid = getattr(st, "parent_factory_id", None)
                if pfid and str(pfid) in scope.factory_ids:
                    return True
        return False

    def _alert_in_plan_scope(alert: AlertItem) -> bool:
        assert scope is not None
        if not scope.factory_ids:
            return False
        if alert.is_legacy:
            return False
        if alert.category == "factory":
            fid = alert.related_factory_id or alert.entity_id
            return bool(fid and fid in scope.factory_ids)
        if alert.category == "train":
            tid = alert.related_train_id or alert.entity_id
            if not (tid and tid in scope.train_ids):
                return False
            if alert.code in _TRAIN_HYGIENE_CODES:
                return _train_serves_plan_factory(str(tid))
            return True
        if alert.category == "power":
            if alert.related_factory_id:
                return alert.related_factory_id in scope.factory_ids
            cid = alert.related_circuit_id
            if (
                cid is None
                and alert.entity_type == "power_circuit"
                and alert.entity_id
                and alert.entity_id.isdigit()
            ):
                cid = int(alert.entity_id)
            if cid is not None:
                return cid in scope.circuit_ids
            if alert.entity_type == "generator" and alert.entity_id:
                return alert.entity_id in scope.actor_ids
            return False
        if alert.category == "rail":
            sw_obj = rail_switch_by_fp.get(alert.fingerprint)
            if sw_obj is not None:
                if any(fid in scope.factory_ids for fid in sw_obj.starved_factory_ids):
                    return True
                if any(tid in scope.train_ids for tid in sw_obj.trapped_train_ids):
                    return True
                if any(sid in scope.station_keys for sid in sw_obj.cutoff_station_ids):
                    return True
            if alert.related_factory_id and alert.related_factory_id in scope.factory_ids:
                return True
            if alert.related_train_id and alert.related_train_id in scope.train_ids:
                return True
            if alert.entity_id and alert.entity_id in scope.station_keys:
                return True
            st_id = rail_station_by_fp.get(alert.fingerprint)
            if st_id and st_id in scope.station_keys:
                return True
            return False
        if alert.related_factory_id and alert.related_factory_id in scope.factory_ids:
            return True
        if alert.related_train_id and alert.related_train_id in scope.train_ids:
            return True
        if alert.related_circuit_id is not None and alert.related_circuit_id in scope.circuit_ids:
            return True
        return False

    # Deduplicate by fingerprint (preserving first occurrence)
    deduped: dict[str, AlertItem] = {}
    for item in raw_alerts:
        if item.fingerprint not in deduped:
            deduped[item.fingerprint] = item

    active_mutes = db.list_active_alert_mutes() if db is not None else {}

    filtered: list[AlertItem] = []
    for alert in deduped.values():
        if hide_legacy and alert.is_legacy:
            continue
        if plan_only and not _alert_in_plan_scope(alert):
            continue
        mute_row = active_mutes.get(alert.fingerprint)
        if mute_row is not None:
            alert = alert.model_copy(
                update={
                    "muted": True,
                    "muted_until": mute_row.get("muted_until"),
                    "mute_reason": mute_row.get("reason"),
                }
            )
            if not include_muted:
                continue
        filtered.append(alert)

    filtered.sort(
        key=lambda a: (
            a.muted,
            SEVERITY_RANK.get(a.severity, 9),
            a.category,
            a.code,
            a.fingerprint,
        )
    )

    critical_count = sum(1 for a in filtered if not a.muted and a.severity == "critical")
    warning_count = sum(1 for a in filtered if not a.muted and a.severity == "warning")
    info_count = sum(1 for a in filtered if not a.muted and a.severity == "info")

    return AlertListResponse(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
        critical_count=critical_count,
        warning_count=warning_count,
        info_count=info_count,
        alerts=filtered,
    )
