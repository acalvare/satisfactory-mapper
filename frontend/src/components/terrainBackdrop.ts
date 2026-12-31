/**
 * Built-in stylized dark-CAD terrain backdrop for Satisfactory's MASSAGE-2(A-B)b world.
 *
 * Coordinate system: Satisfactory Unreal meters (Unreal cm / 100), North-up on HTML5 2D canvas:
 *   X in [-3246, 4253]  (-X West, +X East)
 *   Y in [-3750, 3750]  (-Y North / top of canvas, +Y South / bottom of canvas)
 */

export interface TerrainBackdropView {
  width: number;
  height: number;
  camX: number;
  camY: number;
  zoom: number;
  opacity: number;
}

type Pt = readonly [number, number];

interface BiomeRegion {
  id: string;
  label: string;
  labelPos: Pt;
  fill: string;
  stroke: string;
  contour?: string;
  polygon: readonly Pt[];
  /** Optional inner elevation plateau contour ring */
  innerContour?: readonly Pt[];
}

interface WaterBody {
  id: string;
  polygon: readonly Pt[];
}

// World bounding frame in Satisfactory meters
const WORLD_MIN_X = -3246;
const WORLD_MAX_X = 4253;
const WORLD_MIN_Y = -3750;
const WORLD_MAX_Y = 3750;

// Main MASSAGE-2(A-B)b continent coastline polygon (clockwise, verified against real world nodes)
const MAIN_LANDMASS: readonly Pt[] = [
  // NW Rocky Desert coast
  [-2950, -1950],
  [-2820, -2300],
  [-2350, -2420],
  [-1750, -2380],
  [-1200, -2320],
  // North coast into Spire Coast peninsula & bays
  [-700, -2350],
  [-200, -2620],
  [260, -2600],
  [550, -2950],
  [1050, -3150],
  [1580, -3380],
  [2150, -3280],
  // NE Dune Desert coast
  [2750, -3250],
  [3450, -3150],
  [4120, -2850],
  [4240, -2250],
  [4180, -1550],
  [4020, -950],
  // East coast into Swamp & Abyss Cliffs
  [3650, -450],
  [3350, 80],
  [3250, 580],
  [2980, 1080],
  [2780, 1580],
  [2480, 2080],
  // SE Blue Crater & Southern Forest coast
  [2120, 2550],
  [1620, 2740],
  [1060, 2720],
  [560, 2780],
  // South Grass Fields coast
  [80, 2980],
  [-480, 3040],
  [-1080, 2960],
  [-1420, 2520],
  [-1680, 2050],
  // West coast: Western Dune Forest, Gold Coast, Oil Islands shelf
  [-2050, 1620],
  [-2120, 1180],
  [-2560, 880],
  [-2760, 520],
  [-2520, 120],
  [-2220, -120],
  [-2580, -360],
  [-2920, -680],
  [-3020, -1250],
];

// Secondary islands around the continent
const SECONDARY_ISLANDS: readonly (readonly Pt[])[] = [
  // Paradise Island (SW)
  [
    [-2360, 2320],
    [-2040, 2180],
    [-1680, 2340],
    [-1560, 2680],
    [-1760, 2960],
    [-2180, 2940],
    [-2420, 2660],
  ],
  // Spire Coast western island
  [
    [-580, -2880],
    [-280, -2960],
    [-110, -2760],
    [-240, -2580],
    [-520, -2660],
  ],
  // Spire Coast northern reef island
  [
    [120, -3180],
    [480, -3260],
    [660, -3080],
    [420, -2940],
    [140, -3000],
  ],
  // Spire Coast eastern pinnacle island
  [
    [880, -3420],
    [1280, -3480],
    [1420, -3280],
    [1160, -3160],
    [860, -3240],
  ],
  // Gold Coast outer oil island
  [
    [-2880, 280],
    [-2640, 210],
    [-2540, 420],
    [-2680, 580],
    [-2900, 480],
  ],
  // SE coastal islet off Blue Crater
  [
    [2320, 2460],
    [2560, 2380],
    [2640, 2560],
    [2440, 2660],
  ],
];

