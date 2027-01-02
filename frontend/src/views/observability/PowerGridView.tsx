import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  BatteryCharging,
  BatteryFull,
  BatteryWarning,
  Crosshair,
  Factory,
  Flame,
  Info,
  Loader2,
  PowerOff,
  RefreshCw,
  Sparkles,
  Zap,
} from 'lucide-react';
import {
  api,
  type AlertItem,
  type FactorySummary,
  type MachineDetail,
  type PowerGridResponse,
  type Schemas,
} from '../../api/client';

type PowerCircuitDetail = Schemas['PowerCircuitDetail'] & {
  is_isolated_dead?: boolean;
  wasting_fuel_gens?: number;
  wasted_fuel_per_min?: number;
  wasted_capacity_mw?: number;
};

type PowerGridTab = 'active' | 'dead';

function isCircuitDead(circuit: PowerCircuitDetail): boolean {
  return Boolean(circuit.is_isolated_dead);
}

function isCircuitWastingFuel(circuit: PowerCircuitDetail): boolean {
  return (
    isCircuitDead(circuit) &&
    ((circuit.wasting_fuel_gens ?? 0) > 0 || circuit.capacity_mw > 0)
  );
}

const FLUID_FUEL_CLASSES = new Set([
  'Desc_LiquidFuel_C',
  'Desc_LiquidBiofuel_C',
  'Desc_LiquidTurboFuel_C',
  'Desc_RocketFuel_C',
  'Desc_IonizedFuel_C',
  'Desc_LiquidOil_C',
  'Desc_HeavyOilResidue_C',
]);

function isFluidFuelItem(
  fuelClass?: string | null,
  fuelName?: string | null,
  buildingClass?: string | null,
  supplyUnit?: string | null,
): boolean {
  if (supplyUnit === 'm3/min') return true;
  if (supplyUnit === 'items/min') return false;
  if (fuelClass && FLUID_FUEL_CLASSES.has(fuelClass)) return true;
  if (fuelClass && fuelClass.toLowerCase().includes('liquid')) return true;
  if (buildingClass && buildingClass.toLowerCase().includes('generatorfuel')) return true;
  const lower = (fuelName ?? '').toLowerCase();
  return (
    lower.includes('liquid') ||
    lower === 'fuel' ||
    lower.includes('turbofuel') ||
    lower.includes('rocket fuel') ||
    lower.includes('ionized fuel')
  );
}

interface DeadCircuitFuelBreakdown {
  fuelName: string;
  unit: 'items/min' | 'm3/min';
  ratePerMin: number;
}

function getDeadCircuitFuelBreakdown(circuit: PowerCircuitDetail): DeadCircuitFuelBreakdown {
  const ratePerMin = circuit.wasted_fuel_per_min ?? 0;
  const gens = circuit.generators ?? [];
  const primaryGen =
    gens.find((g) => g.active_count > 0 && g.fuel_item_name) ??
    gens.find((g) => g.fuel_item_name) ??
    gens[0];
  const nonWaterSupplies = (circuit.fuel_supplies ?? []).filter(
    (fs) => fs.fuel_item_class !== 'Desc_Water_C',
  );
  const matchedSupply =
    (primaryGen?.fuel_item_class
      ? nonWaterSupplies.find((fs) => fs.fuel_item_class === primaryGen.fuel_item_class)
      : undefined) ?? nonWaterSupplies[0];
  const fuelClass = primaryGen?.fuel_item_class ?? matchedSupply?.fuel_item_class ?? null;
  const fuelName = primaryGen?.fuel_item_name ?? matchedSupply?.fuel_item_name ?? 'Fuel';
  const fluid = isFluidFuelItem(
    fuelClass,
    fuelName,
    primaryGen?.building_class,
    matchedSupply?.unit,
  );
  return {
    fuelName,
    unit: fluid ? 'm3/min' : 'items/min',
    ratePerMin,
  };
}

function formatDeadFuelBreakdown(item: DeadCircuitFuelBreakdown, digits = 1): string {
  const num = formatNumber(item.ratePerMin, digits);
  return item.unit === 'm3/min'
    ? `${num} m3/min ${item.fuelName}`
    : `${num}/min ${item.fuelName}`;
}

function summarizeWastedFuelByUnit(
  circuits: PowerCircuitDetail[],
  digits = 1,
): string {
  const grouped = new Map<string, DeadCircuitFuelBreakdown>();
  for (const c of circuits) {
    const info = getDeadCircuitFuelBreakdown(c);
    if (info.ratePerMin <= 0) continue;
    const key = `${info.fuelName}::${info.unit}`;
    const existing = grouped.get(key);
    if (existing) {
      existing.ratePerMin += info.ratePerMin;
    } else {
      grouped.set(key, { ...info });
    }
  }
  const entries = Array.from(grouped.values()).sort((a, b) => b.ratePerMin - a.ratePerMin);
  if (entries.length === 0) return '0';
  return entries.map((e) => formatDeadFuelBreakdown(e, digits)).join(' + ');
}
import { useAppStore } from '../../store';
import { formatMw, formatNumber, formatRate } from '../../components/telemetry';

interface UnpoweredMachineItem {
  id: string;
  label: string;
  sublabel: string;
  factoryId: string | null;
  factoryName: string | null;
  posM: { x: number; y: number; z: number } | null;
  powerMw: number | null;
}

function formatDurationHours(hours: number): string {
  if (!Number.isFinite(hours) || hours <= 0) return '< 1m';
  const totalSec = Math.round(hours * 3600);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h >= 24) {
    const days = Math.floor(h / 24);
    return `${days}d ${h % 24}h`;
  }
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

