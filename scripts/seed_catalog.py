#!/usr/bin/env python3
"""Seed Satisfactory 1.2.6 game catalog from read-only Docs/en-US.json.

Reads UTF-16LE Docs/en-US.json without ever modifying the source directory,
and writes structured catalog_1_2.json for backend analysis and schema resolution.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

DEFAULT_DOCS_PATH = Path(
    "/mnt/c/Program Files (x86)/Steam/steamapps/common/Satisfactory/"
    "CommunityResources/Docs/en-US.json"
)
DEFAULT_OUTPUT_PATH = (
    Path(__file__).resolve().parent.parent / "backend" / "app" / "data" / "catalog_1_2.json"
)

STACK_SIZE_MAP: dict[str, int] = {
    "SS_ONE": 1,
    "SS_SMALL": 50,
    "SS_MEDIUM": 100,
    "SS_BIG": 200,
    "SS_HUGE": 500,
    "SS_FLUID": 50000,
}

ITEM_NATIVE_CLASSES: set[str] = {
    "FGItemDescriptor",
    "FGResourceDescriptor",
    "FGItemDescriptorBiomass",
    "FGItemDescriptorNuclearFuel",
    "FGItemDescriptorPowerBoosterFuel",
    "FGConsumableDescriptor",
    "FGPowerShardDescriptor",
    "FGEquipmentDescriptor",
    "FGAmmoTypeProjectile",
    "FGAmmoTypeSpreadshot",
    "FGAmmoTypeInstantHit",
}

BUILDING_CATEGORY_BY_NATIVE: dict[str, str] = {
    "FGBuildableManufacturer": "manufacturer",
    "FGBuildableManufacturerVariablePower": "variable_manufacturer",
    "FGBuildableGeneratorFuel": "generator",
    "FGBuildableGeneratorNuclear": "generator",
    "FGBuildableGeneratorGeoThermal": "generator",
    "FGBuildableResourceExtractor": "extractor",
    "FGBuildableWaterPump": "extractor",
    "FGBuildableFrackingExtractor": "extractor",
    "FGBuildableFrackingActivator": "extractor",
    "FGBuildableConveyorBelt": "belt",
    "FGBuildableConveyorLift": "lift",
    "FGBuildablePipeline": "pipe",
    "FGBuildablePipelinePump": "pipe",
    "FGBuildablePipelineJunction": "pipe",
    "FGBuildablePipeReservoir": "storage",
    "FGBuildableStorage": "storage",
    "FGCentralStorageContainer": "storage",
    "FGBuildableRailroadStation": "train_station",
    "FGBuildableTrainPlatformCargo": "train_platform",
    "FGBuildableTrainPlatformEmpty": "train_platform",
    "FGBuildableRailroadSignal": "rail_signal",
    "FGBuildableRailroadTrack": "rail_track",
    "FGBuildablePowerStorage": "power_storage",
    "FGBuildablePowerBooster": "power_booster",
    "FGBuildableResourceSink": "sink",
    "FGBuildableAttachmentSplitter": "splitter_merger",
    "FGBuildableSplitterSmart": "splitter_merger",
    "FGBuildableAttachmentMerger": "splitter_merger",
    "FGBuildableMergerPriority": "splitter_merger",
    "FGBuildableDockingStation": "vehicle_station",
    "FGBuildableDroneStation": "drone_station",
    "FGBuildablePortal": "portal",
    "FGBuildablePortalSatellite": "portal",
    "FGBuildableRadarTower": "radar",
    "FGBuildableSpaceElevator": "space_elevator",
    "FGBuildableCircuitSwitch": "power_switch",
    "FGBuildablePriorityPowerSwitch": "power_switch",
}

_ITEM_AMOUNT_RE = re.compile(
    r"ItemClass=\"[^\"]*\.([A-Za-z0-9_]+)'?\"\s*,\s*Amount=([0-9]+)"
)
_CLASS_PATH_RE = re.compile(r"\"([^\"]+)\"")
_COLOR_RE = re.compile(r"\(B=(\d+),G=(\d+),R=(\d+),A=(\d+)\)")


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return default


def _short_name(class_name: str) -> str:
    name = class_name
    for prefix in ("Desc_", "Recipe_", "Build_", "BP_"):
        if name.startswith(prefix):
            name = name[len(prefix) :]
            break
    if name.endswith("_C"):
        name = name[:-2]
    return name


def _deterministic_color(key: str) -> str:
    digest = hashlib.md5(key.encode("utf-8")).digest()
    # Keep colors bright and saturated enough for a dark CAD theme
    r = 90 + (digest[0] % 140)
    g = 90 + (digest[1] % 140)
    b = 90 + (digest[2] % 140)
    return f"#{r:02x}{g:02x}{b:02x}"


def _parse_color(raw: str | None, fallback_key: str) -> str:
    if raw:
        m = _COLOR_RE.search(raw)
        if m:
            b, g, r, _a = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
            if not (r == 255 and g == 255 and b == 255) and not (r == 0 and g == 0 and b == 0):
                return f"#{r:02x}{g:02x}{b:02x}"
    return _deterministic_color(fallback_key)


def _extract_native_class(raw_native: str) -> str:
    return raw_native.split(".")[-1].rstrip("'")


def _parse_item_amounts(raw: str) -> list[tuple[str, int]]:
    if not raw:
        return []
    return [(m.group(1), int(m.group(2))) for m in _ITEM_AMOUNT_RE.finditer(raw)]


def _parse_produced_in(raw: str) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for m in _CLASS_PATH_RE.finditer(raw):
        token = m.group(1).strip("'\"")
        cls = token.split(".")[-1].rstrip("'")
        if cls and cls not in out:
            out.append(cls)
    return out


def parse_docs_json_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Parse Docs/en-US.json bytes (UTF-16 or UTF-8) into the catalog dict."""
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw_bytes[:200]:
        text = raw_bytes.decode("utf-16")
    else:
        text = raw_bytes.decode("utf-8-sig")
    blocks: list[dict[str, Any]] = json.loads(text)

    items: dict[str, dict[str, Any]] = {}
    raw_recipes: list[dict[str, Any]] = []
    buildings: dict[str, dict[str, Any]] = {}
    vehicles: dict[str, dict[str, Any]] = {}

    for block in blocks:
        native = _extract_native_class(block.get("NativeClass", ""))
        classes = block.get("Classes", [])

        if native in ITEM_NATIVE_CLASSES:
            for c in classes:
                cn = c.get("ClassName")
                if not cn:
                    continue
                form = c.get("mForm", "RF_SOLID")
                stack_enum = c.get("mStackSize", "SS_MEDIUM")
                cached_stack = _safe_int(c.get("mCachedStackSize"), 0)
                stack_size = cached_stack if cached_stack > 0 else STACK_SIZE_MAP.get(stack_enum, 100)
                if form in ("RF_LIQUID", "RF_GAS") and stack_size == 0:
                    stack_size = STACK_SIZE_MAP["SS_FLUID"]

                color_raw = c.get("mFluidColor") if form == "RF_LIQUID" else c.get("mGasColor")
                items[cn] = {
                    "class_name": cn,
                    "short_name": _short_name(cn),
                    "display_name": c.get("mDisplayName", cn),
                    "abbreviated_name": c.get("mAbbreviatedDisplayName", ""),
                    "form": form,
                    "is_fluid": form in ("RF_LIQUID", "RF_GAS"),
                    "stack_size_enum": stack_enum,
                    "stack_size": stack_size,
                    "sink_points": _safe_int(c.get("mResourceSinkPoints"), 0),
                    "energy_value": _safe_float(c.get("mEnergyValue"), 0.0),
                    "radioactive_decay": _safe_float(c.get("mRadioactiveDecay"), 0.0),
                    "is_alien_item": str(c.get("mIsAlienItem", "False")).lower() == "true",
                    "color": _parse_color(color_raw, cn),
                    "native_class": native,
                }
        elif native == "FGRecipe":
            raw_recipes.extend(classes)
        elif native == "FGVehicleDescriptor":
            for c in classes:
                cn = c.get("ClassName")
                if not cn:
                    continue
                vehicles[cn] = {
                    "class_name": cn,
                    "display_name": c.get("mDisplayName", cn),
                    "inventory_size": _safe_int(c.get("mInventorySize"), 0),
                }
        elif native in BUILDING_CATEGORY_BY_NATIVE:
            category = BUILDING_CATEGORY_BY_NATIVE[native]
            for c in classes:
                cn = c.get("ClassName")
                if not cn:
                    continue
                entry: dict[str, Any] = {
                    "class_name": cn,
                    "short_name": _short_name(cn),
                    "display_name": c.get("mDisplayName", cn),
                    "native_class": native,
                    "category": category,
                    "power_consumption_mw": _safe_float(c.get("mPowerConsumption"), 0.0),
                    "power_consumption_exponent": _safe_float(
                        c.get("mPowerConsumptionExponent"), 1.321929
                    ),
                    "production_boost_power_exponent": _safe_float(
                        c.get("mProductionBoostPowerConsumptionExponent"), 2.0
                    ),
                    "somersloop_slots": _safe_int(c.get("mProductionShardSlotSize"), 0),
                    "somersloop_boost_multiplier": _safe_float(
                        c.get("mProductionShardBoostMultiplier"), 1.0
                    ),
                }

                if "mEstimatedMininumPowerConsumption" in c or "mEstimatedMaximumPowerConsumption" in c:
                    entry["estimated_min_power_mw"] = _safe_float(
                        c.get("mEstimatedMininumPowerConsumption"), 0.0
                    )
                    entry["estimated_max_power_mw"] = _safe_float(
                        c.get("mEstimatedMaximumPowerConsumption"), 0.0
                    )

                if "mSpeed" in c:
                    speed_raw = _safe_float(c.get("mSpeed"), 0.0)
                    entry["speed_raw"] = speed_raw
                    entry["max_items_per_min"] = speed_raw / 2.0

                if "mFlowLimit" in c:
                    flow_raw = _safe_float(c.get("mFlowLimit"), 0.0)
                    entry["flow_limit_raw"] = flow_raw
                    entry["max_m3_per_min"] = flow_raw * 60.0

                if "mTimeToCompleteLoad" in c:
                    entry["time_to_complete_load_sec"] = _safe_float(
                        c.get("mTimeToCompleteLoad"), 27.0
                    )

                if "mStorageSizeX" in c and "mStorageSizeY" in c:
                    entry["storage_slots"] = _safe_int(c.get("mStorageSizeX"), 0) * _safe_int(
                        c.get("mStorageSizeY"), 0
                    )

                if "mFluidStackSizeMultiplier" in c:
                    entry["fluid_stack_size_multiplier"] = _safe_int(
                        c.get("mFluidStackSizeMultiplier"), 1
                    )

                if "mPowerProduction" in c:
                    entry["power_production_mw"] = _safe_float(c.get("mPowerProduction"), 0.0)

                if "mFuel" in c and isinstance(c["mFuel"], list):
                    entry["fuels"] = [
                        {
                            "fuel_class": f.get("mFuelClass", ""),
                            "supplemental_class": f.get("mSupplementalResourceClass", ""),
                            "byproduct_class": f.get("mByproduct", ""),
                            "byproduct_amount": _safe_float(f.get("mByproductAmount"), 0.0),
                        }
                        for f in c["mFuel"]
                        if isinstance(f, dict) and f.get("mFuelClass")
                    ]

                if "mExtractCycleTime" in c:
                    cycle = _safe_float(c.get("mExtractCycleTime"), 1.0)
                    per_cycle = _safe_int(c.get("mItemsPerCycle"), 1)
                    entry["extract_cycle_time_sec"] = cycle
                    entry["items_per_cycle"] = per_cycle
                    if cycle > 0:
                        entry["base_rate_per_min"] = (60.0 / cycle) * per_cycle

                if "mPowerStoreCapacity" in c:
                    entry["power_store_capacity_mwh"] = _safe_float(
                        c.get("mPowerStoreCapacity"), 100.0
                    )

                buildings[cn] = entry

    recipes: dict[str, dict[str, Any]] = {}
    for c in raw_recipes:
        cn = c.get("ClassName")
        if not cn:
            continue
        display_name = c.get("mDisplayName", cn)
        duration = _safe_float(c.get("mManufactoringDuration"), 1.0)
        cycles_per_min = 60.0 / duration if duration > 0 else 0.0

        def _build_io(raw_str: str) -> list[dict[str, Any]]:
            result: list[dict[str, Any]] = []
            for item_cls, raw_amt in _parse_item_amounts(raw_str):
                item_meta = items.get(item_cls)
                is_fluid = bool(item_meta and item_meta.get("is_fluid"))
                norm_amt = raw_amt / 1000.0 if is_fluid else float(raw_amt)
                result.append(
                    {
                        "item_class": item_cls,
                        "amount_raw": raw_amt,
                        "amount": norm_amt,
                        "unit": "m3" if is_fluid else "items",
                        "per_min": round(norm_amt * cycles_per_min, 6),
                    }
                )
            return result

        var_const = _safe_float(c.get("mVariablePowerConsumptionConstant"), 0.0)
        var_factor = _safe_float(c.get("mVariablePowerConsumptionFactor"), 1.0)
        has_var_power = var_const > 0.0 or var_factor > 1.0
        avg_var_mw = (var_const + var_factor / 2.0) if has_var_power else 0.0

        recipes[cn] = {
            "class_name": cn,
            "short_name": _short_name(cn),
            "full_name": c.get("FullName", ""),
            "display_name": display_name,
            "is_alternate": display_name.startswith("Alternate:") or "Alternate_" in cn,
            "duration_sec": duration,
            "ingredients": _build_io(c.get("mIngredients", "")),
            "products": _build_io(c.get("mProduct", "")),
            "produced_in": _parse_produced_in(c.get("mProducedIn", "")),
            "variable_power_constant": var_const,
            "variable_power_factor": var_factor,
            "avg_variable_power_mw": avg_var_mw,
        }

    def _build_display_index(mapping: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
        idx: dict[str, list[str]] = {}
        for cls_name, meta in mapping.items():
            dn = meta.get("display_name", "").strip()
            if dn:
                idx.setdefault(dn, []).append(cls_name)
        return idx

    platform_load_cycle = (
        buildings.get("Build_TrainDockingStation_C", {}).get("time_to_complete_load_sec", 27.0)
    )
    freight_slots = vehicles.get("Desc_FreightWagon_C", {}).get("inventory_size", 32)

    return {
        "schema_version": "1.0",
        "game_version": "1.2.6",
        "game_build": 588266,
        "constants": {
            "stack_sizes": STACK_SIZE_MAP,
            "fluid_units_per_m3": 1000,
            "freight_car_slots": freight_slots,
            "fluid_car_capacity_m3": float(freight_slots * STACK_SIZE_MAP["SS_FLUID"]) / 1000.0,
            "platform_load_cycle_sec": platform_load_cycle,
        },
        "items": dict(sorted(items.items())),
        "recipes": dict(sorted(recipes.items())),
        "buildings": dict(sorted(buildings.items())),
        "vehicles": dict(sorted(vehicles.items())),
        "display_name_index": {
            "items": _build_display_index(items),
            "recipes": _build_display_index(recipes),
            "buildings": _build_display_index(buildings),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed Satisfactory 1.2.6 catalog from Docs/en-US.json")
    parser.add_argument("--input", type=Path, default=DEFAULT_DOCS_PATH, help="Read-only path to en-US.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH, help="Output catalog JSON path")
    args = parser.parse_args()

    raw_bytes = args.input.read_bytes()
    catalog = parse_docs_json_bytes(raw_bytes)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        f"Seeded {args.output}: "
        f"{len(catalog['items'])} items, "
        f"{len(catalog['recipes'])} recipes, "
        f"{len(catalog['buildings'])} buildings, "
        f"{len(catalog['vehicles'])} vehicles"
    )


if __name__ == "__main__":
    main()