// Major inland lakes, estuaries, and coastal bays
const WATER_BODIES: readonly WaterBody[] = [
  // Crater Lakes (north-central highland basin)
  {
    id: 'crater_lakes_main',
    polygon: [
      [-460, -1080],
      [-180, -1180],
      [60, -1020],
      [40, -760],
      [-210, -680],
      [-440, -820],
    ],
  },
  {
    id: 'crater_lakes_west',
    polygon: [
      [-760, -960],
      [-560, -1040],
      [-480, -880],
      [-640, -760],
      [-800, -840],
    ],
  },
  // Lake Forest water body
  {
    id: 'lake_forest',
    polygon: [
      [140, -740],
      [440, -820],
      [640, -640],
      [540, -400],
      [260, -380],
      [100, -540],
    ],
  },
  // Gold Coast / Western Beaches lagoon
  {
    id: 'gold_coast_lagoon',
    polygon: [
      [-2720, 80],
      [-2360, 120],
      [-2240, 340],
      [-2420, 580],
      [-2740, 440],
    ],
  },
  // Blue Crater lake (SE)
  {
    id: 'blue_crater_lake',
    polygon: [
      [1120, 1620],
      [1480, 1520],
      [1740, 1740],
      [1680, 2060],
      [1360, 2120],
      [1080, 1920],
    ],
  },
  // Swamp estuary & eastern delta
  {
    id: 'swamp_estuary',
    polygon: [
      [2160, 80],
      [2640, 40],
      [3040, 240],
      [2920, 520],
      [2460, 520],
      [2140, 320],
    ],
  },
  // Spire Coast western bay
  {
    id: 'spire_coast_bay_w',
    polygon: [
      [-260, -2540],
      [140, -2640],
      [420, -2420],
      [280, -2180],
      [-100, -2220],
    ],
  },
  // Spire Coast eastern bay
  {
    id: 'spire_coast_bay_e',
    polygon: [
      [620, -2840],
      [1040, -2960],
      [1260, -2680],
      [980, -2440],
      [620, -2540],
    ],
  },
  // Grass Fields waterfall basin / southern cove
  {
    id: 'grass_fields_pond',
    polygon: [
      [-1020, 1880],
      [-760, 1820],
      [-680, 2020],
      [-880, 2140],
      [-1080, 2040],
    ],
  },
  // Dune Desert oasis
  {
    id: 'dune_desert_oasis',
    polygon: [
      [2920, -1820],
      [3220, -1900],
      [3320, -1680],
      [3100, -1520],
      [2880, -1640],
    ],
  },
];

