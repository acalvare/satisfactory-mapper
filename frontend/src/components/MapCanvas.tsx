import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Compass,
  Crosshair,
  Layers,
  MapPin,
  Maximize2,
  Minus,
  Plus,
  RefreshCw,
  Tag,
  TrainFront,
  X,
} from 'lucide-react';
import {
  api,
  type MacroGraphResponse,
  type MapActiveTrain,
  type MapFactoryFootprint,
  type MapPowerCircuitSummary,
  type MapRailSignal,
  type MapResourceNode,
  type MapTrainStation,
  type Schemas,
  type WorldMapResponse,
} from '../api/client';
import { useAppStore } from '../store';
import type { MapLayerVisibility } from '../store/slices/mapSlice';
import { getViewById } from '../views/registry';
import { cacheFactoryDisplayNames } from './FactoryDrawer';
import { drawBuiltInTerrainBackdrop } from './terrainBackdrop';
import {
  StationBayStripChips,
  StationPill,
  formatCanvasStationLabel,
  getDirectionStyle,
  getStationBayStrip,
  getStationDirection,
  getStationRawName,
  getStationVisitingTrains,
} from './StationPill';
import {
  EFFICIENCY_BANDS,
  HealthBadge,
  InferredBadge,
  LegacyBadge,
  SeverityBadge,
  formatMw,
  formatNumber,
  formatRate,
  getEfficiencyBandStyle,
  type EfficiencyBandKey,
} from './telemetry';

interface CameraState {
  x: number;
  y: number;
  zoom: number; // pixels per world meter
}

interface CameraAnimation {
  startX: number;
  startY: number;
  startZoom: number;
  targetX: number;
  targetY: number;
  targetZoom: number;
  startTime: number;
  durationMs: number;
}

interface FactoryHoverBottleneckItem {
  item_class: string;
  item_name: string;
  color?: string | null;
  affected_machines: number;
  total_recipe_machines: number;
  demand_per_min?: number | null;
  unit?: 'items/min' | 'm3/min' | (string & {}) | null;
  reason?: string | null;
  live_rate_per_min?: number | null;
  required_rate_per_min?: number | null;
  source_kind?:
    | 'train'
    | 'belt_pipe'
    | 'extractor'
    | 'unconnected'
    | 'onsite_belt_bottleneck'
    | 'onsite_underbuilt'
    | 'onsite_standby'
    | 'onsite_unpowered'
    | 'hybrid'
    | 'pipe_sloshing'
    | null;
  source_badge?: string | null;
  causal_chain?: string | null;
}

type HoverFactoryFootprint = Omit<MapFactoryFootprint, 'missing_inputs' | 'blocked_outputs'> & {
  missing_inputs?: FactoryHoverBottleneckItem[];
  blocked_outputs?: FactoryHoverBottleneckItem[];
  unpowered_machines?: number | null;
  paused_machines?: number | null;
};

type MacroGraphEdge = Schemas['MacroGraphEdge'];
type EnrichedMacroEdge = MacroGraphEdge & {
  train_id?: string | null;
  source_station_name?: string | null;
  target_station_name?: string | null;
};

interface FactoryFlowArcItem {
  itemClass: string;
  itemName: string;
  color: string;
  ratePerMin: number;
  capacityPerMin: number;
  unit: string;
  utilizationPct: number;
}

interface FactoryFlowArc {
  id: string;
  direction: 'incoming' | 'outgoing';
  sourceFactoryId: string;
  targetFactoryId: string;
  sourceFactoryName: string;
  targetFactoryName: string;
  peerFactoryId: string;
  peerFactoryName: string;
  peerKind: 'factory' | 'station' | 'resource_hub';
  peerVisibleOnMap: boolean;
  transportMode: 'train' | 'belt' | 'pipe' | 'drone';
  trainId: string | null;
  trainName: string | null;
  sourceStationName: string | null;
  targetStationName: string | null;
  startWorld: { x: number; y: number };
  endWorld: { x: number; y: number };
  canonStartWorld: { x: number; y: number };
  canonEndWorld: { x: number; y: number };
  items: FactoryFlowArcItem[];
  totalRatePerMin: number;
  primaryUnit: string;
  curveSlotOffset: number;
}

interface RenderedFlowArcHit {
  arc: FactoryFlowArc;
  sx1: number;
  sy1: number;
  cpx: number;
  cpy: number;
  sx2: number;
  sy2: number;
  pillX: number;
  pillY: number;
  pillW: number;
  pillH: number;
}

interface MissingSwitchBranchDetail {
  branch_index: number;
  track_actor_id: string;
  connection_id: string;
  is_forced_default?: boolean;
  is_blocked?: boolean;
  polyline_m?: Array<{ x: number; y: number }>;
  sample_station_names?: string[];
}

interface MissingSwitchControlDetail {
  switch_id: string;
  connection_id: string;
  parent_track_id: string;
  pos_m: { x: number; y: number; z: number };
  region_label?: string | null;
  severity?: 'critical' | 'warning' | 'info' | (string & {});
  nearby_signal_ids?: string[];
  branches?: MissingSwitchBranchDetail[];
  cutoff_station_ids?: string[];
  cutoff_station_names?: string[];
  trapped_train_ids?: string[];
  trapped_train_names?: string[];
  actively_targeting_train_names?: string[];
  starved_factory_ids?: string[];
  starved_factory_names?: string[];
  summary?: string;
}

type WorldMapWithMissingSwitches = Omit<WorldMapResponse, 'missing_switch_controls'> & {
  missing_switch_controls?: MissingSwitchControlDetail[];
};

function normalizeSwitchSeverity(
  severity: string | null | undefined,
): 'critical' | 'warning' | 'info' {
  if (severity === 'warning' || severity === 'info') return severity;
  return 'critical';
}

type HoveredEntity =
  | { kind: 'factory'; data: MapFactoryFootprint }
  | { kind: 'flow_arc'; data: FactoryFlowArc }
  | { kind: 'missing_switch'; data: MissingSwitchControlDetail }
  | { kind: 'train'; data: MapActiveTrain }
  | { kind: 'station'; data: MapTrainStation }
  | { kind: 'signal'; data: MapRailSignal }
  | { kind: 'power'; data: MapPowerCircuitSummary }
  | { kind: 'resource'; data: MapResourceNode };

function formatBottleneckDemand(
  value: number | null | undefined,
  unit: string | null | undefined,
): string | null {
  if (value === null || value === undefined || Number.isNaN(value) || value <= 0) {
    return null;
  }
  const formatted = formatNumber(value, 1);
  return unit === 'm3/min' ? `${formatted} m3/m` : `${formatted}/m`;
}

function clampTooltipPosition(
  clientX: number,
  clientY: number,
  tooltipWidth: number,
  tooltipHeight: number,
  viewportWidth: number,
  viewportHeight: number,
): { left: number; top: number } {
  const margin = 12;
  const offset = 16;
  const maxLeft = Math.max(margin, viewportWidth - tooltipWidth - margin);
  const maxTop = Math.max(margin, viewportHeight - tooltipHeight - margin);

  let left = clientX + offset;
  if (left + tooltipWidth + margin > viewportWidth) {
    left = clientX - tooltipWidth - offset;
  }
  left = Math.max(margin, Math.min(left, maxLeft));

  let top = clientY + offset;
  if (top + tooltipHeight + margin > viewportHeight) {
    top = clientY - tooltipHeight - offset;
  }
  top = Math.max(margin, Math.min(top, maxTop));

  return { left, top };
}

function TooltipItemIcon({
  itemClass,
  itemName,
  color,
  isCached,
}: {
  itemClass: string;
  itemName: string;
  color?: string | null;
  isCached: boolean;
}) {
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [itemClass]);

  if (isCached && !failed) {
    return (
      <img
        src={`/api/assets/item-icons/${encodeURIComponent(itemClass)}.png`}
        alt={itemName}
        className="h-3.5 w-3.5 shrink-0 rounded-sm object-contain"
        onError={() => setFailed(true)}
      />
    );
  }

  return (
    <span
      className="h-2 w-2 shrink-0 rounded-full"
      style={{ backgroundColor: color || '#94a3b8' }}
    />
  );
}

const MIN_ZOOM = 0.035;
const MAX_ZOOM = 6.0;

const RESOURCE_COLORS: Record<string, string> = {
  Desc_OreIron_C: '#94a3b8',
  Desc_OreCopper_C: '#ea580c',
  Desc_Stone_C: '#d6d3d1',
  Desc_Coal_C: '#475569',
  Desc_OreGold_C: '#eab308',
  Desc_RawQuartz_C: '#f472b6',
  Desc_Sulfur_C: '#facc15',
  Desc_OreBauxite_C: '#f97316',
  Desc_OreUranium_C: '#4ade80',
  Desc_SAM_C: '#a855f7',
  Desc_LiquidOil_C: '#1e293b',
  Desc_Water_C: '#38bdf8',
  Desc_NitrogenGas_C: '#e2e8f0',
};

function getResourceColor(resourceClass: string | null | undefined): string {
  if (!resourceClass) return '#64748b';
  return RESOURCE_COLORS[resourceClass] ?? '#38bdf8';
}

function getPurityRingColor(purity: MapResourceNode['purity']): string {
  switch (purity) {
    case 'pure':
      return '#10b981';
    case 'normal':
      return '#f59e0b';
    case 'impure':
      return '#f43f5e';
    default:
      return '#64748b';
  }
}

function pointInPolygon(px: number, py: number, poly: Array<{ x: number; y: number }>): boolean {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i].x;
    const yi = poly[i].y;
    const xj = poly[j].x;
    const yj = poly[j].y;
    const intersect = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-9) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function polygonArea(poly: Array<{ x: number; y: number }> | null | undefined): number {
  if (!poly || poly.length < 3) return 0;
  let sum = 0;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    sum += poly[j].x * poly[i].y - poly[i].x * poly[j].y;
  }
  return Math.abs(sum) * 0.5;
}

function chooseGridSpacing(zoom: number): number {
  const targetPx = 90;
  const rawMeters = targetPx / Math.max(zoom, 0.001);
  const steps = [10, 25, 50, 100, 250, 500, 1000, 2000, 5000];
  for (const s of steps) {
    if (s >= rawMeters) return s;
  }
  return 5000;
}

function computeScaleBar(zoom: number): { meters: number; pixels: number; label: string } {
  const targetPx = 110;
  const rawMeters = targetPx / Math.max(zoom, 0.001);
  const steps = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000];
  let best = steps[steps.length - 1];
  for (const s of steps) {
    if (s >= rawMeters * 0.65) {
      best = s;
      break;
    }
  }
  const label = best >= 1000 ? `${best / 1000} km` : `${best} m`;
  return { meters: best, pixels: best * zoom, label };
}

const FACTORY_NOISE_WORDS = new Set([
  'factory',
  'plant',
  'facility',
  'hub',
  'depot',
  'works',
  'site',
  'outpost',
  'complex',
  'legacy',
  'the',
  'and',
  'of',
]);

function deriveItemMonogram(
  itemName: string | null | undefined,
  factoryName: string,
  isPowerPlant: boolean,
  maxLen = 3,
): string {
  if (isPowerPlant && !itemName) {
    return maxLen >= 3 ? 'PWR' : 'PW';
  }
  const hasItemName = Boolean(itemName && itemName.trim().length > 0);
  const raw = (hasItemName ? itemName! : factoryName)
    .replace(/\([^)]*\)/g, ' ')
    .trim();
  let words = raw
    .split(/[\s\-_/&]+/)
    .map((w) => w.replace(/[^a-zA-Z0-9]/g, ''))
    .filter((w) => w.length > 0);

  if (!hasItemName && words.length > 1) {
    const filtered = words.filter((w) => !FACTORY_NOISE_WORDS.has(w.toLowerCase()));
    if (filtered.length > 0) words = filtered;
  }

  if (words.length === 0) return maxLen >= 3 ? 'FAC' : 'FA';
  if (words.length >= maxLen) {
    return words
      .slice(0, maxLen)
      .map((w) => w[0])
      .join('')
      .toUpperCase();
  }
  if (words.length === 2 && maxLen >= 3) {
    return `${words[0].slice(0, 2)}${words[1][0]}`.toUpperCase();
  }
  if (words.length === 2 && maxLen === 2) {
    return `${words[0][0]}${words[1][0]}`.toUpperCase();
  }
  return words[0].slice(0, maxLen).toUpperCase();
}

function drawLightningBolt(
  ctx: CanvasRenderingContext2D,
  cx: number,
  cy: number,
  scale: number,
): void {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.beginPath();
  ctx.moveTo(scale * 0.14, -scale * 0.92);
  ctx.lineTo(-scale * 0.56, scale * 0.08);
  ctx.lineTo(-scale * 0.04, scale * 0.08);
  ctx.lineTo(-scale * 0.2, scale * 0.92);
  ctx.lineTo(scale * 0.56, -scale * 0.12);
  ctx.lineTo(scale * 0.04, -scale * 0.12);
  ctx.closePath();
  ctx.fillStyle = '#facc15';
  ctx.fill();
  ctx.strokeStyle = '#fef08a';
  ctx.lineWidth = 0.8;
  ctx.stroke();
  ctx.restore();
}

function formatCompactRate(ratePerMin: number, unit: string): string {
  const isFluid = unit === 'm3/min';
  let valueStr: string;
  if (ratePerMin >= 1000) {
    valueStr = `${(ratePerMin / 1000).toFixed(1)}k`;
  } else if (ratePerMin >= 10) {
    valueStr = String(Math.round(ratePerMin));
  } else {
    valueStr = ratePerMin.toFixed(1);
  }
  return isFluid ? `${valueStr}m3/m` : `${valueStr}/m`;
}

function evalQuadBezier(
  t: number,
  x0: number,
  y0: number,
  cpx: number,
  cpy: number,
  x1: number,
  y1: number,
): { x: number; y: number } {
  const mt = 1 - t;
  return {
    x: mt * mt * x0 + 2 * mt * t * cpx + t * t * x1,
    y: mt * mt * y0 + 2 * mt * t * cpy + t * t * y1,
  };
}

function subQuadBezier(
  x0: number,
  y0: number,
  cpx: number,
  cpy: number,
  x1: number,
  y1: number,
  tStart: number,
  tEnd: number,
): { sx1: number; sy1: number; cpx: number; cpy: number; sx2: number; sy2: number } {
  const pStart = evalQuadBezier(tStart, x0, y0, cpx, cpy, x1, y1);
  const pEnd = evalQuadBezier(tEnd, x0, y0, cpx, cpy, x1, y1);
  // Derivative of quadratic Bezier at tStart: 2 * ((1 - t) * (P1 - P0) + t * (P2 - P1))
  const d0x = (1 - tStart) * (cpx - x0) + tStart * (x1 - cpx);
  const d0y = (1 - tStart) * (cpy - y0) + tStart * (y1 - cpy);
  const dt = tEnd - tStart;
  return {
    sx1: pStart.x,
    sy1: pStart.y,
    cpx: pStart.x + d0x * dt,
    cpy: pStart.y + d0y * dt,
    sx2: pEnd.x,
    sy2: pEnd.y,
  };
}

function pointToSegmentDist(
  px: number,
  py: number,
  ax: number,
  ay: number,
  bx: number,
  by: number,
): number {
  const abx = bx - ax;
  const aby = by - ay;
  const lenSq = abx * abx + aby * aby;
  if (lenSq < 1e-6) return Math.hypot(px - ax, py - ay);
  const t = Math.max(0, Math.min(1, ((px - ax) * abx + (py - ay) * aby) / lenSq));
  return Math.hypot(px - (ax + abx * t), py - (ay + aby * t));
}

function pointToQuadBezierDist(
  px: number,
  py: number,
  x0: number,
  y0: number,
  cpx: number,
  cpy: number,
  x1: number,
  y1: number,
): number {
  const steps = 16;
  let minDist = Number.POSITIVE_INFINITY;
  let prev = evalQuadBezier(0, x0, y0, cpx, cpy, x1, y1);
  for (let i = 1; i <= steps; i++) {
    const curr = evalQuadBezier(i / steps, x0, y0, cpx, cpy, x1, y1);
    const d = pointToSegmentDist(px, py, prev.x, prev.y, curr.x, curr.y);
    if (d < minDist) minDist = d;
    prev = curr;
  }
  return minDist;
}

function clipText(text: string, maxLen: number): string {
  if (text.length <= maxLen) return text;
  return `${text.slice(0, Math.max(1, maxLen - 2))}..`;
}

function getTransportModeLabel(mode: FactoryFlowArc['transportMode']): string {
  switch (mode) {
    case 'train':
      return 'Train';
    case 'belt':
      return 'Belt';
    case 'pipe':
      return 'Pipe';
    case 'drone':
      return 'Drone';
  }
}

function formatFlowArcPillContent(
  arc: FactoryFlowArc,
  expanded: boolean,
): { modeTag: string; primaryText: string; rateText: string } {
  const primary = arc.items[0];
  const extraCount = Math.max(0, arc.items.length - 1);
  const itemLimit = expanded ? 24 : 15;
  const trainLimit = expanded ? 24 : 16;
  const primaryItem = primary ? clipText(primary.itemName, itemLimit) : 'Cargo';
  const suffix = extraCount > 0 ? ` +${extraCount}` : '';
  const rateText =
    primary && primary.ratePerMin > 0
      ? formatCompactRate(primary.ratePerMin, primary.unit)
      : '';

  switch (arc.transportMode) {
    case 'train': {
      const trainLabel = arc.trainName ? clipText(arc.trainName, trainLimit) : 'Train';
      return {
        modeTag: 'TRN',
        primaryText: `${trainLabel} · ${primaryItem}${suffix}`,
        rateText,
      };
    }
    case 'belt':
      return {
        modeTag: 'BELT',
        primaryText: `${primaryItem}${suffix}`,
        rateText,
      };
    case 'pipe':
      return {
        modeTag: 'PIPE',
        primaryText: `${primaryItem}${suffix}`,
        rateText:
          primary && primary.ratePerMin > 0
            ? formatCompactRate(primary.ratePerMin, 'm3/min')
            : '',
      };
    case 'drone':
      return {
        modeTag: 'DRONE',
        primaryText: `${primaryItem}${suffix}`,
        rateText,
      };
  }
}

const LAYER_ITEMS: Array<{ key: keyof MapLayerVisibility; label: string; accent: string }> = [
  { key: 'terrain', label: 'Terrain Backdrop', accent: 'bg-emerald-500/70' },
  { key: 'railTracks', label: 'Rail Tracks', accent: 'bg-slate-400' },
  { key: 'railSignals', label: 'Signal Directions', accent: 'bg-cyan-400' },
  { key: 'trafficHeatmap', label: 'Traffic Heatmap', accent: 'bg-amber-400' },
  { key: 'trains', label: 'Active Trains', accent: 'bg-sky-400' },
  { key: 'stations', label: 'Stations', accent: 'bg-indigo-400' },
  { key: 'factories', label: 'Factory Footprints', accent: 'bg-emerald-400' },
  { key: 'factoryFlowLines', label: 'Factory Flow Lines', accent: 'bg-cyan-400' },
  { key: 'powerCircuits', label: 'Power Circuits', accent: 'bg-yellow-400' },
  { key: 'resourceNodes', label: 'Resource Nodes', accent: 'bg-purple-400' },
];

