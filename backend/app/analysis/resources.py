"""Resource node and extraction audit engine.

Combines exact 3D world coordinates from persistent level resource node actors
(459 BP_ResourceNode_C, 31 geysers, 17 fracking cores, 118 fracking satellites)
with world_resource_nodes.json (+ optional custom uploaded lookup) and tapped
miner/extractor attachments.

Honesty guarantee:
- Base resource type and purity are EditInstanceOnly in UE headers and are not
  serialized in .sav files.
- Untapped nodes without a lookup entry are honestly marked
  `resource_name="Untapped (purity unmapped)"` and `purity="unmapped"`.
- Highlights Mk.1/Mk.2 miners and under-clocked extractors as upgrade
  opportunities (`underutilized=True`).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Literal

from app.infra.catalog import GameCatalog
from app.parser.domain_extract import (
    FactoryBuildingData,
    ResourceNodeData,
    extract_factory_buildings,
    extract_factory_connections,
    extract_pipe_connections,
    extract_pipe_networks,
    extract_resource_nodes,
    short_class_name,
    unreal_cm_to_m,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    ResourceNodeDetail,
    ResourcesAuditResponse,
    ResourceSummaryRow,
    Vec3M,
)

DEFAULT_RESOURCE_LOOKUP_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "world_resource_nodes.json"
)

PURITY_MULTIPLIERS: dict[str, float] = {
    "impure": 0.5,
    "normal": 1.0,
    "pure": 2.0,
}

# Theoretical max extraction rate on a Normal node at 250% clock with highest tier
MAX_MINER_BASE_RATE_NORMAL: float = 240.0  # Miner Mk.3 @ 100% on Normal
MAX_BELT_CAP_PER_MIN: float = 1200.0  # Mk.6 belt cap
MAX_OIL_BASE_RATE_NORMAL: float = 120.0  # Oil Extractor @ 100% on Normal (m3/min)
MAX_PIPE_CAP_M3_MIN: float = 600.0  # Mk.2 pipe cap
MAX_FRACKING_BASE_RATE_NORMAL: float = 60.0  # Resource Well Extractor @ 100% on Normal (m3/min)


def _normalize_purity(raw: str | None) -> Literal["impure", "normal", "pure", "unmapped"]:
    if not raw:
        return "unmapped"
    lower = raw.strip().lower()
    if "impure" in lower or lower == "rp_inpure":
        return "impure"
    if "pure" in lower and "impure" not in lower and "inpure" not in lower:
        return "pure"
    if "normal" in lower:
        return "normal"
    return "unmapped"


def load_resource_node_lookup(
    default_path: Path | None = None,
    custom_path: Path | None = None,
) -> dict[str, dict[str, str]]:
    """Load bundled world_resource_nodes.json and overlay optional custom lookup JSON.

    Supports either `{"nodes": {instance_name: {"resource_class": ..., "purity": ...}}}`
    or a flat `{instance_name: {"resource_class": ..., "purity": ...}}` mapping.
    """
    merged: dict[str, dict[str, str]] = {}
    for path in (default_path or DEFAULT_RESOURCE_LOOKUP_PATH, custom_path):
        if path is None or not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        entries = raw.get("nodes", raw) if isinstance(raw, dict) else {}
        if not isinstance(entries, dict):
            continue
        for key, val in entries.items():
            if not isinstance(val, dict):
                continue
            entry = {
                "resource_class": str(val.get("resource_class") or val.get("resource") or "").strip(),
                "purity": str(val.get("purity") or "").strip(),
            }
            merged[str(key)] = entry
            short_key = short_class_name(str(key))
            if short_key and short_key not in merged:
                merged[short_key] = entry
    return merged


def _lookup_node_entry(
    lookup: dict[str, dict[str, str]],
    actor_id: str,
) -> dict[str, str] | None:
    if actor_id in lookup:
        return lookup[actor_id]
    short = short_class_name(actor_id)
    return lookup.get(short)


def _extractor_base_rate(short_cls: str, catalog: GameCatalog) -> tuple[float, bool]:
    """Return (normal_100pct_rate_per_min, is_fluid_extractor)."""
    meta = catalog.buildings.get(short_cls, {})
    base = float(meta.get("base_rate_per_min", 0.0))
    if short_cls in ("Build_OilPump_C", "Build_WaterPump_C", "Build_FrackingExtractor_C"):
        # Catalog stores fluid base_rate_per_min in liters/min (e.g. 120000 -> 120 m3/min)
        rate_m3 = base / 1000.0 if base > 1000.0 else base
        if rate_m3 <= 0.0:
            if short_cls == "Build_OilPump_C":
                rate_m3 = 120.0
            elif short_cls == "Build_WaterPump_C":
                rate_m3 = 120.0
            else:
                rate_m3 = 60.0
        return rate_m3, True
    if base <= 0.0:
        if short_cls == "Build_MinerMk1_C":
            base = 60.0
        elif short_cls == "Build_MinerMk2_C":
            base = 120.0
        elif short_cls == "Build_MinerMk3_C":
            base = 240.0
    return base, False


def _dist_3d_m(a_cm: tuple[float, float, float], b_cm: tuple[float, float, float]) -> float:
    dx = (a_cm[0] - b_cm[0]) / 100.0
    dy = (a_cm[1] - b_cm[1]) / 100.0
    dz = (a_cm[2] - b_cm[2]) / 100.0
    return math.sqrt(dx * dx + dy * dy + dz * dz)


_RAW_SOLID_RESOURCE_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_OreIron_C",
        "Desc_OreCopper_C",
        "Desc_Stone_C",
        "Desc_Coal_C",
        "Desc_OreGold_C",
        "Desc_RawQuartz_C",
        "Desc_Sulfur_C",
        "Desc_OreBauxite_C",
        "Desc_OreUranium_C",
        "Desc_SAM_C",
    }
)


def _extractor_live_duty_cycle(
    ext: FactoryBuildingData,
    unpowered_ids: set[str] | None = None,
) -> float:
    """Return live duty cycle [0.0, 1.0] matching BalanceSheetView live efficiency."""
    if ext.is_production_paused:
        return 0.0
    if unpowered_ids and ext.actor_id in unpowered_ids:
        return 0.0
    if ext.last_prod_dur > 0.0:
        return max(0.0, min(1.0, ext.last_prod_produce_dur / ext.last_prod_dur))
    if ext.current_prod_dur > 0.0:
        return max(0.0, min(1.0, ext.current_prod_produce_dur / ext.current_prod_dur))
    return 1.0 if ext.is_producing else 0.0


def _resolve_traced_extractor_resources(
    world: SaveWorld,
    catalog: GameCatalog,
    all_buildings: list[FactoryBuildingData],
    unresolved_extractors: list[FactoryBuildingData],
    factories_result: Any | None,
) -> dict[str, str]:
    """Resolve resource_class for tapped extractors with empty output_inventory.

    Checks factories_result.factory_extractors first, then belt_item_map / pipe networks,
    and finally traces connected belts/pipes directly from the world if needed.
    """
    resolved: dict[str, str] = {}
    if not unresolved_extractors:
        return resolved

    target_ids = {ext.actor_id for ext in unresolved_extractors}
    extracted = getattr(factories_result, "extracted", None) if factories_result is not None else None
    belt_item_map: dict[str, str] = (
        dict(getattr(factories_result, "belt_item_map", None) or {})
        if factories_result is not None
        else {}
    )

    # 1. Check factories_result.factory_extractors
    if factories_result is not None:
        for ext_list in (getattr(factories_result, "factory_extractors", None) or {}).values():
            for fe in ext_list or []:
                aid = str(getattr(fe, "actor_id", "") or "")
                rc = getattr(fe, "resource_class", None)
                if aid in target_ids and rc and aid not in resolved:
                    resolved[aid] = short_class_name(str(rc))

    remaining = [ext for ext in unresolved_extractors if ext.actor_id not in resolved]
    if not remaining:
        return resolved

    # 2. Fluid extractors via pipe networks
    fluid_rem = [
        ext
        for ext in remaining
        if ext.short_class in ("Build_FrackingExtractor_C", "Build_OilPump_C", "Build_WaterPump_C")
    ]
    if fluid_rem:
        pipe_networks = (
            extracted.pipe_networks
            if extracted is not None
            else (extract_pipe_networks(world) if hasattr(world, "decode_class") else [])
        )
        pipe_conns = (
            extracted.pipe_connections
            if extracted is not None
            else (extract_pipe_connections(world) if hasattr(world, "decode_class") else [])
        )
        net_fluid = {
            pn.pipe_network_id: short_class_name(pn.fluid_descriptor)
            for pn in pipe_networks
            if pn.fluid_descriptor
        }
        actor_fluid: dict[str, str] = {}
        for pc in pipe_conns:
            if pc.pipe_network_id in net_fluid and pc.outer_path:
                actor_fluid[pc.outer_path] = net_fluid[pc.pipe_network_id]
        for pn in pipe_networks:
            if pn.fluid_descriptor:
                fl = short_class_name(pn.fluid_descriptor)
                for ref in pn.integrant_refs:
                    actor_fluid.setdefault(ref, fl)
                    if "." in ref:
                        actor_fluid.setdefault(ref.rsplit(".", 1)[0], fl)
        for ext in fluid_rem:
            fl = actor_fluid.get(ext.actor_id)
            if fl:
                resolved[ext.actor_id] = fl

    remaining = [ext for ext in unresolved_extractors if ext.actor_id not in resolved]
    if not remaining:
        return resolved

    # 3. Solid miners via connected factory_connections -> belt_item_map or downstream machine recipe/buffer
    fconns = (
        extracted.factory_connections
        if extracted is not None
        else (extract_factory_connections(world) if hasattr(world, "decode_class") else [])
    )
    if not fconns:
        return resolved

    fc_by_id = {fc.component_id: fc for fc in fconns}
    adj_out: dict[str, list[str]] = defaultdict(list)
    for fc in fconns:
        if not fc.connected_component:
            continue
        other = fc_by_id.get(fc.connected_component)
        if other is None or not fc.outer_path or not other.outer_path or fc.outer_path == other.outer_path:
            continue
        cid_l = fc.component_id.lower()
        oid_l = other.component_id.lower()
        if ("output" in cid_l or "conveyorany" in cid_l) and ("input" in oid_l or "conveyorany" in oid_l):
            adj_out[fc.outer_path].append(other.outer_path)
        elif ("output" in oid_l or "conveyorany" in oid_l) and ("input" in cid_l or "conveyorany" in cid_l):
            adj_out[other.outer_path].append(fc.outer_path)
        else:
            adj_out[fc.outer_path].append(other.outer_path)
            adj_out[other.outer_path].append(fc.outer_path)

    building_by_id = {b.actor_id: b for b in all_buildings}

    for ext in remaining:
        q: deque[tuple[str, int]] = deque([(ext.actor_id, 0)])
        seen: set[str] = {ext.actor_id}
        found_rc: str | None = None
        while q and found_rc is None:
            cur, depth = q.popleft()
            if depth >= 30:
                continue
            for nb in adj_out.get(cur, ()):
                if nb in seen:
                    continue
                seen.add(nb)
                tr_ic = belt_item_map.get(nb)
                if tr_ic and (tr_ic in _RAW_SOLID_RESOURCE_CLASSES or not catalog.is_fluid(tr_ic)):
                    found_rc = tr_ic
                    break
                nb_b = building_by_id.get(nb)
                if nb_b is not None:
                    # Check downstream building input inventory for raw resources
                    for inv in nb_b.input_inventory:
                        if inv.item_short_class in _RAW_SOLID_RESOURCE_CLASSES:
                            found_rc = inv.item_short_class
                            break
                    if found_rc:
                        break
                    # Check downstream production recipe raw-resource ingredients
                    if nb_b.category == "production" and nb_b.recipe_class:
                        rec = catalog.recipes.get(short_class_name(nb_b.recipe_class))
                        if rec:
                            raw_ings = [
                                ing["item_class"]
                                for ing in rec.get("ingredients", [])
                                if ing.get("item_class") in _RAW_SOLID_RESOURCE_CLASSES
                            ]
                            if len(raw_ings) == 1:
                                found_rc = raw_ings[0]
                                break
                    elif nb_b.category == "generator" and nb_b.current_fuel_class:
                        fc_short = short_class_name(nb_b.current_fuel_class)
                        if fc_short in _RAW_SOLID_RESOURCE_CLASSES:
                            found_rc = fc_short
                            break
                    if nb_b.category in ("production", "generator", "extractor", "sink"):
                        continue
                q.append((nb, depth + 1))
        if found_rc:
            resolved[ext.actor_id] = found_rc

    return resolved


def analyze_resources(
    world: SaveWorld,
    catalog: GameCatalog,
    *,
    snapshot_id: int = 0,
    save_hash: str = "",
    lookup: dict[str, dict[str, str]] | None = None,
    buildings: list[FactoryBuildingData] | None = None,
    factories_result: Any | None = None,
) -> ResourcesAuditResponse:
    """Audit all persistent resource nodes, geysers, fracking wells, and attached miners."""
    nodes: list[ResourceNodeData] = extract_resource_nodes(world)
    all_buildings: list[FactoryBuildingData] = (
        buildings
        if buildings is not None
        else extract_factory_buildings(world, include_inventories=True)
    )
    node_lookup = lookup if lookup is not None else load_resource_node_lookup()

    # Map extractors (and geothermal generators) to their resource node actor_id
    extractor_by_node: dict[str, FactoryBuildingData] = {}
    unlinked_extractors: list[FactoryBuildingData] = []
    for b in all_buildings:
        if b.category == "extractor" or b.short_class == "Build_GeneratorGeoThermal_C":
            if b.extractable_resource:
                extractor_by_node[b.extractable_resource] = b
                extractor_by_node[short_class_name(b.extractable_resource)] = b
            elif b.short_class != "Build_WaterPump_C":
                unlinked_extractors.append(b)

    # Spatial fallback (within 15m) for any geothermal / fracking extractor lacking mExtractableResource
    if unlinked_extractors:
        for ext in unlinked_extractors:
            best_node: ResourceNodeData | None = None
            best_dist = 15.0
            for node in nodes:
                if node.actor_id in extractor_by_node:
                    continue
                d = _dist_3d_m(ext.pos_cm, node.pos_cm)
                if d < best_dist:
                    best_dist = d
                    best_node = node
            if best_node is not None:
                extractor_by_node[best_node.actor_id] = ext

    # Pre-resolve resource_class for tapped extractors lacking lookup & output_inventory
    unpowered_ids: set[str] = set()
    if factories_result is not None:
        unpowered_ids = set(getattr(factories_result, "unpowered_machine_ids", None) or ())

    unresolved_tapped: list[FactoryBuildingData] = []
    for node in nodes:
        ext = extractor_by_node.get(node.actor_id) or extractor_by_node.get(
            short_class_name(node.actor_id)
        )
        if ext is None:
            continue
        l_entry = _lookup_node_entry(node_lookup, node.actor_id)
        has_lookup_rc = bool(l_entry and l_entry.get("resource_class", ""))
        if (
            not has_lookup_rc
            and not node.resource_class_override
            and not ext.output_inventory
            and ext.short_class
            not in ("Build_OilPump_C", "Build_WaterPump_C", "Build_GeneratorGeoThermal_C")
        ):
            unresolved_tapped.append(ext)

    traced_ext_resources = _resolve_traced_extractor_resources(
        world, catalog, all_buildings, unresolved_tapped, factories_result
    )

    node_details: list[ResourceNodeDetail] = []
    tapped_count = 0
    unmapped_purity_count = 0

    # Summary accumulator by resource_class
    summary_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "resource_name": "",
            "total_nodes": 0,
            "tapped_nodes": 0,
            "current_extraction": 0.0,
            "max_extraction": 0.0,
            "has_max": False,
            "unit": "items/min",
        }
    )

    for node in nodes:
        x_m, y_m, z_m = unreal_cm_to_m(node.pos_cm)
        ext = extractor_by_node.get(node.actor_id) or extractor_by_node.get(
            short_class_name(node.actor_id)
        )
        is_tapped = ext is not None
        if is_tapped:
            tapped_count += 1

        # Resolve resource_class and purity from lookup -> node overrides -> extractor evidence
        l_entry = _lookup_node_entry(node_lookup, node.actor_id)
        res_class: str | None = None
        purity: Literal["impure", "normal", "pure", "unmapped"] = "unmapped"

        if l_entry:
            raw_rc = l_entry.get("resource_class", "")
            if raw_rc:
                try:
                    res_class = catalog.resolve_item(raw_rc)
                except ValueError:
                    res_class = short_class_name(raw_rc)
            purity = _normalize_purity(l_entry.get("purity"))

        if not res_class and node.resource_class_override:
            res_class = short_class_name(node.resource_class_override)
        if purity == "unmapped" and node.purity_override:
            purity = _normalize_purity(node.purity_override)

        # Enrich tapped nodes from attached extractor
        miner_actor_id: str | None = None
        miner_class: str | None = None
        miner_name: str | None = None
        clock_pct = 0.0
        current_rate = 0.0
        max_possible_rate: float | None = None
        underutilized = False

        if ext is not None:
            miner_actor_id = ext.actor_id
            miner_class = ext.short_class
            miner_name = catalog.buildings.get(ext.short_class, {}).get(
                "display_name", ext.short_class
            )
            clock_pct = round(max(0.0, ext.current_potential) * 100.0, 2)

            if not res_class:
                if ext.output_inventory:
                    res_class = ext.output_inventory[0].item_short_class
                elif ext.short_class == "Build_OilPump_C":
                    res_class = "Desc_LiquidOil_C"
                elif ext.short_class == "Build_WaterPump_C":
                    res_class = "Desc_Water_C"
                elif ext.short_class == "Build_GeneratorGeoThermal_C":
                    res_class = "Geothermal"
                elif ext.actor_id in traced_ext_resources:
                    res_class = traced_ext_resources[ext.actor_id]

            base_rate, is_fluid_ext = _extractor_base_rate(ext.short_class, catalog)
            purity_mult = PURITY_MULTIPLIERS.get(purity, 1.0)
            if base_rate > 0.0:
                duty = _extractor_live_duty_cycle(ext, unpowered_ids)
                current_rate = round(
                    base_rate * purity_mult * max(0.0, ext.current_potential) * duty, 2
                )

            # Upgrade opportunity detection: Mk.1/Mk.2 miners or under-clocked (<245%) extractors
            if ext.short_class in ("Build_MinerMk1_C", "Build_MinerMk2_C"):
                underutilized = True
            elif (
                ext.short_class in ("Build_MinerMk3_C", "Build_OilPump_C", "Build_FrackingSmasher_C")
                and clock_pct < 245.0
            ):
                underutilized = True

        # Compute max possible extraction rate when purity is known
        if purity != "unmapped":
            pm = PURITY_MULTIPLIERS[purity]
            if node.node_kind == "node":
                if res_class == "Desc_LiquidOil_C":
                    max_possible_rate = round(min(MAX_PIPE_CAP_M3_MIN, MAX_OIL_BASE_RATE_NORMAL * pm * 2.5), 2)
                else:
                    max_possible_rate = round(min(MAX_BELT_CAP_PER_MIN, MAX_MINER_BASE_RATE_NORMAL * pm * 2.5), 2)
            elif node.node_kind == "fracking_satellite":
                max_possible_rate = round(min(MAX_PIPE_CAP_M3_MIN, MAX_FRACKING_BASE_RATE_NORMAL * pm * 2.5), 2)
        else:
            unmapped_purity_count += 1

        # Display name (honest fallback for unmapped untapped nodes)
        if res_class == "Geothermal":
            res_name = "Geothermal Geyser"
        elif res_class and res_class in catalog.items:
            res_name = catalog.items[res_class].get("display_name", res_class)
        elif res_class:
            res_name = res_class
        elif node.node_kind == "geyser":
            res_name = "Geothermal Geyser (purity unmapped)" if purity == "unmapped" else "Geothermal Geyser"
        elif not is_tapped:
            res_name = "Untapped (purity unmapped)"
        else:
            res_name = "Tapped (unmapped resource)"

        detail = ResourceNodeDetail(
            actor_id=node.actor_id,
            instance_name=short_class_name(node.actor_id),
            node_kind=node.node_kind,
            pos_m=Vec3M(x=round(x_m, 2), y=round(y_m, 2), z=round(z_m, 2)),
            resource_class=res_class,
            resource_name=res_name,
            purity=purity,
            is_tapped=is_tapped,
            miner_actor_id=miner_actor_id,
            miner_class=miner_class,
            miner_name=miner_name,
            clock_pct=clock_pct,
            current_rate_per_min=current_rate,
            max_possible_rate_per_min=max_possible_rate,
            underutilized=underutilized,
        )
        node_details.append(detail)

        # Aggregate summary by resource_class (never label is_tapped=True buckets "Untapped")
        if res_class:
            sum_key = res_class
        elif node.node_kind == "geyser":
            sum_key = "Geothermal"
        elif is_tapped:
            sum_key = "tapped_unmapped"
        else:
            sum_key = "unmapped"
        acc = summary_acc[sum_key]
        if not acc["resource_name"]:
            if sum_key == "unmapped":
                acc["resource_name"] = "Untapped (purity unmapped)"
            elif sum_key == "tapped_unmapped":
                acc["resource_name"] = "Tapped (unmapped resource)"
                if ext is not None and ext.short_class in (
                    "Build_OilPump_C",
                    "Build_WaterPump_C",
                    "Build_FrackingExtractor_C",
                ):
                    acc["unit"] = "m3/min"
            elif sum_key == "Geothermal":
                acc["resource_name"] = "Geothermal Geyser"
            elif sum_key in catalog.items:
                acc["resource_name"] = catalog.items[sum_key].get("display_name", sum_key)
                acc["unit"] = catalog.get_rate_unit(sum_key)
            else:
                acc["resource_name"] = sum_key
        acc["total_nodes"] += 1
        if is_tapped:
            acc["tapped_nodes"] += 1
            acc["current_extraction"] += current_rate
        if max_possible_rate is not None:
            acc["max_extraction"] += max_possible_rate
            acc["has_max"] = True

    summary_rows: list[ResourceSummaryRow] = [
        ResourceSummaryRow(
            resource_class=rc,
            resource_name=acc["resource_name"],
            total_nodes=acc["total_nodes"],
            tapped_nodes=acc["tapped_nodes"],
            current_extraction_per_min=round(acc["current_extraction"], 2),
            max_extraction_per_min=round(acc["max_extraction"], 2) if acc["has_max"] else None,
            unit=acc["unit"],
        )
        for rc, acc in sorted(
            summary_acc.items(),
            key=lambda kv: (
                kv[0] in ("unmapped", "tapped_unmapped"),
                kv[0] == "unmapped",
                -kv[1]["tapped_nodes"],
                -kv[1]["total_nodes"],
                kv[0],
            ),
        )
    ]

    # Sort nodes: tapped + underutilized first, then tapped, then mapped untapped, then unmapped
    node_details.sort(
        key=lambda n: (
            not n.is_tapped,
            not n.underutilized,
            n.purity == "unmapped",
            n.resource_name,
            n.instance_name,
        )
    )

    return ResourcesAuditResponse(
        snapshot_id=snapshot_id,
        save_hash=save_hash,
        total_nodes=len(node_details),
        tapped_nodes=tapped_count,
        unmapped_purity_count=unmapped_purity_count,
        summary_by_resource=summary_rows,
        nodes=node_details,
    )
