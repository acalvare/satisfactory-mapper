import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Box,
  ChevronDown,
  ChevronRight,
  Columns3,
  Crosshair,
  Droplets,
  Factory,
  Filter,
  Layers,
  List,
  Loader2,
  MapPin,
  Package,
  RefreshCw,
  Scale,
  Search,
  Sparkles,
  Table2,
  TrainFront,
  Trash2,
  Warehouse,
  X,
} from 'lucide-react';
import {
  api,
  type BalanceSheetResponse,
  type ItemBalanceRow,
  type ItemLocationsResponse,
  type ItemTierKey,
  type Schemas,
} from '../../api/client';
import { useAppStore } from '../../store';
import { formatNumber } from '../../components/telemetry';
import { Sparkline } from '../../components/Sparkline';

type ItemLocationEntry = Schemas['ItemLocationEntry'];

type BalanceItemWithHistory = ItemBalanceRow & {
  sparkline_live_prod?: number[];
  sparkline_net?: number[];
  delta_live_prod?: number | null;
  delta_net?: number | null;
  history_snapshot_count?: number;
};

function formatDeltaRate(delta: number, fluid: boolean): string {
  const sign = delta > 0 ? '+' : '';
  const suffix = fluid ? ' m3/m' : '/m';
  const abs = Math.abs(delta);
  if (abs >= 10_000) {
    return `${sign}${(delta / 1_000).toFixed(1)}k${suffix}`;
  }
  const decimals = Math.abs(delta - Math.round(delta)) < 0.05 ? 0 : 1;
  return `${sign}${formatNumber(delta, decimals)}${suffix}`;
}

type SortKey =
  | 'display_name'
  | 'tier_rank'
  | 'max_prod'
  | 'live_prod'
  | 'max_cons'
  | 'live_cons'
  | 'net_live'
  | 'rail_capacity'
  | 'sink_rate'
  | 'stored_total';

type StatusFilter = 'all' | 'deficit' | 'surplus' | 'balanced' | 'unused';
type FormFilter = 'all' | 'solid' | 'fluid';
type ViewMode = 'grouped' | 'flat';
type TableLayoutMode = 'compact' | 'full';

interface TierMeta {
  key: ItemTierKey;
  code: string;
  chipLabel: string;
  label: string;
  rank: number;
  defaultExpanded: boolean;
  pillClass: string;
  chipActiveClass: string;
  headerAccentClass: string;
}

const TIER_ORDER: ReadonlyArray<TierMeta> = [
  {
    key: 'project',
    code: 'T5',
    chipLabel: 'T5 Project',
    label: 'Space Elevator / Endgame',
    rank: 6,
    defaultExpanded: true,
    pillClass: 'bg-purple-500/15 text-purple-300 border-purple-500/45',
    chipActiveClass: 'bg-purple-500/20 text-purple-200 border-purple-400/60',
    headerAccentClass: 'border-l-purple-400',
  },
  {
    key: 'advanced',
    code: 'T4',
    chipLabel: 'T4 Advanced',
    label: 'Advanced Components',
    rank: 5,
    defaultExpanded: true,
    pillClass: 'bg-sky-500/15 text-sky-300 border-sky-500/45',
    chipActiveClass: 'bg-sky-500/20 text-sky-200 border-sky-400/60',
    headerAccentClass: 'border-l-sky-400',
  },
  {
    key: 'mid_tier',
    code: 'T3',
    chipLabel: 'T3 Mid-Tier',
    label: 'Mid-Tier Intermediates',
    rank: 4,
    defaultExpanded: true,
    pillClass: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/45',
    chipActiveClass: 'bg-indigo-500/20 text-indigo-200 border-indigo-400/60',
    headerAccentClass: 'border-l-indigo-400',
  },
  {
    key: 'basic',
    code: 'T2',
    chipLabel: 'T2 Basic',
    label: 'Basic Parts & Ingots',
    rank: 3,
    defaultExpanded: false,
    pillClass: 'bg-slate-600/25 text-slate-300 border-slate-500/45',
    chipActiveClass: 'bg-slate-500/25 text-slate-100 border-slate-400/60',
    headerAccentClass: 'border-l-slate-400',
  },
  {
    key: 'raw',
    code: 'T1',
    chipLabel: 'T1 Raw',
    label: 'Raw Resources & Fluids',
    rank: 2,
    defaultExpanded: false,
    pillClass: 'bg-amber-500/15 text-amber-300 border-amber-500/45',
    chipActiveClass: 'bg-amber-500/20 text-amber-200 border-amber-400/60',
    headerAccentClass: 'border-l-amber-400',
  },
  {
    key: 'fuel',
    code: 'FUEL',
    chipLabel: 'FUEL',
    label: 'Fuels, Power & Byproducts',
    rank: 1,
    defaultExpanded: false,
    pillClass: 'bg-orange-500/15 text-orange-300 border-orange-500/45',
    chipActiveClass: 'bg-orange-500/20 text-orange-200 border-orange-400/60',
    headerAccentClass: 'border-l-orange-400',
  },
];

const TIER_BY_KEY: Record<ItemTierKey, TierMeta> = Object.fromEntries(
  TIER_ORDER.map((t) => [t.key, t]),
) as Record<ItemTierKey, TierMeta>;

const ALL_TIER_KEYS: ReadonlyArray<ItemTierKey> = TIER_ORDER.map((t) => t.key);
const HIGH_LEVEL_TIERS: ReadonlyArray<ItemTierKey> = ['project', 'advanced', 'mid_tier'];

const VIEW_MODE_STORAGE_KEY = 'satisfactory_mapper_balance_view_mode_v1';
const TABLE_LAYOUT_STORAGE_KEY = 'satisfactory_mapper_balance_table_layout_v1';
const EXPANDED_TIERS_STORAGE_KEY = 'satisfactory_mapper_balance_expanded_tiers_v1';
const API_KEY_STORAGE_KEY = 'satisfactory_mapper_api_key';

function defaultExpandedState(): Record<ItemTierKey, boolean> {
  return {
    project: true,
    advanced: true,
    mid_tier: true,
    basic: false,
    raw: false,
    fuel: false,
  };
}

function readStoredViewMode(): ViewMode {
  try {
    const raw = window.localStorage.getItem(VIEW_MODE_STORAGE_KEY);
    if (raw === 'flat' || raw === 'grouped') return raw;
  } catch {
    // Ignore storage read errors
  }
  return 'grouped';
}

function readStoredTableLayout(): TableLayoutMode {
  try {
    const raw = window.localStorage.getItem(TABLE_LAYOUT_STORAGE_KEY);
    if (raw === 'full' || raw === 'compact') return raw;
  } catch {
    // Ignore storage read errors
  }
  return 'compact';
}

async function fetchCachedItemIconClasses(signal?: AbortSignal): Promise<Set<string>> {
  try {
    const headers: Record<string, string> = { Accept: 'application/json' };
    try {
      const apiKey = window.localStorage.getItem(API_KEY_STORAGE_KEY)?.trim();
      if (apiKey) headers['X-API-Key'] = apiKey;
    } catch {
      // Ignore storage read errors
    }
    const res = await fetch('/api/settings/item-icons/status', { headers, signal });
    if (!res.ok) return new Set();
    const payload = (await res.json()) as { cached_item_classes?: unknown };
    if (Array.isArray(payload?.cached_item_classes)) {
      return new Set(
        payload.cached_item_classes.filter(
          (val): val is string => typeof val === 'string' && val.length > 0,
        ),
      );
    }
  } catch {
    // Fail silently so missing icon cache never breaks the balance sheet
  }
  return new Set();
}

function readStoredExpandedTiers(): Record<ItemTierKey, boolean> {
  const defaults = defaultExpandedState();
  try {
    const raw = window.localStorage.getItem(EXPANDED_TIERS_STORAGE_KEY);
    if (!raw) return defaults;
    const parsed = JSON.parse(raw) as Partial<Record<ItemTierKey, unknown>>;
    if (parsed && typeof parsed === 'object') {
      const merged = { ...defaults };
      for (const key of ALL_TIER_KEYS) {
        if (typeof parsed[key] === 'boolean') {
          merged[key] = parsed[key] as boolean;
        }
      }
      return merged;
    }
  } catch {
    // Ignore malformed localStorage state
  }
  return defaults;
}

