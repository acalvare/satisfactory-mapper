"""Actionable Triage & Causal Root-Cause Collapse Engine.

Transforms the raw AlertListResponse into four operator-focused buckets:
- `action_required`: root-cause fixes ranked by deterministic blast-radius score (0..100),
  with causally downstream starving factories and starved generators collapsed onto
  their upstream root-cause incidents.
- `expected_backpressure`: healthy full-buffer back-pressure alerts where no non-legacy
  downstream consumer is starving for the factory's outputs and no multi-output
  byproduct jam is blocking main production.
- `expected_overbuild`: factory starvation/degradation alerts on plan-linked factories
  that are already meeting >=100% of all planned output targets (extra machines are
  overbuilt capacity). Critical fluid, power, and train/rail alerts are never downgraded.
- `advisory`: rail signal hygiene alerts (excluding UNREACHABLE_STOP) and low-priority
  informational notices.

Also provides `render_triage_markdown` for compact, LLM-ready diagnostic briefs.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.schemas import (
    AlertItem,
    AlertListResponse,
    AlertSeverity,
    MissingSwitchControlDetail,
    PlanCompareResponse,
    TriageBucket,
    TriageDownstreamImpact,
    TriageIncident,
    TriageResponse,
    TriageSummary,
)

# Severity base scores for action_required incidents
_SEVERITY_BASE_SCORE: dict[AlertSeverity, int] = {
    "critical": 45,
    "warning": 28,
    "info": 12,
}

_SEVERITY_RANK: dict[AlertSeverity, int] = {
    "critical": 0,
    "warning": 1,
    "info": 2,
}

# Power/train codes that remain action_required even if severity is "info"
_CRITICAL_POWER_TRAIN_CODES: frozenset[str] = frozenset(
    {
        "POWER_DEFICIT_INFERRED",
        "FUEL_SUPPLY_DEFICIT",
        "GENERATOR_STARVED",
        "GENERATOR_DISCONNECTED",
        "GENERATOR_ISOLATED_BURNING_FUEL",
        "FLUID_MANIFOLD_SLOSHING",
        "MK1_PIPE_BOTTLENECK",
        "HEADLIFT_DEFICIT",
        "DERAILED",
        "STALLED",
        "UNREACHABLE_STOP",
        "MISSING_RAILROAD_SWITCH_CONTROL",
        "TRAIN_LOOPING_WITHOUT_DOCKING",
        "FLIPPED_PLATFORM_MODE",
        "THROUGHPUT_SHORTFALL",
        "CAR_BAY_MISMATCH",
    }
)

# Fluid root-cause diagnostic codes
_FLUID_ROOT_CAUSE_CODES: frozenset[str] = frozenset(
    {
        "MK1_PIPE_BOTTLENECK",
        "HEADLIFT_DEFICIT",
        "FLUID_MANIFOLD_SLOSHING",
    }
)

# Factory starvation/degradation codes eligible for expected_overbuild downgrade
# when a plan-linked factory meets all planned output targets.
_OVERBUILD_ELIGIBLE_CODES: frozenset[str] = frozenset(
    {
        "FACTORY_STARVING",
        "FACTORY_DEGRADED",
        "FACTORY_WARNING",
        "MACHINE_STARVING",
    }
)

# Safety guard: critical fluid, power, and logistics alerts are NEVER downgraded
_OVERBUILD_NEVER_DOWNGRADE_CODES: frozenset[str] = frozenset(
    {
        "FLUID_MANIFOLD_SLOSHING",
        "MK1_PIPE_BOTTLENECK",
        "HEADLIFT_DEFICIT",
        "GENERATOR_ISOLATED_BURNING_FUEL",
        "FACTORY_UNPOWERED",
        "MISSING_RAILROAD_SWITCH_CONTROL",
        "TRAIN_LOOPING_WITHOUT_DOCKING",
    }
)

# Power-grid risk codes earning the +20 grid stability bonus
_POWER_RISK_CODES: frozenset[str] = frozenset(
    {
        "POWER_DEFICIT_INFERRED",
        "FUEL_SUPPLY_DEFICIT",
        "GENERATOR_STARVED",
        "GENERATOR_DISCONNECTED",
        "GENERATOR_ISOLATED_BURNING_FUEL",
        "FACTORY_UNPOWERED",
    }
)

# Known Satisfactory byproducts that frequently jam multi-output recipes
_KNOWN_BYPRODUCT_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_HeavyOilResidue_C",
        "Desc_PolymerResin_C",
        "Desc_Water_C",
        "Desc_Silica_C",
        "Desc_SulfuricAcid_C",
        "Desc_NuclearWaste_C",
        "Desc_PlutoniumWaste_C",
        "Desc_DarkMatter_C",
        "Desc_CompactedCoal_C",
    }
)

_KNOWN_BYPRODUCT_NAMES: tuple[str, ...] = (
    "heavy oil residue",
    "polymer resin",
    "water",
    "silica",
    "sulfuric acid",
    "uranium waste",
    "plutonium waste",
    "nuclear waste",
    "dark matter residue",
)

# Train alert code severity for upstream root-cause preference (lower = stronger root cause)
_TRAIN_CODE_PRIORITY: dict[str, int] = {
    "MISSING_RAILROAD_SWITCH_CONTROL": 0,
    "DERAILED": 0,
    "STALLED": 1,
    "TRAIN_LOOPING_WITHOUT_DOCKING": 2,
    "UNREACHABLE_STOP": 2,
    "SELF_DRIVING_DISABLED": 3,
    "FLIPPED_PLATFORM_MODE": 4,
    "CAR_BAY_MISMATCH": 5,
    "THROUGHPUT_SHORTFALL": 6,
    "MISSING_NONE_FILTER": 7,
    "BACKTRACKING_LOOP": 8,
    "NOOP_STOP": 9,
}

# Factory alert code preference for upstream root-cause selection
_FACTORY_CODE_PRIORITY: dict[str, int] = {
    "FACTORY_UNPOWERED": 0,
    "MK1_PIPE_BOTTLENECK": 1,
    "HEADLIFT_DEFICIT": 2,
    "FLUID_MANIFOLD_SLOSHING": 3,
    "FACTORY_STARVING": 4,
    "FACTORY_BACK_PRESSURED": 5,
    "FACTORY_CRITICAL": 6,
    "FACTORY_DEGRADED": 7,
    "FACTORY_WARNING": 8,
}

# Fuel family mapping for matching GENERATOR_STARVED to FUEL_SUPPLY_DEFICIT on the same circuit
_FUEL_ITEM_TO_GEN_FAMILIES: dict[str, tuple[str, ...]] = {
    "Desc_LiquidFuel_C": ("fuel",),
    "Desc_LiquidTurboFuel_C": ("fuel",),
    "Desc_TurboFuel_C": ("fuel",),
    "Desc_RocketFuel_C": ("fuel",),
    "Desc_IonizedFuel_C": ("fuel",),
    "Desc_LiquidBiofuel_C": ("fuel",),
    "Desc_Coal_C": ("coal",),
    "Desc_CompactedCoal_C": ("coal",),
    "Desc_PetroleumCoke_C": ("coal",),
    "Desc_NuclearFuelRod_C": ("nuclear",),
    "Desc_PlutoniumFuelRod_C": ("nuclear",),
    "Desc_FicsoniumFuelRod_C": ("nuclear",),
    "Desc_Biofuel_C": ("biomass",),
    "Desc_GenericBiomass_C": ("biomass",),
    "Desc_Wood_C": ("biomass",),
    "Desc_Leaves_C": ("biomass",),
}


# Raw / locally extracted resources that are not globally matched via Tier 3
# (only matched when an explicit macro_graph edge or train route links them)
_RAW_LOCAL_RESOURCES: frozenset[str] = frozenset(
    {
        "Desc_OreIron_C",
        "Desc_OreCopper_C",
        "Desc_Coal_C",
        "Desc_Stone_C",
        "Desc_OreGold_C",
        "Desc_RawQuartz_C",
        "Desc_Sulfur_C",
        "Desc_OreBauxite_C",
        "Desc_OreUranium_C",
        "Desc_SAM_C",
        "Desc_LiquidOil_C",
        "Desc_Water_C",
        "Desc_NitrogenGas_C",
        "Desc_Wood_C",
        "Desc_Leaves_C",
        "Desc_Mycelia_C",
        "Desc_HeavyOilResidue_C",
    }
)


def _sanitize_text(text: str) -> str:
    """Replace any stray em-dashes with ASCII hyphens."""
    return text.replace("\u2014", " - ")


def _extract_factories(factories_res: Any | None) -> dict[str, Any]:
    """Return factory_id -> FactoryDetail/FactorySummary from any supported container."""
    result: dict[str, Any] = {}
    if factories_res is None:
        return result

    candidates: list[Any] = []
    if isinstance(factories_res, dict):
        candidates = list(factories_res.values())
    elif isinstance(factories_res, (list, tuple)):
        candidates = list(factories_res)
    else:
        for attr in ("all_factories", "factories", "summaries"):
            val = getattr(factories_res, attr, None)
            if val:
                candidates = list(val)
                break

    for fac in candidates:
        fid = getattr(fac, "factory_id", None)
        if fid:
            result[str(fid)] = fac
    return result


def _extract_trains_and_stations(
    trains_res: Any | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, list[Any]]]:
    """Return (train_by_id, train_by_name, station_by_key, trains_by_station_id)."""
    train_by_id: dict[str, Any] = {}
    train_by_name: dict[str, Any] = {}
    station_by_key: dict[str, Any] = {}
    trains_by_station: dict[str, list[Any]] = defaultdict(list)

    if trains_res is None:
        return train_by_id, train_by_name, station_by_key, trains_by_station

    stations = getattr(trains_res, "stations", None) or []
    for st in stations:
        sid = getattr(st, "station_id", None)
        aid = getattr(st, "actor_id", None)
        ipath = getattr(st, "identifier_path", None)
        if sid:
            station_by_key[str(sid)] = st
        if aid:
            station_by_key[str(aid)] = st
        if ipath:
            station_by_key[str(ipath)] = st

    trains = getattr(trains_res, "trains", None) or []
    for tr in trains:
        tid = getattr(tr, "train_id", None)
        tname = getattr(tr, "name", None)
        if tid:
            train_by_id[str(tid)] = tr
        if tname:
            train_by_name[str(tname)] = tr
        seen_sids: set[str] = set()
        for stop in getattr(tr, "stops", None) or []:
            sid = getattr(stop, "station_id", None)
            if sid and sid not in seen_sids:
                seen_sids.add(sid)
                trains_by_station[str(sid)].append(tr)

    return train_by_id, train_by_name, station_by_key, trains_by_station


def _is_backpressure_alert(alert: AlertItem) -> bool:
    if alert.code == "FACTORY_BACK_PRESSURED":
        return True
    if alert.category == "factory":
        text = f"{alert.title} {alert.detail}".lower()
        if "back-pressured" in text or "back_pressured" in text or "backpressured" in text:
            return True
    return False


def _detect_byproduct_jam(alert: AlertItem, fac: Any | None) -> tuple[bool, str]:
    """Return (is_byproduct_jam, explanation) for a back-pressured factory alert."""
    # Layer 1: Inspect back-pressured machines for multi-output recipes
    if fac is not None:
        machines = list(getattr(fac, "machines", None) or [])
        bp_machines = [
            m for m in machines if getattr(m, "health_status", "") == "back_pressured"
        ]
        for m in bp_machines:
            out_inv = list(getattr(m, "output_inventory", None) or [])
            if len(out_inv) >= 2:
                full_entries = [
                    e for e in out_inv if e.fill_pct is not None and e.fill_pct >= 90.0
                ]
                not_full_entries = [
                    e for e in out_inv if e.fill_pct is None or e.fill_pct < 85.0
                ]
                byproduct_full = [
                    e
                    for e in full_entries
                    if (
                        e.item_class in _KNOWN_BYPRODUCT_CLASSES
                        or any(bn in e.display_name.lower() for bn in _KNOWN_BYPRODUCT_NAMES)
                    )
                ]
                if full_entries and (not_full_entries or byproduct_full):
                    jam_entry = byproduct_full[0] if byproduct_full else full_entries[0]
                    blocked_names = [
                        e.display_name
                        for e in out_inv
                        if e.item_class != jam_entry.item_class
                    ]
                    blocked_str = ", ".join(blocked_names) if blocked_names else "main product"
                    recipe_label = getattr(m, "recipe_name", None) or getattr(
                        m, "building_name", "multi-output machine"
                    )
                    return (
                        True,
                        (
                            f"Actionable back-pressure: multi-output recipe ({recipe_label}) "
                            f"is jammed by backed-up byproduct {jam_entry.display_name}, "
                            f"blocking {blocked_str}."
                        ),
                    )

        # Check factory-level outputs when machine details are omitted (e.g. FactorySummary)
        fac_outputs = list(getattr(fac, "outputs", None) or [])
        if len(fac_outputs) >= 2 and alert.highlight_item_class:
            hl_cls = alert.highlight_item_class
            hl_name = alert.highlight_item_name or hl_cls
            if hl_cls in _KNOWN_BYPRODUCT_CLASSES or any(
                bn in hl_name.lower() for bn in _KNOWN_BYPRODUCT_NAMES
            ):
                other_outputs = [
                    o.display_name for o in fac_outputs if o.item_class != hl_cls
                ]
                if other_outputs:
                    return (
                        True,
                        (
                            f"Actionable back-pressure: multi-output factory is jammed by "
                            f"byproduct {hl_name}, blocking {', '.join(other_outputs[:2])}."
                        ),
                    )

    # Layer 2: Explicit alert metadata / text fallback for synthetic or summary-only inputs
    text = f"{alert.title} {alert.detail} {alert.diagnosis or ''}".lower()
    explicit_jam = (
        "byproduct" in text
        or "multi-output" in text
        or "multi output" in text
        or "jammed" in text
        or "blocking main" in text
    )
    if explicit_jam:
        item_label = alert.highlight_item_name or alert.highlight_item_class or "byproduct"
        return (
            True,
            (
                f"Actionable back-pressure: multi-output byproduct jam on {item_label} "
                "is blocking main production."
            ),
        )

    # Heavy Oil Residue / Polymer Resin / Nuclear Waste are classic refinery/reactor byproducts
    if alert.highlight_item_class in (
        "Desc_HeavyOilResidue_C",
        "Desc_PolymerResin_C",
        "Desc_NuclearWaste_C",
        "Desc_PlutoniumWaste_C",
    ):
        item_label = alert.highlight_item_name or alert.highlight_item_class
        return (
            True,
            (
                f"Actionable back-pressure: byproduct {item_label} buffer is full "
                "and risks stalling multi-output production."
            ),
        )

    return False, ""


def _format_rate_compact(value: float) -> str:
    rounded = round(float(value), 1)
    if abs(rounded - round(rounded)) < 0.05:
        return f"{int(round(rounded))}"
    return f"{rounded:.1f}"


def _format_overbuild_summary(plan_fac: Any) -> str:
    output_comps = list(getattr(plan_fac, "output_comparisons", None) or [])
    if output_comps:
        parts: list[str] = []
        for oc in output_comps[:3]:
            actual_str = _format_rate_compact(getattr(oc, "actual_per_min", 0.0))
            target_str = _format_rate_compact(getattr(oc, "target_per_min", 0.0))
            parts.append(f"{oc.item_name} {actual_str}/{target_str} /min")
        if len(output_comps) > 3:
            parts.append(f"+{len(output_comps) - 3} more")
        detail_str = ", ".join(parts)
        return (
            "Expected overbuild: factory is meeting >=100% of all planned output targets "
            f"({detail_str}); idle/starving extra machines are overbuilt capacity."
        )
    primary_name = getattr(plan_fac, "primary_item_name", None)
    if primary_name:
        actual_str = _format_rate_compact(getattr(plan_fac, "actual_per_min", 0.0))
        target_str = _format_rate_compact(getattr(plan_fac, "target_per_min", 0.0))
        return (
            "Expected overbuild: factory is meeting >=100% of all planned output targets "
            f"({primary_name} {actual_str}/{target_str} /min); idle/starving extra machines "
            "are overbuilt capacity."
        )
    return (
        "Expected overbuild: factory is meeting >=100% of all planned output targets; "
        "idle/starving extra machines are overbuilt capacity."
    )


def _build_starving_consumer_index(
    alerts: list[AlertItem],
    fac_by_id: dict[str, Any],
    *,
    overbuild_ok_by_fid: dict[str, Any] | None = None,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Return (item_class -> non-legacy starving factory_ids, lower_item_name -> factory_ids)."""
    by_class: dict[str, set[str]] = defaultdict(set)
    by_name: dict[str, set[str]] = defaultdict(set)
    alerted_fids: set[str] = set()
    overbuild_ok = overbuild_ok_by_fid or {}

    for a in alerts:
        if a.category != "factory" or a.code != "FACTORY_STARVING":
            continue
        fid = a.related_factory_id or a.entity_id
        if not fid or fid in overbuild_ok:
            continue
        fac = fac_by_id.get(fid)
        if a.is_legacy or (fac is not None and bool(getattr(fac, "is_legacy", False))):
            continue
        alerted_fids.add(fid)
        if a.highlight_item_class:
            by_class[a.highlight_item_class].add(fid)
        if a.highlight_item_name:
            by_name[a.highlight_item_name.lower()].add(fid)

    # Also scan factories_res directly for non-legacy factories with starving machines
    # that did not already specify a highlight item in alerts_res
    for fid, fac in fac_by_id.items():
        if fid in alerted_fids or fid in overbuild_ok or bool(getattr(fac, "is_legacy", False)):
            continue
        for m in getattr(fac, "machines", None) or []:
            if getattr(m, "health_status", "") != "starving":
                continue
            for entry in getattr(m, "input_inventory", None) or []:
                if entry.fill_pct is not None and entry.fill_pct < 25.0:
                    by_class[entry.item_class].add(fid)
                    by_name[entry.display_name.lower()].add(fid)

    return by_class, by_name


