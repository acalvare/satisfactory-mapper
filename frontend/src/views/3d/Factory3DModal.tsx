import {
  Component,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ErrorInfo,
  type ReactNode,
} from 'react';
import {
  AlertTriangle,
  ArrowUpDown,
  Box,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Compass,
  Crosshair,
  Droplets,
  Eye,
  EyeOff,
  Focus,
  Gauge,
  GitBranch,
  Layers,
  Palette,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  Tag,
  Wrench,
  X,
  Zap,
} from 'lucide-react';
import {
  api,
  type FactoryDetail,
  type FactoryLayout3D,
  type MachineDetail,
} from '../../api/client';
import { useAppStore } from '../../store';
import {
  HealthBadge,
  InferredBadge,
  formatMw,
  formatNumber,
} from '../../components/telemetry';
import { FactoryFlow2D } from './FactoryFlow2D';
import {
  FactoryScene3D,
  getSpecialSortRuleKind,
  isSmartSplitterBuilding,
  type BoundaryCap3D,
  type BuildingInstance3DWithOverlays,
  type SplitterSortRule3D,
} from './FactoryScene3D';
import {
  computeOverlayBounds,
  extractFixOverlays,
  getHopEfficiencyHex,
  humanizeOverlayText,
  toTuple3,
  type DiagnosticFixOverlay3D,
  type DiagnosticFixStep3D,
  type DiagnosticMachineHop3D,
  type OverlayCameraTarget,
} from './FixOverlay3D';
import {
  classifyBuildingArchetype,
  getArchetypeLabel,
} from './buildingGeometries';
import {
  CATEGORY_3D_COLORS,
  HEALTH_3D_COLORS,
  computeItemPathSets,
  detectWebGLSupport,
  estimateSplineLength,
  getFloorRangeElevationBounds,
  isBuildingInFloorRange,
  isLiftInFloorRange,
  isSplineInFloorRange,
  type BuildingInstance3D,
  type FloorLevel3D,
  type ItemColorLegend,
  type LiftFlow3D,
  type SplineFlow3D,
} from './geometry3d';

interface SceneErrorBoundaryProps {
  children: ReactNode;
  onError: (msg: string) => void;
}

interface SceneErrorBoundaryState {
  hasError: boolean;
}

class SceneErrorBoundary extends Component<
  SceneErrorBoundaryProps,
  SceneErrorBoundaryState
> {
  state: SceneErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): SceneErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: Error, _info: ErrorInfo): void {
    this.props.onError(error.message || 'WebGL renderer encountered an unexpected error.');
  }

  render() {
    if (this.state.hasError) {
      return null;
    }
    return this.props.children;
  }
}

function DualThumbFloorSlider({
  floors,
  range,
  onChange,
}: {
  floors: FloorLevel3D[];
  range: [number, number] | null;
  onChange: (next: [number, number] | null) => void;
}) {
  const sorted = useMemo(
    () => [...floors].sort((a, b) => a.level_index - b.level_index),
    [floors],
  );

  if (sorted.length === 0) return null;

  const minLevel = sorted[0].level_index;
  const maxLevel = sorted[sorted.length - 1].level_index;
  const currentMin = range ? Math.max(minLevel, Math.min(range[0], maxLevel)) : minLevel;
  const currentMax = range ? Math.max(currentMin, Math.min(range[1], maxLevel)) : maxLevel;
  const isFiltered = currentMin > minLevel || currentMax < maxLevel;

  const span = Math.max(1, maxLevel - minLevel);
  const leftPct = ((currentMin - minLevel) / span) * 100;
  const rightPct = ((currentMax - minLevel) / span) * 100;

  const minFloorObj = sorted.find((f) => f.level_index === currentMin) ?? sorted[0];
  const maxFloorObj =
    sorted.find((f) => f.level_index === currentMax) ?? sorted[sorted.length - 1];

  return (
    <div className="cad-panel w-64 rounded-lg p-3 shadow-xl">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-wider text-slate-300">
          <Layers className="h-3.5 w-3.5 text-sky-400" />
          <span>Floor / Z-Slice</span>
        </div>
        {isFiltered && (
          <button
            type="button"
            onClick={() => onChange(null)}
            className="font-mono text-[11px] text-amber-300 hover:text-amber-200"
          >
            All Floors
          </button>
        )}
      </div>

      <div className="mt-1.5 flex items-center justify-between font-mono text-xs text-slate-200">
        <span className="truncate">{minFloorObj.label}</span>
        {currentMin !== currentMax && (
          <span className="px-1 text-slate-500">to</span>
        )}
        {currentMin !== currentMax && (
          <span className="truncate text-right">{maxFloorObj.label}</span>
        )}
      </div>

      {sorted.length > 1 && (
        <div className="relative mt-3 h-6 select-none">
          <div className="absolute top-1/2 h-1.5 w-full -translate-y-1/2 rounded-full bg-slate-800" />
          <div
            className="absolute top-1/2 h-1.5 -translate-y-1/2 rounded-full bg-sky-500"
            style={{
              left: `${leftPct}%`,
              width: `${Math.max(4, rightPct - leftPct)}%`,
            }}
          />
          <input
            type="range"
            min={minLevel}
            max={maxLevel}
            step={1}
            value={currentMin}
            aria-label="Minimum floor level"
            onChange={(e) => {
              const nextMin = Math.min(Number(e.target.value), currentMax);
              onChange(
                nextMin === minLevel && currentMax === maxLevel
                  ? null
                  : [nextMin, currentMax],
              );
            }}
            className="pointer-events-none absolute inset-0 h-full w-full appearance-none bg-transparent [&::-moz-range-thumb]:pointer-events-auto [&::-moz-range-thumb]:h-3.5 [&::-moz-range-thumb]:w-3.5 [&::-moz-range-thumb]:cursor-pointer [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-2 [&::-moz-range-thumb]:border-sky-200 [&::-moz-range-thumb]:bg-sky-500 [&::-webkit-slider-thumb]:pointer-events-auto [&::-webkit-slider-thumb]:h-3.5 [&::-webkit-slider-thumb]:w-3.5 [&::-webkit-slider-thumb]:cursor-pointer [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:border-2 [&::-webkit-slider-thumb]:border-sky-200 [&::-webkit-slider-thumb]:bg-sky-500"
            style={{ zIndex: currentMin === currentMax ? 4 : 3 }}
          />
          <input
            type="range"
            min={minLevel}
            max={maxLevel}
            step={1}
            value={currentMax}
            aria-label="Maximum floor level"
            onChange={(e) => {
              const nextMax = Math.max(Number(e.target.value), currentMin);
              onChange(
                currentMin === minLevel && nextMax === maxLevel
                  ? null
                  : [currentMin, nextMax],
              );
            }}
            className="pointer-events-none absolute inset-0 h-full w-full appearance-none bg-transparent [&::-moz-range-thumb]:pointer-events-auto [&::-moz-range-thumb]:h-3.5 [&::-moz-range-thumb]:w-3.5 [&::-moz-range-thumb]:cursor-pointer [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-2 [&::-moz-range-thumb]:border-amber-200 [&::-moz-range-thumb]:bg-amber-500 [&::-webkit-slider-thumb]:pointer-events-auto [&::-webkit-slider-thumb]:h-3.5 [&::-webkit-slider-thumb]:w-3.5 [&::-webkit-slider-thumb]:cursor-pointer [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:border-2 [&::-webkit-slider-thumb]:border-amber-200 [&::-webkit-slider-thumb]:bg-amber-500"
            style={{ zIndex: 3 }}
          />
        </div>
      )}

      <div className="mt-2 flex flex-wrap gap-1">
        {sorted.map((fl) => {
          const inRange = fl.level_index >= currentMin && fl.level_index <= currentMax;
          const isSolo = currentMin === fl.level_index && currentMax === fl.level_index;
          return (
            <button
              key={fl.level_index}
              type="button"
              onClick={() =>
                onChange(isSolo ? null : [fl.level_index, fl.level_index])
              }
              className={`rounded border px-1.5 py-0.5 font-mono text-[11px] transition ${
                isSolo
                  ? 'border-amber-400/70 bg-amber-500/20 text-amber-200'
                  : inRange
                    ? 'border-sky-500/40 bg-sky-500/10 text-sky-200 hover:border-sky-400'
                    : 'border-[#1e2a3d] bg-[#0b1019] text-slate-500 hover:text-slate-300'
              }`}
              title={`Solo ${fl.label} (${fl.machine_count} machines)`}
            >
              F{fl.level_index + 1} ({fl.machine_count})
            </button>
          );
        })}
      </div>
    </div>
  );
}

