"""World, snapshots, SSE events, settings, uploads, and Dedicated Server API routes."""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse

from app.analysis.diff import _dict_to_snapshot_summary
from app.analysis.factories import (
    compute_plan_scope,
    find_causal_internal_machine_ids,
    find_harmless_internal_bp_machine_ids,
    find_terminal_machine_ids,
)
from app.analysis.factory_logistics import trace_factory_input_sources
from app.analysis.fluid_diagnostics import (
    _generator_fuel_rate_per_min,
    analyze_fluid_and_power_diagnostics,
)
from app.analysis.regions import classify_region_label
from app.analysis.resources import (
    DEFAULT_RESOURCE_LOOKUP_PATH,
    load_resource_node_lookup,
)
from app.infra.auth import require_api_key
from app.infra.catalog import set_catalog
from app.infra.plan_loader import PlanValidationError, load_plan_bytes
from app.infra.server_api import DedicatedServerAPIError, SaveNameCollisionError
from app.infra.wiki_icons import (
    detect_image_mime_from_file,
    fetch_wiki_icons,
    list_cached_item_icons,
    resolve_icon_path,
)
from app.parser.domain_extract import (
    extract_rail_signals,
    extract_rail_tracks,
    extract_train_stations,
    extract_trains,
    heading_deg_from_xy,
    local_to_world_unreal,
    quat_rotate_vec,
    short_class_name,
    unreal_to_map_2d,
)
from app.runtime import get_runtime
from app.schemas import (
    AppSettings,
    AppSettingsUpdate,
    Bounds2D,
    CatalogUploadResponse,
    EventPayload,
    FactoryHoverBottleneckItem,
    HealthResponse,
    ItemIconsFetchResponse,
    ItemIconsStatusResponse,
    MapActiveTrain,
    MapFactoryFootprint,
    MapPowerCircuitSummary,
    MapRailSignal,
    MapRailTrack,
    MapResourceNode,
    MapTrainStation,
    PlanUploadResponse,
    RescanResponse,
    ResourceLookupUploadResponse,
    ServerSaveRequest,
    ServerSaveResponse,
    ServerSessionInfo,
    ServerStateResponse,
    ServerUploadRequest,
    ServerUploadResponse,
    SnapshotListResponse,
    SnapshotSummary,
    TerrainCalibration,
    TerrainMapUploadResponse,
    Vec2M,
    WorldMapResponse,
)

router = APIRouter(prefix="/api", tags=["world"])

_POWER_GENERATOR_TOKENS: tuple[str, ...] = (
    "GeneratorFuel",
    "GeneratorCoal",
    "GeneratorNuclear",
    "GeneratorGeoThermal",
    "GeneratorBiomass",
    "GeneratorIntegratedBiomass",
)


def _is_power_generator_class(building_class: str) -> bool:
    return any(tok in building_class for tok in _POWER_GENERATOR_TOKENS)


def _item_icons_dir(rt: object) -> Path:
    return Path(rt.settings.data_dir) / "item-icons"  # type: ignore[attr-defined]


def _resolve_factory_map_icon_fields(
    summary: object,
    detail: object | None,
    catalog: object,
) -> dict[str, object]:
    """Resolve primary/secondary output icon metadata and is_power_plant for a map factory."""
    items_map = getattr(catalog, "items", {}) or {}
    recipes_map = getattr(catalog, "recipes", {}) or {}
    classify_tier = getattr(catalog, "classify_item_tier", None)

    def _item_info(item_class: str, fallback_name: str = "", fallback_color: str = "#94a3b8") -> tuple[str, str, str, int, int, bool, str]:
        meta = items_map.get(item_class) or {}
        name = str(meta.get("display_name") or fallback_name or item_class)
        color = str(meta.get("color") or fallback_color or "#94a3b8")
        pts = int(meta.get("sink_points", 0) or 0)
        is_fluid = bool(meta.get("is_fluid")) or meta.get("form") in ("RF_LIQUID", "RF_GAS")
        if callable(classify_tier):
            tier_info = classify_tier(item_class)
            tier_key = str(getattr(tier_info, "tier", "basic"))
            tier_rank = int(getattr(tier_info, "rank", 3))
        else:
            tier_key = "basic"
            tier_rank = 3
        return item_class, name, color, pts, tier_rank, is_fluid, tier_key

    def _filter_output_pool(
        entries: list[tuple[str, str, str, int, int, bool, str, float]]
    ) -> list[tuple[str, str, str, int, int, bool, str, float]]:
        non_byproduct = [e for e in entries if (not e[5]) and e[6] not in ("raw", "fuel")]
        if non_byproduct:
            return non_byproduct
        non_raw_solid = [e for e in entries if (not e[5]) and e[6] != "raw"]
        if non_raw_solid:
            return non_raw_solid
        solids = [e for e in entries if not e[5]]
        if solids:
            return solids
        return entries

    # Evaluate generator predominance for is_power_plant
    machines = getattr(detail, "machines", None) or [] if detail is not None else []
    total_machines = len(machines)
    gen_count = sum(
        1 for m in machines if _is_power_generator_class(str(getattr(m, "building_class", "")))
    )

    raw_outputs = getattr(summary, "outputs", None) or []
    net_entries: list[tuple[str, str, str, int, int, bool, str, float]] = []
    for out in raw_outputs:
        ic = short_class_name(str(getattr(out, "item_class", "")))
        if not ic:
            continue
        max_r = getattr(out, "max_rate_per_min", None)
        live_r = float(getattr(out, "rate_per_min", 0.0) or 0.0)
        eff_rate = float(max_r) if (max_r is not None and float(max_r) > 0.0) else live_r
        info = _item_info(
            ic,
            fallback_name=str(getattr(out, "display_name", "") or ""),
            fallback_color=str(getattr(out, "color", "") or "#94a3b8"),
        )
        net_entries.append((*info, eff_rate))

    has_manufactured_net_output = any(
        (not e[5]) and e[6] not in ("raw", "fuel") for e in net_entries
    )
    is_power_plant = False
    if total_machines > 0 and gen_count > 0:
        gen_ratio = gen_count / total_machines
        if gen_ratio >= 0.75 or (not has_manufactured_net_output and gen_ratio > 0.5):
            is_power_plant = True

    primary_cls: str | None = None
    primary_name: str | None = None
    primary_color: str | None = None
    secondary_cls: str | None = None
    secondary_name: str | None = None
    secondary_color: str | None = None

    if net_entries:
        pool = _filter_output_pool(net_entries)
        ranked = sorted(
            pool,
            key=lambda e: (e[3], e[4], e[7], e[0]),
            reverse=True,
        )
        top1 = ranked[0]
        primary_cls, primary_name, primary_color = top1[0], top1[1], top1[2]

        if len(ranked) >= 2:
            top1_pts = top1[3]
            top1_rate = top1[7]
            runner_up = max(
                ranked[1:],
                key=lambda e: (e[3] * e[7], e[3], e[7], e[0]),
            )
            top2_pts = runner_up[3]
            top2_rate = runner_up[7]
            is_coprimary = False
            if top1_pts > 0 and top2_pts > 0:
                top1_val = top1_pts * top1_rate
                top2_val = top2_pts * top2_rate
                if (
                    top2_pts >= top1_pts * 0.5
                    and top2_rate >= top1_rate * 0.35
                    and top2_val >= top1_val * 0.25
                ):
                    is_coprimary = True
            elif top1_pts == 0 and top2_pts == 0 and top2_rate >= top1_rate * 0.35:
                is_coprimary = True

            if is_coprimary:
                secondary_cls, secondary_name, secondary_color = (
                    runner_up[0],
                    runner_up[1],
                    runner_up[2],
                )
    elif machines:
        # Fallback to top machine recipe output when net outputs are empty
        recipe_rates: dict[str, float] = {}
        for m in machines:
            rc = getattr(m, "recipe_class", None)
            if not rc:
                continue
            rec = recipes_map.get(short_class_name(str(rc)))
            if not rec:
                continue
            clock_ratio = max(0.01, float(getattr(m, "clock_pct", 100.0) or 100.0) / 100.0)
            for prod in rec.get("products", []):
                ic = short_class_name(str(prod.get("item_class", "")))
                per_min = float(prod.get("per_min", 0.0) or 0.0)
                if ic and per_min > 0.0:
                    recipe_rates[ic] = recipe_rates.get(ic, 0.0) + (per_min * clock_ratio)

        if recipe_rates:
            rec_entries = [(*_item_info(ic), rate) for ic, rate in recipe_rates.items()]
            pool = _filter_output_pool(rec_entries)
            ranked = sorted(
                pool,
                key=lambda e: (e[3], e[4], e[7], e[0]),
                reverse=True,
            )
            top1 = ranked[0]
            primary_cls, primary_name, primary_color = top1[0], top1[1], top1[2]

    return {
        "primary_output_item_class": primary_cls,
        "primary_output_item_name": primary_name,
        "primary_output_color": primary_color,
        "secondary_output_item_class": secondary_cls,
        "secondary_output_item_name": secondary_name,
        "secondary_output_color": secondary_color,
        "is_power_plant": is_power_plant,
    }


_GENERATOR_SUPPLEMENTAL_RATE_M3_MIN: dict[str, float] = {
    "Build_GeneratorCoal_C": 45.0,
    "Build_GeneratorNuclear_C": 240.0,
}