def _detect_starving_downstream_for_backpressure(
    alert: AlertItem,
    fac: Any | None,
    *,
    starving_by_class: dict[str, set[str]],
    starving_by_name: dict[str, set[str]],
    macro_edges_by_source: dict[str, list[Any]],
    fac_by_id: dict[str, Any],
) -> tuple[bool, str]:
    """Return (has_starving_downstream, explanation) for a back-pressured factory."""
    fid = alert.related_factory_id or alert.entity_id or ""
    matched_consumers: list[tuple[str, str]] = []  # (consumer_fid, item_label)
    seen_pairs: set[tuple[str, str]] = set()

    def _add_match(consumer_fid: str, item_label: str) -> None:
        if consumer_fid == fid:
            return
        pair = (consumer_fid, item_label)
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            matched_consumers.append(pair)

    # 1. Explicit outgoing macro_graph edges from this factory to a starving non-legacy consumer
    outgoing_edges = macro_edges_by_source.get(fid, [])
    for edge in outgoing_edges:
        tgt = getattr(edge, "target", None)
        ic = getattr(edge, "item_class", None)
        iname = getattr(edge, "item_name", None) or ic or "item"
        if not tgt or tgt == fid:
            continue
        if ic and tgt in starving_by_class.get(ic, set()):
            _add_match(tgt, str(iname))
        elif iname and tgt in starving_by_name.get(str(iname).lower(), set()):
            _add_match(tgt, str(iname))

    # 2. Check the specific backed-up item (highlight_item_class / highlight_item_name)
    hl_cls = alert.highlight_item_class
    hl_name = alert.highlight_item_name
    if hl_cls:
        for consumer_fid in sorted(starving_by_class.get(hl_cls, set())):
            _add_match(consumer_fid, hl_name or hl_cls)
    elif hl_name:
        for consumer_fid in sorted(starving_by_name.get(hl_name.lower(), set())):
            _add_match(consumer_fid, hl_name)

    # 3. Fallback when highlight_item_class is absent and no macro edges: check factory outputs
    if not matched_consumers and not outgoing_edges and not hl_cls and fac is not None:
        for out_ir in getattr(fac, "outputs", None) or []:
            for consumer_fid in sorted(starving_by_class.get(out_ir.item_class, set())):
                _add_match(consumer_fid, out_ir.display_name)

    if not matched_consumers:
        return False, ""

    names: list[str] = []
    items: list[str] = []
    for cfid, item_lbl in matched_consumers[:3]:
        cfac = fac_by_id.get(cfid)
        names.append(getattr(cfac, "name", cfid) if cfac is not None else cfid)
        if item_lbl not in items:
            items.append(item_lbl)
    more_txt = f" (+{len(matched_consumers) - 3} more)" if len(matched_consumers) > 3 else ""
    return (
        True,
        (
            f"Actionable back-pressure: downstream consumer(s) {', '.join(names)}{more_txt} "
            f"are starving for {', '.join(items)} while this factory's output buffer is full."
        ),
    )


