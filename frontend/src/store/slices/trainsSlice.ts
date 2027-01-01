import type { StateCreator } from 'zustand';
import type { PatchOperation, TimetableStopInput } from '../../api/client';

export type StagedPatchOperation = PatchOperation;

export interface PendingDraftTimetable {
  trainId: string;
  stops: TimetableStopInput[];
  proposalId: number;
  proposalTitle: string;
}

export interface TrainsSlice {
  stagedSourceSnapshotId: number | null;
  stagedOperations: StagedPatchOperation[];
  patchReviewOpen: boolean;
  optimizerMode: 'cyclic' | 'car_simulated';
  pendingProposalCount: number;
  pendingDraftTimetable: PendingDraftTimetable | null;
  stageOperation: (snapshotId: number, op: StagedPatchOperation) => void;
  stageOperationsBatch: (snapshotId: number, ops: StagedPatchOperation[]) => void;
  removeStagedOperation: (index: number) => void;
  clearStagedOperations: () => void;
  clearStagedQueueOnly: () => void;
  rebaseStagedSnapshot: (snapshotId: number) => void;
  setPatchReviewOpen: (open: boolean) => void;
  setOptimizerMode: (mode: 'cyclic' | 'car_simulated') => void;
  setPendingProposalCount: (count: number) => void;
  setPendingDraftTimetable: (draft: PendingDraftTimetable | null) => void;
}

function getOperationDedupeKey(op: StagedPatchOperation): string {
  switch (op.op) {
    case 'set_timetable':
      return `set_timetable:${op.train_id}`;
    case 'clone_timetable':
      return `clone_timetable:${op.target_train_id}`;
    case 'flip_platform_mode':
      return `flip_platform_mode:${op.platform_actor_id}`;
    case 'rename_train':
      return `rename_train:${op.train_id}`;
    case 'rename_station':
      return `rename_station:${op.station_id}`;
    case 'set_self_driving':
      return `set_self_driving:${op.train_id}`;
  }
}

export const createTrainsSlice: StateCreator<TrainsSlice, [], [], TrainsSlice> = (set) => ({
  stagedSourceSnapshotId: null,
  stagedOperations: [],
  patchReviewOpen: false,
  optimizerMode: 'car_simulated',
  pendingProposalCount: 0,
  pendingDraftTimetable: null,
  stageOperation: (snapshotId, op) =>
    set((state) => {
      const key = getOperationDedupeKey(op);
      const existingIdx = state.stagedOperations.findIndex(
        (item) => getOperationDedupeKey(item) === key,
      );
      const nextOps =
        existingIdx >= 0
          ? state.stagedOperations.map((item, idx) => (idx === existingIdx ? op : item))
          : [...state.stagedOperations, op];
      return {
        stagedSourceSnapshotId: state.stagedSourceSnapshotId ?? snapshotId,
        stagedOperations: nextOps,
      };
    }),
  stageOperationsBatch: (snapshotId, ops) =>
    set((state) => {
      if (ops.length === 0) return state;
      const nextOps = [...state.stagedOperations];
      for (const op of ops) {
        const key = getOperationDedupeKey(op);
        const existingIdx = nextOps.findIndex(
          (item) => getOperationDedupeKey(item) === key,
        );
        if (existingIdx >= 0) {
          nextOps[existingIdx] = op;
        } else {
          nextOps.push(op);
        }
      }
      return {
        stagedSourceSnapshotId: state.stagedSourceSnapshotId ?? snapshotId,
        stagedOperations: nextOps,
      };
    }),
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
  clearStagedQueueOnly: () =>
    set({
      stagedSourceSnapshotId: null,
      stagedOperations: [],
    }),
  rebaseStagedSnapshot: (snapshotId) =>
    set((state) => ({
      stagedSourceSnapshotId: state.stagedOperations.length > 0 ? snapshotId : null,
    })),
  setPatchReviewOpen: (patchReviewOpen) => set({ patchReviewOpen }),
  setOptimizerMode: (optimizerMode) => set({ optimizerMode }),
  setPendingProposalCount: (pendingProposalCount) =>
    set({ pendingProposalCount: Math.max(0, pendingProposalCount) }),
  setPendingDraftTimetable: (pendingDraftTimetable) => set({ pendingDraftTimetable }),
});
