import type { StateCreator } from 'zustand';

export type FactoryInspectMode = '3d' | 'flow2d';
export type ColorMode3D = 'health' | 'category';
export type CameraPreset3D = 'isometric' | 'top' | 'reset';
export type LabelMode3D = 'stations_rows' | 'problems_only' | 'off';
export type LabelScale3D = 'sm' | 'md' | 'lg';
export type MacroTransportFilter = 'all' | 'train' | 'belt' | 'pipe' | 'drone';

const LABEL_MODE_3D_KEY = 'satisfactory_mapper_label_mode_3d';
const LABEL_SCALE_3D_KEY = 'satisfactory_mapper_label_scale_3d';

function loadLabelMode3D(): LabelMode3D {
  try {
    const raw = window.localStorage.getItem(LABEL_MODE_3D_KEY);
    if (raw === 'stations_rows' || raw === 'problems_only' || raw === 'off') {
      return raw;
    }
  } catch {
    // Ignore storage errors in private mode
  }
  return 'stations_rows';
}

function saveLabelMode3D(mode: LabelMode3D): void {
  try {
    window.localStorage.setItem(LABEL_MODE_3D_KEY, mode);
  } catch {
    // Ignore storage errors in private mode
  }
}

function loadLabelScale3D(): LabelScale3D {
  try {
    const raw = window.localStorage.getItem(LABEL_SCALE_3D_KEY);
    if (raw === 'sm' || raw === 'md' || raw === 'lg') {
      return raw;
    }
  } catch {
    // Ignore storage errors in private mode
  }
  return 'md';
}

function saveLabelScale3D(scale: LabelScale3D): void {
  try {
    window.localStorage.setItem(LABEL_SCALE_3D_KEY, scale);
  } catch {
    // Ignore storage errors in private mode
  }
}

export interface Selected3DEntity {
  kind: 'building' | 'spline' | 'lift';
  actorId: string;
}

export interface View3DSlice {
  inspect3DFactoryId: string | null;
  inspectMode: FactoryInspectMode;
  activeFloorIndex: number | null;
  floorRange3D: [number, number] | null;
  highlightedItemClass: string | null;
  activeFixOverlayId: string | null;
  selectedActorId3D: string | null;
  selectedEntity3D: Selected3DEntity | null;
  showFlowAnimation: boolean;
  showFloorSlabs3D: boolean;
  showStageLabels3D: boolean;
  showStationLabels3D: boolean;
  showSplitterTags3D: boolean;
  colorMode3D: ColorMode3D;
  labelMode3D: LabelMode3D;
  labelScale3D: LabelScale3D;
  hoveredTrainId3D: string | null;
  cameraPreset3D: CameraPreset3D;
  cameraPresetNonce: number;
  macroItemFilter: string | null;
  macroTransportFilter: MacroTransportFilter;
  macroShowBottlenecksOnly: boolean;
  macroSearchQuery: string;
  openFactory3D: (
    factoryId: string,
    mode?: FactoryInspectMode,
    initialHighlightItem?: string | null,
  ) => void;
  open3DWithFixOverlay: (factoryId: string, overlayId: string | null) => void;
  closeFactory3D: () => void;
  setInspectMode: (mode: FactoryInspectMode) => void;
  setActiveFloorIndex: (floor: number | null) => void;
  setFloorRange3D: (range: [number, number] | null) => void;
  setHighlightedItemClass: (itemClass: string | null) => void;
  setActiveFixOverlayId: (overlayId: string | null) => void;
  setSelectedActorId3D: (actorId: string | null) => void;
  setSelectedEntity3D: (entity: Selected3DEntity | null) => void;
  setShowFlowAnimation: (enabled: boolean) => void;
  setShowFloorSlabs3D: (enabled: boolean) => void;
  setShowStageLabels3D: (enabled: boolean) => void;
  setShowStationLabels3D: (enabled: boolean) => void;
  setShowSplitterTags3D: (enabled: boolean) => void;
  setColorMode3D: (mode: ColorMode3D) => void;
  setLabelMode3D: (mode: LabelMode3D) => void;
  setLabelScale3D: (scale: LabelScale3D) => void;
  setHoveredTrainId3D: (trainId: string | null) => void;
  triggerCameraPreset3D: (preset: CameraPreset3D) => void;
  setMacroItemFilter: (itemClass: string | null) => void;
  setMacroTransportFilter: (mode: MacroTransportFilter) => void;
  setMacroShowBottlenecksOnly: (enabled: boolean) => void;
  setMacroSearchQuery: (query: string) => void;
  resetView3DFilters: () => void;
}