def _classify_alert(
    alert: AlertItem,
    *,
    fac_by_id: dict[str, Any],
    starving_by_class: dict[str, set[str]],
    starving_by_name: dict[str, set[str]],
    macro_edges_by_source: dict[str, list[Any]],
    overbuild_ok_by_fid: dict[str, Any] | None = None,
) -> tuple[TriageBucket, str]:
    """Classify a single alert into (bucket, classification_note)."""
    # 1. Back-pressured factory alerts (checked before generic severity == "info" rule)
    if _is_backpressure_alert(alert):
        fid = alert.related_factory_id or alert.entity_id
        fac = fac_by_id.get(fid) if fid else None

        is_jam, jam_note = _detect_byproduct_jam(alert, fac)
        if is_jam:
            return "action_required", jam_note

        has_starving_down, down_note = _detect_starving_downstream_for_backpressure(
            alert,
            fac,
            starving_by_class=starving_by_class,
            starving_by_name=starving_by_name,
            macro_edges_by_source=macro_edges_by_source,
            fac_by_id=fac_by_id,
        )
        if has_starving_down:
            return "action_required", down_note

        item_lbl = alert.highlight_item_name or "output"
        return (
            "expected_backpressure",
            (
                f"Expected back-pressure: {item_lbl} output buffer is full with no "
                "starving non-legacy downstream consumers and no multi-output byproduct jam."
            ),
        )

    # 2. Plan-aware overbuild downgrade for factory starvation/degradation alerts ONLY
    # Critical fluid, power, and train/rail alerts are strictly excluded.
    if (
        overbuild_ok_by_fid
        and alert.category == "factory"
        and alert.code in _OVERBUILD_ELIGIBLE_CODES
        and alert.code not in _OVERBUILD_NEVER_DOWNGRADE_CODES
    ):
        fid = alert.related_factory_id or alert.entity_id
        if fid and str(fid) in overbuild_ok_by_fid:
            plan_fac = overbuild_ok_by_fid[str(fid)]
            return "expected_overbuild", _format_overbuild_summary(plan_fac)

    # 3. Rail signal hygiene -> advisory (except UNREACHABLE_STOP and MISSING_RAILROAD_SWITCH_CONTROL)
    if alert.category == "rail":
        if alert.code in ("UNREACHABLE_STOP", "MISSING_RAILROAD_SWITCH_CONTROL"):
            return "action_required", ""
        return "advisory", ""

    # 4. Info-severity alerts -> advisory (unless critical power/train code;
    # minor <=5 MW POWER_DEFICIT_INFERRED with severity="info" routes to advisory)
    if alert.severity == "info":
        if (
            alert.category in ("power", "train")
            and alert.code in _CRITICAL_POWER_TRAIN_CODES
            and alert.code != "POWER_DEFICIT_INFERRED"
        ):
            return "action_required", ""
        return "advisory", ""

    # 5. Everything else is action_required
    return "action_required", ""


def _generator_family(alert: AlertItem) -> str | None:
    """Infer generator fuel family from GENERATOR_STARVED entity_id or title."""
    combined = f"{alert.entity_id or ''} {alert.title}".lower()
    if "generatorfuel" in combined or "fuel-powered" in combined or "fuel generator" in combined:
        return "fuel"
    if "generatorcoal" in combined or "coal-powered" in combined or "coal generator" in combined:
        return "coal"
    if "generatornuclear" in combined or "nuclear" in combined:
        return "nuclear"
    if "generatorbiomass" in combined or "biomass" in combined:
        return "biomass"
    return None


def _entity_display_name(
    alert: AlertItem,
    fac_by_id: dict[str, Any],
    train_by_id: dict[str, Any],
) -> str | None:
    fid = alert.related_factory_id or (alert.entity_id if alert.entity_type == "factory" else None)
    if fid and fid in fac_by_id:
        return str(getattr(fac_by_id[fid], "name", fid))
    tid = alert.related_train_id or (alert.entity_id if alert.entity_type == "train" else None)
    if tid and tid in train_by_id:
        return str(getattr(train_by_id[tid], "name", tid))
    if alert.entity_type == "generator" and alert.entity_id:
        short_id = alert.entity_id.rsplit("_", 1)[-1]
        base_label = (
            alert.title.replace(" inactive or out of fuel", "")
            .replace(" disconnected from grid", "")
            .strip()
        )
        if short_id.isdigit():
            return f"{base_label} (#{short_id})" if base_label else f"#{short_id}"
        return base_label or alert.entity_id
    if ":" in alert.title:
        return alert.title.split(":", 1)[0].strip()
    return alert.entity_id


def _select_best_factory_alert(alerts: list[AlertItem], exclude_fp: str) -> AlertItem | None:
    cands = [a for a in alerts if a.fingerprint != exclude_fp]
    if not cands:
        return None
    cands.sort(
        key=lambda a: (
            _FACTORY_CODE_PRIORITY.get(a.code, 99),
            _SEVERITY_RANK.get(a.severity, 9),
            a.fingerprint,
        )
    )
    return cands[0]


def _select_best_train_alert(alerts: list[AlertItem], exclude_fp: str) -> AlertItem | None:
    cands = [a for a in alerts if a.fingerprint != exclude_fp]
    if not cands:
        return None
    cands.sort(
        key=lambda a: (
            _TRAIN_CODE_PRIORITY.get(a.code, 99),
            _SEVERITY_RANK.get(a.severity, 9),
            a.fingerprint,
        )
    )
    return cands[0]


def _creates_cycle(child_fp: str, candidate_parent_fp: str, parent_map: dict[str, str]) -> bool:
    """Return True if assigning parent_map[child_fp] = candidate_parent_fp forms a cycle."""
    if child_fp == candidate_parent_fp:
        return True
    cur: str | None = candidate_parent_fp
    visited: set[str] = {child_fp}
    while cur is not None:
        if cur in visited:
            return True
        visited.add(cur)
        cur = parent_map.get(cur)
    return False


