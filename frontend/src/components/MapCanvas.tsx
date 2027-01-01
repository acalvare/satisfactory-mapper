import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Compass,
  Crosshair,
  EyeOff,
  Layers,
  MapPin,
  Maximize2,
  Minus,
  Plus,
  RefreshCw,
  Tag,
  TrainFront,
  Upload,
  X,
} from 'lucide-react';
import {
  api,
  type MapActiveTrain,
  type MapFactoryFootprint,
  type MapPowerCircuitSummary,
  type MapRailSignal,
  type MapResourceNode,
  type MapTrainStation,
  type WorldMapResponse,
} from '../api/client';
import { useAppStore } from '../store';
import type { MapLayerVisibility } from '../store/slices/mapSlice';
import { getViewById } from '../views/registry';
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
  HealthBadge,
  InferredBadge,
  LegacyBadge,
  formatMw,
  formatNumber,
  formatRate,
  getHealthStyle,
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
}

type HoverFactoryFootprint = MapFactoryFootprint & {
  missing_inputs?: FactoryHoverBottleneckItem[];
  blocked_outputs?: FactoryHoverBottleneckItem[];
  unpowered_machines?: number | null;
  paused_machines?: number | null;
};

type HoveredEntity =
  | { kind: 'factory'; data: MapFactoryFootprint }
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

const LAYER_ITEMS: Array<{ key: keyof MapLayerVisibility; label: string; accent: string }> = [
  { key: 'terrain', label: 'Terrain Backdrop', accent: 'bg-emerald-500/70' },
  { key: 'railTracks', label: 'Rail Tracks', accent: 'bg-slate-400' },
  { key: 'railSignals', label: 'Signal Directions', accent: 'bg-cyan-400' },
  { key: 'trafficHeatmap', label: 'Traffic Heatmap', accent: 'bg-amber-400' },
  { key: 'trains', label: 'Active Trains', accent: 'bg-sky-400' },
  { key: 'stations', label: 'Stations', accent: 'bg-indigo-400' },
  { key: 'factories', label: 'Factory Footprints', accent: 'bg-emerald-400' },
  { key: 'powerCircuits', label: 'Power Circuits', accent: 'bg-yellow-400' },
  { key: 'resourceNodes', label: 'Resource Nodes', accent: 'bg-purple-400' },
];