function humanizeInspectorFlag(flag: string): string {
  const key = flag.trim().toLowerCase();
  const known: Record<string, string> = {
    is_smart_splitter: 'Smart Splitter',
    is_programmable_splitter: 'Programmable Splitter',
    unpowered_inferred: 'Estimated unpowered',
    power_inferred: 'Estimated power',
    formula_inferred: 'Estimated power',
    power_formula_inferred: 'Estimated power',
    recipe_inferred: 'Estimated recipe',
    item_traced: 'Traced from neighbors',
    traced: 'Traced from neighbors',
    headlift_inferred: 'Estimated headlift',
    balance_inferred: 'Estimated balance',
  };
  if (known[key]) return known[key];
  const cleaned = key
    .replace(/^is_/, '')
    .replace(/_/g, ' ')
    .trim();
  if (!cleaned) return flag;
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

function InspectorSidePanel({
  building,
  machineDetail,
  spline,
  lift,
  boundaryCap,
  layout,
  highlightedItemClass,
  onHighlightItem,
  onClose,
}: {
  building: BuildingInstance3D | null;
  machineDetail: MachineDetail | null;
  spline: SplineFlow3D | null;
  lift: LiftFlow3D | null;
  boundaryCap: BoundaryCap3D | null;
  layout: FactoryLayout3D;
  highlightedItemClass: string | null;
  onHighlightItem: (itemClass: string | null) => void;
  onClose: () => void;
}) {
  if (!building && !spline && !lift && !boundaryCap) return null;

  const extBuilding = building as BuildingInstance3DWithOverlays | null;
  const isSmartSplitter = Boolean(
    extBuilding &&
      (isSmartSplitterBuilding(extBuilding) ||
        (extBuilding.sort_rules?.length ?? 0) > 0),
  );
  const isProgrammableSplitter = Boolean(
    extBuilding &&
      ((extBuilding.building_class || '').toLowerCase().includes('programmable') ||
        (extBuilding.building_name || '').toLowerCase().includes('programmable')),
  );

  const rulesByDirection: Record<'Left' | 'Center' | 'Right', SplitterSortRule3D[]> = {
    Left: [],
    Center: [],
    Right: [],
  };
  if (extBuilding?.sort_rules) {
    for (const rule of extBuilding.sort_rules) {
      if (
        rule.direction === 'Left' ||
        rule.direction === 'Center' ||
        rule.direction === 'Right'
      ) {
        rulesByDirection[rule.direction].push(rule);
      }
    }
  }

  const capItems = boundaryCap?.items ?? [];
  const capIsMixed = Boolean(boundaryCap && (boundaryCap.is_mixed || capItems.length >= 2));
  const capBayLabel =
    boundaryCap &&
    typeof boundaryCap.station_bay_label === 'string' &&
    boundaryCap.station_bay_label.trim().length > 0
      ? boundaryCap.station_bay_label.trim()
      : null;

  const buildingArchetype = building
    ? classifyBuildingArchetype(
        building.building_class,
        building.category,
        building.building_name,
      )
    : null;
  const archetypeLabel = buildingArchetype ? getArchetypeLabel(buildingArchetype) : null;

  return (
    <aside className="cad-panel flex h-full w-80 shrink-0 flex-col border-l border-[#1e2a3d] bg-[#0b1019]/95">
      <div className="flex items-center justify-between border-b border-[#1e2a3d] px-4 py-3">
        <div className="min-w-0">
          <div className="font-mono text-[11px] uppercase tracking-wider text-sky-400">
            {building
              ? `${building.category.replace(/_/g, ' ')} / ${archetypeLabel}`
              : spline
                ? spline.kind === 'pipe'
                  ? 'Pipeline Segment'
                  : 'Conveyor Belt'
                : lift
                  ? 'Conveyor Lift'
                  : boundaryCap
                    ? `${boundaryCap.flow_role === 'source' ? 'Boundary Source' : 'Boundary Sink'} / ${
                        boundaryCap.kind === 'pipe' ? 'Pipeline' : 'Conveyor Belt'
                      }`
                    : ''}
          </div>
          <h3 className="truncate text-sm font-semibold text-slate-100">
            {building
              ? building.building_name
              : spline
                ? `${spline.kind === 'pipe' ? 'Pipeline' : 'Conveyor Belt'} Mk.${spline.tier}`
                : lift
                  ? `Conveyor Lift Mk.${lift.tier}`
                  : boundaryCap?.label ?? ''}
          </h3>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:border-slate-600 hover:text-slate-100"
          aria-label="Close entity inspector"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        {building && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <HealthBadge status={building.health_status} />
              {isSmartSplitter && (
                <span className="rounded border border-fuchsia-400/55 bg-fuchsia-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-fuchsia-200">
                  {isProgrammableSplitter ? 'Programmable Splitter' : 'Smart Splitter'}
                </span>
              )}
              {building.health_status === 'unpowered' && (
                <InferredBadge
                  label="Estimated unpowered"
                  title="Estimated from the power grid circuit balance."
                />
              )}
              {(building.inferred_flags ?? [])
                .filter((flag) => {
                  const k = flag.trim().toLowerCase();
                  if (
                    isSmartSplitter &&
                    (k === 'is_smart_splitter' || k === 'is_programmable_splitter')
                  ) {
                    return false;
                  }
                  if (
                    building.health_status === 'unpowered' &&
                    k === 'unpowered_inferred'
                  ) {
                    return false;
                  }
                  return true;
                })
                .map((flag) => (
                  <InferredBadge
                    key={flag}
                    label={humanizeInspectorFlag(flag)}
                  />
                ))}
            </div>

            {isSmartSplitter && (
              <div className="cad-surface space-y-2.5 rounded border border-amber-500/35 bg-[#0c1422] p-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="font-mono text-[11px] font-semibold uppercase tracking-wider text-amber-300">
                    Smart Splitter Output Rules
                  </div>
                  <span className="rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-200">
                    {isProgrammableSplitter ? 'Multi-Rule' : '3 Outputs'}
                  </span>
                </div>
                <div className="space-y-1.5">
                  {(['Left', 'Center', 'Right'] as const).map((dir) => {
                    const dirRules = rulesByDirection[dir];
                    return (
                      <div
                        key={dir}
                        className="flex items-start gap-2 rounded border border-[#1e2a3d] bg-[#080d16]/85 px-2.5 py-2"
                      >
                        <span className="mt-0.5 w-14 shrink-0 font-mono text-[11px] font-bold uppercase text-slate-400">
                          {dir}
                        </span>
                        <div className="flex min-w-0 flex-1 flex-wrap gap-1.5">
                          {dirRules.length === 0 ? (
                            <span className="rounded border border-slate-700/80 bg-slate-800/70 px-1.5 py-0.5 font-mono text-[11px] text-slate-400">
                              None
                            </span>
                          ) : (
                            dirRules.map((rule, rIdx) => {
                              const special = getSpecialSortRuleKind(rule);
                              if (special === 'overflow') {
                                return (
                                  <span
                                    key={`${rule.item_class}-${rIdx}`}
                                    className="rounded border border-amber-400/60 bg-amber-500/20 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-amber-200"
                                  >
                                    {rule.item_name || 'Overflow'}
                                  </span>
                                );
                              }
                              if (special === 'any_undefined') {
                                return (
                                  <span
                                    key={`${rule.item_class}-${rIdx}`}
                                    className="rounded border border-fuchsia-400/60 bg-fuchsia-500/20 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-fuchsia-200"
                                  >
                                    {rule.item_name || 'Any Undefined'}
                                  </span>
                                );
                              }
                              if (special === 'any') {
                                return (
                                  <span
                                    key={`${rule.item_class}-${rIdx}`}
                                    className="rounded border border-sky-400/60 bg-sky-500/20 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-sky-200"
                                  >
                                    {rule.item_name || 'Any'}
                                  </span>
                                );
                              }
                              if (special === 'none') {
                                return (
                                  <span
                                    key={`${rule.item_class}-${rIdx}`}
                                    className="rounded border border-slate-700/80 bg-slate-800/70 px-1.5 py-0.5 font-mono text-[11px] text-slate-400"
                                  >
                                    {rule.item_name || 'None'}
                                  </span>
                                );
                              }
                              const isHighlighted =
                                highlightedItemClass === rule.item_class;
                              return (
                                <button
                                  key={`${rule.item_class}-${rIdx}`}
                                  type="button"
                                  onClick={() =>
                                    onHighlightItem(
                                      isHighlighted ? null : rule.item_class,
                                    )
                                  }
                                  title="Click to highlight this item path in 3D"
                                  className={`inline-flex max-w-full items-center gap-1.5 rounded border px-1.5 py-0.5 font-mono text-[11px] transition ${
                                    isHighlighted
                                      ? 'border-amber-400 bg-amber-500/20 text-amber-100'
                                      : 'border-slate-700 bg-slate-900/90 text-slate-100 hover:border-sky-400/70'
                                  }`}
                                >
                                  <span
                                    className="h-2.5 w-2.5 shrink-0 rounded-full"
                                    style={{
                                      backgroundColor: rule.color || '#94a3b8',
                                    }}
                                  />
                                  <span className="truncate">
                                    {rule.item_name}
                                  </span>
                                </button>
                              );
                            })
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="cad-surface space-y-1.5 rounded p-3">
              <div className="font-mono text-[11px] uppercase text-slate-400">Active Recipe</div>
              <div className="text-sm font-medium text-slate-100">
                {machineDetail?.recipe_name ?? building.recipe_name ?? 'No recipe configured'}
              </div>
              {machineDetail?.is_paused && (
                <div className="font-mono text-[11px] text-amber-300">
                  Production paused (Standby)
                </div>
              )}
            </div>

            <div className="grid grid-cols-2 gap-2 font-mono">
              <div className="cad-surface rounded p-2.5">
                <div className="text-[11px] uppercase text-slate-400">5-Min Efficiency</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-emerald-300">
                  {formatNumber(machineDetail?.efficiency_5m ?? building.efficiency_5m, 1)}%
                </div>
              </div>
              <div className="cad-surface rounded p-2.5">
                <div className="text-[11px] uppercase text-slate-400">Clock Speed</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-amber-300">
                  {formatNumber(machineDetail?.clock_pct ?? building.clock_pct, 1)}%
                </div>
              </div>
              <div className="cad-surface rounded p-2.5">
                <div className="text-[11px] uppercase text-slate-400">Somersloop Boost</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-purple-300">
                  {machineDetail?.somersloop_count ?? building.somersloop_count}x (
                  {formatNumber(machineDetail?.production_boost_pct ?? 100, 0)}%)
                </div>
              </div>
              <div className="cad-surface rounded p-2.5">
                <div className="flex items-center justify-between text-[11px] uppercase text-slate-400">
                  <span>Power</span>
                  {machineDetail?.power_source === 'formula_inferred' && (
                    <InferredBadge
                      label="est."
                      title="Estimated from machine recipe and clock speed."
                    />
                  )}
                </div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-sky-300">
                  {formatMw(machineDetail?.power_mw ?? building.power_mw)}
                </div>
              </div>
            </div>

            {/* Inventories */}
            <div className="space-y-3">
              <div>
                <div className="mb-1.5 flex items-center justify-between font-mono text-[11px] uppercase text-slate-400">
                  <span>Input Inventory</span>
                  <span>{machineDetail?.input_inventory?.length ?? 0} slot(s)</span>
                </div>
                {machineDetail && (machineDetail.input_inventory ?? []).length > 0 ? (
                  <div className="space-y-1.5">
                    {(machineDetail.input_inventory ?? []).map((inv, idx) => {
                      const isHighlighted = highlightedItemClass === inv.item_class;
                      return (
                        <button
                          key={`${inv.item_class}-${idx}`}
                          type="button"
                          onClick={() =>
                            onHighlightItem(isHighlighted ? null : inv.item_class)
                          }
                          className={`cad-surface w-full rounded p-2 text-left transition ${
                            isHighlighted
                              ? 'border-amber-400/70 bg-amber-500/10'
                              : 'hover:border-slate-600'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate font-medium text-slate-200">
                              {inv.display_name}
                            </span>
                            <span className="cad-num shrink-0 text-[11px] text-sky-300">
                              {formatNumber(inv.quantity, inv.unit === 'm3' ? 1 : 0)}{' '}
                              {inv.unit}
                            </span>
                          </div>
                          {inv.fill_pct !== null && inv.fill_pct !== undefined && (
                            <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                              <div
                                className="h-full rounded-full bg-sky-400"
                                style={{
                                  width: `${Math.max(0, Math.min(100, inv.fill_pct))}%`,
                                }}
                              />
                            </div>
                          )}
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <div className="rounded border border-dashed border-[#1e2a3d] px-2.5 py-2 font-mono text-[11px] text-slate-500">
                    {machineDetail ? 'Empty input buffer' : 'Inventory data unavailable'}
                  </div>
                )}
              </div>

              <div>
                <div className="mb-1.5 flex items-center justify-between font-mono text-[11px] uppercase text-slate-400">
                  <span>Output Inventory</span>
                  <span>{machineDetail?.output_inventory?.length ?? 0} slot(s)</span>
                </div>
                {machineDetail && (machineDetail.output_inventory ?? []).length > 0 ? (
                  <div className="space-y-1.5">
                    {(machineDetail.output_inventory ?? []).map((inv, idx) => {
                      const isHighlighted = highlightedItemClass === inv.item_class;
                      return (
                        <button
                          key={`${inv.item_class}-${idx}`}
                          type="button"
                          onClick={() =>
                            onHighlightItem(isHighlighted ? null : inv.item_class)
                          }
                          className={`cad-surface w-full rounded p-2 text-left transition ${
                            isHighlighted
                              ? 'border-amber-400/70 bg-amber-500/10'
                              : 'hover:border-slate-600'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate font-medium text-slate-200">
                              {inv.display_name}
                            </span>
                            <span className="cad-num shrink-0 text-[11px] text-emerald-300">
                              {formatNumber(inv.quantity, inv.unit === 'm3' ? 1 : 0)}{' '}
                              {inv.unit}
                            </span>
                          </div>
                          {inv.fill_pct !== null && inv.fill_pct !== undefined && (
                            <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                              <div
                                className="h-full rounded-full bg-emerald-400"
                                style={{
                                  width: `${Math.max(0, Math.min(100, inv.fill_pct))}%`,
                                }}
                              />
                            </div>
                          )}
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <div className="rounded border border-dashed border-[#1e2a3d] px-2.5 py-2 font-mono text-[11px] text-slate-500">
                    {machineDetail ? 'Empty output buffer' : 'Inventory data unavailable'}
                  </div>
                )}
              </div>
            </div>

            <div className="cad-surface space-y-1 rounded p-2.5 font-mono text-[11px] text-slate-400">
              {archetypeLabel && (
                <div className="flex justify-between gap-2">
                  <span>Machine Type</span>
                  <span className="truncate text-right text-sky-300">{archetypeLabel}</span>
                </div>
              )}
              <div className="flex justify-between">
                <span>Floor</span>
                <span className="text-slate-200">Floor {building.floor_index + 1}</span>
              </div>
              <div className="flex justify-between">
                <span>Dimensions</span>
                <span className="cad-num text-slate-200">
                  {formatNumber(building.size_m[0], 1)} x {formatNumber(building.size_m[2], 1)} x{' '}
                  {formatNumber(building.size_m[1], 1)}m
                </span>
              </div>
              <div className="flex justify-between" title={building.actor_id}>
                <span>Map Position</span>
                <span className="cad-num text-slate-200">
                  {Math.round(layout.origin_m.x + building.pos_m[0])},{' '}
                  {Math.round(layout.origin_m.y + building.pos_m[2])}m (Z{' '}
                  {Math.round(layout.origin_m.z + building.pos_m[1])}m)
                </span>
              </div>
            </div>
          </>
        )}

        {spline && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 font-mono text-[11px] text-sky-200">
                Mk.{spline.tier} {spline.kind === 'pipe' ? 'Pipeline' : 'Belt'}
              </span>
              {spline.inferred && (
                <InferredBadge
                  label="Traced from neighbors"
                  title="Estimated by tracing connected machines and belts."
                />
              )}
            </div>

            <div className="cad-surface space-y-2 rounded p-3">
              <div className="font-mono text-[11px] uppercase text-slate-400">
                Carried Material
              </div>
              <div className="flex items-center gap-2">
                <span
                  className="h-3 w-3 shrink-0 rounded-full"
                  style={{ backgroundColor: spline.traced_color || '#64748b' }}
                />
                <span className="text-sm font-semibold text-slate-100">
                  {spline.traced_item_name ?? 'Empty or unknown'}
                </span>
              </div>
              {spline.traced_item_class && (
                <button
                  type="button"
                  onClick={() =>
                    onHighlightItem(
                      highlightedItemClass === spline.traced_item_class
                        ? null
                        : spline.traced_item_class ?? null,
                    )
                  }
                  className="mt-1 inline-flex items-center gap-1.5 rounded border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 font-mono text-[11px] text-amber-200 hover:bg-amber-500/20"
                >
                  <Sparkles className="h-3 w-3" />
                  {highlightedItemClass === spline.traced_item_class
                    ? 'Clear Path Highlight'
                    : 'Highlight Full Item Path'}
                </button>
              )}
            </div>

            <div className="grid grid-cols-2 gap-2 font-mono">
              <div className="cad-surface rounded p-2.5">
                <div className="text-[11px] uppercase text-slate-400">Max Capacity</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-emerald-300">
                  {formatNumber(spline.max_rate, 0)}{' '}
                  {spline.kind === 'pipe' ? 'm3/min' : 'items/min'}
                </div>
              </div>
              <div className="cad-surface rounded p-2.5" title={spline.actor_id}>
                <div className="text-[11px] uppercase text-slate-400">Segment Length</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-slate-200">
                  {formatNumber(estimateSplineLength(spline.control_points), 1)}m
                </div>
              </div>
            </div>
          </>
        )}

        {lift && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 font-mono text-[11px] text-sky-200">
                Mk.{lift.tier} Vertical Lift
              </span>
              {lift.inferred && (
                <InferredBadge
                  label="Traced from neighbors"
                  title="Estimated by tracing connected machines and belts."
                />
              )}
            </div>

            <div className="cad-surface space-y-2 rounded p-3">
              <div className="font-mono text-[11px] uppercase text-slate-400">
                Carried Material
              </div>
              <div className="flex items-center gap-2">
                <span
                  className="h-3 w-3 shrink-0 rounded-full"
                  style={{ backgroundColor: lift.traced_color || '#64748b' }}
                />
                <span className="text-sm font-semibold text-slate-100">
                  {lift.traced_item_name ?? 'Empty or unknown'}
                </span>
              </div>
              {lift.traced_item_class && (
                <button
                  type="button"
                  onClick={() =>
                    onHighlightItem(
                      highlightedItemClass === lift.traced_item_class
                        ? null
                        : lift.traced_item_class ?? null,
                    )
                  }
                  className="mt-1 inline-flex items-center gap-1.5 rounded border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 font-mono text-[11px] text-amber-200 hover:bg-amber-500/20"
                >
                  <Sparkles className="h-3 w-3" />
                  {highlightedItemClass === lift.traced_item_class
                    ? 'Clear Path Highlight'
                    : 'Highlight Full Item Path'}
                </button>
              )}
            </div>

            <div className="grid grid-cols-2 gap-2 font-mono">
              <div className="cad-surface rounded p-2.5">
                <div className="text-[11px] uppercase text-slate-400">Max Rate</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-emerald-300">
                  {formatNumber(lift.max_rate, 0)} items/min
                </div>
              </div>
              <div className="cad-surface rounded p-2.5" title={lift.actor_id}>
                <div className="text-[11px] uppercase text-slate-400">Vertical Span</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-slate-200">
                  <ArrowUpDown className="mr-1 inline h-3 w-3 text-sky-400" />
                  {formatNumber(Math.abs(lift.top_m[1] - lift.bottom_m[1]), 1)}m
                </div>
              </div>
            </div>
          </>
        )}

        {boundaryCap && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
                  boundaryCap.flow_role === 'source'
                    ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                    : 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                }`}
              >
                {boundaryCap.flow_role === 'source' ? 'Incoming Source' : 'Outgoing Sink'}
              </span>
              {capIsMixed && (
                <span className="rounded border border-fuchsia-400/65 bg-fuchsia-500/20 px-2 py-0.5 font-mono text-[11px] font-semibold text-fuchsia-200">
                  Mixed / Sushi
                </span>
              )}
              {capBayLabel && (
                <span
                  className={`rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
                    capBayLabel.toUpperCase().includes('UNLOAD')
                      ? 'border-sky-400/55 bg-sky-500/20 text-sky-200'
                      : 'border-emerald-400/55 bg-emerald-500/20 text-emerald-200'
                  }`}
                >
                  {capBayLabel}
                </span>
              )}
            </div>

            <div className="cad-surface space-y-2 rounded p-3">
              <div className="flex items-center justify-between font-mono text-[11px] uppercase text-slate-400">
                <span>{capIsMixed ? 'Sushi Items Carried' : 'Material Carried'}</span>
                {capItems.length > 0 && <span>{capItems.length} item(s)</span>}
              </div>
              {capItems.length > 0 ? (
                <div className="space-y-1.5">
                  {capItems.map((item, idx) => {
                    const isHighlighted = highlightedItemClass === item.item_class;
                    return (
                      <button
                        key={`${item.item_class}-${idx}`}
                        type="button"
                        onClick={() =>
                          onHighlightItem(isHighlighted ? null : item.item_class)
                        }
                        className={`flex w-full items-center justify-between gap-2 rounded border px-2.5 py-2 text-left transition ${
                          isHighlighted
                            ? 'border-amber-400/80 bg-amber-500/15 text-amber-100'
                            : 'border-[#1e2a3d] bg-[#080d16]/85 text-slate-100 hover:border-sky-400/60'
                        }`}
                      >
                        <div className="flex min-w-0 items-center gap-2">
                          <span
                            className="h-2.5 w-2.5 shrink-0 rounded-full"
                            style={{ backgroundColor: item.color || '#94a3b8' }}
                          />
                          <span className="truncate font-medium">
                            {item.item_name}
                          </span>
                        </div>
                        <Sparkles className="h-3 w-3 shrink-0 text-amber-300/80" />
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div className="flex items-center gap-2">
                  <span
                    className="h-3 w-3 shrink-0 rounded-full"
                    style={{ backgroundColor: boundaryCap.item_color || '#64748b' }}
                  />
                  <span className="text-sm font-semibold text-slate-100">
                    {boundaryCap.item_name ?? 'Empty or unknown'}
                  </span>
                </div>
              )}
            </div>

            {boundaryCap.detail && (
              <div className="cad-surface space-y-1 rounded p-3">
                <div className="font-mono text-[11px] uppercase text-slate-400">
                  Connection Details
                </div>
                <div className="text-xs text-slate-200">
                  {humanizeOverlayText(boundaryCap.detail)}
                </div>
              </div>
            )}

            <div className="cad-surface space-y-1 rounded p-2.5 font-mono text-[11px] text-slate-400">
              <div className="flex justify-between" title={boundaryCap.cap_id}>
                <span>Map Position</span>
                <span className="cad-num text-slate-200">
                  {Math.round(layout.origin_m.x + boundaryCap.pos_m[0])},{' '}
                  {Math.round(layout.origin_m.y + boundaryCap.pos_m[2])}m (Z{' '}
                  {Math.round(layout.origin_m.z + boundaryCap.pos_m[1])}m)
                </span>
              </div>
            </div>
          </>
        )}
      </div>
    </aside>
  );
}

function getOverlayKindMeta(kind: string): {
  label: string;
  badgeClass: string;
  icon: 'droplets' | 'zap' | 'gauge';
} {
  switch (kind) {
    case 'fluid_sloshing':
      return {
        label: 'Fluid Sloshing',
        badgeClass: 'border-cyan-400/50 bg-cyan-500/15 text-cyan-200',
        icon: 'droplets',
      };
    case 'mk1_pipe_bottleneck':
      return {
        label: 'Mk.1 Pipe Bottleneck',
        badgeClass: 'border-rose-400/50 bg-rose-500/15 text-rose-200',
        icon: 'gauge',
      };
    case 'headlift_deficit':
      return {
        label: 'Headlift Deficit',
        badgeClass: 'border-orange-400/50 bg-orange-500/15 text-orange-200',
        icon: 'gauge',
      };
    case 'isolated_generators':
      return {
        label: 'Unwired Generators',
        badgeClass: 'border-fuchsia-400/50 bg-fuchsia-500/15 text-fuchsia-200',
        icon: 'zap',
      };
    default:
      return {
        label: kind.replace(/_/g, ' '),
        badgeClass: 'border-amber-400/50 bg-amber-500/15 text-amber-200',
        icon: 'gauge',
      };
  }
}

function OverlayKindIcon({
  kind,
  className = 'h-3.5 w-3.5',
}: {
  kind: string;
  className?: string;
}) {
  const meta = getOverlayKindMeta(kind);
  if (meta.icon === 'droplets') return <Droplets className={className} />;
  if (meta.icon === 'zap') return <Zap className={className} />;
  return <Gauge className={className} />;
}

function stripFactoryPrefix(title: string, factoryName?: string | null): string {
  const clean = humanizeOverlayText(title);
  if (!factoryName) return clean;
  const trimmedName = factoryName.trim();
  if (!trimmedName) return clean;
  const lower = clean.toLowerCase();
  const prefixColon = `${trimmedName.toLowerCase()}:`;
  if (lower.startsWith(prefixColon)) {
    return clean.slice(prefixColon.length).trim() || clean;
  }
  const prefixDash = `${trimmedName.toLowerCase()} -`;
  if (lower.startsWith(prefixDash)) {
    return clean.slice(prefixDash.length).trim() || clean;
  }
  return clean;
}

function FixChecklistHUD({
  overlay,
  overlayIndex,
  overlayCount,
  collapsed,
  activeStepNumber,
  onToggleCollapse,
  onSelectStep,
  onSelectHop,
  onFrameWholeFix,
  onPrevOverlay,
  onNextOverlay,
  onExitFocus,
}: {
  overlay: DiagnosticFixOverlay3D;
  overlayIndex: number;
  overlayCount: number;
  collapsed: boolean;
  activeStepNumber: number | null;
  onToggleCollapse: () => void;
  onSelectStep: (step: DiagnosticFixStep3D) => void;
  onSelectHop: (hop: DiagnosticMachineHop3D) => void;
  onFrameWholeFix: () => void;
  onPrevOverlay: () => void;
  onNextOverlay: () => void;
  onExitFocus: () => void;
}) {
  const [showAllHops, setShowAllHops] = useState(false);
  const kindMeta = getOverlayKindMeta(overlay.kind);
  const sortedHops = useMemo(
    () => [...(overlay.machine_hops ?? [])].sort((a, b) => a.hop_index - b.hop_index),
    [overlay.machine_hops],
  );
  useEffect(() => {
    setShowAllHops(false);
  }, [overlay.overlay_id]);
  const severityTone =
    overlay.severity === 'critical'
      ? 'border-rose-500/55 bg-rose-500/20 text-rose-200'
      : overlay.severity === 'warning'
        ? 'border-amber-500/55 bg-amber-500/20 text-amber-200'
        : 'border-sky-500/50 bg-sky-500/15 text-sky-200';

  const fb = overlay.fuel_budget;
  const stepCount = overlay.steps?.length ?? 0;
  const cleanTitle = humanizeOverlayText(overlay.title);
  const cleanSummary = humanizeOverlayText(overlay.summary);

  const isTrimmedStrip = sortedHops.length > 10 && !showAllHops;
  const headHops = isTrimmedStrip ? sortedHops.slice(0, 2) : sortedHops;
  const middleHops = isTrimmedStrip ? sortedHops.slice(2, sortedHops.length - 6) : [];
  const tailHops = isTrimmedStrip ? sortedHops.slice(-6) : [];

  const renderHopTile = (hop: DiagnosticMachineHop3D) => {
    const hex = getHopEfficiencyHex(hop.efficiency_pct);
    return (
      <button
        key={`${hop.actor_id}-${hop.hop_index}`}
        type="button"
        onClick={() => onSelectHop(hop)}
        title={`Hop #${hop.hop_index}: ${Math.round(hop.efficiency_pct)}% eff, ${formatNumber(hop.fluid_buffer_m3, 1)} m3 buffer (click to center camera)`}
        className="flex h-5 min-w-[24px] items-center justify-center rounded border border-black/40 px-1 font-mono text-[10px] font-bold text-slate-950 transition hover:scale-105 hover:ring-1 hover:ring-white"
        style={{ backgroundColor: hex }}
      >
        #{hop.hop_index}
      </button>
    );
  };

  if (collapsed) {
    return (
      <div className="cad-panel pointer-events-auto absolute bottom-4 left-4 z-[46] flex items-center gap-1 rounded-full border border-amber-500/50 bg-[#080d16]/95 px-3 py-1.5 shadow-2xl backdrop-blur-md transition-all">
        <button
          type="button"
          onClick={onToggleCollapse}
          className="flex items-center gap-1.5 font-mono text-xs font-semibold text-amber-200 transition hover:text-amber-100"
          title={`Expand ${cleanTitle}`}
        >
          <Wrench className="h-3.5 w-3.5 text-amber-400" />
          <span>{stepCount > 0 ? `Fix Steps (${stepCount})` : 'Fix Guide'}</span>
          <ChevronUp className="h-3.5 w-3.5 text-slate-400" />
        </button>
        <span className="mx-1 h-3.5 w-px bg-[#24344d]" />
        <button
          type="button"
          onClick={onExitFocus}
          className="rounded-full p-0.5 text-slate-400 transition hover:bg-rose-500/20 hover:text-rose-200"
          title="Exit Focus Mode"
          aria-label="Exit Focus Mode"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>
    );
  }

  return (
    <div className="cad-panel pointer-events-auto absolute bottom-4 left-4 z-[46] flex max-h-[calc(100vh-110px)] w-[336px] max-w-[min(336px,calc(100vw-2rem))] flex-col overflow-hidden rounded-lg border border-amber-500/45 bg-[#080d16]/95 shadow-2xl backdrop-blur-md transition-all">
      {/* Header */}
      <div className="flex items-start justify-between gap-2 border-b border-[#1e2a3d] bg-[#0c1422] px-3 py-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider">
            <span className={`rounded border px-1.5 py-0.5 font-bold ${severityTone}`}>
              {overlay.severity}
            </span>
            <span
              className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-semibold ${kindMeta.badgeClass}`}
            >
              <OverlayKindIcon kind={overlay.kind} className="h-3 w-3" />
              {kindMeta.label}
            </span>
            {overlayCount > 1 && (
              <span className="text-slate-400">
                {overlayIndex + 1}/{overlayCount}
              </span>
            )}
          </div>
          <h3 className="mt-1 truncate text-xs font-semibold leading-snug text-slate-100" title={cleanTitle}>
            {cleanTitle}
          </h3>
        </div>
        <button
          type="button"
          onClick={onToggleCollapse}
          className="shrink-0 rounded border border-[#24344d] bg-[#101827] p-1 text-slate-300 hover:border-slate-500 hover:text-white"
          title="Collapse to compact pill"
          aria-label="Collapse Fix Checklist"
        >
          <ChevronDown className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="flex-1 space-y-2 overflow-y-auto px-3 py-2 text-xs">
        {/* Compact Summary & fluid stats */}
        <div className="space-y-1.5">
          <p className="line-clamp-2 text-[11px] leading-snug text-slate-300" title={cleanSummary}>
            {cleanSummary}
          </p>
          {(overlay.pipe_network_id !== null &&
            overlay.pipe_network_id !== undefined) ||
          overlay.demand_m3_min ||
          overlay.min_cut_cap_m3_min ? (
            <div className="flex flex-wrap items-center gap-1 font-mono text-[10px]">
              {overlay.pipe_network_id !== null &&
                overlay.pipe_network_id !== undefined && (
                  <span className="rounded border border-[#23334b] bg-[#0e1624] px-1.5 py-0.5 text-slate-300">
                    PipeNet #{overlay.pipe_network_id}
                  </span>
                )}
              {overlay.fluid_item_name && (
                <span className="rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 text-cyan-200">
                  {overlay.fluid_item_name}
                </span>
              )}
              {overlay.demand_m3_min !== null &&
                overlay.demand_m3_min !== undefined && (
                  <span className="rounded border border-amber-500/35 bg-amber-500/10 px-1.5 py-0.5 text-amber-200">
                    Demand {formatNumber(overlay.demand_m3_min, 0)} m3/m
                  </span>
                )}
              {overlay.min_cut_cap_m3_min !== null &&
                overlay.min_cut_cap_m3_min !== undefined && (
                  <span className="rounded border border-rose-500/35 bg-rose-500/10 px-1.5 py-0.5 text-rose-200">
                    Max Flow {formatNumber(overlay.min_cut_cap_m3_min, 0)} m3/m
                  </span>
                )}
            </div>
          ) : null}
        </div>

        {/* Single-Row Compact Hop Heat Strip for Fluid Sloshing */}
        {sortedHops.length > 0 && (
          <div className="rounded border border-[#1e2a3d] bg-[#0b1220] px-2 py-1.5">
            <div className="mb-1 flex items-center justify-between font-mono text-[9.5px] uppercase tracking-wider text-slate-400">
              <span>
                Feed -&gt; Tail (#{sortedHops[0].hop_index}..#
                {sortedHops[sortedHops.length - 1].hop_index})
              </span>
              {sortedHops.length > 10 ? (
                <button
                  type="button"
                  onClick={() => setShowAllHops((v) => !v)}
                  className="text-sky-300 hover:text-sky-200"
                >
                  {showAllHops ? 'Compact' : 'Show all'}
                </button>
              ) : (
                <span>Click to focus</span>
              )}
            </div>
            <div className={`flex items-center gap-1 ${showAllHops ? 'flex-wrap' : 'flex-nowrap overflow-x-auto'}`}>
              {headHops.map(renderHopTile)}
              {isTrimmedStrip && middleHops.length > 0 && (
                <button
                  type="button"
                  onClick={() => setShowAllHops(true)}
                  title={`Click to show ${middleHops.length} middle hops (#${middleHops[0].hop_index}-#${middleHops[middleHops.length - 1].hop_index})`}
                  className="flex h-5 shrink-0 items-center justify-center rounded border border-[#24344d] bg-[#101827] px-1.5 font-mono text-[9.5px] text-slate-300 hover:border-sky-400/60 hover:text-sky-200"
                >
                  +{middleHops.length}
                </button>
              )}
              {tailHops.map(renderHopTile)}
            </div>
          </div>
        )}

        {/* Fuel-Budget Split Pills for Isolated Generators */}
        {fb && (
          <div className="rounded border border-[#1e2a3d] bg-[#0b1220] p-2">
            <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10.5px]">
              {fb.dismantle_count > 0 && (
                <span className="rounded border border-rose-400/70 bg-rose-500/20 px-1.5 py-0.5 font-bold text-rose-200">
                  Dismantle {fb.dismantle_count}
                </span>
              )}
              {fb.wire_count > 0 && (
                <span className="rounded border border-emerald-400/70 bg-emerald-500/20 px-1.5 py-0.5 font-bold text-emerald-200">
                  Wire {fb.wire_count}
                </span>
              )}
              <span className="rounded border border-sky-500/40 bg-sky-500/10 px-1.5 py-0.5 text-sky-200">
                Fuel supports {fb.max_supported_gens}/{fb.total_built_gens} gens
              </span>
            </div>
            <div className="mt-1 font-mono text-[10.5px] text-slate-300">
              Burning{' '}
              <span className="font-semibold text-amber-300">
                {formatNumber(fb.wasted_fuel_per_min, 1)}/m {fb.fuel_item_name}
              </span>{' '}
              on dead circuits ({formatMw(fb.wasted_capacity_mw)} offline)
            </div>
          </div>
        )}

        {/* Numbered Clickable Fix Steps */}
        {stepCount > 0 && (
          <div className="space-y-1">
            <div className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
              Fix Steps (click to focus)
            </div>
            {overlay.steps.map((step) => {
              const isActive = activeStepNumber === step.step_number;
              const cleanDetail = humanizeOverlayText(step.detail);
              return (
                <button
                  key={step.step_number}
                  type="button"
                  onClick={() => onSelectStep(step)}
                  title={cleanDetail}
                  className={`group flex w-full items-start gap-2 rounded-md border px-2 py-1.5 text-left transition ${
                    isActive
                      ? 'border-sky-400/80 bg-sky-500/15'
                      : 'border-[#1e2a3d] bg-[#0c1320] hover:border-amber-400/60 hover:bg-[#101a2c]'
                  }`}
                >
                  <span
                    className={`mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full font-mono text-[10px] font-bold ${
                      isActive
                        ? 'bg-sky-400 text-slate-950'
                        : 'bg-amber-500/20 text-amber-300 group-hover:bg-amber-400 group-hover:text-slate-950'
                    }`}
                  >
                    {step.step_number}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-1.5">
                      <span className="text-[11px] font-medium leading-snug text-slate-100">
                        {humanizeOverlayText(step.title)}
                      </span>
                      <Focus className="h-3 w-3 shrink-0 text-slate-500 group-hover:text-amber-300" />
                    </div>
                    <p className="mt-0.5 line-clamp-2 text-[10.5px] leading-snug text-slate-400">
                      {cleanDetail}
                    </p>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Footer Controls */}
      <div className="flex items-center justify-between gap-1.5 border-t border-[#1e2a3d] bg-[#0c1422] px-3 py-1.5 font-mono text-[11px]">
        <button
          type="button"
          onClick={onFrameWholeFix}
          className="inline-flex items-center gap-1 rounded border border-sky-500/45 bg-sky-500/15 px-2 py-1 text-sky-200 transition hover:bg-sky-500/25"
          title="Center camera on the entire fix area"
        >
          <Focus className="h-3.5 w-3.5" />
          Frame Fix
        </button>
        <div className="flex items-center gap-1">
          {overlayCount > 1 && (
            <>
              <button
                type="button"
                onClick={onPrevOverlay}
                className="rounded border border-[#24344d] bg-[#101827] px-1.5 py-1 text-slate-300 hover:border-slate-500 hover:text-white"
                title="Previous fix overlay"
              >
                Prev
              </button>
              <button
                type="button"
                onClick={onNextOverlay}
                className="rounded border border-[#24344d] bg-[#101827] px-1.5 py-1 text-slate-300 hover:border-slate-500 hover:text-white"
                title="Next fix overlay"
              >
                Next
              </button>
            </>
          )}
          <button
            type="button"
            onClick={onExitFocus}
            className="rounded border border-rose-500/45 bg-rose-500/15 px-2 py-1 text-rose-200 transition hover:bg-rose-500/25"
          >
            Exit Focus Mode
          </button>
        </div>
      </div>
    </div>
  );
}

export function Factory3DModal() {
  const factoryId = useAppStore((s) => s.inspect3DFactoryId);
  const inspectMode = useAppStore((s) => s.inspectMode);
  const setInspectMode = useAppStore((s) => s.setInspectMode);
  const closeFactory3D = useAppStore((s) => s.closeFactory3D);
  const colorMode3D = useAppStore((s) => s.colorMode3D);
  const setColorMode3D = useAppStore((s) => s.setColorMode3D);
  const labelMode3D = useAppStore((s) => s.labelMode3D);
  const setLabelMode3D = useAppStore((s) => s.setLabelMode3D);
  const labelScale3D = useAppStore((s) => s.labelScale3D);
  const setLabelScale3D = useAppStore((s) => s.setLabelScale3D);
  const hoveredTrainId3D = useAppStore((s) => s.hoveredTrainId3D);
  const setHoveredTrainId3D = useAppStore((s) => s.setHoveredTrainId3D);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const floorRange3D = useAppStore((s) => s.floorRange3D);
  const setFloorRange3D = useAppStore((s) => s.setFloorRange3D);
  const highlightedItemClass = useAppStore((s) => s.highlightedItemClass);
  const setHighlightedItemClass = useAppStore((s) => s.setHighlightedItemClass);
  const selectedEntity3D = useAppStore((s) => s.selectedEntity3D);
  const setSelectedEntity3D = useAppStore((s) => s.setSelectedEntity3D);
  const showFlowAnimation = useAppStore((s) => s.showFlowAnimation);
  const setShowFlowAnimation = useAppStore((s) => s.setShowFlowAnimation);
  const showFloorSlabs3D = useAppStore((s) => s.showFloorSlabs3D);
  const setShowFloorSlabs3D = useAppStore((s) => s.setShowFloorSlabs3D);
  const showStageLabels3D = useAppStore((s) => s.showStageLabels3D);
  const setShowStageLabels3D = useAppStore((s) => s.setShowStageLabels3D);
  const showStationLabels3D = useAppStore((s) => s.showStationLabels3D);
  const setShowStationLabels3D = useAppStore((s) => s.setShowStationLabels3D);
  const showSplitterTags3D = useAppStore((s) => s.showSplitterTags3D);
  const setShowSplitterTags3D = useAppStore((s) => s.setShowSplitterTags3D);
  const cameraPreset3D = useAppStore((s) => s.cameraPreset3D);
  const cameraPresetNonce = useAppStore((s) => s.cameraPresetNonce);
  const triggerCameraPreset3D = useAppStore((s) => s.triggerCameraPreset3D);

  // Defensive integration with view3dSlice activeFixOverlayId / setActiveFixOverlayId
  const storeActiveFixOverlayId = useAppStore(
    (s) =>
      (s as unknown as { activeFixOverlayId?: string | null })
        .activeFixOverlayId ?? null,
  );
  const storeSetActiveFixOverlayId = useAppStore(
    (s) =>
      (s as unknown as {
        setActiveFixOverlayId?: (id: string | null) => void;
      }).setActiveFixOverlayId,
  );
  const [localFixOverlayId, setLocalFixOverlayId] = useState<string | null>(null);
  const activeFixOverlayId = storeSetActiveFixOverlayId
    ? storeActiveFixOverlayId
    : localFixOverlayId;
  const setActiveFixOverlayId = useCallback(
    (id: string | null) => {
      if (storeSetActiveFixOverlayId) {
        storeSetActiveFixOverlayId(id);
      } else {
        setLocalFixOverlayId(id);
      }
    },
    [storeSetActiveFixOverlayId],
  );

  const [fixMenuOpen, setFixMenuOpen] = useState(false);
  const [displayMenuOpen, setDisplayMenuOpen] = useState(false);
  const [itemStripOverride, setItemStripOverride] = useState<boolean | null>(null);
  const [checklistCollapsed, setChecklistCollapsed] = useState(false);
  const [activeStepNumber, setActiveStepNumber] = useState<number | null>(null);
  const [selectedBoundaryCapId, setSelectedBoundaryCapId] = useState<string | null>(
    null,
  );
  const [overlayCameraTarget, setOverlayCameraTarget] =
    useState<OverlayCameraTarget | null>(null);
  const cameraNonceRef = useRef(0);
  const fixMenuRef = useRef<HTMLDivElement | null>(null);
  const displayMenuRef = useRef<HTMLDivElement | null>(null);

  const [layout, setLayout] = useState<FactoryLayout3D | null>(null);
  const [detail, setDetail] = useState<FactoryDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [webglFallbackReason, setWebglFallbackReason] = useState<string | null>(() => {
    const check = detectWebGLSupport();
    return check.supported ? null : check.reason ?? 'WebGL unavailable.';
  });

  // Close popovers first on Escape, then close modal
  useEffect(() => {
    if (!factoryId) return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === 'Escape') {
        if (displayMenuOpen) {
          setDisplayMenuOpen(false);
          return;
        }
        if (fixMenuOpen) {
          setFixMenuOpen(false);
          return;
        }
        closeFactory3D();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [factoryId, closeFactory3D, displayMenuOpen, fixMenuOpen]);

  // Reset stale factory state immediately whenever factoryId changes
  useEffect(() => {
    setLayout(null);
    setDetail(null);
    setError(null);
    setFloorRange3D(null);
    setSelectedEntity3D(null);
    setSelectedBoundaryCapId(null);
    setDisplayMenuOpen(false);
    setFixMenuOpen(false);
    setItemStripOverride(null);
  }, [factoryId, setFloorRange3D, setSelectedEntity3D]);

  // Fetch layout3d and detail in parallel
  useEffect(() => {
    if (!factoryId) {
      setLayout(null);
      setDetail(null);
      setLoading(false);
      return;
    }
    const ctrl = new AbortController();
    setLayout(null);
    setDetail(null);
    setLoading(true);
    setError(null);

    Promise.all([
      api.getFactoryLayout3D(factoryId, ctrl.signal),
      api.getFactoryDetail(factoryId, ctrl.signal).catch(() => null),
    ])
      .then(([layoutRes, detailRes]) => {
        if (ctrl.signal.aborted) return;
        setLayout(layoutRes);
        setDetail(detailRes);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setError(
          err instanceof Error ? err.message : 'Unable to load 3D factory layout.',
        );
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });

    return () => ctrl.abort();
  }, [factoryId, reloadNonce]);

  const activeLayout = layout && layout.factory_id === factoryId ? layout : null;
  const activeDetail = detail && detail.factory_id === factoryId ? detail : null;

  const fixOverlays = useMemo(
    () => extractFixOverlays(activeLayout),
    [activeLayout],
  );

  const activeFixOverlayIndex = useMemo(() => {
    if (!activeFixOverlayId || fixOverlays.length === 0) return -1;
    const exact = fixOverlays.findIndex((o) => o.overlay_id === activeFixOverlayId);
    if (exact >= 0) return exact;
    if (activeFixOverlayId === '__first__') return 0;
    return -1;
  }, [activeFixOverlayId, fixOverlays]);

  const activeFixOverlay =
    activeFixOverlayIndex >= 0 ? fixOverlays[activeFixOverlayIndex] : null;

  // Close Fix Overlays dropdown on outside click
  useEffect(() => {
    if (!fixMenuOpen) return;
    const handlePointerDown = (evt: MouseEvent) => {
      if (
        fixMenuRef.current &&
        evt.target instanceof Node &&
        !fixMenuRef.current.contains(evt.target)
      ) {
        setFixMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', handlePointerDown);
    return () => window.removeEventListener('mousedown', handlePointerDown);
  }, [fixMenuOpen]);

  // Close Display popover on outside click
  useEffect(() => {
    if (!displayMenuOpen) return;
    const handlePointerDown = (evt: MouseEvent) => {
      if (
        displayMenuRef.current &&
        evt.target instanceof Node &&
        !displayMenuRef.current.contains(evt.target)
      ) {
        setDisplayMenuOpen(false);
      }
    };
    window.addEventListener('mousedown', handlePointerDown);
    return () => window.removeEventListener('mousedown', handlePointerDown);
  }, [displayMenuOpen]);

  // Reset manual Item Path strip override when entering or exiting Focus Mode
  useEffect(() => {
    setItemStripOverride(null);
  }, [activeFixOverlayId]);

  const frameOverlayWhole = useCallback(
    (overlay: DiagnosticFixOverlay3D, layoutObj: FactoryLayout3D) => {
      const box = computeOverlayBounds(
        overlay,
        layoutObj.instances ?? [],
        layoutObj.splines ?? [],
      );
      if (!box) return;
      cameraNonceRef.current += 1;
      setOverlayCameraTarget({
        pos: box.center,
        radius: box.radius,
        nonce: cameraNonceRef.current,
      });
    },
    [],
  );

  // Auto-frame active overlay whenever it changes or layout finishes loading
  useEffect(() => {
    if (!activeFixOverlay || !activeLayout) {
      setActiveStepNumber(null);
      return;
    }
    setActiveStepNumber(null);
    setChecklistCollapsed(false);
    // Show all floors so problem pipes/beacons on any floor remain visible
    setFloorRange3D(null);
    frameOverlayWhole(activeFixOverlay, activeLayout);
  }, [activeFixOverlay, activeLayout, frameOverlayWhole, setFloorRange3D]);

  const handleSelectFixStep = useCallback(
    (step: DiagnosticFixStep3D) => {
      setActiveStepNumber(step.step_number);
      let pt = toTuple3(step.focus_pos_local_m);
      if (!pt && activeFixOverlay) {
        const matchedBeacon = (activeFixOverlay.beacons ?? []).find(
          (b) => b.step_number === step.step_number,
        );
        pt = toTuple3(matchedBeacon?.pos_local_m);
      }
      if (!pt) return;
      cameraNonceRef.current += 1;
      setOverlayCameraTarget({
        pos: [pt[0], pt[1] + 2.0, pt[2]],
        nonce: cameraNonceRef.current,
      });
    },
    [activeFixOverlay],
  );

  const handleSelectFixHop = useCallback(
    (hop: DiagnosticMachineHop3D) => {
      const matchedBuilding = (activeLayout?.instances ?? []).find(
        (b) => b.actor_id === hop.actor_id,
      );
      const pt = matchedBuilding
        ? matchedBuilding.pos_m
        : toTuple3(hop.pos_local_m);
      if (!pt) return;
      cameraNonceRef.current += 1;
      setOverlayCameraTarget({
        pos: [pt[0], pt[1] + 3.0, pt[2]],
        nonce: cameraNonceRef.current,
      });
    },
    [activeLayout],
  );

  const handlePrevFixOverlay = useCallback(() => {
    if (fixOverlays.length <= 1) return;
    const prevIdx =
      activeFixOverlayIndex <= 0
        ? fixOverlays.length - 1
        : activeFixOverlayIndex - 1;
    setActiveFixOverlayId(fixOverlays[prevIdx].overlay_id);
  }, [fixOverlays, activeFixOverlayIndex, setActiveFixOverlayId]);

  const handleNextFixOverlay = useCallback(() => {
    if (fixOverlays.length <= 1) return;
    const nextIdx = (activeFixOverlayIndex + 1) % fixOverlays.length;
    setActiveFixOverlayId(fixOverlays[nextIdx].overlay_id);
  }, [fixOverlays, activeFixOverlayIndex, setActiveFixOverlayId]);

  const handleExitFixFocus = useCallback(() => {
    setActiveFixOverlayId(null);
    setActiveStepNumber(null);
    setOverlayCameraTarget(null);
    setFixMenuOpen(false);
  }, [setActiveFixOverlayId]);

  const floors = useMemo(() => activeLayout?.floors ?? [], [activeLayout]);

  const elevationBounds = useMemo(
    () => getFloorRangeElevationBounds(floors, floorRange3D),
    [floors, floorRange3D],
  );

  const visibleFloors = useMemo(() => {
    if (!floorRange3D) return floors;
    return floors.filter(
      (f) => f.level_index >= floorRange3D[0] && f.level_index <= floorRange3D[1],
    );
  }, [floors, floorRange3D]);

  const visibleBuildings = useMemo(() => {
    return (activeLayout?.instances ?? []).filter((inst) =>
      isBuildingInFloorRange(inst, floorRange3D),
    );
  }, [activeLayout, floorRange3D]);

  const visibleSplines = useMemo(() => {
    return (activeLayout?.splines ?? []).filter((s) =>
      isSplineInFloorRange(s, elevationBounds),
    );
  }, [activeLayout, elevationBounds]);

  const visibleLifts = useMemo(() => {
    return (activeLayout?.lifts ?? []).filter((l) => isLiftInFloorRange(l, elevationBounds));
  }, [activeLayout, elevationBounds]);

  // Combine legend items with any traced items present on splines/lifts
  const itemChips = useMemo<ItemColorLegend[]>(() => {
    if (!activeLayout) return [];
    const map = new Map<string, ItemColorLegend>();
    for (const entry of activeLayout.item_legend ?? []) {
      map.set(entry.item_class, entry);
    }
    for (const s of activeLayout.splines ?? []) {
      if (s.traced_item_class && !map.has(s.traced_item_class)) {
        map.set(s.traced_item_class, {
          item_class: s.traced_item_class,
          display_name: s.traced_item_name ?? s.traced_item_class,
          color: s.traced_color || '#94a3b8',
          unit: s.kind === 'pipe' ? 'm3/min' : 'items/min',
        });
      }
    }
    for (const l of activeLayout.lifts ?? []) {
      if (l.traced_item_class && !map.has(l.traced_item_class)) {
        map.set(l.traced_item_class, {
          item_class: l.traced_item_class,
          display_name: l.traced_item_name ?? l.traced_item_class,
          color: l.traced_color || '#94a3b8',
          unit: 'items/min',
        });
      }
    }
    const boundaryCaps =
      (activeLayout as { boundary_caps?: BoundaryCap3D[] }).boundary_caps ?? [];
    for (const cap of boundaryCaps) {
      for (const item of cap.items ?? []) {
        if (item.item_class && !map.has(item.item_class)) {
          map.set(item.item_class, {
            item_class: item.item_class,
            display_name: item.item_name || item.item_class,
            color: item.color || '#94a3b8',
            unit: cap.kind === 'pipe' ? 'm3/min' : 'items/min',
          });
        }
      }
    }
    return Array.from(map.values()).sort((a, b) =>
      a.display_name.localeCompare(b.display_name),
    );
  }, [activeLayout]);

  const highlightSets = useMemo(() => {
    if (!activeLayout) return null;
    return computeItemPathSets(activeLayout, activeDetail, highlightedItemClass);
  }, [activeLayout, activeDetail, highlightedItemClass]);

  const machineMap = useMemo(() => {
    const map = new Map<string, MachineDetail>();
    for (const m of activeDetail?.machines ?? []) {
      map.set(m.actor_id, m);
    }
    return map;
  }, [activeDetail]);

  const selectedBuilding = useMemo(() => {
    if (!activeLayout || selectedEntity3D?.kind !== 'building') return null;
    return (
      (activeLayout.instances ?? []).find((b) => b.actor_id === selectedEntity3D.actorId) ??
      null
    );
  }, [activeLayout, selectedEntity3D]);

  const selectedMachineDetail = useMemo(() => {
    if (!selectedBuilding) return null;
    return machineMap.get(selectedBuilding.actor_id) ?? null;
  }, [selectedBuilding, machineMap]);

  const selectedSpline = useMemo(() => {
    if (!activeLayout || selectedEntity3D?.kind !== 'spline') return null;
    return (
      (activeLayout.splines ?? []).find((s) => s.actor_id === selectedEntity3D.actorId) ?? null
    );
  }, [activeLayout, selectedEntity3D]);

  const selectedLift = useMemo(() => {
    if (!activeLayout || selectedEntity3D?.kind !== 'lift') return null;
    return (
      (activeLayout.lifts ?? []).find((l) => l.actor_id === selectedEntity3D.actorId) ?? null
    );
  }, [activeLayout, selectedEntity3D]);

  const selectedBoundaryCap = useMemo(() => {
    if (!activeLayout || !selectedBoundaryCapId) return null;
    const caps =
      (activeLayout as { boundary_caps?: BoundaryCap3D[] }).boundary_caps ?? [];
    return caps.find((c) => c.cap_id === selectedBoundaryCapId) ?? null;
  }, [activeLayout, selectedBoundaryCapId]);

  // Active categories present in visible buildings for the category legend
  const activeCategories = useMemo(() => {
    const seen = new Set<string>();
    for (const b of visibleBuildings) {
      seen.add(b.category);
    }
    return Array.from(seen).map(
      (cat) =>
        CATEGORY_3D_COLORS[cat] ?? {
          key: cat,
          label: cat.replace(/_/g, ' '),
          hex: '#64748b',
        },
    );
  }, [visibleBuildings]);

  if (!factoryId) return null;

  const totalBuildingsCount = activeLayout?.instances?.length ?? 0;
  const isFloorFiltered =
    floorRange3D !== null && visibleBuildings.length !== totalBuildingsCount;
  const subtitleTooltip = activeLayout
    ? `${visibleBuildings.length} of ${totalBuildingsCount} buildings | ${visibleSplines.length} belts & pipes | ${visibleLifts.length} lifts | World origin (${Math.round(activeLayout.origin_m.x)}, ${Math.round(activeLayout.origin_m.y)}, ${Math.round(activeLayout.origin_m.z)}m)`
    : undefined;

  // Hide Item Path Highlighter automatically during Focus Mode unless toggled on from Display
  const showItemStrip =
    itemStripOverride !== null ? itemStripOverride : activeFixOverlay === null;

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col bg-[#060a10]/95 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Factory 3D Spatial Deep-Dive"
    >
      {/* Single-Row Top Header Bar (Close X pinned strictly top-right) */}
      <header className="flex items-center justify-between gap-2.5 border-b border-[#1e2a3d] bg-[#0b1019] px-4 py-2">
        {/* Left: Factory Title & Concise Metrics */}
        <div className="flex min-w-0 flex-1 items-center gap-2.5">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded border border-amber-500/45 bg-amber-500/10 text-amber-400">
            <Box className="h-4 w-4" />
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <h2 className="truncate text-sm font-semibold text-slate-100">
                {activeLayout?.factory_name ?? activeDetail?.name ?? factoryId}
              </h2>
              {activeDetail && <HealthBadge status={activeDetail.health_status} compact />}
            </div>
            <div
              className="truncate font-mono text-[11px] text-slate-400"
              title={subtitleTooltip}
            >
              <span className="cad-num">
                {isFloorFiltered
                  ? `${visibleBuildings.length}/${totalBuildingsCount}`
                  : totalBuildingsCount}{' '}
                buildings
              </span>
              {activeDetail && (
                <>
                  <span className="mx-1.5 text-slate-600">&middot;</span>
                  <span className="cad-num text-emerald-300">
                    {formatNumber(activeDetail.avg_efficiency, 1)}% eff
                  </span>
                  <span className="mx-1.5 text-slate-600">&middot;</span>
                  <span className="cad-num text-sky-300">
                    {formatMw(activeDetail.power_mw)}
                  </span>
                </>
              )}
            </div>
          </div>
        </div>

        {/* Right: Mode | Fix Picker | Camera | Display | Close X (never wraps) */}
        <div className="flex shrink-0 items-center gap-2">
          {/* 3D | 2D Mode Switcher */}
          <div className="flex items-center rounded-md border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-xs">
            <button
              type="button"
              onClick={() => setInspectMode('3d')}
              className={`flex items-center gap-1 rounded px-2.5 py-1 transition ${
                inspectMode === '3d'
                  ? 'bg-amber-500/20 text-amber-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
              title="3D Spatial View"
            >
              <Layers className="h-3.5 w-3.5" />
              3D
            </button>
            <button
              type="button"
              onClick={() => setInspectMode('flow2d')}
              className={`flex items-center gap-1 rounded px-2.5 py-1 transition ${
                inspectMode === 'flow2d'
                  ? 'bg-amber-500/20 text-amber-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
              title="2D Logical Flow"
            >
              <GitBranch className="h-3.5 w-3.5" />
              2D
            </button>
          </div>

          {inspectMode === '3d' && (
            <>
              {/* Guided Fix Overlay Picker (when overlays exist) */}
              {fixOverlays.length > 0 && (
                <div ref={fixMenuRef} className="relative flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => {
                      setFixMenuOpen((v) => !v);
                      setDisplayMenuOpen(false);
                    }}
                    className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] font-semibold transition ${
                      activeFixOverlay
                        ? 'border-amber-400/80 bg-amber-500/25 text-amber-100 shadow-lg shadow-amber-500/15'
                        : 'border-rose-400/75 bg-rose-500/20 text-rose-100 hover:bg-rose-500/30'
                    }`}
                    title="Inspect guided 3D diagnostic fix overlays"
                  >
                    <Wrench className="h-3.5 w-3.5 shrink-0" />
                    <span className="max-w-[165px] truncate">
                      {activeFixOverlay
                        ? stripFactoryPrefix(
                            activeFixOverlay.title,
                            activeLayout?.factory_name ?? activeDetail?.name,
                          )
                        : `Fixes (${fixOverlays.length})`}
                    </span>
                    {activeFixOverlay && fixOverlays.length > 1 && (
                      <span className="rounded bg-black/30 px-1 text-[10px] text-amber-200">
                        {activeFixOverlayIndex + 1}/{fixOverlays.length}
                      </span>
                    )}
                    <ChevronDown className="h-3 w-3 shrink-0 opacity-80" />
                  </button>

                  {activeFixOverlay && fixOverlays.length > 1 && (
                    <div className="flex items-center rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                      <button
                        type="button"
                        onClick={handlePrevFixOverlay}
                        className="rounded px-1 py-0.5 text-slate-300 hover:bg-slate-700/60 hover:text-white"
                        title="Previous fix overlay"
                        aria-label="Previous fix overlay"
                      >
                        <ChevronLeft className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={handleNextFixOverlay}
                        className="rounded px-1 py-0.5 text-slate-300 hover:bg-slate-700/60 hover:text-white"
                        title="Next fix overlay"
                        aria-label="Next fix overlay"
                      >
                        <ChevronRight className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  )}

                  {fixMenuOpen && (
                    <div className="cad-panel absolute right-0 top-full z-[60] mt-1.5 w-80 overflow-hidden rounded-lg border border-amber-500/40 bg-[#0a101b] shadow-2xl">
                      <div className="flex items-center justify-between border-b border-[#1e2a3d] px-3 py-2 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                        <span>Guided 3D Fix Overlays ({fixOverlays.length})</span>
                        {activeFixOverlay && (
                          <button
                            type="button"
                            onClick={handleExitFixFocus}
                            className="text-rose-300 hover:text-rose-200"
                          >
                            Exit Focus
                          </button>
                        )}
                      </div>
                      <div className="max-h-72 divide-y divide-[#172133] overflow-y-auto">
                        {fixOverlays.map((ov) => {
                          const isSelected = activeFixOverlay?.overlay_id === ov.overlay_id;
                          const kindMeta = getOverlayKindMeta(ov.kind);
                          return (
                            <button
                              key={ov.overlay_id}
                              type="button"
                              onClick={() => {
                                setActiveFixOverlayId(ov.overlay_id);
                                setFixMenuOpen(false);
                              }}
                              className={`flex w-full flex-col gap-1 px-3 py-2.5 text-left transition ${
                                isSelected
                                  ? 'bg-amber-500/15'
                                  : 'hover:bg-[#111a2b]'
                              }`}
                            >
                              <div className="flex items-center justify-between gap-2 font-mono text-[10px]">
                                <span
                                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-semibold ${kindMeta.badgeClass}`}
                                >
                                  <OverlayKindIcon kind={ov.kind} className="h-3 w-3" />
                                  {kindMeta.label}
                                </span>
                                <span
                                  className={`uppercase ${
                                    ov.severity === 'critical'
                                      ? 'font-bold text-rose-300'
                                      : 'text-amber-300'
                                  }`}
                                >
                                  {ov.severity}
                                </span>
                              </div>
                              <div className="text-xs font-semibold text-slate-100">
                                {stripFactoryPrefix(
                                  ov.title,
                                  activeLayout?.factory_name ?? activeDetail?.name,
                                )}
                              </div>
                              <div className="line-clamp-2 text-[11px] text-slate-400">
                                {humanizeOverlayText(ov.summary)}
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* Camera Presets */}
              <div className="flex items-center rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                <button
                  type="button"
                  onClick={() => triggerCameraPreset3D('isometric')}
                  className={`flex items-center gap-1 rounded px-2 py-1 transition ${
                    cameraPreset3D === 'isometric'
                      ? 'bg-sky-500/15 text-sky-300'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                  title="Isometric camera"
                >
                  <Compass className="h-3 w-3" />
                  Iso
                </button>
                <button
                  type="button"
                  onClick={() => triggerCameraPreset3D('top')}
                  className={`flex items-center gap-1 rounded px-2 py-1 transition ${
                    cameraPreset3D === 'top'
                      ? 'bg-sky-500/15 text-sky-300'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                  title="Top-down plan camera"
                >
                  <Crosshair className="h-3 w-3" />
                  Top
                </button>
                <button
                  type="button"
                  onClick={() => triggerCameraPreset3D('reset')}
                  className="flex items-center gap-1 rounded px-2 py-1 text-slate-400 transition hover:text-slate-200"
                  title="Reset camera framing"
                >
                  <RotateCcw className="h-3 w-3" />
                  Reset
                </button>
              </div>

              {/* Quick 1-click Labels Mode toggle (Compact / Problems / Off) */}
              <button
                type="button"
                onClick={() => {
                  const next =
                    labelMode3D === 'stations_rows'
                      ? 'problems_only'
                      : labelMode3D === 'problems_only'
                        ? 'off'
                        : 'stations_rows';
                  setLabelMode3D(next);
                }}
                className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                  labelMode3D === 'off'
                    ? 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:border-slate-500 hover:text-slate-200'
                    : labelMode3D === 'problems_only'
                      ? 'border-rose-500/45 bg-rose-500/15 text-rose-200 hover:border-rose-400/70'
                      : 'border-sky-500/40 bg-sky-500/12 text-sky-200 hover:border-sky-400/70'
                }`}
                title="Cycle 3D labels: Compact -> Problems -> Off"
              >
                <Tag className="h-3 w-3" />
                <span>
                  {labelMode3D === 'stations_rows'
                    ? 'Labels: Compact'
                    : labelMode3D === 'problems_only'
                      ? 'Labels: Problems'
                      : 'Labels: Off'}
                </span>
              </button>

              {/* Consolidated Display Popover */}
              <div ref={displayMenuRef} className="relative">
                <button
                  type="button"
                  onClick={() => {
                    setDisplayMenuOpen((v) => !v);
                    setFixMenuOpen(false);
                  }}
                  className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                    displayMenuOpen
                      ? 'border-sky-400/70 bg-sky-500/20 text-sky-100'
                      : 'border-[#1e2a3d] bg-[#0e141f] text-slate-300 hover:border-slate-500 hover:text-white'
                  }`}
                  title="3D display options (labels, colors, animation, layers)"
                  aria-expanded={displayMenuOpen}
                >
                  <SlidersHorizontal className="h-3.5 w-3.5 text-sky-400" />
                  <span>Display</span>
                  <ChevronDown className="h-3 w-3 opacity-75" />
                </button>

                {displayMenuOpen && (
                  <div className="cad-panel absolute right-0 top-full z-[60] mt-1.5 w-72 space-y-3 rounded-lg border border-[#24344d] bg-[#0a101b] p-3 shadow-2xl">
                    {/* 3D Labels Mode */}
                    <div className="space-y-1.5">
                      <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                        <Tag className="h-3 w-3 text-sky-400" />
                        <span>3D Labels</span>
                      </div>
                      <div className="grid grid-cols-3 gap-1 rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                        <button
                          type="button"
                          onClick={() => setLabelMode3D('stations_rows')}
                          className={`rounded px-1.5 py-1 transition ${
                            labelMode3D === 'stations_rows'
                              ? 'bg-sky-500/20 text-sky-200'
                              : 'text-slate-400 hover:text-slate-200'
                          }`}
                          title="Show compact 1-line stage pills (hover to expand) and station signboards"
                        >
                          Compact
                        </button>
                        <button
                          type="button"
                          onClick={() => setLabelMode3D('problems_only')}
                          className={`rounded px-1.5 py-1 transition ${
                            labelMode3D === 'problems_only'
                              ? 'bg-rose-500/20 text-rose-200'
                              : 'text-slate-400 hover:text-slate-200'
                          }`}
                          title="Show badges only on problem machines"
                        >
                          Problems
                        </button>
                        <button
                          type="button"
                          onClick={() => setLabelMode3D('off')}
                          className={`rounded px-1.5 py-1 transition ${
                            labelMode3D === 'off'
                              ? 'bg-slate-600/30 text-slate-100'
                              : 'text-slate-400 hover:text-slate-200'
                          }`}
                          title="Hide 3D floating labels"
                        >
                          Off
                        </button>
                      </div>
                    </div>

                    {/* Label Text Size */}
                    {(labelMode3D !== 'off' || activeFixOverlay !== null) && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
                          Label Size
                        </span>
                        <div className="flex items-center rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                          {(
                            [
                              { key: 'sm', label: 'S', title: 'Small 3D labels' },
                              { key: 'md', label: 'M', title: 'Medium 3D labels' },
                              { key: 'lg', label: 'L', title: 'Large 3D labels' },
                            ] as const
                          ).map((opt) => (
                            <button
                              key={opt.key}
                              type="button"
                              onClick={() => setLabelScale3D(opt.key)}
                              className={`rounded px-2.5 py-0.5 transition ${
                                labelScale3D === opt.key
                                  ? 'bg-sky-500/20 text-sky-200'
                                  : 'text-slate-400 hover:text-slate-200'
                              }`}
                              title={opt.title}
                            >
                              {opt.label}
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Building Color Mode */}
                    <div className="space-y-1.5">
                      <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                        <Palette className="h-3 w-3 text-emerald-400" />
                        <span>Building Color</span>
                      </div>
                      <div className="grid grid-cols-2 gap-1 rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                        <button
                          type="button"
                          onClick={() => setColorMode3D('health')}
                          className={`rounded px-2 py-1 transition ${
                            colorMode3D === 'health'
                              ? 'bg-emerald-500/20 text-emerald-300'
                              : 'text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          Health
                        </button>
                        <button
                          type="button"
                          onClick={() => setColorMode3D('category')}
                          className={`rounded px-2 py-1 transition ${
                            colorMode3D === 'category'
                              ? 'bg-sky-500/20 text-sky-300'
                              : 'text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          Category
                        </button>
                      </div>
                    </div>

                    {/* Visual Toggles */}
                    <div className="space-y-1.5 border-t border-[#172133] pt-2.5">
                      <div className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
                        Scene Layers
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        <button
                          type="button"
                          onClick={() => setShowStageLabels3D(!showStageLabels3D)}
                          className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                            showStageLabels3D
                              ? 'border-sky-500/45 bg-sky-500/15 text-sky-200'
                              : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                          }`}
                          title="Show or hide compact recipe stage pills"
                        >
                          {showStageLabels3D ? (
                            <Eye className="h-3 w-3" />
                          ) : (
                            <EyeOff className="h-3 w-3" />
                          )}
                          Stages
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowStationLabels3D(!showStationLabels3D)}
                          className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                            showStationLabels3D
                              ? 'border-sky-500/45 bg-sky-500/15 text-sky-200'
                              : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                          }`}
                          title="Show or hide station signboards and boundary port labels"
                        >
                          {showStationLabels3D ? (
                            <Eye className="h-3 w-3" />
                          ) : (
                            <EyeOff className="h-3 w-3" />
                          )}
                          Stations
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowSplitterTags3D(!showSplitterTags3D)}
                          className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                            showSplitterTags3D
                              ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                              : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                          }`}
                          title="Show all Smart/Programmable Splitter filter tags (off by default; hover or click any splitter to inspect)"
                        >
                          {showSplitterTags3D ? (
                            <Eye className="h-3 w-3" />
                          ) : (
                            <EyeOff className="h-3 w-3" />
                          )}
                          Splitters
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowFlowAnimation(!showFlowAnimation)}
                          className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                            showFlowAnimation
                              ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                              : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          {showFlowAnimation ? (
                            <Pause className="h-3 w-3" />
                          ) : (
                            <Play className="h-3 w-3" />
                          )}
                          Flow
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowFloorSlabs3D(!showFloorSlabs3D)}
                          className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                            showFloorSlabs3D
                              ? 'border-sky-500/45 bg-sky-500/15 text-sky-200'
                              : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          {showFloorSlabs3D ? (
                            <Eye className="h-3 w-3" />
                          ) : (
                            <EyeOff className="h-3 w-3" />
                          )}
                          Floors
                        </button>
                        {itemChips.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setItemStripOverride(!showItemStrip)}
                            className={`flex items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
                              showItemStrip
                                ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                                : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                            }`}
                            title="Show or hide the horizontal item path highlighter bar"
                          >
                            <Sparkles className="h-3 w-3" />
                            Items
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </>
          )}

          {/* Close Modal Button (strictly pinned top-right) */}
          <button
            type="button"
            onClick={closeFactory3D}
            className="shrink-0 rounded border border-[#1e2a3d] bg-[#101724] p-1.5 text-slate-300 hover:border-slate-500 hover:text-white"
            aria-label="Close factory 3D modal"
            title="Close (Esc)"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </header>

      {/* Item Path Highlighter Strip (visible in normal 3D mode, auto-hidden in Focus Mode unless toggled via Display > Items) */}
      {inspectMode === '3d' && activeLayout && itemChips.length > 0 && showItemStrip && (
        <div className="flex items-center gap-2 overflow-x-auto border-b border-[#1e2a3d] bg-[#090e17] px-4 py-2">
          <div className="flex shrink-0 items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-400">
            <Sparkles className="h-3.5 w-3.5 text-amber-400" />
            <span>Highlight Item:</span>
          </div>
          <button
            type="button"
            onClick={() => setHighlightedItemClass(null)}
            className={`shrink-0 rounded border px-2 py-0.5 font-mono text-[11px] transition ${
              highlightedItemClass === null
                ? 'border-sky-500/60 bg-sky-500/15 text-sky-200'
                : 'border-[#1e2a3d] bg-[#101724] text-slate-400 hover:text-slate-200'
            }`}
          >
            All Items ({itemChips.length})
          </button>
          {itemChips.map((item) => {
            const active = highlightedItemClass === item.item_class;
            return (
              <button
                key={item.item_class}
                type="button"
                onClick={() =>
                  setHighlightedItemClass(active ? null : item.item_class)
                }
                className={`flex shrink-0 items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[11px] transition ${
                  active
                    ? 'border-amber-400 bg-amber-500/20 text-amber-100 shadow'
                    : 'border-[#1e2a3d] bg-[#101724] text-slate-300 hover:border-slate-500'
                }`}
              >
                <span
                  className="h-2.5 w-2.5 rounded-full"
                  style={{ backgroundColor: item.color }}
                />
                <span>{item.display_name}</span>
              </button>
            );
          })}
          {highlightSets && (
            <span className="ml-auto shrink-0 rounded border border-amber-500/35 bg-amber-500/10 px-2 py-0.5 font-mono text-[10px] text-amber-200">
              Path: {highlightSets.buildingIds.size} machines,{' '}
              {highlightSets.splineIds.size} belts/pipes, {highlightSets.liftIds.size}{' '}
              lifts
            </span>
          )}
        </div>
      )}

      {/* Main Viewport Body */}
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {inspectMode === 'flow2d' ? (
          <FactoryFlow2D factoryId={factoryId} factoryDetail={activeDetail} />
        ) : (
          <>
            <div
              className="relative min-w-0 flex-1 touch-none"
              style={{ touchAction: 'none' }}
            >
              {loading && (
                <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-3">
                  <RefreshCw className="h-6 w-6 animate-spin text-amber-400" />
                  <div className="font-mono text-xs text-slate-300">
                    Loading 3D factory layout...
                  </div>
                </div>
              )}

              {!loading && error && (
                <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-3 p-6 text-center">
                  <AlertTriangle className="h-8 w-8 text-rose-400" />
                  <div className="max-w-md rounded border border-rose-500/40 bg-rose-500/10 px-4 py-3 font-mono text-xs text-rose-200">
                    {error}
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setReloadNonce((n) => n + 1)}
                      className="rounded border border-[#1e2a3d] bg-[#121a28] px-3 py-1.5 font-mono text-xs text-slate-200 hover:border-amber-500/50"
                    >
                      Retry 3D Load
                    </button>
                    <button
                      type="button"
                      onClick={() => setInspectMode('flow2d')}
                      className="rounded border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 font-mono text-xs text-amber-200 hover:bg-amber-500/25"
                    >
                      Open 2D Logical Flow
                    </button>
                  </div>
                </div>
              )}

              {!loading && !error && webglFallbackReason && (
                <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-4 p-8 text-center">
                  <div className="flex max-w-xl flex-col items-center gap-3 rounded-lg border border-amber-500/40 bg-[#0e141f] p-6 shadow-2xl">
                    <div className="flex h-12 w-12 items-center justify-center rounded-lg border border-amber-500/40 bg-amber-500/10 text-amber-400">
                      <AlertTriangle className="h-6 w-6" />
                    </div>
                    <h3 className="text-base font-semibold text-slate-100">
                      WebGL 3D Viewport Unavailable
                    </h3>
                    <p className="font-mono text-xs leading-relaxed text-slate-300">
                      {webglFallbackReason}
                    </p>
                    <p className="text-xs text-slate-400">
                      You can inspect every recipe stage, building count, and live rate in the
                      2D Logical Flow diagram without WebGL.
                    </p>
                    <button
                      type="button"
                      onClick={() => setInspectMode('flow2d')}
                      className="mt-1 inline-flex items-center gap-2 rounded border border-amber-500/50 bg-amber-500/20 px-4 py-2 font-mono text-xs font-medium text-amber-200 hover:bg-amber-500/30"
                    >
                      <GitBranch className="h-4 w-4" />
                      Switch to 2D Logical Flow
                    </button>
                  </div>
                </div>
              )}

              {!loading && !error && !webglFallbackReason && activeLayout && (
                <>
                  <SceneErrorBoundary
                    onError={(msg) => setWebglFallbackReason(msg)}
                  >
                    <FactoryScene3D
                      layout={activeLayout}
                      visibleBuildings={visibleBuildings}
                      visibleSplines={visibleSplines}
                      visibleLifts={visibleLifts}
                      visibleFloors={visibleFloors}
                      colorMode={colorMode3D}
                      labelMode={labelMode3D}
                      labelScale={labelScale3D}
                      floorRange={floorRange3D}
                      elevationBounds={elevationBounds}
                      showFlowAnimation={showFlowAnimation}
                      showFloorSlabs={showFloorSlabs3D}
                      showStageLabels={showStageLabels3D}
                      showStationLabels={showStationLabels3D}
                      showSplitterTags={showSplitterTags3D}
                      highlightSets={highlightSets}
                      selectedEntity={selectedEntity3D}
                      onSelectEntity={(entity) => {
                        setSelectedEntity3D(entity);
                        if (entity) setSelectedBoundaryCapId(null);
                      }}
                      selectedBoundaryCapId={selectedBoundaryCapId}
                      onSelectBoundaryCap={(capId) => {
                        setSelectedBoundaryCapId(capId);
                        if (capId) setSelectedEntity3D(null);
                      }}
                      hoveredTrainId={hoveredTrainId3D}
                      onHoverTrain={setHoveredTrainId3D}
                      onSelectTrain={(trainId) => {
                        setHoveredTrainId3D(null);
                        setSelectedTrainId(trainId);
                        closeFactory3D();
                        setActiveView('trains');
                      }}
                      cameraPreset={cameraPreset3D}
                      cameraPresetNonce={cameraPresetNonce}
                      activeOverlay={activeFixOverlay}
                      overlayCameraTarget={overlayCameraTarget}
                      onContextLost={() =>
                        setWebglFallbackReason(
                          '3D view lost connection to graphics hardware. Switch to 2D Flow or reload the page.',
                        )
                      }
                    />
                  </SceneErrorBoundary>

                  {/* Top-Left HUD: Floor / Z-Slice slider (hidden in Focus Mode so it never collides with FixChecklistHUD) */}
                  {floors.length > 0 && !activeFixOverlay && (
                    <div className="pointer-events-auto absolute left-4 top-4 z-[45]">
                      <DualThumbFloorSlider
                        floors={floors}
                        range={floorRange3D}
                        onChange={setFloorRange3D}
                      />
                    </div>
                  )}

                  {/* Bottom-Left HUD: Diagnostic Fix Checklist OR Standard Color Legend */}
                  {activeFixOverlay && activeLayout ? (
                    <FixChecklistHUD
                      overlay={activeFixOverlay}
                      overlayIndex={activeFixOverlayIndex}
                      overlayCount={fixOverlays.length}
                      collapsed={checklistCollapsed}
                      activeStepNumber={activeStepNumber}
                      onToggleCollapse={() => setChecklistCollapsed((v) => !v)}
                      onSelectStep={handleSelectFixStep}
                      onSelectHop={handleSelectFixHop}
                      onFrameWholeFix={() => {
                        setActiveStepNumber(null);
                        frameOverlayWhole(activeFixOverlay, activeLayout);
                      }}
                      onPrevOverlay={handlePrevFixOverlay}
                      onNextOverlay={handleNextFixOverlay}
                      onExitFocus={handleExitFixFocus}
                    />
                  ) : (
                    <div className="cad-panel pointer-events-auto absolute bottom-4 left-4 z-[45] max-w-xs rounded-lg px-3 py-2.5 shadow-xl">
                      <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-slate-400">
                        {colorMode3D === 'health'
                          ? 'Building Health Legend'
                          : 'Machine Category Legend'}
                      </div>
                      {colorMode3D === 'health' ? (
                        <div className="grid grid-cols-2 gap-x-3 gap-y-1 font-mono text-[11px]">
                          {Object.values(HEALTH_3D_COLORS).map((spec) => (
                            <div key={spec.key} className="flex items-center gap-1.5">
                              <span
                                className="h-2.5 w-2.5 shrink-0 rounded-sm"
                                style={{ backgroundColor: spec.hex }}
                              />
                              <span className="truncate text-slate-200">{spec.label}</span>
                              {spec.inferred && (
                                <span className="text-[11px] text-cyan-300">(est.)</span>
                              )}
                            </div>
                          ))}
                        </div>
                      ) : (
                        <div className="grid grid-cols-2 gap-x-3 gap-y-1 font-mono text-[11px]">
                          {activeCategories.map((spec) => (
                            <div key={spec.key} className="flex items-center gap-1.5">
                              <span
                                className="h-2.5 w-2.5 shrink-0 rounded-sm"
                                style={{ backgroundColor: spec.hex }}
                              />
                              <span className="truncate text-slate-200">{spec.label}</span>
                            </div>
                          ))}
                        </div>
                      )}
                      <div className="mt-2 border-t border-[#1e2a3d] pt-1.5 font-mono text-[11px] text-slate-400">
                        Left-drag orbit, right-drag pan, scroll zoom, click machine or belt to inspect.
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Click-to-Inspect Side Panel */}
            {activeLayout &&
              (selectedBuilding ||
                selectedSpline ||
                selectedLift ||
                selectedBoundaryCap) && (
                <InspectorSidePanel
                  building={selectedBuilding}
                  machineDetail={selectedMachineDetail}
                  spline={selectedSpline}
                  lift={selectedLift}
                  boundaryCap={selectedBoundaryCap}
                  layout={activeLayout}
                  highlightedItemClass={highlightedItemClass}
                  onHighlightItem={setHighlightedItemClass}
                  onClose={() => {
                    setSelectedEntity3D(null);
                    setSelectedBoundaryCapId(null);
                  }}
                />
              )}
          </>
        )}
      </div>
    </div>
  );
}

export default Factory3DModal;