def _find_root(fp: str, parent_map: dict[str, str]) -> str:
    """Follow parent pointers to the ultimate root incident with cycle protection."""
    cur = fp
    visited: set[str] = set()
    while cur in parent_map and cur not in visited:
        visited.add(cur)
        cur = parent_map[cur]
    return cur


def _collapse_action_required(
    action_alerts: list[AlertItem],
    *,
    fac_by_id: dict[str, Any],
    train_by_id: dict[str, Any],
    train_by_name: dict[str, Any],
    station_by_key: dict[str, Any],
    trains_by_station: dict[str, list[Any]],
    macro_edges_by_target: dict[str, list[Any]],
    balance_res: Any | None,
    machine_to_factory: dict[str, str] | None = None,
    missing_switch_controls: list[MissingSwitchControlDetail] | None = None,
    switch_direct_factory_ids: dict[str, set[str]] | None = None,
) -> tuple[list[AlertItem], dict[str, list[AlertItem]]]:
    """Collapse downstream alerts onto upstream root-cause alerts.

    Returns (root_alerts, root_fp -> collapsed_child_alerts).
    Every alert in `action_alerts` appears either in `root_alerts` or in exactly
    one `collapsed_child_alerts` list (strict conservation, zero cycles).
    """
    action_by_fp: dict[str, AlertItem] = {a.fingerprint: a for a in action_alerts}
    machine_to_factory = machine_to_factory or {}

    # Index action_required alerts by entity
    fac_alerts_by_id: dict[str, list[AlertItem]] = defaultdict(list)
    fluid_roots_by_factory: dict[str, list[AlertItem]] = defaultdict(list)
    iso_gen_by_factory: dict[str, AlertItem] = {}
    iso_gen_by_dead_circuit: dict[int, AlertItem] = {}
    iso_gen_alerts: list[AlertItem] = []
    train_alerts_by_id: dict[str, list[AlertItem]] = defaultdict(list)
    power_deficit_by_circuit: dict[int, AlertItem] = {}
    fuel_deficit_by_circuit: dict[int, list[AlertItem]] = defaultdict(list)
    switch_alert_by_id: dict[str, AlertItem] = {}

    for a in action_alerts:
        if a.code == "MISSING_RAILROAD_SWITCH_CONTROL":
            if a.entity_id:
                switch_alert_by_id[a.entity_id] = a
            continue
        if a.category == "factory":
            fid = a.related_factory_id or a.entity_id
            if fid:
                fac_alerts_by_id[fid].append(a)
                if a.code in _FLUID_ROOT_CAUSE_CODES:
                    fluid_roots_by_factory[fid].append(a)
        elif a.category == "train":
            tid = a.related_train_id or a.entity_id
            if tid:
                train_alerts_by_id[tid].append(a)
        elif a.category == "power":
            if a.code == "GENERATOR_ISOLATED_BURNING_FUEL":
                iso_gen_alerts.append(a)
                if a.related_factory_id:
                    iso_gen_by_factory[a.related_factory_id] = a
                fb = a.fuel_budget_summary
                if fb is not None:
                    for dcid in fb.dead_circuit_ids:
                        iso_gen_by_dead_circuit[int(dcid)] = a
                elif a.related_circuit_id is not None:
                    iso_gen_by_dead_circuit[int(a.related_circuit_id)] = a
                continue
            cid = a.related_circuit_id
            if cid is None and a.entity_type == "power_circuit" and a.entity_id and a.entity_id.isdigit():
                cid = int(a.entity_id)
            if cid is not None:
                if a.code == "POWER_DEFICIT_INFERRED":
                    power_deficit_by_circuit[cid] = a
                elif a.code == "FUEL_SUPPLY_DEFICIT":
                    fuel_deficit_by_circuit[cid].append(a)

    # Index non-legacy producer factories by NET exported output item_class and display_name
    producers_by_class: dict[str, list[str]] = defaultdict(list)
    producers_by_name: dict[str, list[str]] = defaultdict(list)
    factories_with_outputs: set[str] = set()
    for fid, fac in fac_by_id.items():
        if bool(getattr(fac, "is_legacy", False)):
            continue
        fac_outs = list(getattr(fac, "outputs", None) or [])
        if fac_outs:
            factories_with_outputs.add(fid)
        for out_ir in fac_outs:
            producers_by_class[out_ir.item_class].append(fid)
            producers_by_name[out_ir.display_name.lower()].append(fid)

    # Fallback: index producers from balance_res.locations_by_item ONLY for factories
    # not already described by net outputs in factories_res (avoids treating internally
    # consumed intermediates/byproducts like local Water or Iron Ore as net exports)
    locations_by_item: dict[str, list[Any]] = (
        getattr(balance_res, "locations_by_item", None) or {}
    )
    for item_cls, locs in locations_by_item.items():
        for loc in locs:
            if getattr(loc, "kind", None) == "producer":
                lfid = getattr(loc, "factory_id", None)
                if not lfid or lfid in factories_with_outputs:
                    continue
                if lfid not in producers_by_class[item_cls]:
                    fac = fac_by_id.get(lfid)
                    if fac is None or not bool(getattr(fac, "is_legacy", False)):
                        producers_by_class[item_cls].append(lfid)

    parent_map: dict[str, str] = {}

    # Build missing-switch collapse indices:
    # - direct cut-off station factory takes priority over indirect trapped-train factory
    # - trapped trains collapse TRAIN_LOOPING_WITHOUT_DOCKING / STALLED onto the broken switch
    switch_direct_by_factory: dict[str, AlertItem] = {}
    switch_by_factory: dict[str, AlertItem] = {}
    switch_by_train: dict[str, AlertItem] = {}
    direct_fids_lookup = switch_direct_factory_ids or {}
    for sw in missing_switch_controls or []:
        sw_alert = switch_alert_by_id.get(sw.switch_id)
        if sw_alert is None:
            continue
        sw_direct = direct_fids_lookup.get(sw.switch_id, set())
        if not sw_direct and sw.cutoff_station_ids:
            for csid in sw.cutoff_station_ids:
                st = station_by_key.get(csid)
                pfid = getattr(st, "parent_factory_id", None) if st is not None else None
                if pfid:
                    sw_direct.add(str(pfid))
        for fid in sw.starved_factory_ids:
            if fid in sw_direct:
                switch_direct_by_factory.setdefault(fid, sw_alert)
            switch_by_factory.setdefault(fid, sw_alert)
        for tid in sw.trapped_train_ids:
            switch_by_train.setdefault(tid, sw_alert)

    # Deterministic iteration order for assigning parents
    ordered_alerts = sorted(
        action_alerts,
        key=lambda a: (_SEVERITY_RANK.get(a.severity, 9), a.category, a.code, a.fingerprint),
    )

    for alert in ordered_alerts:
        fp = alert.fingerprint

        # Case 0: Trapped trains (TRAIN_LOOPING_WITHOUT_DOCKING / STALLED) -> MISSING_RAILROAD_SWITCH_CONTROL
        if alert.category == "train" and alert.code in (
            "TRAIN_LOOPING_WITHOUT_DOCKING",
            "STALLED",
        ):
            tid_sw = alert.related_train_id or alert.entity_id
            if tid_sw and tid_sw in switch_by_train:
                cand_sw = switch_by_train[tid_sw]
                if not _creates_cycle(fp, cand_sw.fingerprint, parent_map):
                    parent_map[fp] = cand_sw.fingerprint
                    continue

        # Case 0b: Starved / degraded factories impacted by a broken diverging rail switch
        if alert.category == "factory" and alert.code in (
            "FACTORY_STARVING",
            "FACTORY_DEGRADED",
            "FACTORY_WARNING",
            "FACTORY_CRITICAL",
        ):
            fid_sw = alert.related_factory_id or alert.entity_id
            if fid_sw:
                cand_sw = switch_direct_by_factory.get(fid_sw) or switch_by_factory.get(fid_sw)
                if cand_sw is not None and not _creates_cycle(fp, cand_sw.fingerprint, parent_map):
                    parent_map[fp] = cand_sw.fingerprint
                    continue

        # Case A: FACTORY_UNPOWERED -> circuit POWER_DEFICIT_INFERRED
        if alert.category == "factory" and alert.code == "FACTORY_UNPOWERED":
            cid = alert.related_circuit_id
            if cid is not None and cid in power_deficit_by_circuit:
                cand = power_deficit_by_circuit[cid]
                if not _creates_cycle(fp, cand.fingerprint, parent_map):
                    parent_map[fp] = cand.fingerprint
            continue

        # Case B: GENERATOR_STARVED -> same-circuit / same-site isolated generator fuel theft,
        # fluid sloshing/bottleneck root cause, circuit FUEL_SUPPLY_DEFICIT, or POWER_DEFICIT_INFERRED
        if alert.category == "power" and alert.code == "GENERATOR_STARVED":
            cid = alert.related_circuit_id
            # 1. Dead-circuit generator already covered by GENERATOR_ISOLATED_BURNING_FUEL
            if cid is not None and cid in iso_gen_by_dead_circuit:
                cand = iso_gen_by_dead_circuit[cid]
                if not _creates_cycle(fp, cand.fingerprint, parent_map):
                    parent_map[fp] = cand.fingerprint
                    continue
            # 2. Starved main-grid generator in a factory with isolated fuel-stealing generators or fluid sloshing
            gen_fid = machine_to_factory.get(alert.entity_id or "") or alert.related_factory_id
            if gen_fid:
                if gen_fid in iso_gen_by_factory:
                    cand = iso_gen_by_factory[gen_fid]
                    fb = cand.fuel_budget_summary
                    if fb is None or fb.shared_pipe_network_ids:
                        if not _creates_cycle(fp, cand.fingerprint, parent_map):
                            parent_map[fp] = cand.fingerprint
                            continue
                if gen_fid in fluid_roots_by_factory:
                    cand_fluid = _select_best_factory_alert(fluid_roots_by_factory[gen_fid], fp)
                    if cand_fluid is not None and not _creates_cycle(
                        fp, cand_fluid.fingerprint, parent_map
                    ):
                        parent_map[fp] = cand_fluid.fingerprint
                        continue
            # 3. Existing circuit FUEL_SUPPLY_DEFICIT / POWER_DEFICIT_INFERRED collapse
            if cid is not None:
                gen_fam = _generator_family(alert)
                matched_fuel: AlertItem | None = None
                for fuel_alert in fuel_deficit_by_circuit.get(cid, []):
                    f_cls = fuel_alert.highlight_item_class or ""
                    families = _FUEL_ITEM_TO_GEN_FAMILIES.get(f_cls, ())
                    if gen_fam is None or not families or gen_fam in families:
                        matched_fuel = fuel_alert
                        break
                if matched_fuel is not None and not _creates_cycle(
                    fp, matched_fuel.fingerprint, parent_map
                ):
                    parent_map[fp] = matched_fuel.fingerprint
                    continue
                if cid in power_deficit_by_circuit:
                    cand = power_deficit_by_circuit[cid]
                    if not _creates_cycle(fp, cand.fingerprint, parent_map):
                        parent_map[fp] = cand.fingerprint
            continue

        # Case B2: FUEL_SUPPLY_DEFICIT -> link onto isolated burning generator site stealing that fuel
        if alert.category == "power" and alert.code == "FUEL_SUPPLY_DEFICIT":
            f_name_l = (alert.highlight_item_name or "").lower()
            matching_iso = [
                ia
                for ia in iso_gen_alerts
                if ia.fuel_budget_summary is not None
                and ia.fuel_budget_summary.shared_pipe_network_ids
                and ia.fuel_budget_summary.starved_main_grid_gens > 0
                and (
                    not f_name_l
                    or ia.fuel_budget_summary.fuel_item_name.lower() == f_name_l
                    or f_name_l in ia.fuel_budget_summary.fuel_item_name.lower()
                )
            ]
            if matching_iso:
                matching_iso.sort(
                    key=lambda ia: (
                        -(ia.fuel_budget_summary.wasted_fuel_per_min if ia.fuel_budget_summary else 0.0),
                        ia.fingerprint,
                    )
                )
                cand = matching_iso[0]
                if not _creates_cycle(fp, cand.fingerprint, parent_map):
                    parent_map[fp] = cand.fingerprint
            continue

        # Case B3: Same-factory FACTORY_DEGRADED / FACTORY_WARNING / FACTORY_CRITICAL -> fluid root cause
        if (
            alert.category == "factory"
            and alert.code in ("FACTORY_DEGRADED", "FACTORY_WARNING", "FACTORY_CRITICAL")
        ):
            fid_deg = alert.related_factory_id or alert.entity_id
            if fid_deg and fid_deg in fluid_roots_by_factory:
                cand_fluid = _select_best_factory_alert(fluid_roots_by_factory[fid_deg], fp)
                if cand_fluid is not None and not _creates_cycle(
                    fp, cand_fluid.fingerprint, parent_map
                ):
                    parent_map[fp] = cand_fluid.fingerprint
            continue

        # Case C: Starving factory -> same-factory fluid root cause, upstream producer factory, or delivering train
        if alert.category != "factory" or alert.code != "FACTORY_STARVING":
            continue

        fid = alert.related_factory_id or alert.entity_id
        if not fid:
            continue

        # Same-factory fluid root cause (sloshing / Mk.1 bottleneck / headlift) directly explains FACTORY_STARVING
        if fid in fluid_roots_by_factory:
            cand_fluid = _select_best_factory_alert(fluid_roots_by_factory[fid], fp)
            if cand_fluid is not None and not _creates_cycle(
                fp, cand_fluid.fingerprint, parent_map
            ):
                parent_map[fp] = cand_fluid.fingerprint
                continue

        hl_cls = alert.highlight_item_class
        hl_name = alert.highlight_item_name
        hl_name_l = hl_name.lower() if hl_name else None

        # Candidate list: (tier, priority, fingerprint)
        # Lower (tier, priority) wins.
        candidates: list[tuple[int, int, str]] = []
        seen_cands: set[str] = set()

        def _add_candidate(tier: int, priority: int, cand_alert: AlertItem | None) -> None:
            if cand_alert is None or cand_alert.fingerprint == fp:
                return
            if cand_alert.fingerprint not in action_by_fp:
                return
            if cand_alert.fingerprint in seen_cands:
                return
            seen_cands.add(cand_alert.fingerprint)
            candidates.append((tier, priority, cand_alert.fingerprint))

        # Tier 1: Direct macro_graph edges feeding this factory with the missing item
        for edge in macro_edges_by_target.get(fid, []):
            e_cls = getattr(edge, "item_class", None)
            e_name = getattr(edge, "item_name", None)
            item_matches = (
                (hl_cls is not None and e_cls == hl_cls)
                or (hl_name_l is not None and e_name is not None and str(e_name).lower() == hl_name_l)
                or (hl_cls is None and hl_name_l is None)
            )
            if not item_matches:
                continue

            src_id = getattr(edge, "source", None)
            if src_id and src_id != fid and src_id in fac_alerts_by_id:
                up_fac_alert = _select_best_factory_alert(fac_alerts_by_id[src_id], fp)
                if up_fac_alert is not None:
                    prio = _FACTORY_CODE_PRIORITY.get(up_fac_alert.code, 50)
                    _add_candidate(1, prio, up_fac_alert)

            tname = getattr(edge, "train_name", None)
            if tname and tname in train_by_name:
                tr = train_by_name[tname]
                tr_id = getattr(tr, "train_id", None)
                if tr_id and tr_id in train_alerts_by_id:
                    up_tr_alert = _select_best_train_alert(train_alerts_by_id[tr_id], fp)
                    if up_tr_alert is not None:
                        t_prio = _TRAIN_CODE_PRIORITY.get(up_tr_alert.code, 50)
                        # Severe train faults rank right alongside upstream factory faults;
                        # softer train warnings (BACKTRACKING_LOOP / MISSING_NONE_FILTER) yield
                        # to an upstream starving/unpowered factory if both exist.
                        effective_prio = t_prio if t_prio <= 6 else 10 + t_prio
                        _add_candidate(1, effective_prio, up_tr_alert)

        # Tier 2: Direct delivering train via alert.related_train_id or serving stations in trains_res
        if alert.related_train_id and alert.related_train_id in train_alerts_by_id:
            up_tr_alert = _select_best_train_alert(train_alerts_by_id[alert.related_train_id], fp)
            if up_tr_alert is not None:
                _add_candidate(2, _TRAIN_CODE_PRIORITY.get(up_tr_alert.code, 50), up_tr_alert)

        fac = fac_by_id.get(fid)
        if fac is not None and (hl_cls or hl_name_l):
            st_refs = list(getattr(fac, "serving_stations", None) or []) + list(
                getattr(fac, "attached_station_ids", None) or []
            )
            seen_tr_ids: set[str] = set()
            for st_ref in st_refs:
                st = station_by_key.get(str(st_ref))
                if st is None:
                    continue
                for tr in trains_by_station.get(str(st.station_id), []):
                    tr_id = str(getattr(tr, "train_id", ""))
                    if not tr_id or tr_id in seen_tr_ids:
                        continue
                    seen_tr_ids.add(tr_id)
                    carries_item = any(
                        (hl_cls and getattr(c, "item_class", None) == hl_cls)
                        or (
                            hl_name_l
                            and getattr(c, "item_name", None)
                            and str(c.item_name).lower() == hl_name_l
                        )
                        for c in (getattr(tr, "car_capacities", None) or [])
                    ) or any(
                        (hl_cls and getattr(e, "item_class", None) == hl_cls)
                        or (
                            hl_name_l
                            and getattr(e, "display_name", None)
                            and str(e.display_name).lower() == hl_name_l
                        )
                        for v in (getattr(tr, "vehicles", None) or [])
                        for e in (getattr(v, "inventory", None) or [])
                    )
                    if not carries_item:
                        continue
                    if tr_id in train_alerts_by_id:
                        up_tr_alert = _select_best_train_alert(train_alerts_by_id[tr_id], fp)
                        if up_tr_alert is not None:
                            _add_candidate(
                                2, _TRAIN_CODE_PRIORITY.get(up_tr_alert.code, 50), up_tr_alert
                            )
                    # Trace train's loading stations -> upstream parent factory
                    for stop in getattr(tr, "stops", None) or []:
                        load_st = station_by_key.get(str(getattr(stop, "station_id", "")))
                        if load_st is None:
                            continue
                        p_fid = getattr(load_st, "parent_factory_id", None)
                        if p_fid and p_fid != fid and p_fid in fac_alerts_by_id:
                            has_load_bay = any(
                                getattr(p, "is_load_mode", None) is True
                                for p in (getattr(load_st, "platforms", None) or [])
                            )
                            if has_load_bay:
                                up_fac_alert = _select_best_factory_alert(
                                    fac_alerts_by_id[p_fid], fp
                                )
                                if up_fac_alert is not None:
                                    _add_candidate(
                                        2,
                                        _FACTORY_CODE_PRIORITY.get(up_fac_alert.code, 50),
                                        up_fac_alert,
                                    )

        # Tier 3: Upstream producer factory from factories_res / balance_res producing the missing item
        # Skip raw/local extracted resources (only matched via explicit macro_graph or train routes)
        producer_fids: list[str] = []
        if hl_cls and hl_cls not in _RAW_LOCAL_RESOURCES:
            producer_fids.extend(producers_by_class.get(hl_cls, []))
        elif hl_name_l and not hl_cls:
            producer_fids.extend(producers_by_name.get(hl_name_l, []))

        for up_fid in sorted(set(producer_fids)):
            if up_fid == fid or up_fid not in fac_alerts_by_id:
                continue
            up_fac_alert = _select_best_factory_alert(fac_alerts_by_id[up_fid], fp)
            if up_fac_alert is not None:
                # For Tier 3 (no explicit graph/train edge), ignore a back-pressure alert
                # on a completely different item than the missing one
                if (
                    up_fac_alert.code == "FACTORY_BACK_PRESSURED"
                    and hl_cls
                    and up_fac_alert.highlight_item_class
                    and up_fac_alert.highlight_item_class != hl_cls
                ):
                    continue
                _add_candidate(3, _FACTORY_CODE_PRIORITY.get(up_fac_alert.code, 50), up_fac_alert)

        if not candidates:
            continue

        candidates.sort(key=lambda item: (item[0], item[1], item[2]))
        for _tier, _prio, cand_fp in candidates:
            if not _creates_cycle(fp, cand_fp, parent_map):
                parent_map[fp] = cand_fp
                break

    # Resolve transitive chains onto surviving top-level root causes
    collapsed_by_root: dict[str, list[AlertItem]] = defaultdict(list)
    root_alerts: list[AlertItem] = []

    for alert in action_alerts:
        root_fp = _find_root(alert.fingerprint, parent_map)
        if root_fp == alert.fingerprint:
            root_alerts.append(alert)
        else:
            collapsed_by_root[root_fp].append(alert)

    return root_alerts, collapsed_by_root


