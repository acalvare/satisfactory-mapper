"""Validator and catalog-backed resolver for factory-plan.v1.json.

Validates input JSON against schemas/factory-plan.v1.schema.json, resolves every
item, recipe, and building reference through catalog.py (accepting ClassNames,
short names, or exact display names and failing loudly on ambiguity or unknown
names), and returns None gracefully when unconfigured.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import jsonschema

from app.infra.catalog import GameCatalog, get_catalog

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PLAN_SCHEMA_PATH = REPO_ROOT / "schemas" / "factory-plan.v1.schema.json"
EXPECTED_GAME_BUILD = 588266


class PlanValidationError(ValueError):
    """Raised when a factory-plan.v1.json fails schema or catalog validation."""


@dataclass(frozen=True)
class ResolvedFilterSpec:
    """Normalized per-stop load/unload filter."""

    mode: Literal["none", "all", "explicit"]
    item_classes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ResolvedFactoryPlan:
    """Validated factory plan with all items, recipes, and buildings resolved."""

    plan_name: str
    schema_version: str
    game_build: int
    phase: int | None
    tolerance_pct: float
    generated_at: str | None
    notes: str | None
    global_targets: list[dict[str, Any]]
    stations: list[dict[str, Any]]
    factories: list[dict[str, Any]]
    train_routes: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


def _load_schema(schema_path: Path | None = None) -> dict[str, Any]:
    path = schema_path or DEFAULT_PLAN_SCHEMA_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def _resolve_item_entry(catalog: GameCatalog, raw_key: str, context: str) -> dict[str, Any]:
    try:
        cls_name = catalog.resolve_item(raw_key)
    except ValueError as exc:
        raise PlanValidationError(f"{context}: {exc}") from exc
    meta = catalog.items[cls_name]
    return {
        "item_raw": raw_key,
        "item_class": cls_name,
        "display_name": meta.get("display_name", cls_name),
        "unit": catalog.get_rate_unit(cls_name),
        "is_fluid": catalog.is_fluid(cls_name),
    }


def _resolve_filter_spec(
    catalog: GameCatalog, raw_filter: str | list[str], context: str
) -> ResolvedFilterSpec:
    if raw_filter == "*":
        return ResolvedFilterSpec(mode="all", item_classes=[])
    if isinstance(raw_filter, list):
        if len(raw_filter) == 0:
            return ResolvedFilterSpec(mode="none", item_classes=[])
        resolved_classes: list[str] = []
        for idx, item_key in enumerate(raw_filter):
            entry = _resolve_item_entry(catalog, item_key, f"{context}[{idx}]")
            resolved_classes.append(entry["item_class"])
        return ResolvedFilterSpec(mode="explicit", item_classes=resolved_classes)
    raise PlanValidationError(f"{context}: invalid filter spec {raw_filter!r}")


def parse_and_validate_plan(
    data: dict[str, Any],
    *,
    catalog: GameCatalog | None = None,
    schema_path: Path | None = None,
) -> ResolvedFactoryPlan:
    """Validate a plan dict against JSON Schema and resolve catalog references."""
    schema = _load_schema(schema_path)
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.absolute_path) or "<root>"
        raise PlanValidationError(f"Schema validation error at {loc}: {first.message}")

    cat = catalog or get_catalog()
    warnings: list[str] = []

    game_build = int(data.get("game_build", EXPECTED_GAME_BUILD))
    if game_build != EXPECTED_GAME_BUILD:
        warnings.append(
            f"Plan game_build is {game_build} (expected Satisfactory 1.2.6 build {EXPECTED_GAME_BUILD})."
        )

    global_targets: list[dict[str, Any]] = []
    for idx, gt in enumerate(data.get("global_targets", [])):
        item_info = _resolve_item_entry(cat, gt["item"], f"global_targets[{idx}].item")
        global_targets.append({**gt, **item_info})

    stations: list[dict[str, Any]] = []
    for s_idx, st in enumerate(data.get("stations", [])):
        resolved_bays: list[dict[str, Any]] = []
        for b_idx, bay in enumerate(st.get("bays", [])):
            bay_copy = dict(bay)
            if bay.get("item"):
                item_info = _resolve_item_entry(
                    cat, bay["item"], f"stations[{s_idx}].bays[{b_idx}].item"
                )
                bay_copy.update(item_info)
            else:
                bay_copy["item_class"] = None
            resolved_bays.append(bay_copy)
        stations.append({**st, "bays": resolved_bays})

    factories: list[dict[str, Any]] = []
    for f_idx, fac in enumerate(data.get("factories", [])):
        fac_copy = dict(fac)
        prefix = f"factories[{f_idx}]({fac['plan_id']})"

        match_hints = dict(fac.get("match_hints") or {})
        if match_hints.get("primary_output_item"):
            primary_info = _resolve_item_entry(
                cat,
                match_hints["primary_output_item"],
                f"{prefix}.match_hints.primary_output_item",
            )
            match_hints["primary_output_item_class"] = primary_info["item_class"]
        fac_copy["match_hints"] = match_hints

        fac_copy["outputs"] = [
            {**o, **_resolve_item_entry(cat, o["item"], f"{prefix}.outputs[{i}].item")}
            for i, o in enumerate(fac.get("outputs", []))
        ]
        fac_copy["inputs"] = [
            {**inp, **_resolve_item_entry(cat, inp["item"], f"{prefix}.inputs[{i}].item")}
            for i, inp in enumerate(fac.get("inputs", []))
        ]
        fac_copy["byproducts"] = [
            {**bp, **_resolve_item_entry(cat, bp["item"], f"{prefix}.byproducts[{i}].item")}
            for i, bp in enumerate(fac.get("byproducts", []))
        ]
        fac_copy["sinks"] = [
            {**sk, **_resolve_item_entry(cat, sk["item"], f"{prefix}.sinks[{i}].item")}
            for i, sk in enumerate(fac.get("sinks", []))
        ]

        resolved_recipes: list[dict[str, Any]] = []
        for r_idx, rec in enumerate(fac.get("recipes", [])):
            try:
                recipe_cls = cat.resolve_recipe(rec["recipe"])
            except ValueError as exc:
                raise PlanValidationError(f"{prefix}.recipes[{r_idx}].recipe: {exc}") from exc
            try:
                building_cls = cat.resolve_building(rec["building"])
            except ValueError as exc:
                raise PlanValidationError(f"{prefix}.recipes[{r_idx}].building: {exc}") from exc
            resolved_recipes.append(
                {
                    **rec,
                    "recipe_class": recipe_cls,
                    "recipe_display_name": cat.recipes[recipe_cls].get("display_name", recipe_cls),
                    "building_class": building_cls,
                    "building_display_name": cat.buildings[building_cls].get(
                        "display_name", building_cls
                    ),
                }
            )
        fac_copy["recipes"] = resolved_recipes
        factories.append(fac_copy)

    train_routes: list[dict[str, Any]] = []
    for r_idx, route in enumerate(data.get("train_routes", [])):
        r_prefix = f"train_routes[{r_idx}]({route['route_id']})"
        resolved_cars = [
            {**car, **_resolve_item_entry(cat, car["item"], f"{r_prefix}.cars[{c_idx}].item")}
            for c_idx, car in enumerate(route.get("cars", []))
        ]
        resolved_stops: list[dict[str, Any]] = []
        for s_idx, stop in enumerate(route.get("stops", [])):
            load_spec = _resolve_filter_spec(
                cat, stop["load"], f"{r_prefix}.stops[{s_idx}].load"
            )
            unload_spec = _resolve_filter_spec(
                cat, stop["unload"], f"{r_prefix}.stops[{s_idx}].unload"
            )
            resolved_stops.append(
                {
                    **stop,
                    "load_resolved": {
                        "mode": load_spec.mode,
                        "item_classes": load_spec.item_classes,
                    },
                    "unload_resolved": {
                        "mode": unload_spec.mode,
                        "item_classes": unload_spec.item_classes,
                    },
                }
            )
        train_routes.append({**route, "cars": resolved_cars, "stops": resolved_stops})

    return ResolvedFactoryPlan(
        plan_name=data["plan_name"],
        schema_version=data["schema_version"],
        game_build=game_build,
        phase=data.get("phase"),
        tolerance_pct=float(data.get("tolerance_pct", 5.0)),
        generated_at=data.get("generated_at"),
        notes=data.get("notes"),
        global_targets=global_targets,
        stations=stations,
        factories=factories,
        train_routes=train_routes,
        warnings=warnings,
        raw=data,
    )


def load_plan_file(
    plan_path: Path | str | None,
    *,
    catalog: GameCatalog | None = None,
    schema_path: Path | None = None,
    missing_ok: bool = True,
) -> ResolvedFactoryPlan | None:
    """Load and validate factory-plan.v1.json from disk.

    Returns None gracefully when plan_path is None or does not exist (when
    missing_ok=True). Raises PlanValidationError on invalid JSON, schema
    errors, unknown items/recipes/buildings, or ambiguous display names.
    """
    if plan_path is None:
        return None
    path = Path(plan_path)
    if not str(path).strip() or not path.is_file():
        if missing_ok:
            return None
        raise FileNotFoundError(f"Plan file not found: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PlanValidationError(f"Invalid JSON in {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise PlanValidationError(f"Plan file {path} must contain a JSON object.")

    return parse_and_validate_plan(data, catalog=catalog, schema_path=schema_path)


def load_plan_bytes(
    raw_bytes: bytes,
    *,
    catalog: GameCatalog | None = None,
    schema_path: Path | None = None,
) -> ResolvedFactoryPlan:
    """Parse and validate uploaded factory-plan.v1.json bytes."""
    try:
        data = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PlanValidationError(f"Invalid plan JSON upload: {exc}") from exc
    if not isinstance(data, dict):
        raise PlanValidationError("Uploaded plan JSON must be an object.")
    return parse_and_validate_plan(data, catalog=catalog, schema_path=schema_path)
