"""Satisfactory 1.2.6 game catalog loader, Docs.json importer, and unit helpers.

Loads backend/app/data/catalog_1_2.json with an optional runtime override from
data/custom_docs.json, provides strict ClassName / short-name / display-name
resolution (failing loudly on ambiguity or unknown keys), and exposes verified
1.2.6 stack size, fluid conversion, belt/pipe throughput, variable power, and
Somersloop power boost helpers.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CATALOG_PATH = Path(__file__).resolve().parents[1] / "data" / "catalog_1_2.json"
SEED_CATALOG_SCRIPT = REPO_ROOT / "scripts" / "seed_catalog.py"

STACK_SIZE_MAP: dict[str, int] = {
    "SS_ONE": 1,
    "SS_SMALL": 50,
    "SS_MEDIUM": 100,
    "SS_BIG": 200,
    "SS_HUGE": 500,
    "SS_FLUID": 50000,
}

FLUID_UNITS_PER_M3: float = 1000.0
DEFAULT_POWER_EXPONENT: float = 1.321929
DEFAULT_BOOST_POWER_EXPONENT: float = 2.0
DEFAULT_PLATFORM_LOAD_CYCLE_SEC: float = 27.0
DEFAULT_FREIGHT_CAR_SLOTS: int = 32

# Fallback belt and pipe rates when a building entry lacks raw speed fields
FALLBACK_BELT_RATES: dict[str, float] = {
    "Build_ConveyorBeltMk1_C": 60.0,
    "Build_ConveyorBeltMk2_C": 120.0,
    "Build_ConveyorBeltMk3_C": 270.0,
    "Build_ConveyorBeltMk4_C": 480.0,
    "Build_ConveyorBeltMk5_C": 780.0,
    "Build_ConveyorBeltMk6_C": 1200.0,
    "Build_ConveyorLiftMk1_C": 60.0,
    "Build_ConveyorLiftMk2_C": 120.0,
    "Build_ConveyorLiftMk3_C": 270.0,
    "Build_ConveyorLiftMk4_C": 480.0,
    "Build_ConveyorLiftMk5_C": 780.0,
    "Build_ConveyorLiftMk6_C": 1200.0,
}

FALLBACK_PIPE_RATES: dict[str, float] = {
    "Build_Pipeline_C": 300.0,
    "Build_Pipeline_NoIndicator_C": 300.0,
    "Build_PipelineMK2_C": 600.0,
    "Build_PipelineMK2_NoIndicator_C": 600.0,
}

# ---------------------------------------------------------------------------
# Deterministic 6-Tier Item Classification
# ---------------------------------------------------------------------------

ItemTierKey = Literal["project", "advanced", "mid_tier", "basic", "raw", "fuel"]


@dataclass(frozen=True)
class ItemTierInfo:
    tier: ItemTierKey
    code: str
    label: str
    rank: int


ITEM_TIER_METADATA: dict[ItemTierKey, ItemTierInfo] = {
    "project": ItemTierInfo("project", "T5", "Space Elevator / Endgame", 6),
    "advanced": ItemTierInfo("advanced", "T4", "Advanced Components", 5),
    "mid_tier": ItemTierInfo("mid_tier", "T3", "Mid-Tier Intermediates", 4),
    "basic": ItemTierInfo("basic", "T2", "Basic Parts & Ingots", 3),
    "raw": ItemTierInfo("raw", "T1", "Raw Resources & Fluids", 2),
    "fuel": ItemTierInfo("fuel", "FUEL", "Fuels, Power & Byproducts", 1),
}

_FUEL_ITEM_CLASSES: frozenset[str] = frozenset(
    {
        # Liquid and gas fuels
        "Desc_LiquidFuel_C",
        "Desc_LiquidBiofuel_C",
        "Desc_LiquidTurboFuel_C",
        "Desc_RocketFuel_C",
        "Desc_IonizedFuel_C",
        # Packaged fuels and packaged fuel oil byproducts
        "Desc_Fuel_C",
        "Desc_TurboFuel_C",
        "Desc_PackagedBiofuel_C",
        "Desc_PackagedRocketFuel_C",
        "Desc_PackagedIonizedFuel_C",
        "Desc_PackagedOilResidue_C",
        # Refinery oil byproducts and processed solid fuels
        "Desc_HeavyOilResidue_C",
        "Desc_PolymerResin_C",
        "Desc_PetroleumCoke_C",
        "Desc_CompactedCoal_C",
        # Nuclear fuel chain and radioactive waste
        "Desc_NuclearFuelRod_C",
        "Desc_PlutoniumFuelRod_C",
        "Desc_FicsoniumFuelRod_C",
        "Desc_UraniumCell_C",
        "Desc_PlutoniumCell_C",
        "Desc_NonFissibleUranium_C",
        "Desc_PlutoniumPellet_C",
        "Desc_NuclearWaste_C",
        "Desc_PlutoniumWaste_C",
    }
)

_PROJECT_ITEM_PREFIXES: tuple[str, ...] = (
    "Desc_SpaceElevatorPart_",
    "Desc_Ficsonium",
    "Desc_DarkMatter",
    "Desc_DarkEnergy",
    "Desc_SingularityCell",
    "Desc_TimeCrystal",
    "Desc_AlienPowerFuel",
    "Desc_Quantum",
    "Desc_TemporalProcessor",
    "Desc_NeuralQuantumProcessor",
    "Desc_SuperpositionOscillator",
    "Desc_SAMFluctuator",
)

_RAW_EXTRA_ITEM_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_Leaves_C",
        "Desc_Wood_C",
        "Desc_Mycelia_C",
        "Desc_FlowerPetals_C",
        "Desc_HogParts_C",
        "Desc_SpitterParts_C",
        "Desc_HatcherParts_C",
        "Desc_StingerParts_C",
        "Desc_AlienOrgans_C",
        "Desc_AlienCarapace_C",
        "Desc_Berry_C",
        "Desc_Nut_C",
        "Desc_Shroom_C",
        "Desc_Crystal_C",
        "Desc_Crystal_mk2_C",
        "Desc_Crystal_mk3_C",
    }
)

_ADVANCED_OVERRIDE_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_PressureConversionCube_C",
        "Desc_ElectromagneticControlRod_C",
    }
)

_MID_TIER_OVERRIDE_CLASSES: frozenset[str] = frozenset(
    {
        "Desc_AluminumCasing_C",
        "Desc_NitricAcid_C",
    }
)

_ADVANCED_MACHINES: frozenset[str] = frozenset(
    {
        "Build_ManufacturerMk1_C",
        "Build_Blender_C",
        "Build_HadronCollider_C",
        "Build_Converter_C",
        "Build_QuantumEncoder_C",
    }
)

_MID_TIER_MACHINES: frozenset[str] = frozenset(
    {
        "Build_AssemblerMk1_C",
        "Build_OilRefinery_C",
        "Build_Packager_C",
    }
)

_BASIC_MACHINES: frozenset[str] = frozenset(
    {
        "Build_SmelterMk1_C",
        "Build_FoundryMk1_C",
        "Build_ConstructorMk1_C",
    }
)

_AUTOMATED_PRODUCTION_MACHINES: frozenset[str] = (
    _ADVANCED_MACHINES | _MID_TIER_MACHINES | _BASIC_MACHINES
)


def _load_seed_parser() -> Any:
    """Import parse_docs_json_bytes from scripts/seed_catalog.py when present."""
    if SEED_CATALOG_SCRIPT.is_file():
        spec = importlib.util.spec_from_file_location("_seed_catalog", SEED_CATALOG_SCRIPT)
        if spec and spec.loader:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if hasattr(module, "parse_docs_json_bytes"):
                return module.parse_docs_json_bytes
    return _fallback_parse_docs_json_bytes


def _decode_docs_bytes(raw_bytes: bytes) -> Any:
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw_bytes[:200]:
        text = raw_bytes.decode("utf-16")
    else:
        text = raw_bytes.decode("utf-8-sig")
    return json.loads(text)


def _fallback_parse_docs_json_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Minimal built-in fallback if scripts/seed_catalog.py is unavailable."""
    parsed = _decode_docs_bytes(raw_bytes)
    if isinstance(parsed, dict) and "items" in parsed and "recipes" in parsed:
        return parsed
    raise RuntimeError(
        "scripts/seed_catalog.py is required to import raw Docs/en-US.json arrays."
    )


