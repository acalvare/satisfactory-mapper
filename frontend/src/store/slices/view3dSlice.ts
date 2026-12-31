import type { StateCreator } from 'zustand';

export type FactoryInspectMode = '3d' | 'flow2d';

export interface View3DSlice {
  inspect3DFactoryId: string | null;
  inspectMode: FactoryInspectMode;
  activeFloorIndex: number | null;
  highlightedItemClass: string | null;
  selectedActorId3D: string | null;
  showFlowAnimation: boolean;
  openFactory3D: (factoryId: string, mode?: FactoryInspectMode) => void;
  closeFactory3D: () => void;
  setInspectMode: (mode: FactoryInspectMode) => void;
  setActiveFloorIndex: (floor: number | null) => void;
  setHighlightedItemClass: (itemClass: string | null) => void;
  setSelectedActorId3D: (actorId: string | null) => void;
  setShowFlowAnimation: (enabled: boolean) => void;
}

export const createView3DSlice: StateCreator<View3DSlice, [], [], View3DSlice> = (set) => ({
  inspect3DFactoryId: null,
  inspectMode: '3d',
  activeFloorIndex: null,
  highlightedItemClass: null,
  selectedActorId3D: null,
  showFlowAnimation: true,
  openFactory3D: (factoryId, mode = '3d') =>
    set({
      inspect3DFactoryId: factoryId,
      inspectMode: mode,
      activeFloorIndex: null,
      highlightedItemClass: null,
      selectedActorId3D: null,
    }),
  closeFactory3D: () =>
    set({
      inspect3DFactoryId: null,
      selectedActorId3D: null,
    }),
  setInspectMode: (inspectMode) => set({ inspectMode }),
  setActiveFloorIndex: (activeFloorIndex) => set({ activeFloorIndex }),
  setHighlightedItemClass: (highlightedItemClass) => set({ highlightedItemClass }),
  setSelectedActorId3D: (selectedActorId3D) => set({ selectedActorId3D }),
  setShowFlowAnimation: (showFlowAnimation) => set({ showFlowAnimation }),
});