function computeBatteryStatus(circuit: PowerCircuitDetail): {
  mode: 'draining' | 'charging' | 'standby' | 'none';
  etaLabel: string;
  rateMw: number;
} {
  if (circuit.battery_count <= 0 || circuit.battery_capacity_mwh <= 0) {
    return { mode: 'none', etaLabel: 'No Power Storage installed', rateMw: 0 };
  }
  const netDeltaMw = circuit.production_mw - circuit.consumption_mw;
  if (netDeltaMw < -0.1) {
    const drainMw = Math.abs(netDeltaMw);
    const hoursLeft = circuit.battery_stored_mwh / drainMw;
    return {
      mode: 'draining',
      etaLabel:
        circuit.battery_stored_mwh <= 0.01
          ? 'Depleted (0m left)'
          : `Draining in ${formatDurationHours(hoursLeft)}`,
      rateMw: -drainMw,
    };
  }
  if (circuit.battery_pct < 99.9 && netDeltaMw > 0.1) {
    // Satisfactory Power Storage charges at max 100 MW per battery
    const chargeMw = Math.min(netDeltaMw, circuit.battery_count * 100);
    const remainingMwh = Math.max(0, circuit.battery_capacity_mwh - circuit.battery_stored_mwh);
    const hoursToFull = chargeMw > 0 ? remainingMwh / chargeMw : 0;
    return {
      mode: 'charging',
      etaLabel: `Full in ${formatDurationHours(hoursToFull)}`,
      rateMw: chargeMw,
    };
  }
  return {
    mode: 'standby',
    etaLabel: 'Charged (standby reserve)',
    rateMw: 0,
  };
}

function fuelStatusClass(status: 'healthy' | 'tight' | 'deficit'): string {
  switch (status) {
    case 'healthy':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'tight':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    case 'deficit':
      return 'bg-rose-500/15 text-rose-300 border-rose-500/45';
  }
}

