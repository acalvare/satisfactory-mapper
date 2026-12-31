import type { StateCreator } from 'zustand';
import type { ViewId } from '../../views/registry';

export interface MapLayerVisibility {
  terrain: boolean;
  railTracks: boolean;
  railSignals: boolean;
  trafficHeatmap: boolean;
  trains: boolean;
  stations: boolean;
  factories: boolean;
  powerCircuits: boolean;
  resourceNodes: boolean;
}

export interface MapSlice {
  activeView: ViewId;
  hideLegacy: boolean;
  selectedFactoryId: string | null;
  selectedTrainId: string | null;
  selectedStationId: string | null;
  alertDrawerOpen: boolean;
  terrainOpacity: number;
  layers: MapLayerVisibility;
  setActiveView: (view: ViewId) => void;
  setHideLegacy: (hide: boolean) => void;
  setSelectedFactoryId: (id: string | null) => void;
  setSelectedTrainId: (id: string | null) => void;
  setSelectedStationId: (id: string | null) => void;
  setAlertDrawerOpen: (open: boolean) => void;
  setTerrainOpacity: (opacity: number) => void;
  toggleLayer: (layer: keyof MapLayerVisibility) => void;
}

export const createMapSlice: StateCreator<MapSlice, [], [], MapSlice> = (set) => ({
  activeView: 'map',
  hideLegacy: true,
  selectedFactoryId: null,
  selectedTrainId: null,
  selectedStationId: null,
  alertDrawerOpen: false,
  terrainOpacity: 0.45,
  layers: {
    terrain: false,
    railTracks: true,
    railSignals: true,
    trafficHeatmap: false,
    trains: true,
    stations: true,
    factories: true,
    powerCircuits: false,
    resourceNodes: false,
  },
  setActiveView: (activeView) => set({ activeView }),
  setHideLegacy: (hideLegacy) => set({ hideLegacy }),
  setSelectedFactoryId: (selectedFactoryId) => set({ selectedFactoryId }),
  setSelectedTrainId: (selectedTrainId) => set({ selectedTrainId }),
  setSelectedStationId: (selectedStationId) => set({ selectedStationId }),
  setAlertDrawerOpen: (alertDrawerOpen) => set({ alertDrawerOpen }),
  setTerrainOpacity: (terrainOpacity) => set({ terrainOpacity }),
  toggleLayer: (layer) =>
    set((state) => ({
      layers: {
        ...state.layers,
        [layer]: !state.layers[layer],
      },
    })),
});
