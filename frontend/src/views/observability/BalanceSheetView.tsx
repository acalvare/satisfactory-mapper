import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Box,
  Crosshair,
  Droplets,
  Factory,
  Filter,
  Loader2,
  MapPin,
  Package,
  RefreshCw,
  Scale,
  Search,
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
  type Schemas,
} from '../../api/client';

type ItemLocationEntry = Schemas['ItemLocationEntry'];
import { useAppStore } from '../../store';
import { formatNumber } from '../../components/telemetry';

type SortKey =
  | 'display_name'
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

function isFluidRow(row: ItemBalanceRow): boolean {
  return row.unit === 'm3/min' || row.form === 'RF_LIQUID' || row.form === 'RF_GAS';
}

function formatStored(value: number, isFluid: boolean): string {
  const unit = isFluid ? 'm3' : 'items';
  return `${formatNumber(value, isFluid ? 1 : 0)} ${unit}`;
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

  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
  const [formFilter, setFormFilter] = useState<FormFilter>('all');
  const [sortKey, setSortKey] = useState<SortKey>('net_live');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');

  const [locations, setLocations] = useState<ItemLocationsResponse | null>(null);
  const [locationsLoading, setLocationsLoading] = useState(false);
  const [locationsError, setLocationsError] = useState<string | null>(null);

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
      .getItemLocations(selectedItemClass, ctrl.signal)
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
  }, [selectedItemClass, dataVersion]);

  const items = data?.items ?? [];

  const summary = useMemo(() => {
    let deficit = 0;
    let surplus = 0;
    let balanced = 0;
    let sinking = 0;
    for (const row of items) {
      if (row.status === 'deficit') deficit += 1;
      else if (row.status === 'surplus') surplus += 1;
      else if (row.status === 'balanced') balanced += 1;
      if (row.sink_rate > 0) sinking += 1;
    }
    return { total: items.length, deficit, surplus, balanced, sinking };
  }, [items]);

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = items.filter((row) => {
      if (statusFilter !== 'all' && row.status !== statusFilter) return false;
      const fluid = isFluidRow(row);
      if (formFilter === 'fluid' && !fluid) return false;
      if (formFilter === 'solid' && fluid) return false;
      if (q) {
        const hay = `${row.display_name} ${row.item_class}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const dir = sortDir === 'asc' ? 1 : -1;
    return [...list].sort((a, b) => {
      if (sortKey === 'display_name') {
        return a.display_name.localeCompare(b.display_name) * dir;
      }
      return (a[sortKey] - b[sortKey]) * dir;
    });
  }, [items, searchQuery, statusFilter, formFilter, sortKey, sortDir]);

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

  return (
    <div className="flex h-full min-h-0 flex-col bg-[#080c12] text-slate-200">
      {/* Header & KPI Strip */}
      <div className="shrink-0 border-b border-[#1e2a3d] bg-[#0c121c] px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-sky-500/30 bg-sky-500/10 text-sky-400">
              <Scale className="h-4 w-4" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-sm font-semibold tracking-wide text-slate-100">
                  Global Item Balance Sheet
                </h1>
                {planOnly && (
                  <span className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-200">
                    <span className="h-1.5 w-1.5 rounded-full bg-cyan-300" />
                    Scope: Plan Only
                  </span>
                )}
              </div>
              <p className="font-mono text-[11px] text-slate-400">
                World production, consumption, rail capacity, sink rate, and stored totals
                {planOnly
                  ? ' (scoped to active plan factories only)'
                  : hideLegacy
                    ? ' (legacy factories excluded)'
                    : ' (including legacy factories)'}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="cad-surface flex items-center gap-3 rounded px-3 py-1.5 font-mono text-[11px]">
              <span className="text-slate-400">
                Items <strong className="cad-num text-slate-100">{summary.total}</strong>
              </span>
              <span className="text-emerald-400">
                Surplus <strong className="cad-num">{summary.surplus}</strong>
              </span>
              <span className="text-rose-400">
                Deficit <strong className="cad-num">{summary.deficit}</strong>
              </span>
              <span className="text-amber-300">
                Sinking <strong className="cad-num">{summary.sinking}</strong>
              </span>
            </div>
            <button
              type="button"
              onClick={() => void fetchBalance()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#121a28] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
        </div>

        {/* Filter Toolbar */}
        <div className="mt-3 flex flex-wrap items-center gap-2.5">
          <div className="relative min-w-[220px] flex-1 max-w-sm">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search item name or ClassName..."
              className="w-full rounded border border-[#1e2a3d] bg-[#0a1019] py-1.5 pl-8 pr-7 font-mono text-xs text-slate-200 placeholder:text-slate-500 focus:border-sky-500/60 focus:outline-none"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
                aria-label="Clear search"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>

          <div className="flex items-center gap-1 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[11px]">
            <Filter className="mx-1.5 h-3 w-3 text-slate-500" />
            {(['all', 'deficit', 'surplus', 'balanced', 'unused'] as StatusFilter[]).map((st) => (
              <button
                key={st}
                type="button"
                onClick={() => setStatusFilter(st)}
                className={`rounded px-2 py-1 capitalize transition ${
                  statusFilter === st
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {st}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-1 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[11px]">
            {(['all', 'solid', 'fluid'] as FormFilter[]).map((fm) => (
              <button
                key={fm}
                type="button"
                onClick={() => setFormFilter(fm)}
                className={`inline-flex items-center gap-1 rounded px-2 py-1 capitalize transition ${
                  formFilter === fm
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {fm === 'fluid' && <Droplets className="h-3 w-3" />}
                {fm === 'solid' && <Package className="h-3 w-3" />}
                {fm === 'all' ? 'All Forms' : fm === 'fluid' ? 'Fluids/Gas' : 'Solids'}
              </button>
            ))}
          </div>

          <div className="ml-auto font-mono text-[11px] text-slate-400">
            Showing <span className="cad-num text-slate-200">{filteredItems.length}</span> of{' '}
            <span className="cad-num text-slate-200">{items.length}</span>
          </div>
        </div>
      </div>

      {/* Main Split Workspace */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Table Area */}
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
                <tr>
                  <th className="px-4 py-2.5">
                    <button
                      type="button"
                      onClick={() => toggleSort('display_name')}
                      className="inline-flex items-center gap-1 hover:text-slate-200"
                    >
                      Item {renderSortIcon('display_name')}
                    </button>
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
              </thead>
              <tbody className="divide-y divide-[#162030]">
                {filteredItems.map((row) => {
                  const fluid = isFluidRow(row);
                  const isSelected = row.item_class === selectedItemClass;
                  const netTone =
                    row.net_live > 0.05
                      ? 'text-emerald-400'
                      : row.net_live < -0.05
                        ? 'text-rose-400'
                        : 'text-slate-300';
                  const netPrefix = row.net_live > 0.05 ? '+' : '';
                  const unitSuffix = fluid ? ' m3/m' : '/m';

                  return (
                    <tr
                      key={row.item_class}
                      onClick={() =>
                        setSelectedItemClass(isSelected ? null : row.item_class)
                      }
                      className={`cursor-pointer transition ${
                        isSelected
                          ? 'bg-sky-500/15'
                          : 'hover:bg-[#101826]'
                      }`}
                    >
                      <td className="px-4 py-2.5">
                        <div className="flex items-center gap-2.5">
                          <span
                            className="h-3 w-3 shrink-0 rounded-sm border border-white/10"
                            style={{ backgroundColor: row.color }}
                          />
                          <div className="min-w-0">
                            <div className="truncate font-medium text-slate-100">
                              {row.display_name}
                            </div>
                            <div className="flex items-center gap-2 font-mono text-[10px] text-slate-500">
                              <span>{fluid ? 'm3/min' : `stack ${row.stack_size}`}</span>
                              <span>
                                {row.producer_count}P / {row.consumer_count}C
                              </span>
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
                        {formatNumber(row.live_prod, 1)}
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
                          <span className="text-[10px] font-normal opacity-75">
                            {unitSuffix}
                          </span>
                        </div>
                        <div className="text-[10px] text-slate-500">
                          max {row.net_max > 0.05 ? '+' : ''}
                          {formatNumber(row.net_max, 1)}
                        </div>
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
                })}
              </tbody>
            </table>
          )}
        </div>

        {/* Item Locations Drill-Down Panel */}
        {selectedItemClass && (
          <aside className="flex w-[400px] shrink-0 flex-col border-l border-[#1e2a3d] bg-[#0b111b]">
            <div className="flex items-start justify-between gap-2 border-b border-[#1e2a3d] px-4 py-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  {selectedRow && (
                    <span
                      className="h-3 w-3 shrink-0 rounded-sm"
                      style={{ backgroundColor: selectedRow.color }}
                    />
                  )}
                  <h2 className="truncate text-sm font-semibold text-slate-100">
                    {locations?.display_name ?? selectedRow?.display_name ?? selectedItemClass}
                  </h2>
                </div>
                <div className="mt-0.5 truncate font-mono text-[10px] text-slate-500">
                  {selectedItemClass}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedItemClass(null)}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                aria-label="Close item locations panel"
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
                </div>
                <div>
                  <div className="text-[10px] text-slate-500">Live Cons</div>
                  <div className="cad-num text-sky-300">
                    {formatNumber(selectedRow.live_cons, 1)}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-slate-500">Stored</div>
                  <div className="cad-num text-slate-200">
                    {formatStored(selectedRow.stored_total, isFluidRow(selectedRow))}
                  </div>
                </div>
              </div>
            )}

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
        )}
      </div>
    </div>
  );
}