export function MapCanvas() {
  const setViewScope = useAppStore((s) => s.setViewScope);
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const planOnly = useAppStore((s) => s.planOnly);
  const setInPlanFactoryCount = useAppStore((s) => s.setInPlanFactoryCount);
  const showRawStationNames = useAppStore((s) => s.showRawStationNames);
  const factoryLabelMode = useAppStore((s) => s.factoryLabelMode);
  const setFactoryLabelMode = useAppStore((s) => s.setFactoryLabelMode);
  const layers = useAppStore((s) => s.layers);
  const toggleLayer = useAppStore((s) => s.toggleLayer);
  const setLayerVisibility = useAppStore((s) => s.setLayerVisibility);
  const terrainOpacity = useAppStore((s) => s.terrainOpacity);
  const setTerrainOpacity = useAppStore((s) => s.setTerrainOpacity);
  const selectedFactoryId = useAppStore((s) => s.selectedFactoryId);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const factoryDrawerWidth = useAppStore((s) => s.factoryDrawerWidth);
  const selectedTrainId = useAppStore((s) => s.selectedTrainId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const selectedStationId = useAppStore((s) => s.selectedStationId);
  const setSelectedStationId = useAppStore((s) => s.setSelectedStationId);
  const mapFocusTarget = useAppStore((s) => s.mapFocusTarget);
  const highlightedRoutePolyline = useAppStore((s) => s.highlightedRoutePolyline);
  const highlightedRouteLabel = useAppStore((s) => s.highlightedRouteLabel);
  const setHighlightedRoute = useAppStore((s) => s.setHighlightedRoute);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const dataVersion = useAppStore((s) => s.dataVersion);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const tooltipRef = useRef<HTMLDivElement | null>(null);
  const cameraRef = useRef<CameraState>({ x: 0, y: 0, zoom: 0.14 });
  const animRef = useRef<CameraAnimation | null>(null);
  const focusPingRef = useRef<{ x: number; y: number; startTime: number } | null>(null);
  const sizeRef = useRef<{ width: number; height: number }>({ width: 1200, height: 760 });
  const terrainImgRef = useRef<{ url: string; img: HTMLImageElement; ready: boolean } | null>(null);
  const initializedBoundsRef = useRef(false);
  const syncedTerrainDefaultRef = useRef(false);

  const activePointersRef = useRef<Map<number, { x: number; y: number }>>(new Map());
  const wasPinchRef = useRef(false);
  const gestureRef = useRef<{
    singleStartX: number;
    singleStartY: number;
    singleCamStartX: number;
    singleCamStartY: number;
    moved: boolean;
    pinchStartDist: number;
    pinchStartZoom: number;
    pinchWorldAnchorX: number;
    pinchWorldAnchorY: number;
  }>({
    singleStartX: 0,
    singleStartY: 0,
    singleCamStartX: 0,
    singleCamStartY: 0,
    moved: false,
    pinchStartDist: 1,
    pinchStartZoom: 0.14,
    pinchWorldAnchorX: 0,
    pinchWorldAnchorY: 0,
  });
  const lastTapRef = useRef<{ time: number; x: number; y: number } | null>(null);
  const itemIconCacheRef = useRef<Map<string, { img: HTMLImageElement; ready: boolean }>>(
    new Map(),
  );
  const renderedFlowArcsRef = useRef<RenderedFlowArcHit[]>([]);

  const [worldMap, setWorldMap] = useState<WorldMapResponse | null>(null);
  const [macroGraph, setMacroGraph] = useState<MacroGraphResponse | null>(null);
  const [selectedEffBand, setSelectedEffBand] = useState<EfficiencyBandKey | null>(null);
  const [cachedIconClasses, setCachedIconClasses] = useState<Set<string>>(() => new Set());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [layerPanelOpen, setLayerPanelOpen] = useState<boolean>(false);
  const [hovered, setHovered] = useState<{
    entity: HoveredEntity;
    clientX: number;
    clientY: number;
  } | null>(null);

  useLayoutEffect(() => {
    const el = tooltipRef.current;
    if (!hovered || !el) return;
    const { width: viewW, height: viewH } = sizeRef.current;
    const clampedDrawerW = Math.min(
      factoryDrawerWidth,
      Math.max(280, typeof window !== 'undefined' ? window.innerWidth - 80 : factoryDrawerWidth),
    );
    const drawerInset = selectedFactoryId && viewW > 520 ? clampedDrawerW + 6 : 0;
    const effectiveViewW = Math.max(280, viewW - drawerInset);
    const w = el.offsetWidth || 284;
    const h = el.offsetHeight || 200;
    const pos = clampTooltipPosition(
      hovered.clientX,
      hovered.clientY,
      w,
      h,
      effectiveViewW,
      viewH,
    );
    el.style.left = `${pos.left}px`;
    el.style.top = `${pos.top}px`;
  }, [hovered, selectedFactoryId, factoryDrawerWidth]);
  const [cursorWorld, setCursorWorld] = useState<{ x: number; y: number } | null>(null);
  const [hudZoom, setHudZoom] = useState(0.14);
  const [selectedTrainStationIds, setSelectedTrainStationIds] = useState<Set<string>>(
    () => new Set(),
  );

  // Fetch world map data
  const fetchWorldMap = useCallback(
    (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      api
        .getWorldMap({ hide_legacy: hideLegacy, plan_only: planOnly }, signal)
        .then((res) => {
          setWorldMap(res);
          if (res.factories && res.factories.length > 0) {
            cacheFactoryDisplayNames(res.factories);
          }
          setInPlanFactoryCount(res.in_plan_factory_count ?? 0);
          if (
            !syncedTerrainDefaultRef.current &&
            res.terrain_calibration?.enabled &&
            res.terrain_calibration?.image_url
          ) {
            syncedTerrainDefaultRef.current = true;
            setLayerVisibility('terrain', true);
            setTerrainOpacity(res.terrain_calibration.opacity ?? 0.55);
          }
        })
        .catch((err: unknown) => {
          if (signal?.aborted) return;
          setError(err instanceof Error ? err.message : 'Unable to load world map telemetry.');
        })
        .finally(() => {
          if (!signal?.aborted) setLoading(false);
        });
    },
    [hideLegacy, planOnly, setInPlanFactoryCount, setLayerVisibility, setTerrainOpacity],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    fetchWorldMap(ctrl.signal);
    return () => ctrl.abort();
  }, [fetchWorldMap, dataVersion]);

  // Fetch macro-graph edges for clickable factory supply-chain arcs scoped to active filters
  useEffect(() => {
    const ctrl = new AbortController();
    api
      .getMacroGraph({ hide_legacy: hideLegacy, plan_only: planOnly }, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) {
          setMacroGraph(res);
        }
      })
      .catch(() => {
        if (!ctrl.signal.aborted) {
          setMacroGraph(null);
        }
      });
    return () => ctrl.abort();
  }, [dataVersion, hideLegacy, planOnly]);

  // Clear efficiency band spotlight on Escape
  useEffect(() => {
    if (!selectedEffBand) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSelectedEffBand(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selectedEffBand]);

  // Clear stale flow-arc hover tooltip if selection or layer changes
  useEffect(() => {
    setHovered((prev) => {
      if (!prev || prev.entity.kind !== 'flow_arc') return prev;
      if (!selectedFactoryId || !layers.factoryFlowLines) return null;
      return prev;
    });
  }, [selectedFactoryId, layers.factoryFlowLines]);

  // Auto-collapse Map Layers whenever FactoryDrawer opens so the map stays unobstructed
  useEffect(() => {
    if (selectedFactoryId) {
      setLayerPanelOpen(false);
    }
  }, [selectedFactoryId]);

  // Auto-collapse Map Layers on narrower viewports (< 1280px)
  useEffect(() => {
    const onResize = () => {
      if (window.innerWidth < 1280) {
        setLayerPanelOpen(false);
      }
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  // Fetch cached item icon manifest on mount and dataVersion changes (never request uncached classes)
  useEffect(() => {
    const ctrl = new AbortController();
    api
      .getItemIconsStatus(ctrl.signal)
      .then((res) => {
        if (ctrl.signal.aborted) return;
        setCachedIconClasses(new Set(res.cached_item_classes ?? []));
      })
      .catch(() => {
        // Gracefully fall back to CAD monograms if item icons endpoint is unavailable
      });
    return () => ctrl.abort();
  }, [dataVersion]);

  // Pre-cache HTMLImageElements strictly for cached_item_classes referenced by map factories (ZERO 404s)
  useEffect(() => {
    if (cachedIconClasses.size === 0) return;
    const factories = worldMap?.factories ?? [];
    const needed = new Set<string>();
    for (const fac of factories) {
      const primary = fac.primary_output_item_class ?? fac.primary_outputs?.[0]?.item_class;
      if (primary && cachedIconClasses.has(primary)) {
        needed.add(primary);
      }
      if (
        fac.secondary_output_item_class &&
        cachedIconClasses.has(fac.secondary_output_item_class)
      ) {
        needed.add(fac.secondary_output_item_class);
      }
    }
    for (const itemClass of needed) {
      if (itemIconCacheRef.current.has(itemClass)) continue;
      const img = new Image();
      img.crossOrigin = 'anonymous';
      const entry = { img, ready: false };
      itemIconCacheRef.current.set(itemClass, entry);
      img.onload = () => {
        entry.ready = true;
      };
      img.onerror = () => {
        itemIconCacheRef.current.delete(itemClass);
      };
      img.src = `/api/assets/item-icons/${encodeURIComponent(itemClass)}.png`;
    }
  }, [cachedIconClasses, worldMap?.factories]);

  // Load 2-point calibrated terrain backdrop image if configured
  useEffect(() => {
    const url = worldMap?.terrain_calibration?.image_url;
    if (!url) {
      terrainImgRef.current = null;
      return;
    }
    if (terrainImgRef.current?.url === url) return;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    const entry = { url, img, ready: false };
    terrainImgRef.current = entry;
    img.onload = () => {
      if (terrainImgRef.current === entry) {
        entry.ready = true;
      }
    };
    img.onerror = () => {
      if (terrainImgRef.current === entry) {
        terrainImgRef.current = null;
      }
    };
    img.src = url;
  }, [worldMap?.terrain_calibration?.image_url]);

  // Fetch selected train route polyline and visited stations for semantic zoom expansion
  useEffect(() => {
    if (!selectedTrainId) {
      setSelectedTrainStationIds(new Set());
      return;
    }
    const ctrl = new AbortController();
    api
      .getTrainDetail(selectedTrainId, ctrl.signal)
      .then((detail) => {
        if (detail.route_polyline && detail.route_polyline.length >= 2) {
          setHighlightedRoute(detail.route_polyline, detail.name);
        }
        const ids = new Set<string>();
        for (const stop of detail.stops ?? []) {
          if (stop.station_id) ids.add(stop.station_id);
        }
        if (detail.docked_station_id) ids.add(detail.docked_station_id);
        setSelectedTrainStationIds(ids);
      })
      .catch(() => {
        // Ignore if train detail endpoint is not yet live
      });
    return () => ctrl.abort();
  }, [selectedTrainId, setHighlightedRoute]);

  const animateCameraTo = useCallback((targetX: number, targetY: number, targetZoom: number) => {
    const cam = cameraRef.current;
    animRef.current = {
      startX: cam.x,
      startY: cam.y,
      startZoom: cam.zoom,
      targetX,
      targetY,
      targetZoom: Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, targetZoom)),
      startTime: performance.now(),
      durationMs: 420,
    };
  }, []);

  const fitToWorld = useCallback(
    (animate = true) => {
      const bounds = worldMap?.bounds_m ?? {
        min_x: -3200,
        min_y: -3000,
        max_x: 3800,
        max_y: 3200,
      };
      const { width, height } = sizeRef.current;
      const spanX = Math.max(bounds.max_x - bounds.min_x, 400);
      const spanY = Math.max(bounds.max_y - bounds.min_y, 400);
      const pad = 0.86;
      const zoom = Math.max(
        MIN_ZOOM,
        Math.min(MAX_ZOOM, Math.min((width * pad) / spanX, (height * pad) / spanY)),
      );
      const cx = (bounds.min_x + bounds.max_x) / 2;
      const cy = (bounds.min_y + bounds.max_y) / 2;
      if (animate) {
        animateCameraTo(cx, cy, zoom);
      } else {
        cameraRef.current = { x: cx, y: cy, zoom };
        setHudZoom(zoom);
      }
    },
    [worldMap?.bounds_m, animateCameraTo],
  );

  // Auto-fit once when world map first arrives
  useEffect(() => {
    if (worldMap && !initializedBoundsRef.current) {
      initializedBoundsRef.current = true;
      fitToWorld(false);
    }
  }, [worldMap, fitToWorld]);

  // Respond to cross-view programmatic camera focus
  useEffect(() => {
    if (!mapFocusTarget) return;
    const targetZoom = mapFocusTarget.zoom ?? Math.max(cameraRef.current.zoom, 0.45);
    animateCameraTo(mapFocusTarget.x, mapFocusTarget.y, targetZoom);
    focusPingRef.current = {
      x: mapFocusTarget.x,
      y: mapFocusTarget.y,
      startTime: performance.now(),
    };
  }, [mapFocusTarget, animateCameraTo]);

  // Filtered arrays respecting hideLegacy and planOnly
  const visibleFactories = useMemo(() => {
    const all = worldMap?.factories ?? [];
    return all.filter((f) => {
      if (hideLegacy && f.is_legacy) return false;
      if (planOnly && !f.in_plan) return false;
      return true;
    });
  }, [worldMap?.factories, hideLegacy, planOnly]);

  // Draw largest-area factories first so smaller microfactories render on top
  const renderOrderedFactories = useMemo(() => {
    return [...visibleFactories].sort(
      (a, b) => polygonArea(b.polygon_m) - polygonArea(a.polygon_m),
    );
  }, [visibleFactories]);

  const railTracks = worldMap?.rail_tracks ?? [];
  const railSignals = worldMap?.rail_signals ?? [];
  const missingSwitchControls = useMemo<MissingSwitchControlDetail[]>(
    () => (worldMap as WorldMapWithMissingSwitches | null)?.missing_switch_controls ?? [],
    [worldMap],
  );
  const stations = worldMap?.stations ?? [];
  const trains = worldMap?.trains ?? [];
  const powerCircuits = worldMap?.power_circuits ?? [];
  const resourceNodes = worldMap?.resource_nodes ?? [];

  // Map factory_id -> attached station count (using backend station_count with station parent fallback)
  const stationCountByFactoryId = useMemo(() => {
    const counts = new Map<string, number>();
    for (const st of stations) {
      if (st.parent_factory_id) {
        counts.set(st.parent_factory_id, (counts.get(st.parent_factory_id) ?? 0) + 1);
      }
    }
    for (const fac of visibleFactories) {
      if (typeof fac.station_count === 'number') {
        counts.set(fac.factory_id, fac.station_count);
      } else if (fac.attached_station_ids && fac.attached_station_ids.length > 0) {
        counts.set(fac.factory_id, fac.attached_station_ids.length);
      }
    }
    return counts;
  }, [stations, visibleFactories]);

  const maxTraffic = useMemo(() => {
    let m = 1;
    for (const t of railTracks) {
      if (t.traffic_count > m) m = t.traffic_count;
    }
    return m;
  }, [railTracks]);

  const selectedTrain = useMemo(
    () => trains.find((t) => t.train_id === selectedTrainId) ?? null,
    [trains, selectedTrainId],
  );
  const selectedStation = useMemo(
    () => stations.find((s) => s.station_id === selectedStationId) ?? null,
    [stations, selectedStationId],
  );

  // Factories whose attached stations are visited by the currently selected train
  const selectedTrainFactoryIds = useMemo(() => {
    const ids = new Set<string>();
    if (!selectedTrainId) return ids;
    for (const st of stations) {
      if (!st.parent_factory_id) continue;
      const visited =
        selectedTrainStationIds.has(st.station_id) ||
        (st.visiting_trains ?? []).some((vt) => vt.train_id === selectedTrainId);
      if (visited) {
        ids.add(st.parent_factory_id);
      }
    }
    return ids;
  }, [stations, selectedTrainId, selectedTrainStationIds]);

  // Count visible factories per 7-band efficiency bucket for the interactive legend
  const effBandCounts = useMemo(() => {
    const counts: Record<EfficiencyBandKey, number> = {
      eff_100: 0,
      eff_95_99: 0,
      eff_80_94: 0,
      eff_50_79: 0,
      eff_under_50: 0,
      offline: 0,
      back_pressured: 0,
      legacy: 0,
    };
    for (const fac of visibleFactories) {
      const band = getEfficiencyBandStyle(fac.avg_efficiency, fac.health_status, fac.is_legacy);
      counts[band.key] += 1;
    }
    return counts;
  }, [visibleFactories]);

  // Unified factory/node endpoint lookup (includes legacy and hidden endpoints from macro-graph)
  const factoryEndpointsById = useMemo(() => {
    const visibleIdSet = new Set(visibleFactories.map((f) => f.factory_id));
    const map = new Map<
      string,
      {
        id: string;
        name: string;
        x: number;
        y: number;
        kind: 'factory' | 'station' | 'resource_hub';
        isLegacy: boolean;
        visibleOnMap: boolean;
      }
    >();
    for (const node of macroGraph?.nodes ?? []) {
      map.set(node.id, {
        id: node.id,
        name: node.label || node.id,
        x: node.pos_m.x,
        y: node.pos_m.y,
        kind: node.kind,
        isLegacy: Boolean(node.is_legacy),
        visibleOnMap: visibleIdSet.has(node.id),
      });
    }
    for (const fac of worldMap?.factories ?? []) {
      map.set(fac.factory_id, {
        id: fac.factory_id,
        name: fac.name,
        x: fac.centroid_m.x,
        y: fac.centroid_m.y,
        kind: 'factory',
        isLegacy: Boolean(fac.is_legacy),
        visibleOnMap: visibleIdSet.has(fac.factory_id),
      });
    }
    return map;
  }, [macroGraph?.nodes, worldMap?.factories, visibleFactories]);

  // Grouped curved supply-chain flow arcs connected to the selected factory
  const activeFlowArcs = useMemo<FactoryFlowArc[]>(() => {
    if (!selectedFactoryId || !layers.factoryFlowLines) return [];
    const rawEdges = (macroGraph?.edges ?? []) as EnrichedMacroEdge[];
    if (rawEdges.length === 0) return [];

    type GroupAcc = {
      id: string;
      direction: 'incoming' | 'outgoing';
      sourceFactoryId: string;
      targetFactoryId: string;
      sourceFactoryName: string;
      targetFactoryName: string;
      peerFactoryId: string;
      peerFactoryName: string;
      peerKind: 'factory' | 'station' | 'resource_hub';
      peerVisibleOnMap: boolean;
      transportMode: 'train' | 'belt' | 'pipe' | 'drone';
      trainId: string | null;
      trainName: string | null;
      sourceStationName: string | null;
      targetStationName: string | null;
      startWorld: { x: number; y: number };
      endWorld: { x: number; y: number };
      itemsByClass: Map<string, FactoryFlowArcItem>;
    };

    const grouped = new Map<string, GroupAcc>();
    for (const edge of rawEdges) {
      if (edge.source !== selectedFactoryId && edge.target !== selectedFactoryId) continue;
      if (edge.source === edge.target) continue;
      const srcEp = factoryEndpointsById.get(edge.source);
      const dstEp = factoryEndpointsById.get(edge.target);
      if (!srcEp || !dstEp) continue;

      const direction: 'incoming' | 'outgoing' =
        edge.target === selectedFactoryId ? 'incoming' : 'outgoing';
      const peerEp = direction === 'incoming' ? srcEp : dstEp;
      const trainId = edge.train_id ?? null;
      const trainName = edge.train_name ?? null;
      const trainKey = trainId ?? trainName ?? '';
      const groupKey = `${direction}|${peerEp.id}|${edge.transport_mode}|${trainKey}`;

      let acc = grouped.get(groupKey);
      if (!acc) {
        acc = {
          id: groupKey,
          direction,
          sourceFactoryId: srcEp.id,
          targetFactoryId: dstEp.id,
          sourceFactoryName: srcEp.name,
          targetFactoryName: dstEp.name,
          peerFactoryId: peerEp.id,
          peerFactoryName: peerEp.name,
          peerKind: peerEp.kind,
          peerVisibleOnMap: peerEp.visibleOnMap,
          transportMode: edge.transport_mode,
          trainId,
          trainName,
          sourceStationName: edge.source_station_name ?? null,
          targetStationName: edge.target_station_name ?? null,
          startWorld: { x: srcEp.x, y: srcEp.y },
          endWorld: { x: dstEp.x, y: dstEp.y },
          itemsByClass: new Map(),
        };
        grouped.set(groupKey, acc);
      } else {
        if (!acc.trainId && trainId) acc.trainId = trainId;
        if (!acc.trainName && trainName) acc.trainName = trainName;
        if (!acc.sourceStationName && edge.source_station_name) {
          acc.sourceStationName = edge.source_station_name;
        }
        if (!acc.targetStationName && edge.target_station_name) {
          acc.targetStationName = edge.target_station_name;
        }
      }

      const existing = acc.itemsByClass.get(edge.item_class);
      if (existing) {
        existing.ratePerMin += edge.rate_per_min || 0;
        existing.capacityPerMin = Math.max(existing.capacityPerMin, edge.capacity_per_min || 0);
        existing.utilizationPct = Math.max(existing.utilizationPct, edge.utilization_pct || 0);
      } else {
        acc.itemsByClass.set(edge.item_class, {
          itemClass: edge.item_class,
          itemName: edge.item_name || edge.item_class,
          color: edge.color || '#94a3b8',
          ratePerMin: edge.rate_per_min || 0,
          capacityPerMin: edge.capacity_per_min || 0,
          unit: edge.unit || 'items/min',
          utilizationPct: edge.utilization_pct || 0,
        });
      }
    }

    // Group by unordered endpoint pair so opposing/parallel arcs bow apart cleanly
    const byPair = new Map<string, GroupAcc[]>();
    for (const acc of grouped.values()) {
      const pairKey =
        acc.sourceFactoryId < acc.targetFactoryId
          ? `${acc.sourceFactoryId}<->${acc.targetFactoryId}`
          : `${acc.targetFactoryId}<->${acc.sourceFactoryId}`;
      const list = byPair.get(pairKey);
      if (list) list.push(acc);
      else byPair.set(pairKey, [acc]);
    }

    const result: FactoryFlowArc[] = [];
    for (const pairList of byPair.values()) {
      pairList.sort((a, b) => {
        if (a.direction !== b.direction) return a.direction === 'incoming' ? -1 : 1;
        if (a.transportMode !== b.transportMode) {
          return a.transportMode.localeCompare(b.transportMode);
        }
        return (a.trainName ?? a.id).localeCompare(b.trainName ?? b.id);
      });

      const n = pairList.length;
      for (let i = 0; i < n; i++) {
        const acc = pairList[i];
        const items = Array.from(acc.itemsByClass.values()).sort(
          (a, b) => b.ratePerMin - a.ratePerMin || a.itemName.localeCompare(b.itemName),
        );
        const totalRatePerMin = items.reduce((sum, it) => sum + it.ratePerMin, 0);
        const primaryUnit = items[0]?.unit ?? 'items/min';
        const canonFlip = acc.sourceFactoryId > acc.targetFactoryId;
        const canonStartWorld = canonFlip ? acc.endWorld : acc.startWorld;
        const canonEndWorld = canonFlip ? acc.startWorld : acc.endWorld;

        let curveSlotOffset = 1.0;
        if (n === 2) {
          curveSlotOffset = i === 0 ? -1.0 : 1.0;
        } else if (n >= 3) {
          curveSlotOffset = (i - (n - 1) / 2) * 1.15;
        }

        result.push({
          id: acc.id,
          direction: acc.direction,
          sourceFactoryId: acc.sourceFactoryId,
          targetFactoryId: acc.targetFactoryId,
          sourceFactoryName: acc.sourceFactoryName,
          targetFactoryName: acc.targetFactoryName,
          peerFactoryId: acc.peerFactoryId,
          peerFactoryName: acc.peerFactoryName,
          peerKind: acc.peerKind,
          peerVisibleOnMap: acc.peerVisibleOnMap,
          transportMode: acc.transportMode,
          trainId: acc.trainId,
          trainName: acc.trainName,
          sourceStationName: acc.sourceStationName,
          targetStationName: acc.targetStationName,
          startWorld: acc.startWorld,
          endWorld: acc.endWorld,
          canonStartWorld,
          canonEndWorld,
          items,
          totalRatePerMin,
          primaryUnit,
          curveSlotOffset,
        });
      }
    }

    return result;
  }, [selectedFactoryId, layers.factoryFlowLines, macroGraph?.edges, factoryEndpointsById]);

  const flowPeerDirections = useMemo(() => {
    const map = new Map<string, Set<'incoming' | 'outgoing'>>();
    for (const arc of activeFlowArcs) {
      let dirs = map.get(arc.peerFactoryId);
      if (!dirs) {
        dirs = new Set();
        map.set(arc.peerFactoryId, dirs);
      }
      dirs.add(arc.direction);
    }
    return map;
  }, [activeFlowArcs]);

  const resolveTrainIdForArc = useCallback(
    (arc: FactoryFlowArc): string | null => {
      if (arc.trainId) return arc.trainId;
      if (arc.trainName) {
        const needle = arc.trainName.trim().toLowerCase();
        const match = trains.find((t) => t.name.trim().toLowerCase() === needle);
        if (match) return match.train_id;
      }
      return null;
    },
    [trains],
  );

  // World <-> Screen conversions (Y-flipped north-up: Unreal -Y is North at top of canvas, +Y is South at bottom)
  const screenToWorld = useCallback((sx: number, sy: number) => {
    const cam = cameraRef.current;
    const { width, height } = sizeRef.current;
    return {
      x: (sx - width / 2) / cam.zoom + cam.x,
      y: (sy - height / 2) / cam.zoom + cam.y,
    };
  }, []);

  // Spatial hit-testing prioritized by entity size and interactivity
  const hitTest = useCallback(
    (sx: number, sy: number): HoveredEntity | null => {
      const cam = cameraRef.current;
      const { width, height } = sizeRef.current;
      const toScreen = (wx: number, wy: number) => ({
        x: (wx - cam.x) * cam.zoom + width / 2,
        y: (wy - cam.y) * cam.zoom + height / 2,
      });

      // 0. Active factory supply-chain flow arc midpoint pills (topmost interactive overlay)
      const flowHits = renderedFlowArcsRef.current;
      if (layers.factoryFlowLines && selectedFactoryId && flowHits.length > 0) {
        for (let i = flowHits.length - 1; i >= 0; i--) {
          const fh = flowHits[i];
          if (
            sx >= fh.pillX - 3 &&
            sx <= fh.pillX + fh.pillW + 3 &&
            sy >= fh.pillY - 3 &&
            sy <= fh.pillY + fh.pillH + 3
          ) {
            return { kind: 'flow_arc', data: fh.arc };
          }
        }
      }

      // 0.5. Missing railroad switch controls (always visible critical rail fault beacons)
      for (const sw of missingSwitchControls) {
        const p = toScreen(sw.pos_m.x, sw.pos_m.y);
        if (Math.hypot(p.x - sx, p.y - sy) <= 16) {
          return { kind: 'missing_switch', data: sw };
        }
      }

      // 1. Active trains
      if (layers.trains) {
        for (const train of trains) {
          const p = toScreen(train.pos_m.x, train.pos_m.y);
          if (Math.hypot(p.x - sx, p.y - sy) <= 14) {
            return { kind: 'train', data: train };
          }
        }
      }

      // 2. Stations (visible when stations layer is on or revealed by factory/train/station selection)
      for (const station of stations) {
        const isVisibleStation =
          layers.stations ||
          station.station_id === selectedStationId ||
          (Boolean(selectedFactoryId) && station.parent_factory_id === selectedFactoryId) ||
          (Boolean(selectedTrainId) &&
            (selectedTrainStationIds.has(station.station_id) ||
              (station.visiting_trains ?? []).some((vt) => vt.train_id === selectedTrainId)));
        if (!isVisibleStation) continue;
        const p = toScreen(station.pos_m.x, station.pos_m.y);
        if (Math.hypot(p.x - sx, p.y - sy) <= 13) {
          return { kind: 'station', data: station };
        }
      }

      // 3. Factories (centroid circular icon tokens first by nearest screen distance, then smallest containing polygon)
      if (layers.factories) {
        let bestBadgeFac: MapFactoryFootprint | null = null;
        let bestBadgeDist = Number.POSITIVE_INFINITY;
        for (const fac of visibleFactories) {
          const c = toScreen(fac.centroid_m.x, fac.centroid_m.y);
          const dist = Math.hypot(c.x - sx, c.y - sy);
          if (dist <= 20 && dist < bestBadgeDist) {
            bestBadgeDist = dist;
            bestBadgeFac = fac;
          }
        }
        if (bestBadgeFac) {
          return { kind: 'factory', data: bestBadgeFac };
        }

        const w = screenToWorld(sx, sy);
        let bestPolyFac: MapFactoryFootprint | null = null;
        let bestPolyArea = Number.POSITIVE_INFINITY;
        let bestPolyCentroidDist = Number.POSITIVE_INFINITY;
        for (const fac of visibleFactories) {
          if (
            fac.polygon_m &&
            fac.polygon_m.length >= 3 &&
            pointInPolygon(w.x, w.y, fac.polygon_m)
          ) {
            const area = polygonArea(fac.polygon_m);
            const c = toScreen(fac.centroid_m.x, fac.centroid_m.y);
            const cDist = Math.hypot(c.x - sx, c.y - sy);
            if (
              area < bestPolyArea - 1e-6 ||
              (Math.abs(area - bestPolyArea) <= 1e-6 && cDist < bestPolyCentroidDist)
            ) {
              bestPolyArea = area;
              bestPolyCentroidDist = cDist;
              bestPolyFac = fac;
            }
          }
        }
        if (bestPolyFac) {
          return { kind: 'factory', data: bestPolyFac };
        }
      }

      // 3.5. Active factory supply-chain flow curves (open curve proximity outside factory tokens)
      if (layers.factoryFlowLines && selectedFactoryId && flowHits.length > 0) {
        let bestArc: FactoryFlowArc | null = null;
        let bestArcDist = 9.5;
        for (let i = flowHits.length - 1; i >= 0; i--) {
          const fh = flowHits[i];
          const d = pointToQuadBezierDist(
            sx,
            sy,
            fh.sx1,
            fh.sy1,
            fh.cpx,
            fh.cpy,
            fh.sx2,
            fh.sy2,
          );
          if (d <= bestArcDist) {
            bestArcDist = d;
            bestArc = fh.arc;
          }
        }
        if (bestArc) {
          return { kind: 'flow_arc', data: bestArc };
        }
      }

      // 4. Rail signals
      if (layers.railSignals) {
        for (const sig of railSignals) {
          const p = toScreen(sig.pos_m.x, sig.pos_m.y);
          if (Math.hypot(p.x - sx, p.y - sy) <= 9) {
            return { kind: 'signal', data: sig };
          }
        }
      }

      // 5. Power circuits
      if (layers.powerCircuits) {
        for (const pc of powerCircuits) {
          const p = toScreen(pc.centroid_m.x, pc.centroid_m.y);
          if (Math.hypot(p.x - sx, p.y - sy) <= 16) {
            return { kind: 'power', data: pc };
          }
        }
      }

      // 6. Resource nodes
      if (layers.resourceNodes) {
        for (const node of resourceNodes) {
          const p = toScreen(node.pos_m.x, node.pos_m.y);
          if (Math.hypot(p.x - sx, p.y - sy) <= 9) {
            return { kind: 'resource', data: node };
          }
        }
      }

      return null;
    },
    [
      layers,
      missingSwitchControls,
      trains,
      stations,
      visibleFactories,
      railSignals,
      powerCircuits,
      resourceNodes,
      selectedFactoryId,
      selectedTrainId,
      selectedStationId,
      selectedTrainStationIds,
      screenToWorld,
    ],
  );

  // ResizeObserver tracks container dimensions cleanly across sidebar collapse/expand transitions
  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;

    const updateSize = () => {
      const rect = container.getBoundingClientRect();
      const cssW = Math.max(rect.width, 1);
      const cssH = Math.max(rect.height, 1);
      sizeRef.current = { width: cssW, height: cssH };
      if (canvas.width === 0 || canvas.height === 0) {
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        canvas.width = Math.max(1, Math.round(cssW * dpr));
        canvas.height = Math.max(1, Math.round(cssH * dpr));
      }
    };

    updateSize();
    const ro = new ResizeObserver(updateSize);
    ro.observe(container);
    return () => ro.disconnect();
  }, []);

  // Main 60 FPS Canvas render loop
  useEffect(() => {
    let rafId = 0;

    const renderFrame = (now: number) => {
      const canvas = canvasRef.current;
      if (!canvas) {
        rafId = requestAnimationFrame(renderFrame);
        return;
      }
      const ctx = canvas.getContext('2d');
      if (!ctx) return;

      // Sync backing buffer right before painting so CSS width transitions never stretch or flicker
      const container = containerRef.current;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (container) {
        const rect = container.getBoundingClientRect();
        const cssW = Math.max(rect.width, 1);
        const cssH = Math.max(rect.height, 1);
        sizeRef.current = { width: cssW, height: cssH };
        const targetW = Math.max(1, Math.round(cssW * dpr));
        const targetH = Math.max(1, Math.round(cssH * dpr));
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW;
          canvas.height = targetH;
        }
      }

      // Advance camera animation if active
      const anim = animRef.current;
      if (anim) {
        const elapsed = now - anim.startTime;
        const t = Math.min(1, elapsed / anim.durationMs);
        const ease = 1 - Math.pow(1 - t, 3);
        cameraRef.current = {
          x: anim.startX + (anim.targetX - anim.startX) * ease,
          y: anim.startY + (anim.targetY - anim.startY) * ease,
          zoom: anim.startZoom + (anim.targetZoom - anim.startZoom) * ease,
        };
        if (t >= 1) {
          animRef.current = null;
          setHudZoom(cameraRef.current.zoom);
        }
      }

      const { width, height } = sizeRef.current;
      const scaleX = canvas.width / Math.max(width, 1);
      const scaleY = canvas.height / Math.max(height, 1);
      const cam = cameraRef.current;

      ctx.save();
      ctx.setTransform(scaleX, 0, 0, scaleY, 0, 0);

      // Deep dark CAD background
      ctx.fillStyle = '#070b11';
      ctx.fillRect(0, 0, width, height);

      const wxToSx = (wx: number) => (wx - cam.x) * cam.zoom + width / 2;
      const wyToSy = (wy: number) => (wy - cam.y) * cam.zoom + height / 2;

      // 1. Terrain backdrop (2-point calibrated custom PNG or built-in MASSAGE-2(A-B)b biome map)
      const cal = worldMap?.terrain_calibration;
      const tEntry = terrainImgRef.current;
      if (layers.terrain && terrainOpacity > 0.005) {
        if (cal && tEntry && tEntry.ready) {
          const p1i = cal.p1_img ?? { x: 0, y: 0 };
          const p2i = cal.p2_img ?? { x: 1, y: 1 };
          const p1w = cal.p1_world_m ?? { x: -3246, y: -3750 };
          const p2w = cal.p2_world_m ?? { x: 4253, y: 3750 };
          const diX = p2i.x - p1i.x;
          const diY = p2i.y - p1i.y;
          if (Math.abs(diX) > 1e-6 && Math.abs(diY) > 1e-6) {
            const scaleX = (p2w.x - p1w.x) / diX;
            const scaleY = (p2w.y - p1w.y) / diY;
            const worldLeft = p1w.x - p1i.x * scaleX;
            const worldTop = p1w.y - p1i.y * scaleY;
            const sx1 = wxToSx(worldLeft);
            const sy1 = wyToSy(worldTop);
            const sw = scaleX * cam.zoom;
            const sh = scaleY * cam.zoom;
            ctx.save();
            ctx.globalAlpha = terrainOpacity;
            ctx.drawImage(tEntry.img, sx1, sy1, sw, sh);
            ctx.restore();
          }
        } else {
          drawBuiltInTerrainBackdrop(ctx, {
            width,
            height,
            camX: cam.x,
            camY: cam.y,
            zoom: cam.zoom,
            opacity: terrainOpacity,
          });
        }
      }

      // 2. Adaptive CAD world coordinate grid
      const gridStep = chooseGridSpacing(cam.zoom);
      const minWorldX = cam.x - width / (2 * cam.zoom);
      const maxWorldX = cam.x + width / (2 * cam.zoom);
      const minWorldY = cam.y - height / (2 * cam.zoom);
      const maxWorldY = cam.y + height / (2 * cam.zoom);

      const startX = Math.floor(minWorldX / gridStep) * gridStep;
      const startY = Math.floor(minWorldY / gridStep) * gridStep;

      ctx.lineWidth = 1;
      ctx.strokeStyle = 'rgba(148, 163, 184, 0.065)';
      ctx.beginPath();
      for (let gx = startX; gx <= maxWorldX; gx += gridStep) {
        const sx = Math.round(wxToSx(gx)) + 0.5;
        ctx.moveTo(sx, 0);
        ctx.lineTo(sx, height);
      }
      for (let gy = startY; gy <= maxWorldY; gy += gridStep) {
        const sy = Math.round(wyToSy(gy)) + 0.5;
        ctx.moveTo(0, sy);
        ctx.lineTo(width, sy);
      }
      ctx.stroke();

      // Origin axes (0, 0) subtle cyan crosshair
      const originSx = wxToSx(0);
      const originSy = wyToSy(0);
      ctx.strokeStyle = 'rgba(56, 189, 248, 0.14)';
      ctx.beginPath();
      if (originSx >= 0 && originSx <= width) {
        ctx.moveTo(originSx, 0);
        ctx.lineTo(originSx, height);
      }
      if (originSy >= 0 && originSy <= height) {
        ctx.moveTo(0, originSy);
        ctx.lineTo(width, originSy);
      }
      ctx.stroke();

      // 3. Power circuits layer
      if (layers.powerCircuits) {
        for (const pc of powerCircuits) {
          const sx = wxToSx(pc.centroid_m.x);
          const sy = wyToSy(pc.centroid_m.y);
          const util = pc.capacity_mw > 0 ? Math.min(1, pc.consumption_mw / pc.capacity_mw) : 0;
          const ringColor = pc.deficit_inferred ? '#f43f5e' : '#eab308';
          const pulse = pc.deficit_inferred ? 0.5 + 0.5 * Math.sin(now / 260) : 0.3;

          ctx.save();
          ctx.beginPath();
          ctx.setLineDash([5, 5]);
          ctx.arc(sx, sy, 26, 0, Math.PI * 2);
          ctx.strokeStyle = pc.deficit_inferred
            ? `rgba(244, 63, 94, ${0.4 + pulse * 0.45})`
            : 'rgba(234, 179, 8, 0.35)';
          ctx.lineWidth = 1.5;
          ctx.stroke();
          ctx.setLineDash([]);

          // Utilization arc
          ctx.beginPath();
          ctx.arc(sx, sy, 15, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * util);
          ctx.strokeStyle = ringColor;
          ctx.lineWidth = 3;
          ctx.stroke();

          ctx.beginPath();
          ctx.arc(sx, sy, 11, 0, Math.PI * 2);
          ctx.fillStyle = '#0e141f';
          ctx.fill();
          ctx.strokeStyle = ringColor;
          ctx.lineWidth = 1.25;
          ctx.stroke();

          ctx.fillStyle = '#fef08a';
          ctx.font = '600 9px JetBrains Mono, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(`P${pc.circuit_id}`, sx, sy);

          if (cam.zoom >= 0.14) {
            ctx.fillStyle = '#cbd5e1';
            ctx.font = '500 10px JetBrains Mono, monospace';
            ctx.fillText(
              `${Math.round(pc.consumption_mw)}/${Math.round(pc.capacity_mw)} MW`,
              sx,
              sy + 24,
            );
          }
          ctx.restore();
        }
      }

      // 4. Resource nodes layer
      if (layers.resourceNodes) {
        for (const node of resourceNodes) {
          const sx = wxToSx(node.pos_m.x);
          const sy = wyToSy(node.pos_m.y);
          if (sx < -20 || sx > width + 20 || sy < -20 || sy > height + 20) continue;

          const fill = getResourceColor(node.resource_class);
          const ring = getPurityRingColor(node.purity);
          const r = cam.zoom >= 0.35 ? 6 : 4.5;

          ctx.save();
          ctx.translate(sx, sy);
          ctx.rotate(Math.PI / 4);
          ctx.fillStyle = node.is_tapped ? fill : 'rgba(15, 23, 42, 0.85)';
          ctx.strokeStyle = ring;
          ctx.lineWidth = 1.6;
          ctx.fillRect(-r, -r, r * 2, r * 2);
          ctx.strokeRect(-r, -r, r * 2, r * 2);
          ctx.restore();

          if (cam.zoom >= 0.45) {
            ctx.fillStyle = '#cbd5e1';
            ctx.font = '500 10px JetBrains Mono, monospace';
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(node.resource_name, sx + r + 5, sy);
          }
        }
      }

      // 5. Factory footprints & 7-band efficiency tokens layer (largest first so smaller factories draw on top)
      if (layers.factories) {
        const flowSpotlightActive =
          Boolean(selectedFactoryId) && layers.factoryFlowLines && activeFlowArcs.length > 0;

        for (const fac of renderOrderedFactories) {
          const effStyle = getEfficiencyBandStyle(
            fac.avg_efficiency,
            fac.health_status,
            fac.is_legacy,
          );
          const isSelected = fac.factory_id === selectedFactoryId;
          const isHovered =
            hovered?.entity.kind === 'factory' &&
            hovered.entity.data.factory_id === fac.factory_id;
          const peerDirs = flowPeerDirections.get(fac.factory_id);
          const isFlowPeer = Boolean(peerDirs && peerDirs.size > 0);

          let factoryAlpha = 1;
          if (selectedEffBand !== null) {
            factoryAlpha = effStyle.key === selectedEffBand ? 1 : isHovered ? 0.55 : 0.22;
          } else if (flowSpotlightActive) {
            factoryAlpha = isSelected || isFlowPeer || isHovered ? 1 : 0.38;
          }

          ctx.save();
          ctx.globalAlpha = factoryAlpha;

          if (fac.polygon_m && fac.polygon_m.length >= 3) {
            ctx.beginPath();
            fac.polygon_m.forEach((pt, idx) => {
              const px = wxToSx(pt.x);
              const py = wyToSy(pt.y);
              if (idx === 0) ctx.moveTo(px, py);
              else ctx.lineTo(px, py);
            });
            ctx.closePath();

            ctx.fillStyle =
              isSelected || isHovered ? effStyle.hoverFillHex : effStyle.fillHex;
            ctx.fill();

            if (effStyle.dashed) {
              ctx.setLineDash([5, 4]);
            }
            ctx.strokeStyle = isSelected ? '#f8fafc' : effStyle.hex;
            ctx.lineWidth = isSelected ? 2.4 : isHovered ? 2 : 1.4;
            ctx.stroke();
            ctx.setLineDash([]);
          }

          // Centroid circular dark-CAD Item Icon Token (31px default, 33px hovered, 34px selected)
          const cx = wxToSx(fac.centroid_m.x);
          const cy = wyToSy(fac.centroid_m.y);
          const tokenR = isSelected ? 17 : isHovered ? 16.5 : 15.5;
          const innerR = tokenR - 2.2;

          const primaryClass =
            fac.primary_output_item_class ?? fac.primary_outputs?.[0]?.item_class ?? null;
          const primaryName =
            fac.primary_output_item_name ?? fac.primary_outputs?.[0]?.display_name ?? null;
          const primaryColor =
            fac.primary_output_color ?? fac.primary_outputs?.[0]?.color ?? null;
          const secondaryClass = fac.secondary_output_item_class ?? null;
          const secondaryName = fac.secondary_output_item_name ?? null;
          const secondaryColor = fac.secondary_output_color ?? null;
          const isPowerPlant = Boolean(fac.is_power_plant);

          if (isSelected) {
            const pulseR = tokenR + 4 + 2.5 * Math.sin(now / 280);
            ctx.beginPath();
            ctx.arc(cx, cy, pulseR, 0, Math.PI * 2);
            ctx.strokeStyle = 'rgba(248, 250, 252, 0.5)';
            ctx.lineWidth = 1.6;
            ctx.stroke();
          } else if (flowSpotlightActive && isFlowPeer && peerDirs) {
            const hasIn = peerDirs.has('incoming');
            const hasOut = peerDirs.has('outgoing');
            ctx.beginPath();
            ctx.arc(cx, cy, tokenR + 4.5, 0, Math.PI * 2);
            ctx.strokeStyle =
              hasIn && hasOut
                ? 'rgba(56, 189, 248, 0.72)'
                : hasIn
                  ? 'rgba(56, 189, 248, 0.72)'
                  : 'rgba(16, 185, 129, 0.72)';
            ctx.lineWidth = 1.8;
            ctx.stroke();
          }

          // Deep dark circular backing (#0a1019) + subtle glow on hover/select
          ctx.save();
          if (isSelected || isHovered) {
            ctx.shadowColor = effStyle.hex;
            ctx.shadowBlur = isSelected ? 14 : 10;
          }
          ctx.beginPath();
          ctx.arc(cx, cy, tokenR, 0, Math.PI * 2);
          ctx.fillStyle = '#0a1019';
          ctx.fill();
          ctx.restore();

          // Clipped inner icon sprite or CAD monogram / lightning-bolt fallback
          const primaryImgEntry = primaryClass ? itemIconCacheRef.current.get(primaryClass) : null;
          ctx.save();
          ctx.beginPath();
          ctx.arc(cx, cy, innerR, 0, Math.PI * 2);
          ctx.clip();

          if (primaryImgEntry && primaryImgEntry.ready) {
            const iconDrawSize = innerR * 1.92;
            ctx.drawImage(
              primaryImgEntry.img,
              cx - iconDrawSize / 2,
              cy - iconDrawSize / 2,
              iconDrawSize,
              iconDrawSize,
            );
          } else if (isPowerPlant) {
            ctx.fillStyle = 'rgba(250, 204, 21, 0.14)';
            ctx.fillRect(cx - innerR, cy - innerR, innerR * 2, innerR * 2);
            drawLightningBolt(ctx, cx, cy, innerR * 0.68);
          } else {
            if (primaryColor) {
              ctx.save();
              ctx.globalAlpha = factoryAlpha * 0.2;
              ctx.fillStyle = primaryColor;
              ctx.fillRect(cx - innerR, cy - innerR, innerR * 2, innerR * 2);
              ctx.restore();

              ctx.beginPath();
              ctx.arc(cx, cy, innerR - 1, 0, Math.PI * 2);
              ctx.strokeStyle = primaryColor;
              ctx.globalAlpha = factoryAlpha * 0.55;
              ctx.lineWidth = 1;
              ctx.stroke();
              ctx.globalAlpha = factoryAlpha;
            }
            const mono = deriveItemMonogram(primaryName, fac.name, isPowerPlant, 3);
            ctx.fillStyle = '#f8fafc';
            ctx.font = '700 9.5px JetBrains Mono, monospace';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(mono, cx, cy + 0.5);
          }
          ctx.restore();

          // Crisp 2.5px 7-band efficiency ring (dashed for Backed Up / Legacy)
          ctx.save();
          if (effStyle.dashed) {
            ctx.setLineDash([5, 3]);
          }
          ctx.beginPath();
          ctx.arc(cx, cy, tokenR - 1.25, 0, Math.PI * 2);
          ctx.strokeStyle = effStyle.hex;
          ctx.lineWidth = 2.5;
          ctx.stroke();
          ctx.restore();

          if (isSelected) {
            ctx.beginPath();
            ctx.arc(cx, cy, tokenR + 1, 0, Math.PI * 2);
            ctx.strokeStyle = 'rgba(248, 250, 252, 0.85)';
            ctx.lineWidth = 1.2;
            ctx.stroke();
          }

          // Top-right 6px cyan dot for factories in the active plan
          if (fac.in_plan) {
            const dotX = cx + tokenR * 0.72;
            const dotY = cy - tokenR * 0.72;
            ctx.beginPath();
            ctx.arc(dotX, dotY, 3, 0, Math.PI * 2);
            ctx.fillStyle = '#22d3ee';
            ctx.fill();
            ctx.strokeStyle = '#0a1019';
            ctx.lineWidth = 1.3;
            ctx.stroke();
          }

          // Top-left alert pip on factory token
          if (fac.alert_count > 0) {
            const ax = cx - tokenR * 0.74;
            const ay = cy - tokenR * 0.74;
            ctx.beginPath();
            ctx.arc(ax, ay, 5.5, 0, Math.PI * 2);
            ctx.fillStyle = '#f43f5e';
            ctx.fill();
            ctx.strokeStyle = '#0a1019';
            ctx.lineWidth = 1.2;
            ctx.stroke();
            ctx.fillStyle = '#ffffff';
            ctx.font = '700 8px JetBrains Mono, monospace';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(String(fac.alert_count), ax, ay + 0.5);
          }

          // Bottom-right 16px mini circular badge for secondary output (e.g. Rubber & Plastic)
          if (secondaryClass) {
            const secR = 8;
            const secX = cx + tokenR * 0.72;
            const secY = cy + tokenR * 0.72;
            const secImgEntry = itemIconCacheRef.current.get(secondaryClass);

            ctx.beginPath();
            ctx.arc(secX, secY, secR, 0, Math.PI * 2);
            ctx.fillStyle = '#0a1019';
            ctx.fill();

            ctx.save();
            ctx.beginPath();
            ctx.arc(secX, secY, secR - 1.3, 0, Math.PI * 2);
            ctx.clip();
            if (secImgEntry && secImgEntry.ready) {
              const secDraw = (secR - 1.3) * 1.9;
              ctx.drawImage(secImgEntry.img, secX - secDraw / 2, secY - secDraw / 2, secDraw, secDraw);
            } else {
              if (secondaryColor) {
                ctx.save();
                ctx.globalAlpha = 0.25;
                ctx.fillStyle = secondaryColor;
                ctx.fillRect(secX - secR, secY - secR, secR * 2, secR * 2);
                ctx.restore();
              }
              const secMono = deriveItemMonogram(secondaryName, secondaryClass, false, 2);
              ctx.fillStyle = '#f8fafc';
              ctx.font = '700 7px JetBrains Mono, monospace';
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(secMono, secX, secY + 0.5);
            }
            ctx.restore();

            ctx.beginPath();
            ctx.arc(secX, secY, secR - 0.75, 0, Math.PI * 2);
            ctx.strokeStyle = secondaryColor || '#94a3b8';
            ctx.lineWidth = 1.5;
            ctx.stroke();
          }

          // Progressive compact label pill and station-gated station count pill
          const stnCount = stationCountByFactoryId.get(fac.factory_id) ?? 0;
          const factoryHasSelectedTrain = selectedTrainFactoryIds.has(fac.factory_id);
          const showFactoryStationPill =
            stnCount > 0 && (layers.stations || isSelected || factoryHasSelectedTrain);
          const showLabelPill = flowSpotlightActive
            ? isSelected ||
              isHovered ||
              (isFlowPeer && (factoryLabelMode === 'icons_names' || cam.zoom >= 0.36))
            : factoryLabelMode === 'icons_names' || cam.zoom >= 0.36 || isSelected || isHovered;

          if (showLabelPill) {
            const firstOut =
              (primaryClass
                ? fac.primary_outputs?.find((o) => o.item_class === primaryClass)
                : undefined) ?? fac.primary_outputs?.[0];
            const metricText =
              firstOut && firstOut.rate_per_min > 0
                ? formatCompactRate(firstOut.rate_per_min, firstOut.unit)
                : `${Math.round(fac.avg_efficiency)}%`;
            const title = fac.name;
            const clippedTitle =
              title.length > 20 && !isSelected && !isHovered ? `${title.slice(0, 18)}..` : title;
            const stnText = showFactoryStationPill ? `${stnCount} stn` : '';

            ctx.font = '600 10px Inter, system-ui, sans-serif';
            const titleW = ctx.measureText(clippedTitle).width;

            ctx.font = '600 9px JetBrains Mono, monospace';
            const stnW = stnText ? ctx.measureText(stnText).width + 8 : 0;

            ctx.font = '600 9.5px JetBrains Mono, monospace';
            const metricW = ctx.measureText(metricText).width;

            const gapCount = stnText ? 2 : 1;
            const boxW = Math.min(titleW + stnW + metricW + 12 + gapCount * 5, 270);
            const boxH = 18;
            const bx = cx - boxW / 2;
            const by = cy + tokenR + 5;

            ctx.fillStyle = 'rgba(10, 16, 25, 0.92)';
            ctx.strokeStyle = isSelected
              ? '#f59e0b'
              : fac.in_plan
                ? 'rgba(34, 211, 238, 0.5)'
                : 'rgba(51, 65, 85, 0.85)';
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.roundRect(bx, by, boxW, boxH, 4);
            ctx.fill();
            ctx.stroke();

            ctx.fillStyle = '#e2e8f0';
            ctx.font = '600 10px Inter, system-ui, sans-serif';
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(clippedTitle, bx + 6, by + boxH / 2);

            if (stnText) {
              const badgeW = stnW;
              const badgeH = 13;
              const badgeX = bx + boxW - metricW - 11 - badgeW;
              const badgeY = by + (boxH - badgeH) / 2;
              ctx.fillStyle = 'rgba(56, 189, 248, 0.16)';
              ctx.strokeStyle = 'rgba(56, 189, 248, 0.45)';
              ctx.lineWidth = 0.8;
              ctx.beginPath();
              ctx.roundRect(badgeX, badgeY, badgeW, badgeH, 3);
              ctx.fill();
              ctx.stroke();

              ctx.fillStyle = '#7dd3fc';
              ctx.font = '600 8.5px JetBrains Mono, monospace';
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(stnText, badgeX + badgeW / 2, by + boxH / 2);
            }

            ctx.fillStyle = effStyle.hex;
            ctx.font = '600 9.5px JetBrains Mono, monospace';
            ctx.textAlign = 'right';
            ctx.textBaseline = 'middle';
            ctx.fillText(metricText, bx + boxW - 6, by + boxH / 2);
          } else if (showFactoryStationPill && !flowSpotlightActive) {
            // Compact station count micro-pill only when stations layer is active (or selected)
            const stnText = `${stnCount} stn`;
            ctx.font = '600 8.5px JetBrains Mono, monospace';
            const pillW = ctx.measureText(stnText).width + 10;
            const pillH = 14;
            const px = cx - pillW / 2;
            const py = cy + tokenR + 4;

            ctx.fillStyle = 'rgba(10, 16, 25, 0.9)';
            ctx.strokeStyle = 'rgba(56, 189, 248, 0.45)';
            ctx.lineWidth = 0.9;
            ctx.beginPath();
            ctx.roundRect(px, py, pillW, pillH, 3);
            ctx.fill();
            ctx.stroke();

            ctx.fillStyle = '#7dd3fc';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(stnText, cx, py + pillH / 2);
          }
          ctx.restore();
        }
      }

      // 6. Rail tracks & Traffic Corridor Heatmap
      if (layers.railTracks || layers.trafficHeatmap) {
        for (const track of railTracks) {
          if (!track.points || track.points.length < 2) continue;
          ctx.beginPath();
          track.points.forEach((pt, idx) => {
            const px = wxToSx(pt.x);
            const py = wyToSy(pt.y);
            if (idx === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
          });

          if (layers.trafficHeatmap && track.traffic_count > 0) {
            const ratio = Math.min(1, track.traffic_count / maxTraffic);
            const heatColor =
              ratio > 0.7
                ? `rgba(244, 63, 94, ${0.35 + ratio * 0.45})`
                : ratio > 0.35
                  ? `rgba(245, 158, 11, ${0.3 + ratio * 0.45})`
                  : `rgba(56, 189, 248, ${0.28 + ratio * 0.4})`;
            ctx.save();
            ctx.strokeStyle = heatColor;
            ctx.lineWidth = Math.max(4, 3 + ratio * 9);
            ctx.lineCap = 'round';
            ctx.lineJoin = 'round';
            ctx.stroke();
            ctx.restore();
          }

          if (layers.railTracks) {
            ctx.save();
            ctx.strokeStyle = track.has_signal_issue
              ? 'rgba(245, 158, 11, 0.85)'
              : 'rgba(148, 163, 184, 0.55)';
            ctx.lineWidth = Math.max(1.35, Math.min(3.2, cam.zoom * 4.5));
            ctx.lineCap = 'round';
            ctx.lineJoin = 'round';
            ctx.stroke();
            ctx.restore();
          }
        }
      }

      // 7. Selected train route pulse overlay
      if (highlightedRoutePolyline && highlightedRoutePolyline.length >= 2) {
        ctx.save();
        ctx.beginPath();
        highlightedRoutePolyline.forEach((pt, idx) => {
          const px = wxToSx(pt.x);
          const py = wyToSy(pt.y);
          if (idx === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });

        // Soft glowing base halo
        ctx.strokeStyle = 'rgba(245, 158, 11, 0.28)';
        ctx.lineWidth = 7;
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.stroke();

        // Animated marching pulse dash
        ctx.strokeStyle = '#fbbf24';
        ctx.lineWidth = 2.5;
        ctx.setLineDash([12, 10]);
        ctx.lineDashOffset = -((now / 28) % 22);
        ctx.stroke();
        ctx.restore();
      }

      // 8. Rail signals with direction chevrons
      if (layers.railSignals) {
        for (const sig of railSignals) {
          const sx = wxToSx(sig.pos_m.x);
          const sy = wyToSy(sig.pos_m.y);
          if (sx < -20 || sx > width + 20 || sy < -20 || sy > height + 20) continue;

          const aspectColor =
            sig.aspect === 'clear'
              ? '#10b981'
              : sig.aspect === 'occupied'
                ? '#f59e0b'
                : sig.aspect === 'error'
                  ? '#f43f5e'
                  : '#64748b';
          const rad = (sig.heading_deg * Math.PI) / 180;

          ctx.save();
          ctx.translate(sx, sy);
          ctx.rotate(rad);

          if (sig.is_path_signal) {
            // Path signal: diamond with forward nose
            ctx.beginPath();
            ctx.moveTo(7, 0);
            ctx.lineTo(0, 4.5);
            ctx.lineTo(-5, 0);
            ctx.lineTo(0, -4.5);
            ctx.closePath();
            ctx.fillStyle = '#0e141f';
            ctx.fill();
            ctx.strokeStyle = aspectColor;
            ctx.lineWidth = 1.8;
            ctx.stroke();
          } else {
            // Block signal: crisp directional chevron
            ctx.beginPath();
            ctx.moveTo(6.5, 0);
            ctx.lineTo(-4.5, 4.2);
            ctx.lineTo(-2.2, 0);
            ctx.lineTo(-4.5, -4.2);
            ctx.closePath();
            ctx.fillStyle = aspectColor;
            ctx.fill();
          }

          if (sig.is_bidirectional) {
            ctx.beginPath();
            ctx.moveTo(-8, 0);
            ctx.lineTo(-4, 3);
            ctx.lineTo(-4, -3);
            ctx.closePath();
            ctx.fillStyle = '#38bdf8';
            ctx.fill();
          }
          ctx.restore();
        }
      }

      // 8.5. Missing railroad switch branch polylines (always drawn even if layers.railSignals is OFF)
      if (missingSwitchControls.length > 0) {
        for (const sw of missingSwitchControls) {
          const branches = sw.branches ?? [];
          for (const branch of branches) {
            const pts = branch.polyline_m ?? [];
            if (pts.length < 2) continue;

            ctx.save();
            ctx.beginPath();
            pts.forEach((pt, idx) => {
              const px = wxToSx(pt.x);
              const py = wyToSy(pt.y);
              if (idx === 0) ctx.moveTo(px, py);
              else ctx.lineTo(px, py);
            });
            ctx.lineCap = 'round';
            ctx.lineJoin = 'round';

            if (branch.is_forced_default) {
              // Branch 0: forced default path (solid amber 3px with soft glow casing)
              ctx.strokeStyle = 'rgba(245, 158, 11, 0.28)';
              ctx.lineWidth = 6.5;
              ctx.stroke();

              ctx.strokeStyle = '#f59e0b';
              ctx.lineWidth = 3;
              ctx.stroke();
            } else if (branch.is_blocked) {
              // Branch 1+: cut-off blocked branch (dashed crimson red 3px with subtle halo)
              ctx.strokeStyle = 'rgba(239, 68, 68, 0.24)';
              ctx.lineWidth = 6;
              ctx.stroke();

              ctx.strokeStyle = '#ef4444';
              ctx.lineWidth = 3;
              ctx.setLineDash([6, 4]);
              ctx.stroke();
              ctx.setLineDash([]);
            } else {
              ctx.strokeStyle = 'rgba(245, 158, 11, 0.75)';
              ctx.lineWidth = 2.5;
              ctx.stroke();
            }
            ctx.restore();
          }
        }
      }

      // 9. Stations layer with semantic zoom (shown only when layers.stations is ON, or for selected factory/train/station)
      for (const st of stations) {
        const isSelected = st.station_id === selectedStationId;
        const parentSelected =
          Boolean(selectedFactoryId) && st.parent_factory_id === selectedFactoryId;
        const trainSelected =
          Boolean(selectedTrainId) &&
          (selectedTrainStationIds.has(st.station_id) ||
            (st.visiting_trains ?? []).some((vt) => vt.train_id === selectedTrainId));
        if (!layers.stations && !isSelected && !parentSelected && !trainSelected) continue;

        const sx = wxToSx(st.pos_m.x);
        const sy = wyToSy(st.pos_m.y);
        if (sx < -60 || sx > width + 60 || sy < -60 || sy > height + 60) continue;

        const isHovered =
          hovered?.entity.kind === 'station' &&
          hovered.entity.data.station_id === st.station_id;
        const isExpanded =
          cam.zoom >= 0.32 || isSelected || parentSelected || trainSelected;

        const dir = getStationDirection(st);
        const dirStyle = getDirectionStyle(dir);
        const hasMismatch = Boolean(st.direction_mismatch);
        const rad = (st.heading_deg * Math.PI) / 180;

        ctx.save();
        ctx.translate(sx, sy);
        ctx.rotate(rad);

        if (st.is_docked) {
          const pulse = 0.4 + 0.5 * Math.sin(now / 300);
          ctx.beginPath();
          ctx.arc(0, 0, isExpanded ? 12 : 8.5, 0, Math.PI * 2);
          ctx.strokeStyle = `rgba(56, 189, 248, ${pulse})`;
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }

        if (!isExpanded) {
          // Compact color-coded dock tick around the factory footprint
          const tickW = 9;
          const tickH = 4.5;
          if (hasMismatch) {
            ctx.beginPath();
            ctx.arc(0, 0, 7.5, 0, Math.PI * 2);
            ctx.strokeStyle = '#f59e0b';
            ctx.lineWidth = 1.4;
            ctx.stroke();
          }
          ctx.fillStyle = dirStyle.hex;
          ctx.strokeStyle = isHovered ? '#f8fafc' : '#080c12';
          ctx.lineWidth = isHovered ? 1.5 : 1;
          ctx.beginPath();
          ctx.roundRect(-tickW / 2, -tickH / 2, tickW, tickH, 1.5);
          ctx.fill();
          ctx.stroke();
          ctx.restore();
          continue;
        }

        // Expanded station marker
        if (hasMismatch) {
          ctx.beginPath();
          ctx.arc(0, 0, 14, 0, Math.PI * 2);
          ctx.strokeStyle = 'rgba(245, 158, 11, 0.85)';
          ctx.setLineDash([3, 2]);
          ctx.lineWidth = 1.5;
          ctx.stroke();
          ctx.setLineDash([]);
        }

        const len = Math.min(24, 10 + st.platform_count * 3);
        ctx.fillStyle = isSelected ? dirStyle.hex : '#131d2d';
        ctx.strokeStyle = hasMismatch
          ? '#f59e0b'
          : st.direction_ambiguous
            ? '#f59e0b'
            : isSelected
              ? '#f8fafc'
              : dirStyle.hex;
        ctx.lineWidth = isSelected ? 2.1 : 1.6;
        ctx.beginPath();
        ctx.roundRect(-len / 2, -4.5, len, 9, 2);
        ctx.fill();
        ctx.stroke();

        // Forward head nose indicator
        ctx.fillStyle = isSelected ? '#ffffff' : dirStyle.hex;
        ctx.beginPath();
        ctx.moveTo(len / 2 + 4, 0);
        ctx.lineTo(len / 2 - 1, 3.5);
        ctx.lineTo(len / 2 - 1, -3.5);
        ctx.closePath();
        ctx.fill();

        ctx.restore();

        // Skip redundant station label pill (e.g. "OUT: ...") directly over the selected factory token
        // because the FactoryDrawer Rail Terminal already lists its attached stations.
        const suppressParentStationPill =
          Boolean(selectedFactoryId) &&
          st.parent_factory_id === selectedFactoryId &&
          !isSelected &&
          !isHovered;

        if (!suppressParentStationPill) {
          // Expanded concise canvas pill above station
          const rawLabel = formatCanvasStationLabel(st, showRawStationNames);
          const clippedLabel =
            rawLabel.length > 30 && !isSelected && !isHovered
              ? `${rawLabel.slice(0, 28)}..`
              : rawLabel;

          ctx.save();
          ctx.font = '600 9.5px JetBrains Mono, monospace';
          const textW = ctx.measureText(clippedLabel).width;
          const warnW = hasMismatch ? 12 : 0;
          const pillW = Math.min(textW + warnW + 14, 240);
          const pillH = 17;
          const px = sx - pillW / 2;
          const py = sy - 27;

          ctx.fillStyle = 'rgba(11, 17, 27, 0.92)';
          ctx.strokeStyle = hasMismatch
            ? '#f59e0b'
            : isSelected
              ? '#f8fafc'
              : dirStyle.borderRgba;
          ctx.lineWidth = hasMismatch || isSelected ? 1.4 : 1;
          ctx.beginPath();
          ctx.roundRect(px, py, pillW, pillH, 4);
          ctx.fill();
          ctx.stroke();

          // Left accent bar in direction color
          ctx.fillStyle = dirStyle.hex;
          ctx.beginPath();
          ctx.roundRect(px + 1, py + 2, 2.5, pillH - 4, 1.5);
          ctx.fill();

          ctx.fillStyle = isSelected ? '#ffffff' : '#e2e8f0';
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillText(clippedLabel, px + 7, py + pillH / 2);

          if (hasMismatch) {
            ctx.fillStyle = '#fbbf24';
            ctx.font = '700 10px JetBrains Mono, monospace';
            ctx.textAlign = 'right';
            ctx.fillText('!', px + pillW - 5, py + pillH / 2);
          }
          ctx.restore();
        }
      }

      // 10. Active trains layer
      if (layers.trains) {
        for (const tr of trains) {
          const sx = wxToSx(tr.pos_m.x);
          const sy = wyToSy(tr.pos_m.y);
          if (sx < -30 || sx > width + 30 || sy < -30 || sy > height + 30) continue;

          const isSelected = tr.train_id === selectedTrainId;
          const rad = (tr.heading_deg * Math.PI) / 180;
          const bodyColor = tr.is_derailed
            ? '#f43f5e'
            : tr.stalled_inferred
              ? '#f59e0b'
              : tr.is_docked
                ? '#38bdf8'
                : '#10b981';

          ctx.save();
          if (isSelected || tr.is_derailed || tr.stalled_inferred) {
            const haloR = 13 + 3.5 * Math.sin(now / 260);
            ctx.beginPath();
            ctx.arc(sx, sy, haloR, 0, Math.PI * 2);
            ctx.strokeStyle = isSelected ? '#fbbf24' : bodyColor;
            ctx.globalAlpha = 0.65;
            ctx.lineWidth = 1.8;
            ctx.stroke();
            ctx.globalAlpha = 1;
          }

          ctx.translate(sx, sy);
          ctx.rotate(rad);

          // Sleek locomotive capsule
          ctx.fillStyle = bodyColor;
          ctx.strokeStyle = '#080c12';
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          ctx.roundRect(-9, -4.5, 16, 9, 3);
          ctx.fill();
          ctx.stroke();

          // Nose highlight
          ctx.fillStyle = '#f8fafc';
          ctx.beginPath();
          ctx.moveTo(9, 0);
          ctx.lineTo(5, 3);
          ctx.lineTo(5, -3);
          ctx.closePath();
          ctx.fill();
          ctx.restore();

          if (cam.zoom >= 0.16 || isSelected) {
            ctx.save();
            ctx.fillStyle = isSelected ? '#fde68a' : '#e2e8f0';
            ctx.font = '600 10px JetBrains Mono, monospace';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'top';
            ctx.fillText(tr.name, sx, sy + 11);
            ctx.restore();
          }
        }
      }

      // 10.5. Clickable Factory Supply-Chain Flow Lines (curved animated incoming/outgoing arcs)
      if (selectedFactoryId && layers.factoryFlowLines && activeFlowArcs.length > 0) {
        const hoveredArcId =
          hovered?.entity.kind === 'flow_arc' ? hovered.entity.data.id : null;

        // Draw subtle ghost endpoint nodes for peers hidden by Hide Legacy or Plan Only
        const drawnGhostPeers = new Set<string>();
        for (const arc of activeFlowArcs) {
          if (arc.peerVisibleOnMap || drawnGhostPeers.has(arc.peerFactoryId)) continue;
          drawnGhostPeers.add(arc.peerFactoryId);
          const peerWorld = arc.direction === 'incoming' ? arc.startWorld : arc.endWorld;
          const px = wxToSx(peerWorld.x);
          const py = wyToSy(peerWorld.y);
          const accent = arc.direction === 'incoming' ? '#38bdf8' : '#10b981';

          ctx.save();
          ctx.beginPath();
          ctx.arc(px, py, 10, 0, Math.PI * 2);
          ctx.fillStyle = 'rgba(10, 16, 25, 0.88)';
          ctx.fill();
          ctx.setLineDash([3, 3]);
          ctx.strokeStyle = accent;
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.fillStyle = '#cbd5e1';
          ctx.font = '600 9px JetBrains Mono, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'top';
          ctx.fillText(clipText(arc.peerFactoryName, 18), px, py + 13);
          ctx.restore();
        }

        // Keep-out rectangles so supply-line midpoint pills never cover the selected factory
        // token/label or stack directly on top of one another.
        interface PillRect {
          x: number;
          y: number;
          w: number;
          h: number;
        }
        const occupiedRects: PillRect[] = [];
        const selectedFac = renderOrderedFactories.find(
          (f) => f.factory_id === selectedFactoryId,
        );
        const selCx = selectedFac ? wxToSx(selectedFac.centroid_m.x) : width / 2;
        const selCy = selectedFac ? wyToSy(selectedFac.centroid_m.y) : height / 2;
        if (selectedFac) {
          occupiedRects.push({
            x: selCx - 76,
            y: selCy - 26,
            w: 152,
            h: 74,
          });
        }
        for (const fac of renderOrderedFactories) {
          if (fac.factory_id === selectedFactoryId) continue;
          if (!flowPeerDirections.has(fac.factory_id)) continue;
          const fx = wxToSx(fac.centroid_m.x);
          const fy = wyToSy(fac.centroid_m.y);
          occupiedRects.push({ x: fx - 24, y: fy - 24, w: 48, h: 48 });
        }

        const rectsOverlap = (a: PillRect, b: PillRect, pad = 4): boolean =>
          a.x - pad < b.x + b.w &&
          a.x + a.w + pad > b.x &&
          a.y - pad < b.y + b.h &&
          a.y + a.h + pad > b.y;

        const hasCollision = (candidate: PillRect): boolean =>
          occupiedRects.some((r) => rectsOverlap(candidate, r, 4));

        // Compute stable curve + de-collided pill geometry independent of hover state
        // so hovering an arc never causes other route pills to jump.
        interface PlannedFlowArcDraw {
          arc: FactoryFlowArc;
          sx1: number;
          sy1: number;
          cpx: number;
          cpy: number;
          sx2: number;
          sy2: number;
          anchorX: number;
          anchorY: number;
          pillX: number;
          pillY: number;
          pillW: number;
          pillH: number;
          tagW: number;
          rateW: number;
          pillContent: ReturnType<typeof formatFlowArcPillContent>;
          isHovered: boolean;
        }

        const plannedArcs: PlannedFlowArcDraw[] = [];
        const rightBound = width >= 860 ? Math.max(240, width - 442) : width - 8;

        for (const arc of activeFlowArcs) {
          const rawX1 = wxToSx(arc.startWorld.x);
          const rawY1 = wyToSy(arc.startWorld.y);
          const rawX2 = wxToSx(arc.endWorld.x);
          const rawY2 = wyToSy(arc.endWorld.y);

          const cStartX = wxToSx(arc.canonStartWorld.x);
          const cStartY = wyToSy(arc.canonStartWorld.y);
          const cEndX = wxToSx(arc.canonEndWorld.x);
          const cEndY = wyToSy(arc.canonEndWorld.y);
          const cdx = cEndX - cStartX;
          const cdy = cEndY - cStartY;
          const dist = Math.hypot(cdx, cdy);
          if (dist < 4) continue;

          const cnx = -cdy / dist;
          const cny = cdx / dist;
          const baseBulge = Math.max(46, Math.min(155, dist * 0.24));
          const signedOffset = baseBulge * arc.curveSlotOffset;

          const mx = (rawX1 + rawX2) / 2;
          const my = (rawY1 + rawY2) / 2;
          const rawCpx = mx + cnx * signedOffset;
          const rawCpy = my + cny * signedOffset;

          // Trim ends slightly so curves exit/enter cleanly outside factory token rings
          const tTrim = Math.min(0.18, 21 / Math.max(dist, 42));
          const trimmed = subQuadBezier(
            rawX1,
            rawY1,
            rawCpx,
            rawCpy,
            rawX2,
            rawY2,
            tTrim,
            1 - tTrim,
          );
          const { sx1, sy1, cpx, cpy, sx2, sy2 } = trimmed;

          const isHovered = arc.id === hoveredArcId;
          const pillContent = formatFlowArcPillContent(arc, isHovered);

          ctx.font = '700 8.5px JetBrains Mono, monospace';
          const tagW = ctx.measureText(pillContent.modeTag).width + 8;

          ctx.font = '600 9.5px Inter, system-ui, sans-serif';
          const labelW = ctx.measureText(pillContent.primaryText).width;

          ctx.font = '600 9px JetBrains Mono, monospace';
          const rateW = pillContent.rateText
            ? ctx.measureText(pillContent.rateText).width + 7
            : 0;

          const pillH = 20;
          const pillW = Math.min(tagW + labelW + rateW + 16, 290);

          // Push pills outward along the curve away from the selected factory token first
          const tCandidates =
            arc.direction === 'incoming'
              ? [0.42, 0.34, 0.5, 0.26, 0.58]
              : [0.58, 0.66, 0.5, 0.74, 0.42];

          const clampX = (x: number) =>
            Math.max(8, Math.min(Math.max(8, rightBound - pillW), x));
          const clampY = (y: number) =>
            Math.max(8, Math.min(Math.max(8, height - pillH - 8), y));

          let chosenAnchor = evalQuadBezier(tCandidates[0], sx1, sy1, cpx, cpy, sx2, sy2);
          let chosenX = clampX(chosenAnchor.x - pillW / 2);
          let chosenY = clampY(chosenAnchor.y - pillH / 2);
          let placed = false;

          for (const tCand of tCandidates) {
            const pt = evalQuadBezier(tCand, sx1, sy1, cpx, cpy, sx2, sy2);
            const cxCand = clampX(pt.x - pillW / 2);
            const cyCand = clampY(pt.y - pillH / 2);
            if (!hasCollision({ x: cxCand, y: cyCand, w: pillW, h: pillH })) {
              chosenAnchor = pt;
              chosenX = cxCand;
              chosenY = cyCand;
              placed = true;
              break;
            }
          }

          if (!placed) {
            const prefY = chosenAnchor.y <= selCy ? -1 : 1;
            const prefX = chosenAnchor.x <= selCx ? -1 : 1;
            const dySteps = [
              26 * prefY,
              -26 * prefY,
              52 * prefY,
              -52 * prefY,
              78 * prefY,
              -78 * prefY,
              104 * prefY,
              -104 * prefY,
            ];
            for (const dy of dySteps) {
              const cxCand = clampX(chosenAnchor.x - pillW / 2);
              const cyCand = clampY(chosenAnchor.y - pillH / 2 + dy);
              if (!hasCollision({ x: cxCand, y: cyCand, w: pillW, h: pillH })) {
                chosenX = cxCand;
                chosenY = cyCand;
                placed = true;
                break;
              }
            }
            if (!placed) {
              for (const dy of [0, 26 * prefY, -26 * prefY, 52 * prefY, -52 * prefY]) {
                const cxCand = clampX(
                  chosenAnchor.x - pillW / 2 + prefX * (pillW * 0.58 + 12),
                );
                const cyCand = clampY(chosenAnchor.y - pillH / 2 + dy);
                if (!hasCollision({ x: cxCand, y: cyCand, w: pillW, h: pillH })) {
                  chosenX = cxCand;
                  chosenY = cyCand;
                  placed = true;
                  break;
                }
              }
            }
          }

          occupiedRects.push({ x: chosenX, y: chosenY, w: pillW, h: pillH });

          plannedArcs.push({
            arc,
            sx1,
            sy1,
            cpx,
            cpy,
            sx2,
            sy2,
            anchorX: chosenAnchor.x,
            anchorY: chosenAnchor.y,
            pillX: chosenX,
            pillY: chosenY,
            pillW,
            pillH,
            tagW,
            rateW,
            pillContent,
            isHovered,
          });
        }

        const drawOrdered = [...plannedArcs].sort((a, b) => {
          if (a.isHovered) return 1;
          if (b.isHovered) return -1;
          return 0;
        });

        // Pass 1: Draw all supply curves and directional arrowheads
        for (const item of drawOrdered) {
          const { arc, sx1, sy1, cpx, cpy, sx2, sy2, isHovered } = item;
          const isIncoming = arc.direction === 'incoming';
          const baseColor = isIncoming ? '#38bdf8' : '#10b981';
          const glowRgba = (alpha: number) =>
            isIncoming
              ? `rgba(56, 189, 248, ${alpha})`
              : `rgba(16, 185, 129, ${alpha})`;

          ctx.save();
          ctx.lineCap = 'round';
          ctx.lineJoin = 'round';

          const traceCurve = () => {
            ctx.beginPath();
            ctx.moveTo(sx1, sy1);
            ctx.quadraticCurveTo(cpx, cpy, sx2, sy2);
          };

          if (arc.transportMode === 'train') {
            traceCurve();
            ctx.strokeStyle = glowRgba(isHovered ? 0.38 : 0.22);
            ctx.lineWidth = isHovered ? 9.5 : 6.2;
            ctx.stroke();

            traceCurve();
            ctx.strokeStyle = baseColor;
            ctx.lineWidth = isHovered ? 3.4 : 2.6;
            ctx.stroke();

            traceCurve();
            ctx.strokeStyle = isHovered
              ? 'rgba(248, 250, 252, 0.92)'
              : 'rgba(248, 250, 252, 0.68)';
            ctx.lineWidth = isHovered ? 1.9 : 1.4;
            ctx.setLineDash([10, 14]);
            ctx.lineDashOffset = -((now / 26) % 24);
            ctx.stroke();
            ctx.setLineDash([]);
          } else if (arc.transportMode === 'belt') {
            if (isHovered) {
              traceCurve();
              ctx.strokeStyle = glowRgba(0.3);
              ctx.lineWidth = 7;
              ctx.stroke();
            }
            traceCurve();
            ctx.strokeStyle = glowRgba(0.22);
            ctx.lineWidth = 2.2;
            ctx.stroke();

            traceCurve();
            ctx.strokeStyle = baseColor;
            ctx.lineWidth = isHovered ? 3.0 : 2.2;
            ctx.setLineDash([8, 5]);
            ctx.lineDashOffset = -((now / 32) % 13);
            ctx.stroke();
            ctx.setLineDash([]);
          } else if (arc.transportMode === 'pipe') {
            traceCurve();
            ctx.strokeStyle = isHovered
              ? 'rgba(45, 212, 191, 0.42)'
              : 'rgba(45, 212, 191, 0.22)';
            ctx.lineWidth = isHovered ? 7.5 : 5.0;
            ctx.stroke();

            traceCurve();
            ctx.strokeStyle = baseColor;
            ctx.lineWidth = isHovered ? 3.2 : 2.4;
            ctx.setLineDash([3, 5]);
            ctx.lineDashOffset = -((now / 34) % 8);
            ctx.stroke();

            traceCurve();
            ctx.strokeStyle = '#2dd4bf';
            ctx.lineWidth = 1.4;
            ctx.setLineDash([3, 13]);
            ctx.lineDashOffset = -((now / 34) % 16);
            ctx.stroke();
            ctx.setLineDash([]);
          } else {
            traceCurve();
            ctx.strokeStyle = isHovered
              ? 'rgba(167, 139, 250, 0.4)'
              : 'rgba(167, 139, 250, 0.18)';
            ctx.lineWidth = isHovered ? 6 : 3.6;
            ctx.stroke();

            traceCurve();
            ctx.strokeStyle = baseColor;
            ctx.lineWidth = isHovered ? 2.5 : 1.8;
            ctx.setLineDash([4, 4]);
            ctx.lineDashOffset = -((now / 22) % 8);
            ctx.stroke();
            ctx.setLineDash([]);
          }

          // Directional arrowhead at destination end pointing along Bezier end tangent
          const endAngle = Math.atan2(sy2 - cpy, sx2 - cpx);
          const arrowLen =
            (arc.transportMode === 'train' ? 9.5 : arc.transportMode === 'drone' ? 7.5 : 8.5) +
            (isHovered ? 1.5 : 0);
          const arrowHalfW = arrowLen * 0.56;
          ctx.save();
          ctx.translate(sx2, sy2);
          ctx.rotate(endAngle);
          ctx.beginPath();
          ctx.moveTo(2, 0);
          ctx.lineTo(-arrowLen, arrowHalfW);
          ctx.lineTo(-arrowLen * 0.72, 0);
          ctx.lineTo(-arrowLen, -arrowHalfW);
          ctx.closePath();
          ctx.fillStyle = isHovered ? '#f8fafc' : baseColor;
          ctx.fill();
          ctx.strokeStyle = '#070b11';
          ctx.lineWidth = 1.1;
          ctx.stroke();
          ctx.restore();
          ctx.restore();
        }

        // Pass 2: Draw de-collided interactive midpoint pills above curves
        const nextHits: RenderedFlowArcHit[] = [];
        for (const item of drawOrdered) {
          const {
            arc,
            sx1,
            sy1,
            cpx,
            cpy,
            sx2,
            sy2,
            anchorX,
            anchorY,
            pillX,
            pillY,
            pillW,
            pillH,
            tagW,
            rateW,
            pillContent,
            isHovered,
          } = item;
          const isIncoming = arc.direction === 'incoming';
          const baseColor = isIncoming ? '#38bdf8' : '#10b981';
          const glowRgba = (alpha: number) =>
            isIncoming
              ? `rgba(56, 189, 248, ${alpha})`
              : `rgba(16, 185, 129, ${alpha})`;

          ctx.save();

          // Subtle leader tether when pill was staggered away from its curve anchor
          const pillCenterX = pillX + pillW / 2;
          const pillCenterY = pillY + pillH / 2;
          if (Math.hypot(pillCenterX - anchorX, pillCenterY - anchorY) > 16) {
            ctx.beginPath();
            ctx.moveTo(anchorX, anchorY);
            ctx.lineTo(pillCenterX, pillCenterY);
            ctx.strokeStyle = glowRgba(isHovered ? 0.75 : 0.42);
            ctx.lineWidth = 1;
            ctx.setLineDash([2, 2]);
            ctx.stroke();
            ctx.setLineDash([]);
          }

          if (isHovered) {
            ctx.shadowColor = baseColor;
            ctx.shadowBlur = 12;
          }
          ctx.fillStyle = isHovered ? 'rgba(13, 21, 34, 0.98)' : 'rgba(10, 16, 25, 0.93)';
          ctx.strokeStyle = isHovered ? '#f8fafc' : baseColor;
          ctx.lineWidth = isHovered ? 1.6 : 1.1;
          ctx.beginPath();
          ctx.roundRect(pillX, pillY, pillW, pillH, 5);
          ctx.fill();
          ctx.stroke();
          ctx.shadowBlur = 0;

          // Mode tag inner chip
          const tagBg =
            arc.transportMode === 'pipe'
              ? 'rgba(45, 212, 191, 0.2)'
              : arc.transportMode === 'drone'
                ? 'rgba(167, 139, 250, 0.22)'
                : glowRgba(0.2);
          const tagColor =
            arc.transportMode === 'pipe'
              ? '#5eead4'
              : arc.transportMode === 'drone'
                ? '#c4b5fd'
                : isIncoming
                  ? '#7dd3fc'
                  : '#6ee7b7';
          const tagX = pillX + 3.5;
          const tagY = pillY + 3;
          const tagH = pillH - 6;

          ctx.fillStyle = tagBg;
          ctx.beginPath();
          ctx.roundRect(tagX, tagY, tagW, tagH, 3);
          ctx.fill();

          ctx.fillStyle = tagColor;
          ctx.font = '700 8.5px JetBrains Mono, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(pillContent.modeTag, tagX + tagW / 2, pillY + pillH / 2 + 0.5);

          // Label text (train name + primary item, or item name)
          const textX = tagX + tagW + 5;
          const maxLabelW = Math.max(24, pillW - tagW - rateW - 16);
          ctx.fillStyle = '#f1f5f9';
          ctx.font = '600 9.5px Inter, system-ui, sans-serif';
          ctx.textAlign = 'left';
          ctx.textBaseline = 'middle';
          ctx.fillText(pillContent.primaryText, textX, pillY + pillH / 2 + 0.5, maxLabelW);

          // Compact rate text on right
          if (pillContent.rateText) {
            ctx.fillStyle = baseColor;
            ctx.font = '600 9px JetBrains Mono, monospace';
            ctx.textAlign = 'right';
            ctx.textBaseline = 'middle';
            ctx.fillText(pillContent.rateText, pillX + pillW - 5, pillY + pillH / 2 + 0.5);
          }

          ctx.restore();

          nextHits.push({
            arc,
            sx1,
            sy1,
            cpx,
            cpy,
            sx2,
            sy2,
            pillX,
            pillY,
            pillW,
            pillH,
          });
        }

        renderedFlowArcsRef.current = nextHits;
      } else {
        renderedFlowArcsRef.current = [];
      }

      // 10.6. Missing railroad switch pulsing warning diamond beacons (always on top of tracks & trains)
      if (missingSwitchControls.length > 0) {
        for (const sw of missingSwitchControls) {
          const sx = wxToSx(sw.pos_m.x);
          const sy = wyToSy(sw.pos_m.y);
          if (sx < -90 || sx > width + 90 || sy < -90 || sy > height + 90) continue;

          const isHovered =
            hovered?.entity.kind === 'missing_switch' &&
            hovered.entity.data.switch_id === sw.switch_id;
          const pulseCycle = (now % 1600) / 1600;
          const haloR = 11 + pulseCycle * 17;
          const haloAlpha = (1 - pulseCycle) * 0.82;
          const ringR = isHovered ? 15.5 : 13;
          const diamondR = isHovered ? 10 : 8.5;

          ctx.save();

          // Expanding crimson pulse halo
          ctx.beginPath();
          ctx.arc(sx, sy, haloR, 0, Math.PI * 2);
          ctx.strokeStyle = `rgba(239, 68, 68, ${haloAlpha})`;
          ctx.lineWidth = 2;
          ctx.stroke();

          // Steady red outer warning ring
          ctx.beginPath();
          ctx.arc(sx, sy, ringR, 0, Math.PI * 2);
          ctx.fillStyle = 'rgba(239, 68, 68, 0.16)';
          ctx.fill();
          ctx.strokeStyle = isHovered ? '#fca5a5' : '#ef4444';
          ctx.lineWidth = isHovered ? 2.2 : 1.8;
          ctx.stroke();

          // High-contrast warning diamond
          ctx.save();
          ctx.shadowColor = '#ef4444';
          ctx.shadowBlur = isHovered ? 14 : 9;
          ctx.beginPath();
          ctx.moveTo(sx, sy - diamondR);
          ctx.lineTo(sx + diamondR, sy);
          ctx.lineTo(sx, sy + diamondR);
          ctx.lineTo(sx - diamondR, sy);
          ctx.closePath();
          ctx.fillStyle = '#dc2626';
          ctx.fill();
          ctx.lineWidth = 1.8;
          ctx.strokeStyle = '#fef2f2';
          ctx.stroke();
          ctx.restore();

          // Crisp exclamation mark inside diamond
          ctx.fillStyle = '#ffffff';
          ctx.font = '800 10.5px JetBrains Mono, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText('!', sx, sy + 0.5);

          // Compact "Missing Switch" label pill when zoomed in or hovered
          if (cam.zoom >= 0.22 || isHovered) {
            const pillText = 'Missing Switch';
            ctx.font = '700 9.5px JetBrains Mono, monospace';
            const textW = ctx.measureText(pillText).width;
            const pillW = textW + 18;
            const pillH = 18;
            const px = sx - pillW / 2;
            const py = sy - ringR - pillH - 6;

            ctx.fillStyle = 'rgba(24, 9, 14, 0.94)';
            ctx.strokeStyle = isHovered ? '#fca5a5' : '#ef4444';
            ctx.lineWidth = isHovered ? 1.5 : 1.1;
            ctx.beginPath();
            ctx.roundRect(px, py, pillW, pillH, 4);
            ctx.fill();
            ctx.stroke();

            ctx.beginPath();
            ctx.arc(px + 7.5, py + pillH / 2, 2.5, 0, Math.PI * 2);
            ctx.fillStyle = '#ef4444';
            ctx.fill();

            ctx.fillStyle = '#fecaca';
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(pillText, px + 13, py + pillH / 2 + 0.5);
          }

          ctx.restore();
        }
      }

      // 11. Programmatic focus radar ping
      const ping = focusPingRef.current;
      if (ping) {
        const age = now - ping.startTime;
        if (age > 2400) {
          focusPingRef.current = null;
        } else {
          const sx = wxToSx(ping.x);
          const sy = wyToSy(ping.y);
          const cycle = (age % 800) / 800;
          const r = 10 + cycle * 42;
          const alpha = (1 - cycle) * 0.85;
          ctx.save();
          ctx.beginPath();
          ctx.arc(sx, sy, r, 0, Math.PI * 2);
          ctx.strokeStyle = `rgba(251, 191, 36, ${alpha})`;
          ctx.lineWidth = 2;
          ctx.stroke();
          ctx.restore();
        }
      }

      ctx.restore();
      rafId = requestAnimationFrame(renderFrame);
    };

    rafId = requestAnimationFrame(renderFrame);
    return () => cancelAnimationFrame(rafId);
  }, [
    worldMap,
    layers,
    terrainOpacity,
    renderOrderedFactories,
    railTracks,
    railSignals,
    missingSwitchControls,
    stations,
    trains,
    powerCircuits,
    resourceNodes,
    maxTraffic,
    selectedFactoryId,
    selectedTrainId,
    selectedStationId,
    selectedTrainStationIds,
    selectedTrainFactoryIds,
    stationCountByFactoryId,
    showRawStationNames,
    factoryLabelMode,
    highlightedRoutePolyline,
    hovered,
    selectedEffBand,
    activeFlowArcs,
    flowPeerDirections,
  ]);

  // Non-passive wheel zoom anchored under cursor
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      animRef.current = null;
      const rect = canvas.getBoundingClientRect();
      const sx = e.clientX - rect.left;
      const sy = e.clientY - rect.top;
      const before = screenToWorld(sx, sy);

      const factor = Math.exp(-e.deltaY * 0.0014);
      const cam = cameraRef.current;
      const nextZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, cam.zoom * factor));
      const { width, height } = sizeRef.current;

      cameraRef.current = {
        x: before.x - (sx - width / 2) / nextZoom,
        y: before.y - (sy - height / 2) / nextZoom,
        zoom: nextZoom,
      };
      setHudZoom(nextZoom);
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
  }, [screenToWorld]);

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    animRef.current = null;
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // Ignore pointer capture errors on synthetic events
    }

    const rect = e.currentTarget.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;

    activePointersRef.current.set(e.pointerId, { x: sx, y: sy });

    if (activePointersRef.current.size === 1) {
      wasPinchRef.current = false;
      gestureRef.current.singleStartX = sx;
      gestureRef.current.singleStartY = sy;
      gestureRef.current.singleCamStartX = cameraRef.current.x;
      gestureRef.current.singleCamStartY = cameraRef.current.y;
      gestureRef.current.moved = false;
    } else if (activePointersRef.current.size === 2) {
      wasPinchRef.current = true;
      gestureRef.current.moved = true;
      lastTapRef.current = null;
      setHovered(null);
      const [p1, p2] = Array.from(activePointersRef.current.values());
      const midX = (p1.x + p2.x) / 2;
      const midY = (p1.y + p2.y) / 2;
      const dist = Math.max(1, Math.hypot(p2.x - p1.x, p2.y - p1.y));
      const anchor = screenToWorld(midX, midY);
      gestureRef.current.pinchStartDist = dist;
      gestureRef.current.pinchStartZoom = cameraRef.current.zoom;
      gestureRef.current.pinchWorldAnchorX = anchor.x;
      gestureRef.current.pinchWorldAnchorY = anchor.y;
    }
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;

    // Guard against stale mouse pointer capture after clicking an entity or opening FactoryDrawer
    if (e.pointerType === 'mouse' && e.buttons === 0 && activePointersRef.current.size > 0) {
      activePointersRef.current.clear();
      wasPinchRef.current = false;
      gestureRef.current.moved = false;
    }

    if (activePointersRef.current.has(e.pointerId)) {
      activePointersRef.current.set(e.pointerId, { x: sx, y: sy });

      if (activePointersRef.current.size >= 2) {
        const [p1, p2] = Array.from(activePointersRef.current.values());
        const midX = (p1.x + p2.x) / 2;
        const midY = (p1.y + p2.y) / 2;
        const dist = Math.max(1, Math.hypot(p2.x - p1.x, p2.y - p1.y));
        const g = gestureRef.current;
        const scale = dist / Math.max(1, g.pinchStartDist);
        const nextZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, g.pinchStartZoom * scale));
        const { width, height } = sizeRef.current;

        cameraRef.current = {
          x: g.pinchWorldAnchorX - (midX - width / 2) / nextZoom,
          y: g.pinchWorldAnchorY - (midY - height / 2) / nextZoom,
          zoom: nextZoom,
        };
        setHudZoom(nextZoom);
        setHovered(null);
        return;
      }

      if (activePointersRef.current.size === 1) {
        const g = gestureRef.current;
        const dx = sx - g.singleStartX;
        const dy = sy - g.singleStartY;
        if (Math.hypot(dx, dy) >= 8) {
          g.moved = true;
        }
        const cam = cameraRef.current;
        cameraRef.current = {
          ...cam,
          x: g.singleCamStartX - dx / cam.zoom,
          y: g.singleCamStartY - dy / cam.zoom,
        };
        setHovered(null);
        return;
      }
    }

    if (e.pointerType === 'touch') return;
    setCursorWorld(screenToWorld(sx, sy));
    const hit = hitTest(sx, sy);
    if (hit) {
      setHovered({ entity: hit, clientX: sx, clientY: sy });
    } else {
      setHovered(null);
    }
  };

  const handlePointerEnd = (e: React.PointerEvent<HTMLCanvasElement>, isCancel = false) => {
    if (!activePointersRef.current.has(e.pointerId)) return;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    activePointersRef.current.delete(e.pointerId);

    const remaining = activePointersRef.current.size;
    if (remaining === 1) {
      // Seamlessly hand off to the remaining finger without jumping the camera
      const [rem] = Array.from(activePointersRef.current.values());
      gestureRef.current.singleStartX = rem.x;
      gestureRef.current.singleStartY = rem.y;
      gestureRef.current.singleCamStartX = cameraRef.current.x;
      gestureRef.current.singleCamStartY = cameraRef.current.y;
      gestureRef.current.moved = true;
      return;
    }

    if (remaining >= 2) {
      const [p1, p2] = Array.from(activePointersRef.current.values());
      const midX = (p1.x + p2.x) / 2;
      const midY = (p1.y + p2.y) / 2;
      const dist = Math.max(1, Math.hypot(p2.x - p1.x, p2.y - p1.y));
      const anchor = screenToWorld(midX, midY);
      gestureRef.current.pinchStartDist = dist;
      gestureRef.current.pinchStartZoom = cameraRef.current.zoom;
      gestureRef.current.pinchWorldAnchorX = anchor.x;
      gestureRef.current.pinchWorldAnchorY = anchor.y;
      return;
    }

    const wasPinch = wasPinchRef.current;
    const wasDrag = gestureRef.current.moved;
    wasPinchRef.current = false;
    gestureRef.current.moved = false;

    if (isCancel || wasPinch || wasDrag) return;

    const rect = e.currentTarget.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const hit = hitTest(sx, sy);

    if (!hit) {
      const now = performance.now();
      const prevTap = lastTapRef.current;
      if (
        prevTap &&
        now - prevTap.time <= 300 &&
        Math.hypot(sx - prevTap.x, sy - prevTap.y) <= 24
      ) {
        lastTapRef.current = null;
        const worldPt = screenToWorld(sx, sy);
        animateCameraTo(worldPt.x, worldPt.y, cameraRef.current.zoom * 1.8);
        return;
      }
      lastTapRef.current = { time: now, x: sx, y: sy };
      setSelectedFactoryId(null);
      setSelectedTrainId(null);
      setSelectedStationId(null);
      return;
    }

    lastTapRef.current = null;
    if (hit.kind === 'flow_arc') {
      const arc = hit.data;
      setHovered(null);
      if (arc.transportMode === 'train') {
        const resolvedTrainId = resolveTrainIdForArc(arc);
        if (resolvedTrainId) {
          setSelectedTrainId(resolvedTrainId);
          if (trainsViewRegistered) {
            setActiveView('trains');
          }
          return;
        }
      }
      // Belt, pipe, drone, or fallback train arc: focus/select peer factory or station
      if (arc.peerKind === 'station') {
        setSelectedStationId(arc.peerFactoryId);
      } else {
        setSelectedFactoryId(arc.peerFactoryId);
      }
      const peerWorld = arc.direction === 'incoming' ? arc.startWorld : arc.endWorld;
      const cam = cameraRef.current;
      const { width, height } = sizeRef.current;
      const peerSx = (peerWorld.x - cam.x) * cam.zoom + width / 2;
      const peerSy = (peerWorld.y - cam.y) * cam.zoom + height / 2;
      const margin = 70;
      if (
        peerSx < margin ||
        peerSx > width - margin ||
        peerSy < margin ||
        peerSy > height - margin
      ) {
        animateCameraTo(peerWorld.x, peerWorld.y, cam.zoom);
      }
    } else if (hit.kind === 'missing_switch') {
      const targetZoom = Math.max(cameraRef.current.zoom, 0.75);
      animateCameraTo(hit.data.pos_m.x, hit.data.pos_m.y, targetZoom);
      focusPingRef.current = {
        x: hit.data.pos_m.x,
        y: hit.data.pos_m.y,
        startTime: performance.now(),
      };
    } else if (hit.kind === 'factory') {
      setSelectedFactoryId(hit.data.factory_id);
    } else if (hit.kind === 'train') {
      setSelectedTrainId(hit.data.train_id);
    } else if (hit.kind === 'station') {
      setSelectedStationId(hit.data.station_id);
    }
  };

  const zoomBy = (factor: number) => {
    const cam = cameraRef.current;
    animateCameraTo(cam.x, cam.y, cam.zoom * factor);
  };

  const scaleBar = computeScaleBar(hudZoom);
  const trainsViewRegistered = Boolean(getViewById('trains'));

  return (
    <div ref={containerRef} className="relative h-full w-full overflow-hidden bg-[#070b11] select-none">
      <canvas
        ref={canvasRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={(e) => handlePointerEnd(e, false)}
        onPointerCancel={(e) => handlePointerEnd(e, true)}
        onPointerLeave={() => {
          setHovered(null);
          setCursorWorld(null);
        }}
        style={{ touchAction: 'none' }}
        className={`block h-full w-full touch-none ${
          hovered ? 'cursor-pointer' : 'cursor-grab active:cursor-grabbing'
        }`}
      />

      {/* Top-Left Collapsible Layer Toggle Panel */}
      <div className="absolute left-3 top-3 z-20 flex flex-col gap-2">
        <div
          className={`cad-panel rounded-lg shadow-xl ${
            layerPanelOpen ? 'w-60' : 'w-auto'
          }`}
        >
          <button
            type="button"
            onClick={() => setLayerPanelOpen((o) => !o)}
            className={`flex w-full items-center justify-between gap-3 text-left ${
              layerPanelOpen ? 'px-3 py-2' : 'px-2.5 py-2'
            }`}
          >
            <span className="flex items-center gap-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-200">
              <Layers className="h-3.5 w-3.5 text-amber-400" />
              {layerPanelOpen ? 'Map Layers' : 'Layers'}
            </span>
            <span className="font-mono text-[10px] text-slate-400">
              {layerPanelOpen ? 'HIDE' : 'SHOW'}
            </span>
          </button>

          {layerPanelOpen && (
            <div className="space-y-1.5 border-t border-[#1e2a3d] px-3 py-2.5">
              {LAYER_ITEMS.map((item) => {
                const enabled = layers[item.key];
                const isTerrain = item.key === 'terrain';
                return (
                  <div key={item.key} className="space-y-1">
                    <label className="flex cursor-pointer items-center justify-between rounded px-1.5 py-1 text-xs hover:bg-slate-800/60">
                      <span className="flex items-center gap-2 text-slate-200">
                        <span className={`h-2 w-2 rounded-full ${item.accent}`} />
                        <span>{item.label}</span>
                      </span>
                      <input
                        type="checkbox"
                        checked={enabled}
                        onChange={() => toggleLayer(item.key)}
                        className="h-3.5 w-3.5 accent-amber-400"
                      />
                    </label>
                    {isTerrain && enabled && (
                      <div className="space-y-1 px-1.5 pb-1">
                        <div className="flex items-center justify-between font-mono text-[10px] text-slate-400">
                          <span>Opacity</span>
                          <span className="cad-num">{Math.round(terrainOpacity * 100)}%</span>
                        </div>
                        <input
                          type="range"
                          min={0}
                          max={1}
                          step={0.05}
                          value={terrainOpacity}
                          onChange={(e) => setTerrainOpacity(Number(e.target.value))}
                          className="w-full accent-amber-400"
                        />
                      </div>
                    )}
                  </div>
                );
              })}

              <div className="space-y-1.5 border-t border-[#1e2a3d] pt-2">
                <div className="flex items-center gap-1.5 px-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                  <Tag className="h-3 w-3 text-slate-400" />
                  <span>Factory Labels</span>
                </div>
                <div className="grid grid-cols-2 gap-1 rounded border border-[#243349] bg-[#0a1019] p-0.5 font-mono text-[10px]">
                  <button
                    type="button"
                    onClick={() => setFactoryLabelMode('icons')}
                    className={`rounded py-1 transition ${
                      factoryLabelMode === 'icons'
                        ? 'bg-sky-500/20 font-semibold text-sky-200'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    Icons
                  </button>
                  <button
                    type="button"
                    onClick={() => setFactoryLabelMode('icons_names')}
                    className={`rounded py-1 transition ${
                      factoryLabelMode === 'icons_names'
                        ? 'bg-sky-500/20 font-semibold text-sky-200'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    Icons + Names
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Active route pulse pill */}
        {highlightedRoutePolyline && highlightedRoutePolyline.length >= 2 && (
          <div className="cad-panel flex items-center justify-between gap-2 rounded-md border-amber-500/40 px-3 py-1.5 text-xs">
            <span className="flex items-center gap-1.5 truncate font-mono text-[11px] text-amber-300">
              <span className="h-2 w-2 animate-pulse rounded-full bg-amber-400" />
              Route: {highlightedRouteLabel ?? 'Selected Train'}
            </span>
            <button
              type="button"
              onClick={() => setHighlightedRoute(null)}
              className="text-slate-400 hover:text-slate-200"
              title="Clear route highlight"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Bottom-Left Interactive Efficiency Legend, Camera Controls, Compass, Scale Bar & World Coordinates */}
      <div
        className={`absolute bottom-3 left-3 z-20 flex flex-col items-start gap-2 pb-[env(safe-area-inset-bottom)] ${
          selectedFactoryId
            ? 'max-w-[calc(100%-24px)] md:max-w-[calc(100%-454px)]'
            : 'max-w-[calc(100%-24px)]'
        }`}
      >
        {layers.factories &&
          EFFICIENCY_BANDS.some(
            (band) => (effBandCounts[band.key] ?? 0) > 0 || selectedEffBand === band.key,
          ) && (
          <div
            className="cad-panel flex flex-wrap items-center gap-1 rounded-md px-2 py-1 shadow-lg"
            role="group"
            aria-label="Factory efficiency color legend"
          >
            <span className="mr-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider text-slate-400">
              Eff
            </span>
            {EFFICIENCY_BANDS.filter(
              (band) => (effBandCounts[band.key] ?? 0) > 0 || selectedEffBand === band.key,
            ).map((band) => {
              const count = effBandCounts[band.key] ?? 0;
              const isActive = selectedEffBand === band.key;
              return (
                <button
                  key={band.key}
                  type="button"
                  onClick={() =>
                    setSelectedEffBand((prev) => (prev === band.key ? null : band.key))
                  }
                  title={`${band.label}: ${count} ${count === 1 ? 'factory' : 'factories'} (click to spotlight)`}
                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] transition ${
                    isActive
                      ? 'border-slate-200/80 bg-slate-800/95 font-semibold text-white shadow-sm'
                      : selectedEffBand
                        ? 'border-transparent bg-transparent text-slate-400 opacity-60 hover:border-slate-700 hover:bg-slate-800/60 hover:opacity-100'
                        : 'border-transparent bg-transparent text-slate-300 hover:border-slate-700 hover:bg-slate-800/60 hover:text-white'
                  }`}
                >
                  <span
                    className={`h-2 w-2 shrink-0 rounded-full ${
                      band.dashed ? 'border border-dashed border-sky-200/90' : ''
                    }`}
                    style={{ backgroundColor: band.hex }}
                  />
                  <span>{band.shortLabel}</span>
                  <span className="cad-num text-[9px] text-slate-400">{count}</span>
                </button>
              );
            })}
            {selectedEffBand && (
              <button
                type="button"
                onClick={() => setSelectedEffBand(null)}
                className="ml-0.5 inline-flex items-center gap-0.5 rounded border border-slate-600/70 bg-slate-800/80 px-1.5 py-0.5 font-mono text-[9px] text-slate-200 hover:border-slate-400 hover:text-white"
                title="Clear efficiency spotlight (Esc)"
              >
                <X className="h-2.5 w-2.5" />
                Clear
              </button>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-end gap-2">
          <div className="cad-panel flex items-center gap-1 rounded-md p-1 shadow-lg">
            <button
              type="button"
              onClick={() => zoomBy(1.4)}
              className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
              title="Zoom in"
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => zoomBy(1 / 1.4)}
              className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
              title="Zoom out"
            >
              <Minus className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => fitToWorld(true)}
              className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
              title="Fit world bounds"
            >
              <Maximize2 className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => animateCameraTo(0, 0, 0.25)}
              className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
              title="Center on world origin (0, 0)"
            >
              <Crosshair className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="cad-panel flex items-center gap-3 rounded-md px-3 py-1.5 font-mono text-[11px] text-slate-300 shadow-lg">
            <span className="flex items-center gap-1 text-amber-300" title="North is up (Unreal -Y)">
              <Compass className="h-3.5 w-3.5" />
              N
            </span>
            <div className="flex items-center gap-2">
              <div
                className="h-1.5 border-b border-l border-r border-slate-400"
                style={{ width: `${Math.max(32, Math.min(140, Math.round(scaleBar.pixels)))}px` }}
              />
              <span className="cad-num text-[10px] text-slate-400">{scaleBar.label}</span>
            </div>
            {cursorWorld && (
              <span className="cad-num border-l border-[#1e2a3d] pl-2.5 text-[10px] text-slate-400">
                X {Math.round(cursorWorld.x)}m, Y {Math.round(cursorWorld.y)}m
              </span>
            )}
          </div>
        </div>
      </div>

      {/* Selected Train or Station quick-card (bottom-right) */}
      {(selectedTrain || selectedStation) && !selectedFactoryId && (
        <div className="cad-panel absolute bottom-3 right-3 z-20 w-80 rounded-lg p-3.5 shadow-2xl">
          {selectedTrain && (
            <div className="space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-center gap-2">
                  <TrainFront className="h-4 w-4 text-sky-400" />
                  <div>
                    <div className="text-xs font-semibold text-slate-100">{selectedTrain.name}</div>
                    <div className="font-mono text-[10px] text-slate-400">
                      Consist {selectedTrain.consist}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedTrainId(null)}
                  className="text-slate-400 hover:text-slate-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <div className="grid grid-cols-2 gap-2 font-mono text-[11px]">
                <div className="cad-surface rounded px-2 py-1.5">
                  <div className="text-[10px] text-slate-400">Speed</div>
                  <div className="cad-num text-slate-100">
                    {formatNumber(selectedTrain.speed_m_s, 1)} m/s
                  </div>
                </div>
                <div className="cad-surface rounded px-2 py-1.5">
                  <div className="text-[10px] text-slate-400">Issues</div>
                  <div
                    className={`cad-num ${
                      selectedTrain.issue_count > 0 ? 'text-amber-300' : 'text-emerald-300'
                    }`}
                  >
                    {selectedTrain.issue_count}
                  </div>
                </div>
              </div>
              {selectedTrain.next_station_name && (
                <div className="text-[11px] text-slate-300">
                  Next: <span className="font-mono text-slate-100">{selectedTrain.next_station_name}</span>
                </div>
              )}
              <div className="flex flex-wrap items-center gap-1.5">
                {selectedTrain.is_docked && (
                  <span className="rounded border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.5 font-mono text-[10px] text-sky-300">
                    DOCKED
                  </span>
                )}
                {selectedTrain.is_derailed && (
                  <span className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] text-rose-300">
                    DERAILED
                  </span>
                )}
                {selectedTrain.stalled_inferred && (
                  <InferredBadge label="stalled (inferred)" />
                )}
              </div>
              {trainsViewRegistered && (
                <button
                  type="button"
                  onClick={() => setActiveView('trains')}
                  className="w-full rounded border border-amber-500/40 bg-amber-500/15 px-2.5 py-1.5 font-mono text-xs text-amber-200 hover:bg-amber-500/25"
                >
                  Inspect Train & Timetable
                </button>
              )}
            </div>
          )}

          {selectedStation && (
            <div className="space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex items-center gap-1.5">
                    <MapPin className="h-3.5 w-3.5 shrink-0 text-indigo-400" />
                    <StationPill
                      station={selectedStation}
                      size="sm"
                      showRawSubtitle
                    />
                  </div>
                  <div className="font-mono text-[10px] text-slate-400">
                    {selectedStation.platform_count} platforms, heading{' '}
                    {Math.round(selectedStation.heading_deg)} deg
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedStationId(null)}
                  className="shrink-0 text-slate-400 hover:text-slate-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {selectedStation.is_docked && (
                  <span className="rounded border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.5 font-mono text-[10px] text-sky-300">
                    TRAIN DOCKED
                  </span>
                )}
                {selectedStation.direction_mismatch && (
                  <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                    DIRECTION MISMATCH
                  </span>
                )}
                {selectedStation.direction_ambiguous && (
                  <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                    DIRECTION AMBIGUOUS
                  </span>
                )}
              </div>
              {getStationVisitingTrains(selectedStation).length > 0 && (
                <div className="space-y-1 border-t border-[#1e2a3d] pt-2">
                  <div className="font-mono text-[9px] uppercase tracking-wider text-slate-500">
                    Visiting Trains
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {getStationVisitingTrains(selectedStation).map((vt) => (
                      <button
                        key={vt.train_id}
                        type="button"
                        onClick={() => {
                          setSelectedTrainId(vt.train_id);
                          if (trainsViewRegistered) setActiveView('trains');
                        }}
                        className="inline-flex items-center gap-1 rounded border border-sky-500/35 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-200 hover:bg-sky-500/20"
                      >
                        <TrainFront className="h-2.5 w-2.5" />
                        {vt.train_name}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Hover Telemetry Tooltip */}
      {hovered && (() => {
        const isWideTooltip =
          hovered.entity.kind === 'factory' ||
          hovered.entity.kind === 'flow_arc' ||
          hovered.entity.kind === 'missing_switch';
        const estWidth =
          hovered.entity.kind === 'missing_switch'
            ? 304
            : hovered.entity.kind === 'factory'
              ? 308
              : isWideTooltip
                ? 284
                : 256;
        let estHeight = 190;
        if (hovered.entity.kind === 'factory') {
          const fac: HoverFactoryFootprint = hovered.entity.data;
          const missingCount = Math.min(3, (fac.missing_inputs ?? []).length);
          const blockedCount = Math.min(2, (fac.blocked_outputs ?? []).length);
          const outputCount = Math.min(3, (fac.primary_outputs ?? []).length);
          const hasPowerPill =
            (fac.unpowered_machines ?? 0) > 0 || (fac.paused_machines ?? 0) > 0;
          estHeight =
            140 +
            (outputCount > 0 ? 22 + outputCount * 18 : 0) +
            (missingCount > 0 ? 34 + missingCount * 54 : 0) +
            (blockedCount > 0 ? 30 + blockedCount * 22 : 0) +
            (hasPowerPill ? 30 : 0);
        } else if (hovered.entity.kind === 'flow_arc') {
          const arc = hovered.entity.data;
          const hasStations = Boolean(arc.sourceStationName || arc.targetStationName);
          estHeight = 128 + (hasStations ? 20 : 0) + Math.min(8, arc.items.length) * 20;
        } else if (hovered.entity.kind === 'missing_switch') {
          const sw = hovered.entity.data;
          const hasTrains =
            (sw.trapped_train_names ?? []).length > 0 ||
            (sw.actively_targeting_train_names ?? []).length > 0;
          const hasFactories = (sw.starved_factory_names ?? []).length > 0;
          estHeight = 230 + (hasTrains ? 36 : 0) + (hasFactories ? 36 : 0);
        }
        const clampedDrawerW = Math.min(
          factoryDrawerWidth,
          Math.max(280, typeof window !== 'undefined' ? window.innerWidth - 80 : factoryDrawerWidth),
        );
        const drawerInset =
          selectedFactoryId && sizeRef.current.width > 520 ? clampedDrawerW + 6 : 0;
        const effectiveViewW = Math.max(280, sizeRef.current.width - drawerInset);
        const initialPos = clampTooltipPosition(
          hovered.clientX,
          hovered.clientY,
          estWidth,
          estHeight,
          effectiveViewW,
          sizeRef.current.height,
        );
        return (
          <div
            ref={tooltipRef}
            className={`cad-panel pointer-events-none absolute z-40 max-h-[calc(100%-24px)] overflow-y-auto rounded-md p-2.5 text-xs shadow-2xl ${
              hovered.entity.kind === 'missing_switch'
                ? 'w-[304px] max-w-[316px] border-rose-500/50'
                : isWideTooltip
                  ? 'w-[284px] max-w-[296px]'
                  : 'w-64'
            }`}
            style={{
              left: initialPos.left,
              top: initialPos.top,
            }}
          >
            {hovered.entity.kind === 'missing_switch' && (() => {
              const sw = hovered.entity.data;
              const severity = normalizeSwitchSeverity(sw.severity);
              const nearbySignals = sw.nearby_signal_ids ?? [];
              const branches = sw.branches ?? [];
              const forcedBranches = branches.filter((b) => b.is_forced_default);
              const blockedBranches = branches.filter((b) => b.is_blocked);
              const forcedStations = Array.from(
                new Set(forcedBranches.flatMap((b) => b.sample_station_names ?? [])),
              );
              const cutoffStations =
                (sw.cutoff_station_names ?? []).length > 0
                  ? (sw.cutoff_station_names ?? [])
                  : Array.from(
                      new Set(blockedBranches.flatMap((b) => b.sample_station_names ?? [])),
                    );
              const trappedTrains = Array.from(
                new Set([
                  ...(sw.trapped_train_names ?? []),
                  ...(sw.actively_targeting_train_names ?? []),
                ]),
              );
              const starvedFactories = sw.starved_factory_names ?? [];

              return (
                <div className="space-y-2">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5 font-semibold text-rose-100">
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                        <span>Missing Railroad Switch</span>
                      </div>
                      {sw.region_label && (
                        <div className="mt-0.5 font-mono text-[10px] text-slate-400">
                          {sw.region_label}
                        </div>
                      )}
                    </div>
                    <SeverityBadge severity={severity} />
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                    <span className="cad-num rounded border border-[#243349] bg-[#0d1523] px-1.5 py-0.5 text-slate-300">
                      ({Math.round(sw.pos_m.x)}, {Math.round(sw.pos_m.y)})
                    </span>
                    {nearbySignals.length > 0 && (
                      <span className="rounded border border-amber-500/50 bg-amber-500/15 px-1.5 py-0.5 font-semibold text-amber-200">
                        Signal on fork
                      </span>
                    )}
                  </div>

                  <div className="space-y-1.5 border-y border-[#1e2a3d] py-1.5 font-mono text-[10px]">
                    <div className="flex items-start gap-2">
                      <span className="mt-1 h-1.5 w-4 shrink-0 rounded-full bg-amber-500" />
                      <div className="min-w-0 flex-1">
                        <span className="font-semibold text-amber-200">Branch 0 (Forced)</span>
                        {forcedStations.length > 0 && (
                          <span className="text-slate-300">
                            : -&gt; {forcedStations.slice(0, 3).join(', ')}
                            {forcedStations.length > 3 ? ` +${forcedStations.length - 3}` : ''}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="flex items-start gap-2">
                      <span className="mt-1 w-4 shrink-0 border-t-2 border-dashed border-rose-500" />
                      <div className="min-w-0 flex-1">
                        <span className="font-semibold text-rose-200">Branch 1+ (Blocked)</span>
                        {cutoffStations.length > 0 && (
                          <span className="text-rose-100/90">
                            : -&gt; {cutoffStations.slice(0, 3).join(', ')}
                            {cutoffStations.length > 3 ? ` +${cutoffStations.length - 3}` : ''}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  {trappedTrains.length > 0 && (
                    <div className="space-y-1">
                      <div className="font-mono text-[9px] uppercase tracking-wider text-slate-400">
                        Trapped Trains
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {trappedTrains.slice(0, 4).map((name) => (
                          <span
                            key={`sw-tr-${name}`}
                            className="inline-flex items-center gap-1 rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-100"
                          >
                            <TrainFront className="h-2.5 w-2.5 text-amber-300" />
                            {name}
                          </span>
                        ))}
                        {trappedTrains.length > 4 && (
                          <span className="font-mono text-[9px] text-slate-400">
                            +{trappedTrains.length - 4} more
                          </span>
                        )}
                      </div>
                    </div>
                  )}

                  {starvedFactories.length > 0 && (
                    <div className="space-y-1">
                      <div className="font-mono text-[9px] uppercase tracking-wider text-slate-400">
                        Starved Factories
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {starvedFactories.slice(0, 4).map((name) => (
                          <span
                            key={`sw-fac-${name}`}
                            className="rounded border border-rose-500/45 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] text-rose-100"
                          >
                            {name}
                          </span>
                        ))}
                        {starvedFactories.length > 4 && (
                          <span className="font-mono text-[9px] text-slate-400">
                            +{starvedFactories.length - 4} more
                          </span>
                        )}
                      </div>
                    </div>
                  )}

                  <div className="rounded border border-amber-500/30 bg-amber-950/25 px-2 py-1.5 text-[11px] leading-snug text-amber-100/95">
                    Delete the signal on the fork, rebuild both branching tracks so the switch arrow spawns, then place signals away from the split.
                  </div>
                </div>
              );
            })()}

            {hovered.entity.kind === 'flow_arc' && (() => {
              const arc = hovered.entity.data;
              const isIncoming = arc.direction === 'incoming';
              const resolvedTrainId =
                arc.transportMode === 'train' ? resolveTrainIdForArc(arc) : null;
              const modeLabel = getTransportModeLabel(arc.transportMode);
              const modeBadgeClass =
                arc.transportMode === 'pipe'
                  ? 'border-teal-400/45 bg-teal-500/15 text-teal-200'
                  : arc.transportMode === 'drone'
                    ? 'border-violet-400/45 bg-violet-500/15 text-violet-200'
                    : isIncoming
                      ? 'border-sky-400/45 bg-sky-500/15 text-sky-200'
                      : 'border-emerald-400/45 bg-emerald-500/15 text-emerald-200';
              return (
                <div className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider ${
                        isIncoming
                          ? 'border-sky-500/45 bg-sky-500/15 text-sky-200'
                          : 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                      }`}
                    >
                      <span
                        className="h-1.5 w-1.5 rounded-full"
                        style={{ backgroundColor: isIncoming ? '#38bdf8' : '#10b981' }}
                      />
                      {isIncoming ? 'Incoming Supplier' : 'Outgoing Customer'}
                    </span>
                    <span
                      className={`rounded border px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider ${modeBadgeClass}`}
                    >
                      {modeLabel}
                    </span>
                  </div>

                  {arc.transportMode === 'train' && arc.trainName && (
                    <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                      <TrainFront className="h-3.5 w-3.5 shrink-0 text-sky-300" />
                      <span className="truncate">{arc.trainName}</span>
                    </div>
                  )}

                  <div className="space-y-0.5 border-y border-[#1e2a3d] py-1.5 font-mono text-[10px]">
                    <div className="text-slate-200">
                      {arc.sourceFactoryName} -&gt; {arc.targetFactoryName}
                    </div>
                    {(arc.sourceStationName || arc.targetStationName) && (
                      <div className="text-[9.5px] text-slate-400">
                        Stations: {arc.sourceStationName ?? 'Unknown'} -&gt;{' '}
                        {arc.targetStationName ?? 'Unknown'}
                      </div>
                    )}
                  </div>

                  <div className="space-y-1">
                    <div className="font-mono text-[9px] uppercase tracking-wider text-slate-400">
                      Cargo Flow ({arc.items.length}{' '}
                      {arc.items.length === 1 ? 'item' : 'items'})
                    </div>
                    <div className="space-y-1">
                      {arc.items.map((item) => {
                        const iconCached =
                          cachedIconClasses.has(item.itemClass) ||
                          Boolean(itemIconCacheRef.current.get(item.itemClass)?.ready);
                        return (
                          <div
                            key={`${arc.id}-${item.itemClass}`}
                            className="flex items-center justify-between gap-2 font-mono text-[11px]"
                          >
                            <span className="flex min-w-0 items-center gap-1.5 text-slate-100">
                              <TooltipItemIcon
                                itemClass={item.itemClass}
                                itemName={item.itemName}
                                color={item.color}
                                isCached={iconCached}
                              />
                              <span className="truncate">{item.itemName}</span>
                            </span>
                            <span
                              className={`cad-num shrink-0 ${
                                isIncoming ? 'text-sky-300' : 'text-emerald-300'
                              }`}
                            >
                              {formatRate(item.ratePerMin, item.unit)}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  <div className="font-mono text-[10px] text-slate-400">
                    {resolvedTrainId
                      ? 'Click to inspect train'
                      : 'Click to focus peer factory'}
                  </div>
                </div>
              );
            })()}

            {hovered.entity.kind === 'factory' && (() => {
              const fac: HoverFactoryFootprint = hovered.entity.data;
              const effStyle = getEfficiencyBandStyle(
                fac.avg_efficiency,
                fac.health_status,
                fac.is_legacy,
              );
              const missingInputs: FactoryHoverBottleneckItem[] =
                (fac.missing_inputs as FactoryHoverBottleneckItem[] | undefined) ?? [];
              const blockedOutputs: FactoryHoverBottleneckItem[] =
                (fac.blocked_outputs as FactoryHoverBottleneckItem[] | undefined) ?? [];
              const unpoweredMachines = fac.unpowered_machines ?? 0;
              const pausedMachines = fac.paused_machines ?? 0;
              const hasPowerOrStandby = unpoweredMachines > 0 || pausedMachines > 0;

              return (
                <div className="space-y-1.5">
                  <div className="flex items-start justify-between gap-2">
                    <span className="font-semibold text-slate-100">{fac.name}</span>
                    <HealthBadge status={fac.health_status} compact />
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {fac.in_plan && (
                      <span className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider text-cyan-200">
                        <span className="h-1.5 w-1.5 rounded-full bg-cyan-300" />
                        IN PLAN
                      </span>
                    )}
                    {fac.is_legacy && <LegacyBadge />}
                    {(fac.inferred_flags ?? []).map((flag) => (
                      <InferredBadge key={flag} label={flag} />
                    ))}
                  </div>
                  <div className="grid grid-cols-3 gap-1.5 border-y border-[#1e2a3d] py-1.5 font-mono text-[10px]">
                    <div>
                      <div className="text-slate-400">Eff</div>
                      <div className="mt-0.5">
                        <span
                          className={`cad-num inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold leading-none ${effStyle.badgeClass}`}
                        >
                          <span
                            className="h-1.5 w-1.5 shrink-0 rounded-full"
                            style={{ backgroundColor: effStyle.hex }}
                          />
                          {formatNumber(fac.avg_efficiency, 1)}%
                        </span>
                      </div>
                    </div>
                    <div>
                      <div className="text-slate-400">Machines</div>
                      <div className="cad-num text-slate-100">
                        {fac.active_machines}/{fac.machine_count}
                      </div>
                    </div>
                    <div>
                      <div className="text-slate-400">Power</div>
                      <div className="cad-num text-sky-300">
                        {formatMw(fac.power_mw)}
                      </div>
                    </div>
                  </div>

                  {missingInputs.length > 0 && (
                    <div className="space-y-1.5 rounded border border-rose-500/30 bg-rose-950/20 px-2 py-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-rose-300">
                          <AlertTriangle className="h-3 w-3 shrink-0 text-rose-400" />
                          {missingInputs.some((i) => Boolean(i.source_badge))
                            ? 'Root Cause'
                            : 'Missing Inputs'}
                        </span>
                        {missingInputs.length > 3 && (
                          <span className="font-mono text-[9px] text-rose-300/75">
                            +{missingInputs.length - 3} more
                          </span>
                        )}
                      </div>
                      <div className="space-y-1.5">
                        {missingInputs.slice(0, 3).map((item, idx) => {
                          const unitSuffix = item.unit === 'm3/min' ? 'm3/m' : '/m';
                          const hasLivePair =
                            item.live_rate_per_min !== null &&
                            item.live_rate_per_min !== undefined &&
                            item.required_rate_per_min !== null &&
                            item.required_rate_per_min !== undefined &&
                            item.required_rate_per_min > 0;
                          const rateLabel = hasLivePair
                            ? `${Math.round(item.live_rate_per_min as number)}/${Math.round(item.required_rate_per_min as number)}${unitSuffix}`
                            : formatBottleneckDemand(item.demand_per_min, item.unit);
                          const isSloshing = Boolean(item.reason && /slosh/i.test(item.reason));
                          const iconCached =
                            cachedIconClasses.has(item.item_class) ||
                            Boolean(itemIconCacheRef.current.get(item.item_class)?.ready);
                          const badgeToneClass =
                            item.source_kind === 'unconnected' ||
                            item.source_kind === 'onsite_unpowered'
                              ? 'border-rose-500/45 bg-rose-500/15 text-rose-200'
                              : item.source_kind === 'onsite_underbuilt' ||
                                  item.source_kind === 'onsite_standby'
                                ? 'border-sky-500/45 bg-sky-500/15 text-sky-200'
                                : 'border-amber-500/45 bg-amber-500/15 text-amber-200';
                          return (
                            <div
                              key={`missing-${item.item_class}-${idx}`}
                              className={`space-y-1 ${idx > 0 ? 'border-t border-rose-500/20 pt-1.5' : ''}`}
                            >
                              <div className="flex items-center justify-between gap-1.5 font-mono text-[11px]">
                                <span className="flex min-w-0 items-center gap-1.5 text-slate-100">
                                  <TooltipItemIcon
                                    itemClass={item.item_class}
                                    itemName={item.item_name}
                                    color={item.color}
                                    isCached={iconCached}
                                  />
                                  <span className="truncate font-medium">{item.item_name}</span>
                                </span>
                                {rateLabel && (
                                  <span className="cad-num shrink-0 text-[10px] text-rose-200/90">
                                    {rateLabel}
                                  </span>
                                )}
                              </div>
                              <div className="flex flex-wrap items-center gap-1 pl-5">
                                {item.source_badge ? (
                                  <span
                                    className={`rounded border px-1.5 py-0.5 font-mono text-[9px] font-semibold leading-none ${badgeToneClass}`}
                                  >
                                    {item.source_badge}
                                  </span>
                                ) : (
                                  <>
                                    <span className="rounded border border-rose-500/35 bg-rose-500/15 px-1 py-0.5 font-mono text-[9px] leading-none text-rose-200">
                                      {item.affected_machines}/{item.total_recipe_machines} starved
                                    </span>
                                    {isSloshing && (
                                      <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1 py-0.5 font-mono text-[9px] font-medium leading-none text-amber-300">
                                        pipe sloshing
                                      </span>
                                    )}
                                  </>
                                )}
                              </div>
                              {item.causal_chain && (
                                <div className="pl-5 text-[10px] leading-snug text-slate-300/90">
                                  {item.causal_chain}
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {blockedOutputs.length > 0 && (
                    <div className="space-y-1 rounded border border-amber-500/30 bg-amber-950/20 px-2 py-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-amber-300">
                          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400" />
                          Backed Up Output
                        </span>
                        {blockedOutputs.length > 2 && (
                          <span className="font-mono text-[9px] text-amber-300/75">
                            +{blockedOutputs.length - 2} more
                          </span>
                        )}
                      </div>
                      <div className="space-y-1">
                        {blockedOutputs.slice(0, 2).map((item, idx) => {
                          const iconCached =
                            cachedIconClasses.has(item.item_class) ||
                            Boolean(itemIconCacheRef.current.get(item.item_class)?.ready);
                          return (
                            <div
                              key={`blocked-${item.item_class}-${idx}`}
                              className="flex items-center justify-between gap-1.5 font-mono text-[11px]"
                            >
                              <span className="flex min-w-0 items-center gap-1.5 text-slate-100">
                                <TooltipItemIcon
                                  itemClass={item.item_class}
                                  itemName={item.item_name}
                                  color={item.color}
                                  isCached={iconCached}
                                />
                                <span className="truncate">{item.item_name}</span>
                              </span>
                              <span className="shrink-0 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[9px] leading-none text-amber-200">
                                {item.affected_machines}/{item.total_recipe_machines} full
                              </span>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {hasPowerOrStandby && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {unpoweredMachines > 0 && (
                        <span className="rounded border border-rose-500/45 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium text-rose-200">
                          Unpowered: {unpoweredMachines}{' '}
                          {unpoweredMachines === 1 ? 'machine' : 'machines'}
                        </span>
                      )}
                      {pausedMachines > 0 && (
                        <span className="rounded border border-slate-500/40 bg-slate-600/20 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                          Standby: {pausedMachines}{' '}
                          {pausedMachines === 1 ? 'machine' : 'machines'}
                        </span>
                      )}
                    </div>
                  )}

                  {(fac.primary_outputs ?? []).length > 0 && (
                    <div className="space-y-0.5">
                      <div className="font-mono text-[10px] uppercase text-slate-400">Outputs</div>
                      {(fac.primary_outputs ?? []).slice(0, 3).map((out) => (
                        <div
                          key={out.item_class}
                          className="flex items-center justify-between gap-2 font-mono text-[11px]"
                        >
                          <span className="flex items-center gap-1.5 truncate text-slate-200">
                            <span
                              className="h-2 w-2 shrink-0 rounded-full"
                              style={{ backgroundColor: out.color }}
                            />
                            <span className="truncate">{out.display_name}</span>
                          </span>
                          <span className="cad-num shrink-0 text-emerald-300">
                            {formatRate(out.rate_per_min, out.unit)}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                  <div className="font-mono text-[10px] text-slate-400">
                    Click to inspect factory
                  </div>
                </div>
              );
            })()}

          {hovered.entity.kind === 'train' && (
            <div className="space-y-1">
              <div className="font-semibold text-slate-100">{hovered.entity.data.name}</div>
              <div className="font-mono text-[11px] text-slate-300">
                {hovered.entity.data.consist} | {formatNumber(hovered.entity.data.speed_m_s, 1)} m/s
              </div>
              {hovered.entity.data.next_station_name && (
                <div className="text-[11px] text-slate-400">
                  Next: {hovered.entity.data.next_station_name}
                </div>
              )}
              {hovered.entity.data.stalled_inferred && <InferredBadge label="stalled" />}
            </div>
          )}

          {hovered.entity.kind === 'station' && (() => {
            const st = hovered.entity.data;
            const rawName = getStationRawName(st);
            const dir = getStationDirection(st);
            const dirStyle = getDirectionStyle(dir);
            const bays = getStationBayStrip(st);
            return (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between gap-1.5">
                  <span className={`rounded border px-1.5 py-0.5 font-mono text-[9px] font-bold uppercase ${dirStyle.badgeClass}`}>
                    {dirStyle.tag}
                  </span>
                  <span className="font-mono text-[10px] text-slate-400">
                    {dirStyle.longLabel}
                  </span>
                </div>
                <div className="font-semibold text-slate-100">{rawName}</div>
                {st.parent_factory_name && (
                  <div className="font-mono text-[10px] text-amber-300">
                    Factory: {st.parent_factory_name}
                  </div>
                )}
                {st.direction_mismatch && (
                  <div className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
                    Name arrow hint conflicts with physical bay mode
                  </div>
                )}
                {bays.length > 0 && (
                  <div className="space-y-1 border-t border-[#1e2a3d] pt-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[9px] uppercase text-slate-400">Bays</span>
                      <StationBayStripChips bays={bays} size="sm" />
                    </div>
                    <div className="space-y-0.5 font-mono text-[10px] text-slate-300">
                      {bays.slice(0, 4).map((b) => (
                        <div key={`tip-bay-${b.bay_index}`} className="flex items-center justify-between gap-2">
                          <span className="truncate">
                            B{b.bay_index} {b.mode.toUpperCase()}: {b.item_name ?? (b.kind === 'empty' ? 'Empty' : 'None')}
                          </span>
                          <span className="cad-num shrink-0 text-slate-400">
                            {Math.round(b.fill_pct)}%
                          </span>
                        </div>
                      ))}
                      {bays.length > 4 && (
                        <div className="text-[9px] text-slate-500">+{bays.length - 4} more bays</div>
                      )}
                    </div>
                  </div>
                )}
                <div className="font-mono text-[10px] text-slate-400">
                  {st.platform_count} platforms | {st.is_docked ? 'Docked' : 'Clear'}
                </div>
              </div>
            );
          })()}

          {hovered.entity.kind === 'signal' && (
            <div className="space-y-1">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-100">
                  {hovered.entity.data.is_path_signal ? 'Path Signal' : 'Block Signal'}
                </span>
                {hovered.entity.data.inferred && <InferredBadge />}
              </div>
              <div className="font-mono text-[11px] text-slate-300">
                Aspect: {hovered.entity.data.aspect} | Heading{' '}
                {Math.round(hovered.entity.data.heading_deg)} deg
              </div>
              {hovered.entity.data.is_bidirectional && (
                <div className="font-mono text-[10px] text-cyan-300">Bidirectional pair</div>
              )}
            </div>
          )}

          {hovered.entity.kind === 'power' && (
            <div className="space-y-1">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-slate-100">
                  Power Circuit #{hovered.entity.data.circuit_id}
                </span>
                {hovered.entity.data.deficit_inferred && <InferredBadge label="deficit" />}
              </div>
              <div className="cad-num text-[11px] text-slate-300">
                {formatMw(hovered.entity.data.consumption_mw)} /{' '}
                {formatMw(hovered.entity.data.capacity_mw)}
              </div>
            </div>
          )}

          {hovered.entity.kind === 'resource' && (() => {
            const res = hovered.entity.data;
            const resLower = (res.resource_name ?? '').toLowerCase();
            const isFluidRes =
              res.resource_class === 'Desc_LiquidOil_C' ||
              res.resource_class === 'Desc_Water_C' ||
              res.resource_class === 'Desc_NitrogenGas_C' ||
              resLower.includes('crude oil') ||
              resLower.includes('nitrogen gas') ||
              resLower === 'water';
            return (
              <div className="space-y-1">
                <div className="font-semibold text-slate-100">
                  {res.resource_name}
                </div>
                <div className="font-mono text-[11px] text-slate-300">
                  Purity: {res.purity} |{' '}
                  {res.is_tapped
                    ? `${formatNumber(res.extraction_rate_per_min, 1)}${isFluidRes ? ' m3/min' : '/min'}`
                    : 'Untapped'}
                </div>
              </div>
            );
          })()}
          </div>
        );
      })()}

      {/* Non-intrusive empty-state banner when Plan Only has no matched factories */}
      {!loading && !error && worldMap && planOnly && visibleFactories.length === 0 && (
        <div className="absolute left-1/2 top-4 z-20 w-[calc(100%-2rem)] max-w-lg -translate-x-1/2">
          <div className="cad-panel rounded-lg border-cyan-500/40 bg-[#0b111c]/95 p-3.5 shadow-2xl backdrop-blur">
            <div className="flex items-start justify-between gap-3">
              <div className="space-y-1.5">
                <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase tracking-wider text-cyan-200">
                  <span className="h-2 w-2 rounded-full bg-cyan-400" />
                  No Factories Linked to Active Plan
                </div>
                <p className="text-xs leading-relaxed text-slate-300">
                  Link factories to your plan by setting a Linked Plan ID in the Factory Drawer,
                  uploading <code className="font-mono text-cyan-200">factory-plan.v1.json</code>{' '}
                  in Settings, or asking your Antigravity planner agent to assign them via MCP{' '}
                  <code className="font-mono text-cyan-200">set_factory_override</code>.
                </p>
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setViewScope('active')}
                    className="inline-flex items-center gap-1.5 rounded border border-amber-500/45 bg-amber-500/20 px-2.5 py-1 font-mono text-[11px] font-semibold text-amber-200 transition hover:bg-amber-500/30"
                  >
                    Switch Back to Active
                  </button>
                  <button
                    type="button"
                    onClick={() => setActiveView('settings')}
                    className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#101826] px-2.5 py-1 font-mono text-[11px] text-slate-300 transition hover:border-cyan-500/45 hover:text-cyan-200"
                  >
                    Upload Plan in Settings
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Loading & Error states */}
      {loading && !worldMap && (
        <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center">
          <div className="cad-panel flex items-center gap-2.5 rounded-lg px-4 py-2.5 font-mono text-xs text-slate-300">
            <RefreshCw className="h-3.5 w-3.5 animate-spin text-amber-400" />
            Loading spatial world telemetry...
          </div>
        </div>
      )}

      {error && !worldMap && (
        <div className="absolute inset-0 z-10 flex items-center justify-center p-6">
          <div className="cad-panel max-w-md space-y-3 rounded-lg p-5 text-center">
            <div className="font-mono text-xs font-semibold uppercase tracking-wider text-amber-300">
              World Map Telemetry Unavailable
            </div>
            <p className="text-xs text-slate-400">{error}</p>
            <button
              type="button"
              onClick={() => fetchWorldMap()}
              className="inline-flex items-center gap-1.5 rounded border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 font-mono text-xs text-amber-200 hover:bg-amber-500/25"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Retry Connection
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