def _matches_high_priority_plan(
    alert: AlertItem,
    plan_compare: Any | None,
    fac_by_id: dict[str, Any],
) -> tuple[bool, str]:
    """Return (matched, reason_label) if alert matches a high-priority Phase 4 plan target."""
    if plan_compare is None or not bool(getattr(plan_compare, "plan_loaded", False)):
        return False, ""

    phase = getattr(plan_compare, "phase", None)
    label = (
        f"Phase {phase} high-priority plan target"
        if phase is not None
        else "High-priority plan target"
    )

    def _is_high_priority(prio_str: Any) -> bool:
        val = str(prio_str or "").strip().lower()
        return val in ("high", "critical", "p0", "p1", "primary") or "high" in val

    fid = alert.related_factory_id or (alert.entity_id if alert.entity_type == "factory" else None)
    tid = alert.related_train_id or (alert.entity_id if alert.entity_type == "train" else None)

    # 1. Check plan factories
    for pf in getattr(plan_compare, "factories", None) or []:
        if not _is_high_priority(getattr(pf, "priority", "")):
            continue
        if fid and getattr(pf, "matched_factory_id", None) == fid:
            return True, label

    # 2. Check global targets against highlighted item or factory outputs
    fac = fac_by_id.get(fid) if fid else None
    fac_output_classes = {
        o.item_class for o in (getattr(fac, "outputs", None) or [])
    } if fac is not None else set()

    for gt in getattr(plan_compare, "global_targets", None) or []:
        if not _is_high_priority(getattr(gt, "priority", "")):
            continue
        gt_cls = getattr(gt, "item_class", None)
        if not gt_cls:
            continue
        if alert.highlight_item_class == gt_cls or gt_cls in fac_output_classes:
            return True, label

    # 3. Check plan trains with mismatch/missing status
    if tid:
        for pt in getattr(plan_compare, "trains", None) or []:
            if tid in (getattr(pt, "matched_train_ids", None) or []):
                if getattr(pt, "status", "matched") != "matched":
                    return True, label

    return False, ""


