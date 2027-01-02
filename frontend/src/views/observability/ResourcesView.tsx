import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Crosshair,
  Database,
  Filter,
  Info,
  Loader2,
  Pickaxe,
  RefreshCw,
  Search,
  Settings,
  Sparkles,
  TrendingUp,
  X,
} from 'lucide-react';
import { api, type ResourcesAuditResponse, type Schemas } from '../../api/client';
import { useAppStore } from '../../store';
import type { ResourceFilterKind } from '../../store/slices/obsSlice';
import { formatNumber } from '../../components/telemetry';

type ResourceNodeDetail = Schemas['ResourceNodeDetail'];
type PurityFilter = 'all' | 'pure' | 'normal' | 'impure' | 'unmapped';
type KindFilter = 'all' | 'node' | 'geyser' | 'fracking_core' | 'fracking_satellite';
type SortKey = 'resource_name' | 'purity' | 'clock_pct' | 'current_rate_per_min' | 'potential_gain';

const FLUID_RESOURCE_CLASSES = new Set([
  'Desc_LiquidOil_C',
  'Desc_Water_C',
  'Desc_NitrogenGas_C',
]);

function isFluidResourceNode(node: ResourceNodeDetail): boolean {
  if (node.resource_class && FLUID_RESOURCE_CLASSES.has(node.resource_class)) {
    return true;
  }
  const lower = (node.resource_name ?? '').toLowerCase();
  return lower.includes('crude oil') || lower.includes('nitrogen gas') || lower === 'water';
}

function resourceRateSuffix(node: ResourceNodeDetail): string {
  return isFluidResourceNode(node) ? ' m3/m' : '/m';
}

const PURITY_RANK: Record<ResourceNodeDetail['purity'], number> = {
  pure: 3,
  normal: 2,
  impure: 1,
  unmapped: 0,
};

function purityBadgeClass(purity: ResourceNodeDetail['purity']): string {
  switch (purity) {
    case 'pure':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'normal':
      return 'bg-sky-500/15 text-sky-300 border-sky-500/40';
    case 'impure':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    default:
      return 'bg-slate-700/35 text-slate-400 border-slate-600/50';
  }
}

function getUpgradeHint(node: ResourceNodeDetail): {
  isCandidate: boolean;
  reasons: string[];
  potentialGain: number;
} {
  if (!node.is_tapped) {
    return { isCandidate: false, reasons: [], potentialGain: 0 };
  }
  const reasons: string[] = [];
  const cls = (node.miner_class ?? '').toLowerCase();
  if (cls.includes('minermk1')) {
    reasons.push('Mk.1 Miner (upgrade to Mk.3)');
  } else if (cls.includes('minermk2')) {
    reasons.push('Mk.2 Miner (upgrade to Mk.3)');
  }
  if (node.clock_pct > 0 && node.clock_pct < 249.5) {
    if (
      node.max_possible_rate_per_min !== null &&
      node.max_possible_rate_per_min !== undefined &&
      node.current_rate_per_min < node.max_possible_rate_per_min - 1
    ) {
      reasons.push(`Clocked ${formatNumber(node.clock_pct, 0)}%`);
    } else if (node.underutilized && node.purity === 'unmapped') {
      reasons.push(`Clock ${Math.round(node.clock_pct)}% -> 250%`);
    }
  }
  const potentialGain =
    node.max_possible_rate_per_min !== null && node.max_possible_rate_per_min !== undefined
      ? Math.max(0, node.max_possible_rate_per_min - node.current_rate_per_min)
      : 0;

  const isCandidate = Boolean(node.underutilized || reasons.length > 0 || potentialGain > 5);
  return { isCandidate, reasons, potentialGain };
}

function nodeKindLabel(kind: ResourceNodeDetail['node_kind']): string {
  switch (kind) {
    case 'node':
      return 'Resource Node';
    case 'geyser':
      return 'Geyser';
    case 'fracking_core':
      return 'Resource Well Core';
    case 'fracking_satellite':
      return 'Well Satellite';
  }
}

