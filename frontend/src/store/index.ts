import { create } from 'zustand';
import { createMapSlice, type MapSlice } from './slices/mapSlice';
import { createObsSlice, type ObsSlice } from './slices/obsSlice';
import { createTrainsSlice, type TrainsSlice } from './slices/trainsSlice';
import { createView3DSlice, type View3DSlice } from './slices/view3dSlice';

export type AppState = MapSlice & View3DSlice & TrainsSlice & ObsSlice;

export const useAppStore = create<AppState>()((...args) => ({
  ...createMapSlice(...args),
  ...createView3DSlice(...args),
  ...createTrainsSlice(...args),
  ...createObsSlice(...args),
}));

export type { MapSlice, View3DSlice, TrainsSlice, ObsSlice };
