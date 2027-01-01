"""Deterministic MASSAGE-2(A-B)b biome and compass region classifier.

Mirrors the exact biome polygons and Unreal-meter world bounds defined in
``frontend/src/components/terrainBackdrop.ts``:
  - X in [-3246, +4253] (-X West, +X East)
  - Y in [-3750, +3750] (-Y North, +Y South)
"""

from __future__ import annotations

from dataclasses import dataclass
import math


WORLD_MIN_X = -3246.0
WORLD_MAX_X = 4253.0
WORLD_MIN_Y = -3750.0
WORLD_MAX_Y = 3750.0

WORLD_CENTER_X = 500.0
WORLD_CENTER_Y = 0.0

# Coastal buffer (meters) within which off-polygon coordinates (such as
# shoreline docks or oil platforms) snap to the closest biome boundary.
OFFSHORE_THRESHOLD_M = 1200.0

Point2D = tuple[float, float]


@dataclass(frozen=True)
class BiomeRegionDef:
    biome_id: str
    display_name: str
    compass_prefix: str
    label_pos: Point2D
    polygon: tuple[Point2D, ...]

    @property
    def region_label(self) -> str:
        return f"{self.compass_prefix} ({self.display_name})"


# Exact 18 MASSAGE-2(A-B)b biomes mirrored from terrainBackdrop.ts.
BIOME_REGIONS: tuple[BiomeRegionDef, ...] = (
    BiomeRegionDef(
        biome_id="rocky_desert",
        display_name="Rocky Desert",
        compass_prefix="far northwest",
        label_pos=(-1800.0, -1400.0),
        polygon=(
            (-2980.0, -2100.0),
            (-1900.0, -2380.0),
            (-1050.0, -2200.0),
            (-920.0, -1350.0),
            (-1200.0, -680.0),
            (-2150.0, -450.0),
            (-2950.0, -780.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="northern_forest",
        display_name="Northern Forest",
        compass_prefix="north",
        label_pos=(-200.0, -1500.0),
        polygon=(
            (-1080.0, -2220.0),
            (-150.0, -2160.0),
            (420.0, -1860.0),
            (260.0, -1240.0),
            (-480.0, -1160.0),
            (-1040.0, -1420.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="spire_coast",
        display_name="Spire Coast",
        compass_prefix="north",
        label_pos=(500.0, -2400.0),
        polygon=(
            (-700.0, -2420.0),
            (180.0, -2880.0),
            (1260.0, -3300.0),
            (1860.0, -2820.0),
            (1480.0, -2060.0),
            (480.0, -1960.0),
            (-340.0, -2080.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="dune_desert",
        display_name="Dune Desert",
        compass_prefix="northeast",
        label_pos=(2400.0, -1600.0),
        polygon=(
            (1520.0, -3260.0),
            (3450.0, -3150.0),
            (4220.0, -2520.0),
            (4140.0, -1120.0),
            (3520.0, -480.0),
            (2340.0, -640.0),
            (1620.0, -1240.0),
            (1440.0, -2160.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="desert_canyons",
        display_name="Desert Canyons",
        compass_prefix="north",
        label_pos=(700.0, -1300.0),
        polygon=(
            (240.0, -1960.0),
            (1440.0, -2060.0),
            (1680.0, -1240.0),
            (1120.0, -840.0),
            (440.0, -960.0),
            (160.0, -1380.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="gold_coast",
        display_name="Gold Coast",
        compass_prefix="west coast",
        label_pos=(-2400.0, 300.0),
        polygon=(
            (-2880.0, -480.0),
            (-2120.0, -380.0),
            (-1920.0, 260.0),
            (-2120.0, 940.0),
            (-2740.0, 820.0),
            (-2880.0, 260.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="western_dune_forest",
        display_name="Western Dune Forest",
        compass_prefix="west",
        label_pos=(-1500.0, 600.0),
        polygon=(
            (-2080.0, -360.0),
            (-1140.0, -420.0),
            (-1040.0, 480.0),
            (-1120.0, 1420.0),
            (-1880.0, 1520.0),
            (-2140.0, 860.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="crater_lakes",
        display_name="Crater Lakes",
        compass_prefix="center",
        label_pos=(-200.0, -900.0),
        polygon=(
            (-1060.0, -1240.0),
            (-180.0, -1320.0),
            (280.0, -1040.0),
            (180.0, -460.0),
            (-480.0, -360.0),
            (-1080.0, -640.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="lake_forest",
        display_name="Lake Forest",
        compass_prefix="center",
        label_pos=(400.0, -500.0),
        polygon=(
            (120.0, -960.0),
            (960.0, -860.0),
            (1040.0, -240.0),
            (580.0, 60.0),
            (40.0, -140.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="titan_forest",
        display_name="Titan Forest",
        compass_prefix="center",
        label_pos=(1400.0, -400.0),
        polygon=(
            (960.0, -980.0),
            (1860.0, -940.0),
            (2180.0, -420.0),
            (2040.0, 380.0),
            (1220.0, 480.0),
            (780.0, -120.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="red_jungle",
        display_name="Red Jungle",
        compass_prefix="center",
        label_pos=(-600.0, 400.0),
        polygon=(
            (-1140.0, -280.0),
            (-240.0, -320.0),
            (240.0, 80.0),
            (120.0, 680.0),
            (-740.0, 820.0),
            (-1180.0, 380.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="red_bamboo_fields",
        display_name="Red Bamboo Fields",
        compass_prefix="center",
        label_pos=(-200.0, 900.0),
        polygon=(
            (-980.0, 680.0),
            (240.0, 520.0),
            (840.0, 840.0),
            (680.0, 1360.0),
            (-280.0, 1460.0),
            (-1040.0, 1220.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="swamp",
        display_name="Swamp",
        compass_prefix="east",
        label_pos=(2400.0, 200.0),
        polygon=(
            (1980.0, -480.0),
            (3380.0, -340.0),
            (3260.0, 680.0),
            (2440.0, 860.0),
            (1820.0, 580.0),
            (1880.0, -40.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="abyss_cliffs",
        display_name="Abyss Cliffs",
        compass_prefix="southeast",
        label_pos=(2500.0, 1400.0),
        polygon=(
            (1860.0, 680.0),
            (3040.0, 720.0),
            (2820.0, 1660.0),
            (2260.0, 2140.0),
            (1780.0, 1640.0),
            (1680.0, 1080.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="blue_crater",
        display_name="Blue Crater",
        compass_prefix="southeast",
        label_pos=(1400.0, 1800.0),
        polygon=(
            (840.0, 1240.0),
            (1880.0, 1220.0),
            (2260.0, 1980.0),
            (1980.0, 2600.0),
            (1040.0, 2640.0),
            (740.0, 2020.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="southern_forest",
        display_name="Southern Forest",
        compass_prefix="south",
        label_pos=(300.0, 2000.0),
        polygon=(
            (-180.0, 1420.0),
            (880.0, 1380.0),
            (1020.0, 2560.0),
            (260.0, 2740.0),
            (-260.0, 2280.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="grass_fields",
        display_name="Grass Fields",
        compass_prefix="south",
        label_pos=(-600.0, 2300.0),
        polygon=(
            (-1720.0, 1520.0),
            (-240.0, 1460.0),
            (180.0, 2420.0),
            (-80.0, 2940.0),
            (-1080.0, 2960.0),
            (-1580.0, 2260.0),
        ),
    ),
    BiomeRegionDef(
        biome_id="paradise_island",
        display_name="Paradise Island",
        compass_prefix="southwest",
        label_pos=(-2000.0, 2600.0),
        polygon=(
            (-2360.0, 2320.0),
            (-2040.0, 2180.0),
            (-1680.0, 2340.0),
            (-1560.0, 2680.0),
            (-1760.0, 2960.0),
            (-2180.0, 2940.0),
            (-2420.0, 2660.0),
        ),
    ),
)


def _point_to_segment_dist_sq(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx = bx - ax
    dy = by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        rx = px - ax
        ry = py - ay
        return rx * rx + ry * ry
    t = ((px - ax) * dx + (py - ay) * dy) / seg_len_sq
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    cx = ax + t * dx
    cy = ay + t * dy
    rx = px - cx
    ry = py - cy
    return rx * rx + ry * ry


def _point_in_polygon(px: float, py: float, polygon: tuple[Point2D, ...]) -> bool:
    n = len(polygon)
    if n < 3:
        return False
    inside = False
    x1, y1 = polygon[-1]
    for x2, y2 in polygon:
        if _point_to_segment_dist_sq(px, py, x1, y1, x2, y2) <= 1e-9:
            return True
        if (y1 > py) != (y2 > py):
            x_intersect = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px <= x_intersect:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _polygon_boundary_dist_sq(px: float, py: float, polygon: tuple[Point2D, ...]) -> float:
    best = math.inf
    x1, y1 = polygon[-1]
    for x2, y2 in polygon:
        d_sq = _point_to_segment_dist_sq(px, py, x1, y1, x2, y2)
        if d_sq < best:
            best = d_sq
        x1, y1 = x2, y2
    return best


def _label_dist_sq(px: float, py: float, biome: BiomeRegionDef) -> float:
    dx = px - biome.label_pos[0]
    dy = py - biome.label_pos[1]
    return dx * dx + dy * dy


def _fallback_compass(x_m: float, y_m: float) -> str:
    dx = x_m - WORLD_CENTER_X
    dy = y_m - WORLD_CENTER_Y
    if abs(dx) < 700.0 and abs(dy) < 700.0:
        return "center"
    # Angle in degrees: 0 = East (+X), 90 = South (+Y), -90 = North (-Y)
    angle_deg = math.degrees(math.atan2(dy, dx))
    if -22.5 <= angle_deg < 22.5:
        return "east"
    if 22.5 <= angle_deg < 67.5:
        return "southeast"
    if 67.5 <= angle_deg < 112.5:
        return "south"
    if 112.5 <= angle_deg < 157.5:
        return "southwest"
    if angle_deg >= 157.5 or angle_deg < -157.5:
        return "west"
    if -157.5 <= angle_deg < -112.5:
        return "northwest"
    if -112.5 <= angle_deg < -67.5:
        return "north"
    return "northeast"


def classify_biome(x_m: float, y_m: float) -> BiomeRegionDef | None:
    """Return the matching BiomeRegionDef for (x_m, y_m), or None if far offshore."""
    if not (math.isfinite(x_m) and math.isfinite(y_m)):
        return None

    containing: list[tuple[float, int, BiomeRegionDef]] = []
    for idx, biome in enumerate(BIOME_REGIONS):
        if _point_in_polygon(x_m, y_m, biome.polygon):
            containing.append((_label_dist_sq(x_m, y_m, biome), idx, biome))

    if containing:
        containing.sort(key=lambda item: (item[0], item[1]))
        return containing[0][2]

    nearest: list[tuple[float, float, int, BiomeRegionDef]] = []
    for idx, biome in enumerate(BIOME_REGIONS):
        edge_dist_sq = _polygon_boundary_dist_sq(x_m, y_m, biome.polygon)
        nearest.append((edge_dist_sq, _label_dist_sq(x_m, y_m, biome), idx, biome))

    nearest.sort(key=lambda item: (item[0], item[1], item[2]))
    best_dist_sq, _, _, best_biome = nearest[0]
    if best_dist_sq <= OFFSHORE_THRESHOLD_M * OFFSHORE_THRESHOLD_M:
        return best_biome
    return None


def classify_region_label(x_m: float, y_m: float) -> str:
    """Return a deterministic compass + biome label for Satisfactory world meters."""
    if not (math.isfinite(x_m) and math.isfinite(y_m)):
        return "unknown"
    biome = classify_biome(x_m, y_m)
    if biome is not None:
        return biome.region_label
    return f"{_fallback_compass(x_m, y_m)} (Offshore)"