export function PowerGridView() {
  const dataVersion = useAppStore((s) => s.dataVersion);
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const planOnly = useAppStore((s) => s.planOnly);
  const includeMutedAlerts = useAppStore((s) => s.includeMutedAlerts);
  const selectedCircuitId = useAppStore((s) => s.selectedPowerCircuitId);
  const setSelectedCircuitId = useAppStore((s) => s.setSelectedPowerCircuitId);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setLayerVisibility = useAppStore((s) => s.setLayerVisibility);

  const [data, setData] = useState<PowerGridResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [unpoweredMachines, setUnpoweredMachines] = useState<UnpoweredMachineItem[]>([]);
  const [factoryCoords, setFactoryCoords] = useState<Record<string, { x: number; y: number }>>({});
  const [activeTab, setActiveTab] = useState<PowerGridTab>('active');

  const fetchPower = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const [powerRes, factoriesRes, alertsRes] = await Promise.all([
        api.getPowerGrid(signal),
        api.listFactories({ hide_legacy: false }, signal).catch(() => null),
        api
          .getAlerts(
            { hide_legacy: hideLegacy, plan_only: planOnly, include_muted: includeMutedAlerts },
            signal,
          )
          .catch(() => null),
      ]);
      setData(powerRes);

      const coordMap: Record<string, { x: number; y: number }> = {};
      const unpoweredList: UnpoweredMachineItem[] = [];
      const seenIds = new Set<string>();

      const factories: FactorySummary[] = factoriesRes?.factories ?? [];
      const unpoweredFactories: FactorySummary[] = [];
      for (const fac of factories) {
        coordMap[fac.factory_id] = { x: fac.centroid_m.x, y: fac.centroid_m.y };
        if (hideLegacy && fac.is_legacy) continue;
        if (planOnly && !(fac.in_plan ?? Boolean(fac.linked_plan_id))) continue;
        if (
          fac.health_status === 'unpowered' ||
          (fac.inferred_flags ?? []).some((flag) => flag.toLowerCase().includes('unpowered'))
        ) {
          unpoweredFactories.push(fac);
        }
      }
      setFactoryCoords(coordMap);

      // Pull machine-level details for up to 8 unpowered factories to list individual machines
      const detailResults = await Promise.all(
        unpoweredFactories.slice(0, 8).map((fac) =>
          api.getFactoryDetail(fac.factory_id, signal).catch(() => null),
        ),
      );

      for (const detail of detailResults) {
        if (!detail) continue;
        const machines: MachineDetail[] = (detail.machines ?? []).filter(
          (m) =>
            m.health_status === 'unpowered' ||
            (m.inferred_flags ?? []).some((f) => f.toLowerCase().includes('unpowered')),
        );
        if (machines.length > 0) {
          for (const m of machines) {
            if (seenIds.has(m.actor_id)) continue;
            seenIds.add(m.actor_id);
            unpoweredList.push({
              id: m.actor_id,
              label: m.building_name,
              sublabel: m.recipe_name ?? 'No recipe',
              factoryId: detail.factory_id,
              factoryName: detail.name,
              posM: m.pos_m,
              powerMw: m.power_mw,
            });
          }
        } else if (!seenIds.has(detail.factory_id)) {
          seenIds.add(detail.factory_id);
          unpoweredList.push({
            id: detail.factory_id,
            label: `${detail.name} (${detail.machine_count} machines)`,
            sublabel: 'Factory circuit deficit',
            factoryId: detail.factory_id,
            factoryName: detail.name,
            posM: detail.centroid_m,
            powerMw: detail.power_mw,
          });
        }
      }

      // Also include any power/unpowered alerts not already represented
      const alerts: AlertItem[] = alertsRes?.alerts ?? [];
      for (const alert of alerts) {
        const lowerCode = `${alert.code} ${alert.title}`.toLowerCase();
        if (lowerCode.includes('unpowered') || lowerCode.includes('power_deficit')) {
          const key = alert.entity_id ?? alert.fingerprint;
          if (seenIds.has(key)) continue;
          seenIds.add(key);
          unpoweredList.push({
            id: key,
            label: alert.title,
            sublabel: alert.detail,
            factoryId: alert.entity_type === 'factory' ? (alert.entity_id ?? null) : null,
            factoryName: null,
            posM: alert.pos_m ?? null,
            powerMw: null,
          });
        }
      }

      setUnpoweredMachines(unpoweredList);
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setError((err as Error).message || 'Failed to load power grid telemetry');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [hideLegacy, planOnly, includeMutedAlerts]);

  useEffect(() => {
    const ctrl = new AbortController();
    void fetchPower(ctrl.signal);
    return () => ctrl.abort();
  }, [fetchPower, dataVersion]);

  const sortedCircuits = useMemo(() => {
    const list = (data?.circuits ?? []) as PowerCircuitDetail[];
    return [...list].sort((a, b) => b.capacity_mw - a.capacity_mw || a.circuit_id - b.circuit_id);
  }, [data]);

  const activeCircuits = useMemo(
    () => sortedCircuits.filter((c) => !isCircuitDead(c)),
    [sortedCircuits],
  );

  const deadCircuits = useMemo(
    () => sortedCircuits.filter((c) => isCircuitDead(c)),
    [sortedCircuits],
  );

  const wastingDeadCircuits = useMemo(
    () => deadCircuits.filter((c) => isCircuitWastingFuel(c)),
    [deadCircuits],
  );

  const wastedFuelSummaryText = useMemo(
    () => summarizeWastedFuelByUnit(wastingDeadCircuits, 1),
    [wastingDeadCircuits],
  );

  const totalWastedCapacityMw = useMemo(
    () =>
      wastingDeadCircuits.reduce(
        (sum, c) =>
          sum +
          (c.wasted_capacity_mw !== undefined && c.wasted_capacity_mw > 0
            ? c.wasted_capacity_mw
            : c.capacity_mw),
        0,
      ),
    [wastingDeadCircuits],
  );

  useEffect(() => {
    if (selectedCircuitId === null) return;
    const target = sortedCircuits.find((c) => c.circuit_id === selectedCircuitId);
    if (!target) return;
    setActiveTab(isCircuitDead(target) ? 'dead' : 'active');
  }, [selectedCircuitId, sortedCircuits]);

  const visibleCircuits = activeTab === 'dead' ? deadCircuits : activeCircuits;

  const mainCircuitId = useMemo(() => {
    return (activeCircuits[0] ?? sortedCircuits[0])?.circuit_id ?? null;
  }, [activeCircuits, sortedCircuits]);

  const activeCircuit = useMemo(() => {
    if (visibleCircuits.length === 0) return null;
    if (selectedCircuitId !== null) {
      const found = visibleCircuits.find((c) => c.circuit_id === selectedCircuitId);
      if (found) return found;
    }
    return visibleCircuits[0];
  }, [visibleCircuits, selectedCircuitId]);

  const batteryInfo = useMemo(
    () => (activeCircuit ? computeBatteryStatus(activeCircuit) : null),
    [activeCircuit],
  );

  const gaugeMaxMw = useMemo(() => {
    if (!activeCircuit) return 100;
    return Math.max(
      1,
      activeCircuit.capacity_mw,
      activeCircuit.production_mw,
      activeCircuit.consumption_mw,
      activeCircuit.max_consumption_mw,
    );
  }, [activeCircuit]);

  const handleShowOnMap = (
    pos: { x: number; y: number } | null,
    label: string,
    factoryId?: string | null,
  ) => {
    if (!pos) return;
    setLayerVisibility('powerCircuits', true);
    if (factoryId) {
      setLayerVisibility('factories', true);
      setSelectedFactoryId(factoryId);
    }
    focusMapOn(
      {
        x: pos.x,
        y: pos.y,
        zoom: 1.5,
        entityType: factoryId ? 'factory' : 'power',
        entityId: factoryId ?? undefined,
        label,
      },
      true,
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-[#080c12] text-slate-200">
      {/* Top Header */}
      <div className="shrink-0 border-b border-[#1e2a3d] bg-[#0c121c] px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-amber-500/35 bg-amber-500/10 text-amber-400">
              <Zap className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-sm font-semibold tracking-wide text-slate-100">
                Power Grid &amp; Fuel Supply
              </h1>
              <p className="font-mono text-[11px] text-slate-400">
                Power capacity, live load, battery reserve, and fuel supply
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {data && (
              <div className="cad-surface flex flex-wrap items-center gap-3 rounded px-3 py-1.5 font-mono text-[11px]">
                <span className="text-slate-400">
                  Total Cap{' '}
                  <strong className="cad-num text-emerald-300">
                    {formatMw(data.total_capacity_mw)}
                  </strong>
                </span>
                <span className="text-slate-400">
                  Live Load{' '}
                  <strong className="cad-num text-sky-300">
                    {formatMw(data.total_consumption_mw)}
                  </strong>
                </span>
                <span className="text-slate-400">
                  Peak Max{' '}
                  <strong className="cad-num text-amber-300">
                    {formatMw(data.total_max_consumption_mw)}
                  </strong>
                </span>
              </div>
            )}
            <button
              type="button"
              onClick={() => void fetchPower()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#121a28] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
        </div>

        {/* Single-Row Tab Switcher + Active Grid Selector + Compact Dead-Circuit Warning Chip */}
        {sortedCircuits.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <div
              className="inline-flex items-center gap-0.5 rounded border border-[#1e2a3d] bg-[#080d15] p-0.5 font-mono text-[11px]"
              role="tablist"
              aria-label="Power Grid circuit view"
            >
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'active'}
                onClick={() => {
                  setActiveTab('active');
                  if (activeCircuits.length > 0) {
                    const stillActive = activeCircuits.some(
                      (c) => c.circuit_id === selectedCircuitId,
                    );
                    if (!stillActive) {
                      setSelectedCircuitId(activeCircuits[0].circuit_id);
                    }
                  }
                }}
                className={`inline-flex items-center gap-1.5 rounded px-2.5 py-1 font-medium transition ${
                  activeTab === 'active'
                    ? 'bg-sky-500/20 text-sky-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <span>Active Grids</span>
                <span className="cad-num rounded bg-slate-800/80 px-1 py-0.25 text-[10px] text-slate-300">
                  {activeCircuits.length}
                </span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'dead'}
                onClick={() => {
                  setActiveTab('dead');
                  if (deadCircuits.length > 0) {
                    const stillDead = deadCircuits.some(
                      (c) => c.circuit_id === selectedCircuitId,
                    );
                    if (!stillDead) {
                      const firstTarget = wastingDeadCircuits[0] ?? deadCircuits[0];
                      setSelectedCircuitId(firstTarget.circuit_id);
                    }
                  }
                }}
                className={`inline-flex items-center gap-1.5 rounded px-2.5 py-1 font-medium transition ${
                  activeTab === 'dead'
                    ? 'bg-amber-500/20 text-amber-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <span>Dead Circuits</span>
                <span
                  className={`cad-num rounded px-1 py-0.25 text-[10px] ${
                    wastingDeadCircuits.length > 0
                      ? 'bg-amber-500/25 text-amber-200'
                      : 'bg-slate-800/80 text-slate-300'
                  }`}
                >
                  {deadCircuits.length}
                </span>
              </button>
            </div>

            {/* Active Grid Selector Pills (compact single row) */}
            {activeTab === 'active' && activeCircuits.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                {activeCircuits.map((circuit) => {
                  const isMain = circuit.circuit_id === mainCircuitId;
                  const isActive = activeCircuit?.circuit_id === circuit.circuit_id;

                  return (
                    <button
                      key={circuit.circuit_id}
                      type="button"
                      onClick={() => setSelectedCircuitId(circuit.circuit_id)}
                      className={`inline-flex items-center gap-2 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                        isActive
                          ? 'border-sky-500/60 bg-sky-500/15 text-sky-200'
                          : 'border-[#1e2a3d] bg-[#0a1019] text-slate-400 hover:border-[#2c3e59] hover:text-slate-200'
                      }`}
                    >
                      <span
                        className={`h-2 w-2 rounded-full ${
                          circuit.deficit_inferred
                            ? 'bg-rose-400'
                            : circuit.utilization_pct >= 85
                              ? 'bg-amber-400'
                              : 'bg-emerald-400'
                        }`}
                      />
                      <span>
                        Circuit #{circuit.circuit_id}
                        {isMain ? ' (Main Grid)' : ' (Subnet)'}
                      </span>
                      <span className="cad-num text-[10px] text-slate-400">
                        {formatMw(circuit.consumption_mw)} / {formatMw(circuit.capacity_mw)}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}

            {/* Single Compact Warning Chip when Dead Circuits are Wasting Fuel */}
            {activeTab === 'active' && wastingDeadCircuits.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  setActiveTab('dead');
                  const firstTarget = wastingDeadCircuits[0] ?? deadCircuits[0];
                  if (firstTarget) setSelectedCircuitId(firstTarget.circuit_id);
                }}
                className="ml-auto inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/12 px-2.5 py-1 font-mono text-[11px] text-amber-200 transition hover:border-amber-400/70 hover:bg-amber-500/20"
                title={`View ${wastingDeadCircuits.length} isolated dead circuits wasting ${formatMw(totalWastedCapacityMw)} into 0 MW load`}
              >
                <Flame className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                <span className="cad-num font-medium">
                  {wastingDeadCircuits.length} dead{' '}
                  {wastingDeadCircuits.length === 1 ? 'circuit' : 'circuits'} wasting ~
                  {wastedFuelSummaryText}
                </span>
                <span className="text-amber-400/70">·</span>
                <span className="font-semibold text-amber-100 underline decoration-amber-400/60 underline-offset-2">
                  View
                </span>
              </button>
            )}
          </div>
        )}
      </div>

      {/* Scrollable Body */}
      <div className="min-h-0 flex-1 overflow-y-auto p-5">
        {error ? (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
            {error}
          </div>
        ) : loading && !data ? (
          <div className="flex h-64 items-center justify-center gap-2 font-mono text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-amber-400" />
            Loading power grid telemetry...
          </div>
        ) : !activeCircuit ? (
          <div className="rounded border border-dashed border-[#1e2a3d] p-8 text-center font-mono text-xs text-slate-500">
            {activeTab === 'dead' ? (
              <div className="space-y-2">
                <div className="text-emerald-300/90">
                  No isolated or dead circuits detected in this save.
                </div>
                {activeCircuits.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setActiveTab('active')}
                    className="rounded border border-sky-500/45 bg-sky-500/15 px-2.5 py-1 text-[11px] text-sky-200 hover:bg-sky-500/25"
                  >
                    Back to Active Grids ({activeCircuits.length})
                  </button>
                )}
              </div>
            ) : sortedCircuits.length > 0 ? (
              <div className="space-y-2">
                <div>No active powered grids detected.</div>
                <button
                  type="button"
                  onClick={() => setActiveTab('dead')}
                  className="rounded border border-amber-500/45 bg-amber-500/15 px-2.5 py-1 text-[11px] text-amber-200 hover:bg-amber-500/25"
                >
                  View Dead Circuits ({deadCircuits.length})
                </button>
              </div>
            ) : (
              'No power circuits detected in the active snapshot.'
            )}
          </div>
        ) : (
          <div className="mx-auto max-w-7xl space-y-5">
            {/* Compact Scannable Dead Circuits Table (only on Dead Circuits tab) */}
            {activeTab === 'dead' && deadCircuits.length > 0 && (
              <div className="cad-surface overflow-hidden rounded-md">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1e2a3d] bg-[#0c1421] px-4 py-2.5">
                  <div className="flex items-center gap-2">
                    <Flame className="h-3.5 w-3.5 text-amber-400" />
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      Isolated Dead Circuits ({deadCircuits.length})
                    </h2>
                  </div>
                  {wastingDeadCircuits.length > 0 && (
                    <span className="cad-num font-mono text-[11px] text-amber-200">
                      Total waste: ~{wastedFuelSummaryText} ·{' '}
                      {formatMw(totalWastedCapacityMw)} into 0 MW load
                    </span>
                  )}
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-[#1e2a3d] bg-[#0a1019] font-mono text-[10px] uppercase text-slate-500">
                      <tr>
                        <th className="px-4 py-2">Circuit</th>
                        <th className="px-3 py-2">Status</th>
                        <th className="px-3 py-2 text-right">Burning Gens</th>
                        <th className="px-3 py-2 text-right">Wasted Fuel</th>
                        <th className="px-4 py-2 text-right">Unconnected Capacity</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#162030]">
                      {deadCircuits.map((circuit) => {
                        const isSelected = activeCircuit.circuit_id === circuit.circuit_id;
                        const isWasting = isCircuitWastingFuel(circuit);
                        const deadFuelInfo = getDeadCircuitFuelBreakdown(circuit);
                        const wastedMw =
                          circuit.wasted_capacity_mw !== undefined &&
                          circuit.wasted_capacity_mw > 0
                            ? circuit.wasted_capacity_mw
                            : circuit.capacity_mw;

                        return (
                          <tr
                            key={circuit.circuit_id}
                            onClick={() => setSelectedCircuitId(circuit.circuit_id)}
                            className={`cursor-pointer transition ${
                              isSelected ? 'bg-amber-500/12' : 'hover:bg-[#101826]'
                            }`}
                          >
                            <td className="px-4 py-2 font-mono font-semibold text-slate-100">
                              Circuit #{circuit.circuit_id}
                            </td>
                            <td className="px-3 py-2">
                              {isWasting ? (
                                <span className="inline-flex items-center gap-1 rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-200">
                                  <Flame className="h-2.5 w-2.5 text-amber-400" />
                                  Wasting Fuel
                                </span>
                              ) : (
                                <span className="rounded border border-slate-600/50 bg-slate-800/70 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                                  Idle
                                </span>
                              )}
                            </td>
                            <td className="cad-num px-3 py-2 text-right font-mono text-slate-300">
                              {circuit.wasting_fuel_gens ?? 0}
                            </td>
                            <td className="cad-num px-3 py-2 text-right font-mono text-amber-200">
                              {isWasting
                                ? `~${formatDeadFuelBreakdown(deadFuelInfo, 1)}`
                                : '0'}
                            </td>
                            <td className="cad-num px-4 py-2 text-right font-mono text-slate-200">
                              {formatMw(wastedMw)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* Isolated Dead Circuit Banner */}
            {isCircuitWastingFuel(activeCircuit) && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded border border-amber-500/45 bg-amber-500/10 px-4 py-3">
                <div className="flex items-start gap-2.5">
                  <Flame className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                  <div>
                    <div className="flex flex-wrap items-center gap-2 text-xs font-semibold text-amber-100">
                      <span>Dead Circuit #{activeCircuit.circuit_id}</span>
                      <span className="inline-flex items-center gap-1 rounded border border-amber-400/50 bg-amber-500/20 px-2 py-0.5 font-mono text-[10px] font-semibold text-amber-100">
                        Wasting Fuel
                      </span>
                    </div>
                    <p className="mt-1 font-mono text-[11px] text-amber-200/95">
                      Wasting ~{formatDeadFuelBreakdown(getDeadCircuitFuelBreakdown(activeCircuit), 1)} ·{' '}
                      {formatMw(
                        activeCircuit.wasted_capacity_mw !== undefined &&
                          activeCircuit.wasted_capacity_mw > 0
                          ? activeCircuit.wasted_capacity_mw
                          : activeCircuit.capacity_mw,
                      )}{' '}
                      into 0 MW load
                      {(activeCircuit.wasting_fuel_gens ?? 0) > 0
                        ? ` (${activeCircuit.wasting_fuel_gens} burning ${
                            activeCircuit.wasting_fuel_gens === 1 ? 'generator' : 'generators'
                          })`
                        : ''}
                      .
                    </p>
                  </div>
                </div>
              </div>
            )}

            {isCircuitDead(activeCircuit) && !isCircuitWastingFuel(activeCircuit) && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded border border-slate-600/50 bg-slate-800/40 px-4 py-2.5">
                <div className="flex items-center gap-2.5">
                  <span className="rounded border border-slate-600/60 bg-slate-800 px-2 py-0.5 font-mono text-[10px] font-semibold text-slate-300">
                    Isolated · Idle
                  </span>
                  <span className="font-mono text-[11px] text-slate-400">
                    Circuit #{activeCircuit.circuit_id} has 0 MW load and no active fuel burn.
                  </span>
                </div>
              </div>
            )}

            {/* Deficit Banner */}
            {activeCircuit.deficit_inferred && (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded border border-rose-500/50 bg-rose-500/10 px-4 py-3">
                <div className="flex items-center gap-2.5">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
                  <div>
                    <div className="flex items-center gap-2 text-xs font-semibold text-rose-200">
                      <span>Power Deficit on Circuit #{activeCircuit.circuit_id}</span>
                      <span
                        title="Estimated from saved circuit capacity vs consumption balance."
                        className="inline-flex cursor-help items-center gap-1 font-mono text-[10px] font-normal text-rose-300/75"
                      >
                        <Info className="h-3 w-3" />
                        Estimated from save
                      </span>
                    </div>
                    <p className="mt-0.5 font-mono text-[11px] text-rose-300/80">
                      Live consumption ({formatMw(activeCircuit.consumption_mw)}) exceeds
                      capacity ({formatMw(activeCircuit.capacity_mw)}) by{' '}
                      {formatMw(
                        Math.max(0, activeCircuit.consumption_mw - activeCircuit.capacity_mw),
                      )}
                      .
                    </p>
                  </div>
                </div>
              </div>
            )}

            {/* Top Row: Headroom Gauge + Battery Reserve */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              {/* Capacity vs Production vs Consumption vs Max Consumption Gauge */}
              <div className="cad-surface rounded-md p-4 lg:col-span-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                      Circuit #{activeCircuit.circuit_id} Load &amp; Headroom Gauge
                    </h2>
                    <span
                      title="Estimated from saved generator and consumer telemetry."
                      className="inline-flex cursor-help items-center text-slate-500 transition hover:text-slate-300"
                      aria-label="Estimated from saved generator and consumer telemetry"
                    >
                      <Info className="h-3.5 w-3.5" />
                    </span>
                    {activeCircuit.deficit_inferred && (
                      <span className="rounded border border-rose-500/45 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium text-rose-300">
                        Power Deficit
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2 font-mono text-[11px]">
                    {activeCircuit.alien_power_boost_pct > 0 && (
                      <span className="inline-flex items-center gap-1 rounded border border-purple-500/40 bg-purple-500/15 px-2 py-0.5 text-purple-300">
                        <Sparkles className="h-3 w-3" />
                        Alien Boost +{formatNumber(activeCircuit.alien_power_boost_pct, 1)}%
                      </span>
                    )}
                    <span
                      className={`rounded border px-2 py-0.5 ${
                        activeCircuit.deficit_inferred
                          ? 'border-rose-500/45 bg-rose-500/15 text-rose-300'
                          : activeCircuit.utilization_pct >= 85
                            ? 'border-amber-500/45 bg-amber-500/15 text-amber-300'
                            : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                      }`}
                    >
                      {formatNumber(activeCircuit.utilization_pct, 1)}% Utilized
                    </span>
                  </div>
                </div>

                {/* Four-bar telemetry gauge */}
                <div className="mt-4 space-y-3">
                  {[
                    {
                      label: 'Capacity',
                      value: activeCircuit.capacity_mw,
                      barClass: 'bg-emerald-500/80',
                      textClass: 'text-emerald-300',
                    },
                    {
                      label: 'Production',
                      value: activeCircuit.production_mw,
                      barClass: 'bg-teal-400/85',
                      textClass: 'text-teal-300',
                    },
                    {
                      label: 'Live Consumption',
                      value: activeCircuit.consumption_mw,
                      barClass: activeCircuit.deficit_inferred
                        ? 'bg-rose-500'
                        : 'bg-sky-400',
                      textClass: activeCircuit.deficit_inferred
                        ? 'text-rose-300'
                        : 'text-sky-300',
                    },
                    {
                      label: 'Max Consumption (Peak)',
                      value: activeCircuit.max_consumption_mw,
                      barClass:
                        activeCircuit.max_consumption_mw > activeCircuit.capacity_mw
                          ? 'bg-amber-500'
                          : 'bg-indigo-400/80',
                      textClass:
                        activeCircuit.max_consumption_mw > activeCircuit.capacity_mw
                          ? 'text-amber-300'
                          : 'text-indigo-300',
                    },
                  ].map((metric) => {
                    const pct = Math.min(100, Math.max(0, (metric.value / gaugeMaxMw) * 100));
                    return (
                      <div key={metric.label} className="space-y-1">
                        <div className="flex items-center justify-between font-mono text-[11px]">
                          <span className="text-slate-400">{metric.label}</span>
                          <span className={`cad-num font-medium ${metric.textClass}`}>
                            {formatMw(metric.value)}
                          </span>
                        </div>
                        <div className="h-2.5 w-full overflow-hidden rounded bg-[#090f18] ring-1 ring-[#1e2a3d]">
                          <div
                            className={`h-full rounded transition-all duration-300 ${metric.barClass}`}
                            style={{ width: `${pct}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>

                {/* Headroom KPI Footer */}
                <div className="mt-4 grid grid-cols-2 gap-3 border-t border-[#1e2a3d] pt-3 sm:grid-cols-3">
                  <div>
                    <div className="font-mono text-[10px] uppercase text-slate-500">
                      Live Headroom
                    </div>
                    <div
                      className={`cad-num text-sm font-semibold ${
                        activeCircuit.headroom_mw < 0
                          ? 'text-rose-400'
                          : activeCircuit.headroom_mw < activeCircuit.capacity_mw * 0.15
                            ? 'text-amber-300'
                            : 'text-emerald-300'
                      }`}
                    >
                      {activeCircuit.headroom_mw > 0 ? '+' : ''}
                      {formatMw(activeCircuit.headroom_mw)}
                    </div>
                  </div>
                  <div>
                    <div className="font-mono text-[10px] uppercase text-slate-500">
                      Peak Margin (Cap - Max)
                    </div>
                    {(() => {
                      const peakMargin =
                        activeCircuit.capacity_mw - activeCircuit.max_consumption_mw;
                      return (
                        <div
                          className={`cad-num text-sm font-semibold ${
                            peakMargin < 0 ? 'text-amber-300' : 'text-slate-200'
                          }`}
                        >
                          {peakMargin > 0 ? '+' : ''}
                          {formatMw(peakMargin)}
                        </div>
                      );
                    })()}
                  </div>
                  <div>
                    <div className="font-mono text-[10px] uppercase text-slate-500">
                      Circuit Status
                    </div>
                    <div className="mt-0.5 flex items-center gap-1.5 font-mono text-xs">
                      <span
                        className={`h-2 w-2 rounded-full ${
                          isCircuitWastingFuel(activeCircuit)
                            ? 'animate-pulse bg-fuchsia-400'
                            : isCircuitDead(activeCircuit)
                              ? 'bg-slate-500'
                              : activeCircuit.deficit_inferred
                                ? 'bg-rose-400'
                                : 'bg-emerald-400'
                        }`}
                      />
                      <span
                        className={
                          isCircuitWastingFuel(activeCircuit)
                            ? 'text-amber-200'
                            : isCircuitDead(activeCircuit)
                              ? 'text-slate-400'
                              : activeCircuit.deficit_inferred
                                ? 'text-rose-300'
                                : 'text-emerald-300'
                        }
                      >
                        {isCircuitWastingFuel(activeCircuit)
                          ? 'Wasting Fuel (Dead)'
                          : isCircuitDead(activeCircuit)
                            ? 'Isolated · Idle'
                            : activeCircuit.deficit_inferred
                              ? 'Power Deficit'
                              : 'Stable'}
                      </span>
                    </div>
                  </div>
                </div>
              </div>

              {/* Battery Charge & Drain ETA Card */}
              <div className="cad-surface flex flex-col justify-between rounded-md p-4">
                <div>
                  <div className="flex items-center justify-between">
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                      Power Storage
                    </h2>
                    {batteryInfo?.mode === 'draining' ? (
                      <BatteryWarning className="h-4 w-4 text-rose-400" />
                    ) : batteryInfo?.mode === 'charging' ? (
                      <BatteryCharging className="h-4 w-4 text-sky-400" />
                    ) : (
                      <BatteryFull className="h-4 w-4 text-emerald-400" />
                    )}
                  </div>

                  <div className="mt-4 flex items-baseline justify-between">
                    <div className="cad-num text-3xl font-bold text-slate-100">
                      {formatNumber(activeCircuit.battery_pct, 1)}%
                    </div>
                    <div className="font-mono text-xs text-slate-400">
                      {activeCircuit.battery_count}{' '}
                      {activeCircuit.battery_count === 1 ? 'battery' : 'batteries'}
                    </div>
                  </div>

                  <div className="mt-2.5 h-3.5 w-full overflow-hidden rounded bg-[#090f18] p-0.5 ring-1 ring-[#1e2a3d]">
                    <div
                      className={`h-full rounded-sm transition-all duration-300 ${
                        batteryInfo?.mode === 'draining'
                          ? 'bg-rose-500'
                          : batteryInfo?.mode === 'charging'
                            ? 'bg-sky-400'
                            : 'bg-emerald-500'
                      }`}
                      style={{
                        width: `${Math.min(100, Math.max(0, activeCircuit.battery_pct))}%`,
                      }}
                    />
                  </div>

                  <div className="mt-3 space-y-1.5 font-mono text-xs">
                    <div className="flex justify-between">
                      <span className="text-slate-500">Stored Energy</span>
                      <span className="cad-num text-slate-200">
                        {formatNumber(activeCircuit.battery_stored_mwh, 1)} /{' '}
                        {formatNumber(activeCircuit.battery_capacity_mwh, 1)} MWh
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-500">Drain / Charge ETA</span>
                      <span
                        className={`cad-num font-medium ${
                          batteryInfo?.mode === 'draining'
                            ? 'text-rose-300'
                            : batteryInfo?.mode === 'charging'
                              ? 'text-sky-300'
                              : 'text-emerald-300'
                        }`}
                      >
                        {batteryInfo?.etaLabel ?? 'N/A'}
                      </span>
                    </div>
                    {batteryInfo && batteryInfo.rateMw !== 0 && (
                      <div className="flex justify-between">
                        <span className="text-slate-500">Net Battery Flow</span>
                        <span
                          className={`cad-num ${
                            batteryInfo.rateMw < 0 ? 'text-rose-300' : 'text-sky-300'
                          }`}
                        >
                          {batteryInfo.rateMw > 0 ? '+' : ''}
                          {formatMw(batteryInfo.rateMw)}
                        </span>
                      </div>
                    )}
                  </div>
                </div>

                <div className="mt-4 rounded border border-[#1e2a3d] bg-[#0a1019] px-3 py-2 font-mono text-[10px] text-slate-400">
                  ETA is calculated from saved battery MWh and net circuit production minus live
                  consumption.
                </div>
              </div>
            </div>

            {/* Middle Row: Generator Cluster Health + Fuel Supply Status */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {/* Generators */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between">
                  <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                    Generator Cluster Health
                  </h2>
                  <span className="font-mono text-[11px] text-slate-400">
                    {(activeCircuit.generators ?? []).reduce((s, g) => s + g.active_count, 0)} /{' '}
                    {(activeCircuit.generators ?? []).reduce((s, g) => s + g.count, 0)} active
                  </span>
                </div>

                {(activeCircuit.generators ?? []).length === 0 ? (
                  <div className="mt-3 rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                    No generators connected to this circuit.
                  </div>
                ) : (
                  <div className="mt-3 space-y-2.5">
                    {(activeCircuit.generators ?? []).map((gen, idx) => {
                      const activePct = gen.count > 0 ? (gen.active_count / gen.count) * 100 : 0;
                      const healthy = gen.active_count === gen.count && gen.count > 0;
                      return (
                        <div
                          key={`${gen.building_class}-${gen.fuel_item_class ?? idx}`}
                          className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div>
                              <div className="text-xs font-medium text-slate-100">
                                {gen.building_name}
                              </div>
                              <div className="font-mono text-[10px] text-slate-400">
                                Fuel: {gen.fuel_item_name ?? 'None / Passive'}
                              </div>
                            </div>
                            <div className="text-right font-mono">
                              <div className="cad-num text-xs text-emerald-300">
                                {formatMw(gen.production_mw)}
                                <span className="text-slate-500">
                                  {' '}
                                  / {formatMw(gen.capacity_mw)}
                                </span>
                              </div>
                              <div
                                className={`cad-num text-[10px] ${
                                  healthy ? 'text-emerald-400' : 'text-amber-300'
                                }`}
                              >
                                {gen.active_count} / {gen.count} online ({formatNumber(activePct, 0)}
                                %)
                              </div>
                            </div>
                          </div>
                          <div className="mt-2 h-1.5 w-full overflow-hidden rounded bg-[#141d2c]">
                            <div
                              className={`h-full ${healthy ? 'bg-emerald-500' : 'bg-amber-400'}`}
                              style={{ width: `${activePct}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* Fuel Supply Breakdown */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between">
                  <h2 className="flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                    <Flame className="h-3.5 w-3.5 text-amber-400" />
                    Fuel Supply Integrity
                  </h2>
                  <span className="font-mono text-[11px] text-slate-400">
                    {(activeCircuit.fuel_supplies ?? []).length} fuel lines
                  </span>
                </div>

                {(activeCircuit.fuel_supplies ?? []).length === 0 ? (
                  <div className="mt-3 rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                    No combustible fuel consumers tracked on this circuit.
                  </div>
                ) : (
                  <div className="mt-3 space-y-2.5">
                    {(activeCircuit.fuel_supplies ?? []).map((fuel) => (
                      <div
                        key={fuel.fuel_item_class}
                        className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-medium text-slate-100">
                            {fuel.fuel_item_name}
                          </span>
                          <span
                            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${fuelStatusClass(
                              fuel.status,
                            )}`}
                          >
                            {fuel.status}
                          </span>
                        </div>
                        <div className="mt-2 grid grid-cols-3 gap-2 font-mono text-[11px]">
                          <div>
                            <div className="text-[10px] text-slate-500">Supply</div>
                            <div className="cad-num text-emerald-300">
                              {formatRate(fuel.supply_per_min, fuel.unit)}
                            </div>
                          </div>
                          <div>
                            <div className="text-[10px] text-slate-500">Demand</div>
                            <div className="cad-num text-sky-300">
                              {formatRate(fuel.demand_per_min, fuel.unit)}
                            </div>
                          </div>
                          <div>
                            <div className="text-[10px] text-slate-500">Buffer</div>
                            <div className="cad-num text-slate-200">
                              {formatNumber(fuel.buffer_units, 1)}{' '}
                              {fuel.minutes_of_buffer !== null &&
                              fuel.minutes_of_buffer !== undefined
                                ? `(${formatNumber(fuel.minutes_of_buffer, 1)}m)`
                                : ''}
                            </div>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>

            {/* Bottom Row: Top Consumers + Inferred Unpowered Machines */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {/* Top Consumers */}
              <div className="cad-surface rounded-md p-4">
                <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                  Top Power Consumers on Circuit #{activeCircuit.circuit_id}
                </h2>

                {(activeCircuit.top_consumers ?? []).length === 0 ? (
                  <div className="mt-3 rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                    No consumers reported on this circuit.
                  </div>
                ) : (
                  <div className="mt-3 overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-[#1e2a3d] font-mono text-[10px] uppercase text-slate-500">
                        <tr>
                          <th className="py-2 pr-2">Factory / Consumer</th>
                          <th className="px-2 py-2 text-right">Machines</th>
                          <th className="px-2 py-2 text-right">Live</th>
                          <th className="px-2 py-2 text-right">Max</th>
                          <th className="py-2 pl-2 text-right">Map</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#162030]">
                        {(activeCircuit.top_consumers ?? []).map((consumer, idx) => {
                          const pos = consumer.factory_id
                            ? factoryCoords[consumer.factory_id] ?? null
                            : null;
                          return (
                            <tr key={`${consumer.factory_id ?? consumer.label}-${idx}`}>
                              <td className="py-2 pr-2 font-medium text-slate-200">
                                {consumer.label}
                              </td>
                              <td className="cad-num px-2 py-2 text-right text-slate-400">
                                {consumer.machine_count}
                              </td>
                              <td className="cad-num px-2 py-2 text-right text-sky-300">
                                {formatMw(consumer.consumption_mw)}
                              </td>
                              <td className="cad-num px-2 py-2 text-right text-slate-400">
                                {formatMw(consumer.max_consumption_mw)}
                              </td>
                              <td className="py-2 pl-2 text-right">
                                {pos ? (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      handleShowOnMap(pos, consumer.label, consumer.factory_id)
                                    }
                                    className="inline-flex items-center gap-1 rounded border border-sky-500/35 bg-sky-500/10 px-2 py-0.5 font-mono text-[10px] text-sky-300 hover:bg-sky-500/20"
                                  >
                                    <Crosshair className="h-2.5 w-2.5" />
                                    Map
                                  </button>
                                ) : (
                                  <span className="font-mono text-[10px] text-slate-600">n/a</span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              {/* Unpowered Machines List */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <PowerOff className="h-3.5 w-3.5 text-slate-400" />
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                      Unpowered Machines
                    </h2>
                    <span
                      title="Estimated from circuit power balance and machine status in your save."
                      className="inline-flex cursor-help items-center gap-1 font-mono text-[10px] text-slate-500 transition hover:text-slate-300"
                    >
                      <Info className="h-3 w-3" />
                      <span className="hidden sm:inline">Estimated from save</span>
                    </span>
                  </div>
                  <span className="cad-num font-mono text-[11px] text-slate-400">
                    {unpoweredMachines.length} detected
                  </span>
                </div>

                {unpoweredMachines.length === 0 ? (
                  <div className="mt-3 rounded border border-emerald-500/25 bg-emerald-500/5 p-4 font-mono text-xs text-emerald-300/90">
                    All machines on active circuits appear powered.
                  </div>
                ) : (
                  <div className="mt-3 max-h-[320px] space-y-2 overflow-y-auto pr-1">
                    {unpoweredMachines.map((item) => (
                      <div
                        key={item.id}
                        className="flex items-center justify-between gap-3 rounded border border-[#1e2a3d] bg-[#0a1019] px-3 py-2"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="truncate text-xs font-medium text-slate-100">
                              {item.label}
                            </span>
                          </div>
                          <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400">
                            {item.sublabel}
                            {item.factoryName ? ` | ${item.factoryName}` : ''}
                            {item.posM
                              ? ` | (${Math.round(item.posM.x)}, ${Math.round(item.posM.y)} m)`
                              : ''}
                          </div>
                        </div>

                        <div className="flex shrink-0 items-center gap-1.5">
                          {item.posM && (
                            <button
                              type="button"
                              onClick={() =>
                                handleShowOnMap(
                                  { x: item.posM!.x, y: item.posM!.y },
                                  item.label,
                                  item.factoryId,
                                )
                              }
                              className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[10px] text-sky-300 transition hover:bg-sky-500/20"
                            >
                              <Crosshair className="h-3 w-3" />
                              Show on Map
                            </button>
                          )}
                          {item.factoryId && !item.posM && (
                            <button
                              type="button"
                              onClick={() => {
                                setSelectedFactoryId(item.factoryId);
                              }}
                              className="inline-flex items-center gap-1 rounded border border-[#2a3b55] bg-[#141f30] px-2 py-1 font-mono text-[10px] text-slate-200"
                            >
                              <Factory className="h-3 w-3" />
                              Inspect
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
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