def _compute_factory_hover_bottlenecks(
    factory_id: str,
    detail: Any | None,
    buildings_by_id: dict[str, Any],
    unpowered_ids: set[str],
    sloshing_pairs: set[tuple[str, str]],
    catalog: Any,
    summary: Any | None = None,
    factories_result: Any | None = None,
    station_bay_fill_by_key: dict[tuple[str, int], float] | None = None,
) -> tuple[list[FactoryHoverBottleneckItem], list[FactoryHoverBottleneckItem], int, int]:
    """Compute root-cause hover bottleneck diagnostics (root missing inputs with supply source,
    blocked outputs, unpowered, paused)."""
    if detail is None:
        return [], [], 0, 0

    machines = getattr(detail, "machines", None) or []
    if not machines:
        return [], [], 0, 0

    items_map = getattr(catalog, "items", {}) or {}
    recipes_map = getattr(catalog, "recipes", {}) or {}
    buildings_map = getattr(catalog, "buildings", {}) or {}

    raw_outputs = (
        getattr(summary, "outputs", None)
        if summary is not None and getattr(summary, "outputs", None) is not None
        else getattr(detail, "outputs", None)
    ) or []
    leaving_output_items: set[str] = {
        short_class_name(str(getattr(out, "item_class", "")))
        for out in raw_outputs
        if getattr(out, "item_class", None)
    }
    terminal_ids = find_terminal_machine_ids(
        machines,
        leaving_output_items,
        catalog,
        buildings_by_id=buildings_by_id,
    )
    harmless_bp_ids = find_harmless_internal_bp_machine_ids(
        machines,
        leaving_output_items,
        catalog,
    )
    fac_eff = float(
        getattr(summary, "avg_efficiency", None)
        if (summary is not None and getattr(summary, "avg_efficiency", None) is not None)
        else getattr(detail, "avg_efficiency", 0.0)
    )
    if terminal_ids:
        causal_internal_ids = find_causal_internal_machine_ids(
            machines,
            terminal_ids,
            catalog,
            harmless_internal_bp_ids=harmless_bp_ids,
            buildings_by_id=buildings_by_id,
            top_level_eff_pct=fac_eff,
        )
        relevant_warning_ids: set[str] | None = (
            terminal_ids if fac_eff >= 97.5 else (terminal_ids | causal_internal_ids)
        )
    else:
        relevant_warning_ids = None

    internally_consumed_items: set[str] = set()
    for m in machines:
        actor_id = str(getattr(m, "actor_id", ""))
        b = buildings_by_id.get(actor_id)
        rc = short_class_name(
            str(
                (getattr(b, "recipe_class", None) if b is not None else None)
                or getattr(m, "recipe_class", None)
                or ""
            )
        )
        rec = recipes_map.get(rc) if rc else None
        if rec is not None:
            for ing in rec.get("ingredients") or []:
                ic = short_class_name(str(ing.get("item_class", "")))
                if ic:
                    internally_consumed_items.add(ic)
        elif b is not None and str(getattr(b, "category", "")) == "generator":
            fuel_cls = short_class_name(str(getattr(b, "current_fuel_class", None) or ""))
            if fuel_cls:
                internally_consumed_items.add(fuel_cls)
            short_cls = str(getattr(b, "short_class", ""))
            bldg_meta = buildings_map.get(short_cls) or {}
            for f_entry in bldg_meta.get("fuels") or []:
                if short_class_name(str(f_entry.get("fuel_class", ""))) == fuel_cls:
                    supp_cls = short_class_name(str(f_entry.get("supplemental_class", "")))
                    if supp_cls:
                        internally_consumed_items.add(supp_cls)
                    break

    unpowered_machines = 0
    paused_machines = 0

    total_ing_machines: dict[str, int] = defaultdict(int)
    total_prod_machines: dict[str, int] = defaultdict(int)
    missing_counts: dict[str, int] = defaultdict(int)
    missing_demand: dict[str, float] = defaultdict(float)
    blocked_counts: dict[str, int] = defaultdict(int)
    blocked_demand: dict[str, float] = defaultdict(float)

    def _is_fluid_item(item_class: str, unit_hint: str | None = None) -> bool:
        meta = items_map.get(item_class) or {}
        if meta.get("is_fluid") or meta.get("form") in ("RF_LIQUID", "RF_GAS"):
            return True
        return unit_hint == "m3"

    for m in machines:
        actor_id = str(getattr(m, "actor_id", ""))
        b = buildings_by_id.get(actor_id)
        is_paused = (
            bool(getattr(b, "is_production_paused", False))
            if b is not None
            else bool(getattr(m, "is_paused", False))
        )
        health_status = str(getattr(m, "health_status", ""))
        is_unpowered = (actor_id in unpowered_ids) or (health_status == "unpowered")

        if is_paused:
            paused_machines += 1
            continue
        if relevant_warning_ids is not None and actor_id not in relevant_warning_ids:
            continue
        if is_unpowered:
            unpowered_machines += 1
            continue

        if b is None:
            continue
        category = str(getattr(b, "category", ""))
        if category not in ("production", "generator"):
            continue

        clock_ratio = max(0.0, float(getattr(b, "current_potential", 1.0) or 1.0))
        boost_ratio = max(1.0, float(getattr(b, "current_production_boost", 1.0) or 1.0))
        eff_pct = float(getattr(m, "efficiency_5m", 0.0) or 0.0)
        is_producing = bool(getattr(b, "is_producing", False))

        # Collect expected ingredients and products for this machine
        ing_specs: list[tuple[str, float, float, bool]] = []
        prod_specs: list[tuple[str, float, bool]] = []

        rc = short_class_name(
            str(getattr(b, "recipe_class", None) or getattr(m, "recipe_class", None) or "")
        )
        rec = recipes_map.get(rc) if rc else None

        if rec is not None:
            for ing in rec.get("ingredients") or []:
                ic = short_class_name(str(ing.get("item_class", "")))
                if not ic:
                    continue
                is_fl = _is_fluid_item(ic, ing.get("unit"))
                ing_per_cycle = float(ing.get("amount", 0.0) or 0.0)
                per_min = float(ing.get("per_min", 0.0) or 0.0) * clock_ratio
                ing_specs.append((ic, ing_per_cycle, per_min, is_fl))
            for prod in rec.get("products") or []:
                ic = short_class_name(str(prod.get("item_class", "")))
                if not ic:
                    continue
                is_fl = _is_fluid_item(ic, prod.get("unit"))
                per_min = float(prod.get("per_min", 0.0) or 0.0) * clock_ratio * boost_ratio
                prod_specs.append((ic, per_min, is_fl))
        elif category == "generator":
            short_cls = str(getattr(b, "short_class", ""))
            if "GeoThermal" in short_cls:
                continue
            bldg_meta = buildings_map.get(short_cls) or {}
            fuels_list = bldg_meta.get("fuels") or []
            fuel_cls = short_class_name(str(getattr(b, "current_fuel_class", None) or ""))
            if not fuel_cls:
                valid_fuels = {
                    short_class_name(str(f.get("fuel_class", "")))
                    for f in fuels_list
                    if f.get("fuel_class")
                }
                for inv in getattr(b, "input_inventory", None) or []:
                    cand = short_class_name(str(getattr(inv, "item_short_class", "")))
                    if cand in valid_fuels:
                        fuel_cls = cand
                        break
            if not fuel_cls:
                continue
            fuel_is_fl = _is_fluid_item(fuel_cls)
            fuel_per_min = _generator_fuel_rate_per_min(b, catalog, fuel_cls)
            ing_specs.append((fuel_cls, 1.0, fuel_per_min, fuel_is_fl))

            supp_cls = ""
            for f_entry in fuels_list:
                if short_class_name(str(f_entry.get("fuel_class", ""))) == fuel_cls:
                    supp_cls = short_class_name(str(f_entry.get("supplemental_class", "")))
                    break
            if supp_cls:
                supp_is_fl = _is_fluid_item(supp_cls)
                supp_rate = (
                    _GENERATOR_SUPPLEMENTAL_RATE_M3_MIN.get(short_cls, 45.0) * clock_ratio
                )
                ing_specs.append((supp_cls, 1.0, supp_rate, supp_is_fl))
        else:
            continue

        if not ing_specs and not prod_specs:
            continue

        seen_ing: set[str] = set()
        for ic, _pc, _pm, _fl in ing_specs:
            if ic not in seen_ing:
                total_ing_machines[ic] += 1
                seen_ing.add(ic)
        seen_prod: set[str] = set()
        for ic, _pm, _fl in prod_specs:
            if ic not in seen_prod:
                total_prod_machines[ic] += 1
                seen_prod.add(ic)

        # Healthy active machines do not contribute to bottlenecks
        if eff_pct >= 95.0 and is_producing:
            continue

        in_buf: dict[str, float] = defaultdict(float)
        for inv in getattr(b, "input_inventory", None) or []:
            inv_ic = short_class_name(str(getattr(inv, "item_short_class", "")))
            if inv_ic:
                in_buf[inv_ic] += float(getattr(inv, "quantity", 0.0) or 0.0)

        starved_ings: list[tuple[str, float]] = []
        for ic, ing_per_cycle, per_min, is_fl in ing_specs:
            buf_qty = in_buf.get(ic, 0.0)
            threshold = 15.0 if is_fl else max(1.0, ing_per_cycle)
            if buf_qty + 1e-6 < threshold:
                starved_ings.append((ic, per_min))

        if starved_ings:
            for ic, per_min in starved_ings:
                missing_counts[ic] += 1
                missing_demand[ic] += per_min
        elif prod_specs:
            out_buf: dict[str, float] = defaultdict(float)
            for inv in getattr(b, "output_inventory", None) or []:
                inv_ic = short_class_name(str(getattr(inv, "item_short_class", "")))
                if inv_ic:
                    out_buf[inv_ic] += float(getattr(inv, "quantity", 0.0) or 0.0)

            # Skip harmless single-output on-site intermediate backups (never multi-output byproducts!)
            is_single_output_recipe = rec is not None and len(rec.get("products") or []) == 1
            for ic, per_min, is_fl in prod_specs:
                if (
                    is_single_output_recipe
                    and ic in internally_consumed_items
                    and ic not in leaving_output_items
                ):
                    continue
                buf_qty = out_buf.get(ic, 0.0)
                if is_fl:
                    is_full = buf_qty >= 45.0
                else:
                    meta = items_map.get(ic) or {}
                    stack_size = max(1, int(meta.get("stack_size") or 100))
                    is_full = buf_qty >= 0.9 * stack_size
                if is_full:
                    blocked_counts[ic] += 1
                    blocked_demand[ic] += per_min

    def _item_display(ic: str) -> str:
        meta = items_map.get(ic) or {}
        return str(meta.get("display_name") or ic)

    # Index all on-site producers by produced item_class for root-cause chain collapsing
    onsite_producers_by_item: dict[str, list[Any]] = defaultdict(list)
    for m in machines:
        rc = short_class_name(str(getattr(m, "recipe_class", None) or ""))
        rec = recipes_map.get(rc) if rc else None
        if not rec:
            continue
        for prod in rec.get("products") or []:
            pc = short_class_name(str(prod.get("item_class", "")))
            if pc:
                onsite_producers_by_item[pc].append(m)

    # Collapse intermediate starved symptoms into true leaf root causes + build causal chains
    input_sources_map: dict[str, list[Any]] = {}
    if missing_counts and factories_result is not None:
        try:
            input_sources_map = trace_factory_input_sources(
                factories_result, catalog, factory_id
            )
        except Exception:
            input_sources_map = {}

    upstream_starved_by_item: dict[str, list[str]] = defaultdict(list)
    extra_leaf_counts: dict[str, int] = defaultdict(int)
    extra_leaf_totals: dict[str, int] = defaultdict(int)
    extra_leaf_demand: dict[str, float] = defaultdict(float)

    for ic in list(missing_counts.keys()):
        prods = onsite_producers_by_item.get(ic) or []
        if not prods:
            continue
        for pm in prods:
            paid = str(getattr(pm, "actor_id", ""))
            if relevant_warning_ids is not None and paid not in relevant_warning_ids:
                continue
            p_hs = str(getattr(pm, "health_status", ""))
            p_eff = float(getattr(pm, "efficiency_5m", 0.0) or 0.0)
            if p_hs in ("standby", "no_recipe", "back_pressured") or p_eff >= 95.0:
                continue
            prc = short_class_name(str(getattr(pm, "recipe_class", None) or ""))
            prec = recipes_map.get(prc) if prc else None
            if not prec:
                continue
            pb = buildings_by_id.get(paid)
            p_clock = max(
                0.0,
                float(
                    getattr(pb, "current_potential", 1.0)
                    if pb is not None
                    else float(getattr(pm, "clock_pct", 100.0) or 100.0) / 100.0
                ),
            )
            inv_by_cls = {
                short_class_name(str(e.item_class)): e
                for e in (getattr(pm, "input_inventory", None) or [])
                if getattr(e, "item_class", None)
            }
            for ing in prec.get("ingredients") or []:
                up_ic = short_class_name(str(ing.get("item_class", "")))
                if not up_ic:
                    continue
                entry = inv_by_cls.get(up_ic)
                amt = float(ing.get("amount", 0.0) or 0.0)
                is_low = (
                    entry is None
                    or (entry.fill_pct is not None and float(entry.fill_pct) < 50.0)
                    or (amt > 0.0 and float(entry.quantity) < amt * 1.5)
                )
                if is_low or up_ic in missing_counts:
                    if up_ic not in upstream_starved_by_item[ic]:
                        upstream_starved_by_item[ic].append(up_ic)
                    if up_ic not in missing_counts:
                        extra_leaf_counts[up_ic] += 1
                        extra_leaf_demand[up_ic] += float(ing.get("per_min", 0.0) or 0.0) * p_clock
                        extra_leaf_totals[up_ic] = max(extra_leaf_totals[up_ic], len(prods))

    candidate_counts: dict[str, int] = dict(missing_counts)
    candidate_totals: dict[str, int] = dict(total_ing_machines)
    candidate_demand: dict[str, float] = dict(missing_demand)
    for up_ic, cnt in extra_leaf_counts.items():
        if up_ic not in candidate_counts:
            candidate_counts[up_ic] = cnt
            candidate_totals[up_ic] = max(cnt, extra_leaf_totals.get(up_ic, cnt))
            candidate_demand[up_ic] = extra_leaf_demand.get(up_ic, 0.0)

    downstream_chain_by_leaf: dict[str, list[str]] = defaultdict(list)
    collapsed_intermediates: set[str] = set()

    def _trace_leaves(ic: str, visited: set[str]) -> list[str]:
        ups = [
            u
            for u in upstream_starved_by_item.get(ic, [])
            if u in candidate_counts and u not in visited
        ]
        if not ups:
            return [ic]
        has_external = bool(input_sources_map.get(ic))
        if not has_external:
            collapsed_intermediates.add(ic)
        leaves: list[str] = []
        for u in ups:
            for lf in _trace_leaves(u, visited | {ic}):
                if lf not in leaves:
                    leaves.append(lf)
                if ic not in downstream_chain_by_leaf[lf]:
                    downstream_chain_by_leaf[lf].append(ic)
        return leaves

    for ic in list(candidate_counts.keys()):
        _trace_leaves(ic, set())

    leaf_missing_keys = [
        ic for ic in candidate_counts.keys() if ic not in collapsed_intermediates
    ]
    if not leaf_missing_keys:
        leaf_missing_keys = list(candidate_counts.keys())

    fac_input_rates: dict[str, tuple[float, float]] = {}
    for ir in (getattr(detail, "inputs", None) or []):
        ir_cls = short_class_name(str(getattr(ir, "item_class", "")))
        if ir_cls:
            fac_input_rates[ir_cls] = (
                float(getattr(ir, "rate_per_min", 0.0) or 0.0),
                float(
                    getattr(ir, "max_rate_per_min", None)
                    or getattr(ir, "rate_per_min", 0.0)
                    or 0.0
                ),
            )

    def _classify_root_cause(
        item_class: str,
        is_fl: bool,
        is_sloshing: bool,
    ) -> tuple[
        Literal[
            "train",
            "belt_pipe",
            "extractor",
            "unconnected",
            "onsite_belt_bottleneck",
            "onsite_underbuilt",
            "onsite_standby",
            "onsite_unpowered",
            "hybrid",
            "pipe_sloshing",
        ]
        | None,
        str | None,
        str | None,
        float | None,
        float | None,
    ]:
        srcs = input_sources_map.get(item_class) or []
        onsite_prods = onsite_producers_by_item.get(item_class) or []
        downstream_names = [_item_display(d) for d in downstream_chain_by_leaf.get(item_class, [])[:3]]

        # Compute factory-wide apples-to-apples (live_rate, required_rate) for this item
        live_rate: float | None = None
        req_rate: float | None = None
        if onsite_prods and not srcs:
            prod_live = 0.0
            for pm in onsite_prods:
                if str(getattr(pm, "health_status", "")) == "standby":
                    continue
                prc = short_class_name(str(getattr(pm, "recipe_class", None) or ""))
                prec = recipes_map.get(prc) if prc else None
                if not prec:
                    continue
                clk = float(getattr(pm, "clock_pct", 100.0) or 100.0) / 100.0
                bst = max(1.0, float(getattr(pm, "production_boost_pct", 100.0) or 100.0) / 100.0)
                eff = float(getattr(pm, "efficiency_5m", 0.0) or 0.0) / 100.0
                for p in prec.get("products") or []:
                    if short_class_name(str(p.get("item_class", ""))) == item_class:
                        prod_live += float(p.get("per_min", 0.0) or 0.0) * clk * bst * eff
            cons_max = 0.0
            for cm in machines:
                if str(getattr(cm, "health_status", "")) == "standby":
                    continue
                crc = short_class_name(str(getattr(cm, "recipe_class", None) or ""))
                crec = recipes_map.get(crc) if crc else None
                if not crec:
                    continue
                clk = float(getattr(cm, "clock_pct", 100.0) or 100.0) / 100.0
                for ing in crec.get("ingredients") or []:
                    if short_class_name(str(ing.get("item_class", ""))) == item_class:
                        cons_max += float(ing.get("per_min", 0.0) or 0.0) * clk
            if cons_max > 0.0:
                live_rate = round(prod_live, 1)
                req_rate = round(cons_max, 1)
        elif item_class in fac_input_rates:
            lr, rr = fac_input_rates[item_class]
            if rr > 0.0:
                live_rate = round(lr, 1)
                req_rate = round(rr, 1)

        if is_sloshing:
            chain_txt = (
                f"Starves {' -> '.join(downstream_names)}"
                if downstream_names
                else "600 m3/min single-ended pipe manifold sloshing"
            )
            return "pipe_sloshing", "PIPE SLOSHING", chain_txt, live_rate, req_rate

        train_srcs = [s for s in srcs if getattr(s, "source_type", "") == "station_bay"]
        fac_srcs = [s for s in srcs if getattr(s, "source_type", "") == "factory"]
        ext_srcs = [s for s in srcs if getattr(s, "source_type", "") == "extractor"]

        if onsite_prods and (train_srcs or fac_srcs):
            running_onsite = sum(
                1 for pm in onsite_prods if float(getattr(pm, "efficiency_5m", 0.0) or 0.0) >= 5.0
            )
            if train_srcs:
                trains: list[str] = []
                for ts in train_srcs:
                    for tn in getattr(ts, "visiting_trains", None) or []:
                        if tn not in trains:
                            trains.append(tn)
                train_label = ", ".join(trains[:2]) if trains else (train_srcs[0].station_name or "train")
                if len(trains) > 2:
                    train_label += f" +{len(trains) - 2}"
                chain_parts = [f"Trains ({train_label}) + on-site ({running_onsite}/{len(onsite_prods)} running)"]
            else:
                up_names = []
                for fs in fac_srcs:
                    for un in getattr(fs, "upstream_factory_names", None) or []:
                        if un not in up_names:
                            up_names.append(un)
                up_label = ", ".join(up_names[:2]) or "upstream factory"
                chain_parts = [f"Belt from {up_label} + on-site ({running_onsite}/{len(onsite_prods)} running)"]
            if downstream_names:
                chain_parts.append(f"starves {' -> '.join(downstream_names)}")
            badge = "HYBRID: TRAIN + ON-SITE" if train_srcs else "HYBRID: BELT + ON-SITE"
            return "hybrid", badge, "; ".join(chain_parts), live_rate, req_rate

        if onsite_prods and not srcs:
            n_tot = len(onsite_prods)
            n_standby = sum(1 for pm in onsite_prods if str(getattr(pm, "health_status", "")) == "standby")
            n_unp = sum(1 for pm in onsite_prods if str(getattr(pm, "health_status", "")) == "unpowered")
            active_prods = [
                pm for pm in onsite_prods if str(getattr(pm, "health_status", "")) not in ("standby", "no_recipe")
            ]
            avg_prod_eff = (
                sum(float(getattr(pm, "efficiency_5m", 0.0) or 0.0) for pm in active_prods) / len(active_prods)
                if active_prods
                else 0.0
            )
            # Check if on-site producers have backed-up output slots while downstream starves
            # -> unmistakable signature of an internal belt/pipe throughput cap or disconnect!
            backed_up_prods = 0
            prod_max_rate = 0.0
            for pm in active_prods:
                prc = short_class_name(str(getattr(pm, "recipe_class", None) or ""))
                prec = recipes_map.get(prc) if prc else None
                if prec:
                    clk = float(getattr(pm, "clock_pct", 100.0) or 100.0) / 100.0
                    bst = max(1.0, float(getattr(pm, "production_boost_pct", 100.0) or 100.0) / 100.0)
                    for p in prec.get("products") or []:
                        if short_class_name(str(p.get("item_class", ""))) == item_class:
                            prod_max_rate += float(p.get("per_min", 0.0) or 0.0) * clk * bst
                p_hs = str(getattr(pm, "health_status", ""))
                out_full = p_hs == "back_pressured"
                if not out_full:
                    for oe in getattr(pm, "output_inventory", None) or []:
                        if short_class_name(str(getattr(oe, "item_class", ""))) == item_class:
                            if oe.fill_pct is not None and float(oe.fill_pct) >= 75.0:
                                out_full = True
                                break
                if out_full:
                    backed_up_prods += 1

            cap_gap_note = ""
            if req_rate is not None and prod_max_rate > 0.0 and prod_max_rate + 0.5 < req_rate:
                gap = round(req_rate - prod_max_rate, 1)
                cap_gap_note = f"; also +{gap:g}/m underbuilt"

            if n_unp > 0:
                return (
                    "onsite_unpowered",
                    f"ON-SITE UNPOWERED ({n_unp}/{n_tot})",
                    f"Wire on-site {_item_display(item_class)} machines to restore supply",
                    live_rate,
                    req_rate,
                )
            if backed_up_prods > 0:
                conduit_word = "pipe" if is_fl else "belt"
                return (
                    "onsite_belt_bottleneck",
                    f"{conduit_word.upper()} BOTTLENECK ({backed_up_prods}/{len(active_prods)} outputs full)",
                    f"On-site {_item_display(item_class)} outputs are backed up while downstream starves; split/upgrade {conduit_word}s{cap_gap_note}",
                    live_rate,
                    req_rate,
                )
            if n_standby == n_tot or (n_standby > 0 and avg_prod_eff >= 95.0):
                return (
                    "onsite_standby",
                    f"ON-SITE STANDBY ({n_standby}/{n_tot} paused)",
                    f"Resume paused on-site {_item_display(item_class)} machines",
                    live_rate,
                    req_rate,
                )
            if avg_prod_eff >= 95.0:
                return (
                    "onsite_underbuilt",
                    f"ON-SITE UNDERBUILT ({len(active_prods)}/{n_tot} @ {round(avg_prod_eff)}%)",
                    f"On-site {_item_display(item_class)} inputs are full{cap_gap_note or '; add capacity or overclock'}",
                    live_rate,
                    req_rate,
                )
            return (
                "onsite_belt_bottleneck",
                f"ON-SITE BOTTLENECK ({round(avg_prod_eff)}%)",
                f"Check on-site {_item_display(item_class)} manifold belts or buffers{cap_gap_note}",
                live_rate,
                req_rate,
            )

        if train_srcs:
            ts = train_srcs[0]
            trains = list(getattr(ts, "visiting_trains", None) or [])
            t_label = trains[0] if trains else (getattr(ts, "station_name", None) or "Train Station")
            if len(t_label) > 22:
                t_label = t_label[:21] + ".."
            bay_idx = getattr(ts, "bay_index", None)
            st_id = str(getattr(ts, "station_id", "") or "")
            bay_fill: float | None = None
            if station_bay_fill_by_key and st_id and bay_idx is not None:
                bay_fill = station_bay_fill_by_key.get((st_id, int(bay_idx)))
            bay_parts: list[str] = []
            if bay_idx is not None:
                bay_parts.append(f"Bay {bay_idx}")
            if getattr(ts, "is_mixed_sushi_bay", False):
                bay_parts.append("Sushi")
            elif bay_fill is not None:
                bay_parts.append(f"{round(bay_fill)}% full")
            suffix = f" ({' · '.join(bay_parts)})" if bay_parts else ""
            badge = f"TRAIN: {t_label}{suffix}"

            up_names = list(getattr(ts, "upstream_factory_names", None) or [])
            chain_bits: list[str] = []
            if up_names:
                chain_bits.append(f"From {', '.join(up_names[:2])}")
            if downstream_names:
                chain_bits.append(f"starves {' -> '.join(downstream_names)}")
            elif bay_fill is not None and bay_fill < 10.0:
                chain_bits.append("unload bay empty")
            chain_txt = " -> ".join(chain_bits) if chain_bits else None
            return "train", badge, chain_txt, live_rate, req_rate

        if fac_srcs:
            up_names = []
            for fs in fac_srcs:
                for un in getattr(fs, "upstream_factory_names", None) or []:
                    if un not in up_names:
                        up_names.append(un)
            up_label = ", ".join(up_names[:2]) or "Upstream factory"
            mode_word = "PIPE" if is_fl else "BELT"
            badge = f"{mode_word} <- {up_label}"
            chain_txt = f"Starves {' -> '.join(downstream_names)}" if downstream_names else None
            return "belt_pipe", badge, chain_txt, live_rate, req_rate

        if ext_srcs:
            badge = "LOCAL EXTRACTOR"
            chain_txt = (
                f"Starves {' -> '.join(downstream_names)}"
                if downstream_names
                else "Check local miner/extractor clock or belt/pipe tier"
            )
            return "extractor", badge, chain_txt, live_rate, req_rate

        if not onsite_prods and not srcs:
            chain_txt = (
                f"Stalls on-site {' -> '.join(downstream_names)}"
                if downstream_names
                else "No incoming train, belt, pipe, or extractor connected"
            )
            return "unconnected", "NO SUPPLY WIRED", chain_txt, live_rate, req_rate

        return None, None, None, live_rate, req_rate

    def _build_item(
        item_class: str,
        affected: int,
        total: int,
        demand: float,
        *,
        is_blocked_output: bool,
    ) -> FactoryHoverBottleneckItem:
        meta = items_map.get(item_class) or {}
        is_fl = _is_fluid_item(item_class)
        unit: Literal["items/min", "m3/min"] = "m3/min" if is_fl else "items/min"
        is_sloshing = (not is_blocked_output) and is_fl and (factory_id, item_class) in sloshing_pairs
        if is_blocked_output:
            reason = "output full"
            source_kind, source_badge, causal_chain, live_rate, req_rate = None, None, None, None, None
        elif is_sloshing:
            reason = "pipe sloshing"
            source_kind, source_badge, causal_chain, live_rate, req_rate = _classify_root_cause(
                item_class, is_fl, True
            )
        else:
            reason = "empty input"
            source_kind, source_badge, causal_chain, live_rate, req_rate = _classify_root_cause(
                item_class, is_fl, False
            )
        return FactoryHoverBottleneckItem(
            item_class=item_class,
            item_name=str(meta.get("display_name") or item_class),
            color=str(meta.get("color") or "#94a3b8"),
            affected_machines=affected,
            total_recipe_machines=max(affected, total),
            demand_per_min=round(demand, 1),
            unit=unit,
            reason=reason,
            live_rate_per_min=live_rate,
            required_rate_per_min=req_rate,
            source_kind=source_kind,
            source_badge=source_badge,
            causal_chain=causal_chain,
        )

    missing_items = [
        _build_item(
            ic,
            candidate_counts[ic],
            candidate_totals.get(ic, candidate_counts[ic]),
            candidate_demand.get(ic, 0.0),
            is_blocked_output=False,
        )
        for ic in sorted(
            leaf_missing_keys,
            key=lambda k: (-candidate_counts[k], -candidate_demand.get(k, 0.0), k),
        )[:4]
    ]

    blocked_items = [
        _build_item(
            ic,
            cnt,
            total_prod_machines.get(ic, cnt),
            blocked_demand.get(ic, 0.0),
            is_blocked_output=True,
        )
        for ic, cnt in sorted(
            blocked_counts.items(),
            key=lambda kv: (-kv[1], -blocked_demand.get(kv[0], 0.0), kv[0]),
        )[:3]
    ]

    return missing_items, blocked_items, unpowered_machines, paused_machines


