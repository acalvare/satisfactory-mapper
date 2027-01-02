import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentType,
  type ReactNode,
} from 'react';
import {
  Activity,
  Bell,
  ClipboardCheck,
  Database,
  Factory,
  GitFork,
  History,
  KeyRound,
  Map as MapIcon,
  MapPin,
  Menu,
  Package,
  PanelLeftClose,
  PanelLeftOpen,
  Radio,
  RefreshCw,
  Scale,
  Search,
  Settings,
  SlidersHorizontal,
  Tag,
  TrainFront,
  Wrench,
  X,
  Zap,
} from 'lucide-react';
import {
  api,
  getStoredApiKey,
  setStoredApiKey,
  useEventStream,
  type FactorySummary,
  type ItemBalanceRow,
  type SnapshotSummary,
  type StationDetail,
  type TrainSummary,
} from '../api/client';
import { useAppStore } from '../store';
import {
  getRegisteredViews,
  getViewById,
  type ViewDefinition,
  type ViewGroup,
  type ViewId,
} from '../views/registry';
import { formatPlayDuration, formatRelativeAge } from './telemetry';
import { getStationBayStrip, getStationConciseLabel, getStationRawName } from './StationPill';

const GROUP_LABELS: Record<ViewGroup, string> = {
  workbench: 'Workbench',
  logistics: 'Logistics',
  observability: 'Analytics',
  system: 'System',
};

const GROUP_ORDER: ReadonlyArray<ViewGroup> = [
  'workbench',
  'logistics',
  'observability',
  'system',
];

const SIDEBAR_COLLAPSED_KEY = 'satmapper_sidebar_collapsed';

function loadInitialSidebarCollapsed(): boolean {
  try {
    const raw = window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY);
    if (raw === 'true') return true;
    if (raw === 'false') return false;
  } catch {
    // Ignore storage errors in private mode
  }
  if (typeof window !== 'undefined') {
    return window.innerWidth < 1280;
  }
  return false;
}

function saveSidebarCollapsed(collapsed: boolean): void {
  try {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? 'true' : 'false');
  } catch {
    // Ignore storage errors in private mode
  }
}

function getViewIcon(view: ViewDefinition): ComponentType<{ className?: string }> {
  const key = view.icon ?? view.id;
  switch (key) {
    case 'map':
      return MapIcon;
    case 'macro':
      return GitFork;
    case 'trains':
      return TrainFront;
    case 'signals':
      return Radio;
    case 'balance':
      return Scale;
    case 'power':
      return Zap;
    case 'history':
      return History;
    case 'resources':
      return Database;
    case 'plan':
      return ClipboardCheck;
    case 'settings':
      return Settings;
    default:
      return Activity;
  }
}

interface SearchHit {
  id: string;
  kind: 'factory' | 'item' | 'station' | 'train';
  title: string;
  subtitle: string;
  coords?: { x: number; y: number };
  entityId: string;
}

