import type { StateCreator } from 'zustand';
import type { components } from '../../types/api';

export type StagedPatchOperation =
  | components['schemas']['PatchOpSetTimetable']
  | components['schemas']['PatchOpCloneTimetable']
  | components['schemas']['PatchOpFlipPlatformMode']
  | components['schemas']['PatchOpRenameTrain']
  | components['schemas']['PatchOpRenameStation']
  | components['schemas']['PatchOpSetSelfDriving'];

export interface TrainsSlice {
  stagedSourceSnapshotId: number | null;
  stagedOperations: StagedPatchOperation[];
  patchReviewOpen: boolean;
  optimizerMode: 'cyclic' | 'car_simulated';
  stageOperation: (snapshotId: number, op: StagedPatchOperation) => void;
  removeStagedOperation: (index: number) => void;
  clearStagedOperations: () => void;
  setPatchReviewOpen: (open: boolean) => void;
  setOptimizerMode: (mode: 'cyclic' | 'car_simulated') => void;
}

export const createTrainsSlice: StateCreator<TrainsSlice, [], [], TrainsSlice> = (set) => ({
  stagedSourceSnapshotId: null,
  stagedOperations: [],
  patchReviewOpen: false,
  optimizerMode: 'car_simulated',
  stageOperation: (snapshotId, op) =>
    set((state) => ({
      stagedSourceSnapshotId: state.stagedSourceSnapshotId ?? snapshotId,
      stagedOperations: [...state.stagedOperations, op],
    })),
  removeStagedOperation: (index) =>
    set((state) => {
      const next = state.stagedOperations.filter((_, i) => i !== index);
      return {
        stagedOperations: next,
        stagedSourceSnapshotId: next.length === 0 ? null : state.stagedSourceSnapshotId,
      };
    }),
  clearStagedOperations: () =>
    set({
      stagedSourceSnapshotId: null,
      stagedOperations: [],
      patchReviewOpen: false,
    }),
  setPatchReviewOpen: (patchReviewOpen) => set({ patchReviewOpen }),
  setOptimizerMode: (optimizerMode) => set({ optimizerMode }),
});