@router.get("/health", response_model=HealthResponse)
async def get_health() -> HealthResponse:
    rt = get_runtime()
    return HealthResponse(
        status="ok",
        version="0.1.0",
        game_version=str(rt.catalog.data.get("game_version", "1.2.6")),
        active_snapshot_id=rt.active_snapshot_id,
        active_save_hash=rt.active_save_hash or None,
        watcher_running=bool(rt.watcher and rt.watcher.is_running),
        catalog_items_count=len(rt.catalog.items),
        catalog_recipes_count=len(rt.catalog.recipes),
        api_key_required=rt.settings.requires_api_key,
    )


@router.get(
    "/events",
    responses={
        200: {
            "description": "Server-Sent Events stream of EventPayload JSON frames.",
            "model": EventPayload,
        }
    },
)
async def stream_events(once: bool = Query(default=False)) -> StreamingResponse:
    rt = get_runtime()

    async def _gen() -> AsyncGenerator[str, None]:
        queue = rt.subscribe_events()
        try:
            initial = EventPayload(
                event_type="heartbeat",
                timestamp=datetime.now(timezone.utc).isoformat(),
                snapshot_id=rt.active_snapshot_id,
                save_hash=rt.active_save_hash or None,
                message="connected",
            )
            yield f"event: heartbeat\ndata: {initial.model_dump_json()}\n\n"
            if once:
                return
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"event: {ev.event_type}\ndata: {ev.model_dump_json()}\n\n"
                except asyncio.TimeoutError:
                    hb = EventPayload(
                        event_type="heartbeat",
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        snapshot_id=rt.active_snapshot_id,
                        save_hash=rt.active_save_hash or None,
                        message="keepalive",
                    )
                    yield f"event: heartbeat\ndata: {hb.model_dump_json()}\n\n"
        finally:
            rt.unsubscribe_events(queue)

    return StreamingResponse(_gen(), media_type="text/event-stream")