function getTierMeta(tier: ItemTierKey | undefined): TierMeta {
  if (tier && tier in TIER_BY_KEY) {
    return TIER_BY_KEY[tier];
  }
  return TIER_BY_KEY.basic;
}

function isFluidRow(row: ItemBalanceRow): boolean {
  return row.unit === 'm3/min' || row.form === 'RF_LIQUID' || row.form === 'RF_GAS';
}

function formatStored(value: number, isFluid: boolean): string {
  const unit = isFluid ? 'm3' : 'items';
  return `${formatNumber(value, isFluid ? 1 : 0)} ${unit}`;
}

function formatCompactBuffer(value: number, isFluid: boolean): string {
  const suffix = isFluid ? ' m3' : '';
  if (!Number.isFinite(value) || value <= 0) {
    return `0${suffix}`;
  }
  if (value >= 1_000_000) {
    return `${(value / 1_000_000).toFixed(1)}M${suffix}`;
  }
  if (value >= 1_000) {
    return `${(value / 1_000).toFixed(1)}k${suffix}`;
  }
  return `${formatNumber(value, isFluid ? 1 : 0)}${suffix}`;
}

function formatCompactRate(value: number): string {
  if (!Number.isFinite(value)) return '0';
  if (Math.abs(value) >= 10_000) {
    return `${(value / 1_000).toFixed(1)}k`;
  }
  return formatNumber(value, 1);
}

function formatProducerConsumerText(producers: number, consumers: number): string {
  const pLabel = producers === 1 ? 'producer' : 'producers';
  const cLabel = consumers === 1 ? 'consumer' : 'consumers';
  return `${producers} ${pLabel} · ${consumers} ${cLabel}`;
}

function ItemIconBadge({
  itemClass,
  displayName,
  color,
  size,
  cachedIcons,
  failedIcons,
  onIconError,
}: {
  itemClass: string;
  displayName: string;
  color: string;
  size: 20 | 24;
  cachedIcons: Set<string>;
  failedIcons: Set<string>;
  onIconError: (itemClass: string) => void;
}) {
  const showImage = cachedIcons.has(itemClass) && !failedIcons.has(itemClass);
  const boxClass = size === 24 ? 'h-6 w-6' : 'h-5 w-5';
  const dotClass = size === 24 ? 'h-3 w-3' : 'h-2.5 w-2.5';

  if (showImage) {
    return (
      <span
        className={`inline-flex ${boxClass} shrink-0 items-center justify-center overflow-hidden rounded bg-[#0a1019] ring-1 ring-white/10`}
        title={displayName}
      >
        <img
          src={`/api/assets/item-icons/${encodeURIComponent(itemClass)}.png`}
          alt=""
          loading="lazy"
          decoding="async"
          onError={() => onIconError(itemClass)}
          className="h-full w-full object-contain p-0.5"
        />
      </span>
    );
  }

  return (
    <span
      className={`inline-flex ${boxClass} shrink-0 items-center justify-center rounded-full border border-white/15 bg-[#0a1019]`}
      title={displayName}
    >
      <span
        className={`${dotClass} rounded-full`}
        style={{ backgroundColor: color || '#64748b' }}
      />
    </span>
  );
}

function statusPillClass(status: ItemBalanceRow['status']): string {
  switch (status) {
    case 'surplus':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'deficit':
      return 'bg-rose-500/15 text-rose-300 border-rose-500/45';
    case 'balanced':
      return 'bg-sky-500/15 text-sky-300 border-sky-500/40';
    default:
      return 'bg-slate-700/35 text-slate-400 border-slate-600/50';
  }
}

function statusLabel(st: StatusFilter): string {
  switch (st) {
    case 'all':
      return 'All';
    case 'deficit':
      return 'Deficits';
    case 'surplus':
      return 'Surplus';
    case 'balanced':
      return 'Balanced';
    case 'unused':
      return 'Unused';
  }
}

function locationKindMeta(kind: ItemLocationEntry['kind']) {
  switch (kind) {
    case 'producer':
      return {
        label: 'Producer',
        icon: Factory,
        cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
      };
    case 'consumer':
      return {
        label: 'Consumer',
        icon: Box,
        cls: 'bg-sky-500/15 text-sky-300 border-sky-500/40',
      };
    case 'platform':
      return {
        label: 'Train Station',
        icon: MapPin,
        cls: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
      };
    case 'freight_car':
      return {
        label: 'Train Car',
        icon: TrainFront,
        cls: 'bg-violet-500/15 text-violet-300 border-violet-500/40',
      };
    case 'storage':
      return {
        label: 'Storage',
        icon: Warehouse,
        cls: 'bg-slate-600/25 text-slate-300 border-slate-500/40',
      };
    case 'sink':
      return {
        label: 'AWESOME Sink',
        icon: Trash2,
        cls: 'bg-rose-500/15 text-rose-300 border-rose-500/40',
      };
  }
}

