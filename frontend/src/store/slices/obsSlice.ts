import type { StateCreator } from 'zustand';

export interface ObsSlice {
  activeSnapshotId: number | null;
  activeSaveHash: string | null;
  includeMutedAlerts: boolean;
  balanceSearchQuery: string;
  historyFromSnapshotId: number | null;
  historyToSnapshotId: number | null;
  setActiveSnapshot: (snapshotId: number | null, saveHash: string | null) => void;
  setIncludeMutedAlerts: (include: boolean) => void;
  setBalanceSearchQuery: (query: string) => void;
  setHistoryCompareIds: (fromId: number | null, toId: number | null) => void;
}

export const createObsSlice: StateCreator<ObsSlice, [], [], ObsSlice> = (set) => ({
  activeSnapshotId: null,
  activeSaveHash: null,
  includeMutedAlerts: false,
  balanceSearchQuery: '',
  historyFromSnapshotId: null,
  historyToSnapshotId: null,
  setActiveSnapshot: (activeSnapshotId, activeSaveHash) =>
    set({ activeSnapshotId, activeSaveHash }),
  setIncludeMutedAlerts: (includeMutedAlerts) => set({ includeMutedAlerts }),
  setBalanceSearchQuery: (balanceSearchQuery) => set({ balanceSearchQuery }),
  setHistoryCompareIds: (historyFromSnapshotId, historyToSnapshotId) =>
    set({ historyFromSnapshotId, historyToSnapshotId }),
});