def _score_action_incident(
    alert: AlertItem,
    downstream_impacts: list[TriageDownstreamImpact],
    *,
    plan_compare: Any | None,
    fac_by_id: dict[str, Any],
) -> tuple[int, list[str]]:
    """Compute deterministic blast-radius priority score (0..100) and concise reasons."""
    score = 0
    reasons: list[str] = []

    # 1. Base severity
    base = _SEVERITY_BASE_SCORE.get(alert.severity, 12)
    score += base
    reasons.append(f"{alert.severity.capitalize()} severity")

    # 2. Downstream blast radius: min(30, downstream_count * 10)
    down_count = len(downstream_impacts)
    if down_count > 0:
        blast_bonus = min(30, down_count * 10)
        score += blast_bonus
        gen_only = all(d.code == "GENERATOR_STARVED" for d in downstream_impacts)
        fac_only = all(d.code.startswith("FACTORY_") for d in downstream_impacts)
        if gen_only:
            noun = "generator" if down_count == 1 else "generators"
            reasons.append(f"+{down_count} starved {noun} impacted")
        elif fac_only:
            noun = "factory" if down_count == 1 else "factories"
            reasons.append(f"+{down_count} downstream {noun} impacted")
        else:
            noun = "alert" if down_count == 1 else "alerts"
            reasons.append(f"+{down_count} downstream {noun} impacted")

    # 3. Power-grid risk bonus (+20)
    if alert.category == "power" or alert.code in _POWER_RISK_CODES:
        score += 20
        reasons.append("Power-grid stability risk")

    # 3b. Broken diverging rail switch root-cause priority (targets 75..90 when critical)
    if alert.code == "MISSING_RAILROAD_SWITCH_CONTROL":
        if alert.severity == "critical":
            score = min(90, max(75, score + 30))
            reasons.append("Broken diverging rail switch blocking active trains")
        else:
            score += 12
            reasons.append("Broken diverging rail switch")

    # 4. Phase 4 plan high-priority target bonus (+10)
    plan_hit, plan_reason = _matches_high_priority_plan(alert, plan_compare, fac_by_id)
    if plan_hit:
        score += 10
        reasons.append(plan_reason)

    # 5. Quick-fix availability bonus (+8)
    if alert.quick_fix_op is not None:
        score += 8
        reasons.append("1-click patch fix available")

    if alert.code == "MISSING_RAILROAD_SWITCH_CONTROL" and alert.severity == "critical":
        return max(75, min(90, score)), reasons

    return max(0, min(100, score)), reasons


def _build_root_cause_summary(
    alert: AlertItem,
    classification_note: str,
    downstream_impacts: list[TriageDownstreamImpact],
) -> str:
    parts: list[str] = []
    if classification_note:
        parts.append(classification_note)

    if downstream_impacts:
        gen_only = all(d.code == "GENERATOR_STARVED" for d in downstream_impacts)
        if gen_only:
            parts.append(
                f"Root cause starving {len(downstream_impacts)} generator(s) on this circuit."
            )
        else:
            sample_names: list[str] = []
            for d in downstream_impacts:
                name = d.entity_name or d.title
                if name not in sample_names:
                    sample_names.append(name)
                if len(sample_names) >= 3:
                    break
            extra = (
                f" (+{len(downstream_impacts) - len(sample_names)} more)"
                if len(downstream_impacts) > len(sample_names)
                else ""
            )
            parts.append(
                f"Root cause impacting {len(downstream_impacts)} downstream alert(s): "
                f"{', '.join(sample_names)}{extra}."
            )

    base_text = alert.diagnosis or alert.detail
    if base_text and base_text not in " ".join(parts):
        parts.append(base_text)

    return _sanitize_text(" ".join(parts).strip())