export function BalanceSheetView() {
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const planOnly = useAppStore((s) => s.planOnly);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const searchQuery = useAppStore((s) => s.balanceSearchQuery);
  const setSearchQuery = useAppStore((s) => s.setBalanceSearchQuery);
  const selectedItemClass = useAppStore((s) => s.selectedBalanceItemClass);
  const setSelectedItemClass = useAppStore((s) => s.setSelectedBalanceItemClass);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setLayerVisibility = useAppStore((s) => s.setLayerVisibility);

  const [data, setData] = useState<BalanceSheetResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [viewMode, setViewMode] = useState<ViewMode>(readStoredViewMode);
  const [tableLayout, setTableLayout] = useState<TableLayoutMode>(readStoredTableLayout);
  const [expandedTiers, setExpandedTiers] =
    useState<Record<ItemTierKey, boolean>>(readStoredExpandedTiers);
  const [selectedTiers, setSelectedTiers] = useState<Set<ItemTierKey>>(
    () => new Set(ALL_TIER_KEYS),
  );

  const [cachedIcons, setCachedIcons] = useState<Set<string>>(() => new Set());
  const [failedIcons, setFailedIcons] = useState<Set<string>>(() => new Set());

  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
  const [formFilter, setFormFilter] = useState<FormFilter>('all');
  const [sortKey, setSortKey] = useState<SortKey>('net_live');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');

  const [locations, setLocations] = useState<ItemLocationsResponse | null>(null);
  const [locationsLoading, setLocationsLoading] = useState(false);
  const [locationsError, setLocationsError] = useState<string | null>(null);

  useEffect(() => {
    try {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, viewMode);
    } catch {
      // Ignore storage write errors
    }
  }, [viewMode]);

  useEffect(() => {
    try {
      window.localStorage.setItem(TABLE_LAYOUT_STORAGE_KEY, tableLayout);
    } catch {
      // Ignore storage write errors
    }
  }, [tableLayout]);

  useEffect(() => {
    try {
      window.localStorage.setItem(EXPANDED_TIERS_STORAGE_KEY, JSON.stringify(expandedTiers));
    } catch {
      // Ignore storage write errors
    }
  }, [expandedTiers]);

  useEffect(() => {
    const ctrl = new AbortController();
    setFailedIcons(new Set());
    void fetchCachedItemIconClasses(ctrl.signal).then((iconSet) => {
      if (!ctrl.signal.aborted) {
        setCachedIcons(iconSet);
      }
    });
    return () => ctrl.abort();
  }, [dataVersion]);

  useEffect(() => {
    if (!selectedItemClass) return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === 'Escape') {
        setSelectedItemClass(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selectedItemClass, setSelectedItemClass]);

  const handleIconError = useCallback((itemClass: string) => {
    setFailedIcons((prev) => {
      if (prev.has(itemClass)) return prev;
      const next = new Set(prev);
      next.add(itemClass);
      return next;
    });
  }, []);

  const fetchBalance = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const res = await api.getBalanceSheet(
          { hide_legacy: hideLegacy, plan_only: planOnly },
          signal,
        );
        setData(res);
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          setError((err as Error).message || 'Failed to load item balance sheet');
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [hideLegacy, planOnly],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void fetchBalance(ctrl.signal);
    return () => ctrl.abort();
  }, [fetchBalance, dataVersion]);

  useEffect(() => {
    if (!selectedItemClass) {
      setLocations(null);
      setLocationsError(null);
      return;
    }
    const ctrl = new AbortController();
    setLocationsLoading(true);
    setLocationsError(null);
    api
      .getItemLocations(selectedItemClass, {
        hide_legacy: hideLegacy,
        plan_only: planOnly,
        signal: ctrl.signal,
      })
      .then((res) => setLocations(res))
      .catch((err) => {
        if ((err as Error).name !== 'AbortError') {
          setLocationsError((err as Error).message || 'Failed to load item locations');
        }
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLocationsLoading(false);
      });
    return () => ctrl.abort();
  }, [selectedItemClass, dataVersion, hideLegacy, planOnly]);

  const items = data?.items ?? [];

  const summary = useMemo(() => {
    let deficit = 0;
    let surplus = 0;
    let balanced = 0;
    let sinking = 0;
    const byTier: Record<ItemTierKey, number> = {
      project: 0,
      advanced: 0,
      mid_tier: 0,
      basic: 0,
      raw: 0,
      fuel: 0,
    };
    for (const row of items) {
      if (row.status === 'deficit') deficit += 1;
      else if (row.status === 'surplus') surplus += 1;
      else if (row.status === 'balanced') balanced += 1;
      if (row.sink_rate > 0) sinking += 1;
      const tierKey: ItemTierKey = row.tier in byTier ? row.tier : 'basic';
      byTier[tierKey] += 1;
    }
    return { total: items.length, deficit, surplus, balanced, sinking, byTier };
  }, [items]);

  const isAllTiersSelected = selectedTiers.size === ALL_TIER_KEYS.length;
  const isHighLevelPresetActive =
    selectedTiers.size === HIGH_LEVEL_TIERS.length &&
    HIGH_LEVEL_TIERS.every((t) => selectedTiers.has(t));

  const toggleTierChip = (tier: ItemTierKey) => {
    setSelectedTiers((prev) => {
      const next = new Set(prev);
      if (next.has(tier)) {
        if (next.size === 1) {
          // Clicking the last active chip resets back to all tiers
          return new Set(ALL_TIER_KEYS);
        }
        next.delete(tier);
      } else {
        next.add(tier);
      }
      return next;
    });
  };

  const applyHighLevelPreset = () => {
    setSelectedTiers(new Set(HIGH_LEVEL_TIERS));
  };

  const resetAllTiers = () => {
    setSelectedTiers(new Set(ALL_TIER_KEYS));
  };

  const toggleTierExpanded = (tier: ItemTierKey) => {
    setExpandedTiers((prev) => ({ ...prev, [tier]: !prev[tier] }));
  };

  const expandAllTiers = () => {
    setExpandedTiers({
      project: true,
      advanced: true,
      mid_tier: true,
      basic: true,
      raw: true,
      fuel: true,
    });
  };

  const collapseAllTiers = () => {
    setExpandedTiers({
      project: false,
      advanced: false,
      mid_tier: false,
      basic: false,
      raw: false,
      fuel: false,
    });
  };

  const trimmedQuery = searchQuery.trim().toLowerCase();

  const filteredItems = useMemo(() => {
    const list = items.filter((row) => {
      const tierKey: ItemTierKey = row.tier in TIER_BY_KEY ? row.tier : 'basic';
      if (!selectedTiers.has(tierKey)) return false;
      if (statusFilter !== 'all' && row.status !== statusFilter) return false;
      const fluid = isFluidRow(row);
      if (formFilter === 'fluid' && !fluid) return false;
      if (formFilter === 'solid' && fluid) return false;
      if (trimmedQuery) {
        const hay =
          `${row.display_name} ${row.item_class} ${row.tier_code} ${row.tier_label}`.toLowerCase();
        if (!hay.includes(trimmedQuery)) return false;
      }
      return true;
    });

    const dir = sortDir === 'asc' ? 1 : -1;
    return [...list].sort((a, b) => {
      if (sortKey === 'display_name') {
        return a.display_name.localeCompare(b.display_name) * dir;
      }
      if (sortKey === 'tier_rank') {
        const diff = (a.tier_rank - b.tier_rank) * dir;
        if (diff !== 0) return diff;
        return a.display_name.localeCompare(b.display_name);
      }
      return (a[sortKey] - b[sortKey]) * dir;
    });
  }, [items, selectedTiers, trimmedQuery, statusFilter, formFilter, sortKey, sortDir]);

  const groupedSections = useMemo(() => {
    const buckets: Record<ItemTierKey, ItemBalanceRow[]> = {
      project: [],
      advanced: [],
      mid_tier: [],
      basic: [],
      raw: [],
      fuel: [],
    };
    for (const row of filteredItems) {
      const tierKey: ItemTierKey = row.tier in buckets ? row.tier : 'basic';
      buckets[tierKey].push(row);
    }

    return TIER_ORDER.map((meta) => {
      const rows = buckets[meta.key];
      let deficitCount = 0;
      let surplusCount = 0;
      for (const r of rows) {
        if (r.status === 'deficit') deficitCount += 1;
        else if (r.status === 'surplus') surplusCount += 1;
      }
      return {
        meta,
        rows,
        deficitCount,
        surplusCount,
      };
    }).filter((section) => section.rows.length > 0);
  }, [filteredItems]);

  const selectedRow = useMemo(
    () => items.find((r) => r.item_class === selectedItemClass) ?? null,
    [items, selectedItemClass],
  );

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir((prev) => (prev === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir(key === 'display_name' || key === 'net_live' ? 'asc' : 'desc');
    }
  };

  const renderSortIcon = (key: SortKey) => {
    if (sortKey !== key) return <ArrowUpDown className="h-3 w-3 opacity-40" />;
    return sortDir === 'asc' ? (
      <ArrowUp className="h-3 w-3 text-sky-400" />
    ) : (
      <ArrowDown className="h-3 w-3 text-sky-400" />
    );
  };

  const handleHighlightOnMap = (loc: ItemLocationEntry) => {
    if (loc.kind === 'platform') setLayerVisibility('stations', true);
    if (loc.kind === 'freight_car') setLayerVisibility('trains', true);
    if (loc.kind === 'producer' || loc.kind === 'consumer') {
      setLayerVisibility('factories', true);
    }
    const entityType =
      loc.kind === 'platform'
        ? 'station'
        : loc.kind === 'freight_car'
          ? 'train'
          : loc.factory_id
            ? 'factory'
            : 'point';
    focusMapOn(
      {
        x: loc.pos_m.x,
        y: loc.pos_m.y,
        zoom: 1.5,
        entityType,
        entityId: loc.factory_id ?? loc.entity_id,
        label: loc.label,
      },
      true,
    );
  };

  const handleInspectFactory = (loc: ItemLocationEntry) => {
    if (!loc.factory_id) return;
    setLayerVisibility('factories', true);
    setSelectedFactoryId(loc.factory_id);
    focusMapOn(
      {
        x: loc.pos_m.x,
        y: loc.pos_m.y,
        zoom: 1.4,
        entityType: 'factory',
        entityId: loc.factory_id,
        label: loc.factory_name ?? loc.label,
      },
      true,
    );
  };

  const renderItemRow = (row: ItemBalanceRow) => {
    const histRow = row as BalanceItemWithHistory;
    const fluid = isFluidRow(row);
    const isSelected = row.item_class === selectedItemClass;
    const tierMeta = getTierMeta(row.tier);
    const netTone =
      row.net_live > 0.05
        ? 'text-emerald-400'
        : row.net_live < -0.05
          ? 'text-rose-400'
          : 'text-slate-300';
    const netPrefix = row.net_live > 0.05 ? '+' : '';
    const unitSuffix = fluid ? ' m3/m' : '/m';

    const hasHistory = (histRow.history_snapshot_count ?? 0) >= 2;
    const prodSpark =
      hasHistory && (histRow.sparkline_live_prod?.length ?? 0) >= 2
        ? histRow.sparkline_live_prod!
        : null;
    const netSpark =
      hasHistory && (histRow.sparkline_net?.length ?? 0) >= 2
        ? histRow.sparkline_net!
        : null;
    const prodDelta =
      typeof histRow.delta_live_prod === 'number' && Number.isFinite(histRow.delta_live_prod)
        ? histRow.delta_live_prod
        : null;
    const netDelta =
      typeof histRow.delta_net === 'number' && Number.isFinite(histRow.delta_net)
        ? histRow.delta_net
        : null;
    const showProdDelta = prodDelta !== null && Math.abs(prodDelta) >= 0.5;
    const showNetDelta = netDelta !== null && Math.abs(netDelta) >= 0.5;
    const prodSparkColor =
      prodDelta !== null && prodDelta < -0.5 ? '#f43f5e' : '#34d399';
    const netSparkColor =
      netDelta !== null && netDelta > 0.5
        ? '#34d399'
        : netDelta !== null && netDelta < -0.5
          ? '#f43f5e'
          : row.net_live < -0.05
            ? '#f43f5e'
            : '#38bdf8';

    if (tableLayout === 'compact') {
      const prodPct =
        row.max_prod > 0 ? Math.max(0, Math.min(100, (row.live_prod / row.max_prod) * 100)) : null;
      const consPct =
        row.max_cons > 0 ? Math.max(0, Math.min(100, (row.live_cons / row.max_cons) * 100)) : null;

      const prodRateTone =
        row.max_prod <= 0 && row.live_prod <= 0
          ? 'text-slate-500'
          : prodPct !== null && prodPct < 50
            ? 'text-rose-300'
            : prodPct !== null && prodPct < 90
              ? 'text-amber-300'
              : 'text-emerald-300';

      const prodBarTone =
        prodPct !== null && prodPct < 50
          ? 'bg-rose-400/80'
          : prodPct !== null && prodPct < 90
            ? 'bg-amber-400/80'
            : 'bg-emerald-400/80';

      const netPillClass =
        row.net_live > 0.05
          ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
          : row.net_live < -0.05
            ? 'border-rose-500/45 bg-rose-500/15 text-rose-300'
            : 'border-slate-600/50 bg-slate-700/35 text-slate-300';

      const netDisplay =
        Math.abs(row.net_live) <= 0.05
          ? '0.0'
          : `${netPrefix}${formatCompactRate(row.net_live)}`;

      const itemMetaTooltip = fluid
        ? `Fluid (m3/min) · ID: ${row.item_class}`
        : `Stack size: ${row.stack_size} · ID: ${row.item_class}`;

      return (
        <tr
          key={row.item_class}
          onClick={() => setSelectedItemClass(isSelected ? null : row.item_class)}
          className={`cursor-pointer transition ${
            isSelected ? 'bg-sky-500/15' : 'hover:bg-[#101826]'
          }`}
        >
          {/* 1. Item */}
          <td className="px-3.5 py-2.5" title={itemMetaTooltip}>
            <div className="flex items-center gap-2.5">
              <ItemIconBadge
                itemClass={row.item_class}
                displayName={row.display_name}
                color={row.color}
                size={20}
                cachedIcons={cachedIcons}
                failedIcons={failedIcons}
                onIconError={handleIconError}
              />
              <div className="min-w-0">
                <div className="flex items-center gap-1.5">
                  {viewMode === 'flat' && (
                    <span
                      title={row.tier_label || tierMeta.label}
                      className={`inline-flex shrink-0 rounded border px-1.5 py-0.25 font-mono text-[9px] font-semibold uppercase tracking-wider ${tierMeta.pillClass}`}
                    >
                      {row.tier_code || tierMeta.code}
                    </span>
                  )}
                  <span className="truncate font-medium text-slate-100">{row.display_name}</span>
                  {fluid && (
                    <span
                      title="Fluid / Gas (measured in m3/min)"
                      className="inline-flex shrink-0 items-center gap-0.5 rounded border border-cyan-500/35 bg-cyan-500/10 px-1 py-0.25 font-mono text-[9px] text-cyan-300"
                    >
                      <Droplets className="h-2.5 w-2.5" />
                      m3
                    </span>
                  )}
                </div>
                <div className="mt-0.5 font-mono text-[10px] text-slate-500">
                  {formatProducerConsumerText(row.producer_count, row.consumer_count)}
                </div>
              </div>
            </div>
          </td>

          {/* 2. Prod /m */}
          <td
            className="cad-num whitespace-nowrap px-3 py-2.5 text-right"
            title={
              prodPct !== null
                ? `Live production: ${formatNumber(row.live_prod, 1)} / ${formatNumber(row.max_prod, 1)} max (${Math.round(prodPct)}%)`
                : 'No production'
            }
          >
            <div className={`font-semibold leading-tight ${prodRateTone}`}>
              {formatCompactRate(row.live_prod)}
            </div>
            <div className="mt-0.5 font-mono text-[10px] leading-tight text-slate-500">
              / {formatCompactRate(row.max_prod)} max
            </div>
            {prodPct !== null && (
              <div className="ml-auto mt-1 h-1 w-14 overflow-hidden rounded-full bg-slate-800/90">
                <div
                  className={`h-full rounded-full transition-all ${prodBarTone}`}
                  style={{ width: `${prodPct}%` }}
                />
              </div>
            )}
            {prodSpark && (
              <div className="mt-1 flex items-center justify-end gap-1.5">
                <Sparkline
                  values={prodSpark}
                  width={44}
                  height={14}
                  strokeColor={prodSparkColor}
                  fillArea
                  interactive={false}
                  showLastDot
                  unit={unitSuffix}
                  ariaLabel={`${row.display_name} live production trend`}
                />
                {showProdDelta && prodDelta !== null && (
                  <span
                    className={`rounded border px-1 py-0.25 font-mono text-[9px] font-semibold leading-none ${
                      prodDelta > 0
                        ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                        : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                    }`}
                  >
                    {formatDeltaRate(prodDelta, fluid)}
                  </span>
                )}
              </div>
            )}
          </td>

          {/* 3. Cons /m */}
          <td
            className="cad-num whitespace-nowrap px-3 py-2.5 text-right"
            title={
              consPct !== null
                ? `Live consumption: ${formatNumber(row.live_cons, 1)} / ${formatNumber(row.max_cons, 1)} max (${Math.round(consPct)}%)`
                : 'No consumption'
            }
          >
            <div
              className={`font-semibold leading-tight ${
                row.live_cons > 0 ? 'text-sky-300' : 'text-slate-500'
              }`}
            >
              {formatCompactRate(row.live_cons)}
            </div>
            <div className="mt-0.5 font-mono text-[10px] leading-tight text-slate-500">
              / {formatCompactRate(row.max_cons)} max
            </div>
            {consPct !== null && (
              <div className="ml-auto mt-1 h-1 w-14 overflow-hidden rounded-full bg-slate-800/90">
                <div
                  className="h-full rounded-full bg-sky-400/75 transition-all"
                  style={{ width: `${consPct}%` }}
                />
              </div>
            )}
          </td>

          {/* 4. Net /m */}
          <td className="cad-num whitespace-nowrap px-3 py-2.5 text-right">
            <div className="flex justify-end">
              <span
                className={`inline-flex rounded border px-1.5 py-0.5 font-mono text-[11px] font-semibold leading-none ${netPillClass}`}
              >
                {netDisplay}
              </span>
            </div>
            <div className="mt-1 font-mono text-[10px] leading-tight text-slate-500">
              max {row.net_max > 0.05 ? '+' : ''}
              {formatCompactRate(row.net_max)}
            </div>
            {netSpark && (
              <div className="mt-1 flex items-center justify-end gap-1.5">
                <Sparkline
                  values={netSpark}
                  width={44}
                  height={14}
                  strokeColor={netSparkColor}
                  fillArea
                  interactive={false}
                  showLastDot
                  unit={unitSuffix}
                  ariaLabel={`${row.display_name} net balance trend`}
                />
                {showNetDelta && netDelta !== null && (
                  <span
                    className={`rounded border px-1 py-0.25 font-mono text-[9px] font-semibold leading-none ${
                      netDelta > 0
                        ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                        : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                    }`}
                  >
                    {formatDeltaRate(netDelta, fluid)}
                  </span>
                )}
              </div>
            )}
          </td>

          {/* 5. Rail / Buffer */}
          <td className="cad-num whitespace-nowrap px-3.5 py-2.5 text-right">
            <div className="font-mono text-[11px] leading-tight">
              {row.rail_capacity > 0 ? (
                <span className="text-slate-300">
                  Rail{' '}
                  <strong className="font-medium text-sky-200">
                    {formatCompactRate(row.rail_capacity)}
                    {fluid ? ' m3/m' : '/m'}
                  </strong>
                </span>
              ) : (
                <span className="text-slate-500">Rail -</span>
              )}
            </div>
            <div className="mt-1 flex flex-wrap items-center justify-end gap-1.5 font-mono text-[10px] leading-tight">
              <span className="text-slate-400">
                Buf{' '}
                <span className="text-slate-200">
                  {formatCompactBuffer(row.stored_total, fluid)}
                </span>
              </span>
              {row.sink_rate > 0 && (
                <span className="inline-flex rounded border border-amber-500/40 bg-amber-500/15 px-1 py-0.25 text-[9px] font-medium text-amber-300">
                  Sink {formatCompactRate(row.sink_rate)}/m
                </span>
              )}
            </div>
          </td>
        </tr>
      );
    }

    const fullItemMetaTooltip = fluid
      ? `Fluid (m3/min) · ID: ${row.item_class}`
      : `Stack size: ${row.stack_size} · ID: ${row.item_class}`;

    return (
      <tr
        key={row.item_class}
        onClick={() => setSelectedItemClass(isSelected ? null : row.item_class)}
        className={`cursor-pointer transition ${
          isSelected ? 'bg-sky-500/15' : 'hover:bg-[#101826]'
        }`}
      >
        <td className="px-4 py-2.5" title={fullItemMetaTooltip}>
          <div className="flex items-center gap-2.5">
            <ItemIconBadge
              itemClass={row.item_class}
              displayName={row.display_name}
              color={row.color}
              size={20}
              cachedIcons={cachedIcons}
              failedIcons={failedIcons}
              onIconError={handleIconError}
            />
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                {viewMode === 'flat' && (
                  <span
                    title={row.tier_label || tierMeta.label}
                    className={`inline-flex shrink-0 rounded border px-1.5 py-0.25 font-mono text-[9px] font-semibold uppercase tracking-wider ${tierMeta.pillClass}`}
                  >
                    {row.tier_code || tierMeta.code}
                  </span>
                )}
                <span className="truncate font-medium text-slate-100">{row.display_name}</span>
                {fluid && (
                  <span
                    title="Fluid / Gas (measured in m3/min)"
                    className="inline-flex shrink-0 items-center gap-0.5 rounded border border-cyan-500/35 bg-cyan-500/10 px-1 py-0.25 font-mono text-[9px] text-cyan-300"
                  >
                    <Droplets className="h-2.5 w-2.5" />
                    m3
                  </span>
                )}
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-slate-500">
                {formatProducerConsumerText(row.producer_count, row.consumer_count)}
              </div>
            </div>
          </div>
        </td>
        <td className="px-3 py-2.5">
          <span
            className={`inline-flex rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider ${statusPillClass(
              row.status,
            )}`}
          >
            {row.status}
          </span>
        </td>
        <td className="cad-num px-3 py-2.5 text-right text-slate-400">
          {formatNumber(row.max_prod, 1)}
        </td>
        <td className="cad-num px-3 py-2.5 text-right text-emerald-300/90">
          <div>{formatNumber(row.live_prod, 1)}</div>
          {prodSpark && (
            <div className="mt-1 flex items-center justify-end gap-1.5">
              <Sparkline
                values={prodSpark}
                width={44}
                height={14}
                strokeColor={prodSparkColor}
                fillArea
                interactive={false}
                showLastDot
                unit={unitSuffix}
                ariaLabel={`${row.display_name} live production trend`}
              />
              {showProdDelta && prodDelta !== null && (
                <span
                  className={`rounded border px-1 py-0.25 font-mono text-[9px] font-semibold leading-none ${
                    prodDelta > 0
                      ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                      : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                  }`}
                >
                  {formatDeltaRate(prodDelta, fluid)}
                </span>
              )}
            </div>
          )}
        </td>
        <td className="cad-num px-3 py-2.5 text-right text-slate-400">
          {formatNumber(row.max_cons, 1)}
        </td>
        <td className="cad-num px-3 py-2.5 text-right text-sky-300/90">
          {formatNumber(row.live_cons, 1)}
        </td>
        <td className="cad-num px-3 py-2.5 text-right">
          <div className={`font-semibold ${netTone}`}>
            {netPrefix}
            {formatNumber(row.net_live, 1)}
            <span className="text-[10px] font-normal opacity-75">{unitSuffix}</span>
          </div>
          <div className="text-[10px] text-slate-500">
            max {row.net_max > 0.05 ? '+' : ''}
            {formatNumber(row.net_max, 1)}
          </div>
          {netSpark && (
            <div className="mt-1 flex items-center justify-end gap-1.5">
              <Sparkline
                values={netSpark}
                width={44}
                height={14}
                strokeColor={netSparkColor}
                fillArea
                interactive={false}
                showLastDot
                unit={unitSuffix}
                ariaLabel={`${row.display_name} net balance trend`}
              />
              {showNetDelta && netDelta !== null && (
                <span
                  className={`rounded border px-1 py-0.25 font-mono text-[9px] font-semibold leading-none ${
                    netDelta > 0
                      ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                      : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                  }`}
                >
                  {formatDeltaRate(netDelta, fluid)}
                </span>
              )}
            </div>
          )}
        </td>
        <td className="cad-num px-3 py-2.5 text-right text-slate-300">
          {row.rail_capacity > 0 ? formatNumber(row.rail_capacity, 1) : '0'}
        </td>
        <td className="cad-num px-3 py-2.5 text-right text-amber-300/90">
          {row.sink_rate > 0 ? formatNumber(row.sink_rate, 1) : '0'}
        </td>
        <td className="cad-num px-4 py-2.5 text-right text-slate-200">
          {formatStored(row.stored_total, fluid)}
        </td>
      </tr>
    );
  };

  const selectedTierMeta = selectedRow ? getTierMeta(selectedRow.tier) : null;

  return (
    <div className="flex h-full min-h-0 flex-col bg-[#080c12] text-slate-200">
      {/* Consolidated 2-Row Header & Filter Chrome */}
      <div className="shrink-0 border-b border-[#1e2a3d] bg-[#0c121c] px-5 py-3">
        {/* Row 1: Title + Key Surplus/Deficit Summary + Compact/Full & Grouped/Flat Toggles */}
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex h-7 w-7 items-center justify-center rounded border border-sky-500/30 bg-sky-500/10 text-sky-400">
              <Scale className="h-3.5 w-3.5" />
            </div>
            <h1
              className="text-sm font-semibold tracking-wide text-slate-100"
              title={
                planOnly
                  ? 'Scoped to active plan factories only'
                  : hideLegacy
                    ? 'Legacy factories excluded'
                    : 'Including legacy factories'
              }
            >
              Item Balance
            </h1>
            {planOnly && (
              <span className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-200">
                <span className="h-1.5 w-1.5 rounded-full bg-cyan-300" />
                Plan Only
              </span>
            )}
            <div className="flex flex-wrap items-center gap-2.5 rounded border border-[#1e2a3d] bg-[#090f18] px-2.5 py-1 font-mono text-[11px]">
              <span className="text-slate-400">
                <strong className="cad-num text-slate-100">{summary.total}</strong> items
              </span>
              <span className="text-slate-700">·</span>
              <span className="text-emerald-400">
                <strong className="cad-num">{summary.surplus}</strong> surplus
              </span>
              <span className="text-slate-700">·</span>
              <span className="text-rose-400">
                <strong className="cad-num">{summary.deficit}</strong> deficit
              </span>
              {summary.sinking > 0 && (
                <>
                  <span className="text-slate-700">·</span>
                  <span className="text-amber-300">
                    <strong className="cad-num">{summary.sinking}</strong> sinking
                  </span>
                </>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Compact vs Full Toggle */}
            <div className="flex items-center gap-0.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[11px]">
              <button
                type="button"
                onClick={() => setTableLayout('compact')}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 transition ${
                  tableLayout === 'compact'
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
                title="5-column scannable stacked layout"
              >
                <Columns3 className="h-3 w-3" />
                Compact
              </button>
              <button
                type="button"
                onClick={() => setTableLayout('full')}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 transition ${
                  tableLayout === 'full'
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
                title="Full 10-column desktop table"
              >
                <Table2 className="h-3 w-3" />
                Full
              </button>
            </div>

            {/* Grouped vs Flat Toggle */}
            <div className="flex items-center gap-0.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[11px]">
              <button
                type="button"
                onClick={() => setViewMode('grouped')}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 transition ${
                  viewMode === 'grouped'
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
                title="Group rows by item tier"
              >
                <Layers className="h-3 w-3" />
                Grouped
              </button>
              <button
                type="button"
                onClick={() => setViewMode('flat')}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 transition ${
                  viewMode === 'flat'
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
                title="Show all items in a flat sortable table"
              >
                <List className="h-3 w-3" />
                Flat
              </button>
            </div>

            <button
              type="button"
              onClick={() => void fetchBalance()}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded border border-[#243349] bg-[#121a28] px-2 py-1.5 font-mono text-[11px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
              title="Refresh item balance sheet"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              <span className="hidden sm:inline">Refresh</span>
            </button>
          </div>
        </div>

        {/* Row 2: Search + Status, Form & Tier Filter Pills */}
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <div className="relative min-w-[170px] max-w-[230px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search items or tiers..."
              className="w-full rounded border border-[#1e2a3d] bg-[#0a1019] py-1 pl-8 pr-6 font-mono text-xs text-slate-200 placeholder:text-slate-500 focus:border-sky-500/60 focus:outline-none"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
                aria-label="Clear search"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          {/* Status Filter Pills */}
          <div className="flex items-center gap-0.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[10px]">
            <Filter className="mx-1 h-3 w-3 text-slate-500" />
            {(['all', 'deficit', 'surplus', 'balanced', 'unused'] as StatusFilter[]).map((st) => (
              <button
                key={st}
                type="button"
                onClick={() => setStatusFilter(st)}
                className={`rounded px-1.5 py-0.5 transition ${
                  statusFilter === st
                    ? st === 'deficit'
                      ? 'bg-rose-500/20 text-rose-300'
                      : 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {statusLabel(st)}
              </button>
            ))}
          </div>

          {/* Form Filter Pills */}
          <div className="flex items-center gap-0.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[10px]">
            {(['all', 'solid', 'fluid'] as FormFilter[]).map((fm) => (
              <button
                key={fm}
                type="button"
                onClick={() => setFormFilter(fm)}
                className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition ${
                  formFilter === fm
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {fm === 'fluid' && <Droplets className="h-2.5 w-2.5" />}
                {fm === 'solid' && <Package className="h-2.5 w-2.5" />}
                {fm === 'all' ? 'All' : fm === 'fluid' ? 'Fluids' : 'Solids'}
              </button>
            ))}
          </div>

          {/* Tier Filter Pills */}
          <div className="flex flex-wrap items-center gap-1 font-mono text-[10px]">
            <button
              type="button"
              onClick={isHighLevelPresetActive ? resetAllTiers : applyHighLevelPreset}
              title="Toggle high-level items only (T3+)"
              className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 transition ${
                isHighLevelPresetActive
                  ? 'border-purple-400/60 bg-purple-500/20 text-purple-200'
                  : 'border-[#243349] bg-[#0a1019] text-slate-400 hover:border-purple-500/45 hover:text-purple-200'
              }`}
            >
              <Sparkles className="h-2.5 w-2.5" />
              T3+
            </button>
            {TIER_ORDER.map((tier) => {
              const active = selectedTiers.has(tier.key);
              const count = summary.byTier[tier.key];
              return (
                <button
                  key={tier.key}
                  type="button"
                  onClick={() => toggleTierChip(tier.key)}
                  title={`${tier.label} (${count} items)`}
                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 transition ${
                    active
                      ? tier.chipActiveClass
                      : 'border-[#1e2a3d] bg-[#0a1019] text-slate-500 opacity-60 hover:opacity-100'
                  }`}
                >
                  <span>{tier.code}</span>
                  <span className="cad-num text-[9px] opacity-75">{count}</span>
                </button>
              );
            })}
            {!isAllTiersSelected && (
              <button
                type="button"
                onClick={resetAllTiers}
                className="rounded px-1 py-0.5 text-[10px] text-sky-300 hover:underline"
                title="Show all tiers"
              >
                Reset
              </button>
            )}
          </div>

          <div className="ml-auto flex items-center gap-2 font-mono text-[10px] text-slate-400">
            {viewMode === 'grouped' && (
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={expandAllTiers}
                  className="rounded border border-[#243349] bg-[#0a1019] px-1.5 py-0.5 text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300"
                  title="Expand all tier groups"
                >
                  Expand
                </button>
                <button
                  type="button"
                  onClick={collapseAllTiers}
                  className="rounded border border-[#243349] bg-[#0a1019] px-1.5 py-0.5 text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300"
                  title="Collapse all tier groups"
                >
                  Collapse
                </button>
              </div>
            )}
            <span className="cad-num text-slate-400">
              {filteredItems.length}/{items.length}
            </span>
          </div>
        </div>
      </div>

      {/* Main Split Workspace */}
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {/* Table Area (100% full width when nothing is selected) */}
        <div className="min-w-0 flex-1 overflow-auto">
          {error ? (
            <div className="m-5 rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
              {error}
            </div>
          ) : loading && !data ? (
            <div className="flex h-64 items-center justify-center gap-2 font-mono text-xs text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
              Loading item balance sheet...
            </div>
          ) : filteredItems.length === 0 ? (
            <div className="flex h-64 flex-col items-center justify-center gap-2 font-mono text-xs text-slate-500">
              <Scale className="h-6 w-6 opacity-40" />
              <span>No items match the current filters.</span>
            </div>
          ) : (
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 z-10 border-b border-[#1e2a3d] bg-[#0e1522] font-mono text-[10px] uppercase tracking-wider text-slate-400">
                {tableLayout === 'compact' ? (
                  <tr>
                    <th className="px-3.5 py-2.5">
                      <div className="inline-flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => toggleSort('display_name')}
                          className="inline-flex items-center gap-1 hover:text-slate-200"
                        >
                          Item {renderSortIcon('display_name')}
                        </button>
                        {viewMode === 'flat' && (
                          <button
                            type="button"
                            onClick={() => toggleSort('tier_rank')}
                            className="inline-flex items-center gap-0.5 text-[9px] text-slate-500 hover:text-slate-200"
                            title="Sort by Tier"
                          >
                            Tier {renderSortIcon('tier_rank')}
                          </button>
                        )}
                      </div>
                    </th>
                    <th className="w-[132px] whitespace-nowrap px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('live_prod')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Prod /m {renderSortIcon('live_prod')}
                      </button>
                    </th>
                    <th className="w-[112px] whitespace-nowrap px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('live_cons')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Cons /m {renderSortIcon('live_cons')}
                      </button>
                    </th>
                    <th className="w-[136px] whitespace-nowrap px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('net_live')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Net /m {renderSortIcon('net_live')}
                      </button>
                    </th>
                    <th className="w-[164px] whitespace-nowrap px-3.5 py-2.5 text-right">
                      <div className="inline-flex items-center justify-end gap-1.5">
                        <button
                          type="button"
                          onClick={() => toggleSort('rail_capacity')}
                          className="inline-flex items-center gap-0.5 hover:text-slate-200"
                          title="Sort by Rail Capacity"
                        >
                          Rail {renderSortIcon('rail_capacity')}
                        </button>
                        <span className="text-slate-600">/</span>
                        <button
                          type="button"
                          onClick={() => toggleSort('stored_total')}
                          className="inline-flex items-center gap-0.5 hover:text-slate-200"
                          title="Sort by Buffered / Stored"
                        >
                          Buffer {renderSortIcon('stored_total')}
                        </button>
                      </div>
                    </th>
                  </tr>
                ) : (
                  <tr>
                    <th className="px-4 py-2.5">
                      <div className="inline-flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => toggleSort('display_name')}
                          className="inline-flex items-center gap-1 hover:text-slate-200"
                        >
                          Item {renderSortIcon('display_name')}
                        </button>
                        {viewMode === 'flat' && (
                          <button
                            type="button"
                            onClick={() => toggleSort('tier_rank')}
                            className="inline-flex items-center gap-0.5 text-[9px] text-slate-500 hover:text-slate-200"
                            title="Sort by Tier"
                          >
                            Tier {renderSortIcon('tier_rank')}
                          </button>
                        )}
                      </div>
                    </th>
                    <th className="px-3 py-2.5">Status</th>
                    <th className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('max_prod')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Max Prod/m {renderSortIcon('max_prod')}
                      </button>
                    </th>
                    <th className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('live_prod')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Live Prod/m {renderSortIcon('live_prod')}
                      </button>
                    </th>
                    <th className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('max_cons')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Max Cons/m {renderSortIcon('max_cons')}
                      </button>
                    </th>
                    <th className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('live_cons')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Live Cons/m {renderSortIcon('live_cons')}
                      </button>
                    </th>
                    <th className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('net_live')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Net Balance {renderSortIcon('net_live')}
                      </button>
                    </th>
                    <th className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('rail_capacity')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Rail Cap/m {renderSortIcon('rail_capacity')}
                      </button>
                    </th>
                    <th className="px-3 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('sink_rate')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Sunk/m {renderSortIcon('sink_rate')}
                      </button>
                    </th>
                    <th className="px-4 py-2.5 text-right">
                      <button
                        type="button"
                        onClick={() => toggleSort('stored_total')}
                        className="inline-flex items-center gap-1 hover:text-slate-200"
                      >
                        Stored {renderSortIcon('stored_total')}
                      </button>
                    </th>
                  </tr>
                )}
              </thead>
              <tbody className="divide-y divide-[#162030]">
                {viewMode === 'flat'
                  ? filteredItems.map((row) => renderItemRow(row))
                  : groupedSections.map(({ meta, rows, deficitCount, surplusCount }) => {
                      const isExpanded = trimmedQuery.length > 0 || expandedTiers[meta.key];
                      return (
                        <Fragment key={meta.key}>
                          <tr
                            onClick={() => toggleTierExpanded(meta.key)}
                            className={`cursor-pointer border-l-2 bg-[#0c1421] transition hover:bg-[#111c2e] ${meta.headerAccentClass}`}
                          >
                            <td colSpan={tableLayout === 'compact' ? 5 : 10} className="px-4 py-2">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex items-center gap-2">
                                  {isExpanded ? (
                                    <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
                                  ) : (
                                    <ChevronRight className="h-3.5 w-3.5 text-slate-400" />
                                  )}
                                  <span
                                    className={`inline-flex rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wider ${meta.pillClass}`}
                                  >
                                    {meta.code}
                                  </span>
                                  <span className="text-xs font-semibold tracking-wide text-slate-100">
                                    {meta.label}
                                  </span>
                                </div>
                                <div className="flex items-center gap-3 font-mono text-[11px]">
                                  <span className="text-slate-400">
                                    <strong className="cad-num text-slate-200">{rows.length}</strong>{' '}
                                    {rows.length === 1 ? 'item' : 'items'}
                                  </span>
                                  {deficitCount > 0 && (
                                    <span className="rounded border border-rose-500/40 bg-rose-500/10 px-1.5 py-0.5 text-[10px] text-rose-300">
                                      <strong className="cad-num">{deficitCount}</strong> deficit
                                    </span>
                                  )}
                                  {surplusCount > 0 && (
                                    <span className="rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-300">
                                      <strong className="cad-num">{surplusCount}</strong> surplus
                                    </span>
                                  )}
                                </div>
                              </div>
                            </td>
                          </tr>
                          {isExpanded && rows.map((row) => renderItemRow(row))}
                        </Fragment>
                      );
                    })}
              </tbody>
            </table>
          )}
        </div>

        {/* On-Demand Item Locations Drill-Down: slide-over drawer below xl, docked panel on xl+ */}
        {selectedItemClass && (
          <>
            <div
              onClick={() => setSelectedItemClass(null)}
              className="fixed inset-0 z-30 bg-black/60 backdrop-blur-[1px] xl:hidden"
              aria-hidden="true"
            />
            <aside
              aria-label="Item world locations"
              className="fixed inset-y-0 right-0 z-40 flex w-[min(420px,92vw)] flex-col border-l border-[#1e2a3d] bg-[#0b111b] shadow-2xl xl:static xl:z-auto xl:w-[380px] xl:shrink-0 xl:shadow-none 2xl:w-[420px]"
            >
              <div className="flex items-start justify-between gap-2 border-b border-[#1e2a3d] px-4 py-3">
                <div className="flex min-w-0 items-start gap-2.5">
                  <ItemIconBadge
                    itemClass={selectedItemClass}
                    displayName={
                      locations?.display_name ?? selectedRow?.display_name ?? selectedItemClass
                    }
                    color={selectedRow?.color ?? '#38bdf8'}
                    size={24}
                    cachedIcons={cachedIcons}
                    failedIcons={failedIcons}
                    onIconError={handleIconError}
                  />
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <h2 className="truncate text-sm font-semibold text-slate-100">
                        {locations?.display_name ?? selectedRow?.display_name ?? selectedItemClass}
                      </h2>
                      {selectedRow && selectedTierMeta && (
                        <span
                          title={selectedRow.tier_label || selectedTierMeta.label}
                          className={`inline-flex shrink-0 rounded border px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider ${selectedTierMeta.pillClass}`}
                        >
                          {selectedRow.tier_code || selectedTierMeta.code}
                        </span>
                      )}
                    </div>
                    <div
                      title={`Internal ID: ${selectedItemClass}`}
                      className="mt-0.5 flex items-center gap-2 truncate font-mono text-[10px] text-slate-400"
                    >
                      <span>{selectedRow?.tier_label || selectedTierMeta?.label || 'Item'}</span>
                      {selectedRow && (
                        <span>
                          ·{' '}
                          {isFluidRow(selectedRow)
                            ? 'Fluid (m3/min)'
                            : `Stack ${selectedRow.stack_size}`}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setSelectedItemClass(null)}
                  className="shrink-0 rounded border border-transparent p-1 text-slate-400 transition hover:border-[#243349] hover:bg-slate-800 hover:text-slate-100"
                  aria-label="Close item locations panel"
                  title="Close (Esc)"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              {selectedRow && (
                <div className="grid grid-cols-3 gap-2 border-b border-[#1e2a3d] bg-[#0e1522] px-4 py-2.5 font-mono text-[11px]">
                  <div>
                    <div className="text-[10px] text-slate-500">Live Prod</div>
                    <div className="cad-num text-emerald-300">
                      {formatNumber(selectedRow.live_prod, 1)}
                    </div>
                    <div className="cad-num text-[10px] text-slate-500">
                      / {formatNumber(selectedRow.max_prod, 1)} max
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500">Live Cons</div>
                    <div className="cad-num text-sky-300">
                      {formatNumber(selectedRow.live_cons, 1)}
                    </div>
                    <div className="cad-num text-[10px] text-slate-500">
                      / {formatNumber(selectedRow.max_cons, 1)} max
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-slate-500">Stored</div>
                    <div className="cad-num text-slate-200">
                      {formatStored(selectedRow.stored_total, isFluidRow(selectedRow))}
                    </div>
                    {selectedRow.sink_rate > 0 && (
                      <div className="cad-num text-[10px] text-amber-300">
                        Sink {formatCompactRate(selectedRow.sink_rate)}/m
                      </div>
                    )}
                  </div>
                </div>
              )}

              {selectedRow &&
                (() => {
                  const selHist = selectedRow as BalanceItemWithHistory;
                  const snapCount = selHist.history_snapshot_count ?? 0;
                  const prodSeries = selHist.sparkline_live_prod ?? [];
                  const netSeries = selHist.sparkline_net ?? [];
                  if (snapCount < 2 || (prodSeries.length < 2 && netSeries.length < 2)) {
                    return null;
                  }
                  const fluid = isFluidRow(selectedRow);
                  const unitSuffix = fluid ? ' m3/m' : '/m';
                  const prodDelta =
                    typeof selHist.delta_live_prod === 'number' &&
                    Number.isFinite(selHist.delta_live_prod)
                      ? selHist.delta_live_prod
                      : null;
                  const netDelta =
                    typeof selHist.delta_net === 'number' && Number.isFinite(selHist.delta_net)
                      ? selHist.delta_net
                      : null;

                  return (
                    <div className="space-y-2.5 border-b border-[#1e2a3d] bg-[#0a1019] px-4 py-3">
                      <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-wider text-slate-400">
                        <span>Recent History ({snapCount} saves)</span>
                        <span className="text-[9px] text-slate-500">Hover chart to inspect</span>
                      </div>

                      {prodSeries.length >= 2 && (
                        <div className="rounded border border-[#1a2538] bg-[#0e1522] p-2">
                          <div className="mb-1 flex items-center justify-between gap-2 font-mono text-[10px]">
                            <span className="text-slate-400">Live Prod /m</span>
                            <div className="flex items-center gap-1.5">
                              <span className="cad-num font-semibold text-emerald-300">
                                {formatNumber(selectedRow.live_prod, 1)}
                                {unitSuffix}
                              </span>
                              {prodDelta !== null && Math.abs(prodDelta) >= 0.5 && (
                                <span
                                  className={`cad-num rounded border px-1 py-0.25 text-[9px] font-semibold ${
                                    prodDelta > 0
                                      ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                                      : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                                  }`}
                                >
                                  {formatDeltaRate(prodDelta, fluid)}
                                </span>
                              )}
                            </div>
                          </div>
                          <Sparkline
                            values={prodSeries}
                            width={260}
                            height={48}
                            responsive
                            strokeColor={
                              prodDelta !== null && prodDelta < -0.5 ? '#f43f5e' : '#34d399'
                            }
                            fillArea
                            showLastDot
                            unit={unitSuffix}
                            ariaLabel={`${selectedRow.display_name} live production history`}
                          />
                        </div>
                      )}

                      {netSeries.length >= 2 && (
                        <div className="rounded border border-[#1a2538] bg-[#0e1522] p-2">
                          <div className="mb-1 flex items-center justify-between gap-2 font-mono text-[10px]">
                            <span className="text-slate-400">Net Balance /m</span>
                            <div className="flex items-center gap-1.5">
                              <span
                                className={`cad-num font-semibold ${
                                  selectedRow.net_live > 0.05
                                    ? 'text-emerald-300'
                                    : selectedRow.net_live < -0.05
                                      ? 'text-rose-300'
                                      : 'text-slate-200'
                                }`}
                              >
                                {selectedRow.net_live > 0.05 ? '+' : ''}
                                {formatNumber(selectedRow.net_live, 1)}
                                {unitSuffix}
                              </span>
                              {netDelta !== null && Math.abs(netDelta) >= 0.5 && (
                                <span
                                  className={`cad-num rounded border px-1 py-0.25 text-[9px] font-semibold ${
                                    netDelta > 0
                                      ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                                      : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                                  }`}
                                >
                                  {formatDeltaRate(netDelta, fluid)}
                                </span>
                              )}
                            </div>
                          </div>
                          <Sparkline
                            values={netSeries}
                            width={260}
                            height={48}
                            responsive
                            strokeColor={
                              netDelta !== null && netDelta > 0.5
                                ? '#34d399'
                                : netDelta !== null && netDelta < -0.5
                                  ? '#f43f5e'
                                  : '#38bdf8'
                            }
                            fillArea
                            showLastDot
                            unit={unitSuffix}
                            ariaLabel={`${selectedRow.display_name} net balance history`}
                          />
                        </div>
                      )}
                    </div>
                  );
                })()}

              <div className="min-h-0 flex-1 overflow-y-auto p-4">
                {locationsLoading ? (
                  <div className="flex items-center justify-center gap-2 py-12 font-mono text-xs text-slate-400">
                    <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
                    Loading producers, consumers, stations, and trains...
                  </div>
                ) : locationsError ? (
                  <div className="rounded border border-rose-500/40 bg-rose-500/10 p-3 font-mono text-xs text-rose-300">
                    {locationsError}
                  </div>
                ) : !locations || (locations.locations ?? []).length === 0 ? (
                  <div className="rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                    No world locations reported for this item in the active snapshot.
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    <div className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
                      World Locations ({(locations.locations ?? []).length})
                    </div>
                    {(locations.locations ?? []).map((loc, idx) => {
                      const meta = locationKindMeta(loc.kind);
                      const Icon = meta.icon;
                      return (
                        <div
                          key={`${loc.kind}-${loc.entity_id}-${idx}`}
                          className="cad-surface space-y-2 rounded p-3"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <div className="min-w-0">
                              <div className="truncate text-xs font-medium text-slate-100">
                                {loc.label}
                              </div>
                              {loc.factory_name && loc.factory_name !== loc.label && (
                                <div className="truncate font-mono text-[10px] text-slate-400">
                                  Factory: {loc.factory_name}
                                </div>
                              )}
                            </div>
                            <span
                              className={`inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${meta.cls}`}
                            >
                              <Icon className="h-2.5 w-2.5" />
                              {meta.label}
                            </span>
                          </div>

                          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-[11px] text-slate-300">
                            <span>
                              Rate:{' '}
                              <strong className="cad-num text-sky-300">
                                {formatNumber(loc.rate_per_min, 1)}{' '}
                                {loc.unit === 'm3' ? 'm3/min' : '/min'}
                              </strong>
                            </span>
                            <span>
                              Stored:{' '}
                              <strong className="cad-num text-slate-100">
                                {formatNumber(loc.stored_units, loc.unit === 'm3' ? 1 : 0)}{' '}
                                {loc.unit}
                              </strong>
                            </span>
                          </div>

                          <div className="font-mono text-[10px] text-slate-500">
                            Coords: ({Math.round(loc.pos_m.x)}, {Math.round(loc.pos_m.y)},{' '}
                            {Math.round(loc.pos_m.z)} m)
                          </div>

                          <div className="flex flex-wrap items-center gap-2 pt-1">
                            <button
                              type="button"
                              onClick={() => handleHighlightOnMap(loc)}
                              className="inline-flex items-center gap-1.5 rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1 font-mono text-[11px] text-sky-300 transition hover:bg-sky-500/20"
                            >
                              <Crosshair className="h-3 w-3" />
                              Highlight on Map
                            </button>
                            {loc.factory_id && (
                              <button
                                type="button"
                                onClick={() => handleInspectFactory(loc)}
                                className="inline-flex items-center gap-1.5 rounded border border-[#2a3b55] bg-[#141f30] px-2.5 py-1 font-mono text-[11px] text-slate-200 transition hover:border-emerald-500/50 hover:text-emerald-300"
                              >
                                <Factory className="h-3 w-3" />
                                Inspect Factory
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </aside>
          </>
        )}
      </div>
    </div>
  );
}
