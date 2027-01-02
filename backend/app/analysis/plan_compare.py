"""Phase 4 Plan Comparison engine (live save vs. factory-plan.v1.json).

Matches live factories, stations/bays, global targets, and train routes against
a validated ResolvedFactoryPlan using deterministic priority matching:
  1. SQLite factory_overrides.linked_plan_id  (confidence: "manual")
  2. match_hints.station_names substring match (confidence: "station")
  3. primary output item + closest coords within radius_m (confidence: "coords")
  4. primary output item best match alone (confidence: "output")

Gracefully returns plan_loaded=False when no plan is configured.
"""

from __future__ import annotations

import math
from typing import Any, Literal

from app.infra.catalog import GameCatalog
from app.infra.plan_loader import ResolvedFactoryPlan
from app.parser.domain_extract import short_class_name
from app.schemas import (
    PlanCompareResponse,
    PlanFactoryComparison,
    PlanOutputComparison,
    PlanStationComparison,
    PlanTargetComparison,
    PlanTrainComparison,
)

FG_NONE_DESCRIPTOR = "FGNoneDescriptor"


def _dist_2d_m(x1: float, y1: float, x2: float, y2: float) -> float:
    return math.hypot(x1 - x2, y1 - y2)


def _norm(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _factory_output_rate(factory: Any, item_class: str) -> float | None:
    for out in getattr(factory, "outputs", []) or []:
        if out.item_class == item_class:
            return float(out.rate_per_min)
    return None


def _factory_live_output_rate(
    factory: Any,
    detail: Any | None,
    item_class: str,
    *,
    catalog: GameCatalog | None = None,
    net_item_flows: dict[str, dict[str, dict[str, float]]] | None = None,
    balance_result: Any | None = None,
) -> float:
    """Resolve live output rate (/min) for item_class inside a matched factory.

    Checks net factory outputs first, then net_item_flows, then per-machine or
    recipe_summary production inside the factory, and finally balance_result
    locations so secondary outputs on combined plants are measured accurately.
    """
    direct = _factory_output_rate(factory, item_class)
    if direct is not None:
        return direct

    if detail is not None and detail is not factory:
        det_direct = _factory_output_rate(detail, item_class)
        if det_direct is not None:
            return det_direct

    fid = str(getattr(factory, "factory_id", ""))
    if net_item_flows and fid:
        flow_outs = (net_item_flows.get(fid) or {}).get("outputs") or {}
        if item_class in flow_outs:
            return float(flow_outs[item_class])

    # Inspect live per-machine recipes inside FactoryDetail
    target_detail = detail if detail is not None else factory
    machines = list(getattr(target_detail, "machines", None) or [])
    if machines and catalog is not None:
        prod_live = 0.0
        cons_live = 0.0
        matched_any_prod = False
        for m in machines:
            if getattr(m, "health_status", None) == "standby":
                continue
            rc = getattr(m, "recipe_class", None)
            if not rc:
                continue
            rc_short = short_class_name(str(rc))
            rec = catalog.recipes.get(rc_short) or catalog.recipes.get(str(rc))
            if not rec:
                continue
            clock = max(0.0, float(getattr(m, "clock_pct", 100.0)) / 100.0)
            boost = max(1.0, float(getattr(m, "production_boost_pct", 100.0)) / 100.0)
            eff = max(0.0, float(getattr(m, "efficiency_5m", 0.0)) / 100.0)
            for prod in rec.get("products", []):
                if short_class_name(str(prod.get("item_class", ""))) == item_class:
                    prod_live += float(prod.get("per_min", 0.0)) * clock * boost * eff
                    matched_any_prod = True
            for ing in rec.get("ingredients", []):
                if short_class_name(str(ing.get("item_class", ""))) == item_class:
                    cons_live += float(ing.get("per_min", 0.0)) * clock * eff
        if matched_any_prod:
            return max(0.0, prod_live - cons_live)

    # Fallback: recipe_summary when per-machine list is omitted
    recipe_summary = list(getattr(target_detail, "recipe_summary", None) or [])
    if recipe_summary and catalog is not None:
        prod_live = 0.0
        cons_live = 0.0
        matched_any_prod = False
        for rs in recipe_summary:
            rc = rs.get("recipe_class") if isinstance(rs, dict) else getattr(rs, "recipe_class", None)
            if not rc:
                continue
            rc_short = short_class_name(str(rc))
            rec = catalog.recipes.get(rc_short) or catalog.recipes.get(str(rc))
            if not rec:
                continue
            m_count = int(rs.get("machine_count", 0) if isinstance(rs, dict) else getattr(rs, "machine_count", 0))
            eff = max(
                0.0,
                float(rs.get("avg_efficiency", 0.0) if isinstance(rs, dict) else getattr(rs, "avg_efficiency", 0.0))
                / 100.0,
            )
            for prod in rec.get("products", []):
                if short_class_name(str(prod.get("item_class", ""))) == item_class:
                    prod_live += float(prod.get("per_min", 0.0)) * m_count * eff
                    matched_any_prod = True
            for ing in rec.get("ingredients", []):
                if short_class_name(str(ing.get("item_class", ""))) == item_class:
                    cons_live += float(ing.get("per_min", 0.0)) * m_count * eff
        if matched_any_prod:
            return max(0.0, prod_live - cons_live)

    # Fallback: balance_result.locations_by_item scoped to this factory
    if balance_result is not None and fid:
        locs_by_item = getattr(balance_result, "locations_by_item", None) or {}
        locs = locs_by_item.get(item_class) or []
        prod_loc = 0.0
        cons_loc = 0.0
        matched_any_prod = False
        for loc in locs:
            if getattr(loc, "factory_id", None) != fid:
                continue
            kind = getattr(loc, "kind", None)
            if kind == "producer":
                prod_loc += float(getattr(loc, "rate_per_min", 0.0))
                matched_any_prod = True
            elif kind == "consumer":
                cons_loc += float(getattr(loc, "rate_per_min", 0.0))
        if matched_any_prod:
            return max(0.0, prod_loc - cons_loc)

    return 0.0


def _compare_global_targets(
    plan: ResolvedFactoryPlan,
    balance_result: Any | None,
) -> list[PlanTargetComparison]:
    tol_frac = plan.tolerance_pct / 100.0
    net_live_by_item: dict[str, float] = {}
    if balance_result is not None:
        resp = getattr(balance_result, "response", balance_result)
        for row in getattr(resp, "items", []) or []:
            net_live_by_item[row.item_class] = float(row.net_live)

    results: list[PlanTargetComparison] = []
    for gt in plan.global_targets:
        ic = gt["item_class"]
        target = float(gt["target_net_per_min"])
        actual = net_live_by_item.get(ic, 0.0)
        delta = actual - target
        tol = abs(target) * tol_frac
        if actual < target - tol:
            status: Literal["met", "shortfall", "surplus"] = "shortfall"
        elif actual > target + tol and target > 0.0:
            status = "surplus"
        else:
            status = "met"

        results.append(
            PlanTargetComparison(
                item_class=ic,
                item_name=gt.get("display_name", ic),
                unit=gt.get("unit", "items/min"),
                purpose=str(gt.get("purpose", "other")),
                priority=str(gt.get("priority", "medium")),
                target_net_per_min=round(target, 2),
                actual_net_per_min=round(actual, 2),
                delta_per_min=round(delta, 2),
                status=status,
            )
        )
    return results


def _compare_factories(
    plan: ResolvedFactoryPlan,
    factories_result: Any | None,
    overrides: dict[str, dict[str, Any]] | None,
    *,
    catalog: GameCatalog | None = None,
    balance_result: Any | None = None,
    trains_result: Any | None = None,
) -> tuple[list[PlanFactoryComparison], dict[str, int]]:
    live_factories: list[Any] = []
    detail_by_id: dict[str, Any] = {}
    net_item_flows: dict[str, dict[str, dict[str, float]]] = {}
    station_names_by_key: dict[str, list[str]] = {}

    def _register_station_name(key: str | None, name: str | None) -> None:
        if not key or not name:
            return
        norm_name = _norm(str(name))
        if not norm_name:
            return
        for k in (str(key), short_class_name(str(key))):
            if not k:
                continue
            bucket = station_names_by_key.setdefault(k, [])
            if norm_name not in bucket:
                bucket.append(norm_name)

    if trains_result is not None:
        for st in getattr(trains_result, "stations", None) or []:
            st_names = [
                getattr(st, "raw_name", None),
                getattr(st, "name", None),
                getattr(st, "concise_label", None),
            ]
            st_keys = [
                getattr(st, "station_id", None),
                getattr(st, "actor_id", None),
                getattr(st, "identifier_path", None),
            ]
            for sk in st_keys:
                for sn in st_names:
                    _register_station_name(sk, sn)

    if factories_result is not None:
        live_factories = list(
            getattr(factories_result, "summaries", None)
            or getattr(factories_result, "factories", None)
            or []
        )
        net_item_flows = dict(getattr(factories_result, "net_item_flows", None) or {})
        station_terminals = getattr(factories_result, "station_terminals", None) or {}
        if isinstance(station_terminals, dict):
            for st_key, term in station_terminals.items():
                _register_station_name(st_key, getattr(term, "raw_name", None))
                _register_station_name(st_key, getattr(term, "concise_label", None))
        for attr in ("all_factories", "factories"):
            det_list = getattr(factories_result, attr, None)
            if det_list:
                for det in det_list:
                    dfid = getattr(det, "factory_id", None)
                    if dfid and str(dfid) not in detail_by_id:
                        detail_by_id[str(dfid)] = det
    for lf in live_factories:
        if lf.factory_id not in detail_by_id:
            detail_by_id[lf.factory_id] = lf
        det = detail_by_id.get(lf.factory_id)
        for src in (lf, det):
            if src is None:
                continue
            for ast in getattr(src, "attached_stations", None) or []:
                ast_id = getattr(ast, "station_id", None)
                _register_station_name(ast_id, getattr(ast, "raw_name", None))
                _register_station_name(ast_id, getattr(ast, "concise_label", None))
                _register_station_name(ast_id, getattr(ast, "name", None))

    ov_map = overrides or {}
    # Index manual SQLite linked_plan_id -> factory_key
    manual_by_plan_id: dict[str, str] = {}
    for fkey, ov in ov_map.items():
        lp = ov.get("linked_plan_id")
        if lp:
            manual_by_plan_id[str(lp)] = fkey
    for lf in live_factories:
        lp = getattr(lf, "linked_plan_id", None)
        if lp and str(lp) not in manual_by_plan_id:
            manual_by_plan_id[str(lp)] = lf.factory_id

    live_by_id = {lf.factory_id: lf for lf in live_factories}
    used_live_ids: set[str] = set()
    tol_frac = plan.tolerance_pct / 100.0

    comparisons: list[PlanFactoryComparison] = []
    built_count = 0
    on_target_count = 0

    for pf in plan.factories:
        plan_id = str(pf["plan_id"])
        plan_name = str(pf["name"])
        priority = str(pf.get("priority", "medium"))
        planned_status = str(pf.get("status", "planned"))
        hints = pf.get("match_hints") or {}
        planned_outputs = list(pf.get("outputs", []))

        # Primary output target: keep primary_cls, primary_name, target_rate,
        # actual_rate, and delta_rate locked to the exact same output item.
        hint_primary_cls: str | None = hints.get("primary_output_item_class")
        primary_out: dict[str, Any] | None = None
        has_explicit_primary = any(bool(out.get("is_primary")) for out in planned_outputs)
        if hint_primary_cls:
            for out in planned_outputs:
                if str(out.get("item_class", "")) == hint_primary_cls:
                    primary_out = out
                    break
        if primary_out is None:
            for out in planned_outputs:
                if out.get("is_primary"):
                    primary_out = out
                    break
        if primary_out is None and planned_outputs:
            primary_out = planned_outputs[0]

        primary_cls: str | None = (
            str(primary_out["item_class"]) if primary_out else hint_primary_cls
        )
        match_cls: str | None = hint_primary_cls or primary_cls
        primary_name: str | None = (
            str(primary_out.get("display_name") or primary_out.get("item") or primary_out["item_class"])
            if primary_out
            else None
        )
        target_rate = float(primary_out["target_per_min"]) if primary_out else 0.0
        target_power = (
            float(pf["target_power_mw"]) if pf.get("target_power_mw") is not None else None
        )

        matched: Any | None = None
        confidence: Literal["manual", "station", "coords", "output", "unmatched"] = "unmatched"

        # Priority 1: SQLite linked_plan_id
        manual_fid = manual_by_plan_id.get(plan_id)
        if manual_fid and manual_fid in live_by_id:
            matched = live_by_id[manual_fid]
            confidence = "manual"

        # Priority 2: match_hints.station_names substring match (skip legacy factories)
        if matched is None and hints.get("station_names"):
            hint_tokens = [_norm(s) for s in hints["station_names"] if s]
            best_score = 0
            for lf in live_factories:
                if lf.factory_id in used_live_ids or getattr(lf, "is_legacy", False):
                    continue
                serving_names: list[str] = []
                det = detail_by_id.get(lf.factory_id)
                for src in (lf, det):
                    if src is None:
                        continue
                    for ast in getattr(src, "attached_stations", None) or []:
                        for attr_name in ("raw_name", "name", "concise_label"):
                            val = getattr(ast, attr_name, None)
                            if val:
                                nval = _norm(str(val))
                                if nval and nval not in serving_names:
                                    serving_names.append(nval)
                    for st_ref in (
                        list(getattr(src, "serving_stations", None) or [])
                        + list(getattr(src, "attached_station_ids", None) or [])
                    ):
                        if not st_ref:
                            continue
                        st_s = str(st_ref)
                        resolved = (
                            station_names_by_key.get(st_s)
                            or station_names_by_key.get(short_class_name(st_s))
                            or []
                        )
                        for rn in resolved:
                            if rn not in serving_names:
                                serving_names.append(rn)
                        if not resolved:
                            # Keep direct human names passed in unit tests
                            nref = _norm(st_s)
                            if nref and nref not in serving_names:
                                serving_names.append(nref)
                lname = _norm(lf.name)
                score = 0
                for tok in hint_tokens:
                    if any(tok in st_n for st_n in serving_names) or tok in lname:
                        score += 1
                if score > best_score:
                    best_score = score
                    matched = lf
                    confidence = "station"

        # Priority 3: primary output item + closest coords within radius_m (skip legacy)
        if matched is None and match_cls:
            approx = hints.get("approx_coords_m")
            radius_m = float(hints.get("radius_m", 250.0))
            if isinstance(approx, dict) and "x" in approx and "y" in approx:
                ax = float(approx["x"])
                ay = float(approx["y"])
                best_dist = radius_m
                for lf in live_factories:
                    if lf.factory_id in used_live_ids or getattr(lf, "is_legacy", False):
                        continue
                    rate = _factory_live_output_rate(
                        lf,
                        detail_by_id.get(lf.factory_id),
                        match_cls,
                        catalog=catalog,
                        net_item_flows=net_item_flows,
                        balance_result=balance_result,
                    )
                    if rate <= 0.0:
                        continue
                    d = _dist_2d_m(lf.centroid_m.x, lf.centroid_m.y, ax, ay)
                    if d <= best_dist:
                        best_dist = d
                        matched = lf
                        confidence = "coords"

        # Priority 4: primary output item alone (closest rate; skip legacy)
        if matched is None and match_cls:
            best_diff = float("inf")
            for lf in live_factories:
                if lf.factory_id in used_live_ids or getattr(lf, "is_legacy", False):
                    continue
                rate = _factory_live_output_rate(
                    lf,
                    detail_by_id.get(lf.factory_id),
                    match_cls,
                    catalog=catalog,
                    net_item_flows=net_item_flows,
                    balance_result=balance_result,
                )
                if rate <= 0.0:
                    continue
                diff = abs(rate - target_rate)
                if diff < best_diff:
                    best_diff = diff
                    matched = lf
                    confidence = "output"

        if matched is not None:
            used_live_ids.add(matched.factory_id)
            built_count += 1
            matched_detail = detail_by_id.get(matched.factory_id)

            output_comparisons: list[PlanOutputComparison] = []
            primary_oc: PlanOutputComparison | None = None
            for out in planned_outputs:
                oc_cls = str(out["item_class"])
                oc_name = str(out.get("display_name") or out.get("item") or oc_cls)
                oc_is_primary = (
                    bool(out.get("is_primary", False))
                    if has_explicit_primary
                    else (out is primary_out)
                )
                oc_target = float(out.get("target_per_min", 0.0))
                oc_actual = _factory_live_output_rate(
                    matched,
                    matched_detail,
                    oc_cls,
                    catalog=catalog,
                    net_item_flows=net_item_flows,
                    balance_result=balance_result,
                )
                oc_delta = oc_actual - oc_target
                if oc_target > 0.0:
                    oc_delta_pct = (oc_delta / oc_target) * 100.0
                else:
                    oc_delta_pct = 0.0 if oc_actual <= 0.0 else 100.0
                oc_tol = abs(oc_target) * tol_frac
                if oc_target <= 0.0:
                    oc_status: Literal[
                        "on_target", "under_producing", "over_producing", "not_built"
                    ] = "on_target"
                elif oc_actual < oc_target - oc_tol - 1e-9:
                    oc_status = "under_producing"
                elif oc_actual > oc_target + oc_tol + 1e-9:
                    oc_status = "over_producing"
                else:
                    oc_status = "on_target"

                oc_entry = PlanOutputComparison(
                    item_class=oc_cls,
                    item_name=oc_name,
                    is_primary=oc_is_primary,
                    target_per_min=round(oc_target, 2),
                    actual_per_min=round(oc_actual, 2),
                    delta_per_min=round(oc_delta, 2),
                    delta_pct=round(oc_delta_pct, 2),
                    status=oc_status,
                )
                output_comparisons.append(oc_entry)
                if out is primary_out:
                    primary_oc = oc_entry

            all_outputs_on_target = bool(output_comparisons) and all(
                oc.status in ("on_target", "over_producing") for oc in output_comparisons
            )

            if primary_oc is not None:
                actual_rate = float(primary_oc.actual_per_min)
                delta_rate = float(primary_oc.delta_per_min)
            else:
                actual_rate = (
                    _factory_live_output_rate(
                        matched,
                        matched_detail,
                        primary_cls,
                        catalog=catalog,
                        net_item_flows=net_item_flows,
                        balance_result=balance_result,
                    )
                    if primary_cls
                    else 0.0
                )
                delta_rate = actual_rate - target_rate
            actual_power = round(float(matched.power_mw), 2)
            tol = abs(target_rate) * tol_frac
            if target_rate <= 0.0:
                status: Literal[
                    "on_target", "under_producing", "over_producing", "missing", "unmatched"
                ] = "on_target"
            elif actual_rate < target_rate - tol - 1e-9:
                status = "under_producing"
            elif actual_rate > target_rate + tol + 1e-9:
                status = "over_producing"
            else:
                status = "on_target"

            # Upgrade overall factory status if any secondary planned output is under-producing
            if any(oc.status == "under_producing" for oc in output_comparisons):
                status = "under_producing"

            if status in ("on_target", "over_producing"):
                on_target_count += 1

            comparisons.append(
                PlanFactoryComparison(
                    plan_id=plan_id,
                    plan_name=plan_name,
                    priority=priority,
                    planned_status=planned_status,
                    matched_factory_id=matched.factory_id,
                    matched_factory_name=matched.name,
                    match_confidence=confidence,
                    primary_item_name=primary_name,
                    target_per_min=round(target_rate, 2),
                    actual_per_min=round(actual_rate, 2),
                    delta_per_min=round(delta_rate, 2),
                    target_power_mw=round(target_power, 2) if target_power is not None else None,
                    actual_power_mw=actual_power,
                    status=status,
                    output_comparisons=output_comparisons,
                    all_outputs_on_target=all_outputs_on_target,
                )
            )
        else:
            unmatched_outputs: list[PlanOutputComparison] = []
            for out in planned_outputs:
                oc_cls = str(out["item_class"])
                oc_name = str(out.get("display_name") or out.get("item") or oc_cls)
                oc_is_primary = (
                    bool(out.get("is_primary", False))
                    if has_explicit_primary
                    else (out is primary_out)
                )
                oc_target = float(out.get("target_per_min", 0.0))
                unmatched_outputs.append(
                    PlanOutputComparison(
                        item_class=oc_cls,
                        item_name=oc_name,
                        is_primary=oc_is_primary,
                        target_per_min=round(oc_target, 2),
                        actual_per_min=0.0,
                        delta_per_min=round(-oc_target, 2),
                        delta_pct=-100.0 if oc_target > 0.0 else 0.0,
                        status="not_built",
                    )
                )

            comparisons.append(
                PlanFactoryComparison(
                    plan_id=plan_id,
                    plan_name=plan_name,
                    priority=priority,
                    planned_status=planned_status,
                    matched_factory_id=None,
                    matched_factory_name=None,
                    match_confidence="unmatched",
                    primary_item_name=primary_name,
                    target_per_min=round(target_rate, 2),
                    actual_per_min=0.0,
                    delta_per_min=round(-target_rate, 2),
                    target_power_mw=round(target_power, 2) if target_power is not None else None,
                    actual_power_mw=None,
                    status="missing" if planned_status == "planned" else "unmatched",
                    output_comparisons=unmatched_outputs,
                    all_outputs_on_target=False,
                )
            )

    total = len(plan.factories)
    stats = {
        "factories_total": total,
        "factories_matched": built_count,
        "factories_on_target": on_target_count,
        "build_pct": int(round((built_count / total) * 100.0)) if total > 0 else 100,
        "completion_pct": int(round((on_target_count / total) * 100.0)) if total > 0 else 100,
    }
    return comparisons, stats


def _compare_stations(
    plan: ResolvedFactoryPlan,
    trains_result: Any | None,
) -> list[PlanStationComparison]:
    live_stations = list(getattr(trains_result, "stations", []) or []) if trains_result else []
    results: list[PlanStationComparison] = []

    for ps in plan.stations:
        sid = str(ps["station_id"])
        hint = str(ps["name_hint"])
        hint_norm = _norm(hint)
        is_merged = bool(ps.get("is_merged", False))

        matched = None
        for ls in live_stations:
            ln = _norm(ls.name)
            if ln == hint_norm or hint_norm in ln or ln in hint_norm:
                matched = ls
                break

        if matched is None:
            results.append(
                PlanStationComparison(
                    station_id=sid,
                    name_hint=hint,
                    is_merged=is_merged,
                    matched_station_id=None,
                    matched_station_name=None,
                    bay_mismatches=[],
                    status="missing",
                )
            )
            continue

        plat_by_bay = {p.bay_index: p for p in matched.platforms}
        mismatches: list[str] = []
        for bay in ps.get("bays", []):
            b_idx = int(bay["bay_index"])
            expected_dir = str(bay["direction"])
            expected_item = bay.get("item_class")
            plat = plat_by_bay.get(b_idx)
            if plat is None:
                mismatches.append(f"Bay {b_idx}: missing platform (expected {expected_dir})")
                continue
            if expected_dir == "empty":
                if plat.platform_kind != "empty":
                    mismatches.append(f"Bay {b_idx}: expected empty platform, found {plat.platform_kind}")
                continue
            expected_is_load = expected_dir == "load"
            if plat.is_load_mode is not None and plat.is_load_mode != expected_is_load:
                actual_dir = "load" if plat.is_load_mode else "unload"
                mismatches.append(
                    f"Bay {b_idx}: mode is {actual_dir.upper()}, plan expects {expected_dir.upper()}"
                )
            if expected_item and plat.inventory:
                inv_classes = {i.item_class for i in plat.inventory}
                if expected_item not in inv_classes:
                    mismatches.append(
                        f"Bay {b_idx}: inventory holds {sorted(inv_classes)}, plan expects {expected_item}"
                    )

        results.append(
            PlanStationComparison(
                station_id=sid,
                name_hint=hint,
                is_merged=is_merged,
                matched_station_id=matched.station_id,
                matched_station_name=matched.name,
                bay_mismatches=mismatches,
                status="matched" if not mismatches else "mismatch",
            )
        )

    return results


def _compare_trains(
    plan: ResolvedFactoryPlan,
    trains_result: Any | None,
) -> list[PlanTrainComparison]:
    live_trains = list(getattr(trains_result, "trains", []) or []) if trains_result else []
    results: list[PlanTrainComparison] = []

    for pr in plan.train_routes:
        route_id = str(pr["route_id"])
        plan_name = str(pr["name"])
        locked = bool(pr.get("locked", False))
        fleet_planned = int(pr.get("fleet_count", 1))
        consist_planned = pr.get("consist")
        expected_loop = (
            float(pr["expected_loop_min"]) if pr.get("expected_loop_min") is not None else None
        )
        name_hint = _norm(str(pr.get("train_name_hint") or plan_name))
        planned_stop_hints = [
            _norm(str(s.get("station_name_hint") or s.get("station_id") or ""))
            for s in pr.get("stops", [])
        ]

        matched_trains: list[Any] = []
        for lt in live_trains:
            tn = _norm(lt.name)
            if name_hint and (name_hint in tn or tn in name_hint):
                matched_trains.append(lt)
                continue
            # Secondary match: >= 2 planned stops appear in the train's timetable
            if len(planned_stop_hints) >= 2:
                live_stop_names = [_norm(s.station_name) for s in (getattr(lt, "stops", []) or [])]
                overlap = sum(
                    1
                    for sh in planned_stop_hints
                    if sh and any(sh in ln or ln in sh for ln in live_stop_names)
                )
                if overlap >= min(2, len(planned_stop_hints)):
                    matched_trains.append(lt)

        if not matched_trains:
            results.append(
                PlanTrainComparison(
                    route_id=route_id,
                    plan_name=plan_name,
                    locked=locked,
                    fleet_count_planned=fleet_planned,
                    fleet_count_actual=0,
                    matched_train_ids=[],
                    consist_planned=consist_planned,
                    consist_actual=None,
                    expected_loop_min=expected_loop,
                    actual_loop_min=None,
                    issues=["No matching live train found."],
                    status="missing",
                )
            )
            continue

        issues: list[str] = []
        if len(matched_trains) != fleet_planned:
            issues.append(
                f"Fleet size mismatch: {len(matched_trains)} live vs {fleet_planned} planned."
            )

        lead = matched_trains[0]
        actual_consist = lead.consist
        if consist_planned and actual_consist.replace("r", "") != consist_planned.replace("r", ""):
            issues.append(f"Consist {actual_consist} differs from planned {consist_planned}.")

        actual_loop = round(float(lead.est_loop_min), 2) if lead.est_loop_min else None
        if expected_loop is not None and actual_loop is not None:
            if actual_loop > expected_loop * (1.0 + plan.tolerance_pct / 100.0):
                issues.append(
                    f"Loop time {actual_loop:.1f} min exceeds planned {expected_loop:.1f} min."
                )

        # Check stop coverage on lead train
        live_stops = getattr(lead, "stops", []) or []
        live_stop_names = [_norm(s.station_name) for s in live_stops]
        for sh in planned_stop_hints:
            if sh and not any(sh in ln or ln in sh for ln in live_stop_names):
                issues.append(f"Missing planned stop matching '{sh}'.")

        results.append(
            PlanTrainComparison(
                route_id=route_id,
                plan_name=plan_name,
                locked=locked,
                fleet_count_planned=fleet_planned,
                fleet_count_actual=len(matched_trains),
                matched_train_ids=[t.train_id for t in matched_trains],
                consist_planned=consist_planned,
                consist_actual=actual_consist,
                expected_loop_min=expected_loop,
                actual_loop_min=actual_loop,
                issues=issues,
                status="matched" if not issues else "mismatch",
            )
        )

    return results


def compare_plan(
    plan: ResolvedFactoryPlan | None,
    catalog: GameCatalog,
    *,
    snapshot_id: int = 0,
    save_hash: str = "",
    factories_result: Any | None = None,
    trains_result: Any | None = None,
    balance_result: Any | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
    play_duration_sec: int = 0,
    delta_play_sec: int | None = None,
    simulation_paused: bool = False,
) -> PlanCompareResponse:
    """Compare live save analysis results against a loaded factory-plan.v1.json."""
    if plan is None:
        return PlanCompareResponse(
            snapshot_id=snapshot_id,
            save_hash=save_hash,
            plan_loaded=False,
            plan_name=None,
            phase=None,
            tolerance_pct=5.0,
            play_duration_sec=int(play_duration_sec),
            delta_play_sec=delta_play_sec,
            simulation_paused=bool(simulation_paused),
            global_targets=[],
            factories=[],
            trains=[],
            stations=[],
            summary={"configured": 0},
        )

    targets = _compare_global_targets(plan, balance_result)
    factories, fac_stats = _compare_factories(
        plan,
        factories_result,
        overrides,
        catalog=catalog,
        balance_result=balance_result,
        trains_result=trains_result,
    )
    stations = _compare_stations(plan, trains_result)
    trains = _compare_trains(plan, trains_result)

    summary = {
        "configured": 1,
        "targets_total": len(targets),
        "targets_met": sum(1 for t in targets if t.status in ("met", "surplus")),
        **fac_stats,
        "stations_total": len(stations),
        "stations_matched": sum(1 for s in stations if s.status == "matched"),
        "trains_total": len(trains),
        "trains_matched": sum(1 for t in trains if t.status == "matched"),
    }

    return PlanCompareResponse(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        plan_loaded=True,
        plan_name=plan.plan_name,
        phase=plan.phase,
        tolerance_pct=plan.tolerance_pct,
        play_duration_sec=int(play_duration_sec),
        delta_play_sec=delta_play_sec,
        simulation_paused=bool(simulation_paused),
        global_targets=targets,
        factories=factories,
        trains=trains,
        stations=stations,
        summary=summary,
    )