export const createView3DSlice: StateCreator<View3DSlice, [], [], View3DSlice> = (set) => ({
  inspect3DFactoryId: null,
  inspectMode: '3d',
  activeFloorIndex: null,
  floorRange3D: null,
  highlightedItemClass: null,
  activeFixOverlayId: null,
  selectedActorId3D: null,
  selectedEntity3D: null,
  showFlowAnimation: true,
  showFloorSlabs3D: true,
  showStageLabels3D: true,
  showStationLabels3D: true,
  showSplitterTags3D: false,
  colorMode3D: 'health',
  labelMode3D: loadLabelMode3D(),
  labelScale3D: loadLabelScale3D(),
  hoveredTrainId3D: null,
  cameraPreset3D: 'isometric',
  cameraPresetNonce: 0,
  macroItemFilter: null,
  macroTransportFilter: 'all',
  macroShowBottlenecksOnly: false,
  macroSearchQuery: '',
  openFactory3D: (factoryId, mode = '3d', initialHighlightItem = null) =>
    set((state) => ({
      inspect3DFactoryId: factoryId,
      inspectMode: mode,
      activeFloorIndex: null,
      floorRange3D: null,
      highlightedItemClass: initialHighlightItem ?? null,
      activeFixOverlayId: null,
      selectedActorId3D: null,
      selectedEntity3D: null,
      hoveredTrainId3D: null,
      cameraPreset3D: 'isometric',
      cameraPresetNonce: state.cameraPresetNonce + 1,
    })),
  open3DWithFixOverlay: (factoryId, overlayId) =>
    set((state) => ({
      inspect3DFactoryId: factoryId,
      inspectMode: '3d',
      activeFloorIndex: null,
      floorRange3D: null,
      highlightedItemClass: null,
      activeFixOverlayId: overlayId ?? null,
      selectedActorId3D: null,
      selectedEntity3D: null,
      hoveredTrainId3D: null,
      cameraPreset3D: 'isometric',
      cameraPresetNonce: state.cameraPresetNonce + 1,
    })),
  closeFactory3D: () =>
    set({
      inspect3DFactoryId: null,
      activeFloorIndex: null,
      floorRange3D: null,
      highlightedItemClass: null,
      activeFixOverlayId: null,
      selectedActorId3D: null,
      selectedEntity3D: null,
      hoveredTrainId3D: null,
    }),
  setInspectMode: (inspectMode) => set({ inspectMode }),
  setActiveFloorIndex: (activeFloorIndex) =>
    set({
      activeFloorIndex,
      floorRange3D:
        activeFloorIndex === null ? null : [activeFloorIndex, activeFloorIndex],
    }),
  setFloorRange3D: (floorRange3D) =>
    set({
      floorRange3D,
      activeFloorIndex:
        floorRange3D && floorRange3D[0] === floorRange3D[1]
          ? floorRange3D[0]
          : null,
    }),
  setHighlightedItemClass: (highlightedItemClass) => set({ highlightedItemClass }),
  setActiveFixOverlayId: (activeFixOverlayId) => set({ activeFixOverlayId }),
  setSelectedActorId3D: (selectedActorId3D) =>
    set({
      selectedActorId3D,
      selectedEntity3D: selectedActorId3D
        ? { kind: 'building', actorId: selectedActorId3D }
        : null,
    }),
  setSelectedEntity3D: (selectedEntity3D) =>
    set({
      selectedEntity3D,
      selectedActorId3D: selectedEntity3D ? selectedEntity3D.actorId : null,
    }),
  setShowFlowAnimation: (showFlowAnimation) => set({ showFlowAnimation }),
  setShowFloorSlabs3D: (showFloorSlabs3D) => set({ showFloorSlabs3D }),
  setShowStageLabels3D: (showStageLabels3D) => set({ showStageLabels3D }),
  setShowStationLabels3D: (showStationLabels3D) => set({ showStationLabels3D }),
  setShowSplitterTags3D: (showSplitterTags3D) => set({ showSplitterTags3D }),
  setColorMode3D: (colorMode3D) => set({ colorMode3D }),
  setLabelMode3D: (labelMode3D) => {
    saveLabelMode3D(labelMode3D);
    set({ labelMode3D });
  },
  setLabelScale3D: (labelScale3D) => {
    saveLabelScale3D(labelScale3D);
    set({ labelScale3D });
  },
  setHoveredTrainId3D: (hoveredTrainId3D) => set({ hoveredTrainId3D }),
  triggerCameraPreset3D: (cameraPreset3D) =>
    set((state) => ({
      cameraPreset3D,
      cameraPresetNonce: state.cameraPresetNonce + 1,
    })),
  setMacroItemFilter: (macroItemFilter) => set({ macroItemFilter }),
  setMacroTransportFilter: (macroTransportFilter) => set({ macroTransportFilter }),
  setMacroShowBottlenecksOnly: (macroShowBottlenecksOnly) =>
    set({ macroShowBottlenecksOnly }),
  setMacroSearchQuery: (macroSearchQuery) => set({ macroSearchQuery }),
  resetView3DFilters: () =>
    set((state) => ({
      activeFloorIndex: null,
      floorRange3D: null,
      highlightedItemClass: null,
      selectedActorId3D: null,
      selectedEntity3D: null,
      hoveredTrainId3D: null,
      cameraPreset3D: 'reset',
      cameraPresetNonce: state.cameraPresetNonce + 1,
    })),
});