export function ResourcesView() {
  const dataVersion = useAppStore((s) => s.dataVersion);
  const filterKind = useAppStore((s) => s.resourceFilterKind);
  const setFilterKind = useAppStore((s) => s.setResourceFilterKind);
  const searchQuery = useAppStore((s) => s.resourceSearchQuery);
  const setSearchQuery = useAppStore((s) => s.setResourceSearchQuery);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setLayerVisibility = useAppStore((s) => s.setLayerVisibility);
  const setActiveView = useAppStore((s) => s.setActiveView);

  const [data, setData] = useState<ResourcesAuditResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedResourceClass, setSelectedResourceClass] = useState<string | null>(null);
  const [purityFilter, setPurityFilter] = useState<PurityFilter>('all');
  const [kindFilter, setKindFilter] = useState<KindFilter>('all');
  const [sortKey, setSortKey] = useState<SortKey>('potential_gain');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc');

  const fetchResources = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getResourcesAudit(signal);
      setData(res);
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setError((err as Error).message || 'Failed to load resource node audit');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    void fetchResources(ctrl.signal);
    return () => ctrl.abort();
  }, [fetchResources, dataVersion]);

  const enrichedNodes = useMemo(() => {
    return (data?.nodes ?? []).map((node) => ({
      node,
      upgrade: getUpgradeHint(node),
    }));
  }, [data]);

  const upgradeCandidates = useMemo(
    () =>
      enrichedNodes
        .filter((e) => e.upgrade.isCandidate)
        .sort((a, b) => b.upgrade.potentialGain - a.upgrade.potentialGain),
    [enrichedNodes],
  );

  const filteredNodes = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = enrichedNodes.filter(({ node, upgrade }) => {
      if (selectedResourceClass && node.resource_class !== selectedResourceClass) return false;
      if (filterKind === 'tapped' && !node.is_tapped) return false;
      if (filterKind === 'untapped' && node.is_tapped) return false;
      if (filterKind === 'underutilized' && !upgrade.isCandidate) return false;
      if (purityFilter !== 'all' && node.purity !== purityFilter) return false;
      if (kindFilter !== 'all' && node.node_kind !== kindFilter) return false;
      if (q) {
        const hay =
          `${node.resource_name} ${node.instance_name} ${node.miner_name ?? ''} ${node.purity}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const dir = sortDir === 'asc' ? 1 : -1;
    return [...list].sort((a, b) => {
      switch (sortKey) {
        case 'resource_name':
          return a.node.resource_name.localeCompare(b.node.resource_name) * dir;
        case 'purity':
          return (PURITY_RANK[a.node.purity] - PURITY_RANK[b.node.purity]) * dir;
        case 'clock_pct':
          return (a.node.clock_pct - b.node.clock_pct) * dir;
        case 'current_rate_per_min':
          return (a.node.current_rate_per_min - b.node.current_rate_per_min) * dir;
        case 'potential_gain':
          return (a.upgrade.potentialGain - b.upgrade.potentialGain) * dir;
      }
    });
  }, [
    enrichedNodes,
    selectedResourceClass,
    filterKind,
    purityFilter,
    kindFilter,
    searchQuery,
    sortKey,
    sortDir,
  ]);

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir((prev) => (prev === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir(key === 'resource_name' ? 'asc' : 'desc');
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

  const handleShowNodeOnMap = (node: ResourceNodeDetail) => {
    setLayerVisibility('resourceNodes', true);
    focusMapOn(
      {
        x: node.pos_m.x,
        y: node.pos_m.y,
        zoom: 1.6,
        entityType: 'resource',
        entityId: node.actor_id,
        label:
          node.purity === 'unmapped' && !node.is_tapped
            ? 'Untapped (purity unmapped)'
            : `${node.resource_name} (${node.purity})`,
      },
      true,
    );
  };

  const untappedCount = data ? Math.max(0, data.total_nodes - data.tapped_nodes) : 0;

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-[#080c12] text-slate-200">
      {/* Header */}
      <div className="shrink-0 border-b border-[#1e2a3d] bg-[#0c121c] px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-emerald-500/35 bg-emerald-500/10 text-emerald-400">
              <Database className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-sm font-semibold tracking-wide text-slate-100">
                Resource Nodes &amp; Extraction Audit
              </h1>
              <p className="font-mono text-[11px] text-slate-400">
                World node utilization, miner tier and overclock upgrade finder, and purity lookup coverage
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {data && (
              <div className="cad-surface flex flex-wrap items-center gap-3 rounded px-3 py-1.5 font-mono text-[11px]">
                <span className="text-slate-400">
                  Total <strong className="cad-num text-slate-100">{data.total_nodes}</strong>
                </span>
                <span className="text-emerald-400">
                  Tapped <strong className="cad-num">{data.tapped_nodes}</strong>
                </span>
                <span className="text-slate-400">
                  Untapped <strong className="cad-num text-slate-200">{untappedCount}</strong>
                </span>
                <span className="text-amber-300">
                  Upgradeable <strong className="cad-num">{upgradeCandidates.length}</strong>
                </span>
              </div>
            )}
            <button
              type="button"
              onClick={() => void fetchResources()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#121a28] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
        </div>
      </div>

      {/* Main Scrollable Content */}
      <div className="min-h-0 flex-1 overflow-y-auto p-5">
        {error ? (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
            {error}
          </div>
        ) : loading && !data ? (
          <div className="flex h-64 items-center justify-center gap-2 font-mono text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
            Loading world resource nodes...
          </div>
        ) : !data ? null : (
          <div className="mx-auto max-w-7xl space-y-5">
            {/* Unmapped Purity Honest Notice */}
            {data.unmapped_purity_count > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded border border-cyan-500/30 bg-cyan-500/5 px-4 py-2.5 text-xs">
                <div className="flex items-center gap-2 text-cyan-200/90">
                  <Info className="h-4 w-4 shrink-0 text-cyan-400" />
                  <span>
                    <strong className="cad-num">{data.unmapped_purity_count}</strong> untapped
                    nodes have no base purity entry in the current lookup table and are shown
                    honestly as <span className="font-mono text-cyan-300">Untapped (purity unmapped)</span>.
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setActiveView('settings')}
                  className="inline-flex items-center gap-1.5 rounded border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1 font-mono text-[11px] text-cyan-300 hover:bg-cyan-500/20"
                >
                  <Settings className="h-3 w-3" />
                  Import Purity Lookup JSON
                </button>
              </div>
            )}

            {/* Resource Type Summary Cards */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                  Summary by Resource Type (click card to filter)
                </h2>
                {selectedResourceClass && (
                  <button
                    type="button"
                    onClick={() => setSelectedResourceClass(null)}
                    className="font-mono text-[11px] text-sky-400 hover:underline"
                  >
                    Clear resource filter
                  </button>
                )}
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
                {(data.summary_by_resource ?? []).map((row) => {
                  const isSelected = selectedResourceClass === row.resource_class;
                  const tappedPct =
                    row.total_nodes > 0 ? (row.tapped_nodes / row.total_nodes) * 100 : 0;
                  const untapped = Math.max(0, row.total_nodes - row.tapped_nodes);
                  return (
                    <button
                      key={row.resource_class}
                      type="button"
                      onClick={() =>
                        setSelectedResourceClass(isSelected ? null : row.resource_class)
                      }
                      className={`cad-surface rounded-md p-3.5 text-left transition ${
                        isSelected
                          ? 'border-sky-500/70 bg-sky-500/10 ring-1 ring-sky-500/40'
                          : 'hover:border-[#2c3e59] hover:bg-[#131d2d]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-xs font-semibold text-slate-100">
                          {row.resource_name}
                        </span>
                        <span className="cad-num font-mono text-[10px] text-emerald-300">
                          {row.tapped_nodes}/{row.total_nodes}
                        </span>
                      </div>

                      <div className="mt-2 h-1.5 w-full overflow-hidden rounded bg-[#090f18]">
                        <div
                          className="h-full bg-emerald-500"
                          style={{ width: `${Math.min(100, tappedPct)}%` }}
                        />
                      </div>

                      <div className="mt-2.5 flex items-baseline justify-between font-mono text-[11px]">
                        <span className="cad-num text-sky-300">
                          {formatNumber(row.current_extraction_per_min, 0)}{' '}
                          <span className="text-[10px] text-slate-400">{row.unit}</span>
                        </span>
                        <span className="text-[10px] text-slate-500">
                          {untapped} untapped
                        </span>
                      </div>
                      {row.max_extraction_per_min !== null &&
                        row.max_extraction_per_min !== undefined && (
                          <div className="mt-0.5 font-mono text-[10px] text-slate-500">
                            Max potential: {formatNumber(row.max_extraction_per_min, 0)} {row.unit}
                          </div>
                        )}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Miner Tier & Overclock Upgrade Finder */}
            <div className="cad-surface rounded-md p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <TrendingUp className="h-4 w-4 text-amber-400" />
                  <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                    Miner Tier &amp; Overclock Upgrade Finder ({upgradeCandidates.length})
                  </h2>
                </div>
                <button
                  type="button"
                  onClick={() =>
                    setFilterKind(filterKind === 'underutilized' ? 'all' : 'underutilized')
                  }
                  className={`rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                    filterKind === 'underutilized'
                      ? 'border-amber-500/60 bg-amber-500/20 text-amber-200'
                      : 'border-[#243349] bg-[#0a1019] text-slate-300 hover:border-amber-500/40'
                  }`}
                >
                  {filterKind === 'underutilized'
                    ? 'Showing Upgrade Candidates in Table'
                    : 'Filter Table to Upgrades Only'}
                </button>
              </div>

              {upgradeCandidates.length === 0 ? (
                <div className="mt-3 rounded border border-emerald-500/25 bg-emerald-500/5 p-3 font-mono text-xs text-emerald-300">
                  All tapped miners are running at maximum tier and clock rate.
                </div>
              ) : (
                <div className="mt-3 grid grid-cols-1 gap-2.5 md:grid-cols-2 lg:grid-cols-3">
                  {upgradeCandidates.slice(0, 6).map(({ node, upgrade }) => (
                    <div
                      key={node.actor_id}
                      className="flex items-start justify-between gap-2 rounded border border-amber-500/25 bg-[#0a1019] p-3"
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="flex items-center gap-1.5">
                          <span className="truncate text-xs font-medium text-slate-100">
                            {node.resource_name}
                          </span>
                          <span
                            className={`rounded border px-1.5 py-0.2 font-mono text-[9px] uppercase ${purityBadgeClass(
                              node.purity,
                            )}`}
                          >
                            {node.purity === 'unmapped'
                              ? node.is_tapped
                                ? 'Purity unmapped'
                                : 'Untapped (purity unmapped)'
                              : node.purity}
                          </span>
                        </div>
                        <div className="font-mono text-[10px] text-slate-400">
                          {node.miner_name ?? 'Extractor'} @ {formatNumber(node.clock_pct, 0)}% (
                          {formatNumber(node.current_rate_per_min, 0)}
                          {resourceRateSuffix(node)})
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                          {upgrade.potentialGain > 0 && (
                            <span className="cad-num text-amber-300">
                              +{formatNumber(upgrade.potentialGain, 0)}
                              {resourceRateSuffix(node)} headroom
                            </span>
                          )}
                          {upgrade.reasons.slice(0, 1).map((r) => (
                            <span
                              key={r}
                              className="rounded bg-amber-500/10 px-1.5 py-0.5 text-amber-200/90"
                            >
                              {r}
                            </span>
                          ))}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => handleShowNodeOnMap(node)}
                        className="inline-flex shrink-0 items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[10px] text-sky-300 hover:bg-sky-500/20"
                      >
                        <Crosshair className="h-3 w-3" />
                        Map
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Filterable Resource Node Table */}
            <div className="cad-surface rounded-md">
              <div className="flex flex-wrap items-center gap-2.5 border-b border-[#1e2a3d] p-3.5">
                <div className="relative min-w-[200px] flex-1 max-w-xs">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Filter node, resource, or miner..."
                    className="w-full rounded border border-[#1e2a3d] bg-[#0a1019] py-1.5 pl-8 pr-7 font-mono text-xs text-slate-200 placeholder:text-slate-500 focus:border-sky-500/60 focus:outline-none"
                  />
                  {searchQuery && (
                    <button
                      type="button"
                      onClick={() => setSearchQuery('')}
                      className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>

                <div className="flex items-center gap-1 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[11px]">
                  <Filter className="mx-1.5 h-3 w-3 text-slate-500" />
                  {(
                    [
                      ['all', 'All'],
                      ['tapped', 'Tapped'],
                      ['untapped', 'Untapped'],
                      ['underutilized', 'Upgrades'],
                    ] as Array<[ResourceFilterKind, string]>
                  ).map(([val, lbl]) => (
                    <button
                      key={val}
                      type="button"
                      onClick={() => setFilterKind(val)}
                      className={`rounded px-2 py-1 transition ${
                        filterKind === val
                          ? 'bg-sky-500/20 text-sky-300'
                          : 'text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>

                <select
                  value={purityFilter}
                  onChange={(e) => setPurityFilter(e.target.value as PurityFilter)}
                  className="rounded border border-[#1e2a3d] bg-[#0a1019] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 focus:border-sky-500/60 focus:outline-none"
                >
                  <option value="all">All Purities</option>
                  <option value="pure">Pure</option>
                  <option value="normal">Normal</option>
                  <option value="impure">Impure</option>
                  <option value="unmapped">Unmapped</option>
                </select>

                <select
                  value={kindFilter}
                  onChange={(e) => setKindFilter(e.target.value as KindFilter)}
                  className="rounded border border-[#1e2a3d] bg-[#0a1019] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 focus:border-sky-500/60 focus:outline-none"
                >
                  <option value="all">All Node Types</option>
                  <option value="node">Resource Nodes</option>
                  <option value="geyser">Geysers</option>
                  <option value="fracking_core">Well Cores</option>
                  <option value="fracking_satellite">Well Satellites</option>
                </select>

                <span className="ml-auto font-mono text-[11px] text-slate-400">
                  <strong className="cad-num text-slate-200">{filteredNodes.length}</strong> nodes
                </span>
              </div>

              <div className="max-h-[520px] overflow-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="sticky top-0 z-10 border-b border-[#1e2a3d] bg-[#0e1522] font-mono text-[10px] uppercase tracking-wider text-slate-400">
                    <tr>
                      <th className="px-4 py-2.5">
                        <button
                          type="button"
                          onClick={() => toggleSort('resource_name')}
                          className="inline-flex items-center gap-1 hover:text-slate-200"
                        >
                          Resource / Node {renderSortIcon('resource_name')}
                        </button>
                      </th>
                      <th className="px-3 py-2.5">
                        <button
                          type="button"
                          onClick={() => toggleSort('purity')}
                          className="inline-flex items-center gap-1 hover:text-slate-200"
                        >
                          Purity {renderSortIcon('purity')}
                        </button>
                      </th>
                      <th className="px-3 py-2.5">Miner &amp; Clock</th>
                      <th className="px-3 py-2.5 text-right">
                        <button
                          type="button"
                          onClick={() => toggleSort('current_rate_per_min')}
                          className="inline-flex items-center gap-1 hover:text-slate-200"
                        >
                          Rate/m {renderSortIcon('current_rate_per_min')}
                        </button>
                      </th>
                      <th className="px-3 py-2.5 text-right">
                        <button
                          type="button"
                          onClick={() => toggleSort('potential_gain')}
                          className="inline-flex items-center gap-1 hover:text-slate-200"
                        >
                          Upgrade Potential {renderSortIcon('potential_gain')}
                        </button>
                      </th>
                      <th className="px-3 py-2.5">Coords (m)</th>
                      <th className="px-4 py-2.5 text-right">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#162030]">
                    {filteredNodes.length === 0 ? (
                      <tr>
                        <td
                          colSpan={7}
                          className="px-4 py-10 text-center font-mono text-xs text-slate-500"
                        >
                          No resource nodes match the current filters.
                        </td>
                      </tr>
                    ) : (
                      filteredNodes.slice(0, 300).map(({ node, upgrade }) => {
                        const isHonestUnmapped =
                          !node.is_tapped && node.purity === 'unmapped';
                        return (
                          <tr key={node.actor_id} className="hover:bg-[#101826]">
                            <td className="px-4 py-2.5">
                              <div className="font-medium text-slate-100">
                                {isHonestUnmapped
                                  ? 'Untapped (purity unmapped)'
                                  : node.resource_name}
                              </div>
                              <div className="font-mono text-[10px] text-slate-500">
                                {node.instance_name} | {nodeKindLabel(node.node_kind)}
                              </div>
                            </td>
                            <td className="px-3 py-2.5">
                              <span
                                className={`inline-flex rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${purityBadgeClass(
                                  node.purity,
                                )}`}
                              >
                                {node.purity === 'unmapped'
                                  ? node.is_tapped
                                    ? 'Purity unmapped'
                                    : 'Untapped (purity unmapped)'
                                  : node.purity}
                              </span>
                            </td>
                            <td className="px-3 py-2.5">
                              {node.is_tapped ? (
                                <div className="flex items-center gap-1.5">
                                  <Pickaxe className="h-3 w-3 text-emerald-400" />
                                  <span className="text-slate-200">
                                    {node.miner_name ?? node.miner_class ?? 'Extractor'}
                                  </span>
                                  <span className="cad-num font-mono text-[11px] text-sky-300">
                                    {formatNumber(node.clock_pct, 1)}%
                                  </span>
                                </div>
                              ) : (
                                <span className="font-mono text-[11px] text-slate-500">
                                  Untapped
                                </span>
                              )}
                            </td>
                            <td className="cad-num px-3 py-2.5 text-right">
                              <div className="text-slate-100">
                                {formatNumber(node.current_rate_per_min, 1)}
                                {resourceRateSuffix(node)}
                              </div>
                              {node.max_possible_rate_per_min !== null &&
                                node.max_possible_rate_per_min !== undefined && (
                                  <div className="text-[10px] text-slate-500">
                                    max {formatNumber(node.max_possible_rate_per_min, 0)}
                                    {resourceRateSuffix(node)}
                                  </div>
                                )}
                            </td>
                            <td className="px-3 py-2.5 text-right">
                              {upgrade.isCandidate ? (
                                <div className="inline-flex flex-col items-end gap-0.5">
                                  {upgrade.potentialGain > 0 && (
                                    <span className="cad-num inline-flex items-center gap-1 font-mono text-[11px] text-amber-300">
                                      <Sparkles className="h-3 w-3" />+
                                      {formatNumber(upgrade.potentialGain, 0)}
                                      {resourceRateSuffix(node)}
                                    </span>
                                  )}
                                  {upgrade.reasons.length > 0 ? (
                                    <span className="font-mono text-[10px] text-amber-200/80">
                                      {upgrade.reasons.join(', ')}
                                    </span>
                                  ) : (
                                    upgrade.potentialGain <= 0 && (
                                      <span className="font-mono text-[10px] text-amber-200/80">
                                        {node.clock_pct < 249.5
                                          ? `Clock ${Math.round(node.clock_pct)}% -> 250%`
                                          : 'Underutilized'}
                                      </span>
                                    )
                                  )}
                                </div>
                              ) : (
                                <span className="font-mono text-[10px] text-slate-600">
                                  {node.is_tapped ? 'Optimal' : 'Open'}
                                </span>
                              )}
                            </td>
                            <td className="cad-num px-3 py-2.5 font-mono text-[11px] text-slate-400">
                              {Math.round(node.pos_m.x)}, {Math.round(node.pos_m.y)}
                            </td>
                            <td className="px-4 py-2.5 text-right">
                              <button
                                type="button"
                                onClick={() => handleShowNodeOnMap(node)}
                                className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[10px] text-sky-300 transition hover:bg-sky-500/20"
                              >
                                <Crosshair className="h-3 w-3" />
                                Show on Map
                              </button>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
                {filteredNodes.length > 300 && (
                  <div className="border-t border-[#1e2a3d] bg-[#0a1019] px-4 py-2 text-center font-mono text-[10px] text-slate-400">
                    Showing first 300 of {filteredNodes.length} matching nodes. Refine your filters
                    to narrow results.
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