// All 18 MASSAGE-2(A-B)b biomes with dark-CAD translucent fills, elevation contours, and label anchors
const BIOME_REGIONS: readonly BiomeRegion[] = [
  {
    id: 'rocky_desert',
    label: 'ROCKY DESERT',
    labelPos: [-1800, -1400],
    fill: 'rgba(180, 134, 82, 0.16)',
    stroke: 'rgba(217, 169, 110, 0.24)',
    contour: 'rgba(217, 169, 110, 0.16)',
    polygon: [
      [-2980, -2100],
      [-1900, -2380],
      [-1050, -2200],
      [-920, -1350],
      [-1200, -680],
      [-2150, -450],
      [-2950, -780],
    ],
    innerContour: [
      [-2380, -1720],
      [-1680, -1880],
      [-1320, -1440],
      [-1540, -1040],
      [-2220, -1100],
    ],
  },
  {
    id: 'northern_forest',
    label: 'NORTHERN FOREST',
    labelPos: [-200, -1500],
    fill: 'rgba(34, 139, 94, 0.18)',
    stroke: 'rgba(74, 222, 128, 0.22)',
    contour: 'rgba(74, 222, 128, 0.14)',
    polygon: [
      [-1080, -2220],
      [-150, -2160],
      [420, -1860],
      [260, -1240],
      [-480, -1160],
      [-1040, -1420],
    ],
  },
  {
    id: 'spire_coast',
    label: 'SPIRE COAST',
    labelPos: [500, -2400],
    fill: 'rgba(45, 148, 168, 0.18)',
    stroke: 'rgba(56, 189, 248, 0.26)',
    contour: 'rgba(125, 211, 252, 0.15)',
    polygon: [
      [-700, -2420],
      [180, -2880],
      [1260, -3300],
      [1860, -2820],
      [1480, -2060],
      [480, -1960],
      [-340, -2080],
    ],
  },
  {
    id: 'dune_desert',
    label: 'DUNE DESERT',
    labelPos: [2400, -1600],
    fill: 'rgba(217, 152, 68, 0.18)',
    stroke: 'rgba(251, 191, 36, 0.25)',
    contour: 'rgba(251, 191, 36, 0.16)',
    polygon: [
      [1520, -3260],
      [3450, -3150],
      [4220, -2520],
      [4140, -1120],
      [3520, -480],
      [2340, -640],
      [1620, -1240],
      [1440, -2160],
    ],
    innerContour: [
      [2120, -2380],
      [3140, -2420],
      [3620, -1680],
      [3220, -1040],
      [2260, -1180],
    ],
  },
  {
    id: 'desert_canyons',
    label: 'DESERT CANYONS',
    labelPos: [700, -1300],
    fill: 'rgba(186, 108, 66, 0.17)',
    stroke: 'rgba(251, 146, 60, 0.24)',
    contour: 'rgba(251, 146, 60, 0.15)',
    polygon: [
      [240, -1960],
      [1440, -2060],
      [1680, -1240],
      [1120, -840],
      [440, -960],
      [160, -1380],
    ],
  },
  {
    id: 'gold_coast',
    label: 'GOLD COAST',
    labelPos: [-2400, 300],
    fill: 'rgba(202, 162, 74, 0.17)',
    stroke: 'rgba(250, 204, 21, 0.24)',
    polygon: [
      [-2880, -480],
      [-2120, -380],
      [-1920, 260],
      [-2120, 940],
      [-2740, 820],
      [-2880, 260],
    ],
  },
  {
    id: 'western_dune_forest',
    label: 'WESTERN DUNE FOREST',
    labelPos: [-1500, 600],
    fill: 'rgba(132, 148, 72, 0.16)',
    stroke: 'rgba(163, 230, 53, 0.20)',
    polygon: [
      [-2080, -360],
      [-1140, -420],
      [-1040, 480],
      [-1120, 1420],
      [-1880, 1520],
      [-2140, 860],
    ],
  },
  {
    id: 'crater_lakes',
    label: 'CRATER LAKES',
    labelPos: [-200, -900],
    fill: 'rgba(52, 140, 165, 0.18)',
    stroke: 'rgba(56, 189, 248, 0.26)',
    contour: 'rgba(125, 211, 252, 0.18)',
    polygon: [
      [-1060, -1240],
      [-180, -1320],
      [280, -1040],
      [180, -460],
      [-480, -360],
      [-1080, -640],
    ],
  },
  {
    id: 'lake_forest',
    label: 'LAKE FOREST',
    labelPos: [400, -500],
    fill: 'rgba(38, 138, 114, 0.18)',
    stroke: 'rgba(52, 211, 153, 0.22)',
    polygon: [
      [120, -960],
      [960, -860],
      [1040, -240],
      [580, 60],
      [40, -140],
    ],
  },
  {
    id: 'titan_forest',
    label: 'TITAN FOREST',
    labelPos: [1400, -400],
    fill: 'rgba(42, 118, 78, 0.20)',
    stroke: 'rgba(74, 222, 128, 0.24)',
    contour: 'rgba(74, 222, 128, 0.16)',
    polygon: [
      [960, -980],
      [1860, -940],
      [2180, -420],
      [2040, 380],
      [1220, 480],
      [780, -120],
    ],
    innerContour: [
      [1180, -640],
      [1680, -600],
      [1820, -160],
      [1460, 120],
      [1080, -180],
    ],
  },
  {
    id: 'red_jungle',
    label: 'RED JUNGLE',
    labelPos: [-600, 400],
    fill: 'rgba(176, 68, 78, 0.20)',
    stroke: 'rgba(244, 114, 128, 0.28)',
    contour: 'rgba(251, 113, 133, 0.20)',
    polygon: [
      [-1140, -280],
      [-240, -320],
      [240, 80],
      [120, 680],
      [-740, 820],
      [-1180, 380],
    ],
    innerContour: [
      [-920, 80],
      [-460, -40],
      [-120, 260],
      [-360, 560],
      [-860, 480],
    ],
  },
  {
    id: 'red_bamboo_fields',
    label: 'RED BAMBOO FIELDS',
    labelPos: [-200, 900],
    fill: 'rgba(164, 78, 96, 0.19)',
    stroke: 'rgba(244, 114, 182, 0.26)',
    contour: 'rgba(244, 114, 182, 0.18)',
    polygon: [
      [-980, 680],
      [240, 520],
      [840, 840],
      [680, 1360],
      [-280, 1460],
      [-1040, 1220],
    ],
    innerContour: [
      [-640, 820],
      [140, 740],
      [440, 1020],
      [-80, 1220],
      [-680, 1080],
    ],
  },
  {
    id: 'swamp',
    label: 'SWAMP',
    labelPos: [2400, 200],
    fill: 'rgba(72, 118, 92, 0.20)',
    stroke: 'rgba(94, 234, 212, 0.24)',
    contour: 'rgba(94, 234, 212, 0.14)',
    polygon: [
      [1980, -480],
      [3380, -340],
      [3260, 680],
      [2440, 860],
      [1820, 580],
      [1880, -40],
    ],
  },
  {
    id: 'abyss_cliffs',
    label: 'ABYSS CLIFFS',
    labelPos: [2500, 1400],
    fill: 'rgba(84, 98, 122, 0.20)',
    stroke: 'rgba(148, 163, 184, 0.26)',
    contour: 'rgba(148, 163, 184, 0.16)',
    polygon: [
      [1860, 680],
      [3040, 720],
      [2820, 1660],
      [2260, 2140],
      [1780, 1640],
      [1680, 1080],
    ],
  },
  {
    id: 'blue_crater',
    label: 'BLUE CRATER',
    labelPos: [1400, 1800],
    fill: 'rgba(46, 114, 158, 0.20)',
    stroke: 'rgba(56, 189, 248, 0.28)',
    contour: 'rgba(56, 189, 248, 0.18)',
    polygon: [
      [840, 1240],
      [1880, 1220],
      [2260, 1980],
      [1980, 2600],
      [1040, 2640],
      [740, 2020],
    ],
  },
  {
    id: 'southern_forest',
    label: 'SOUTHERN FOREST',
    labelPos: [300, 2000],
    fill: 'rgba(56, 134, 82, 0.17)',
    stroke: 'rgba(74, 222, 128, 0.22)',
    polygon: [
      [-180, 1420],
      [880, 1380],
      [1020, 2560],
      [260, 2740],
      [-260, 2280],
    ],
  },
  {
    id: 'grass_fields',
    label: 'GRASS FIELDS',
    labelPos: [-600, 2300],
    fill: 'rgba(76, 158, 86, 0.18)',
    stroke: 'rgba(134, 239, 172, 0.24)',
    contour: 'rgba(134, 239, 172, 0.14)',
    polygon: [
      [-1720, 1520],
      [-240, 1460],
      [180, 2420],
      [-80, 2940],
      [-1080, 2960],
      [-1580, 2260],
    ],
    innerContour: [
      [-1180, 2060],
      [-420, 1980],
      [-140, 2480],
      [-760, 2720],
      [-1260, 2480],
    ],
  },
  {
    id: 'paradise_island',
    label: 'PARADISE ISLAND',
    labelPos: [-2000, 2600],
    fill: 'rgba(52, 168, 118, 0.20)',
    stroke: 'rgba(52, 211, 153, 0.30)',
    polygon: [
      [-2360, 2320],
      [-2040, 2180],
      [-1680, 2340],
      [-1560, 2680],
      [-1760, 2960],
      [-2180, 2940],
      [-2420, 2660],
    ],
  },
];