@router.get("/snapshots", response_model=SnapshotListResponse)
async def list_snapshots() -> SnapshotListResponse:
    rt = get_runtime()
    rows = rt.db.list_snapshots(limit=100)
    summaries = [
        _dict_to_snapshot_summary(r, active_snapshot_id=rt.active_snapshot_id)
        for r in rows
    ]
    return SnapshotListResponse(
        active_snapshot_id=rt.active_snapshot_id,
        snapshots=summaries,
    )


@router.post(
    "/snapshots/rescan",
    response_model=RescanResponse,
    dependencies=[Depends(require_api_key)],
)
async def rescan_snapshots() -> RescanResponse:
    rt = get_runtime()
    if rt.watcher is None:
        if rt.settings.save_dir is None or not rt.settings.save_dir.is_dir():
            return RescanResponse(
                status="unchanged",
                snapshot_id=rt.active_snapshot_id,
                save_hash=rt.active_save_hash or None,
                filename=(
                    rt.active_snapshot_meta["filename"] if rt.active_snapshot_meta else None
                ),
                message="SAVE_DIR is not configured or unavailable.",
            )
        await rt.startup()
        return RescanResponse(
            status="ingested" if rt.active_snapshot_id is not None else "unchanged",
            snapshot_id=rt.active_snapshot_id,
            save_hash=rt.active_save_hash or None,
            filename=(
                rt.active_snapshot_meta["filename"] if rt.active_snapshot_meta else None
            ),
            message="Watcher initialized and scanned SAVE_DIR.",
        )

    candidate = await rt.watcher.poll_once()
    if candidate is None:
        return RescanResponse(
            status="unchanged",
            snapshot_id=rt.active_snapshot_id,
            save_hash=rt.active_save_hash or None,
            filename=(
                rt.active_snapshot_meta["filename"] if rt.active_snapshot_meta else None
            ),
            message="No newer save detected.",
        )
    return RescanResponse(
        status="ingested",
        snapshot_id=rt.active_snapshot_id,
        save_hash=candidate.save_hash,
        filename=candidate.filename,
        message=f"Ingested {candidate.filename}.",
    )