export function Layout({ children }: { children: ReactNode }) {
  const activeView = useAppStore((s) => s.activeView);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const viewScope = useAppStore((s) => s.viewScope);
  const setViewScope = useAppStore((s) => s.setViewScope);
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const planOnly = useAppStore((s) => s.planOnly);
  const inPlanFactoryCount = useAppStore((s) => s.inPlanFactoryCount);
  const setInPlanFactoryCount = useAppStore((s) => s.setInPlanFactoryCount);
  const showRawStationNames = useAppStore((s) => s.showRawStationNames);
  const toggleShowRawStationNames = useAppStore((s) => s.toggleShowRawStationNames);
  const alertDrawerOpen = useAppStore((s) => s.alertDrawerOpen);
  const setAlertDrawerOpen = useAppStore((s) => s.setAlertDrawerOpen);
  const alertCounts = useAppStore((s) => s.alertCounts);
  const setAlertCounts = useAppStore((s) => s.setAlertCounts);
  const activeSnapshotId = useAppStore((s) => s.activeSnapshotId);
  const setActiveSnapshot = useAppStore((s) => s.setActiveSnapshot);
  const stagedOperations = useAppStore((s) => s.stagedOperations);
  const pendingProposalCount = useAppStore((s) => s.pendingProposalCount);
  const setPendingProposalCount = useAppStore((s) => s.setPendingProposalCount);
  const setPatchReviewOpen = useAppStore((s) => s.setPatchReviewOpen);
  const sseStatus = useAppStore((s) => s.sseStatus);
  const setSseStatus = useAppStore((s) => s.setSseStatus);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setSelectedStationId = useAppStore((s) => s.setSelectedStationId);
  const setBalanceSearchQuery = useAppStore((s) => s.setBalanceSearchQuery);

  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(loadInitialSidebarCollapsed);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const toggleSidebarCollapsed = useCallback(() => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      saveSidebarCollapsed(next);
      return next;
    });
  }, []);

  // Auto-adapt sidebar default across tablet/desktop breakpoints until the user saves a preference
  useEffect(() => {
    const onResize = () => {
      try {
        if (window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) !== null) return;
      } catch {
        // Ignore storage errors in private mode
      }
      if (window.innerWidth >= 768) {
        setSidebarCollapsed(window.innerWidth < 1280);
      }
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);
  const [snapshots, setSnapshots] = useState<SnapshotSummary[]>([]);
  const [rescanning, setRescanning] = useState(false);
  const [activatingSnapshot, setActivatingSnapshot] = useState(false);
  const [snapshotError, setSnapshotError] = useState<string | null>(null);
  const [apiKeyRequired, setApiKeyRequired] = useState(false);
  const [apiKeyOpen, setApiKeyOpen] = useState(false);
  const [displayMenuOpen, setDisplayMenuOpen] = useState(false);
  const [apiKeyDraft, setApiKeyDraft] = useState(() => getStoredApiKey());
  const [hasStoredKey, setHasStoredKey] = useState(() => Boolean(getStoredApiKey()));
  const [nowMs, setNowMs] = useState(() => Date.now());
  const displayMenuRef = useRef<HTMLDivElement | null>(null);

  // Global quick-search palette state
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchIndex, setSearchIndex] = useState<{
    factories: FactorySummary[];
    items: ItemBalanceRow[];
    stations: StationDetail[];
    trains: TrainSummary[];
  }>({
    factories: [],
    items: [],
    stations: [],
    trains: [],
  });
  const [searchLoading, setSearchLoading] = useState(false);
  const [activeSearchIdx, setActiveSearchIdx] = useState(0);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  // Live SSE event stream subscription
  const eventStream = useEventStream({
    enabled: true,
    onEvent: (evt) => {
      if (evt.event_type === 'snapshot_ingested' && typeof evt.snapshot_id === 'number') {
        setActiveSnapshot(evt.snapshot_id, evt.save_hash ?? null);
      }
      if (
        evt.event_type === 'snapshot_ingested' ||
        evt.event_type === 'alert_updated' ||
        evt.event_type === 'export_verified' ||
        evt.event_type === 'proposal_created' ||
        evt.event_type === 'proposal_updated'
      ) {
        bumpDataVersion();
      }
    },
  });

  useEffect(() => {
    setSseStatus(eventStream.status, eventStream.lastEventAt);
  }, [eventStream.status, eventStream.lastEventAt, setSseStatus]);

  // Tick relative freshness clock every 15s
  useEffect(() => {
    const id = window.setInterval(() => setNowMs(Date.now()), 15000);
    return () => window.clearInterval(id);
  }, []);

  // Load health, snapshots, and live alert counts
  useEffect(() => {
    const ctrl = new AbortController();

    api
      .getHealth(ctrl.signal)
      .then((h) => {
        setApiKeyRequired(h.api_key_required);
      })
      .catch(() => {
        // Ignore when backend offline
      });

    api
      .listSnapshots(ctrl.signal)
      .then((res) => {
        const list = res.snapshots ?? [];
        setSnapshots(list);
        const current =
          (res.active_snapshot_id !== null && res.active_snapshot_id !== undefined
            ? list.find((s) => s.id === res.active_snapshot_id)
            : undefined) ??
          list.find((s) => s.id === activeSnapshotId) ??
          list[0];
        if (current && current.id !== activeSnapshotId) {
          setActiveSnapshot(current.id, current.save_hash);
        }
      })
      .catch(() => {
        // Ignore when backend offline
      });

    api
      .getAlerts(
        { hide_legacy: hideLegacy, include_muted: false, plan_only: planOnly },
        ctrl.signal,
      )
      .then((res) => {
        setAlertCounts({
          critical: res.critical_count,
          warning: res.warning_count,
          info: res.info_count,
        });
      })
      .catch(() => {
        // Ignore when backend offline
      });

    api
      .listFactories({ hide_legacy: false }, ctrl.signal)
      .then((res) => {
        if (typeof res.in_plan_factory_count === 'number') {
          setInPlanFactoryCount(res.in_plan_factory_count);
        }
      })
      .catch(() => {
        // Ignore when backend offline
      });

    api
      .getPatchProposals('pending', ctrl.signal)
      .then((res) => {
        if (typeof res.pending_count === 'number') {
          setPendingProposalCount(res.pending_count);
        }
      })
      .catch(() => {
        // Ignore when backend offline
      });

    return () => ctrl.abort();
  }, [
    dataVersion,
    hideLegacy,
    planOnly,
    activeSnapshotId,
    setActiveSnapshot,
    setAlertCounts,
    setInPlanFactoryCount,
    setPendingProposalCount,
  ]);

  // Cmd+K / Ctrl+K shortcut for Global Quick-Search
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setSearchOpen((prev) => !prev);
      } else if (e.key === 'Escape') {
        if (searchOpen) setSearchOpen(false);
        if (mobileNavOpen) setMobileNavOpen(false);
        if (displayMenuOpen) setDisplayMenuOpen(false);
        if (apiKeyOpen) setApiKeyOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [searchOpen, mobileNavOpen, displayMenuOpen, apiKeyOpen]);

  // Close Display popover on outside click
  useEffect(() => {
    if (!displayMenuOpen) return;
    const onMouseDown = (e: MouseEvent) => {
      if (displayMenuRef.current && !displayMenuRef.current.contains(e.target as Node)) {
        setDisplayMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', onMouseDown);
    return () => window.removeEventListener('mousedown', onMouseDown);
  }, [displayMenuOpen]);

  // Populate quick-search index when opened
  useEffect(() => {
    if (!searchOpen) return;
    window.setTimeout(() => searchInputRef.current?.focus(), 20);
    const ctrl = new AbortController();
    setSearchLoading(true);
    Promise.all([
      api.listFactories({ hide_legacy: hideLegacy, plan_only: planOnly }, ctrl.signal).catch(() => null),
      api.getBalanceSheet({ hide_legacy: hideLegacy, plan_only: planOnly }, ctrl.signal).catch(() => null),
      api.listStations({ hide_legacy: hideLegacy, plan_only: planOnly }, ctrl.signal).catch(() => null),
      api.listTrains({ hide_legacy: hideLegacy, plan_only: planOnly }, ctrl.signal).catch(() => null),
    ])
      .then(([facs, bal, sts, trs]) => {
        setSearchIndex({
          factories: facs?.factories ?? [],
          items: bal?.items ?? [],
          stations: sts?.stations ?? [],
          trains: trs?.trains ?? [],
        });
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setSearchLoading(false);
      });
    return () => ctrl.abort();
  }, [searchOpen, dataVersion, hideLegacy, planOnly]);

  const searchHits = useMemo<SearchHit[]>(() => {
    const q = searchQuery.trim().toLowerCase();
    const hits: SearchHit[] = [];

    for (const f of searchIndex.factories) {
      if (hideLegacy && f.is_legacy) continue;
      if (planOnly && !(f.in_plan ?? Boolean(f.linked_plan_id))) continue;
      if (
        !q ||
        f.name.toLowerCase().includes(q) ||
        f.factory_id.toLowerCase().includes(q) ||
        (f.linked_plan_id && f.linked_plan_id.toLowerCase().includes(q))
      ) {
        hits.push({
          id: `fac:${f.factory_id}`,
          kind: 'factory',
          title: f.name,
          subtitle: `${f.machine_count} machines, ${Math.round(f.avg_efficiency)}% eff, ${f.health_status}`,
          coords: { x: f.centroid_m.x, y: f.centroid_m.y },
          entityId: f.factory_id,
        });
      }
    }

    for (const tr of searchIndex.trains) {
      if (!q || tr.name.toLowerCase().includes(q) || tr.consist.toLowerCase().includes(q)) {
        hits.push({
          id: `tr:${tr.train_id}`,
          kind: 'train',
          title: tr.name,
          subtitle: `Consist ${tr.consist}, ${tr.stop_count} stops, ${tr.issue_count} issues`,
          entityId: tr.train_id,
        });
      }
    }

    for (const st of searchIndex.stations) {
      const rawName = getStationRawName(st);
      const concise = getStationConciseLabel(st);
      const bays = getStationBayStrip(st);
      const bayHay = bays.map((b) => b.item_name ?? '').join(' ');
      const hay = `${rawName} ${concise} ${st.parent_factory_name ?? ''} ${st.station_id} ${bayHay}`.toLowerCase();
      if (!q || hay.includes(q)) {
        const displayTitle = showRawStationNames
          ? rawName
          : st.parent_factory_name
            ? `${st.parent_factory_name} / ${concise}`
            : concise;
        hits.push({
          id: `st:${st.station_id}`,
          kind: 'station',
          title: displayTitle,
          subtitle: `${rawName} (${st.platforms?.length ?? 0} bays${st.is_docked ? ', docked' : ''})`,
          coords: { x: st.pos_m.x, y: st.pos_m.y },
          entityId: st.station_id,
        });
      }
    }

    for (const item of searchIndex.items) {
      if (
        !q ||
        item.display_name.toLowerCase().includes(q) ||
        item.item_class.toLowerCase().includes(q)
      ) {
        hits.push({
          id: `item:${item.item_class}`,
          kind: 'item',
          title: item.display_name,
          subtitle: `Live ${item.live_prod.toFixed(1)} prod / ${item.live_cons.toFixed(1)} cons ${item.unit} (${item.status})`,
          entityId: item.item_class,
        });
      }
    }

    return hits.slice(0, 24);
  }, [searchIndex, searchQuery, hideLegacy, planOnly, showRawStationNames]);

  useEffect(() => {
    setActiveSearchIdx(0);
  }, [searchQuery, searchHits.length]);

  const executeSearchHit = useCallback(
    (hit: SearchHit) => {
      if (hit.kind === 'factory') {
        setSelectedFactoryId(hit.entityId);
        if (hit.coords) {
          focusMapOn(
            {
              x: hit.coords.x,
              y: hit.coords.y,
              zoom: 0.55,
              entityType: 'factory',
              entityId: hit.entityId,
              label: hit.title,
            },
            true,
          );
        } else {
          setActiveView('map');
        }
      } else if (hit.kind === 'station') {
        setSelectedStationId(hit.entityId);
        if (hit.coords) {
          focusMapOn(
            {
              x: hit.coords.x,
              y: hit.coords.y,
              zoom: 0.55,
              entityType: 'station',
              entityId: hit.entityId,
              label: hit.title,
            },
            true,
          );
        } else {
          setActiveView('map');
        }
      } else if (hit.kind === 'train') {
        setSelectedTrainId(hit.entityId);
        if (getViewById('trains')) {
          setActiveView('trains');
        } else {
          setActiveView('map');
        }
      } else if (hit.kind === 'item') {
        setBalanceSearchQuery(hit.title);
        if (getViewById('balance')) {
          setActiveView('balance');
        } else {
          setActiveView('map');
        }
      }
      setSearchOpen(false);
      setSearchQuery('');
    },
    [
      focusMapOn,
      setActiveView,
      setBalanceSearchQuery,
      setSelectedFactoryId,
      setSelectedStationId,
      setSelectedTrainId,
    ],
  );

  const handleRescan = async () => {
    setRescanning(true);
    try {
      await api.rescanSnapshots();
      bumpDataVersion();
    } catch {
      // Surface through SSE / status quietly
    } finally {
      setRescanning(false);
    }
  };

  const handleActivateSnapshot = async (snapshotId: number) => {
    const found = snapshots.find((s) => s.id === snapshotId);
    if (!found || found.id === activeSnapshot?.id || activatingSnapshot) return;
    setActivatingSnapshot(true);
    setSnapshotError(null);
    try {
      const res = await api.activateSnapshot(found.id);
      const nextId = res?.active_snapshot_id ?? res?.snapshot_id ?? found.id;
      const nextHash = res?.save_hash ?? found.save_hash;
      setActiveSnapshot(nextId, nextHash);
      bumpDataVersion();
    } catch (err) {
      const message =
        err instanceof Error && err.message
          ? err.message
          : `Failed to activate snapshot #${found.id}`;
      setSnapshotError(message);
    } finally {
      setActivatingSnapshot(false);
    }
  };

  useEffect(() => {
    if (!snapshotError) return;
    const timer = window.setTimeout(() => setSnapshotError(null), 6000);
    return () => window.clearTimeout(timer);
  }, [snapshotError]);

  const handleSaveApiKey = (e: React.FormEvent) => {
    e.preventDefault();
    setStoredApiKey(apiKeyDraft);
    setHasStoredKey(Boolean(apiKeyDraft.trim()));
    setApiKeyOpen(false);
  };

  const registeredViews = getRegisteredViews();
  const viewsByGroup = useMemo(() => {
    const map = new Map<ViewGroup, ViewDefinition[]>();
    for (const g of GROUP_ORDER) map.set(g, []);
    for (const v of registeredViews) {
      const list = map.get(v.group);
      if (list) list.push(v);
    }
    return map;
  }, [registeredViews]);

  const activeSnapshot =
    snapshots.find((s) => s.id === activeSnapshotId) ?? snapshots[0] ?? null;

  const sseDotClass =
    sseStatus === 'connected'
      ? 'bg-emerald-400 shadow-[0_0_8px_rgba(16,185,129,0.8)]'
      : sseStatus === 'connecting' || sseStatus === 'reconnecting'
        ? 'bg-amber-400 animate-pulse'
        : 'bg-rose-500';

  const sseLabel =
    sseStatus === 'connected'
      ? 'Live'
      : sseStatus === 'reconnecting'
        ? `Reconnecting (#${eventStream.reconnectAttempt})`
        : sseStatus === 'connecting'
          ? 'Connecting'
          : 'Offline';

  const sseTooltip =
    sseStatus === 'connected'
      ? eventStream.lastEvent
        ? `Connected to live save updates (last update: ${eventStream.lastEvent.timestamp})`
        : 'Connected to live save updates'
      : sseStatus === 'reconnecting'
        ? `Reconnecting to live save updates (attempt #${eventStream.reconnectAttempt})`
        : sseStatus === 'connecting'
          ? 'Connecting to live save updates...'
          : 'Disconnected from live save updates';

  const snapshotTooltip = activeSnapshot
    ? `Save age: ${formatRelativeAge(activeSnapshot.save_timestamp, nowMs)} | Play time: ${formatPlayDuration(activeSnapshot.play_duration_sec)} | Timestamp: ${activeSnapshot.save_timestamp}`
    : 'Select an ingested save snapshot';

  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-[#080c12] text-slate-100">
      {/* Top Telemetry Bar */}
      <header className="z-30 flex min-h-12 shrink-0 flex-wrap items-center justify-between gap-x-2 gap-y-1.5 border-b border-[#1e2a3d] bg-[#0b1019] px-2.5 py-1.5 md:h-12 md:flex-nowrap md:gap-3 md:px-3 md:py-0">
        {/* Left: Mobile Nav Toggle + Brand + Snapshot Selector + Freshness + SSE */}
        <div className="flex min-w-0 items-center gap-2 md:gap-2.5">
          <button
            type="button"
            onClick={() => setMobileNavOpen((prev) => !prev)}
            className="relative flex h-8 w-8 shrink-0 items-center justify-center rounded border border-[#243349] bg-[#0e141f] text-slate-300 hover:border-slate-500 hover:text-slate-100 md:hidden"
            aria-label={mobileNavOpen ? 'Close navigation menu' : 'Open navigation menu'}
            aria-expanded={mobileNavOpen}
          >
            {mobileNavOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            {(alertCounts.critical > 0 || alertCounts.warning > 0) && !mobileNavOpen && (
              <span
                className={`absolute -right-1 -top-1 h-2.5 w-2.5 rounded-full border border-[#0b1019] ${
                  alertCounts.critical > 0 ? 'bg-rose-500' : 'bg-amber-400'
                }`}
              />
            )}
          </button>

          <div className="flex shrink-0 items-center gap-2 pr-0.5 md:pr-1">
            <div className="flex h-7 w-7 items-center justify-center rounded border border-amber-500/45 bg-amber-500/15 font-mono text-xs font-bold text-amber-300">
              SM
            </div>
            <div className="hidden sm:block">
              <div className="whitespace-nowrap font-mono text-xs font-semibold tracking-wider text-slate-100">
                SATISFACTORY MAPPER
              </div>
              <div className="whitespace-nowrap font-mono text-[9px] tracking-wide text-slate-500">
                Satisfactory 1.2.6
              </div>
            </div>
          </div>

          <div className="hidden h-5 w-px bg-[#1e2a3d] sm:block" />

          {/* Snapshot selector + Rescan + Live status dot */}
          <div className="flex min-w-0 items-center gap-1.5">
            <select
              aria-label="Active snapshot selector"
              title={snapshotTooltip}
              value={activeSnapshot?.id ?? ''}
              disabled={activatingSnapshot || snapshots.length === 0}
              onChange={(e) => {
                const id = Number(e.target.value);
                if (Number.isFinite(id) && id > 0) {
                  void handleActivateSnapshot(id);
                }
              }}
              className="min-w-[125px] max-w-[155px] truncate rounded border border-[#243349] bg-[#0e141f] px-2 py-1 font-mono text-[11px] text-slate-200 focus:border-amber-400 focus:outline-none disabled:opacity-60 sm:max-w-[175px] xl:max-w-[215px]"
            >
              {snapshots.length === 0 ? (
                <option value="">No snapshots ingested</option>
              ) : (
                snapshots.map((snap) => (
                  <option key={snap.id} value={snap.id}>
                    #{snap.id} {snap.filename}
                  </option>
                ))
              )}
            </select>

            <button
              type="button"
              onClick={handleRescan}
              disabled={rescanning}
              className="shrink-0 rounded border border-[#243349] bg-[#0e141f] p-1.5 text-slate-400 hover:border-slate-500 hover:text-slate-100 disabled:opacity-50"
              title="Rescan save directory for newer autosaves"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${rescanning ? 'animate-spin text-amber-400' : ''}`} />
            </button>

            {/* Sleek live dot when connected; expands to text pill only when connecting/reconnecting/offline */}
            {sseStatus === 'connected' ? (
              <span
                className="flex h-6 w-5 shrink-0 items-center justify-center"
                title={sseTooltip}
                aria-label="Connected to live save updates"
              >
                <span className={`h-2 w-2 rounded-full ${sseDotClass}`} />
              </span>
            ) : (
              <div
                className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border border-[#1e2a3d] bg-[#0e141f] px-2 py-1 font-mono text-[10px] text-slate-300"
                title={sseTooltip}
              >
                <span className={`h-2 w-2 shrink-0 rounded-full ${sseDotClass}`} />
                <span className="hidden md:inline">{sseLabel}</span>
              </div>
            )}
          </div>

          {/* Freshness timestamp (single-line, xl+ only; always in snapshot tooltip) */}
          {activeSnapshot && (
            <div
              className="hidden shrink-0 items-center gap-2 whitespace-nowrap font-mono text-[11px] text-slate-400 xl:flex"
              title={snapshotTooltip}
            >
              <span className="cad-num whitespace-nowrap text-slate-300">
                {formatRelativeAge(activeSnapshot.save_timestamp, nowMs)}
              </span>
              {activeSnapshot.is_edited_save && (
                <span className="whitespace-nowrap rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[9px] uppercase text-amber-300">
                  Edited Save
                </span>
              )}
            </div>
          )}
        </div>

        {/* Right: Mobile Alerts, Quick Search, 3-Way Scope Pill, Display Popover, Edits, Conditional Access Key */}
        <div className="flex max-w-full shrink-0 items-center gap-1.5 overflow-x-auto pb-0.5 sm:gap-2 md:overflow-visible md:pb-0">
          <button
            type="button"
            onClick={() => setAlertDrawerOpen(!alertDrawerOpen)}
            className={`inline-flex shrink-0 items-center gap-1 rounded border px-2 py-1 font-mono text-[11px] transition md:hidden ${
              alertDrawerOpen
                ? 'border-rose-500/50 bg-rose-500/15 text-rose-200'
                : alertCounts.critical > 0
                  ? 'border-rose-500/40 bg-rose-500/15 text-rose-200'
                  : alertCounts.warning > 0
                    ? 'border-amber-500/35 bg-amber-500/15 text-amber-200'
                    : 'border-[#243349] bg-[#0e141f] text-slate-400'
            }`}
            title="Open Alert Center"
            aria-label="Open Alert Center"
          >
            <Bell className="h-3.5 w-3.5" />
            {(alertCounts.critical > 0 || alertCounts.warning > 0) && (
              <span className="cad-num text-[10px] font-semibold">
                {alertCounts.critical > 0 ? alertCounts.critical : alertCounts.warning}
              </span>
            )}
          </button>

          <button
            type="button"
            onClick={() => setSearchOpen(true)}
            className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border border-[#243349] bg-[#0e141f] px-2 py-1 text-xs text-slate-400 transition hover:border-slate-500 hover:text-slate-200 sm:px-2.5"
            aria-label="Open quick search"
            title="Search factories, items, stations, and trains (Ctrl+K)"
          >
            <Search className="h-3.5 w-3.5 shrink-0 text-slate-400" />
            <span className="hidden md:inline xl:hidden">Search...</span>
            <span className="hidden xl:inline">Jump to factory, item, station, train...</span>
            <kbd className="hidden rounded border border-[#243349] bg-[#080c12] px-1 py-0.5 font-mono text-[10px] text-slate-400 sm:inline">
              Ctrl+K
            </kbd>
          </button>

          <div
            role="group"
            aria-label="Global factory scope filter"
            className="inline-flex shrink-0 items-center whitespace-nowrap rounded border border-[#243349] bg-[#0e141f] p-0.5 font-mono text-[11px]"
          >
            <button
              type="button"
              onClick={() => setViewScope('all')}
              aria-pressed={viewScope === 'all'}
              title="Show all factories including legacy clusters"
              className={`rounded px-2 py-0.5 transition ${
                viewScope === 'all'
                  ? 'border border-slate-500/50 bg-slate-700/70 font-semibold text-slate-100'
                  : 'border border-transparent text-slate-400 hover:text-slate-200'
              }`}
            >
              All
            </button>
            <button
              type="button"
              onClick={() => setViewScope('active')}
              aria-pressed={viewScope === 'active'}
              title="Active scope: hide legacy factories across Map, Alerts, Balance, and Supply Network views"
              className={`rounded px-2 py-0.5 transition ${
                viewScope === 'active'
                  ? 'border border-amber-500/45 bg-amber-500/20 font-semibold text-amber-200'
                  : 'border border-transparent text-slate-400 hover:text-slate-200'
              }`}
            >
              Active
            </button>
            <button
              type="button"
              onClick={() => setViewScope('plan_only')}
              aria-pressed={viewScope === 'plan_only'}
              title="Plan Only scope: filter views to factories in the active plan"
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition ${
                viewScope === 'plan_only'
                  ? 'border border-cyan-500/50 bg-cyan-500/20 font-semibold text-cyan-200 shadow-[0_0_8px_rgba(6,182,212,0.18)]'
                  : 'border border-transparent text-slate-400 hover:text-cyan-200'
              }`}
            >
              <span className="xl:hidden">Plan</span>
              <span className="hidden xl:inline">Plan Only</span>
              {inPlanFactoryCount > 0 && (
                <span className="cad-num text-[10px] opacity-90">({inPlanFactoryCount})</span>
              )}
            </button>
          </div>

          {/* Compact Display preferences popover (hosts Raw Names toggle without cluttering top bar) */}
          <div ref={displayMenuRef} className="relative shrink-0">
            <button
              type="button"
              onClick={() => setDisplayMenuOpen((o) => !o)}
              aria-expanded={displayMenuOpen}
              aria-label="Display preferences"
              className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border px-2 py-1 font-mono text-[11px] transition ${
                showRawStationNames || displayMenuOpen
                  ? 'border-sky-500/45 bg-sky-500/15 text-sky-200'
                  : 'border-[#243349] bg-[#0e141f] text-slate-400 hover:border-slate-500 hover:text-slate-200'
              }`}
              title="Display preferences (station label format)"
            >
              <SlidersHorizontal className="h-3.5 w-3.5 shrink-0" />
              <span className="hidden xl:inline">Display</span>
              {showRawStationNames && (
                <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />
              )}
            </button>

            {displayMenuOpen && (
              <div className="cad-panel absolute right-0 top-9 z-40 w-64 space-y-2 rounded-lg p-3 shadow-2xl">
                <div className="flex items-center justify-between border-b border-[#1e2a3d] pb-1.5">
                  <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-300">
                    Display Options
                  </span>
                  <button
                    type="button"
                    onClick={() => setDisplayMenuOpen(false)}
                    className="text-slate-400 hover:text-slate-200"
                    aria-label="Close display options"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
                <label className="flex cursor-pointer items-start justify-between gap-2.5 rounded border border-[#1e2a3d] bg-[#0e141f] px-2.5 py-2 transition hover:border-slate-600">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5 text-xs font-medium text-slate-200">
                      <Tag className="h-3 w-3 text-sky-400" />
                      <span>Raw Station Names</span>
                    </div>
                    <div className="mt-0.5 text-[10px] leading-snug text-slate-400">
                      Show raw in-game station names instead of structured factory/bay labels.
                    </div>
                  </div>
                  <input
                    type="checkbox"
                    checked={showRawStationNames}
                    onChange={toggleShowRawStationNames}
                    className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-sky-400"
                  />
                </label>
              </div>
            )}
          </div>

          {/* Staged Edits & Agent Proposals Pill */}
          <button
            type="button"
            onClick={() => setPatchReviewOpen(true)}
            className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded border px-2 py-1 font-mono text-[11px] transition sm:px-2.5 ${
              stagedOperations.length > 0 && pendingProposalCount > 0
                ? 'border-amber-400/60 bg-gradient-to-r from-amber-500/20 to-sky-500/20 text-amber-100 shadow-[0_0_12px_rgba(245,158,11,0.2)]'
                : pendingProposalCount > 0
                  ? 'border-sky-400/60 bg-sky-500/20 text-sky-100 shadow-[0_0_12px_rgba(56,189,248,0.22)]'
                  : stagedOperations.length > 0
                    ? 'border-amber-400/60 bg-amber-500/20 text-amber-200 shadow-[0_0_12px_rgba(245,158,11,0.18)]'
                    : 'border-[#243349] bg-[#0e141f] text-slate-400 hover:border-slate-500 hover:text-slate-200'
            }`}
            title={
              pendingProposalCount > 0
                ? `Review ${stagedOperations.length} staged edits and ${pendingProposalCount} pending proposals`
                : 'Review and export staged save edits'
            }
          >
            <Wrench className="h-3.5 w-3.5 shrink-0" />
            {pendingProposalCount > 0 ? (
              <>
                <span className="hidden items-center gap-1.5 xl:inline-flex">
                  <span>Edits</span>
                  <span className="text-slate-500">·</span>
                  <span className="cad-num text-amber-200">
                    {stagedOperations.length} staged
                  </span>
                  <span className="text-slate-500">·</span>
                  <span className="cad-num rounded bg-sky-400 px-1.5 py-0.2 text-[10px] font-semibold text-slate-950">
                    {pendingProposalCount} proposed
                  </span>
                </span>
                <span className="inline-flex items-center gap-1 xl:hidden">
                  <span>Edits</span>
                  {stagedOperations.length > 0 && (
                    <span className="cad-num rounded bg-amber-400 px-1.5 py-0.2 text-[10px] font-semibold text-slate-950">
                      {stagedOperations.length}
                    </span>
                  )}
                  <span className="cad-num rounded bg-sky-400 px-1.5 py-0.2 text-[10px] font-semibold text-slate-950">
                    {pendingProposalCount}P
                  </span>
                </span>
              </>
            ) : (
              <>
                <span className="hidden sm:inline">Edits</span>
                <span
                  className={`cad-num rounded px-1.5 py-0.2 text-[10px] font-semibold ${
                    stagedOperations.length > 0
                      ? 'bg-amber-400 text-slate-950'
                      : 'bg-slate-800 text-slate-300'
                  }`}
                >
                  {stagedOperations.length}
                </span>
              </>
            )}
          </button>

          {/* Show Access Key button in top bar only when server requires a key that is missing */}
          {((apiKeyRequired && !hasStoredKey) || apiKeyOpen) && (
            <div className="relative shrink-0">
              <button
                type="button"
                onClick={() => setApiKeyOpen((o) => !o)}
                className={`rounded border p-1.5 transition ${
                  apiKeyRequired && !hasStoredKey
                    ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
                    : hasStoredKey
                      ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                      : 'border-[#243349] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                }`}
                title="Access key required for editing actions"
                aria-label="Configure server access key"
              >
                <KeyRound className="h-3.5 w-3.5" />
              </button>

              {apiKeyOpen && (
                <form
                  onSubmit={handleSaveApiKey}
                  className="cad-panel absolute right-0 top-9 z-40 w-72 space-y-2.5 rounded-lg p-3 shadow-2xl"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-[11px] font-semibold uppercase text-slate-200">
                      Server Access Key
                    </span>
                    <button
                      type="button"
                      onClick={() => setApiKeyOpen(false)}
                      className="text-slate-400 hover:text-slate-200"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <input
                    type="password"
                    value={apiKeyDraft}
                    onChange={(e) => setApiKeyDraft(e.target.value)}
                    placeholder="Enter server access key (saved locally)"
                    className="w-full rounded border border-[#243349] bg-[#080c12] px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder-slate-500 focus:border-amber-400 focus:outline-none"
                  />
                  <div className="flex justify-end gap-1.5">
                    <button
                      type="button"
                      onClick={() => {
                        setApiKeyDraft('');
                        setStoredApiKey('');
                        setHasStoredKey(false);
                        setApiKeyOpen(false);
                      }}
                      className="rounded border border-[#243349] px-2 py-1 font-mono text-[11px] text-slate-400 hover:text-slate-200"
                    >
                      Clear
                    </button>
                    <button
                      type="submit"
                      className="rounded border border-amber-500/45 bg-amber-500/20 px-2.5 py-1 font-mono text-[11px] text-amber-200 hover:bg-amber-500/30"
                    >
                      Save Key
                    </button>
                  </div>
                </form>
              )}
            </div>
          )}
        </div>
      </header>

      {snapshotError && (
        <div
          role="alert"
          className="z-30 flex shrink-0 items-center justify-between gap-3 border-b border-rose-500/45 bg-rose-500/15 px-3 py-1.5 font-mono text-[11px] text-rose-200"
        >
          <span className="truncate">Snapshot activation failed: {snapshotError}</span>
          <button
            type="button"
            onClick={() => setSnapshotError(null)}
            className="shrink-0 rounded border border-rose-500/40 px-1.5 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/20"
            aria-label="Dismiss snapshot activation error"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Main Workspace Area: Docked Desktop Rail + Mobile Slide-Over Drawer + Active View */}
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {/* Desktop Permanent Docked Navigation Rail (md+) */}
        <aside
          className={`hidden shrink-0 flex-col overflow-hidden border-r border-[#1e2a3d] bg-[#0b1019] transition-[width] duration-200 ease-out md:flex ${
            sidebarCollapsed ? 'w-14' : 'w-52'
          }`}
        >
          <nav className="flex-1 space-y-3 overflow-y-auto px-2 py-3">
            {GROUP_ORDER.map((group, groupIdx) => {
              const items = viewsByGroup.get(group) ?? [];
              if (items.length === 0) return null;
              return (
                <div key={group} className="space-y-1">
                  {!sidebarCollapsed ? (
                    <div className="px-2 font-mono text-[9px] font-semibold uppercase tracking-widest text-slate-500">
                      {GROUP_LABELS[group]}
                    </div>
                  ) : (
                    groupIdx > 0 && <div className="mx-1.5 my-1.5 border-t border-[#1e2a3d]/70" />
                  )}
                  {items.map((view) => {
                    const Icon = getViewIcon(view);
                    const isActive = activeView === view.id;
                    return (
                      <button
                        key={view.id}
                        type="button"
                        onClick={() => setActiveView(view.id as ViewId)}
                        title={view.label}
                        aria-label={view.label}
                        className={`flex w-full items-center rounded-md py-2 text-xs transition ${
                          sidebarCollapsed ? 'justify-center px-0' : 'gap-2.5 px-2.5'
                        } ${
                          isActive
                            ? 'border border-amber-500/40 bg-amber-500/15 font-medium text-amber-200'
                            : 'border border-transparent text-slate-400 hover:bg-slate-800/60 hover:text-slate-100'
                        }`}
                      >
                        <Icon className="h-4 w-4 shrink-0" />
                        {!sidebarCollapsed && <span className="truncate">{view.label}</span>}
                      </button>
                    );
                  })}
                </div>
              );
            })}
          </nav>

          {/* Dedicated Alert Center Trigger + Sidebar Collapse/Expand Toggle */}
          <div className="space-y-1.5 border-t border-[#1e2a3d] p-2">
            <button
              type="button"
              onClick={() => setAlertDrawerOpen(!alertDrawerOpen)}
              title={
                alertCounts.critical > 0 || alertCounts.warning > 0
                  ? `Open Alert Center (${alertCounts.critical} critical, ${alertCounts.warning} warning)`
                  : 'Open Alert Center'
              }
              aria-label="Open Alert Center"
              className={`flex w-full items-center rounded-md border py-2 text-xs transition ${
                sidebarCollapsed ? 'justify-center px-0' : 'justify-between px-2.5'
              } ${
                alertDrawerOpen
                  ? 'border-rose-500/50 bg-rose-500/15 text-rose-200'
                  : alertCounts.critical > 0
                    ? 'border-rose-500/35 bg-rose-500/10 text-rose-200 hover:bg-rose-500/15'
                    : alertCounts.warning > 0
                      ? 'border-amber-500/30 bg-amber-500/10 text-amber-200 hover:bg-amber-500/15'
                      : 'border-transparent text-slate-400 hover:bg-slate-800/60 hover:text-slate-100'
              }`}
            >
              <span
                className={`relative flex items-center ${
                  sidebarCollapsed ? 'justify-center' : 'gap-2.5'
                }`}
              >
                <Bell className="h-4 w-4 shrink-0" />
                {sidebarCollapsed && (alertCounts.critical > 0 || alertCounts.warning > 0) && (
                  <span
                    className={`absolute -right-1 -top-1 h-2 w-2 rounded-full border border-[#0b1019] ${
                      alertCounts.critical > 0 ? 'bg-rose-500' : 'bg-amber-400'
                    }`}
                  />
                )}
                {!sidebarCollapsed && <span>Alerts</span>}
              </span>
              {!sidebarCollapsed && (
                <span className="flex items-center gap-1 font-mono text-[10px]">
                  {alertCounts.critical > 0 && (
                    <span className="cad-num rounded bg-rose-500 px-1.5 py-0.5 font-semibold text-white">
                      {alertCounts.critical}
                    </span>
                  )}
                  {alertCounts.warning > 0 && (
                    <span className="cad-num rounded bg-amber-400 px-1.5 py-0.5 font-semibold text-slate-950">
                      {alertCounts.warning}
                    </span>
                  )}
                  {alertCounts.critical === 0 && alertCounts.warning === 0 && (
                    <span className="cad-num text-slate-500">0</span>
                  )}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={toggleSidebarCollapsed}
              className={`flex w-full items-center rounded-md border border-transparent py-1.5 text-xs text-slate-400 transition hover:border-[#243349] hover:bg-slate-800/60 hover:text-slate-100 ${
                sidebarCollapsed ? 'justify-center px-0' : 'gap-2.5 px-2.5'
              }`}
              title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
              aria-label={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
              aria-expanded={!sidebarCollapsed}
            >
              {sidebarCollapsed ? (
                <PanelLeftOpen className="h-4 w-4 shrink-0" />
              ) : (
                <>
                  <PanelLeftClose className="h-4 w-4 shrink-0" />
                  <span className="truncate font-mono text-[11px]">Collapse</span>
                </>
              )}
            </button>
          </div>
        </aside>

        {/* Mobile Slide-Over Navigation Drawer (< md) */}
        {mobileNavOpen && (
          <div
            className="fixed inset-0 z-40 flex md:hidden"
            role="dialog"
            aria-modal="true"
            aria-label="Mobile navigation menu"
          >
            <div
              className="fixed inset-0 bg-black/70 backdrop-blur-[1px]"
              onClick={() => setMobileNavOpen(false)}
            />
            <aside className="relative z-10 flex h-full w-64 max-w-[82vw] flex-col border-r border-[#1e2a3d] bg-[#0b1019] shadow-2xl">
              <div className="flex h-12 shrink-0 items-center justify-between border-b border-[#1e2a3d] px-3">
                <div className="flex items-center gap-2">
                  <div className="flex h-7 w-7 items-center justify-center rounded border border-amber-500/45 bg-amber-500/15 font-mono text-xs font-bold text-amber-300">
                    SM
                  </div>
                  <div>
                    <div className="font-mono text-xs font-semibold tracking-wider text-slate-100">
                      SATISFACTORY MAPPER
                    </div>
                    <div className="font-mono text-[9px] tracking-wide text-slate-500">
                      {sseStatus === 'connected' ? 'Satisfactory 1.2.6' : sseLabel}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setMobileNavOpen(false)}
                  className="rounded border border-[#243349] p-1 text-slate-400 hover:border-slate-500 hover:text-slate-100"
                  aria-label="Close navigation menu"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              <nav className="flex-1 space-y-4 overflow-y-auto px-2.5 py-3">
                {GROUP_ORDER.map((group) => {
                  const items = viewsByGroup.get(group) ?? [];
                  if (items.length === 0) return null;
                  return (
                    <div key={group} className="space-y-1">
                      <div className="px-2 font-mono text-[9px] font-semibold uppercase tracking-widest text-slate-500">
                        {GROUP_LABELS[group]}
                      </div>
                      {items.map((view) => {
                        const Icon = getViewIcon(view);
                        const isActive = activeView === view.id;
                        return (
                          <button
                            key={view.id}
                            type="button"
                            onClick={() => {
                              setActiveView(view.id as ViewId);
                              setMobileNavOpen(false);
                            }}
                            className={`flex w-full items-center gap-2.5 rounded-md px-2.5 py-2.5 text-xs transition ${
                              isActive
                                ? 'border border-amber-500/40 bg-amber-500/15 font-medium text-amber-200'
                                : 'border border-transparent text-slate-300 hover:bg-slate-800/60 hover:text-slate-100'
                            }`}
                          >
                            <Icon className="h-4 w-4 shrink-0" />
                            <span className="truncate">{view.label}</span>
                          </button>
                        );
                      })}
                    </div>
                  );
                })}
              </nav>

              <div className="space-y-2 border-t border-[#1e2a3d] p-2.5">
                <button
                  type="button"
                  onClick={() => {
                    setAlertDrawerOpen(true);
                    setMobileNavOpen(false);
                  }}
                  className={`flex w-full items-center justify-between rounded-md border px-2.5 py-2.5 text-xs transition ${
                    alertCounts.critical > 0
                      ? 'border-rose-500/35 bg-rose-500/10 text-rose-200 hover:bg-rose-500/15'
                      : alertCounts.warning > 0
                        ? 'border-amber-500/30 bg-amber-500/10 text-amber-200 hover:bg-amber-500/15'
                        : 'border-[#1e2a3d] bg-[#0e141f] text-slate-300 hover:bg-slate-800/60'
                  }`}
                >
                  <span className="flex items-center gap-2.5">
                    <Bell className="h-4 w-4 shrink-0" />
                    <span>Alert Center</span>
                  </span>
                  <span className="flex items-center gap-1 font-mono text-[10px]">
                    {alertCounts.critical > 0 && (
                      <span className="cad-num rounded bg-rose-500 px-1.5 py-0.5 font-semibold text-white">
                        {alertCounts.critical}
                      </span>
                    )}
                    {alertCounts.warning > 0 && (
                      <span className="cad-num rounded bg-amber-400 px-1.5 py-0.5 font-semibold text-slate-950">
                        {alertCounts.warning}
                      </span>
                    )}
                    {alertCounts.critical === 0 && alertCounts.warning === 0 && (
                      <span className="cad-num text-slate-500">0</span>
                    )}
                  </span>
                </button>
              </div>
            </aside>
          </div>
        )}

        {/* Active View Viewport */}
        <main className="relative min-w-0 flex-1 overflow-auto bg-[#080c12]">
          {children}
        </main>
      </div>

      {/* Global Quick-Search Command Palette */}
      {searchOpen && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center bg-black/70 px-3 pt-12 backdrop-blur-[2px] sm:pt-20"
          onClick={(e) => {
            if (e.target === e.currentTarget) setSearchOpen(false);
          }}
        >
          <div className="cad-panel w-full max-w-xl overflow-hidden rounded-lg shadow-2xl">
            <div className="flex items-center gap-2.5 border-b border-[#1e2a3d] bg-[#0b1019] px-3.5 py-2.5">
              <Search className="h-4 w-4 text-amber-400" />
              <input
                ref={searchInputRef}
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'ArrowDown') {
                    e.preventDefault();
                    setActiveSearchIdx((i) => Math.min(i + 1, Math.max(0, searchHits.length - 1)));
                  } else if (e.key === 'ArrowUp') {
                    e.preventDefault();
                    setActiveSearchIdx((i) => Math.max(0, i - 1));
                  } else if (e.key === 'Enter' && searchHits[activeSearchIdx]) {
                    e.preventDefault();
                    executeSearchHit(searchHits[activeSearchIdx]);
                  }
                }}
                placeholder="Search factories, items, stations, or trains..."
                className="flex-1 bg-transparent text-sm text-slate-100 placeholder-slate-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => setSearchOpen(false)}
                className="text-slate-400 hover:text-slate-200"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="max-h-80 overflow-y-auto p-1.5">
              {searchLoading && searchHits.length === 0 ? (
                <div className="px-3 py-6 text-center font-mono text-xs text-slate-400">
                  Indexing factories, items, stations, and trains...
                </div>
              ) : searchHits.length === 0 ? (
                <div className="px-3 py-6 text-center font-mono text-xs text-slate-500">
                  No matching entities found.
                </div>
              ) : (
                searchHits.map((hit, idx) => {
                  const Icon =
                    hit.kind === 'factory'
                      ? Factory
                      : hit.kind === 'train'
                        ? TrainFront
                        : hit.kind === 'station'
                          ? MapPin
                          : Package;
                  const active = idx === activeSearchIdx;
                  return (
                    <button
                      key={hit.id}
                      type="button"
                      onMouseEnter={() => setActiveSearchIdx(idx)}
                      onClick={() => executeSearchHit(hit)}
                      className={`flex w-full items-center justify-between gap-3 rounded px-3 py-2 text-left text-xs ${
                        active ? 'bg-amber-500/15 text-amber-100' : 'text-slate-200 hover:bg-slate-800/70'
                      }`}
                    >
                      <div className="flex min-w-0 items-center gap-2.5">
                        <Icon className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                        <div className="min-w-0">
                          <div className="truncate font-medium">{hit.title}</div>
                          <div className="truncate font-mono text-[10px] text-slate-400">
                            {hit.subtitle}
                          </div>
                        </div>
                      </div>
                      <span className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[9px] uppercase text-slate-400">
                        {hit.kind}
                      </span>
                    </button>
                  );
                })
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