def build_triage(
    alerts_res: AlertListResponse,
    *,
    factories_res: Any | None = None,
    trains_res: Any | None = None,
    balance_res: Any | None = None,
    macro_graph: Any | None = None,
    power_res: Any | None = None,
    plan_compare: PlanCompareResponse | Any | None = None,
    missing_switch_controls: list[MissingSwitchControlDetail] | None = None,
    switch_direct_factory_ids: dict[str, set[str]] | None = None,
    hide_legacy: bool = True,
    include_muted: bool = False,
    plan_only: bool = False,
    play_duration_sec: int = 0,
    delta_play_sec: int | None = None,
    simulation_paused: bool = False,
) -> TriageResponse:
    """Classify, causally collapse, and score alerts into an actionable TriageResponse."""
    _ = power_res  # Reserved for future circuit-level enrichment; alerts already carry circuit IDs
    raw_alerts = list(alerts_res.alerts)
    fac_by_id = _extract_factories(factories_res)

    # Build lookup of plan-linked factories meeting >=100% of all planned outputs
    overbuild_ok_by_fid: dict[str, Any] = {}
    if plan_compare is not None and bool(getattr(plan_compare, "plan_loaded", False)):
        for pf in getattr(plan_compare, "factories", None) or []:
            mfid = getattr(pf, "matched_factory_id", None)
            if mfid and bool(getattr(pf, "all_outputs_on_target", False)):
                overbuild_ok_by_fid[str(mfid)] = pf

    if plan_only:
        plan_matched_ids: set[str] = set()
        if plan_compare is not None and bool(getattr(plan_compare, "plan_loaded", False)):
            for pf in getattr(plan_compare, "factories", None) or []:
                mfid = getattr(pf, "matched_factory_id", None)
                if mfid:
                    plan_matched_ids.add(str(mfid))
        fac_by_id = {
            fid: fac
            for fid, fac in fac_by_id.items()
            if (not bool(getattr(fac, "is_legacy", False)))
            and (
                bool(getattr(fac, "in_plan", False))
                or bool(getattr(fac, "linked_plan_id", None))
                or (fid in plan_matched_ids)
            )
        }
    train_by_id, train_by_name, station_by_key, trains_by_station = _extract_trains_and_stations(
        trains_res
    )

    macro_edges_by_source: dict[str, list[Any]] = defaultdict(list)
    macro_edges_by_target: dict[str, list[Any]] = defaultdict(list)
    if macro_graph is not None:
        for edge in getattr(macro_graph, "edges", None) or []:
            src = getattr(edge, "source", None)
            tgt = getattr(edge, "target", None)
            if src:
                macro_edges_by_source[str(src)].append(edge)
            if tgt:
                macro_edges_by_target[str(tgt)].append(edge)

    starving_by_class, starving_by_name = _build_starving_consumer_index(
        raw_alerts,
        fac_by_id,
        overbuild_ok_by_fid=overbuild_ok_by_fid,
    )

    # Step 1: 4-Bucket Classification
    action_alerts: list[AlertItem] = []
    expected_bp_alerts: list[AlertItem] = []
    expected_overbuild_alerts: list[AlertItem] = []
    advisory_alerts: list[AlertItem] = []
    notes_by_fp: dict[str, str] = {}

    for alert in raw_alerts:
        bucket, note = _classify_alert(
            alert,
            fac_by_id=fac_by_id,
            starving_by_class=starving_by_class,
            starving_by_name=starving_by_name,
            macro_edges_by_source=macro_edges_by_source,
            overbuild_ok_by_fid=overbuild_ok_by_fid,
        )
        notes_by_fp[alert.fingerprint] = note
        if bucket == "action_required":
            action_alerts.append(alert)
        elif bucket == "expected_backpressure":
            expected_bp_alerts.append(alert)
        elif bucket == "expected_overbuild":
            expected_overbuild_alerts.append(alert)
        else:
            advisory_alerts.append(alert)

    # Step 2: Causal Root-Cause Collapse within action_required
    m2f = dict(getattr(factories_res, "machine_to_factory", None) or {}) if factories_res is not None else {}
    root_alerts, collapsed_by_root = _collapse_action_required(
        action_alerts,
        fac_by_id=fac_by_id,
        train_by_id=train_by_id,
        train_by_name=train_by_name,
        station_by_key=station_by_key,
        trains_by_station=trains_by_station,
        macro_edges_by_target=macro_edges_by_target,
        balance_res=balance_res,
        machine_to_factory=m2f,
        missing_switch_controls=missing_switch_controls,
        switch_direct_factory_ids=switch_direct_factory_ids,
    )

    # Step 3: Score & Rank Top Fixes
    top_fixes: list[TriageIncident] = []
    total_collapsed = 0

    for alert in root_alerts:
        children = collapsed_by_root.get(alert.fingerprint, [])
        children_sorted = sorted(
            children,
            key=lambda c: (_SEVERITY_RANK.get(c.severity, 9), c.title, c.fingerprint),
        )
        impacts: list[TriageDownstreamImpact] = [
            TriageDownstreamImpact(
                fingerprint=c.fingerprint,
                title=_sanitize_text(c.title),
                code=c.code,
                severity=c.severity,
                entity_id=c.entity_id,
                entity_name=_entity_display_name(c, fac_by_id, train_by_id),
                missing_item=c.highlight_item_name or c.highlight_item_class,
                detail=_sanitize_text(c.detail),
            )
            for c in children_sorted
        ]
        total_collapsed += len(impacts)

        score, reasons = _score_action_incident(
            alert,
            impacts,
            plan_compare=plan_compare,
            fac_by_id=fac_by_id,
        )
        summary_text = _build_root_cause_summary(
            alert,
            notes_by_fp.get(alert.fingerprint, ""),
            impacts,
        )
        top_fixes.append(
            TriageIncident(
                rank=0,
                bucket="action_required",
                priority_score=score,
                score_reasons=reasons,
                alert=alert,
                downstream_count=len(impacts),
                downstream_impacts=impacts,
                root_cause_summary=summary_text,
            )
        )

    top_fixes.sort(
        key=lambda inc: (-inc.priority_score, -inc.downstream_count, inc.alert.title)
    )
    for idx, inc in enumerate(top_fixes, start=1):
        inc.rank = idx

    # Step 4: Build expected_backpressure bucket incidents
    expected_bp_incidents: list[TriageIncident] = []
    for alert in expected_bp_alerts:
        bp_score = 15 if alert.severity == "warning" else 8
        bp_reasons = [
            f"{alert.severity.capitalize()} severity",
            "Expected full-buffer back-pressure (no starving downstream)",
        ]
        expected_bp_incidents.append(
            TriageIncident(
                rank=0,
                bucket="expected_backpressure",
                priority_score=bp_score,
                score_reasons=bp_reasons,
                alert=alert,
                downstream_count=0,
                downstream_impacts=[],
                root_cause_summary=_sanitize_text(
                    notes_by_fp.get(alert.fingerprint) or alert.diagnosis or alert.detail
                ),
            )
        )
    expected_bp_incidents.sort(key=lambda inc: (-inc.priority_score, inc.alert.title))
    for idx, inc in enumerate(expected_bp_incidents, start=1):
        inc.rank = idx

    # Step 5: Build expected_overbuild bucket incidents
    expected_overbuild_incidents: list[TriageIncident] = []
    for alert in expected_overbuild_alerts:
        ob_score = 12 if alert.severity == "critical" else (10 if alert.severity == "warning" else 5)
        ob_reasons = [
            f"{alert.severity.capitalize()} severity",
            "Expected overbuild (all planned outputs on target)",
        ]
        expected_overbuild_incidents.append(
            TriageIncident(
                rank=0,
                bucket="expected_overbuild",
                priority_score=ob_score,
                score_reasons=ob_reasons,
                alert=alert,
                downstream_count=0,
                downstream_impacts=[],
                root_cause_summary=_sanitize_text(
                    notes_by_fp.get(alert.fingerprint) or alert.diagnosis or alert.detail
                ),
            )
        )
    expected_overbuild_incidents.sort(key=lambda inc: (-inc.priority_score, inc.alert.title))
    for idx, inc in enumerate(expected_overbuild_incidents, start=1):
        inc.rank = idx

    # Step 6: Build advisory bucket incidents
    advisory_incidents: list[TriageIncident] = []
    for alert in advisory_alerts:
        adv_score = 12 if alert.severity == "warning" else 5
        adv_reason = (
            "Rail signal hygiene advisory"
            if alert.category == "rail"
            else "Informational advisory"
        )
        advisory_incidents.append(
            TriageIncident(
                rank=0,
                bucket="advisory",
                priority_score=adv_score,
                score_reasons=[f"{alert.severity.capitalize()} severity", adv_reason],
                alert=alert,
                downstream_count=0,
                downstream_impacts=[],
                root_cause_summary=_sanitize_text(alert.diagnosis or alert.detail),
            )
        )
    advisory_incidents.sort(key=lambda inc: (-inc.priority_score, inc.alert.title))
    for idx, inc in enumerate(advisory_incidents, start=1):
        inc.rank = idx

    summary = TriageSummary(
        raw_alert_count=len(raw_alerts),
        action_required_count=len(top_fixes),
        collapsed_downstream_count=total_collapsed,
        expected_backpressure_count=len(expected_bp_incidents),
        expected_overbuild_count=len(expected_overbuild_incidents),
        advisory_count=len(advisory_incidents),
    )

    return TriageResponse(
        snapshot_id=alerts_res.snapshot_id,
        save_hash=alerts_res.save_hash,
        hide_legacy=hide_legacy,
        include_muted=include_muted,
        plan_only=plan_only,
        play_duration_sec=int(play_duration_sec),
        delta_play_sec=delta_play_sec,
        simulation_paused=bool(simulation_paused),
        summary=summary,
        top_fixes=top_fixes,
        expected_backpressure=expected_bp_incidents,
        expected_overbuild=expected_overbuild_incidents,
        advisory=advisory_incidents,
        missing_switch_controls=list(missing_switch_controls or []),
    )


