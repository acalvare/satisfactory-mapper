import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeftRight,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Droplets,
  Edit3,
  Filter,
  Gauge,
  HelpCircle,
  Info,
  Loader2,
  Lock,
  Map as MapIcon,
  Package,
  Power,
  RefreshCw,
  RotateCcw,
  Route,
  Search,
  ShieldAlert,
  Sparkles,
  TrainFront,
  X,
} from 'lucide-react';
import {
  api,
  type FactorySummary,
  type StationDetail,
  type TrainDetail,
  type TrainSummary,
} from '../../api/client';
import { useAppStore } from '../../store';
import {
  InferredBadge,
  LegacyBadge,
  SeverityBadge,
  formatNumber,
} from '../../components/telemetry';
import {
  StationPill,
  formatCanvasStationLabel,
  type StationPillData,
} from '../../components/StationPill';
import { TimetableEditor } from './TimetableEditor';
import {
  FG_NONE_DESCRIPTOR,
  buildTrainRoutePolyline,
  classifyFilterList,
  computeThroughputMargin,
  formatDistanceKm,
  type CarCapacityDetail,
  type CatalogItemOption,
  type PlatformBayDetail,
  type SlotBayMatch,
  type TrainDiagnostic,
} from './trainUtils';

type TrainFilterKey =
  | 'alerts'
  | 'shortfall'
  | 'backtracking'
  | 'docked'
  | 'selfDrivingOff'
  | 'legacy';

type InspectorTab = 'inspector' | 'timetable' | 'stations';

function hasDiagCode(train: TrainSummary, code: TrainDiagnostic['code']): boolean {
  return (train.diagnostics ?? []).some((d) => d.code === code);
}

