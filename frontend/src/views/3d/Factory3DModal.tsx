import {
  Component,
  useEffect,
  useMemo,
  useState,
  type ErrorInfo,
  type ReactNode,
} from 'react';
import {
  AlertTriangle,
  ArrowUpDown,
  Box,
  Compass,
  Crosshair,
  Eye,
  EyeOff,
  GitBranch,
  Layers,
  Palette,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Tag,
  X,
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
import { FactoryScene3D } from './FactoryScene3D';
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

function InspectorSidePanel({
  building,
  machineDetail,
  spline,
  lift,
  layout,
  highlightedItemClass,
  onHighlightItem,
  onClose,
}: {
  building: BuildingInstance3D | null;
  machineDetail: MachineDetail | null;
  spline: SplineFlow3D | null;
  lift: LiftFlow3D | null;
  layout: FactoryLayout3D;
  highlightedItemClass: string | null;
  onHighlightItem: (itemClass: string | null) => void;
  onClose: () => void;
}) {
  if (!building && !spline && !lift) return null;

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
                : 'Conveyor Lift'}
          </div>
          <h3 className="truncate text-sm font-semibold text-slate-100">
            {building
              ? building.building_name
              : spline
                ? `${spline.kind === 'pipe' ? 'Pipeline' : 'Conveyor Belt'} Mk.${spline.tier}`
                : `Conveyor Lift Mk.${lift?.tier ?? 1}`}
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
              {building.health_status === 'unpowered' && (
                <InferredBadge
                  label="unpowered inferred"
                  title="Inferred from power circuit balance rather than a saved runtime flag."
                />
              )}
              {(building.inferred_flags ?? []).map((flag) => (
                <InferredBadge key={flag} label={flag} />
              ))}
            </div>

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
                    <InferredBadge label="est" />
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
                    {machineDetail ? 'Empty input buffer' : 'Inventory telemetry unavailable'}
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
                    {machineDetail ? 'Empty output buffer' : 'Inventory telemetry unavailable'}
                  </div>
                )}
              </div>
            </div>

            <div className="cad-surface space-y-1 rounded p-2.5 font-mono text-[11px] text-slate-400">
              {archetypeLabel && (
                <div className="flex justify-between gap-2">
                  <span>Archetype</span>
                  <span className="truncate text-right text-sky-300">{archetypeLabel}</span>
                </div>
              )}
              <div className="flex justify-between">
                <span>Floor Index</span>
                <span className="text-slate-200">Floor {building.floor_index + 1}</span>
              </div>
              <div className="flex justify-between">
                <span>Dimensions</span>
                <span className="cad-num text-slate-200">
                  {formatNumber(building.size_m[0], 1)} x {formatNumber(building.size_m[2], 1)} x{' '}
                  {formatNumber(building.size_m[1], 1)}m
                </span>
              </div>
              <div className="flex justify-between">
                <span>World Pos</span>
                <span className="cad-num text-slate-200">
                  {Math.round(layout.origin_m.x + building.pos_m[0])},{' '}
                  {Math.round(layout.origin_m.y + building.pos_m[2])}m (Z{' '}
                  {Math.round(layout.origin_m.z + building.pos_m[1])}m)
                </span>
              </div>
              <div className="truncate pt-1 text-[11px] text-slate-500" title={building.actor_id}>
                {building.actor_id}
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
              {spline.inferred && <InferredBadge label="item traced" />}
            </div>

            <div className="cad-surface space-y-2 rounded p-3">
              <div className="font-mono text-[11px] uppercase text-slate-400">
                Traced Material
              </div>
              <div className="flex items-center gap-2">
                <span
                  className="h-3 w-3 shrink-0 rounded-full"
                  style={{ backgroundColor: spline.traced_color || '#64748b' }}
                />
                <span className="text-sm font-semibold text-slate-100">
                  {spline.traced_item_name ?? 'Untraced / Empty'}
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
              <div className="cad-surface rounded p-2.5">
                <div className="text-[11px] uppercase text-slate-400">Spline Length</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-slate-200">
                  {formatNumber(estimateSplineLength(spline.control_points), 1)}m
                </div>
              </div>
            </div>

            <div className="cad-surface space-y-1 rounded p-2.5 font-mono text-[11px] text-slate-400">
              <div className="flex justify-between">
                <span>Class</span>
                <span className="truncate text-slate-200">{spline.building_class}</span>
              </div>
              <div className="flex justify-between">
                <span>Control Points</span>
                <span className="cad-num text-slate-200">{spline.control_points.length}</span>
              </div>
              <div className="truncate pt-1 text-[11px] text-slate-500" title={spline.actor_id}>
                {spline.actor_id}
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
              {lift.inferred && <InferredBadge label="item traced" />}
            </div>

            <div className="cad-surface space-y-2 rounded p-3">
              <div className="font-mono text-[11px] uppercase text-slate-400">
                Traced Material
              </div>
              <div className="flex items-center gap-2">
                <span
                  className="h-3 w-3 shrink-0 rounded-full"
                  style={{ backgroundColor: lift.traced_color || '#64748b' }}
                />
                <span className="text-sm font-semibold text-slate-100">
                  {lift.traced_item_name ?? 'Untraced / Empty'}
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
              <div className="cad-surface rounded p-2.5">
                <div className="text-[11px] uppercase text-slate-400">Vertical Span</div>
                <div className="cad-num mt-0.5 text-sm font-semibold text-slate-200">
                  <ArrowUpDown className="mr-1 inline h-3 w-3 text-sky-400" />
                  {formatNumber(Math.abs(lift.top_m[1] - lift.bottom_m[1]), 1)}m
                </div>
              </div>
            </div>

            <div className="cad-surface space-y-1 rounded p-2.5 font-mono text-[11px] text-slate-400">
              <div className="flex justify-between">
                <span>Class</span>
                <span className="truncate text-slate-200">{lift.building_class}</span>
              </div>
              <div className="truncate pt-1 text-[11px] text-slate-500" title={lift.actor_id}>
                {lift.actor_id}
              </div>
            </div>
          </>
        )}
      </div>
    </aside>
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
  const cameraPreset3D = useAppStore((s) => s.cameraPreset3D);
  const cameraPresetNonce = useAppStore((s) => s.cameraPresetNonce);
  const triggerCameraPreset3D = useAppStore((s) => s.triggerCameraPreset3D);

  const [layout, setLayout] = useState<FactoryLayout3D | null>(null);
  const [detail, setDetail] = useState<FactoryDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [webglFallbackReason, setWebglFallbackReason] = useState<string | null>(() => {
    const check = detectWebGLSupport();
    return check.supported ? null : check.reason ?? 'WebGL unavailable.';
  });

  // Close on Escape key
  useEffect(() => {
    if (!factoryId) return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === 'Escape') {
        closeFactory3D();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [factoryId, closeFactory3D]);

  // Reset stale factory state immediately whenever factoryId changes
  useEffect(() => {
    setLayout(null);
    setDetail(null);
    setError(null);
    setFloorRange3D(null);
    setSelectedEntity3D(null);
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

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col bg-[#060a10]/95 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Factory 3D Spatial Deep-Dive"
    >
      {/* Top CAD Header Bar */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1e2a3d] bg-[#0b1019] px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded border border-amber-500/45 bg-amber-500/10 text-amber-400">
            <Box className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="truncate text-sm font-semibold text-slate-100">
                {activeLayout?.factory_name ?? activeDetail?.name ?? factoryId}
              </h2>
              {activeDetail && <HealthBadge status={activeDetail.health_status} compact />}
            </div>
            <div className="flex flex-wrap items-center gap-x-3 font-mono text-[11px] text-slate-400">
              <span className="cad-num">
                {visibleBuildings.length} / {activeLayout?.instances?.length ?? 0} buildings
              </span>
              <span className="cad-num">
                {visibleSplines.length} belts/pipes, {visibleLifts.length} lifts
              </span>
              {activeDetail && (
                <>
                  <span className="cad-num text-emerald-300">
                    Eff {formatNumber(activeDetail.avg_efficiency, 1)}%
                  </span>
                  <span className="cad-num text-sky-300">{formatMw(activeDetail.power_mw)}</span>
                </>
              )}
              {activeLayout && (
                <span className="cad-num text-slate-500">
                  Origin ({Math.round(activeLayout.origin_m.x)}, {Math.round(activeLayout.origin_m.y)},{' '}
                  {Math.round(activeLayout.origin_m.z)}m)
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Center Mode Switcher: 3D Spatial vs 2D Logical Flow */}
        <div className="flex items-center gap-2">
          <div className="flex rounded-md border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-xs">
            <button
              type="button"
              onClick={() => setInspectMode('3d')}
              className={`flex items-center gap-1.5 rounded px-3 py-1 transition ${
                inspectMode === '3d'
                  ? 'bg-amber-500/20 text-amber-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              <Layers className="h-3.5 w-3.5" />
              3D Spatial
            </button>
            <button
              type="button"
              onClick={() => setInspectMode('flow2d')}
              className={`flex items-center gap-1.5 rounded px-3 py-1 transition ${
                inspectMode === 'flow2d'
                  ? 'bg-amber-500/20 text-amber-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              <GitBranch className="h-3.5 w-3.5" />
              2D Logical Flow
            </button>
          </div>
        </div>

        {/* Right Controls (3D tools + Close) */}
        <div className="flex flex-wrap items-center gap-2">
          {inspectMode === '3d' && (
            <>
              {/* Progressive-Disclosure Labels Mode Toggle */}
              <div className="flex items-center rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                <span className="flex items-center gap-1 px-1.5 text-[10px] text-slate-400">
                  <Tag className="h-3 w-3 text-sky-400" />
                  Labels:
                </span>
                <button
                  type="button"
                  onClick={() => setLabelMode3D('stations_rows')}
                  className={`rounded px-2 py-1 transition ${
                    labelMode3D === 'stations_rows'
                      ? 'bg-sky-500/20 text-sky-200'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                  title="Show station signboards, bay callouts, and recipe bank summaries"
                >
                  Stations + Rows
                </button>
                <button
                  type="button"
                  onClick={() => setLabelMode3D('problems_only')}
                  className={`rounded px-2 py-1 transition ${
                    labelMode3D === 'problems_only'
                      ? 'bg-rose-500/20 text-rose-200'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                  title="Show badges only on starving, back-pressured, or unpowered machines"
                >
                  Problems Only
                </button>
                <button
                  type="button"
                  onClick={() => setLabelMode3D('off')}
                  className={`rounded px-2 py-1 transition ${
                    labelMode3D === 'off'
                      ? 'bg-slate-600/30 text-slate-100'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                  title="Hide 3D floating labels (keeps WebGL accents, bay arrows, and fill bars)"
                >
                  Off
                </button>
              </div>

              {/* 3D Floating Label Text Size Toggle */}
              {labelMode3D !== 'off' && (
                <div className="flex items-center rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                  <span className="px-1.5 text-[11px] text-slate-400">Text:</span>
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
                      className={`rounded px-2 py-1 transition ${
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
              )}

              {/* Color Mode Toggle */}
              <div className="flex items-center rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
                <button
                  type="button"
                  onClick={() => setColorMode3D('health')}
                  className={`flex items-center gap-1 rounded px-2 py-1 transition ${
                    colorMode3D === 'health'
                      ? 'bg-emerald-500/20 text-emerald-300'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                  title="Color buildings by health status"
                >
                  <Palette className="h-3 w-3" />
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
                  title="Color buildings by machine category"
                >
                  Category
                </button>
              </div>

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
                  title="Isometric CAD camera"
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

              {/* Flow Animation & Floor Slabs Toggles */}
              <button
                type="button"
                onClick={() => setShowFlowAnimation(!showFlowAnimation)}
                className={`flex items-center gap-1 rounded border px-2 py-1 font-mono text-[11px] transition ${
                  showFlowAnimation
                    ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                    : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                }`}
                title="Toggle animated flow pulses"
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
                className={`flex items-center gap-1 rounded border px-2 py-1 font-mono text-[11px] transition ${
                  showFloorSlabs3D
                    ? 'border-sky-500/40 bg-sky-500/10 text-sky-300'
                    : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                }`}
                title="Toggle translucent floor slabs"
              >
                {showFloorSlabs3D ? (
                  <Eye className="h-3 w-3" />
                ) : (
                  <EyeOff className="h-3 w-3" />
                )}
                Floors
              </button>
            </>
          )}

          <button
            type="button"
            onClick={closeFactory3D}
            className="rounded border border-[#1e2a3d] bg-[#101724] p-1.5 text-slate-300 hover:border-slate-500 hover:text-white"
            aria-label="Close factory 3D modal"
            title="Close (Esc)"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </header>

      {/* Item Path Highlighter Strip (3D Mode) */}
      {inspectMode === '3d' && activeLayout && itemChips.length > 0 && (
        <div className="flex items-center gap-2 overflow-x-auto border-b border-[#1e2a3d] bg-[#090e17] px-4 py-2">
          <div className="flex shrink-0 items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-400">
            <Sparkles className="h-3.5 w-3.5 text-amber-400" />
            <span>Item Path Highlighter:</span>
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
                    Loading 3D spatial layout and traced splines...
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
                      highlightSets={highlightSets}
                      selectedEntity={selectedEntity3D}
                      onSelectEntity={setSelectedEntity3D}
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
                      onContextLost={() =>
                        setWebglFallbackReason(
                          'WebGL GPU context was lost. Switch to 2D Logical Flow or reload the page.',
                        )
                      }
                    />
                  </SceneErrorBoundary>

                  {/* Top-Left HUD: Floor / Z-Slice dual-thumb range slider */}
                  {floors.length > 0 && (
                    <div className="pointer-events-auto absolute left-4 top-4 z-[45]">
                      <DualThumbFloorSlider
                        floors={floors}
                        range={floorRange3D}
                        onChange={setFloorRange3D}
                      />
                    </div>
                  )}

                  {/* Bottom-Left HUD: Color Legend */}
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
                              <span className="text-[11px] text-cyan-300">(inf)</span>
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
                </>
              )}
            </div>

            {/* Click-to-Inspect Side Panel */}
            {activeLayout && (selectedBuilding || selectedSpline || selectedLift) && (
              <InspectorSidePanel
                building={selectedBuilding}
                machineDetail={selectedMachineDetail}
                spline={selectedSpline}
                lift={selectedLift}
                layout={activeLayout}
                highlightedItemClass={highlightedItemClass}
                onHighlightItem={setHighlightedItemClass}
                onClose={() => setSelectedEntity3D(null)}
              />
            )}
          </>
        )}
      </div>
    </div>
  );
}

export default Factory3DModal;
