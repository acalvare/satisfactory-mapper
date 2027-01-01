import type { StateCreator } from 'zustand';
import type { ViewId } from '../../views/registry';
import type { SseConnectionStatus } from '../../api/client';

export interface MapLayerVisibility {
  terrain: boolean;
  railTracks: boolean;
  railSignals: boolean;
  trafficHeatmap: boolean;
  trains: boolean;
  stations: boolean;
  factories: boolean;
  factoryFlowLines: boolean;
  powerCircuits: boolean;
  resourceNodes: boolean;
}

export interface MapFocusTarget {
  x: number;
  y: number;
  zoom?: number;
  entityType?: 'factory' | 'train' | 'station' | 'signal' | 'resource' | 'power' | 'point';
  entityId?: string | null;
  label?: string | null;
  nonce: number;
}

export interface MapAlertCounts {
  critical: number;
  warning: number;
  info: number;
}

export type ViewScope = 'all' | 'active' | 'plan_only';

export type FactoryLabelMode = 'icons' | 'icons_names';

export interface MapSlice {
  activeView: ViewId;
  viewScope: ViewScope;
  hideLegacy: boolean;
  planOnly: boolean;
  inPlanFactoryCount: number;
  showRawStationNames: boolean;
  factoryLabelMode: FactoryLabelMode;
  factoryDrawerWidth: number;
  selectedFactoryId: string | null;
  selectedTrainId: string | null;
  selectedStationId: string | null;
  alertDrawerOpen: boolean;
  terrainOpacity: number;
  layers: MapLayerVisibility;
  mapFocusTarget: MapFocusTarget | null;
  highlightedRoutePolyline: Array<{ x: number; y: number }> | null;
  highlightedRouteLabel: string | null;
  dataVersion: number;
  sseStatus: SseConnectionStatus;
  lastSseEventAt: number | null;
  alertCounts: MapAlertCounts;
  setActiveView: (view: ViewId) => void;
  setViewScope: (scope: ViewScope) => void;
  setHideLegacy: (hide: boolean) => void;
  setInPlanFactoryCount: (count: number) => void;
  setShowRawStationNames: (show: boolean) => void;
  toggleShowRawStationNames: () => void;
  setFactoryLabelMode: (mode: FactoryLabelMode) => void;
  setFactoryDrawerWidth: (width: number) => void;
  setSelectedFactoryId: (id: string | null) => void;
  setSelectedTrainId: (id: string | null) => void;
  setSelectedStationId: (id: string | null) => void;
  setAlertDrawerOpen: (open: boolean) => void;
  setTerrainOpacity: (opacity: number) => void;
  toggleLayer: (layer: keyof MapLayerVisibility) => void;
  setLayerVisibility: (layer: keyof MapLayerVisibility, visible: boolean) => void;
  focusMapOn: (target: Omit<MapFocusTarget, 'nonce'>, switchToMap?: boolean) => void;
  clearMapFocus: () => void;
  setHighlightedRoute: (
    polyline: Array<{ x: number; y: number }> | null,
    label?: string | null,
  ) => void;
  bumpDataVersion: () => void;
  setSseStatus: (status: SseConnectionStatus, lastEventAt?: number | null) => void;
  setAlertCounts: (counts: MapAlertCounts) => void;
}

let focusNonceCounter = 0;

export const FACTORY_DRAWER_MIN_WIDTH = 280;
export const FACTORY_DRAWER_MAX_WIDTH = 560;
export const FACTORY_DRAWER_DEFAULT_WIDTH = 380;

const SHOW_RAW_STATION_NAMES_KEY = 'satisfactory_mapper_show_raw_station_names';
const VIEW_SCOPE_KEY = 'satisfactory_mapper_view_scope';
const FACTORY_LABEL_MODE_KEY = 'satisfactory_mapper_factory_label_mode';
const FACTORY_DRAWER_WIDTH_KEY = 'satmapper_drawer_width';

function clampFactoryDrawerWidth(width: number): number {
  if (!Number.isFinite(width)) return FACTORY_DRAWER_DEFAULT_WIDTH;
  return Math.max(
    FACTORY_DRAWER_MIN_WIDTH,
    Math.min(FACTORY_DRAWER_MAX_WIDTH, Math.round(width)),
  );
}

function loadFactoryDrawerWidth(): number {
  try {
    const raw = window.localStorage.getItem(FACTORY_DRAWER_WIDTH_KEY);
    if (raw !== null) {
      const parsed = Number(raw);
      if (Number.isFinite(parsed)) {
        return clampFactoryDrawerWidth(parsed);
      }
    }
  } catch {
    // Ignore storage errors in private mode
  }
  return FACTORY_DRAWER_DEFAULT_WIDTH;
}

function saveFactoryDrawerWidth(width: number): void {
  try {
    window.localStorage.setItem(FACTORY_DRAWER_WIDTH_KEY, String(width));
  } catch {
    // Ignore storage errors in private mode
  }
}

function loadFactoryLabelMode(): FactoryLabelMode {
  try {
    const raw = window.localStorage.getItem(FACTORY_LABEL_MODE_KEY);
    if (raw === 'icons' || raw === 'icons_names') {
      return raw;
    }
  } catch {
    // Ignore storage errors in private mode
  }
  return 'icons';
}

function saveFactoryLabelMode(mode: FactoryLabelMode): void {
  try {
    window.localStorage.setItem(FACTORY_LABEL_MODE_KEY, mode);
  } catch {
    // Ignore storage errors in private mode
  }
}

function loadViewScope(): ViewScope {
  try {
    const raw = window.localStorage.getItem(VIEW_SCOPE_KEY);
    if (raw === 'all' || raw === 'active' || raw === 'plan_only') {
      return raw;
    }
  } catch {
    // Ignore storage errors in private mode
  }
  return 'active';
}