@router.post(
    "/snapshots/{snapshot_id}/activate",
    response_model=SnapshotSummary,
    dependencies=[Depends(require_api_key)],
)
async def activate_snapshot_endpoint(snapshot_id: int) -> SnapshotSummary:
    rt = get_runtime()
    try:
        meta = rt.activate_snapshot(snapshot_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _dict_to_snapshot_summary(meta, active_snapshot_id=rt.active_snapshot_id)


@router.get("/world/map", response_model=WorldMapResponse)
async def get_world_map(
    hide_legacy: bool = Query(default=True),
    plan_only: bool = Query(default=False),
) -> WorldMapResponse:
    rt = get_runtime()
    cal = rt.get_terrain_calibration()
    if rt.world is None:
        return WorldMapResponse(
            snapshot_id=rt.active_snapshot_id or 0,
            save_hash=rt.active_save_hash,
            save_timestamp=(
                str(rt.active_snapshot_meta["save_timestamp"])
                if rt.active_snapshot_meta
                else ""
            ),
            plan_only=plan_only,
            in_plan_factory_count=0,
            bounds_m=Bounds2D(min_x=-3250.0, min_y=-3750.0, max_x=4250.0, max_y=3750.0),
            terrain_calibration=cal,
        )

    world = rt.world
    xs: list[float] = []
    ys: list[float] = []

    def _track_pt(x: float, y: float) -> Vec2M:
        xs.append(x)
        ys.append(y)
        return Vec2M(x=round(x, 2), y=round(y, 2))

    # 1. Resolve factories, power, and plan scope upfront so corridor heatmap and
    # legacy/plan_only filtering apply consistently across tracks, stations, and trains
    rg = rt.get_rail_graph()
    trains_res = rt.get_trains()
    factories_res = rt.get_factories(hide_legacy=hide_legacy)
    all_factories_res = rt.get_factories(hide_legacy=False) if hide_legacy else factories_res
    power_res = rt.get_power()
    plan_compare = rt.get_plan_compare() if rt.plan is not None else None
    plan_scope = compute_plan_scope(
        all_factories_res,
        trains_result=trains_res,
        power_result=power_res,
        plan_compare=plan_compare,
    )
    in_plan_factory_count = len(plan_scope.factory_ids)

    map_tracks: list[MapRailTrack] = []
    map_signals: list[MapRailSignal] = []

    if rg is not None and hasattr(rg, "get_map_tracks"):
        heatmap: dict[str, int] = {}
        if trains_res is not None and hasattr(rg, "compute_corridor_heatmap"):
            try:
                heatmap_trains = (
                    [tr for tr in trains_res.trains if tr.train_id in plan_scope.train_ids]
                    if plan_only
                    else trains_res.trains
                )
                heatmap = rg.compute_corridor_heatmap(heatmap_trains)
            except Exception:
                heatmap = {}
        for trk in rg.get_map_tracks():
            pts = [_track_pt(p["x"], p["y"]) for p in trk.get("points", [])]
            tid = str(trk.get("actor_id", ""))
            map_tracks.append(
                MapRailTrack(
                    actor_id=tid,
                    points=pts,
                    length_m=round(float(trk.get("length_m", 0.0)), 2),
                    traffic_count=int(heatmap.get(tid, trk.get("traffic_count", 0))),
                    has_signal_issue=bool(trk.get("has_signal_issue", False)),
                )
            )
    else:
        for trk in extract_rail_tracks(world):
            pts: list[Vec2M] = []
            for sp in trk.spline_data:
                wx, wy, _wz = local_to_world_unreal(trk.pos_cm, trk.quat, sp.location)
                mx, my = unreal_to_map_2d((wx, wy, 0.0))
                pts.append(_track_pt(mx, my))
            if not pts:
                mx, my = unreal_to_map_2d(trk.pos_cm)
                pts.append(_track_pt(mx, my))
            map_tracks.append(
                MapRailTrack(
                    actor_id=trk.actor_id,
                    points=pts,
                    length_m=0.0,
                    traffic_count=0,
                    has_signal_issue=False,
                )
            )

    if rg is not None and hasattr(rg, "get_map_signals"):
        for sig in rg.get_map_signals():
            pos = sig.get("pos_m", {"x": 0.0, "y": 0.0})
            map_signals.append(
                MapRailSignal(
                    actor_id=str(sig.get("actor_id", "")),
                    pos_m=_track_pt(float(pos["x"]), float(pos["y"])),
                    heading_deg=float(sig.get("heading_deg", 0.0)),
                    is_path_signal=bool(sig.get("is_path_signal", False)),
                    is_bidirectional=bool(sig.get("is_bidirectional", False)),
                    aspect=sig.get("aspect", "unknown"),
                    inferred=bool(sig.get("inferred", True)),
                )
            )
    else:
        for sig in extract_rail_signals(world):
            mx, my = unreal_to_map_2d(sig.pos_cm)
            fwd = quat_rotate_vec(sig.quat, (1.0, 0.0, 0.0))
            map_signals.append(
                MapRailSignal(
                    actor_id=sig.actor_id,
                    pos_m=_track_pt(mx, my),
                    heading_deg=round(heading_deg_from_xy(fwd[0], fwd[1]), 1),
                    is_path_signal=sig.is_path_signal,
                    is_bidirectional=sig.is_bidirectional,
                    aspect="unknown",
                    inferred=True,
                )
            )

    # 2. Stations & Active Trains
    map_stations: list[MapTrainStation] = []
    map_trains: list[MapActiveTrain] = []
    if trains_res is not None and getattr(trains_res, "stations", None):
        for st in trains_res.stations:
            map_stations.append(
                MapTrainStation(
                    station_id=st.station_id,
                    name=st.name,
                    pos_m=_track_pt(st.pos_m.x, st.pos_m.y),
                    heading_deg=st.heading_deg,
                    platform_count=len(st.platforms),
                    is_docked=st.is_docked,
                    direction_ambiguous=st.direction_ambiguous,
                    raw_name=st.raw_name or st.name,
                    concise_label=st.concise_label,
                    physical_direction=st.physical_direction,
                    direction_mismatch=st.direction_mismatch,
                    parent_factory_id=st.parent_factory_id,
                    parent_factory_name=st.parent_factory_name,
                    station_override_active=st.station_override_active,
                    region_label=getattr(st, "region_label", None)
                    or classify_region_label(st.pos_m.x, st.pos_m.y),
                    bay_strip=list(st.bay_strip),
                    visiting_trains=list(st.visiting_trains),
                )
            )
        for tr in trains_res.trains:
            next_st = (
                tr.stops[tr.current_stop_index].station_name
                if (tr.stops and 0 <= tr.current_stop_index < len(tr.stops))
                else None
            )
            map_trains.append(
                MapActiveTrain(
                    train_id=tr.train_id,
                    name=tr.name,
                    pos_m=_track_pt(tr.pos_m.x, tr.pos_m.y),
                    heading_deg=0.0,
                    consist=tr.consist,
                    speed_m_s=0.0,
                    is_derailed=tr.is_derailed,
                    stalled_inferred=tr.stalled_inferred,
                    is_docked=tr.is_docked,
                    next_station_name=next_st,
                    issue_count=tr.issue_count,
                )
            )
    else:
        raw_stations = extract_train_stations(world)
        st_name_by_ident = {s.identifier_path: s.name for s in raw_stations}
        for st in raw_stations:
            mx, my = unreal_to_map_2d(st.pos_cm)
            map_stations.append(
                MapTrainStation(
                    station_id=st.actor_id,
                    name=st.name,
                    pos_m=_track_pt(mx, my),
                    heading_deg=round(st.heading_deg, 1),
                    platform_count=len(st.platform_chain),
                    is_docked=bool(st.docking_locomotive),
                    direction_ambiguous=False,
                    raw_name=st.name,
                    region_label=classify_region_label(mx, my),
                )
            )
        for tr in extract_trains(world, include_inventories=False):
            pos_cm = tr.vehicles[0].pos_cm if tr.vehicles else (0.0, 0.0, 0.0)
            mx, my = unreal_to_map_2d(pos_cm)
            next_st: str | None = None
            if tr.timetable and tr.timetable.stops:
                idx = min(tr.timetable.current_stop, len(tr.timetable.stops) - 1)
                next_st = st_name_by_ident.get(tr.timetable.stops[idx].station_identifier_path)
            map_trains.append(
                MapActiveTrain(
                    train_id=tr.actor_id,
                    name=tr.name,
                    pos_m=_track_pt(mx, my),
                    heading_deg=0.0,
                    consist=tr.consist,
                    speed_m_s=round(abs(tr.velocity) / 100.0, 2),
                    is_derailed=tr.is_derailed,
                    stalled_inferred=False,
                    is_docked=False,
                    next_station_name=next_st,
                    issue_count=1 if tr.is_derailed else 0,
                )
            )

    # 3. Factory footprints
    map_factories: list[MapFactoryFootprint] = []

    if factories_res is not None:
        details_by_id = {
            f.factory_id: f for f in (getattr(factories_res, "factories", []) or [])
        }
        polygons_by_id = getattr(factories_res, "factory_polygons_m", {}) or {}
        extracted_cache = getattr(all_factories_res, "extracted", None) or getattr(
            factories_res, "extracted", None
        )
        buildings_by_id = getattr(extracted_cache, "buildings_by_id", None) or {}
        unpowered_ids: set[str] = set(
            getattr(all_factories_res, "unpowered_machine_ids", None) or set()
        )
        if power_res is not None:
            unpowered_ids.update(getattr(power_res, "unpowered_actor_ids", None) or set())

        fluid_diag_res = analyze_fluid_and_power_diagnostics(
            all_factories_res,
            power_res,
            catalog=rt.catalog,
        )
        sloshing_pairs: set[tuple[str, str]] = {
            (str(d.factory_id), short_class_name(str(d.fluid_item_class)))
            for d in getattr(fluid_diag_res, "fluid_diagnostics", []) or []
            if d.code == "FLUID_MANIFOLD_SLOSHING" and d.factory_id and d.fluid_item_class
        }

        station_bay_fill_by_key: dict[tuple[str, int], float] = {}
        if trains_res is not None:
            for st in getattr(trains_res, "stations", []) or []:
                st_keys = {
                    str(getattr(st, "station_id", "") or ""),
                    str(getattr(st, "actor_id", "") or ""),
                    short_class_name(str(getattr(st, "actor_id", "") or "")),
                }
                for plat in getattr(st, "platforms", []) or []:
                    bidx = getattr(plat, "bay_index", None)
                    bfill = getattr(plat, "fill_pct", None)
                    if bidx is None or bfill is None:
                        continue
                    for sk in st_keys:
                        if sk:
                            station_bay_fill_by_key[(sk, int(bidx))] = float(bfill)

        for summary in getattr(factories_res, "summaries", []) or []:
            if hide_legacy and summary.is_legacy:
                continue
            is_in_plan = summary.factory_id in plan_scope.factory_ids
            if plan_only and not is_in_plan:
                continue
            cx = summary.centroid_m.x
            cy = summary.centroid_m.y
            centroid = _track_pt(cx, cy)
            detail = details_by_id.get(summary.factory_id)
            # Prefer precomputed convex-hull polygon from factories.py when present
            pre_poly = polygons_by_id.get(summary.factory_id)
            if pre_poly:
                poly = [
                    Vec2M(x=round(p.x, 2), y=round(p.y, 2))
                    if hasattr(p, "x")
                    else Vec2M(x=round(float(p[0]), 2), y=round(float(p[1]), 2))
                    for p in pre_poly
                ]
            else:
                if detail is not None and getattr(detail, "machines", None):
                    mxs = [m.pos_m.x for m in detail.machines]
                    mys = [m.pos_m.y for m in detail.machines]
                    pad = 12.0
                    min_x, max_x = min(mxs) - pad, max(mxs) + pad
                    min_y, max_y = min(mys) - pad, max(mys) + pad
                else:
                    pad = 25.0
                    min_x, max_x = cx - pad, cx + pad
                    min_y, max_y = cy - pad, cy + pad
                poly = [
                    Vec2M(x=round(min_x, 2), y=round(min_y, 2)),
                    Vec2M(x=round(max_x, 2), y=round(min_y, 2)),
                    Vec2M(x=round(max_x, 2), y=round(max_y, 2)),
                    Vec2M(x=round(min_x, 2), y=round(max_y, 2)),
                ]
            icon_fields = _resolve_factory_map_icon_fields(summary, detail, rt.catalog)
            missing_inputs, blocked_outputs, unpowered_machines, paused_machines = (
                _compute_factory_hover_bottlenecks(
                    summary.factory_id,
                    detail,
                    buildings_by_id,
                    unpowered_ids,
                    sloshing_pairs,
                    rt.catalog,
                    summary=summary,
                    factories_result=all_factories_res,
                    station_bay_fill_by_key=station_bay_fill_by_key,
                )
            )
            map_factories.append(
                MapFactoryFootprint(
                    factory_id=summary.factory_id,
                    name=summary.name,
                    centroid_m=centroid,
                    polygon_m=poly,
                    machine_count=summary.machine_count,
                    active_machines=summary.active_machines,
                    avg_efficiency=summary.avg_efficiency,
                    health_status=summary.health_status,
                    inferred_flags=summary.inferred_flags,
                    is_legacy=summary.is_legacy,
                    in_plan=is_in_plan,
                    power_mw=summary.power_mw,
                    primary_outputs=summary.outputs[:3],
                    primary_output_item_class=icon_fields["primary_output_item_class"],
                    primary_output_item_name=icon_fields["primary_output_item_name"],
                    primary_output_color=icon_fields["primary_output_color"],
                    secondary_output_item_class=icon_fields["secondary_output_item_class"],
                    secondary_output_item_name=icon_fields["secondary_output_item_name"],
                    secondary_output_color=icon_fields["secondary_output_color"],
                    is_power_plant=bool(icon_fields["is_power_plant"]),
                    alert_count=summary.alert_count,
                    station_count=summary.station_count,
                    attached_station_ids=list(summary.attached_station_ids),
                    region_label=summary.region_label or classify_region_label(cx, cy),
                    missing_inputs=missing_inputs,
                    blocked_outputs=blocked_outputs,
                    unpowered_machines=unpowered_machines,
                    paused_machines=paused_machines,
                )
            )

    if hide_legacy:
        legacy_fids: set[str] = set()
        active_fids: set[str] = set()
        station_legacy_links: dict[str, set[str]] = defaultdict(set)
        station_active_links: dict[str, set[str]] = defaultdict(set)
        if all_factories_res is not None:
            for s in getattr(all_factories_res, "summaries", []) or []:
                if s.is_legacy:
                    legacy_fids.add(s.factory_id)
                else:
                    active_fids.add(s.factory_id)
                for raw_sid in (
                    list(getattr(s, "attached_station_ids", None) or [])
                    + list(getattr(s, "serving_stations", None) or [])
                ):
                    if not raw_sid:
                        continue
                    for sk in (str(raw_sid), short_class_name(str(raw_sid))):
                        if s.is_legacy:
                            station_legacy_links[sk].add(s.factory_id)
                        else:
                            station_active_links[sk].add(s.factory_id)
            st_to_fac = getattr(all_factories_res, "station_to_factory", None) or {}
            for raw_sid, fid in st_to_fac.items():
                for sk in (str(raw_sid), short_class_name(str(raw_sid))):
                    if fid in legacy_fids:
                        station_legacy_links[sk].add(str(fid))
                    elif fid in active_fids:
                        station_active_links[sk].add(str(fid))

        def _is_legacy_name(text: str | None) -> bool:
            low = str(text or "").lower()
            return "legacy" in low or "obsolete" in low

        legacy_station_keys: set[str] = set()
        filtered_stations: list[MapTrainStation] = []
        for st in map_stations:
            sid_short = short_class_name(st.station_id)
            has_legacy_fac = (
                (st.parent_factory_id is not None and st.parent_factory_id in legacy_fids)
                or bool(station_legacy_links.get(st.station_id))
                or bool(station_legacy_links.get(sid_short))
            )
            has_active_fac = (
                (st.parent_factory_id is not None and st.parent_factory_id in active_fids)
                or bool(station_active_links.get(st.station_id))
                or bool(station_active_links.get(sid_short))
            )
            is_leg_st = _is_legacy_name(st.name) or _is_legacy_name(st.raw_name) or (
                has_legacy_fac and not has_active_fac
            )
            if is_leg_st:
                legacy_station_keys.add(st.station_id)
                legacy_station_keys.add(sid_short)
            else:
                filtered_stations.append(st)
        map_stations = filtered_stations

        # Map station identifier_paths for legacy stations from trains_res
        if trains_res is not None:
            for st_det in getattr(trains_res, "stations", None) or []:
                sid = str(getattr(st_det, "station_id", "") or "")
                aid = str(getattr(st_det, "actor_id", "") or "")
                ipath = str(getattr(st_det, "identifier_path", "") or "")
                if sid in legacy_station_keys or short_class_name(aid) in legacy_station_keys:
                    if ipath:
                        legacy_station_keys.add(ipath)
                    if aid:
                        legacy_station_keys.add(aid)

        stops_by_train_id: dict[str, list[Any]] = {}
        if trains_res is not None:
            for tr_det in getattr(trains_res, "trains", None) or []:
                stops_by_train_id[str(tr_det.train_id)] = list(getattr(tr_det, "stops", None) or [])

        filtered_trains: list[MapActiveTrain] = []
        for tr in map_trains:
            if _is_legacy_name(tr.name):
                continue
            tr_stops = stops_by_train_id.get(tr.train_id) or []
            if tr_stops and all(
                (str(getattr(s, "station_id", "") or "") in legacy_station_keys)
                or (str(getattr(s, "station_identifier_path", "") or "") in legacy_station_keys)
                or _is_legacy_name(getattr(s, "station_name", None))
                for s in tr_stops
            ):
                continue
            filtered_trains.append(tr)
        map_trains = filtered_trains

    if plan_only:
        map_stations = [
            st
            for st in map_stations
            if st.station_id in plan_scope.station_keys
            or (st.parent_factory_id is not None and st.parent_factory_id in plan_scope.factory_ids)
        ]
        map_trains = [tr for tr in map_trains if tr.train_id in plan_scope.train_ids]

    # 4. Power circuit centroids
    map_circuits: list[MapPowerCircuitSummary] = []
    for c in power_res.response.circuits:
        if plan_only and c.circuit_id not in plan_scope.circuit_ids:
            continue
        cx, cy = power_res.circuit_centroids.get(c.circuit_id, (0.0, 0.0))
        map_circuits.append(
            MapPowerCircuitSummary(
                circuit_id=c.circuit_id,
                centroid_m=_track_pt(cx, cy),
                capacity_mw=c.capacity_mw,
                consumption_mw=c.consumption_mw,
                deficit_inferred=c.deficit_inferred,
            )
        )

    # 5. Resource nodes
    res_audit = rt.get_resources()
    map_nodes = [
        MapResourceNode(
            actor_id=n.actor_id,
            node_kind=n.node_kind,
            pos_m=_track_pt(n.pos_m.x, n.pos_m.y),
            resource_class=n.resource_class,
            resource_name=n.resource_name,
            purity=n.purity,
            is_tapped=n.is_tapped,
            miner_class=n.miner_class,
            extraction_rate_per_min=n.current_rate_per_min,
        )
        for n in res_audit.nodes
    ]

    bounds = (
        Bounds2D(
            min_x=round(min(xs), 2),
            min_y=round(min(ys), 2),
            max_x=round(max(xs), 2),
            max_y=round(max(ys), 2),
        )
        if xs and ys
        else Bounds2D(min_x=-3250.0, min_y=-3750.0, max_x=4250.0, max_y=3750.0)
    )

    missing_switches = rt.get_missing_switch_controls()
    if plan_only and missing_switches:
        missing_switches = [
            sw
            for sw in missing_switches
            if any(tid in plan_scope.train_ids for tid in sw.trapped_train_ids)
            or any(fid in plan_scope.factory_ids for fid in sw.starved_factory_ids)
            or any(sid in plan_scope.station_keys for sid in sw.cutoff_station_ids)
        ]

    return WorldMapResponse(
        snapshot_id=rt.active_snapshot_id or 0,
        save_hash=rt.active_save_hash,
        save_timestamp=world.header.save_timestamp_iso,
        plan_only=plan_only,
        in_plan_factory_count=in_plan_factory_count,
        bounds_m=bounds,
        terrain_calibration=cal,
        rail_tracks=map_tracks,
        rail_signals=map_signals,
        missing_switch_controls=missing_switches,
        stations=map_stations,
        trains=map_trains,
        factories=map_factories,
        power_circuits=map_circuits,
        resource_nodes=map_nodes,
    )


def _build_app_settings() -> AppSettings:
    rt = get_runtime()
    poll = int(rt.db.get_setting("poll_interval_sec") or rt.settings.poll_interval_sec)
    belt_cut = float(rt.db.get_setting("belt_cut_threshold_m") or 120.0)
    hide_leg = rt.db.get_setting("hide_legacy_default")
    hide_legacy_default = True if hide_leg is None else bool(hide_leg)
    srv_url = rt.db.get_setting("server_api_url") or rt.settings.server_api_url
    srv_fp = (
        (rt.server_api.pinned_fingerprint if rt.server_api else None)
        or rt.db.get_setting("server_tls_fingerprint")
        or rt.settings.server_tls_fingerprint
    )
    return AppSettings(
        save_dir=str(rt.settings.save_dir) if rt.settings.save_dir else "",
        poll_interval_sec=poll,
        belt_cut_threshold_m=belt_cut,
        hide_legacy_default=hide_legacy_default,
        server_api_url=str(srv_url) if srv_url else None,
        server_tls_fingerprint=str(srv_fp) if srv_fp else None,
        server_api_token_configured=rt.settings.resolve_server_api_token() is not None,
        terrain_calibration=rt.get_terrain_calibration(),
        docs_override_active=rt.catalog.override_active,
        resource_lookup_count=len(rt.resource_node_lookup),
        plan_loaded=rt.plan is not None,
        plan_name=rt.plan.plan_name if rt.plan else None,
        item_icons_count=len(list_cached_item_icons(_item_icons_dir(rt))),
    )


@router.get("/settings", response_model=AppSettings)
async def get_settings_endpoint() -> AppSettings:
    return _build_app_settings()


@router.put(
    "/settings",
    response_model=AppSettings,
    dependencies=[Depends(require_api_key)],
)
async def update_settings_endpoint(body: AppSettingsUpdate) -> AppSettings:
    rt = get_runtime()
    if body.poll_interval_sec is not None:
        rt.db.set_setting("poll_interval_sec", body.poll_interval_sec)
        if rt.watcher is not None:
            rt.watcher.poll_interval_sec = float(body.poll_interval_sec)
    if body.belt_cut_threshold_m is not None:
        rt.db.set_setting("belt_cut_threshold_m", body.belt_cut_threshold_m)
        rt.invalidate_analysis_cache()
    if body.hide_legacy_default is not None:
        rt.db.set_setting("hide_legacy_default", body.hide_legacy_default)
    if body.server_api_url is not None:
        rt.db.set_setting("server_api_url", body.server_api_url)
        rt._rebuild_server_api()
    if body.server_tls_fingerprint is not None:
        rt.db.set_setting("server_tls_fingerprint", body.server_tls_fingerprint)
        rt._rebuild_server_api()
    if body.terrain_calibration is not None:
        rt.set_terrain_calibration(body.terrain_calibration)
    return _build_app_settings()


@router.post(
    "/settings/docs-json",
    response_model=CatalogUploadResponse,
    dependencies=[Depends(require_api_key)],
)
async def upload_docs_json(file: UploadFile = File(...)) -> CatalogUploadResponse:
    rt = get_runtime()
    raw = await file.read()
    try:
        updated = rt.catalog.reload_from_docs_bytes(
            raw, custom_docs_path=rt.settings.custom_docs_path
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid Docs JSON upload: {exc}",
        ) from exc
    rt.catalog = updated
    set_catalog(updated)
    rt.invalidate_analysis_cache()
    return CatalogUploadResponse(
        items_count=len(updated.items),
        recipes_count=len(updated.recipes),
        buildings_count=len(updated.buildings),
        saved_to=str(rt.settings.custom_docs_path),
    )


def _detect_image_media_type(path: Path) -> str:
    """Detect real image MIME type from file magic bytes (PNG, JPEG, WebP)."""
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError:
        return "application/octet-stream"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


@router.post(
    "/settings/terrain-map",
    response_model=TerrainMapUploadResponse,
    dependencies=[Depends(require_api_key)],
)
async def upload_terrain_map(file: UploadFile = File(...)) -> TerrainMapUploadResponse:
    rt = get_runtime()
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty terrain map image upload.")
    saved_raw = rt.db.get_setting("terrain_calibration")
    rt.terrain_image_path.parent.mkdir(parents=True, exist_ok=True)
    rt.terrain_image_path.write_bytes(raw)
    image_url = f"/api/settings/terrain-map/image?v={int(time.time() * 1000)}"

    cal: TerrainCalibration | None = None
    if isinstance(saved_raw, dict):
        try:
            existing = TerrainCalibration.model_validate(saved_raw)
            if rt._has_valid_bounds(existing):
                cal = existing.model_copy(
                    update={"enabled": True, "image_url": image_url}
                )
        except Exception:
            cal = None

    if cal is None:
        cal = TerrainCalibration(
            enabled=True,
            image_url=image_url,
            p1_img=Vec2M(x=0.0, y=0.0),
            p1_world_m=Vec2M(x=-3246.0, y=-3750.0),
            p2_img=Vec2M(x=1.0, y=1.0),
            p2_world_m=Vec2M(x=4253.0, y=3750.0),
        )

    rt.set_terrain_calibration(cal)
    return TerrainMapUploadResponse(image_url=image_url, calibration=cal)


@router.delete(
    "/settings/terrain-map",
    response_model=TerrainCalibration,
    dependencies=[Depends(require_api_key)],
)
async def delete_terrain_map() -> TerrainCalibration:
    rt = get_runtime()
    if rt.terrain_image_path.is_file():
        rt.terrain_image_path.unlink()
    current = rt.get_terrain_calibration()
    cal = current.model_copy(update={"enabled": True, "image_url": None})
    rt.set_terrain_calibration(cal)
    return cal


@router.get("/settings/terrain-map/image")
async def get_terrain_map_image() -> FileResponse:
    rt = get_runtime()
    if not rt.terrain_image_path.is_file():
        raise HTTPException(status_code=404, detail="No terrain map image uploaded.")
    return FileResponse(
        str(rt.terrain_image_path),
        media_type=_detect_image_media_type(rt.terrain_image_path),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/assets/item-icons/{item_class}.png")
async def get_item_icon_asset(item_class: str) -> FileResponse:
    rt = get_runtime()
    icons_dir = _item_icons_dir(rt)
    try:
        icon_path = resolve_icon_path(icons_dir, item_class)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    if not icon_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Item icon not cached for {item_class!r}.",
        )
    mime = detect_image_mime_from_file(icon_path)
    if mime is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cached item icon for {item_class!r} is not a valid image.",
        )
    return FileResponse(
        str(icon_path),
        media_type=mime,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/settings/item-icons/status", response_model=ItemIconsStatusResponse)
async def get_item_icons_status() -> ItemIconsStatusResponse:
    rt = get_runtime()
    cached = list_cached_item_icons(_item_icons_dir(rt))
    return ItemIconsStatusResponse(
        cached_count=len(cached),
        total_catalog_items=len(rt.catalog.items),
        cached_item_classes=cached,
    )


@router.post(
    "/settings/item-icons/fetch",
    response_model=ItemIconsFetchResponse,
    dependencies=[Depends(require_api_key)],
)
async def fetch_item_icons_endpoint(
    force: bool = Query(default=False),
) -> ItemIconsFetchResponse:
    rt = get_runtime()
    icons_dir = _item_icons_dir(rt)
    summary = await asyncio.to_thread(
        fetch_wiki_icons,
        rt.catalog.items,
        icons_dir,
        force=force,
    )
    return ItemIconsFetchResponse(
        downloaded=summary.downloaded,
        skipped=summary.skipped,
        failed=summary.failed,
        total_cached=summary.total_cached,
        cached_item_classes=summary.cached_item_classes,
    )


@router.post(
    "/settings/resource-lookup",
    response_model=ResourceLookupUploadResponse,
    dependencies=[Depends(require_api_key)],
)
async def upload_resource_lookup(
    file: UploadFile = File(...),
) -> ResourceLookupUploadResponse:
    rt = get_runtime()
    raw = await file.read()
    try:
        parsed = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid resource lookup JSON: {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="Resource lookup must be a JSON object.")

    rt.custom_resource_lookup_path.parent.mkdir(parents=True, exist_ok=True)
    rt.custom_resource_lookup_path.write_text(
        json.dumps(parsed, indent=2), encoding="utf-8"
    )
    rt.resource_node_lookup = load_resource_node_lookup(
        default_path=DEFAULT_RESOURCE_LOOKUP_PATH,
        custom_path=rt.custom_resource_lookup_path,
    )
    rt.invalidate_analysis_cache()
    entries = parsed.get("nodes", parsed)
    return ResourceLookupUploadResponse(
        entries_loaded=len(entries) if isinstance(entries, dict) else 0
    )


@router.post(
    "/settings/plan-file",
    response_model=PlanUploadResponse,
    dependencies=[Depends(require_api_key)],
)
async def upload_plan_file(file: UploadFile = File(...)) -> PlanUploadResponse:
    rt = get_runtime()
    raw = await file.read()
    try:
        resolved = load_plan_bytes(raw, catalog=rt.catalog)
    except PlanValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    rt.custom_plan_path.parent.mkdir(parents=True, exist_ok=True)
    rt.custom_plan_path.write_bytes(raw)
    rt.plan = resolved
    rt.invalidate_analysis_cache()
    return PlanUploadResponse(
        plan_name=resolved.plan_name,
        phase=resolved.phase,
        factories_count=len(resolved.factories),
        train_routes_count=len(resolved.train_routes),
        stations_count=len(resolved.stations),
        warnings=list(resolved.warnings),
    )


# ---------------------------------------------------------------------------
# Dedicated Server HTTPS API Routes (never auto-mutates, 4-layer verified upload)
# ---------------------------------------------------------------------------


@router.get("/server/state", response_model=ServerStateResponse)
async def get_server_state() -> ServerStateResponse:
    rt = get_runtime()
    if rt.server_api is None:
        return ServerStateResponse(configured=False, reachable=False)

    try:
        raw_state = await rt.server_api.query_server_state()
        game_state = raw_state.get("serverGameState", raw_state)
        sessions_raw = await rt.server_api.enumerate_sessions()
        sessions: list[ServerSessionInfo] = []
        for sess in sessions_raw:
            sname = str(sess.get("sessionName") or sess.get("session_name") or "")
            for hdr in sess.get("saveHeaders") or sess.get("save_headers") or []:
                sessions.append(
                    ServerSessionInfo(
                        session_name=sname,
                        save_name=str(hdr.get("saveName") or hdr.get("save_name") or ""),
                        save_date_time=hdr.get("saveDateTime") or hdr.get("save_date_time"),
                        is_edited_save=bool(
                            hdr.get("isEditedSave") or hdr.get("is_edited_save") or False
                        ),
                        play_duration_sec=int(
                            hdr.get("playDurationSeconds")
                            or hdr.get("play_duration_seconds")
                            or 0
                        ),
                    )
                )

        return ServerStateResponse(
            configured=True,
            reachable=True,
            server_name=game_state.get("serverName") or game_state.get("activeSessionName"),
            active_session_name=game_state.get("activeSessionName"),
            num_connected_players=int(game_state.get("numConnectedPlayers", 0)),
            player_limit=int(game_state.get("playerLimit", 0)),
            average_tick_rate=game_state.get("averageTickRate"),
            is_game_running=bool(game_state.get("isGameRunning", False)),
            is_game_paused=bool(game_state.get("isGamePaused", False)),
            tls_fingerprint_pinned=rt.server_api.pinned_fingerprint is not None,
            sessions=sessions,
        )
    except Exception as exc:
        return ServerStateResponse(
            configured=True,
            reachable=False,
            tls_fingerprint_pinned=rt.server_api.pinned_fingerprint is not None,
            error=rt.settings.redact_text(str(exc)),
        )


@router.post(
    "/server/save",
    response_model=ServerSaveResponse,
    dependencies=[Depends(require_api_key)],
)
async def trigger_server_save(body: ServerSaveRequest) -> ServerSaveResponse:
    rt = get_runtime()
    if not body.confirm_server_write:
        raise HTTPException(
            status_code=400,
            detail="confirm_server_write must be true to trigger a Dedicated Server save.",
        )
    if rt.server_api is None:
        return ServerSaveResponse(
            status="error",
            save_name=body.save_name,
            message="Dedicated Server API is not configured.",
        )
    try:
        await rt.server_api.save_game(body.save_name)
        return ServerSaveResponse(
            status="saved",
            save_name=body.save_name,
            message=f"Server saved game as {body.save_name!r}.",
        )
    except Exception as exc:
        return ServerSaveResponse(
            status="error",
            save_name=body.save_name,
            message=rt.settings.redact_text(str(exc)),
        )


@router.post(
    "/server/upload",
    response_model=ServerUploadResponse,
    dependencies=[Depends(require_api_key)],
)
async def upload_save_to_server(body: ServerUploadRequest) -> ServerUploadResponse:
    """Upload a 4-layer verified export to the Dedicated Server with LoadSaveGame=false."""
    rt = get_runtime()

    # Gate 1: Explicit server-write confirmation
    if not body.confirm_server_write:
        return ServerUploadResponse(
            status="blocked",
            message="confirm_server_write must be true before uploading to the Dedicated Server.",
        )

    # Gate 2: Audit DB record must exist and have passed 4-layer automated verification
    export_rec = rt.db.get_export(body.export_id)
    if export_rec is None:
        raise HTTPException(status_code=404, detail=f"Export {body.export_id} not found.")
    if not export_rec["verified"]:
        return ServerUploadResponse(
            status="blocked",
            message="Export did not pass 4-layer round-trip verification and cannot be uploaded.",
        )

    if rt.server_api is None:
        return ServerUploadResponse(
            status="blocked",
            message="Dedicated Server API is not configured.",
        )

    out_path = Path(export_rec["output_path"])
    if not out_path.is_file():
        return ServerUploadResponse(
            status="error",
            message=f"Exported save file not found at {out_path}.",
        )

    save_bytes = out_path.read_bytes()

    # Gate 3: EnumerateSessions collision check + hardcoded LoadSaveGame=False
    try:
        await rt.server_api.upload_save_game(
            body.target_save_name,
            save_bytes,
            check_collision=True,
        )
    except SaveNameCollisionError as exc:
        return ServerUploadResponse(
            status="blocked",
            collision_checked=True,
            message=str(exc),
        )
    except DedicatedServerAPIError as exc:
        return ServerUploadResponse(
            status="error",
            collision_checked=True,
            message=rt.settings.redact_text(str(exc)),
        )
    except Exception as exc:
        return ServerUploadResponse(
            status="error",
            collision_checked=True,
            message=rt.settings.redact_text(str(exc)),
        )

    rt.db.mark_export_uploaded(body.export_id, body.target_save_name)
    return ServerUploadResponse(
        status="uploaded",
        uploaded_as=body.target_save_name,
        load_save_game=False,
        collision_checked=True,
        message=(
            f"Uploaded {body.target_save_name!r} with LoadSaveGame=false. "
            "Load it manually from the Server Manager when ready."
        ),
    )