// Subtle topographic ridge lines across the central highlands and desert dunes
const ELEVATION_CONTOURS: readonly (readonly Pt[])[] = [
  // Central highland massif outer ring
  [
    [-1240, -1060],
    [-420, -1380],
    [680, -1040],
    [1640, -820],
    [1920, -80],
    [1440, 740],
    [640, 1340],
    [-380, 1480],
    [-1160, 1080],
    [-1320, 140],
  ],
  // Central plateau upper ring
  [
    [-980, -340],
    [-220, -480],
    [540, -180],
    [820, 480],
    [420, 1160],
    [-460, 1260],
    [-1020, 740],
  ],
];

/**
 * Trace a smooth closed quadratic Bezier loop through polygon midpoints.
 * Produces organic coastlines and natural biome boundaries with minimal overhead.
 */
function traceSmoothClosedPath(
  ctx: CanvasRenderingContext2D,
  pts: readonly Pt[],
  wxToSx: (wx: number) => number,
  wyToSy: (wy: number) => number,
  scaleFromCentroid = 1,
): void {
  const n = pts.length;
  if (n < 3) return;

  let cx = 0;
  let cy = 0;
  if (scaleFromCentroid !== 1) {
    for (let i = 0; i < n; i++) {
      cx += pts[i][0];
      cy += pts[i][1];
    }
    cx /= n;
    cy /= n;
  }

  const getPt = (idx: number): [number, number] => {
    const p = pts[(idx + n) % n];
    if (scaleFromCentroid === 1) {
      return [wxToSx(p[0]), wyToSy(p[1])];
    }
    const wx = cx + (p[0] - cx) * scaleFromCentroid;
    const wy = cy + (p[1] - cy) * scaleFromCentroid;
    return [wxToSx(wx), wyToSy(wy)];
  };

  const pLast = getPt(n - 1);
  const pFirst = getPt(0);
  ctx.moveTo((pLast[0] + pFirst[0]) * 0.5, (pLast[1] + pFirst[1]) * 0.5);

  for (let i = 0; i < n; i++) {
    const curr = getPt(i);
    const next = getPt(i + 1);
    const midX = (curr[0] + next[0]) * 0.5;
    const midY = (curr[1] + next[1]) * 0.5;
    ctx.quadraticCurveTo(curr[0], curr[1], midX, midY);
  }
  ctx.closePath();
}