def _format_play_duration(play_duration_sec: int) -> str:
    total_sec = max(0, int(play_duration_sec))
    hours = total_sec // 3600
    minutes = (total_sec % 3600) // 60
    return f"{hours}h {minutes:02d}m"


def _format_simulation_clock_line(triage: TriageResponse) -> str:
    dur_str = _format_play_duration(triage.play_duration_sec)
    if triage.delta_play_sec is None:
        return f"- **Simulation Clock:** {dur_str} (no prior snapshot)"
    sign = "+" if triage.delta_play_sec >= 0 else ""
    paused_suffix = ", SERVER PAUSED" if triage.simulation_paused else ""
    return (
        f"- **Simulation Clock:** {dur_str} "
        f"(delta {sign}{triage.delta_play_sec}s since prev save{paused_suffix})"
    )


def _format_stability_tag(alert: AlertItem) -> str:
    if alert.stability_state == "batch_wave":
        if (
            alert.efficiency_range_min is not None
            and alert.efficiency_range_max is not None
        ):
            return (
                f" [Batch Wave {int(round(alert.efficiency_range_min))}-"
                f"{int(round(alert.efficiency_range_max))}%]"
            )
        return " [Batch Wave]"
    if alert.stability_state == "oscillating":
        if (
            alert.active_snapshots_count is not None
            and alert.window_snapshots_count is not None
        ):
            return (
                f" [Oscillating {alert.active_snapshots_count}/"
                f"{alert.window_snapshots_count}]"
            )
        return " [Oscillating]"
    return ""


def render_triage_markdown(triage: TriageResponse) -> str:
    """Render a compact, LLM-ready Markdown triage brief with zero em-dashes."""
    s = triage.summary
    short_hash = triage.save_hash[:12] if triage.save_hash else "none"
    top_slice = triage.top_fixes[:10]

    lines: list[str] = [
        "# Satisfactory Factory Triage Brief",
        "",
        f"- **Snapshot:** #{triage.snapshot_id} (`{short_hash}`)",
        _format_simulation_clock_line(triage),
        (
            f"- **Filters:** `hide_legacy={triage.hide_legacy}`, "
            f"`include_muted={triage.include_muted}`, `plan_only={triage.plan_only}`"
        ),
        (
            f"- **Alert Reduction:** {s.raw_alert_count} raw -> "
            f"**{s.action_required_count} action_required** "
            f"(+{s.collapsed_downstream_count} collapsed downstream, "
            f"{s.expected_backpressure_count} expected_backpressure, "
            f"{s.expected_overbuild_count} expected_overbuild, "
            f"{s.advisory_count} advisory)"
        ),
        "",
        f"## Top Fixes (Showing {len(top_slice)} of {s.action_required_count})",
        "",
    ]

    if not top_slice:
        lines.append("No action-required fixes detected.")
        lines.append("")
    else:
        for inc in top_slice:
            a = inc.alert
            reasons_txt = ", ".join(inc.score_reasons) if inc.score_reasons else "None"
            stab_tag = _format_stability_tag(a)
            lines.append(
                f"### #{inc.rank}. [{inc.priority_score}/100 | {a.severity.upper()} | {a.category}] "
                f"{_sanitize_text(a.title)}{stab_tag}"
            )
            lines.append(f"- **Code:** `{a.code}` | **Score Reasons:** {_sanitize_text(reasons_txt)}")
            if inc.root_cause_summary:
                lines.append(f"- **Summary:** {_sanitize_text(inc.root_cause_summary)}")
            if a.diagnosis and _sanitize_text(a.diagnosis) not in _sanitize_text(
                inc.root_cause_summary
            ):
                lines.append(f"- **Diagnosis:** {_sanitize_text(a.diagnosis)}")

            if a.manifold_heat_strip:
                strip_items = a.manifold_heat_strip
                if len(strip_items) > 10:
                    head = "".join(f"[{h.efficiency_pct:.0f}]" for h in strip_items[:3])
                    tail = "".join(f"[{h.efficiency_pct:.0f}]" for h in strip_items[-6:])
                    strip_txt = f"{head}...{tail} ({len(strip_items)} hops)"
                else:
                    strip_txt = "".join(f"[{h.efficiency_pct:.0f}]" for h in strip_items)
                lines.append(f"- **Manifold Heat Strip:** `{strip_txt}`")

            if a.fuel_budget_summary is not None:
                fb = a.fuel_budget_summary
                lines.append(
                    f"- **Fuel Budget:** {fb.max_fuel_per_min:.0f} {fb.fuel_item_name}/min "
                    f"({fb.max_supported_gens} supported vs {fb.total_built_gens} built, "
                    f"{fb.excess_gens} excess) -> Dismantle/unpipe {fb.dismantle_count}, "
                    f"wire {fb.wire_count} (wasting {fb.wasted_fuel_per_min:.1f}/min, "
                    f"{fb.wasted_capacity_mw:.0f} MW)"
                )

            if inc.downstream_count > 0:
                unlocked_labels: list[str] = []
                for imp in inc.downstream_impacts[:5]:
                    lbl = imp.entity_name or imp.title
                    if imp.missing_item:
                        lbl = f"{lbl} (needs {imp.missing_item})"
                    unlocked_labels.append(_sanitize_text(lbl))
                more = (
                    f" (+{inc.downstream_count - 5} more)"
                    if inc.downstream_count > 5
                    else ""
                )
                lines.append(
                    f"- **Downstream Unlocked ({inc.downstream_count}):** "
                    f"{', '.join(unlocked_labels)}{more}"
                )

            if a.quick_fix_op is not None:
                qf_lbl = _sanitize_text(a.quick_fix_label or a.quick_fix_op.op)
                lines.append(f"- **Quick Fix:** Available (`{qf_lbl}`)")

            if a.recommended_actions:
                lines.append("- **Top Actions:**")
                for act_idx, act in enumerate(a.recommended_actions[:4], start=1):
                    lines.append(f"  {act_idx}. {_sanitize_text(act)}")
            lines.append("")

    if triage.missing_switch_controls:
        lines.append(
            f"## Missing Railroad Switch Controls ({len(triage.missing_switch_controls)})"
        )
        lines.append("")
        for sw in triage.missing_switch_controls:
            reg = f" ({sw.region_label})" if sw.region_label else ""
            sig_txt = (
                f", signal `{sw.nearby_signal_ids[0].rsplit('.', 1)[-1]}` on fork"
                if sw.nearby_signal_ids
                else ""
            )
            cut_txt = ", ".join(sw.cutoff_station_names) if sw.cutoff_station_names else "none"
            trapped_txt = ", ".join(sw.trapped_train_names) if sw.trapped_train_names else "none"
            fac_txt = ", ".join(sw.starved_factory_names) if sw.starved_factory_names else "none"
            lines.append(
                f"- **[{sw.severity.upper()}] `{sw.switch_id}`** at "
                f"({sw.pos_m.x:.1f}m, {sw.pos_m.y:.1f}m){reg}{sig_txt}"
            )
            lines.append(
                f"  - Cut-off stations: {_sanitize_text(cut_txt)} | "
                f"Trapped trains: {_sanitize_text(trapped_txt)} | "
                f"Starved factories: {_sanitize_text(fac_txt)}"
            )
        lines.append("")

    if triage.expected_overbuild:
        lines.append(f"## Expected Overbuild ({len(triage.expected_overbuild)})")
        lines.append("")
        for inc in triage.expected_overbuild[:10]:
            a = inc.alert
            summary_txt = _sanitize_text(inc.root_cause_summary)
            lines.append(
                f"- **{_sanitize_text(a.title)}** (`{a.code}`): {summary_txt}"
            )
        if len(triage.expected_overbuild) > 10:
            lines.append(
                f"- ... and {len(triage.expected_overbuild) - 10} more expected overbuild alert(s)"
            )
        lines.append("")

    lines.extend(
        [
            "## Non-Actionable & Deferred Summary",
            "",
            (
                f"- **Expected Back-Pressure:** {s.expected_backpressure_count} alert(s) "
                "(full output buffers with no starving downstream consumers or byproduct jams)"
            ),
            (
                f"- **Expected Overbuild:** {s.expected_overbuild_count} alert(s) "
                "(plan-linked factories meeting >=100% of all planned output targets)"
            ),
            (
                f"- **Advisory:** {s.advisory_count} alert(s) "
                "(rail signal hygiene and informational notices)"
            ),
            "",
        ]
    )

    return _sanitize_text("\n".join(lines))