export function TrainsView() {
  const activeSnapshotId = useAppStore((s) => s.activeSnapshotId);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const planOnly = useAppStore((s) => s.planOnly);
  const showRawStationNames = useAppStore((s) => s.showRawStationNames);
  const selectedTrainId = useAppStore((s) => s.selectedTrainId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setHighlightedRoute = useAppStore((s) => s.setHighlightedRoute);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setLayerVisibility = useAppStore((s) => s.setLayerVisibility);
  const stagedOperations = useAppStore((s) => s.stagedOperations);
  const stageOperation = useAppStore((s) => s.stageOperation);
  const setPatchReviewOpen = useAppStore((s) => s.setPatchReviewOpen);

  const [snapshotId, setSnapshotId] = useState<number>(activeSnapshotId ?? 0);
  const [trains, setTrains] = useState<TrainSummary[]>([]);
  const [stations, setStations] = useState<StationDetail[]>([]);
  const [factories, setFactories] = useState<FactorySummary[]>([]);
  const [legacyTrainIdsFromAlerts, setLegacyTrainIdsFromAlerts] = useState<Set<string>>(
    () => new Set(),
  );
  const [catalogItems, setCatalogItems] = useState<CatalogItemOption[]>([]);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);

  const [trainDetail, setTrainDetail] = useState<TrainDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  // Left filter state
  const [searchQuery, setSearchQuery] = useState('');
  const [filters, setFilters] = useState<Record<TrainFilterKey, boolean>>({
    alerts: false,
    shortfall: false,
    backtracking: false,
    docked: false,
    selfDrivingOff: false,
    legacy: false,
  });

  // Inspector UI state
  const [fleetCollapsed, setFleetCollapsed] = useState(false);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('inspector');
  const [focusOptimizerNonce, setFocusOptimizerNonce] = useState(0);
  const [renamingTrain, setRenamingTrain] = useState(false);
  const [trainNameDraft, setTrainNameDraft] = useState('');
  const [renamingStationId, setRenamingStationId] = useState<string | null>(null);
  const [stationNameDraft, setStationNameDraft] = useState('');
  const [actionToast, setActionToast] = useState<string | null>(null);

  const notifyAction = useCallback((msg: string) => {
    setActionToast(msg);
    window.setTimeout(() => {
      setActionToast((prev) => (prev === msg ? null : prev));
    }, 3500);
  }, []);

  // Load trains, stations, factories (for legacy association), alerts, and catalog items
  const loadOverview = useCallback(
    async (signal?: AbortSignal) => {
      setListLoading(true);
      setListError(null);
      try {
        const [trainsRes, stationsRes, balanceRes, factoriesRes, alertsRes] = await Promise.all([
          api.listTrains({ hide_legacy: hideLegacy, plan_only: planOnly }, signal),
          api.listStations({ hide_legacy: hideLegacy, plan_only: planOnly }, signal).catch(() => null),
          api.getBalanceSheet({ hide_legacy: false }, signal).catch(() => null),
          api.listFactories({ hide_legacy: false }, signal).catch(() => null),
          api.getAlerts({ hide_legacy: false, include_muted: true }, signal).catch(() => null),
        ]);
        if (signal?.aborted) return;
        setSnapshotId(trainsRes.snapshot_id);
        const list = trainsRes.trains ?? [];
        setTrains(list);
        if (stationsRes?.stations) {
          setStations(stationsRes.stations);
        }
        if (factoriesRes?.factories) {
          setFactories(factoriesRes.factories);
        }
        if (alertsRes?.alerts) {
          const legacyIds = new Set<string>();
          for (const a of alertsRes.alerts) {
            if (a.is_legacy && a.entity_type === 'train' && a.entity_id) {
              legacyIds.add(a.entity_id);
            }
          }
          setLegacyTrainIdsFromAlerts(legacyIds);
        }

        // Build catalog item picker options from balance sheet + station platform inventories
        const itemMap = new Map<string, CatalogItemOption>();
        for (const row of balanceRes?.items ?? []) {
          itemMap.set(row.item_class, {
            item_class: row.item_class,
            display_name: row.display_name,
            form: row.form,
            color: row.color,
          });
        }
        for (const st of stationsRes?.stations ?? []) {
          for (const plat of st.platforms ?? []) {
            for (const inv of plat.inventory ?? []) {
              if (!itemMap.has(inv.item_class)) {
                itemMap.set(inv.item_class, {
                  item_class: inv.item_class,
                  display_name: inv.display_name,
                });
              }
            }
          }
        }
        setCatalogItems(
          Array.from(itemMap.values()).sort((a, b) =>
            a.display_name.localeCompare(b.display_name),
          ),
        );

        // Ensure a train is selected when trains exist, or clear selection when empty
        if (list.length === 0) {
          if (selectedTrainId) setSelectedTrainId(null);
        } else if (!selectedTrainId || !list.some((t) => t.train_id === selectedTrainId)) {
          setSelectedTrainId(list[0].train_id);
        }
      } catch (err: unknown) {
        if (signal?.aborted) return;
        setListError(err instanceof Error ? err.message : 'Unable to load trains telemetry.');
      } finally {
        if (!signal?.aborted) setListLoading(false);
      }
    },
    [hideLegacy, planOnly, selectedTrainId, setSelectedTrainId],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    loadOverview(ctrl.signal);
    return () => ctrl.abort();
  }, [dataVersion, hideLegacy, planOnly]);

  // Fetch detailed train telemetry whenever selection or dataVersion changes
  useEffect(() => {
    if (!selectedTrainId) {
      setTrainDetail(null);
      return;
    }
    const ctrl = new AbortController();
    setDetailLoading(true);
    setDetailError(null);
    api
      .getTrainDetail(selectedTrainId, ctrl.signal)
      .then((res) => {
        setTrainDetail(res);
        setTrainNameDraft(res.name);
        setRenamingTrain(false);
        // Enrich catalog items from vehicle inventories & capacities
        setCatalogItems((prev) => {
          const map = new Map(prev.map((i) => [i.item_class, i]));
          let changed = false;
          for (const v of res.vehicles ?? []) {
            for (const inv of v.inventory ?? []) {
              if (!map.has(inv.item_class)) {
                map.set(inv.item_class, {
                  item_class: inv.item_class,
                  display_name: inv.display_name,
                });
                changed = true;
              }
            }
          }
          for (const c of res.car_capacities ?? []) {
            if (c.item_class && !map.has(c.item_class)) {
              map.set(c.item_class, {
                item_class: c.item_class,
                display_name: c.item_name ?? c.item_class,
              });
              changed = true;
            }
          }
          return changed
            ? Array.from(map.values()).sort((a, b) => a.display_name.localeCompare(b.display_name))
            : prev;
        });
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setDetailError(err instanceof Error ? err.message : 'Unable to load train details.');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setDetailLoading(false);
      });
    return () => ctrl.abort();
  }, [selectedTrainId, dataVersion]);

  const stationsById = useMemo(() => {
    const map = new Map<string, StationDetail>();
    for (const st of stations) {
      map.set(st.station_id, st);
    }
    return map;
  }, [stations]);

  const platformsByActorId = useMemo(() => {
    const map = new Map<string, { station: StationDetail; platform: PlatformBayDetail }>();
    for (const st of stations) {
      for (const plat of st.platforms ?? []) {
        map.set(plat.actor_id, { station: st, platform: plat });
      }
    }
    return map;
  }, [stations]);

  // Identify legacy trains via legacy factories' attached/serving stations or legacy alerts
  const legacyTrainIds = useMemo(() => {
    const set = new Set<string>(legacyTrainIdsFromAlerts);
    const legacyStationIds = new Set<string>();
    const legacyStationNames = new Set<string>();
    for (const fac of factories) {
      if (fac.is_legacy) {
        for (const stId of fac.attached_station_ids ?? []) {
          legacyStationIds.add(stId.toLowerCase());
        }
        for (const stRef of fac.serving_stations ?? []) {
          const lower = stRef.toLowerCase();
          legacyStationNames.add(lower);
          const shortId = lower.includes('.') ? lower.split('.').pop() ?? lower : lower;
          legacyStationIds.add(shortId);
        }
      }
    }
    for (const st of stations) {
      if (
        legacyStationIds.has(st.station_id.toLowerCase()) ||
        legacyStationNames.has(st.name.toLowerCase()) ||
        legacyStationNames.has(st.station_id.toLowerCase()) ||
        st.name.toLowerCase().includes('legacy')
      ) {
        for (const tid of st.serving_train_ids ?? []) {
          set.add(tid);
        }
      }
    }
    for (const t of trains) {
      if (t.name.toLowerCase().includes('legacy')) {
        set.add(t.train_id);
      }
    }
    return set;
  }, [factories, stations, trains, legacyTrainIdsFromAlerts]);

  // Staged lookup maps for immediate visual feedback
  const stagedTrainRenames = useMemo(() => {
    const map = new Map<string, string>();
    for (const op of stagedOperations) {
      if (op.op === 'rename_train') map.set(op.train_id, op.new_name);
    }
    return map;
  }, [stagedOperations]);

  const stagedStationRenames = useMemo(() => {
    const map = new Map<string, string>();
    for (const op of stagedOperations) {
      if (op.op === 'rename_station') map.set(op.station_id, op.new_name);
    }
    return map;
  }, [stagedOperations]);

  const stagedSelfDriving = useMemo(() => {
    const map = new Map<string, boolean>();
    for (const op of stagedOperations) {
      if (op.op === 'set_self_driving') map.set(op.train_id, op.enabled);
    }
    return map;
  }, [stagedOperations]);

  const stagedPlatformFlips = useMemo(() => {
    const map = new Map<string, boolean>();
    for (const op of stagedOperations) {
      if (op.op === 'flip_platform_mode') map.set(op.platform_actor_id, op.target_is_load_mode);
    }
    return map;
  }, [stagedOperations]);

  const filteredTrains = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return trains.filter((t) => {
      if (filters.alerts && t.issue_count === 0) return false;
      if (filters.shortfall && !hasDiagCode(t, 'THROUGHPUT_SHORTFALL')) return false;
      if (filters.backtracking && !hasDiagCode(t, 'BACKTRACKING_LOOP')) return false;
      if (filters.docked && !t.is_docked) return false;
      if (filters.selfDrivingOff && t.self_driving_enabled) return false;
      if (filters.legacy && !legacyTrainIds.has(t.train_id)) return false;
      if (q) {
        const hay = [
          t.name,
          stagedTrainRenames.get(t.train_id) ?? '',
          t.consist,
          t.train_id,
          ...(t.diagnostics ?? []).map((d) => `${d.code} ${d.message}`),
        ]
          .join(' ')
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [trains, filters, searchQuery, legacyTrainIds, stagedTrainRenames]);

  const toggleFilter = (key: TrainFilterKey) => {
    setFilters((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const activeFilterCount = Object.values(filters).filter(Boolean).length;

  const effectiveSnapId = snapshotId || activeSnapshotId || 1;

  const handleShowRouteOnMap = () => {
    if (!trainDetail) return;
    const poly = buildTrainRoutePolyline(trainDetail, stationsById);
    setLayerVisibility('railTracks', true);
    setLayerVisibility('stations', true);
    setLayerVisibility('trains', true);
    setSelectedTrainId(trainDetail.train_id);
    if (poly.length >= 2) {
      setHighlightedRoute(poly, trainDetail.name);
    }
    focusMapOn(
      {
        x: trainDetail.pos_m.x,
        y: trainDetail.pos_m.y,
        zoom: 0.28,
        entityType: 'train',
        entityId: trainDetail.train_id,
        label: trainDetail.name,
      },
      true,
    );
  };

  const handleStageTrainRename = () => {
    if (!trainDetail) return;
    const trimmed = trainNameDraft.trim();
    if (!trimmed || trimmed === trainDetail.name) {
      setRenamingTrain(false);
      return;
    }
    stageOperation(effectiveSnapId, {
      op: 'rename_train',
      train_id: trainDetail.train_id,
      new_name: trimmed,
    });
    setRenamingTrain(false);
    notifyAction(`Staged train rename to "${trimmed}".`);
  };

  const handleStageStationRename = (stationId: string, currentName: string) => {
    const trimmed = stationNameDraft.trim();
    if (!trimmed || trimmed === currentName) {
      setRenamingStationId(null);
      return;
    }
    stageOperation(effectiveSnapId, {
      op: 'rename_station',
      station_id: stationId,
      new_name: trimmed,
    });
    setRenamingStationId(null);
    notifyAction(`Staged station rename to "${trimmed}".`);
  };

  const handleStageSelfDriving = (enabled: boolean) => {
    if (!trainDetail) return;
    stageOperation(effectiveSnapId, {
      op: 'set_self_driving',
      train_id: trainDetail.train_id,
      enabled,
    });
    notifyAction(`Staged self-driving ${enabled ? 'ON' : 'OFF'} for "${trainDetail.name}".`);
  };

  const handleStagePlatformFlip = (platform: PlatformBayDetail, currentIsLoad: boolean) => {
    if (platform.platform_kind === 'fluid') return;
    if (!platform.can_flip_safely || platform.has_docked_actor || platform.is_load_unloading) return;
    const targetIsLoad = !currentIsLoad;
    stageOperation(effectiveSnapId, {
      op: 'flip_platform_mode',
      platform_actor_id: platform.actor_id,
      target_is_load_mode: targetIsLoad,
    });
    notifyAction(
      `Staged Bay ${platform.bay_index} flip to ${targetIsLoad ? 'LOAD' : 'UNLOAD'}.`,
    );
  };

  const handleQuickFixMissingNoneFilter = (diag: TrainDiagnostic) => {
    if (!trainDetail || !trainDetail.has_timetable) return;
    const stops = [...(trainDetail.stops ?? [])];
    const targetIdx = diag.stop_index ?? -1;
    if (targetIdx < 0 || targetIdx >= stops.length) return;
    const targetStop = stops[targetIdx];
    const rule = targetStop.docking_rule_set;
    const loadList = [...(rule.load_filter_descriptors ?? [])];
    const unloadList = [...(rule.unload_filter_descriptors ?? [])];
    const msgLower = diag.message.toLowerCase();

    let nextLoad = loadList;
    let nextUnload = unloadList;
    if (msgLower.includes('unload') && classifyFilterList(unloadList) === 'all') {
      nextUnload = [FG_NONE_DESCRIPTOR];
    } else if (msgLower.includes('load') && classifyFilterList(loadList) === 'all') {
      nextLoad = [FG_NONE_DESCRIPTOR];
    } else if (classifyFilterList(unloadList) === 'all') {
      nextUnload = [FG_NONE_DESCRIPTOR];
    } else if (classifyFilterList(loadList) === 'all') {
      nextLoad = [FG_NONE_DESCRIPTOR];
    }

    const updatedStops = stops.map((s, idx) =>
      idx === targetIdx
        ? {
            ...s,
            docking_rule_set: {
              ...s.docking_rule_set,
              load_filter_descriptors: nextLoad,
              unload_filter_descriptors: nextUnload,
            },
          }
        : s,
    );
    stageOperation(effectiveSnapId, {
      op: 'set_timetable',
      train_id: trainDetail.train_id,
      stops: updatedStops,
    });
    notifyAction(`Staged skip filter fix on Stop ${targetIdx + 1}.`);
  };

  const throughputSummary = useMemo(
    () => computeThroughputMargin(trainDetail?.car_capacities),
    [trainDetail?.car_capacities],
  );

  const trainDeltaUnitSuffix = useMemo(() => {
    if (!trainDetail) return '/m';
    const caps = trainDetail.car_capacities ?? [];
    const nonEmptyCaps = caps.filter((c) => c.cargo_type !== 'empty');
    if (
      nonEmptyCaps.length > 0 &&
      nonEmptyCaps.every((c) => c.unit === 'm3' || c.cargo_type === 'fluid')
    ) {
      return ' m3/m';
    }
    const cargoVehicles = (trainDetail.vehicles ?? []).filter(
      (v) => v.vehicle_kind === 'freight_wagon' && v.cargo_type !== 'empty' && v.cargo_type !== 'na',
    );
    if (
      cargoVehicles.length > 0 &&
      cargoVehicles.every((v) => v.cargo_type === 'fluid')
    ) {
      return ' m3/m';
    }
    return '/m';
  }, [trainDetail]);

  // Check if any platform served by this train exposes raw mSmoothedLoadRate
  const servingStations = useMemo(() => {
    if (!trainDetail) return [];
    const seen = new Set<string>();
    const result: StationDetail[] = [];
    for (const stop of trainDetail.stops ?? []) {
      const st = stationsById.get(stop.station_id);
      if (st && !seen.has(st.station_id)) {
        seen.add(st.station_id);
        result.push(st);
      }
    }
    return result;
  }, [trainDetail, stationsById]);

  const smoothedRateSummary = useMemo(() => {
    const rawValues: number[] = [];
    for (const st of servingStations) {
      for (const p of st.platforms ?? []) {
        if (p.smoothed_load_rate_raw !== null && p.smoothed_load_rate_raw !== undefined) {
          rawValues.push(p.smoothed_load_rate_raw);
        }
      }
    }
    return rawValues;
  }, [servingStations]);

  const stagedSelfDriveVal = trainDetail ? stagedSelfDriving.get(trainDetail.train_id) : undefined;
  const effectiveSelfDriving =
    stagedSelfDriveVal !== undefined
      ? stagedSelfDriveVal
      : trainDetail?.self_driving_enabled ?? true;
  const stagedName = trainDetail ? stagedTrainRenames.get(trainDetail.train_id) : undefined;

  return (
    <div className="flex h-full w-full overflow-hidden bg-[#080c12] text-slate-100">
      {/* Left Filterable Train List */}
      {fleetCollapsed ? (
        <aside className="flex w-11 shrink-0 flex-col items-center gap-3 border-r border-[#1e2a3d] bg-[#0b1019] py-3">
          <button
            type="button"
            onClick={() => setFleetCollapsed(false)}
            className="rounded border border-[#1e2a3d] p-1.5 text-slate-400 hover:border-amber-500/50 hover:text-amber-200"
            title="Expand train fleet list"
          >
            <ChevronRight className="h-4 w-4" />
          </button>
          <TrainFront className="h-4 w-4 text-amber-400" />
          <span className="cad-num font-mono text-[10px] text-slate-400">
            {filteredTrains.length}
          </span>
        </aside>
      ) : (
      <aside className="flex w-64 shrink-0 flex-col border-r border-[#1e2a3d] bg-[#0b1019]">
        <div className="space-y-2.5 border-b border-[#1e2a3d] p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <TrainFront className="h-4 w-4 text-amber-400" />
              <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-100">
                Fleet ({filteredTrains.length}/{trains.length})
              </h2>
              {planOnly && (
                <span className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase text-cyan-200">
                  Plan Only
                </span>
              )}
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => loadOverview()}
                className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:border-slate-600 hover:text-slate-100"
                title="Refresh train list"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${listLoading ? 'animate-spin' : ''}`} />
              </button>
              <button
                type="button"
                onClick={() => setFleetCollapsed(true)}
                className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:border-slate-600 hover:text-slate-100"
                title="Collapse train fleet list"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search trains or routes..."
              className="w-full rounded border border-[#1e2a3d] bg-[#0e141f] py-1.5 pl-8 pr-7 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-amber-500/50 focus:outline-none"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>

          {/* Filter pills */}
          <div className="flex flex-wrap items-center gap-1">
            <Filter className="mr-0.5 h-3 w-3 text-slate-500" />
            {(
              [
                ['alerts', 'Alerts'],
                ['shortfall', 'Shortfall'],
                ['backtracking', 'Backtracking'],
                ['docked', 'Docked'],
                ['selfDrivingOff', 'Self-Drive Off'],
                ['legacy', 'Legacy'],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => toggleFilter(key)}
                className={`rounded border px-2 py-0.5 font-mono text-[10px] transition ${
                  filters[key]
                    ? 'border-amber-500/60 bg-amber-500/20 text-amber-200'
                    : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                }`}
              >
                {label}
              </button>
            ))}
            {activeFilterCount > 0 && (
              <button
                type="button"
                onClick={() =>
                  setFilters({
                    alerts: false,
                    shortfall: false,
                    backtracking: false,
                    docked: false,
                    selfDrivingOff: false,
                    legacy: false,
                  })
                }
                className="ml-1 font-mono text-[10px] text-slate-400 underline hover:text-slate-200"
              >
                Clear
              </button>
            )}
          </div>
        </div>

        {/* Train list body */}
        <div className="flex-1 divide-y divide-[#172234] overflow-y-auto">
          {listError && (
            <div className="m-3 rounded border border-rose-500/40 bg-rose-500/10 p-3 font-mono text-xs text-rose-300">
              {listError}
            </div>
          )}

          {listLoading && trains.length === 0 && (
            <div className="flex items-center gap-2 p-4 font-mono text-xs text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading rail fleet...
            </div>
          )}

          {!listLoading && filteredTrains.length === 0 && (
            <div className="p-6 text-center font-mono text-xs text-slate-500">
              No trains match the current filter criteria.
            </div>
          )}

          {filteredTrains.map((t) => {
            const isSelected = t.train_id === selectedTrainId;
            const renamed = stagedTrainRenames.get(t.train_id);
            const isLegacy = legacyTrainIds.has(t.train_id);
            return (
              <button
                key={t.train_id}
                type="button"
                onClick={() => setSelectedTrainId(t.train_id)}
                className={`w-full px-3.5 py-2.5 text-left transition ${
                  isSelected
                    ? 'border-l-2 border-l-amber-400 bg-[#141f31]'
                    : 'border-l-2 border-l-transparent hover:bg-[#0f1726]'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate text-xs font-semibold text-slate-100">
                        {renamed ?? t.name}
                      </span>
                      {renamed && (
                        <span className="rounded bg-amber-500/20 px-1 font-mono text-[9px] uppercase text-amber-300">
                          Staged
                        </span>
                      )}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-slate-400">
                      <span
                        className="rounded border border-[#24344e] bg-[#0a1019] px-1.5 py-0.5 text-cyan-300"
                        title={`${t.loco_count} Locomotive${t.loco_count === 1 ? '' : 's'}, ${t.wagon_count} Freight Car${t.wagon_count === 1 ? '' : 's'}`}
                      >
                        {t.consist}
                      </span>
                      <span className="cad-num">{t.stop_count} stops</span>
                      <span className="cad-num">{formatDistanceKm(t.loop_distance_m)}</span>
                    </div>
                  </div>

                  <div className="flex shrink-0 flex-col items-end gap-1">
                    {t.issue_count > 0 ? (
                      <span className="cad-num rounded border border-rose-500/45 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-rose-300">
                        {t.issue_count} {t.issue_count === 1 ? 'alert' : 'alerts'}
                      </span>
                    ) : (
                      <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                        OK
                      </span>
                    )}
                    <span className="cad-num text-[10px] text-slate-400">
                      {formatNumber(t.max_car_fill_pct, 0)}% fill
                    </span>
                  </div>
                </div>

                {(t.is_derailed ||
                  t.stalled_inferred ||
                  t.is_docked ||
                  !t.self_driving_enabled ||
                  isLegacy) && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-1">
                    {t.is_derailed && (
                      <span className="rounded border border-rose-500/50 bg-rose-500/20 px-1.5 py-0.5 font-mono text-[9px] uppercase text-rose-200">
                        Derailed
                      </span>
                    )}
                    {t.stalled_inferred && <InferredBadge label="stalled" />}
                    {t.is_docked && (
                      <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[9px] uppercase text-amber-300">
                        Docked
                      </span>
                    )}
                    {!t.self_driving_enabled && (
                      <span className="rounded border border-slate-500/50 bg-slate-700/30 px-1.5 py-0.5 font-mono text-[9px] uppercase text-slate-300">
                        Self-Drive Off
                      </span>
                    )}
                    {isLegacy && <LegacyBadge />}
                  </div>
                )}
              </button>
            );
          })}
        </div>
      </aside>
      )}

      {/* Right Train Inspector Pane */}
      <main className="flex flex-1 flex-col overflow-hidden">
        {actionToast && (
          <div className="flex items-center justify-between border-b border-emerald-500/35 bg-emerald-500/15 px-5 py-2 text-xs text-emerald-200">
            <span className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
              {actionToast}
            </span>
            <button
              type="button"
              onClick={() => setPatchReviewOpen(true)}
              className="font-mono text-[11px] font-semibold text-emerald-200 underline"
            >
              Review Staged Edits ({stagedOperations.length})
            </button>
          </div>
        )}

        {detailLoading && !trainDetail && (
          <div className="flex flex-1 items-center justify-center gap-2 font-mono text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-amber-400" /> Loading train telemetry...
          </div>
        )}

        {detailError && (
          <div className="m-5 rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
            {detailError}
          </div>
        )}

        {!detailLoading && !trainDetail && !detailError && (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center">
            <TrainFront className="h-8 w-8 text-slate-600" />
            <p className="text-sm text-slate-300">Select a train from the fleet list to inspect.</p>
          </div>
        )}

        {trainDetail && (
          <>
            {/* Inspector Header */}
            <header className="border-b border-[#1e2a3d] bg-[#0b1019] px-5 py-3.5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    {renamingTrain ? (
                      <div className="flex items-center gap-1.5">
                        <input
                          type="text"
                          value={trainNameDraft}
                          onChange={(e) => setTrainNameDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') handleStageTrainRename();
                            if (e.key === 'Escape') setRenamingTrain(false);
                          }}
                          autoFocus
                          className="rounded border border-amber-500/60 bg-[#080c12] px-2.5 py-1 text-sm font-semibold text-slate-100 focus:outline-none"
                        />
                        <button
                          type="button"
                          onClick={handleStageTrainRename}
                          className="inline-flex items-center gap-1 rounded border border-emerald-500/50 bg-emerald-500/20 px-2 py-1 font-mono text-xs text-emerald-200 hover:bg-emerald-500/30"
                        >
                          <Check className="h-3.5 w-3.5" /> Stage
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setTrainNameDraft(stagedName ?? trainDetail.name);
                            setRenamingTrain(false);
                          }}
                          className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    ) : (
                      <>
                        <h1 className="truncate text-base font-bold text-slate-100">
                          {stagedName ?? trainDetail.name}
                        </h1>
                        <button
                          type="button"
                          onClick={() => {
                            setTrainNameDraft(stagedName ?? trainDetail.name);
                            setRenamingTrain(true);
                          }}
                          className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:border-amber-500/50 hover:text-amber-300"
                          title="Stage inline train rename"
                        >
                          <Edit3 className="h-3.5 w-3.5" />
                        </button>
                        {stagedName && (
                          <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                            Rename staged (was "{trainDetail.name}")
                          </span>
                        )}
                      </>
                    )}

                    <span
                      className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 font-mono text-xs font-semibold text-cyan-300"
                      title={`${trainDetail.loco_count} Locomotive${trainDetail.loco_count === 1 ? '' : 's'}, ${trainDetail.wagon_count} Freight Car${trainDetail.wagon_count === 1 ? '' : 's'}`}
                    >
                      {trainDetail.consist}
                    </span>
                    {trainDetail.is_push_pull && (
                      <span
                        className="whitespace-nowrap rounded border border-indigo-500/40 bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[10px] uppercase text-indigo-300"
                        title="Push-pull consist with lead and rear locomotives"
                      >
                        Push-Pull
                      </span>
                    )}
                    {trainDetail.has_rear_loco && !trainDetail.is_push_pull && (
                      <span className="whitespace-nowrap rounded border border-slate-600/60 bg-slate-800/70 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                        Rear Loco
                      </span>
                    )}
                    {trainDetail.is_derailed && (
                      <span className="rounded border border-rose-500/60 bg-rose-500/20 px-2 py-0.5 font-mono text-[10px] font-bold uppercase text-rose-200">
                        DERAILED
                      </span>
                    )}
                    {trainDetail.stalled_inferred && (
                      <InferredBadge
                        label="stalled"
                        title="Estimated from unchanged train position and speed across saves."
                      />
                    )}
                    {trainDetail.is_docked && (
                      <span className="rounded border border-amber-500/50 bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] uppercase text-amber-200">
                        Docked at{' '}
                        {trainDetail.docked_station_id && stationsById.get(trainDetail.docked_station_id)
                          ? formatCanvasStationLabel(
                              stationsById.get(trainDetail.docked_station_id)!,
                              showRawStationNames,
                            )
                          : trainDetail.docked_station_id ?? 'Station'}
                      </span>
                    )}
                    {legacyTrainIds.has(trainDetail.train_id) && <LegacyBadge />}
                  </div>

                  <div className="mt-1 flex flex-wrap items-center gap-3 font-mono text-[11px] text-slate-400">
                    <span>
                      {trainDetail.loco_count} Loco / {trainDetail.wagon_count} Freight Cars
                    </span>
                    <span>
                      Pos: {Math.round(trainDetail.pos_m.x)}, {Math.round(trainDetail.pos_m.y)},{' '}
                      {Math.round(trainDetail.pos_m.z)}m
                    </span>
                    {!trainDetail.has_explicit_name && (
                      <span className="text-slate-500">Unnamed train (click pencil to name)</span>
                    )}
                  </div>
                </div>

                {/* Operational Controls & Map Cross-Link */}
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => handleStageSelfDriving(!effectiveSelfDriving)}
                    className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 font-mono text-xs transition ${
                      effectiveSelfDriving
                        ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25'
                        : 'border-rose-500/45 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25'
                    }`}
                    title="Click to stage toggling self-driving mode."
                  >
                    <Power className="h-3.5 w-3.5" />
                    Self-Driving: {effectiveSelfDriving ? 'ON' : 'OFF'}
                    {stagedSelfDriveVal !== undefined && (
                      <span className="rounded bg-amber-500/25 px-1 text-[9px] text-amber-200">
                        STAGED
                      </span>
                    )}
                  </button>

                  <button
                    type="button"
                    onClick={handleShowRouteOnMap}
                    className="inline-flex items-center gap-1.5 rounded border border-sky-500/50 bg-sky-500/15 px-3 py-1.5 font-mono text-xs font-medium text-sky-200 hover:bg-sky-500/25"
                  >
                    <MapIcon className="h-3.5 w-3.5" />
                    Show Route on Map
                  </button>
                </div>
              </div>

              {/* Sub-navigation tabs */}
              <div className="mt-3 flex items-center gap-1 border-t border-[#172234] pt-2.5 font-mono text-xs">
                {(
                  [
                    ['inspector', 'Alignment & Diagnostics'],
                    ['timetable', `Timetable & Optimizer (${trainDetail.stops?.length ?? 0})`],
                    ['stations', `Serving Stations (${servingStations.length})`],
                  ] as const
                ).map(([tabKey, label]) => (
                  <button
                    key={tabKey}
                    type="button"
                    onClick={() => setInspectorTab(tabKey)}
                    className={`rounded px-3 py-1.5 transition ${
                      inspectorTab === tabKey
                        ? 'border border-amber-500/45 bg-amber-500/15 text-amber-200'
                        : 'border border-transparent text-slate-400 hover:bg-slate-800/60 hover:text-slate-200'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </header>

            {/* Scrollable Inspector Body */}
            <div className="flex-1 space-y-4 overflow-y-auto p-4">
              {/* Metrics Strip (always visible in Inspector tab) */}
              {inspectorTab === 'inspector' && (
                <>
                  <section className="grid grid-cols-2 gap-3 xl:grid-cols-5">
                    <div className="cad-surface rounded p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-400">
                        Route Distance
                      </div>
                      <div className="cad-num mt-1 text-lg font-bold text-slate-100">
                        {formatDistanceKm(trainDetail.loop_distance_m)}
                      </div>
                      <div className="font-mono text-[10px] text-slate-500">
                        Track loop distance
                      </div>
                    </div>

                    <div className="cad-surface rounded p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-400">
                        Est. Loop Time
                      </div>
                      <div className="cad-num mt-1 text-lg font-bold text-cyan-300">
                        {formatNumber(trainDetail.est_loop_min, 2)} min
                      </div>
                      <div className="font-mono text-[10px] text-slate-500">
                        Includes 27s load cycles
                      </div>
                    </div>

                    <div className="cad-surface rounded p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-400">
                        Max Car Fill
                      </div>
                      <div className="cad-num mt-1 text-lg font-bold text-amber-300">
                        {formatNumber(trainDetail.max_car_fill_pct, 1)}%
                      </div>
                      <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded bg-slate-800">
                        <div
                          className={`h-full rounded ${
                            trainDetail.max_car_fill_pct >= 90
                              ? 'bg-rose-400'
                              : trainDetail.max_car_fill_pct >= 70
                                ? 'bg-amber-400'
                                : 'bg-emerald-400'
                          }`}
                          style={{
                            width: `${Math.min(100, Math.max(0, trainDetail.max_car_fill_pct))}%`,
                          }}
                        />
                      </div>
                    </div>

                    <div className="cad-surface rounded p-3">
                      <div className="flex items-center justify-between font-mono text-[10px] uppercase text-slate-400">
                        <span>Measured Transfer Rate</span>
                        <span
                          className="cursor-help text-cyan-400"
                          title="Measured from cargo inventory changes across consecutive saves."
                        >
                          <Info className="h-3 w-3" />
                        </span>
                      </div>
                      {trainDetail.total_load_delta_rate !== null ||
                      trainDetail.total_unload_delta_rate !== null ? (
                        <div className="cad-num mt-1 text-sm font-semibold text-emerald-300">
                          Load:{' '}
                          {trainDetail.total_load_delta_rate !== null &&
                          trainDetail.total_load_delta_rate !== undefined
                            ? `${formatNumber(trainDetail.total_load_delta_rate, 1)}${trainDeltaUnitSuffix}`
                            : 'n/a'}{' '}
                          | Unload:{' '}
                          {trainDetail.total_unload_delta_rate !== null &&
                          trainDetail.total_unload_delta_rate !== undefined
                            ? `${formatNumber(trainDetail.total_unload_delta_rate, 1)}${trainDeltaUnitSuffix}`
                            : 'n/a'}
                        </div>
                      ) : (
                        <div className="mt-1 text-sm font-semibold text-slate-300">
                          Needs 2+ saves
                        </div>
                      )}
                      <div className="mt-1 flex items-center gap-1.5 font-mono text-[10px] text-slate-500">
                        <span>
                          {trainDetail.total_load_delta_rate !== null ||
                          trainDetail.total_unload_delta_rate !== null
                            ? 'Across recent saves'
                            : 'Compares consecutive saves'}
                        </span>
                        {smoothedRateSummary.length > 0 && (
                          <span
                            className="inline-flex cursor-help items-center text-slate-400 hover:text-cyan-300"
                            title={`In-game transfer indicator: ${formatNumber(smoothedRateSummary[0], 2)}`}
                          >
                            <HelpCircle className="h-3 w-3" />
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="cad-surface rounded p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-400">
                        Throughput Margin
                      </div>
                      <div
                        className={`cad-num mt-1 text-lg font-bold ${
                          throughputSummary.hasShortfall
                            ? 'text-rose-300'
                            : throughputSummary.worstMarginPct !== null
                              ? 'text-emerald-300'
                              : 'text-slate-300'
                        }`}
                      >
                        {throughputSummary.worstMarginPct !== null
                          ? `${throughputSummary.worstMarginPct >= 0 ? '+' : ''}${formatNumber(
                              throughputSummary.worstMarginPct,
                              0,
                            )}%`
                          : 'No demand'}
                      </div>
                      <div className="cad-num text-[10px] text-slate-500">
                        {throughputSummary.isMixedUnits ? (
                          <>
                            Max {formatNumber(throughputSummary.solidMaxThroughput, 1)}/m +{' '}
                            {formatNumber(throughputSummary.fluidMaxThroughput, 1)} m3/m vs{' '}
                            {formatNumber(throughputSummary.solidDemand, 1)}/m +{' '}
                            {formatNumber(throughputSummary.fluidDemand, 1)} m3/m{' '}
                            {throughputSummary.maxFleetTrains > 1 ? 'share' : 'demand'}
                          </>
                        ) : (
                          <>
                            Max {formatNumber(throughputSummary.totalMaxThroughput, 1)}
                            {throughputSummary.unitSuffix} vs{' '}
                            {formatNumber(throughputSummary.totalDemand, 1)}
                            {throughputSummary.unitSuffix}{' '}
                            {throughputSummary.maxFleetTrains > 1 ? 'share' : 'demand'}
                          </>
                        )}
                      </div>
                      {throughputSummary.fleetSummaryText && (
                        <div className="cad-num mt-0.5 text-[10px] text-cyan-300/80">
                          Fleet ({throughputSummary.fleetSummaryText})
                        </div>
                      )}
                    </div>
                  </section>

                  {/* Train Cars & Station Bays Alignment Table */}
                  <section className="rounded border border-[#1e2a3d] bg-[#0b1019]">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1e2a3d] px-4 py-2.5">
                      <div>
                        <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-100">
                          Train Cars &amp; Station Bays
                        </h3>
                        <p className="font-mono text-[11px] text-slate-400">
                          How each locomotive and freight car aligns with Station Bays at every stop.
                        </p>
                      </div>
                      <div className="flex flex-wrap items-center gap-2 font-mono text-[10px]">
                        <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">
                          LOAD
                        </span>
                        <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-amber-300">
                          UNLOAD
                        </span>
                        <span className="rounded border border-rose-500/50 bg-rose-500/15 px-1.5 py-0.5 text-rose-300">
                          MISMATCH
                        </span>
                        <span className="inline-flex items-center gap-1 rounded border border-indigo-500/40 bg-indigo-500/15 px-1.5 py-0.5 text-indigo-300">
                          <RotateCcw className="h-2.5 w-2.5" /> REV
                        </span>
                      </div>
                    </div>

                    <div className="overflow-x-auto p-2.5">
                      <table className="w-full border-collapse text-left">
                        <thead>
                          <tr>
                            <th className="w-44 border border-[#1e2a3d] bg-[#0e1522] px-2 py-2 align-bottom font-mono text-[10px] uppercase text-slate-400">
                              Stop / Station Bays
                            </th>
                            {(trainDetail.vehicles ?? []).map((veh) => {
                              const cap = (trainDetail.car_capacities ?? []).find(
                                (c) => c.slot_index === veh.slot_index,
                              );
                              const isLead = veh.slot_index === 0 && veh.vehicle_kind === 'locomotive';
                              const isRearLoco =
                                veh.slot_index > 0 && veh.vehicle_kind === 'locomotive';
                              const isLoco = veh.vehicle_kind === 'locomotive';
                              const primaryInv = veh.inventory?.[0];
                              return (
                                <th
                                  key={veh.actor_id}
                                  className={`border border-[#1e2a3d] bg-[#0e1522] px-2 py-1.5 align-top ${
                                    isLoco ? 'w-24 min-w-[88px] max-w-[96px]' : 'min-w-[124px]'
                                  }`}
                                >
                                  <div className="flex items-center justify-between gap-1">
                                    <span className="font-mono text-[11px] font-bold text-slate-100">
                                      {isLoco
                                        ? isLead
                                          ? 'Lead Loco'
                                          : isRearLoco
                                            ? 'Rear Loco'
                                            : 'Loco'
                                        : `Car ${veh.slot_index}`}
                                    </span>
                                    <div className="flex items-center gap-1">
                                      {veh.is_orientation_reversed && (
                                        <span
                                          className="inline-flex items-center gap-0.5 rounded border border-indigo-500/50 bg-indigo-500/20 px-1 py-0.5 font-mono text-[9px] uppercase text-indigo-200"
                                          title="Reversed orientation"
                                        >
                                          <RotateCcw className="h-2.5 w-2.5" />
                                        </span>
                                      )}
                                      {!isLoco && (
                                        <span
                                          className={`inline-flex items-center gap-0.5 rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase ${
                                            veh.cargo_type === 'fluid'
                                              ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300'
                                              : veh.cargo_type === 'solid'
                                                ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                                                : 'border-slate-600/50 bg-slate-800/70 text-slate-400'
                                          }`}
                                        >
                                          {veh.cargo_type === 'fluid' ? (
                                            <Droplets className="h-2.5 w-2.5" />
                                          ) : (
                                            <Package className="h-2.5 w-2.5" />
                                          )}
                                          {veh.cargo_type}
                                        </span>
                                      )}
                                    </div>
                                  </div>

                                  {veh.vehicle_kind === 'freight_wagon' ? (
                                    <div className="mt-2 space-y-1">
                                      <div className="flex items-center justify-between font-mono text-[10px] text-slate-300">
                                        <span className="truncate">
                                          {primaryInv?.display_name ??
                                            cap?.item_name ??
                                            'Empty Car'}
                                        </span>
                                        <span className="cad-num ml-1 shrink-0 font-semibold text-amber-300">
                                          {formatNumber(veh.fill_pct, 0)}%
                                        </span>
                                      </div>
                                      {/* 32-stack capacity bar */}
                                      <div
                                        className="h-2 w-full overflow-hidden rounded bg-slate-800"
                                        title={`32-stack freight capacity (${
                                          veh.cargo_type === 'fluid'
                                            ? '1,600 m3 fluid'
                                            : cap
                                              ? `${formatNumber(cap.car_capacity_units, 0)} ${cap.unit} (${cap.stack_size ?? '?'} / stack)`
                                              : '32 stacks'
                                        })`}
                                      >
                                        <div
                                          className={`h-full transition-all ${
                                            veh.cargo_type === 'fluid'
                                              ? 'bg-cyan-400'
                                              : veh.fill_pct >= 90
                                                ? 'bg-rose-400'
                                                : 'bg-amber-400'
                                          }`}
                                          style={{
                                            width: `${Math.min(100, Math.max(0, veh.fill_pct))}%`,
                                          }}
                                        />
                                      </div>
                                      <div className="flex items-center justify-between font-mono text-[9px] text-slate-500">
                                        <span>
                                          {veh.cargo_type === 'fluid'
                                            ? '1,600 m3 max'
                                            : cap?.stack_size
                                              ? `${formatNumber(cap.car_capacity_units, 0)} max`
                                              : '32 stacks'}
                                        </span>
                                        {primaryInv && (
                                          <span className="cad-num text-slate-300">
                                            {formatNumber(primaryInv.quantity, 0)} {primaryInv.unit}
                                          </span>
                                        )}
                                      </div>
                                    </div>
                                  ) : (
                                    <div className="mt-1.5 font-mono text-[10px] text-slate-500">
                                      {isLead ? 'Station head' : 'Rear engine'}
                                    </div>
                                  )}
                                </th>
                              );
                            })}
                          </tr>
                        </thead>

                        <tbody>
                          {(trainDetail.bay_alignments ?? []).map((align) => {
                            const station = stationsById.get(align.station_id);
                            const stopInfo = (trainDetail.stops ?? []).find(
                              (s) => s.stop_index === align.stop_index,
                            );
                            const stagedStName = stagedStationRenames.get(align.station_id);
                            const slotByIdx = new Map<number, SlotBayMatch>(
                              (align.slots ?? []).map((s) => [s.slot_index, s]),
                            );

                            return (
                              <tr key={`align-${align.stop_index}-${align.station_id}`}>
                                <td className="border border-[#1e2a3d] bg-[#0c1320] px-2 py-2 align-top">
                                  <div className="flex items-start justify-between gap-1.5">
                                    <div className="min-w-0">
                                      <div className="flex items-center gap-1.5">
                                        <span className="cad-num rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
                                          #{align.stop_index + 1}
                                        </span>
                                        {stopInfo?.is_current_stop && (
                                          <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1 py-0.5 font-mono text-[9px] uppercase text-cyan-300">
                                            Next
                                          </span>
                                        )}
                                      </div>
                                      {renamingStationId === align.station_id ? (
                                        <div className="mt-1.5 flex items-center gap-1">
                                          <input
                                            type="text"
                                            value={stationNameDraft}
                                            onChange={(e) => setStationNameDraft(e.target.value)}
                                            onKeyDown={(e) => {
                                              if (e.key === 'Enter') {
                                                handleStageStationRename(
                                                  align.station_id,
                                                  align.station_name,
                                                );
                                              }
                                              if (e.key === 'Escape') setRenamingStationId(null);
                                            }}
                                            autoFocus
                                            className="w-full rounded border border-amber-500/60 bg-[#080c12] px-1.5 py-0.5 text-xs text-slate-100 focus:outline-none"
                                          />
                                          <button
                                            type="button"
                                            onClick={() =>
                                              handleStageStationRename(
                                                align.station_id,
                                                align.station_name,
                                              )
                                            }
                                            className="rounded bg-emerald-500/20 p-1 text-emerald-300"
                                          >
                                            <Check className="h-3 w-3" />
                                          </button>
                                        </div>
                                      ) : (
                                        <div className="mt-1 flex items-start justify-between gap-1.5">
                                          <StationPill
                                            station={
                                              (station ?? {
                                                ...stopInfo,
                                                station_id: align.station_id,
                                                name: align.station_name,
                                              }) as StationPillData
                                            }
                                            size="sm"
                                            overrideLabel={stagedStName}
                                            showBayStrip
                                          />
                                          <button
                                            type="button"
                                            onClick={() => {
                                              setRenamingStationId(align.station_id);
                                              setStationNameDraft(
                                                stagedStName ?? align.station_name,
                                              );
                                            }}
                                            className="mt-0.5 shrink-0 text-slate-500 hover:text-amber-300"
                                            title="Stage station rename"
                                          >
                                            <Edit3 className="h-3 w-3" />
                                          </button>
                                        </div>
                                      )}
                                      {stagedStName && (
                                        <div className="font-mono text-[9px] text-amber-300">
                                          Rename staged
                                        </div>
                                      )}
                                    </div>
                                  </div>

                                  <div className="mt-1.5 flex flex-wrap items-center gap-1">
                                    {station?.is_docked && (
                                      <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[9px] uppercase text-amber-300">
                                        Docked
                                      </span>
                                    )}
                                    {align.reversed_approach_possible && (
                                      <span
                                        className="rounded border border-indigo-500/40 bg-indigo-500/10 px-1.5 py-0.5 font-mono text-[9px] uppercase text-indigo-300"
                                        title="Push-pull train can enter this station from either direction."
                                      >
                                        Can Reverse In
                                      </span>
                                    )}
                                  </div>
                                </td>

                                {(trainDetail.vehicles ?? []).map((veh) => {
                                  const match = slotByIdx.get(veh.slot_index);
                                  const platformInfo = match?.platform_actor_id
                                    ? platformsByActorId.get(match.platform_actor_id)
                                    : undefined;
                                  const plat = platformInfo?.platform;
                                  const stagedFlip = match?.platform_actor_id
                                    ? stagedPlatformFlips.get(match.platform_actor_id)
                                    : undefined;

                                  const isMismatch =
                                    match &&
                                    (!match.mode_matches_filters || !match.can_dock_compatible);

                                  const displayMode =
                                    stagedFlip !== undefined
                                      ? stagedFlip
                                        ? 'load'
                                        : 'unload'
                                      : match?.platform_mode ?? 'na';

                                  const isFluid =
                                    match?.platform_kind === 'fluid' ||
                                    plat?.platform_kind === 'fluid';
                                  const isMidDocking = Boolean(
                                    plat?.has_docked_actor || plat?.is_load_unloading,
                                  );
                                  const canFlip =
                                    Boolean(plat) &&
                                    plat?.platform_kind === 'freight' &&
                                    plat.can_flip_safely &&
                                    !isMidDocking;

                                  return (
                                    <td
                                      key={`${align.stop_index}-${veh.slot_index}`}
                                      className={`border border-[#1e2a3d] p-2 align-top text-xs ${
                                        isMismatch
                                          ? 'bg-rose-950/35 ring-1 ring-inset ring-rose-500/50'
                                          : match?.platform_kind === 'none' || !match
                                            ? 'bg-[#080c12]/80'
                                            : 'bg-[#0e1522]/70'
                                      }`}
                                    >
                                      {!match || match.platform_kind === 'none' ? (
                                        <div className="font-mono text-[10px] text-slate-600">
                                          No bay
                                        </div>
                                      ) : (
                                        <div className="space-y-1.5">
                                          <div className="flex flex-wrap items-center justify-between gap-1">
                                            <span className="font-mono text-[10px] font-semibold text-slate-300">
                                              {match.bay_index === 0
                                                ? 'Head'
                                                : `Bay ${match.bay_index ?? '?'}`}
                                            </span>
                                            <div className="flex items-center gap-1">
                                              {match.platform_reversed && (
                                                <span
                                                  className="inline-flex items-center gap-0.5 rounded border border-indigo-500/40 bg-indigo-500/15 px-1 py-0.5 font-mono text-[9px] text-indigo-300"
                                                  title="Platform faces opposite direction"
                                                >
                                                  <RotateCcw className="h-2.5 w-2.5" />
                                                </span>
                                              )}
                                              {displayMode !== 'na' && (
                                                <span
                                                  className={`rounded border px-1.5 py-0.5 font-mono text-[9px] font-bold uppercase ${
                                                    displayMode === 'load'
                                                      ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-300'
                                                      : 'border-amber-500/45 bg-amber-500/15 text-amber-300'
                                                  }`}
                                                >
                                                  {displayMode}
                                                  {stagedFlip !== undefined ? '*' : ''}
                                                </span>
                                              )}
                                            </div>
                                          </div>

                                          <div className="flex flex-wrap items-center gap-1 font-mono text-[10px] text-slate-400">
                                            <span className="uppercase">{match.platform_kind}</span>
                                            {isMidDocking && (
                                              <span className="rounded border border-amber-500/50 bg-amber-500/20 px-1 text-[9px] uppercase text-amber-200">
                                                Docked
                                              </span>
                                            )}
                                          </div>

                                          {plat && (plat.inventory?.length ?? 0) > 0 && (
                                            <div className="truncate font-mono text-[10px] text-slate-200">
                                              {plat.inventory![0].display_name}:{' '}
                                              <span className="cad-num text-slate-300">
                                                {formatNumber(plat.inventory![0].quantity, 0)}{' '}
                                                {plat.inventory![0].unit}
                                              </span>
                                            </div>
                                          )}

                                          {isMismatch && (
                                            <div className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] text-rose-200">
                                              {match.notes ??
                                                (!match.can_dock_compatible
                                                  ? 'Incompatible car/bay type'
                                                  : 'Mode conflicts with stop filters')}
                                            </div>
                                          )}

                                          {plat &&
                                            (plat.platform_kind === 'freight' || isFluid) && (
                                              <button
                                                type="button"
                                                disabled={!canFlip}
                                                onClick={() =>
                                                  handleStagePlatformFlip(
                                                    plat,
                                                    displayMode === 'load',
                                                  )
                                                }
                                                title={
                                                  isFluid
                                                    ? 'Fluid platform mode switching is locked for safety.'
                                                    : isMidDocking
                                                      ? 'Blocked: a train is currently docking or transferring cargo here.'
                                                      : plat.flip_block_reason ??
                                                        `Stage flip to ${
                                                          displayMode === 'load' ? 'UNLOAD' : 'LOAD'
                                                        }`
                                                }
                                                className={`mt-1 inline-flex w-full items-center justify-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] transition ${
                                                  canFlip
                                                    ? 'border-[#2c3e59] bg-[#0a1019] text-slate-200 hover:border-amber-500/50 hover:text-amber-200'
                                                    : 'cursor-not-allowed border-[#1e2a3d] bg-[#090d14] text-slate-500'
                                                }`}
                                              >
                                                {isFluid || isMidDocking || !canFlip ? (
                                                  <Lock className="h-2.5 w-2.5" />
                                                ) : (
                                                  <ArrowLeftRight className="h-2.5 w-2.5" />
                                                )}
                                                {isFluid
                                                  ? 'Fluid Lock'
                                                  : isMidDocking
                                                    ? 'Docked Block'
                                                    : `Flip -> ${
                                                        displayMode === 'load' ? 'UNLOAD' : 'LOAD'
                                                      }`}
                                              </button>
                                            )}
                                        </div>
                                      )}
                                    </td>
                                  );
                                })}
                              </tr>
                            );
                          })}
                          {(trainDetail.bay_alignments ?? []).length === 0 && (
                            <tr>
                              <td
                                colSpan={(trainDetail.vehicles?.length ?? 0) + 1}
                                className="border border-[#1e2a3d] p-5 text-center font-mono text-xs text-slate-500"
                              >
                                No stop bay alignments available for this train.
                              </td>
                            </tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                  </section>

                  {/* Per-Car Throughput & Capacity Breakdown */}
                  {(trainDetail.car_capacities?.length ?? 0) > 0 && (
                    <section className="rounded border border-[#1e2a3d] bg-[#0b1019]">
                      <div className="flex items-center justify-between border-b border-[#1e2a3d] px-4 py-2.5">
                        <div className="flex items-center gap-2">
                          <Gauge className="h-4 w-4 text-cyan-400" />
                          <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-100">
                            Per-Car Capacity &amp; Throughput
                          </h3>
                        </div>
                      </div>
                      <div className="grid grid-cols-1 gap-2.5 p-3 md:grid-cols-2 xl:grid-cols-3">
                        {trainDetail.car_capacities!.map((rawCap) => {
                          const cap = rawCap as CarCapacityDetail;
                          const demand = cap.estimated_demand_per_min ?? null;
                          const shortfall =
                            demand !== null &&
                            demand > 0 &&
                            cap.max_throughput_per_min * 1.02 < demand;
                          const fleetCount = cap.fleet_train_count ?? 1;
                          return (
                            <div
                              key={`cap-${cap.slot_index}`}
                              className={`rounded border p-3 text-xs ${
                                shortfall
                                  ? 'border-rose-500/45 bg-rose-500/10'
                                  : 'border-[#1e2a3d] bg-[#0e1522]'
                              }`}
                            >
                              <div className="flex items-center justify-between">
                                <span className="font-mono font-semibold text-slate-100">
                                  Car {cap.slot_index}: {cap.item_name ?? 'Empty'}
                                </span>
                                <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-cyan-300">
                                  {cap.cargo_type}
                                </span>
                              </div>
                              <div className="mt-2 grid grid-cols-2 gap-2 font-mono text-[11px]">
                                <div>
                                  <div className="text-[10px] text-slate-500">Car Capacity</div>
                                  <div className="cad-num text-slate-200">
                                    {formatNumber(cap.car_capacity_units, 0)} {cap.unit}
                                  </div>
                                </div>
                                <div>
                                  <div className="text-[10px] text-slate-500">Max Throughput</div>
                                  <div className="cad-num text-emerald-300">
                                    {formatNumber(cap.max_throughput_per_min, 1)} {cap.unit}/min
                                  </div>
                                </div>
                                <div>
                                  <div className="text-[10px] text-slate-500">
                                    {fleetCount > 1 ? `Est. Share (${fleetCount} trains)` : 'Est. Demand'}
                                  </div>
                                  <div
                                    className={`cad-num ${
                                      shortfall ? 'font-bold text-rose-300' : 'text-slate-300'
                                    }`}
                                    title={
                                      fleetCount > 1 && cap.fleet_max_throughput_per_min != null && cap.fleet_demand_per_min != null
                                        ? `Shared across ${fleetCount} active trains: ${formatNumber(cap.fleet_max_throughput_per_min, 1)} ${cap.unit}/min combined capacity vs ${formatNumber(cap.fleet_demand_per_min, 1)} ${cap.unit}/min demand`
                                        : undefined
                                    }
                                  >
                                    {demand !== null
                                      ? `${formatNumber(demand, 1)} ${cap.unit}/min`
                                      : 'n/a'}
                                  </div>
                                </div>
                                <div>
                                  <div className="text-[10px] text-slate-500">Stack Size</div>
                                  <div className="cad-num text-slate-300">
                                    {cap.stack_size ?? 'n/a'}
                                  </div>
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </section>
                  )}

                  {/* Diagnostics & 1-Click Quick Fixes */}
                  <section className="rounded border border-[#1e2a3d] bg-[#0b1019]">
                    <div className="flex items-center justify-between border-b border-[#1e2a3d] px-4 py-2.5">
                      <div className="flex items-center gap-2">
                        <ShieldAlert className="h-4 w-4 text-amber-400" />
                        <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-100">
                          Diagnostics & 1-Click Quick Fixes ({trainDetail.diagnostics?.length ?? 0})
                        </h3>
                      </div>
                    </div>

                    {(trainDetail.diagnostics?.length ?? 0) === 0 ? (
                      <div className="flex items-center gap-2 p-4 font-mono text-xs text-emerald-300">
                        <CheckCircle2 className="h-4 w-4" />
                        No operational or configuration diagnostics detected for this train.
                      </div>
                    ) : (
                      <div className="divide-y divide-[#172234]">
                        {trainDetail.diagnostics!.map((diag, idx) => {
                          const platEntry = diag.platform_actor_id
                            ? platformsByActorId.get(diag.platform_actor_id)
                            : undefined;
                          const plat = platEntry?.platform;
                          const diagStop =
                            diag.stop_index !== null && diag.stop_index !== undefined
                              ? (trainDetail.stops ?? [])[diag.stop_index]
                              : undefined;
                          const diagStation: StationPillData | undefined =
                            platEntry?.station ??
                            (diag.station_id ? stationsById.get(diag.station_id) : undefined) ??
                            (diagStop ? stationsById.get(diagStop.station_id) ?? diagStop : undefined);
                          const isFluid = plat?.platform_kind === 'fluid';
                          const isMidDock = Boolean(
                            plat?.has_docked_actor || plat?.is_load_unloading,
                          );
                          const canFlipDiag =
                            Boolean(plat) &&
                            plat?.platform_kind === 'freight' &&
                            plat.can_flip_safely &&
                            !isMidDock;

                          return (
                            <div
                              key={`${diag.code}-${idx}`}
                              className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                            >
                              <div className="min-w-0 flex-1 space-y-1">
                                <div className="flex flex-wrap items-center gap-2">
                                  <SeverityBadge severity={diag.severity} />
                                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
                                    {diag.code}
                                  </span>
                                  {diag.inferred && <InferredBadge />}
                                  {diag.stop_index !== null && diag.stop_index !== undefined && (
                                    <span className="font-mono text-[10px] text-slate-400">
                                      Stop #{diag.stop_index + 1}
                                    </span>
                                  )}
                                  {diag.slot_index !== null && diag.slot_index !== undefined && (
                                    <span className="font-mono text-[10px] text-slate-400">
                                      Car {diag.slot_index}
                                    </span>
                                  )}
                                </div>
                                {diagStation && (
                                  <div className="pt-0.5">
                                    <StationPill station={diagStation} size="sm" />
                                  </div>
                                )}
                                <p className="text-xs text-slate-200">{diag.message}</p>
                                {isFluid && (
                                  <p className="font-mono text-[11px] text-cyan-300/90">
                                    Locked: Fluid platform mode switching is currently disabled for safety.
                                  </p>
                                )}
                                {isMidDock && (
                                  <p className="font-mono text-[11px] text-amber-300/90">
                                    Blocked: A train is currently docking or transferring cargo at this platform.
                                  </p>
                                )}
                              </div>

                              {/* Inline Quick-Fix Action */}
                              <div className="shrink-0">
                                {diag.code === 'FLIPPED_PLATFORM_MODE' && plat && (
                                  <button
                                    type="button"
                                    disabled={!canFlipDiag}
                                    onClick={() =>
                                      handleStagePlatformFlip(plat, Boolean(plat.is_load_mode))
                                    }
                                    title={
                                      isFluid
                                        ? 'Fluid platform flip locked.'
                                        : isMidDock
                                          ? 'Platform is currently mid-docking.'
                                          : plat.flip_block_reason ?? 'Stage freight platform mode flip'
                                    }
                                    className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 font-mono text-xs transition ${
                                      canFlipDiag
                                        ? 'border-amber-500/50 bg-amber-500/20 text-amber-200 hover:bg-amber-500/30'
                                        : 'cursor-not-allowed border-[#1e2a3d] bg-[#0a0f18] text-slate-500'
                                    }`}
                                  >
                                    {canFlipDiag ? (
                                      <ArrowLeftRight className="h-3.5 w-3.5" />
                                    ) : (
                                      <Lock className="h-3.5 w-3.5" />
                                    )}
                                    {isFluid
                                      ? 'Fluid Locked'
                                      : isMidDock
                                        ? 'Blocked (Docked)'
                                        : `Stage Flip to ${plat.is_load_mode ? 'UNLOAD' : 'LOAD'}`}
                                  </button>
                                )}

                                {diag.code === 'MISSING_NONE_FILTER' && trainDetail.has_timetable && (
                                  <button
                                    type="button"
                                    onClick={() => handleQuickFixMissingNoneFilter(diag)}
                                    className="inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/20 px-2.5 py-1.5 font-mono text-xs text-amber-200 hover:bg-amber-500/30"
                                  >
                                    <Sparkles className="h-3.5 w-3.5" />
                                    Stage Skip Filter Fix
                                  </button>
                                )}

                                {diag.code === 'SELF_DRIVING_DISABLED' && (
                                  <button
                                    type="button"
                                    onClick={() => handleStageSelfDriving(true)}
                                    className="inline-flex items-center gap-1.5 rounded border border-emerald-500/50 bg-emerald-500/20 px-2.5 py-1.5 font-mono text-xs text-emerald-200 hover:bg-emerald-500/30"
                                  >
                                    <Power className="h-3.5 w-3.5" />
                                    Stage Enable Self-Driving
                                  </button>
                                )}

                                {diag.code === 'BACKTRACKING_LOOP' && (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setInspectorTab('timetable');
                                      setFocusOptimizerNonce((n) => n + 1);
                                    }}
                                    className="inline-flex items-center gap-1.5 rounded border border-cyan-500/50 bg-cyan-500/20 px-2.5 py-1.5 font-mono text-xs text-cyan-200 hover:bg-cyan-500/30"
                                  >
                                    <Route className="h-3.5 w-3.5" />
                                    Optimize Loop Order
                                  </button>
                                )}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </section>
                </>
              )}

              {/* Timetable & Optimizer Tab */}
              {inspectorTab === 'timetable' && (
                <TimetableEditor
                  snapshotId={effectiveSnapId}
                  train={trainDetail}
                  allTrains={trains}
                  stations={stations}
                  catalogItems={catalogItems}
                  focusOptimizerNonce={focusOptimizerNonce}
                />
              )}

              {/* Serving Stations & Platform Bays Tab */}
              {inspectorTab === 'stations' && (
                <div className="space-y-4">
                  {servingStations.length === 0 ? (
                    <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-6 text-center font-mono text-xs text-slate-500">
                      No serving stations resolved for this train.
                    </div>
                  ) : (
                    servingStations.map((st) => {
                      const stagedStName = stagedStationRenames.get(st.station_id);
                      return (
                        <div
                          key={st.station_id}
                          className="rounded border border-[#1e2a3d] bg-[#0b1019]"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1e2a3d] px-4 py-2.5">
                            <div className="flex min-w-0 flex-wrap items-center gap-2">
                              <StationPill
                                station={st}
                                size="md"
                                showRawSubtitle
                                overrideLabel={stagedStName}
                              />
                              {stagedStName && (
                                <span className="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                                  Staged Rename
                                </span>
                              )}
                              {st.is_docked && (
                                <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] uppercase text-amber-300">
                                  Docked
                                </span>
                              )}
                              {st.direction_ambiguous && (
                                <InferredBadge label="ambiguous heading" />
                              )}
                            </div>
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => {
                                  setRenamingStationId(st.station_id);
                                  setStationNameDraft(stagedStName ?? st.name);
                                }}
                                className="inline-flex items-center gap-1 rounded border border-[#1e2a3d] px-2 py-1 font-mono text-[11px] text-slate-300 hover:border-amber-500/50 hover:text-amber-200"
                              >
                                <Edit3 className="h-3 w-3" /> Rename Station
                              </button>
                              <button
                                type="button"
                                onClick={() =>
                                  focusMapOn(
                                    {
                                      x: st.pos_m.x,
                                      y: st.pos_m.y,
                                      zoom: 0.55,
                                      entityType: 'station',
                                      entityId: st.station_id,
                                      label: st.name,
                                    },
                                    true,
                                  )
                                }
                                className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[11px] text-sky-200 hover:bg-sky-500/20"
                              >
                                <MapIcon className="h-3 w-3" /> Map
                              </button>
                            </div>
                          </div>

                          {renamingStationId === st.station_id && (
                            <div className="flex items-center gap-2 border-b border-[#1e2a3d] bg-[#0e1522] px-4 py-2">
                              <input
                                type="text"
                                value={stationNameDraft}
                                onChange={(e) => setStationNameDraft(e.target.value)}
                                className="flex-1 rounded border border-amber-500/50 bg-[#080c12] px-2.5 py-1 text-xs text-slate-100 focus:outline-none"
                              />
                              <button
                                type="button"
                                onClick={() => handleStageStationRename(st.station_id, st.name)}
                                className="rounded border border-emerald-500/50 bg-emerald-500/20 px-2.5 py-1 font-mono text-xs text-emerald-200"
                              >
                                Stage Rename
                              </button>
                              <button
                                type="button"
                                onClick={() => setRenamingStationId(null)}
                                className="rounded border border-[#1e2a3d] px-2 py-1 font-mono text-xs text-slate-400"
                              >
                                Cancel
                              </button>
                            </div>
                          )}

                          <div className="grid grid-cols-1 gap-2.5 p-3 md:grid-cols-2 lg:grid-cols-3">
                            {(st.platforms ?? []).map((plat) => {
                              const stagedFlip = stagedPlatformFlips.get(plat.actor_id);
                              const effectiveLoad =
                                stagedFlip !== undefined ? stagedFlip : Boolean(plat.is_load_mode);
                              const isFluid = plat.platform_kind === 'fluid';
                              const isMidDock = plat.has_docked_actor || plat.is_load_unloading;
                              const canFlip =
                                plat.platform_kind === 'freight' &&
                                plat.can_flip_safely &&
                                !isMidDock;

                              return (
                                <div
                                  key={plat.actor_id}
                                  className="rounded border border-[#1e2a3d] bg-[#0e1522] p-3 text-xs"
                                >
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="font-mono font-semibold text-slate-100">
                                      Bay {plat.bay_index} ({plat.platform_kind})
                                    </span>
                                    {plat.platform_kind !== 'empty' && (
                                      <span
                                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase ${
                                          effectiveLoad
                                            ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-300'
                                            : 'border-amber-500/45 bg-amber-500/15 text-amber-300'
                                        }`}
                                      >
                                        {effectiveLoad ? 'LOAD' : 'UNLOAD'}
                                        {stagedFlip !== undefined ? ' (Staged)' : ''}
                                      </span>
                                    )}
                                  </div>

                                  <div className="mt-1.5 space-y-1 font-mono text-[10px] text-slate-400">
                                    <div>
                                      Fill:{' '}
                                      <span className="cad-num text-slate-200">
                                        {formatNumber(plat.fill_pct, 1)}%
                                      </span>
                                      {plat.is_orientation_reversed && (
                                        <span className="ml-2 text-indigo-300">REVERSED</span>
                                      )}
                                    </div>
                                    <div className="flex items-center gap-1.5">
                                      <span>
                                        Transfer rate:{' '}
                                        <span className="cad-num text-emerald-300">
                                          {plat.delta_rate_per_min !== null &&
                                          plat.delta_rate_per_min !== undefined
                                            ? `${formatNumber(plat.delta_rate_per_min, 1)}${
                                                plat.platform_kind === 'fluid' ? ' m3/m' : '/m'
                                              }`
                                            : 'Needs 2+ saves'}
                                        </span>
                                      </span>
                                      {plat.smoothed_load_rate_raw !== null &&
                                        plat.smoothed_load_rate_raw !== undefined && (
                                          <span
                                            className="inline-flex cursor-help items-center text-slate-400 hover:text-cyan-300"
                                            title={`In-game transfer indicator: ${formatNumber(plat.smoothed_load_rate_raw, 2)}`}
                                          >
                                            <HelpCircle className="h-3 w-3" />
                                          </span>
                                        )}
                                    </div>
                                  </div>

                                  {plat.platform_kind !== 'empty' && (
                                    <button
                                      type="button"
                                      disabled={!canFlip}
                                      onClick={() => handleStagePlatformFlip(plat, effectiveLoad)}
                                      className={`mt-2.5 inline-flex w-full items-center justify-center gap-1.5 rounded border px-2 py-1 font-mono text-[11px] transition ${
                                        canFlip
                                          ? 'border-[#2c3e59] bg-[#0a1019] text-slate-200 hover:border-amber-500/50 hover:text-amber-200'
                                          : 'cursor-not-allowed border-[#1e2a3d] bg-[#090d14] text-slate-500'
                                      }`}
                                    >
                                      {canFlip ? (
                                        <>
                                          <ArrowLeftRight className="h-3 w-3" />
                                          Stage Flip <ArrowRight className="h-3 w-3" />{' '}
                                          {effectiveLoad ? 'UNLOAD' : 'LOAD'}
                                        </>
                                      ) : (
                                        <>
                                          <Lock className="h-3 w-3" />
                                          {isFluid
                                            ? 'Fluid Platform Flip Locked'
                                            : isMidDock
                                              ? 'Blocked: Mid-Docking'
                                              : plat.flip_block_reason ?? 'Flip Blocked'}
                                        </>
                                      )}
                                    </button>
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              )}
            </div>
          </>
        )}
      </main>
    </div>
  );
}