export function drawBuiltInTerrainBackdrop(
  ctx: CanvasRenderingContext2D,
  view: TerrainBackdropView,
): void {
  const { width, height, camX, camY, zoom, opacity } = view;
  if (opacity <= 0.005) return;

  const wxToSx = (wx: number) => (wx - camX) * zoom + width / 2;
  const wyToSy = (wy: number) => (wy - camY) * zoom + height / 2;

  ctx.save();
  ctx.globalAlpha = opacity;

  // 1. Deep ocean background gradient across the viewport
  const oceanGrad = ctx.createRadialGradient(
    wxToSx(500),
    wyToSy(0),
    Math.max(40, 1200 * zoom),
    wxToSx(500),
    wyToSy(0),
    Math.max(width, height) * 1.15,
  );
  oceanGrad.addColorStop(0, '#092034');
  oceanGrad.addColorStop(0.55, '#071726');
  oceanGrad.addColorStop(1, '#040d17');
  ctx.fillStyle = oceanGrad;
  ctx.fillRect(0, 0, width, height);

  // 2. Bathymetric outer shelf rings around the continent
  const shelfRings: ReadonlyArray<{ scale: number; fill: string; stroke: string }> = [
    { scale: 1.14, fill: 'rgba(14, 52, 82, 0.24)', stroke: 'rgba(56, 189, 248, 0.08)' },
    { scale: 1.06, fill: 'rgba(18, 72, 108, 0.28)', stroke: 'rgba(56, 189, 248, 0.14)' },
  ];
  for (const ring of shelfRings) {
    ctx.beginPath();
    traceSmoothClosedPath(ctx, MAIN_LANDMASS, wxToSx, wyToSy, ring.scale);
    for (const isl of SECONDARY_ISLANDS) {
      traceSmoothClosedPath(ctx, isl, wxToSx, wyToSy, ring.scale * 1.05);
    }
    ctx.fillStyle = ring.fill;
    ctx.fill();
    ctx.strokeStyle = ring.stroke;
    ctx.lineWidth = 1;
    ctx.stroke();
  }

  // 3. Base landmass fill (main continent + secondary islands)
  ctx.beginPath();
  traceSmoothClosedPath(ctx, MAIN_LANDMASS, wxToSx, wyToSy);
  for (const isl of SECONDARY_ISLANDS) {
    traceSmoothClosedPath(ctx, isl, wxToSx, wyToSy);
  }
  ctx.fillStyle = '#111c26';
  ctx.fill();

  // 4. Clipped interior: biome regions, elevation contours, and inland water bodies
  ctx.save();
  ctx.clip();

  // Subtle continental terrain relief wash
  const landGrad = ctx.createRadialGradient(
    wxToSx(100),
    wyToSy(100),
    Math.max(20, 300 * zoom),
    wxToSx(300),
    wyToSy(0),
    Math.max(120, 4200 * zoom),
  );
  landGrad.addColorStop(0, 'rgba(38, 56, 72, 0.42)');
  landGrad.addColorStop(0.55, 'rgba(22, 34, 46, 0.24)');
  landGrad.addColorStop(1, 'rgba(10, 18, 28, 0.18)');
  ctx.fillStyle = landGrad;
  ctx.fillRect(0, 0, width, height);

  // Translucent biome regions
  for (const biome of BIOME_REGIONS) {
    ctx.beginPath();
    traceSmoothClosedPath(ctx, biome.polygon, wxToSx, wyToSy);
    ctx.fillStyle = biome.fill;
    ctx.fill();
    ctx.strokeStyle = biome.stroke;
    ctx.lineWidth = 1;
    ctx.stroke();

    if (biome.innerContour && biome.contour) {
      ctx.beginPath();
      traceSmoothClosedPath(ctx, biome.innerContour, wxToSx, wyToSy);
      ctx.strokeStyle = biome.contour;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 5]);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  // Highland elevation contour rings
  ctx.strokeStyle = 'rgba(148, 163, 184, 0.13)';
  ctx.lineWidth = 1;
  ctx.setLineDash([6, 6]);
  for (const contour of ELEVATION_CONTOURS) {
    ctx.beginPath();
    traceSmoothClosedPath(ctx, contour, wxToSx, wyToSy);
    ctx.stroke();
  }
  ctx.setLineDash([]);

  // Major inland water bodies & bays
  for (const water of WATER_BODIES) {
    ctx.beginPath();
    traceSmoothClosedPath(ctx, water.polygon, wxToSx, wyToSy);
    ctx.fillStyle = '#08233a';
    ctx.fill();
    ctx.strokeStyle = 'rgba(56, 189, 248, 0.42)';
    ctx.lineWidth = Math.max(1, Math.min(2, zoom * 6));
    ctx.stroke();
  }

  ctx.restore();

  // 5. Crisp double-stroke CAD coastline over the landmass & islands
  ctx.beginPath();
  traceSmoothClosedPath(ctx, MAIN_LANDMASS, wxToSx, wyToSy);
  for (const isl of SECONDARY_ISLANDS) {
    traceSmoothClosedPath(ctx, isl, wxToSx, wyToSy);
  }
  ctx.strokeStyle = 'rgba(56, 189, 248, 0.18)';
  ctx.lineWidth = Math.max(3, Math.min(6, zoom * 16));
  ctx.stroke();

  ctx.strokeStyle = 'rgba(125, 211, 252, 0.46)';
  ctx.lineWidth = Math.max(1.1, Math.min(2.2, zoom * 6));
  ctx.stroke();

  // 6. Satisfactory world bounds CAD frame
  const bx1 = wxToSx(WORLD_MIN_X);
  const by1 = wyToSy(WORLD_MIN_Y);
  const bw = (WORLD_MAX_X - WORLD_MIN_X) * zoom;
  const bh = (WORLD_MAX_Y - WORLD_MIN_Y) * zoom;
  ctx.strokeStyle = 'rgba(56, 189, 248, 0.18)';
  ctx.lineWidth = 1;
  ctx.setLineDash([8, 6]);
  ctx.strokeRect(bx1, by1, bw, bh);
  ctx.setLineDash([]);

  if (zoom >= 0.04 && zoom <= 0.45) {
    ctx.fillStyle = 'rgba(125, 211, 252, 0.42)';
    ctx.font = '600 10px JetBrains Mono, monospace';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'bottom';
    ctx.fillText('MASSAGE-2(A-B)b // BUILT-IN BIOME MAP', bx1 + 8, by1 - 6);
  }

  // 7. Zoom-aware crisp CAD monospace biome labels
  // Readable at overview/regional zooms and softly faded out when zoomed deep into factories
  if (zoom >= 0.045 && zoom <= 0.72) {
    const fadeIn = Math.min(1, (zoom - 0.045) / 0.04);
    const fadeOut = zoom > 0.42 ? Math.max(0, 1 - (zoom - 0.42) / 0.3) : 1;
    const labelAlpha = opacity * fadeIn * fadeOut * 0.85;

    if (labelAlpha > 0.04) {
      const fontSize = Math.round(Math.max(8.5, Math.min(12, 7.5 + zoom * 18)));
      ctx.font = `600 ${fontSize}px JetBrains Mono, monospace`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.lineJoin = 'round';
      ctx.lineWidth = 3;

      for (const biome of BIOME_REGIONS) {
        const sx = wxToSx(biome.labelPos[0]);
        const sy = wyToSy(biome.labelPos[1]);
        if (sx < -120 || sx > width + 120 || sy < -30 || sy > height + 30) continue;

        ctx.globalAlpha = labelAlpha;
        ctx.strokeStyle = 'rgba(7, 11, 17, 0.88)';
        ctx.strokeText(biome.label, sx, sy);
        ctx.fillStyle = 'rgba(203, 213, 225, 0.82)';
        ctx.fillText(biome.label, sx, sy);
      }
    }
  }

  ctx.restore();
}