def _strip_ue_class_path(token: str) -> str:
    """Extract ClassName from full UE object/class paths if provided."""
    cleaned = token.strip().strip("'\"")
    if "/" in cleaned and "." in cleaned:
        cleaned = cleaned.rsplit(".", 1)[-1].rstrip("'")
    return cleaned


def _rebuild_indices(mapping: dict[str, dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    short_index: dict[str, list[str]] = {}
    display_index: dict[str, list[str]] = {}
    for cls_name, meta in mapping.items():
        sn = str(meta.get("short_name", "")).strip()
        if sn:
            short_index.setdefault(sn, []).append(cls_name)
        dn = str(meta.get("display_name", "")).strip()
        if dn:
            display_index.setdefault(dn, []).append(cls_name)
    return short_index, display_index


def import_docs_json(
    raw_bytes: bytes,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Parse raw Satisfactory Docs/en-US.json bytes (UTF-16LE or UTF-8) into catalog format.

    Reuses scripts/seed_catalog.py's parse_docs_json_bytes logic. When output_path
    is given, writes the resulting structured catalog JSON to disk.
    """
    decoded = _decode_docs_bytes(raw_bytes)
    if isinstance(decoded, dict) and "items" in decoded and "recipes" in decoded:
        catalog_dict = decoded
    elif isinstance(decoded, list):
        parser_fn = _load_seed_parser()
        catalog_dict = parser_fn(raw_bytes)
    else:
        raise ValueError("Unsupported Docs JSON format: expected UE Docs array or catalog object.")

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(catalog_dict, indent=2), encoding="utf-8")

    return catalog_dict


class GameCatalog:
    """In-memory Satisfactory 1.2.6 catalog with strict resolution and unit helpers."""

    def __init__(
        self,
        data: dict[str, Any],
        override_active: bool = False,
        source_path: Path | None = None,
    ) -> None:
        self.data = data
        self.override_active = override_active
        self.source_path = source_path

        self.constants: dict[str, Any] = dict(data.get("constants", {}))
        self.items: dict[str, dict[str, Any]] = dict(data.get("items", {}))
        self.recipes: dict[str, dict[str, Any]] = dict(data.get("recipes", {}))
        self.buildings: dict[str, dict[str, Any]] = dict(data.get("buildings", {}))
        self.vehicles: dict[str, dict[str, Any]] = dict(data.get("vehicles", {}))

        self._item_short_index, self._item_display_index = _rebuild_indices(self.items)
        self._recipe_short_index, self._recipe_display_index = _rebuild_indices(self.recipes)
        self._building_short_index, self._building_display_index = _rebuild_indices(self.buildings)

        # Secondary recipe display index with "Alternate: " prefix stripped
        self._recipe_alt_stripped_index: dict[str, list[str]] = {}
        for cls_name, meta in self.recipes.items():
            dn = str(meta.get("display_name", "")).strip()
            if dn.startswith("Alternate:"):
                stripped = dn[len("Alternate:") :].strip()
                if stripped:
                    self._recipe_alt_stripped_index.setdefault(stripped, []).append(cls_name)

        # Pre-index non-alternate recipes by produced item for O(1) tier classification
        self._non_alt_recipes_by_product: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for rcls, rmeta in self.recipes.items():
            rdn = str(rmeta.get("display_name", "")).strip()
            if bool(rmeta.get("is_alternate")) or rdn.startswith("Alternate:"):
                continue
            for prod in rmeta.get("products", []):
                ic = str(prod.get("item_class", "")).strip()
                if ic:
                    self._non_alt_recipes_by_product.setdefault(ic, []).append((rcls, rmeta))

        self._item_tier_cache: dict[str, ItemTierInfo] = {}

    @classmethod
    def load(
        cls,
        catalog_path: Path | None = None,
        custom_docs_path: Path | None = None,
    ) -> GameCatalog:
        """Load the bundled 1.2.6 catalog, applying custom_docs.json override if present."""
        base_path = catalog_path or DEFAULT_CATALOG_PATH
        base_data = json.loads(base_path.read_text(encoding="utf-8"))

        if custom_docs_path is not None and custom_docs_path.is_file():
            raw = custom_docs_path.read_bytes()
            override_data = import_docs_json(raw)
            merged = cls._merge_catalogs(base_data, override_data)
            return cls(merged, override_active=True, source_path=custom_docs_path)

        return cls(base_data, override_active=False, source_path=base_path)

    @staticmethod
    def _merge_catalogs(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        merged = {
            "schema_version": override.get("schema_version", base.get("schema_version", "1.0")),
            "game_version": override.get("game_version", base.get("game_version", "1.2.6")),
            "game_build": override.get("game_build", base.get("game_build", 588266)),
            "constants": {**base.get("constants", {}), **override.get("constants", {})},
            "items": {**base.get("items", {}), **override.get("items", {})},
            "recipes": {**base.get("recipes", {}), **override.get("recipes", {})},
            "buildings": {**base.get("buildings", {}), **override.get("buildings", {})},
            "vehicles": {**base.get("vehicles", {}), **override.get("vehicles", {})},
        }
        return merged

    def reload_from_docs_bytes(
        self,
        raw_bytes: bytes,
        custom_docs_path: Path | None = None,
    ) -> GameCatalog:
        """Import Docs.json bytes at runtime and return an updated GameCatalog."""
        parsed = import_docs_json(raw_bytes, output_path=custom_docs_path)
        merged = self._merge_catalogs(self.data, parsed)
        return GameCatalog(merged, override_active=True, source_path=custom_docs_path)

    # ------------------------------------------------------------------
    # Strict catalog-backed resolution (ClassName, short name, display name)
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_from_indices(
        entity_kind: str,
        key_or_display: str,
        primary_map: dict[str, dict[str, Any]],
        short_index: dict[str, list[str]],
        display_index: dict[str, list[str]],
        extra_index: dict[str, list[str]] | None = None,
    ) -> str:
        raw = key_or_display.strip()
        if not raw:
            raise ValueError(f"Empty {entity_kind} identifier.")

        # 1. Exact ClassName (or full UE path ending in ClassName)
        candidate = _strip_ue_class_path(raw)
        if candidate in primary_map:
            return candidate

        # 2. Exact short_name
        short_matches = short_index.get(candidate) or short_index.get(raw)
        if short_matches:
            if len(short_matches) > 1:
                raise ValueError(
                    f"Ambiguous {entity_kind} short name {key_or_display!r}: "
                    f"matches {sorted(short_matches)}"
                )
            return short_matches[0]

        # 3. Exact display_name
        disp_matches = display_index.get(raw)
        if disp_matches:
            if len(disp_matches) > 1:
                raise ValueError(
                    f"Ambiguous {entity_kind} display name {key_or_display!r}: "
                    f"matches {sorted(disp_matches)}"
                )
            return disp_matches[0]

        # 4. Optional secondary index (e.g. recipes without 'Alternate: ' prefix)
        if extra_index is not None:
            extra_matches = extra_index.get(raw)
            if extra_matches:
                if len(extra_matches) > 1:
                    raise ValueError(
                        f"Ambiguous {entity_kind} display name {key_or_display!r}: "
                        f"matches {sorted(extra_matches)}"
                    )
                return extra_matches[0]

        raise ValueError(f"Unknown {entity_kind}: {key_or_display!r}")

    def resolve_item(self, key_or_display: str) -> str:
        """Resolve item ClassName, short name, or exact display name to canonical ClassName."""
        return self._resolve_from_indices(
            "item",
            key_or_display,
            self.items,
            self._item_short_index,
            self._item_display_index,
        )

    def resolve_recipe(self, key_or_display: str) -> str:
        """Resolve recipe ClassName, short name, or exact display name to canonical ClassName."""
        return self._resolve_from_indices(
            "recipe",
            key_or_display,
            self.recipes,
            self._recipe_short_index,
            self._recipe_display_index,
            extra_index=self._recipe_alt_stripped_index,
        )

    def resolve_building(self, key_or_display: str) -> str:
        """Resolve building ClassName, short name, or exact display name to canonical ClassName."""
        return self._resolve_from_indices(
            "building",
            key_or_display,
            self.buildings,
            self._building_short_index,
            self._building_display_index,
        )

    def get_item(self, key_or_display: str) -> dict[str, Any]:
        return self.items[self.resolve_item(key_or_display)]

    def get_recipe(self, key_or_display: str) -> dict[str, Any]:
        return self.recipes[self.resolve_recipe(key_or_display)]

    def get_building(self, key_or_display: str) -> dict[str, Any]:
        return self.buildings[self.resolve_building(key_or_display)]

    # ------------------------------------------------------------------
    # Deterministic 6-Tier Item Classification
    # ------------------------------------------------------------------

    def classify_item_tier(self, item_class: str) -> ItemTierInfo:
        """Deterministically classify an item into one of 6 factory tiers (T5..T1 + FUEL)."""
        raw = item_class.strip()
        if not raw:
            return ITEM_TIER_METADATA["basic"]

        cls_name = _strip_ue_class_path(raw)
        if cls_name not in self.items:
            try:
                cls_name = self.resolve_item(raw)
            except ValueError:
                pass

        cached = self._item_tier_cache.get(cls_name)
        if cached is not None:
            return cached

        tier_key = self._compute_item_tier_key(cls_name)
        info = ITEM_TIER_METADATA[tier_key]
        self._item_tier_cache[cls_name] = info
        return info

    def _compute_item_tier_key(self, cls_name: str) -> ItemTierKey:
        meta = self.items.get(cls_name, {})
        native_class = str(meta.get("native_class", ""))
        display_name = str(meta.get("display_name", ""))

        # 1. Fuels, nuclear fuel rods/waste, and refinery oil byproducts (excluding raw coal/oil)
        if cls_name in _FUEL_ITEM_CLASSES or native_class == "FGItemDescriptorNuclearFuel":
            return "fuel"

        # 2. Space Elevator parts and Tier 9 quantum/ficsonium/singularity/dark-matter endgame
        if cls_name.startswith(_PROJECT_ITEM_PREFIXES):
            return "project"

        # 3. Raw resources, fluids, gases, and gathered biomass/remains
        if native_class == "FGResourceDescriptor" or cls_name in _RAW_EXTRA_ITEM_CLASSES:
            return "raw"

        # 4. Explicit progression overrides where recipe machine differs from factory tier
        if cls_name in _ADVANCED_OVERRIDE_CLASSES:
            return "advanced"
        if cls_name in _MID_TIER_OVERRIDE_CLASSES or cls_name.startswith("Desc_Packaged"):
            return "mid_tier"

        # 5. Primary non-alternate recipe production machine
        candidates: list[tuple[bool, bool, bool, str, set[str]]] = []
        for rcls, rmeta in self._non_alt_recipes_by_product.get(cls_name, ()):
            rdn = str(rmeta.get("display_name", "")).strip()
            if rdn.startswith("Unpackage "):
                continue
            prods = rmeta.get("products", [])
            machines = {str(m) for m in rmeta.get("produced_in", [])}
            has_auto = bool(machines & _AUTOMATED_PRODUCTION_MACHINES)
            exact_name = bool(display_name and rdn == display_name)
            is_primary_product = bool(prods and prods[0].get("item_class") == cls_name)
            candidates.append((not has_auto, not exact_name, not is_primary_product, rcls, machines))

        if candidates:
            candidates.sort()
            machines = candidates[0][4]
            if machines & _ADVANCED_MACHINES:
                return "advanced"
            if machines & _MID_TIER_MACHINES:
                return "mid_tier"
            if machines & _BASIC_MACHINES:
                return "basic"

        # 6. Fallback for remaining solid parts and hand-crafted equipment
        return "basic"

    # ------------------------------------------------------------------
    # Units, Stack Sizes, Belt/Pipe Rates, and Power Formulas
    # ------------------------------------------------------------------

    def get_stack_size(self, item_key_or_display: str) -> int:
        """Return exact 1.2.6 stack size for an item (50000 L for fluids)."""
        item = self.get_item(item_key_or_display)
        stack = int(item.get("stack_size", 0))
        if stack > 0:
            return stack
        enum_key = str(item.get("stack_size_enum", "SS_MEDIUM"))
        return STACK_SIZE_MAP.get(enum_key, 100)

    def is_fluid(self, item_key_or_display: str) -> bool:
        item = self.get_item(item_key_or_display)
        return bool(item.get("is_fluid")) or item.get("form") in ("RF_LIQUID", "RF_GAS")

    @staticmethod
    def fluid_liters_to_m3(liters: float) -> float:
        """Convert saved fluid inventory units (liters) to cubic meters (m3)."""
        return float(liters) / FLUID_UNITS_PER_M3

    @staticmethod
    def m3_to_fluid_liters(m3: float) -> float:
        """Convert cubic meters (m3) to saved fluid inventory units (liters)."""
        return float(m3) * FLUID_UNITS_PER_M3

    def normalize_inventory_quantity(
        self, item_key_or_display: str, raw_count: float
    ) -> tuple[float, Literal["items", "m3"]]:
        """Normalize raw FGInventoryComponent NumItems into items or m3."""
        if self.is_fluid(item_key_or_display):
            return self.fluid_liters_to_m3(raw_count), "m3"
        return float(raw_count), "items"

    def get_rate_unit(self, item_key_or_display: str) -> Literal["items/min", "m3/min"]:
        return "m3/min" if self.is_fluid(item_key_or_display) else "items/min"

    def get_inventory_unit(self, item_key_or_display: str) -> Literal["items", "m3"]:
        return "m3" if self.is_fluid(item_key_or_display) else "items"

    def get_freight_car_capacity(
        self, item_key_or_display: str
    ) -> tuple[float, Literal["items", "m3"]]:
        """Return single freight car capacity in items (solid) or m3 (fluid)."""
        slots = int(self.constants.get("freight_car_slots", DEFAULT_FREIGHT_CAR_SLOTS))
        if self.is_fluid(item_key_or_display):
            cap_m3 = float(
                self.constants.get(
                    "fluid_car_capacity_m3",
                    (slots * STACK_SIZE_MAP["SS_FLUID"]) / FLUID_UNITS_PER_M3,
                )
            )
            return cap_m3, "m3"
        return float(slots * self.get_stack_size(item_key_or_display)), "items"

    def get_platform_load_cycle_sec(self) -> float:
        return float(
            self.constants.get("platform_load_cycle_sec", DEFAULT_PLATFORM_LOAD_CYCLE_SEC)
        )

    def get_belt_max_rate(self, building_key_or_display: str) -> float:
        """Return belt or conveyor lift throughput in items/min (mSpeed / 2)."""
        cls_name = self.resolve_building(building_key_or_display)
        b = self.buildings[cls_name]
        if "max_items_per_min" in b and float(b["max_items_per_min"]) > 0:
            return float(b["max_items_per_min"])
        if "speed_raw" in b and float(b["speed_raw"]) > 0:
            return float(b["speed_raw"]) / 2.0
        if cls_name in FALLBACK_BELT_RATES:
            return FALLBACK_BELT_RATES[cls_name]
        raise ValueError(f"Building {cls_name!r} has no belt/lift throughput rate.")

    def get_pipe_max_rate(self, building_key_or_display: str) -> float:
        """Return pipeline throughput in m3/min (mFlowLimit * 60)."""
        cls_name = self.resolve_building(building_key_or_display)
        b = self.buildings[cls_name]
        if "max_m3_per_min" in b and float(b["max_m3_per_min"]) > 0:
            return float(b["max_m3_per_min"])
        if "flow_limit_raw" in b and float(b["flow_limit_raw"]) > 0:
            return float(b["flow_limit_raw"]) * 60.0
        if cls_name in FALLBACK_PIPE_RATES:
            return FALLBACK_PIPE_RATES[cls_name]
        raise ValueError(f"Building {cls_name!r} has no pipeline flow limit.")

    def get_variable_power_avg_mw(self, recipe_key_or_display: str) -> float:
        """Return average variable power draw (constant + factor / 2) in MW for a recipe."""
        recipe = self.get_recipe(recipe_key_or_display)
        var_const = float(recipe.get("variable_power_constant", 0.0))
        var_factor = float(recipe.get("variable_power_factor", 1.0))
        if var_const > 0.0 or var_factor > 1.0:
            return var_const + (var_factor / 2.0)
        return float(recipe.get("avg_variable_power_mw", 0.0))

    def compute_somersloop_power_multiplier(
        self,
        building_key_or_display: str,
        somersloop_count: int = 0,
        production_boost: float | None = None,
    ) -> float:
        """Compute Somersloop power multiplier: (production_boost ** boost_power_exponent).

        production_boost defaults to 1.0 + somersloop_count * somersloop_boost_multiplier.
        """
        b = self.get_building(building_key_or_display)
        boost_exp = float(
            b.get("production_boost_power_exponent", DEFAULT_BOOST_POWER_EXPONENT)
        )
        if production_boost is not None:
            boost_ratio = max(1.0, float(production_boost))
        else:
            if somersloop_count < 0:
                raise ValueError("somersloop_count cannot be negative.")
            slots = int(b.get("somersloop_slots", 0))
            if somersloop_count > 0 and slots > 0 and somersloop_count > slots:
                raise ValueError(
                    f"Building {b['class_name']} supports at most {slots} Somersloop(s), "
                    f"got {somersloop_count}."
                )
            per_slot_mult = float(b.get("somersloop_boost_multiplier", 1.0))
            boost_ratio = 1.0 + (somersloop_count * per_slot_mult)
        return boost_ratio**boost_exp

    def compute_machine_power_mw(
        self,
        building_key_or_display: str,
        *,
        clock_ratio: float = 1.0,
        somersloop_count: int = 0,
        recipe_key_or_display: str | None = None,
        production_boost: float | None = None,
    ) -> float:
        """Compute expected machine power draw in MW including clock and Somersloop boost."""
        if clock_ratio < 0.0:
            raise ValueError("clock_ratio cannot be negative.")
        b = self.get_building(building_key_or_display)
        base_mw = float(b.get("power_consumption_mw", 0.0))
        if recipe_key_or_display is not None:
            var_avg = self.get_variable_power_avg_mw(recipe_key_or_display)
            if var_avg > 0.0:
                base_mw = var_avg
        if base_mw == 0.0 and "estimated_min_power_mw" in b and "estimated_max_power_mw" in b:
            base_mw = (
                float(b["estimated_min_power_mw"]) + float(b["estimated_max_power_mw"])
            ) / 2.0

        clock_exp = float(b.get("power_consumption_exponent", DEFAULT_POWER_EXPONENT))
        boost_mult = self.compute_somersloop_power_multiplier(
            b["class_name"],
            somersloop_count=somersloop_count,
            production_boost=production_boost,
        )
        return base_mw * (clock_ratio**clock_exp) * boost_mult


_CATALOG_SINGLETON: GameCatalog | None = None


def get_catalog(
    catalog_path: Path | None = None,
    custom_docs_path: Path | None = None,
    *,
    force_reload: bool = False,
) -> GameCatalog:
    """Return cached GameCatalog instance."""
    global _CATALOG_SINGLETON
    if _CATALOG_SINGLETON is None or force_reload:
        _CATALOG_SINGLETON = GameCatalog.load(
            catalog_path=catalog_path,
            custom_docs_path=custom_docs_path,
        )
    return _CATALOG_SINGLETON


def set_catalog(catalog: GameCatalog) -> None:
    """Replace the cached GameCatalog singleton (e.g. after runtime Docs upload)."""
    global _CATALOG_SINGLETON
    _CATALOG_SINGLETON = catalog
