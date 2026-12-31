import type { StateCreator } from 'zustand';

export type ResourceFilterKind = 'all' | 'tapped' | 'untapped' | 'underutilized';

export interface ObsSlice {
  activeSnapshotId: number | null;
  activeSaveHash: string | null;
  includeMutedAlerts: boolean;
  balanceSearchQuery: string;
  historyFromSnapshotId: number | null;
  historyToSnapshotId: number | null;
  selectedBalanceItemClass: string | null;
  selectedPowerCircuitId: number | null;
  resourceFilterKind: ResourceFilterKind;
  resourceSearchQuery: string;
  setActiveSnapshot: (snapshotId: number | null, saveHash: string | null) => void;
  setIncludeMutedAlerts: (include: boolean) => void;
  setBalanceSearchQuery: (query: string) => void;
  setHistoryCompareIds: (fromId: number | null, toId: number | null) => void;
  setSelectedBalanceItemClass: (itemClass: string | null) => void;
  setSelectedPowerCircuitId: (circuitId: number | null) => void;
  setResourceFilterKind: (kind: ResourceFilterKind) => void;
  setResourceSearchQuery: (query: string) => void;
}

export const createObsSlice: StateCreator<ObsSlice, [], [], ObsSlice> = (set) => ({
  activeSnapshotId: null,
  activeSaveHash: null,
  includeMutedAlerts: false,
  balanceSearchQuery: '',
  historyFromSnapshotId: null,
  historyToSnapshotId: null,
  selectedBalanceItemClass: null,
  selectedPowerCircuitId: null,
  resourceFilterKind: 'all',
  resourceSearchQuery: '',
  setActiveSnapshot: (activeSnapshotId, activeSaveHash) =>
    set({ activeSnapshotId, activeSaveHash }),
  setIncludeMutedAlerts: (includeMutedAlerts) => set({ includeMutedAlerts }),
  setBalanceSearchQuery: (balanceSearchQuery) => set({ balanceSearchQuery }),
  setHistoryCompareIds: (historyFromSnapshotId, historyToSnapshotId) =>
    set({ historyFromSnapshotId, historyToSnapshotId }),
  setSelectedBalanceItemClass: (selectedBalanceItemClass) =>
    set({ selectedBalanceItemClass }),
  setSelectedPowerCircuitId: (selectedPowerCircuitId) =>
    set({ selectedPowerCircuitId }),
  setResourceFilterKind: (resourceFilterKind) => set({ resourceFilterKind }),
  setResourceSearchQuery: (resourceSearchQuery) => set({ resourceSearchQuery }),
});