function saveViewScope(scope: ViewScope): void {
  try {
    window.localStorage.setItem(VIEW_SCOPE_KEY, scope);
  } catch {
    // Ignore storage errors in private mode
  }
}

function loadShowRawStationNames(): boolean {
  try {
    return window.localStorage.getItem(SHOW_RAW_STATION_NAMES_KEY) === 'true';
  } catch {
    return false;
  }
}

function saveShowRawStationNames(value: boolean): void {
  try {
    window.localStorage.setItem(SHOW_RAW_STATION_NAMES_KEY, value ? 'true' : 'false');
  } catch {
    // Ignore storage errors in private mode
  }
}

const initialViewScope = loadViewScope();

export const createMapSlice: StateCreator<MapSlice, [], [], MapSlice> = (set) => ({
  activeView: 'map',
  viewScope: initialViewScope,
  hideLegacy: initialViewScope !== 'all',
  planOnly: initialViewScope === 'plan_only',
  inPlanFactoryCount: 0,
  showRawStationNames: loadShowRawStationNames(),
  factoryLabelMode: loadFactoryLabelMode(),
  factoryDrawerWidth: loadFactoryDrawerWidth(),
  selectedFactoryId: null,
  selectedTrainId: null,
  selectedStationId: null,
  alertDrawerOpen: false,
  terrainOpacity: 0.55,
  layers: {
    terrain: true,
    railTracks: true,
    railSignals: false,
    trafficHeatmap: false,
    trains: false,
    stations: false,
    factories: true,
    factoryFlowLines: true,
    powerCircuits: false,
    resourceNodes: false,
  },
  mapFocusTarget: null,
  highlightedRoutePolyline: null,
  highlightedRouteLabel: null,
  dataVersion: 0,
  sseStatus: 'connecting',
  lastSseEventAt: null,
  alertCounts: {
    critical: 0,
    warning: 0,
    info: 0,
  },
  setActiveView: (activeView) => set({ activeView }),
  setViewScope: (viewScope) => {
    saveViewScope(viewScope);
    set({
      viewScope,
      hideLegacy: viewScope !== 'all',
      planOnly: viewScope === 'plan_only',
    });
  },
  setHideLegacy: (hideLegacy) => {
    const viewScope: ViewScope = hideLegacy ? 'active' : 'all';
    saveViewScope(viewScope);
    set({
      viewScope,
      hideLegacy,
      planOnly: false,
    });
  },
  setInPlanFactoryCount: (inPlanFactoryCount) => set({ inPlanFactoryCount }),
  setShowRawStationNames: (showRawStationNames) => {
    saveShowRawStationNames(showRawStationNames);
    set({ showRawStationNames });
  },
  toggleShowRawStationNames: () =>
    set((state) => {
      const next = !state.showRawStationNames;
      saveShowRawStationNames(next);
      return { showRawStationNames: next };
    }),
  setFactoryLabelMode: (factoryLabelMode) => {
    saveFactoryLabelMode(factoryLabelMode);
    set({ factoryLabelMode });
  },
  setFactoryDrawerWidth: (width) => {
    const clamped = clampFactoryDrawerWidth(width);
    saveFactoryDrawerWidth(clamped);
    set({ factoryDrawerWidth: clamped });
  },
  setSelectedFactoryId: (selectedFactoryId) =>
    set((state) => ({
      selectedFactoryId,
      selectedTrainId: selectedFactoryId ? null : state.selectedTrainId,
      selectedStationId: selectedFactoryId ? null : state.selectedStationId,
    })),
  setSelectedTrainId: (selectedTrainId) =>
    set((state) => ({
      selectedTrainId,
      selectedFactoryId: selectedTrainId ? null : state.selectedFactoryId,
      selectedStationId: selectedTrainId ? null : state.selectedStationId,
      highlightedRoutePolyline: selectedTrainId ? state.highlightedRoutePolyline : null,
      highlightedRouteLabel: selectedTrainId ? state.highlightedRouteLabel : null,
    })),
  setSelectedStationId: (selectedStationId) =>
    set((state) => ({
      selectedStationId,
      selectedFactoryId: selectedStationId ? null : state.selectedFactoryId,
      selectedTrainId: selectedStationId ? null : state.selectedTrainId,
    })),
  setAlertDrawerOpen: (alertDrawerOpen) => set({ alertDrawerOpen }),
  setTerrainOpacity: (terrainOpacity) =>
    set({ terrainOpacity: Math.max(0, Math.min(1, terrainOpacity)) }),
  toggleLayer: (layer) =>
    set((state) => ({
      layers: {
        ...state.layers,
        [layer]: !state.layers[layer],
      },
    })),
  setLayerVisibility: (layer, visible) =>
    set((state) => ({
      layers: {
        ...state.layers,
        [layer]: visible,
      },
    })),
  focusMapOn: (target, switchToMap = true) => {
    focusNonceCounter += 1;
    set((state) => ({
      activeView: switchToMap ? 'map' : state.activeView,
      mapFocusTarget: {
        ...target,
        nonce: focusNonceCounter,
      },
    }));
  },
  clearMapFocus: () => set({ mapFocusTarget: null }),
  setHighlightedRoute: (highlightedRoutePolyline, highlightedRouteLabel = null) =>
    set({ highlightedRoutePolyline, highlightedRouteLabel }),
  bumpDataVersion: () => set((state) => ({ dataVersion: state.dataVersion + 1 })),
  setSseStatus: (sseStatus, lastEventAt) =>
    set((state) => ({
      sseStatus,
      lastSseEventAt: lastEventAt !== undefined ? lastEventAt : state.lastSseEventAt,
    })),
  setAlertCounts: (alertCounts) => set({ alertCounts }),
});