export function MapCanvas() {
  const viewScope = useAppStore((s) => s.viewScope);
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

  const [worldMap, setWorldMap] = useState<WorldMapResponse | null>(null);
  const [cachedIconClasses, setCachedIconClasses] = useState<Set<string>>(() => new Set());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [layerPanelOpen, setLayerPanelOpen] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1100 : true,
  );
  const [hovered, setHovered] = useState<{
    entity: HoveredEntity;
    clientX: number;
    clientY: number;
  } | null>(null);

  useLayoutEffect(() => {
    const el = tooltipRef.current;
    if (!hovered || !el) return;
    const { width: viewW, height: viewH } = sizeRef.current;
    const w = el.offsetWidth || 284;
    const h = el.offsetHeight || 200;
    const pos = clampTooltipPosition(hovered.clientX, hovered.clientY, w, h, viewW, viewH);
    el.style.left = `${pos.left}px`;
    el.style.top = `${pos.top}px`;
  }, [hovered]);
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

  // ResizeObserver for crisp HiDPI canvas sizing
  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;

    const updateSize = () => {
      const rect = container.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      sizeRef.current = { width: Math.max(rect.width, 1), height: Math.max(rect.height, 1) };
      canvas.width = Math.floor(rect.width * dpr);
      canvas.height = Math.floor(rect.height * dpr);
      canvas.style.width = `${rect.width}px`;
      canvas.style.height = `${rect.height}px`;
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

      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const { width, height } = sizeRef.current;
      const cam = cameraRef.current;

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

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

      // 5. Factory footprints & health badges layer (largest first so smaller factories draw on top)
      if (layers.factories) {
        for (const fac of renderOrderedFactories) {
          const style = getHealthStyle(fac.health_status);
          const isSelected = fac.factory_id === selectedFactoryId;
          const isHovered =
            hovered?.entity.kind === 'factory' &&
            hovered.entity.data.factory_id === fac.factory_id;

          ctx.save();
          if (fac.polygon_m && fac.polygon_m.length >= 3) {
            ctx.beginPath();
            fac.polygon_m.forEach((pt, idx) => {
              const px = wxToSx(pt.x);
              const py = wyToSy(pt.y);
              if (idx === 0) ctx.moveTo(px, py);
              else ctx.lineTo(px, py);
            });
            ctx.closePath();

            ctx.fillStyle = fac.is_legacy
              ? 'rgba(100, 116, 139, 0.14)'
              : isSelected || isHovered
                ? style.fillHex.replace('0.16', '0.28').replace('0.18', '0.3')
                : style.fillHex;
            ctx.fill();

            if (fac.is_legacy) {
              ctx.setLineDash([4, 4]);
            }
            ctx.strokeStyle = isSelected ? '#f8fafc' : style.hex;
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
          }

          // Deep dark circular backing (#0a1019) + subtle glow on hover/select
          ctx.save();
          if (isSelected || isHovered) {
            ctx.shadowColor = style.hex;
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
              ctx.globalAlpha = 0.2;
              ctx.fillStyle = primaryColor;
              ctx.fillRect(cx - innerR, cy - innerR, innerR * 2, innerR * 2);
              ctx.restore();

              ctx.beginPath();
              ctx.arc(cx, cy, innerR - 1, 0, Math.PI * 2);
              ctx.strokeStyle = primaryColor;
              ctx.globalAlpha = 0.55;
              ctx.lineWidth = 1;
              ctx.stroke();
              ctx.globalAlpha = 1;
            }
            const mono = deriveItemMonogram(primaryName, fac.name, isPowerPlant, 3);
            ctx.fillStyle = '#f8fafc';
            ctx.font = '700 9.5px JetBrains Mono, monospace';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(mono, cx, cy + 0.5);
          }
          ctx.restore();

          // Crisp 2.5px health-status ring
          ctx.beginPath();
          ctx.arc(cx, cy, tokenR - 1.25, 0, Math.PI * 2);
          ctx.strokeStyle = style.hex;
          ctx.lineWidth = 2.5;
          ctx.stroke();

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
          const showLabelPill =
            factoryLabelMode === 'icons_names' || cam.zoom >= 0.36 || isSelected || isHovered;

          if (showLabelPill) {
            const firstOut = fac.primary_outputs?.[0];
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

            ctx.fillStyle = style.hex;
            ctx.font = '600 9.5px JetBrains Mono, monospace';
            ctx.textAlign = 'right';
            ctx.textBaseline = 'middle';
            ctx.fillText(metricText, bx + boxW - 6, by + boxH / 2);
          } else if (showFactoryStationPill) {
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
    if (hit.kind === 'factory') {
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
                const hasTerrainImage = Boolean(worldMap?.terrain_calibration?.image_url);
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
                      <div className="space-y-1.5 px-1.5 pb-1">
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
                        <div className="flex items-center justify-between gap-2 pt-0.5">
                          <span
                            className={`truncate font-mono text-[10px] ${
                              hasTerrainImage ? 'text-sky-300' : 'text-emerald-300/90'
                            }`}
                          >
                            {hasTerrainImage ? 'Custom PNG' : 'Built-in Biome Map'}
                          </span>
                          <button
                            type="button"
                            onClick={() => setActiveView('settings')}
                            className="inline-flex shrink-0 items-center gap-1 rounded border border-[#243349] bg-[#0d1522] px-1.5 py-0.5 font-mono text-[10px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300"
                            title="Upload or calibrate a custom terrain PNG in Settings"
                          >
                            <Upload className="h-2.5 w-2.5" />
                            Upload PNG
                          </button>
                        </div>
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

              <div className="space-y-1.5 border-t border-[#1e2a3d] pt-2">
                <div className="flex items-center gap-1.5 px-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                  <EyeOff className="h-3 w-3 text-slate-400" />
                  <span>Factory Scope</span>
                </div>
                <div className="grid grid-cols-3 gap-1 rounded border border-[#243349] bg-[#0a1019] p-0.5 font-mono text-[10px]">
                  <button
                    type="button"
                    onClick={() => setViewScope('all')}
                    className={`rounded py-1 transition ${
                      viewScope === 'all'
                        ? 'bg-slate-700/70 font-semibold text-slate-100'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    All
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewScope('active')}
                    className={`rounded py-1 transition ${
                      viewScope === 'active'
                        ? 'bg-amber-500/20 font-semibold text-amber-200'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    Active
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewScope('plan_only')}
                    className={`rounded py-1 transition ${
                      viewScope === 'plan_only'
                        ? 'bg-cyan-500/20 font-semibold text-cyan-200'
                        : 'text-slate-400 hover:text-cyan-200'
                    }`}
                  >
                    Plan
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

      {/* Bottom-Left Camera Controls, Compass, Scale Bar & World Coordinates */}
      <div className="absolute bottom-3 left-3 z-20 flex flex-wrap items-end gap-2">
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
        const isFactory = hovered.entity.kind === 'factory';
        const estWidth = isFactory ? 284 : 256;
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
            (missingCount > 0 ? 32 + missingCount * 36 : 0) +
            (blockedCount > 0 ? 30 + blockedCount * 22 : 0) +
            (hasPowerPill ? 30 : 0);
        }
        const initialPos = clampTooltipPosition(
          hovered.clientX,
          hovered.clientY,
          estWidth,
          estHeight,
          sizeRef.current.width,
          sizeRef.current.height,
        );
        return (
          <div
            ref={tooltipRef}
            className={`cad-panel pointer-events-none absolute z-30 max-h-[calc(100%-24px)] overflow-y-auto rounded-md p-2.5 text-xs shadow-2xl ${
              isFactory ? 'w-[284px] max-w-[290px]' : 'w-64'
            }`}
            style={{
              left: initialPos.left,
              top: initialPos.top,
            }}
          >
            {hovered.entity.kind === 'factory' && (() => {
              const fac: HoverFactoryFootprint = hovered.entity.data;
              const missingInputs = fac.missing_inputs ?? [];
              const blockedOutputs = fac.blocked_outputs ?? [];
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
                      <div className="cad-num text-slate-100">
                        {formatNumber(fac.avg_efficiency, 1)}%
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
                    <div className="space-y-1 rounded border border-rose-500/30 bg-rose-950/20 px-2 py-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-rose-300">
                          <AlertTriangle className="h-3 w-3 shrink-0 text-rose-400" />
                          Missing Inputs
                        </span>
                        {missingInputs.length > 3 && (
                          <span className="font-mono text-[9px] text-rose-300/75">
                            +{missingInputs.length - 3} more
                          </span>
                        )}
                      </div>
                      <div className="space-y-1">
                        {missingInputs.slice(0, 3).map((item, idx) => {
                          const demandLabel = formatBottleneckDemand(
                            item.demand_per_min,
                            item.unit,
                          );
                          const isSloshing = Boolean(item.reason && /slosh/i.test(item.reason));
                          const iconCached =
                            cachedIconClasses.has(item.item_class) ||
                            Boolean(itemIconCacheRef.current.get(item.item_class)?.ready);
                          return (
                            <div key={`missing-${item.item_class}-${idx}`} className="space-y-0.5">
                              <div className="flex items-center justify-between gap-1.5 font-mono text-[11px]">
                                <span className="flex min-w-0 items-center gap-1.5 text-slate-100">
                                  <TooltipItemIcon
                                    itemClass={item.item_class}
                                    itemName={item.item_name}
                                    color={item.color}
                                    isCached={iconCached}
                                  />
                                  <span className="truncate">{item.item_name}</span>
                                </span>
                                {demandLabel && (
                                  <span className="cad-num shrink-0 text-[10px] text-rose-200/90">
                                    {demandLabel}
                                  </span>
                                )}
                              </div>
                              <div className="flex flex-wrap items-center gap-1 pl-5">
                                <span className="rounded border border-rose-500/35 bg-rose-500/15 px-1 py-0.5 font-mono text-[9px] leading-none text-rose-200">
                                  {item.affected_machines}/{item.total_recipe_machines} starved
                                </span>
                                {isSloshing && (
                                  <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1 py-0.5 font-mono text-[9px] font-medium leading-none text-amber-300">
                                    pipe sloshing
                                  </span>
                                )}
                              </div>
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

          {hovered.entity.kind === 'resource' && (
            <div className="space-y-1">
              <div className="font-semibold text-slate-100">
                {hovered.entity.data.resource_name}
              </div>
              <div className="font-mono text-[11px] text-slate-300">
                Purity: {hovered.entity.data.purity} |{' '}
                {hovered.entity.data.is_tapped
                  ? `${formatNumber(hovered.entity.data.extraction_rate_per_min, 1)}/min`
                  : 'Untapped'}
              </div>
            </div>
          )}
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
