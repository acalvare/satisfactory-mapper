import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Box,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Cpu,
  Droplets,
  Flame,
  GitBranch,
  Link2,
  MapPin,
  Pickaxe,
  Plus,
  RefreshCw,
  Save,
  Search,
  Share2,
  Sliders,
  Sparkles,
  TrainFront,
  Unlink,
  Wrench,
  X,
} from 'lucide-react';
import {
  api,
  getStoredApiKey,
  type AttachedStationItem,
  type FactoryDetail,
  type FactorySummary,
  type ItemRate,
  type MachineDetail,
  type StationDetail,
} from '../api/client';
import { useAppStore } from '../store';
import {
  FACTORY_DRAWER_DEFAULT_WIDTH,
  FACTORY_DRAWER_MAX_WIDTH,
  FACTORY_DRAWER_MIN_WIDTH,
} from '../store/slices/mapSlice';
import { getViewById } from '../views/registry';
import { Sparkline, type SparklineMarker } from './Sparkline';
import {
  StationPill,
  getStationBayStrip,
  getStationConciseLabel,
  getStationDirection,
  getStationRawName,
  getStationVisitingTrains,
} from './StationPill';
import {
  HealthBadge,
  LegacyBadge,
  SeverityBadge,
  formatMw,
  formatNumber,
  formatRate,
  getEfficiencyBandStyle,
} from './telemetry';

interface RecipeSummaryRow {
  recipe_class?: string;
  recipe_name?: string;
  building_name?: string;
  machine_count?: number;
  avg_efficiency?: number;
}

interface FactoryExtractorDetailLocal {
  actor_id: string;
  building_class: string;
  building_name: string;
  resource_class?: string | null;
  resource_name: string;
  purity: string;
  clock_pct: number;
  live_efficiency: number;
  health_status: string;
  power_mw: number;
  rate_per_min: number;
  rate_inferred: boolean;
  shared_factory_count: number;
  distance_m: number;
  pos_m: { x: number; y: number; z: number };
}

interface FactoryFixOverlayHopLocal {
  actor_id: string;
  hop_index: number;
  recipe_name?: string | null;
  efficiency_pct: number;
  fluid_buffer_m3: number;
}

interface FactoryFixOverlayFuelBudgetLocal {
  max_fuel_per_min: number;
  fuel_item_name: string;
  fuel_per_gen_per_min: number;
  max_supported_gens: number;
  total_built_gens: number;
  main_grid_gens: number;
  starved_main_grid_gens: number;
  isolated_gens: number;
  isolated_burning_gens: number;
  excess_gens: number;
  dismantle_count: number;
  wire_count: number;
  wasted_fuel_per_min: number;
  wasted_capacity_mw: number;
  shared_pipe_network_ids: number[];
  dead_circuit_ids: number[];
}

interface FactoryFixOverlayLocal {
  overlay_id: string;
  kind: 'fluid_sloshing' | 'mk1_pipe_bottleneck' | 'headlift_deficit' | 'isolated_generators';
  severity: 'critical' | 'warning' | 'info';
  title: string;
  summary: string;
  pipe_network_id?: number | null;
  demand_m3_min?: number | null;
  min_cut_cap_m3_min?: number | null;
  machine_hops?: FactoryFixOverlayHopLocal[];
  fuel_budget?: FactoryFixOverlayFuelBudgetLocal | null;
}

type FactoryDetailWithExtractors = FactoryDetail & {
  extractors?: FactoryExtractorDetailLocal[];
  fix_overlays?: FactoryFixOverlayLocal[];
};

interface FixProofMetric {
  label: string;
  before_value: string;
  after_value: string;
  delta_text: string;
  unit?: string;
  improved: boolean;
}

interface ResolvedFixProof {
  fingerprint: string;
  code: string;
  category: string;
  severity: 'critical' | 'warning' | 'info';
  title: string;
  related_factory_id?: string | null;
  factory_name?: string | null;
  last_seen_snapshot_id: number;
  resolved_at_snapshot_id: number;
  last_seen_timestamp: string;
  resolved_at_timestamp: string;
  play_duration_delta_sec: number;
  metrics: FixProofMetric[];
}

interface TopologyEditEvent {
  factory_id: string;
  factory_name: string;
  before_snapshot_id: number;
  after_snapshot_id: number;
  detected_at_timestamp: string;
  play_duration_delta_sec: number;
  change_summary: string;
  machine_delta: number;
  pipe_delta: number;
  generator_delta: number;
  circuits_changed: boolean;
  impact_metrics: FixProofMetric[];
}

interface FactoryHistoryOutputPoint {
  item_class: string;
  item_name: string;
  live_per_min: number;
  max_per_min: number;
}

interface FactoryHistoryPoint {
  snapshot_id: number;
  save_timestamp: string;
  play_duration_sec: number;
  avg_efficiency: number;
  active_machines: number;
  machine_count: number;
  power_mw: number;
  health_status: string;
  outputs: FactoryHistoryOutputPoint[];
  edit_detected: boolean;
  edit_summary?: string | null;
}

interface FactoryRollingDelta {
  window_label: string;
  baseline_snapshot_id: number;
  play_duration_delta_sec: number;
  efficiency_before: number;
  efficiency_after: number;
  efficiency_delta: number;
  power_delta_mw: number;
  output_deltas: FixProofMetric[];
}

type FactoryStabilityLabel =
  | 'steady'
  | 'oscillating'
  | 'batch_wave'
  | 'recovering'
  | 'degrading';

const VALID_FACTORY_STABILITY_LABELS: ReadonlySet<string> = new Set([
  'steady',
  'oscillating',
  'batch_wave',
  'recovering',
  'degrading',
]);

interface FactoryHistoryResponse {
  factory_id: string;
  factory_name: string;
  snapshot_count: number;
  points: FactoryHistoryPoint[];
  rolling_deltas: FactoryRollingDelta[];
  last_edit_event?: TopologyEditEvent | null;
  recent_fixes: ResolvedFixProof[];
  efficiency_min?: number | null;
  efficiency_max?: number | null;
  stability_label?: FactoryStabilityLabel | null;
}

function formatElapsedPlaytime(deltaSec: number): string {
  const safe = Math.max(0, Math.round(Number.isFinite(deltaSec) ? deltaSec : 0));
  if (safe < 60) return '<1m ago';
  const totalMins = Math.round(safe / 60);
  if (totalMins < 60) return `~${totalMins}m ago`;
  const hrs = Math.floor(totalMins / 60);
  const mins = totalMins % 60;
  return mins > 0 ? `~${hrs}h ${mins}m ago` : `~${hrs}h ago`;
}

function formatShortSnapshotLabel(pt: FactoryHistoryPoint): string {
  const d = new Date(pt.save_timestamp);
  if (Number.isNaN(d.getTime())) return `#${pt.snapshot_id}`;
  const timeStr = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  return `#${pt.snapshot_id} (${timeStr})`;
}

async function fetchFactoryHistory(
  factoryId: string,
  signal?: AbortSignal,
): Promise<FactoryHistoryResponse | null> {
  try {
    const headers: Record<string, string> = { Accept: 'application/json' };
    const apiKey = getStoredApiKey().trim();
    if (apiKey) headers['X-API-Key'] = apiKey;
    const res = await fetch(
      `/api/factories/${encodeURIComponent(factoryId)}/history?limit=24`,
      { headers, signal },
    );
    if (!res.ok) return null;
    const payload = (await res.json()) as Partial<FactoryHistoryResponse>;
    const rawStability =
      typeof payload.stability_label === 'string' &&
      VALID_FACTORY_STABILITY_LABELS.has(payload.stability_label)
        ? (payload.stability_label as FactoryStabilityLabel)
        : null;
    return {
      factory_id: payload.factory_id ?? factoryId,
      factory_name: payload.factory_name ?? factoryId,
      snapshot_count: typeof payload.snapshot_count === 'number' ? payload.snapshot_count : 0,
      points: Array.isArray(payload.points) ? payload.points : [],
      rolling_deltas: Array.isArray(payload.rolling_deltas) ? payload.rolling_deltas : [],
      last_edit_event: payload.last_edit_event ?? null,
      recent_fixes: Array.isArray(payload.recent_fixes) ? payload.recent_fixes : [],
      efficiency_min:
        typeof payload.efficiency_min === 'number' && Number.isFinite(payload.efficiency_min)
          ? payload.efficiency_min
          : null,
      efficiency_max:
        typeof payload.efficiency_max === 'number' && Number.isFinite(payload.efficiency_max)
          ? payload.efficiency_max
          : null,
      stability_label: rawStability,
    };
  } catch {
    return null;
  }
}

function getOverlayHeatPillClass(effPct: number): string {
  if (effPct >= 95) {
    return 'border-emerald-500/50 bg-emerald-500/20 text-emerald-200';
  }
  if (effPct >= 85) {
    return 'border-lime-400/50 bg-lime-500/20 text-lime-200';
  }
  if (effPct >= 75) {
    return 'border-amber-400/50 bg-amber-500/20 text-amber-200';
  }
  if (effPct >= 45) {
    return 'border-orange-500/55 bg-orange-500/20 text-orange-200';
  }
  return 'border-rose-500/60 bg-rose-500/25 text-rose-100';
}

function getOverlayKindLabel(kind: FactoryFixOverlayLocal['kind']): string {
  switch (kind) {
    case 'fluid_sloshing':
      return 'Fluid Sloshing';
    case 'mk1_pipe_bottleneck':
      return 'Mk.1 Bottleneck';
    case 'headlift_deficit':
      return 'Headlift Deficit';
    case 'isolated_generators':
      return 'Dead-Circuit Gens';
  }
}

interface ExtractorResourceGroup {
  resourceName: string;
  isFluid: boolean;
  unit: 'items/min' | 'm3/min';
  totalRate: number;
  totalPowerMw: number;
  hasInferred: boolean;
  units: FactoryExtractorDetailLocal[];
}

function isFluidExtractorDetail(ext: FactoryExtractorDetailLocal): boolean {
  const hay = `${ext.resource_class ?? ''} ${ext.resource_name} ${ext.building_class} ${ext.building_name}`;
  return /water|crude oil|liquid ?oil|nitrogen|fluid|oilpump|waterpump|fracking|oil extractor|water extractor|resource well/i.test(
    hay,
  );
}

function formatPurityLabel(purity: string | undefined | null): string | null {
  if (!purity) return null;
  const clean = purity.trim().toLowerCase();
  if (!clean || clean === 'unknown' || clean === 'unmapped') return null;
  return clean.charAt(0).toUpperCase() + clean.slice(1);
}

function humanizeAlertCode(code: string): string {
  const known: Record<string, string> = {
    MACHINE_STARVING: 'Starving',
    MACHINE_BACK_PRESSURED: 'Backed Up',
    MACHINE_UNPOWERED: 'Unpowered',
    MACHINE_NO_RECIPE: 'No Recipe',
    MACHINE_IDLE: 'Idle',
    GENERATOR_ISOLATED_BURNING_FUEL: 'Wasting Fuel',
    FLUID_MANIFOLD_SLOSHING: 'Fluid Sloshing',
    MK1_PIPE_BOTTLENECK: 'Mk.1 Pipe Bottleneck',
    HEADLIFT_DEFICIT: 'Headlift Deficit',
    POWER_DEFICIT: 'Power Deficit',
    POWER_GRID_TRIPPED: 'Fuse Tripped',
    TRAIN_STALLED: 'Train Stalled',
    TRAIN_DERAILED: 'Train Derailed',
    STATION_DIRECTION_MISMATCH: 'Station Mode Mismatch',
  };
  const upper = code.trim().toUpperCase();
  if (known[upper]) return known[upper];
  const stripped = upper.replace(/^(MACHINE|GENERATOR|FACTORY|POWER)_/, '');
  return stripped
    .split('_')
    .filter(Boolean)
    .map((w) => w.charAt(0) + w.slice(1).toLowerCase())
    .join(' ');
}

function QuietEstimateHint({
  label = '~est.',
  title = 'Estimated from machine recipes and save data.',
}: {
  label?: string;
  title?: string;
}) {
  return (
    <span
      className="shrink-0 cursor-help font-mono text-[10px] text-slate-500 transition hover:text-slate-300"
      title={title}
    >
      {label}
    </span>
  );
}

function FlowList({
  title,
  items,
  tone,
}: {
  title: string;
  items: ItemRate[];
  tone: 'output' | 'input';
}) {
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-wider text-slate-400">
        <span>{title}</span>
        <span>Live / Max</span>
      </div>
      {items.length === 0 ? (
        <div className="rounded border border-dashed border-[#1e2a3d] px-2.5 py-2 font-mono text-[11px] text-slate-500">
          {tone === 'output' ? 'No external outputs detected' : 'No external inputs detected'}
        </div>
      ) : (
        <div className="space-y-1">
          {items.map((item) => (
            <div
              key={`${title}-${item.item_class}`}
              className="cad-surface flex min-w-0 items-center justify-between gap-2 rounded px-2.5 py-1.5"
            >
              <div className="flex min-w-0 flex-1 items-center gap-1.5">
                <span
                  className="h-2.5 w-2.5 shrink-0 rounded-sm"
                  style={{ backgroundColor: item.color }}
                />
                <span
                  className="truncate text-xs text-slate-200"
                  title={item.display_name}
                >
                  {item.display_name}
                </span>
                {item.inferred && (
                  <QuietEstimateHint title="Estimated from machine recipes and clock speeds" />
                )}
              </div>
              <div className="cad-num shrink-0 whitespace-nowrap text-[11px]">
                <span className={tone === 'output' ? 'text-emerald-300' : 'text-sky-300'}>
                  {formatRate(item.rate_per_min, item.unit)}
                </span>
                {item.max_rate_per_min !== null && item.max_rate_per_min !== undefined && (
                  <span className="text-slate-500">
                    {' '}
                    / {formatNumber(item.max_rate_per_min, 1)}
                  </span>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function MachineRow({ machine }: { machine: MachineDetail }) {
  const inferredNotes: string[] = [];
  if (machine.power_source === 'formula_inferred') {
    inferredNotes.push('Power draw estimated from clock speed');
  }
  for (const flag of machine.inferred_flags ?? []) {
    inferredNotes.push(flag);
  }
  return (
    <div className="cad-surface space-y-1.5 rounded p-2.5 text-xs">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="truncate font-medium text-slate-200">{machine.building_name}</div>
          <div className="truncate font-mono text-[10px] text-slate-400">
            {machine.recipe_name ?? 'No recipe selected'}
          </div>
        </div>
        <div className="shrink-0">
          <HealthBadge status={machine.health_status} compact />
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[10px] text-slate-400">
        <span className="cad-num">Eff {formatNumber(machine.efficiency_5m, 1)}%</span>
        <span className="cad-num">Clock {formatNumber(machine.clock_pct, 0)}%</span>
        {machine.somersloop_count > 0 && (
          <span className="text-purple-300">Sloops x{machine.somersloop_count}</span>
        )}
        <span className="cad-num text-sky-300">{formatMw(machine.power_mw)}</span>
        {inferredNotes.length > 0 && (
          <QuietEstimateHint title={`Estimated values: ${inferredNotes.join(', ')}`} />
        )}
      </div>
    </div>
  );
}

const factoryDisplayNameCache = new Map<string, string>();

export function cacheFactoryDisplayNames(
  factories: Array<{ factory_id: string; name: string }>,
): void {
  for (const fac of factories) {
    if (fac.factory_id && fac.name) {
      factoryDisplayNameCache.set(fac.factory_id, fac.name);
    }
  }
}

function humanizeFactorySlug(slug: string): string {
  const cleaned = slug
    .replace(/^fac[-_]/i, '')
    .replace(/[-_]+/g, ' ')
    .trim();
  if (!cleaned) return 'Factory';
  return cleaned
    .split(/\s+/)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

export function FactoryDrawer() {
  const selectedFactoryId = useAppStore((s) => s.selectedFactoryId);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const openFactory3D = useAppStore((s) => s.openFactory3D);
  const open3DWithFixOverlay = useAppStore((s) => s.open3DWithFixOverlay);
  const setAlertDrawerOpen = useAppStore((s) => s.setAlertDrawerOpen);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);
  const factoryDrawerWidth = useAppStore((s) => s.factoryDrawerWidth);
  const setFactoryDrawerWidth = useAppStore((s) => s.setFactoryDrawerWidth);

  const [viewportW, setViewportW] = useState<number>(() =>
    typeof window !== 'undefined' ? window.innerWidth : 1280,
  );
  const [isResizing, setIsResizing] = useState(false);
  const resizeDragRef = useRef<{
    pointerId: number;
    startX: number;
    startWidth: number;
  } | null>(null);

  useEffect(() => {
    const onResize = () => setViewportW(window.innerWidth);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  const [detail, setDetail] = useState<FactoryDetail | null>(null);
  const [factoryHistory, setFactoryHistory] = useState<FactoryHistoryResponse | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [selectedDeltaIdx, setSelectedDeltaIdx] = useState(0);
  const [allFactories, setAllFactories] = useState<FactorySummary[]>([]);
  const [allStations, setAllStations] = useState<StationDetail[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<'recipes' | 'machines'>('recipes');
  const [collapsedExtractorGroups, setCollapsedExtractorGroups] = useState<Record<string, boolean>>(
    {},
  );
  const [overridesOpen, setOverridesOpen] = useState(true);

  // Rail Terminal attach / detach state
  const [attachPickerOpen, setAttachPickerOpen] = useState(false);
  const [attachSearch, setAttachSearch] = useState('');
  const [stationMutatingId, setStationMutatingId] = useState<string | null>(null);
  const [stationActionError, setStationActionError] = useState<string | null>(null);

  // Override form state
  const [customName, setCustomName] = useState('');
  const [isLegacy, setIsLegacy] = useState(false);
  const [mergedIntoKey, setMergedIntoKey] = useState('');
  const [linkedPlanId, setLinkedPlanId] = useState('');
  const [planFactoryOptions, setPlanFactoryOptions] = useState<
    Array<{ plan_id: string; plan_name: string }>
  >([]);
  const [notes, setNotes] = useState('');
  const [splitActorIdsText, setSplitActorIdsText] = useState('');
  const [saving, setSaving] = useState(false);
  const [removingFromPlan, setRemovingFromPlan] = useState(false);
  const [saveMessage, setSaveMessage] = useState<{ kind: 'ok' | 'err'; text: string } | null>(
    null,
  );

  const [copiedId, setCopiedId] = useState(false);

  useEffect(() => {
    if (!selectedFactoryId) {
      setDetail(null);
      setError(null);
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    setSaveMessage(null);
    setCopiedId(false);
    setCollapsedExtractorGroups({});

    Promise.all([
      api.getFactoryDetail(selectedFactoryId, ctrl.signal),
      api.listFactories({ hide_legacy: false }, ctrl.signal).catch(() => null),
      api.listStations(ctrl.signal).catch(() => null),
      api.getPlanCompare(ctrl.signal).catch(() => null),
    ])
      .then(([facDetail, facList, stList, planCompare]) => {
        if (facDetail.factory_id && facDetail.name) {
          factoryDisplayNameCache.set(facDetail.factory_id, facDetail.name);
        }
        if (facList?.factories) {
          cacheFactoryDisplayNames(facList.factories);
        }
        setDetail(facDetail);
        setAllFactories(facList?.factories ?? []);
        setAllStations(stList?.stations ?? []);
        if (planCompare?.plan_loaded && Array.isArray(planCompare.factories)) {
          setPlanFactoryOptions(
            planCompare.factories.map((pf) => ({
              plan_id: pf.plan_id,
              plan_name: pf.plan_name,
            })),
          );
        } else {
          setPlanFactoryOptions([]);
        }
        setCustomName(facDetail.custom_name ?? facDetail.name ?? '');
        setIsLegacy(facDetail.is_legacy);
        setMergedIntoKey(facDetail.merged_into_key ?? '');
        setLinkedPlanId(facDetail.linked_plan_id ?? '');
        setNotes(facDetail.notes ?? '');
        setSplitActorIdsText('');
        setStationActionError(null);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setError(err instanceof Error ? err.message : 'Failed to load factory details.');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });

    return () => ctrl.abort();
  }, [selectedFactoryId, dataVersion]);

  useEffect(() => {
    if (!selectedFactoryId) {
      setFactoryHistory(null);
      setHistoryLoading(false);
      return;
    }
    const ctrl = new AbortController();
    setHistoryLoading(true);
    setSelectedDeltaIdx(0);
    fetchFactoryHistory(selectedFactoryId, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) {
          setFactoryHistory(res);
        }
      })
      .finally(() => {
        if (!ctrl.signal.aborted) {
          setHistoryLoading(false);
        }
      });
    return () => ctrl.abort();
  }, [selectedFactoryId, dataVersion]);

  const stationsById = useMemo(() => {
    const map = new Map<string, StationDetail>();
    for (const st of allStations) {
      map.set(st.station_id, st);
    }
    return map;
  }, [allStations]);

  const attachedStations = useMemo<AttachedStationItem[]>(() => {
    if (!detail) return [];
    if (detail.attached_stations && detail.attached_stations.length > 0) {
      return detail.attached_stations.map((st) => {
        const full = stationsById.get(st.station_id);
        return full ? { ...full, ...st } : st;
      });
    }
    // Fallback if backend did not populate attached_stations yet
    const byParent = allStations.filter((st) => st.parent_factory_id === detail.factory_id);
    if (byParent.length > 0) return byParent;
    return [];
  }, [detail, allStations, stationsById]);

  const attachedStationIdSet = useMemo(
    () => new Set(attachedStations.map((st) => st.station_id)),
    [attachedStations],
  );

  const groupedAttachedStations = useMemo(() => {
    const imports: AttachedStationItem[] = [];
    const exports: AttachedStationItem[] = [];
    const other: AttachedStationItem[] = [];
    for (const st of attachedStations) {
      const dir = getStationDirection(st);
      if (dir === 'import') imports.push(st);
      else if (dir === 'export') exports.push(st);
      else other.push(st);
    }
    return { imports, exports, other };
  }, [attachedStations]);

  const extractors = useMemo<FactoryExtractorDetailLocal[]>(() => {
    const raw = (detail as FactoryDetailWithExtractors | null)?.extractors;
    return Array.isArray(raw) ? raw : [];
  }, [detail]);

  const fixOverlays = useMemo<FactoryFixOverlayLocal[]>(() => {
    const raw = (detail as FactoryDetailWithExtractors | null)?.fix_overlays;
    return Array.isArray(raw) ? raw : [];
  }, [detail]);

  const historySeries = useMemo(() => {
    const pts = [...(factoryHistory?.points ?? [])].sort(
      (a, b) => a.snapshot_id - b.snapshot_id,
    );
    const labels = pts.map((pt) => formatShortSnapshotLabel(pt));
    const efficiencyValues = pts.map((pt) => pt.avg_efficiency);
    const editMarkers: SparklineMarker[] = [];
    pts.forEach((pt, index) => {
      if (pt.edit_detected) {
        editMarkers.push({
          index,
          label: pt.edit_summary || 'Build edit detected',
          color: '#f59e0b',
        });
      }
    });

    // Pick primary output item from latest point (highest live_per_min, then max_per_min)
    let primaryOutputClass: string | null = null;
    let primaryOutputName = 'Primary Output';
    const latestPt = pts.length > 0 ? pts[pts.length - 1] : null;
    const candidateOutputs = latestPt?.outputs ?? [];
    if (candidateOutputs.length > 0) {
      const sorted = [...candidateOutputs].sort((a, b) => {
        if (Math.abs(b.live_per_min - a.live_per_min) > 0.01) {
          return b.live_per_min - a.live_per_min;
        }
        return b.max_per_min - a.max_per_min;
      });
      primaryOutputClass = sorted[0].item_class;
      primaryOutputName = sorted[0].item_name || sorted[0].item_class;
    } else {
      for (let i = pts.length - 1; i >= 0; i--) {
        if (pts[i].outputs && pts[i].outputs.length > 0) {
          primaryOutputClass = pts[i].outputs[0].item_class;
          primaryOutputName = pts[i].outputs[0].item_name || pts[i].outputs[0].item_class;
          break;
        }
      }
    }

    const primaryOutputValues = primaryOutputClass
      ? pts.map((pt) => {
          const match = (pt.outputs ?? []).find((o) => o.item_class === primaryOutputClass);
          return match ? match.live_per_min : 0;
        })
      : pts.map((pt) => pt.power_mw);

    return {
      points: pts,
      labels,
      efficiencyValues,
      editMarkers,
      hasOutputSeries: Boolean(primaryOutputClass),
      primaryOutputName,
      primaryOutputValues,
    };
  }, [factoryHistory?.points]);

  const extractorGroups = useMemo<ExtractorResourceGroup[]>(() => {
    if (extractors.length === 0) return [];
    const byRes = new Map<string, FactoryExtractorDetailLocal[]>();
    for (const ext of extractors) {
      const key = ext.resource_name?.trim() || 'Unknown Resource';
      if (!byRes.has(key)) byRes.set(key, []);
      byRes.get(key)!.push(ext);
    }

    const groups: ExtractorResourceGroup[] = [];
    for (const [resourceName, list] of byRes.entries()) {
      const sortedUnits = [...list].sort((a, b) => a.distance_m - b.distance_m);
      const isFluid = sortedUnits.some((u) => isFluidExtractorDetail(u));
      groups.push({
        resourceName,
        isFluid,
        unit: isFluid ? 'm3/min' : 'items/min',
        totalRate: sortedUnits.reduce((acc, u) => acc + (u.rate_per_min || 0), 0),
        totalPowerMw: sortedUnits.reduce((acc, u) => acc + (u.power_mw || 0), 0),
        hasInferred: sortedUnits.some((u) => u.rate_inferred),
        units: sortedUnits,
      });
    }

    return groups.sort((a, b) => {
      if (Math.abs(b.totalRate - a.totalRate) > 0.01) return b.totalRate - a.totalRate;
      return a.resourceName.localeCompare(b.resourceName);
    });
  }, [extractors]);

  const totalExtractorPowerMw = useMemo(
    () => extractors.reduce((acc, ex) => acc + (ex.power_mw || 0), 0),
    [extractors],
  );

  const attachableStations = useMemo(() => {
    const q = attachSearch.trim().toLowerCase();
    const candidates = allStations.filter((st) => !attachedStationIdSet.has(st.station_id));
    const filtered = q
      ? candidates.filter((st) => {
          const bays = getStationBayStrip(st);
          const hay = [
            getStationRawName(st),
            getStationConciseLabel(st),
            st.parent_factory_name ?? '',
            st.station_id,
            ...bays.map((b) => b.item_name ?? ''),
          ]
            .join(' ')
            .toLowerCase();
          return hay.includes(q);
        })
      : candidates;
    // Unassigned stations first, then alphabetical by parent factory / name
    return [...filtered].sort((a, b) => {
      const aUnassigned = !a.parent_factory_id;
      const bUnassigned = !b.parent_factory_id;
      if (aUnassigned !== bUnassigned) return aUnassigned ? -1 : 1;
      const aGroup = a.parent_factory_name ?? '';
      const bGroup = b.parent_factory_name ?? '';
      if (aGroup !== bGroup) return aGroup.localeCompare(bGroup);
      return getStationRawName(a).localeCompare(getStationRawName(b));
    });
  }, [allStations, attachedStationIdSet, attachSearch]);

  if (!selectedFactoryId) return null;

  const handleAttachStation = async (stationId: string) => {
    if (!detail) return;
    setStationMutatingId(stationId);
    setStationActionError(null);
    try {
      await api.overrideStation(stationId, { factory_id: detail.factory_id });
      setAttachPickerOpen(false);
      setAttachSearch('');
      bumpDataVersion();
    } catch (err: unknown) {
      setStationActionError(
        err instanceof Error ? err.message : 'Unable to attach station to factory.',
      );
    } finally {
      setStationMutatingId(null);
    }
  };

  const handleDetachStation = async (stationId: string) => {
    setStationMutatingId(stationId);
    setStationActionError(null);
    try {
      await api.overrideStation(stationId, { factory_id: null });
      bumpDataVersion();
    } catch (err: unknown) {
      setStationActionError(
        err instanceof Error ? err.message : 'Unable to detach station from factory.',
      );
    } finally {
      setStationMutatingId(null);
    }
  };

  const handleJumpToTrain = (trainId: string) => {
    setSelectedTrainId(trainId);
    if (getViewById('trains')) {
      setActiveView('trains');
    }
  };

  const handleSaveOverrides = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail) return;
    setSaving(true);
    setSaveMessage(null);
    try {
      const manualActors = splitActorIdsText
        .split(/[\n,]/)
        .map((s) => s.trim())
        .filter(Boolean);

      const trimmedLinkedPlanId = linkedPlanId.trim();
      const shouldClearLinkedPlan = !trimmedLinkedPlanId && Boolean(detail.linked_plan_id);

      await api.patchFactoryOverride(detail.factory_id, {
        custom_name: customName.trim() || null,
        is_legacy: isLegacy,
        merged_into_key: mergedIntoKey.trim() || null,
        linked_plan_id: trimmedLinkedPlanId || null,
        clear_linked_plan: shouldClearLinkedPlan || undefined,
        notes: notes.trim() || null,
        manual_actor_ids: manualActors.length > 0 ? manualActors : null,
      });
      setSaveMessage({ kind: 'ok', text: 'Factory overrides saved.' });
      bumpDataVersion();
    } catch (err: unknown) {
      setSaveMessage({
        kind: 'err',
        text: err instanceof Error ? err.message : 'Unable to save override.',
      });
    } finally {
      setSaving(false);
    }
  };

  const handleRemoveFromPlan = async () => {
    if (!detail) return;
    setRemovingFromPlan(true);
    setSaveMessage(null);
    try {
      await api.patchFactoryOverride(detail.factory_id, {
        clear_linked_plan: true,
      });
      setLinkedPlanId('');
      setSaveMessage({ kind: 'ok', text: 'Factory unlinked from active plan.' });
      bumpDataVersion();
    } catch (err: unknown) {
      setSaveMessage({
        kind: 'err',
        text: err instanceof Error ? err.message : 'Unable to remove factory from plan.',
      });
    } finally {
      setRemovingFromPlan(false);
    }
  };

  const activeDetail = detail?.factory_id === selectedFactoryId ? detail : null;
  const cachedDisplayName =
    activeDetail?.name ??
    allFactories.find((f) => f.factory_id === selectedFactoryId)?.name ??
    factoryDisplayNameCache.get(selectedFactoryId) ??
    null;
  const headerDisplayName =
    cachedDisplayName ?? (loading ? null : humanizeFactorySlug(selectedFactoryId));

  const recipes = (activeDetail?.recipe_summary ?? []) as RecipeSummaryRow[];
  const machines = activeDetail?.machines ?? [];
  const alerts = activeDetail?.alerts ?? [];
  const outputs = activeDetail?.outputs ?? [];
  const inputs = activeDetail?.inputs ?? [];
  const servingStations = activeDetail?.serving_stations ?? [];
  const mergeCandidates = allFactories.filter((f) => f.factory_id !== activeDetail?.factory_id);
  const effBandStyle = activeDetail
    ? getEfficiencyBandStyle(
        activeDetail.avg_efficiency,
        activeDetail.health_status,
        activeDetail.is_legacy,
      )
    : null;
  const hasTrendContent =
    historySeries.points.length >= 2 ||
    Boolean(factoryHistory?.last_edit_event) ||
    (factoryHistory?.recent_fixes ?? []).length > 0;

  const activeHistory =
    activeDetail && factoryHistory?.factory_id === activeDetail.factory_id
      ? factoryHistory
      : null;
  const stabilityLabel: FactoryStabilityLabel | null =
    activeHistory && historySeries.points.length >= 3
      ? activeHistory.stability_label ?? null
      : null;
  const stabilityRange = (() => {
    if (!activeHistory || historySeries.points.length < 3) return null;
    const minVal =
      typeof activeHistory.efficiency_min === 'number' &&
      Number.isFinite(activeHistory.efficiency_min)
        ? activeHistory.efficiency_min
        : historySeries.efficiencyValues.length > 0
          ? Math.min(...historySeries.efficiencyValues)
          : null;
    const maxVal =
      typeof activeHistory.efficiency_max === 'number' &&
      Number.isFinite(activeHistory.efficiency_max)
        ? activeHistory.efficiency_max
        : historySeries.efficiencyValues.length > 0
          ? Math.max(...historySeries.efficiencyValues)
          : null;
    if (minVal === null || maxVal === null) return null;
    return {
      min: Math.round(minVal),
      max: Math.round(maxVal),
    };
  })();

  const recoveryDeltaPct = (() => {
    if (historySeries.efficiencyValues.length < 2) return null;
    const first = historySeries.efficiencyValues[0];
    const last = historySeries.efficiencyValues[historySeries.efficiencyValues.length - 1];
    const diff = Math.round(last - first);
    return diff > 0 ? diff : null;
  })();

  const headerRangeHint =
    stabilityRange &&
    (stabilityLabel === 'batch_wave' || stabilityLabel === 'oscillating')
      ? {
          min: stabilityRange.min,
          max: stabilityRange.max,
          isBatchWave: stabilityLabel === 'batch_wave',
          tooltip:
            stabilityLabel === 'batch_wave'
              ? `Batch Wave: efficiency swings between ${stabilityRange.min}% and ${stabilityRange.max}% across recent saves due to train or batch delivery cycles.`
              : `Oscillating: efficiency fluctuated between ${stabilityRange.min}% and ${stabilityRange.max}% across recent saves.`,
        }
      : null;

  const trendStabilityBadge = (() => {
    if (!stabilityLabel || stabilityLabel === 'steady') return null;
    if (stabilityLabel === 'batch_wave') {
      const label = stabilityRange
        ? `Batch Wave · ${stabilityRange.min} to ${stabilityRange.max}%`
        : 'Batch Wave';
      const tooltip = stabilityRange
        ? `Train or batch surge cycle: factory swings sharply between ${stabilityRange.min}% and ${stabilityRange.max}% across recent saves.`
        : 'Train or batch surge cycle: factory swings sharply between deliveries rather than staying steadily starved.';
      return (
        <span
          title={tooltip}
          className="cad-num inline-flex cursor-help items-center rounded border border-violet-400/50 bg-gradient-to-r from-amber-500/20 to-violet-500/20 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-amber-100"
        >
          {label}
        </span>
      );
    }
    if (stabilityLabel === 'oscillating') {
      const label = stabilityRange
        ? `Oscillating · ${stabilityRange.min} to ${stabilityRange.max}%`
        : 'Oscillating';
      const tooltip = stabilityRange
        ? `Factory efficiency fluctuated between ${stabilityRange.min}% and ${stabilityRange.max}% across recent saves.`
        : 'Factory efficiency and health status fluctuated across recent saves.';
      return (
        <span
          title={tooltip}
          className="cad-num inline-flex cursor-help items-center rounded border border-amber-400/50 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-amber-200"
        >
          {label}
        </span>
      );
    }
    if (stabilityLabel === 'recovering') {
      const label =
        recoveryDeltaPct !== null ? `Recovering · +${recoveryDeltaPct}%` : 'Recovering';
      const tooltip = stabilityRange
        ? `Factory efficiency climbed steadily across recent saves (${stabilityRange.min}% to ${stabilityRange.max}%).`
        : 'Factory efficiency has improved steadily across recent saves.';
      return (
        <span
          title={tooltip}
          className="cad-num inline-flex cursor-help items-center rounded border border-emerald-400/50 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-emerald-200"
        >
          {label}
        </span>
      );
    }
    const tooltip = stabilityRange
      ? `Factory efficiency declined across recent saves (${stabilityRange.min}% to ${stabilityRange.max}%).`
      : 'Factory efficiency has declined across recent saves.';
    return (
      <span
        title={tooltip}
        className="inline-flex cursor-help items-center rounded border border-rose-400/50 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-rose-200"
      >
        Degrading
      </span>
    );
  })();

  const isPhone = viewportW < 640;
  const clampedDrawerWidth = Math.min(
    factoryDrawerWidth,
    Math.max(FACTORY_DRAWER_MIN_WIDTH, viewportW - 80),
  );

  const handleResizePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    resizeDragRef.current = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startWidth: clampedDrawerWidth,
    };
    setIsResizing(true);
  };

  const handleResizePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = resizeDragRef.current;
    if (!drag || drag.pointerId !== e.pointerId) return;
    const maxAllowed = Math.min(
      FACTORY_DRAWER_MAX_WIDTH,
      Math.max(FACTORY_DRAWER_MIN_WIDTH, window.innerWidth - 80),
    );
    const rawWidth = drag.startWidth + (drag.startX - e.clientX);
    const nextWidth = Math.max(
      FACTORY_DRAWER_MIN_WIDTH,
      Math.min(maxAllowed, Math.round(rawWidth)),
    );
    setFactoryDrawerWidth(nextWidth);
  };

  const finishResize = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = resizeDragRef.current;
    if (!drag || drag.pointerId !== e.pointerId) return;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {
        // Ignore if capture was already released
      }
    }
    resizeDragRef.current = null;
    setIsResizing(false);
  };

  const handleResizeDoubleClick = (e: React.MouseEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setFactoryDrawerWidth(FACTORY_DRAWER_DEFAULT_WIDTH);
  };

  return (
    <aside
      className={`cad-panel absolute bottom-0 right-0 top-0 z-30 flex w-full flex-col border-l border-[#1e2a3d] shadow-2xl ${
        isResizing ? 'select-none' : ''
      }`}
      style={isPhone ? undefined : { width: `${clampedDrawerWidth}px` }}
      aria-label="Factory Inspector Drawer"
    >
      {/* Left-edge vertical resize handle (desktop / tablet >= 640px) */}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize factory drawer"
        aria-valuemin={FACTORY_DRAWER_MIN_WIDTH}
        aria-valuemax={FACTORY_DRAWER_MAX_WIDTH}
        aria-valuenow={clampedDrawerWidth}
        title="Drag to resize drawer (double-click to reset)"
        onPointerDown={handleResizePointerDown}
        onPointerMove={handleResizePointerMove}
        onPointerUp={finishResize}
        onPointerCancel={finishResize}
        onLostPointerCapture={finishResize}
        onDoubleClick={handleResizeDoubleClick}
        className={`group absolute bottom-0 left-0 top-0 z-40 -ml-1 hidden w-2.5 cursor-col-resize touch-none select-none items-center justify-center transition-colors sm:flex ${
          isResizing ? 'bg-cyan-400/25' : 'hover:bg-cyan-400/15'
        }`}
      >
        <span
          className={`pointer-events-none absolute bottom-0 left-1 top-0 w-px transition-colors ${
            isResizing ? 'bg-cyan-400/90' : 'bg-transparent group-hover:bg-cyan-400/60'
          }`}
        />
        <span
          className={`pointer-events-none relative h-10 w-1 rounded-full transition-colors ${
            isResizing
              ? 'bg-cyan-300 shadow-[0_0_8px_rgba(34,211,238,0.75)]'
              : 'bg-slate-600/80 group-hover:bg-cyan-300'
          }`}
        />
      </div>

      {/* Header */}
      <div className="border-b border-[#1e2a3d] bg-[#0b1019] px-3.5 py-3">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <h2
                className="truncate text-sm font-semibold text-slate-100"
                title={`Factory ID: ${selectedFactoryId}`}
              >
                {headerDisplayName ?? (
                  <span
                    className="inline-block h-4 w-36 animate-pulse rounded bg-slate-700/70 align-middle"
                    aria-label="Loading factory"
                  />
                )}
              </h2>
              {activeDetail && effBandStyle && (
                <span
                  className={`cad-num inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${effBandStyle.badgeClass}`}
                  title={`Efficiency band: ${effBandStyle.label}`}
                >
                  <span
                    className="h-1.5 w-1.5 shrink-0 rounded-full"
                    style={{ backgroundColor: effBandStyle.hex }}
                  />
                  {formatNumber(activeDetail.avg_efficiency, 1)}%
                </span>
              )}
              {headerRangeHint && (
                <span
                  className={`cad-num inline-flex cursor-help items-center font-mono text-[10px] ${
                    headerRangeHint.isBatchWave ? 'text-amber-300/85' : 'text-amber-200/75'
                  }`}
                  title={headerRangeHint.tooltip}
                >
                  range {headerRangeHint.min}-{headerRangeHint.max}%
                </span>
              )}
              {activeDetail?.in_plan && (
                <span className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-200">
                  <span className="h-1.5 w-1.5 rounded-full bg-cyan-300" />
                  In Plan
                </span>
              )}
              {activeDetail?.is_legacy && <LegacyBadge />}
            </div>
            {activeDetail && (
              <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[10px] text-slate-400">
                <button
                  type="button"
                  onClick={() =>
                    focusMapOn({
                      x: activeDetail.centroid_m.x,
                      y: activeDetail.centroid_m.y,
                      zoom: 0.65,
                      entityType: 'factory',
                      entityId: activeDetail.factory_id,
                    })
                  }
                  className="inline-flex items-center gap-1 text-amber-300 hover:underline"
                  title="Center map on this factory"
                >
                  <MapPin className="h-3 w-3" />
                  {Math.round(activeDetail.centroid_m.x)}, {Math.round(activeDetail.centroid_m.y)}m
                </button>
                {activeDetail.linked_plan_id && (
                  <span className="inline-flex items-center gap-1 rounded bg-indigo-500/15 px-1.5 py-0.5 text-indigo-300">
                    <Link2 className="h-2.5 w-2.5" />
                    {activeDetail.linked_plan_id}
                  </span>
                )}
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={() => setSelectedFactoryId(null)}
            className="shrink-0 rounded border border-[#1e2a3d] p-1 text-slate-400 hover:border-slate-600 hover:text-slate-100"
            aria-label="Close factory inspector"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Prominent Inspect 3D Layout CTA */}
        <div className="mt-3 flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => openFactory3D(selectedFactoryId, '3d')}
            className="flex min-w-[140px] flex-1 items-center justify-center gap-1.5 whitespace-nowrap rounded-md border border-amber-400/50 bg-amber-500/20 px-2.5 py-2 font-mono text-xs font-semibold text-amber-200 shadow-sm transition hover:bg-amber-500/30"
          >
            <Box className="h-4 w-4 shrink-0" />
            <span className="truncate">Inspect 3D Layout</span>
          </button>
          <button
            type="button"
            onClick={() => openFactory3D(selectedFactoryId, 'flow2d')}
            className="flex shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-md border border-[#2c3e59] bg-[#131d2d] px-2.5 py-2 font-mono text-xs text-slate-200 transition hover:border-slate-500 hover:text-white"
            title="Open 2D Logical Flow DAG"
          >
            <GitBranch className="h-3.5 w-3.5 shrink-0" />
            2D Flow
          </button>
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 space-y-4 overflow-x-hidden overflow-y-auto p-3.5">
        {loading && !activeDetail && (
          <div className="flex items-center gap-2 py-8 font-mono text-xs text-slate-400">
            <RefreshCw className="h-3.5 w-3.5 animate-spin text-amber-400" />
            Loading factory telemetry...
          </div>
        )}

        {error && !activeDetail && (
          <div className="rounded border border-rose-500/35 bg-rose-500/10 p-3 text-xs text-rose-200">
            {error}
          </div>
        )}

        {activeDetail && detail && (
          <>
            {/* Health & KPI Strip */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <HealthBadge status={detail.health_status} />
                  {(detail.inferred_flags ?? []).length > 0 && (
                    <QuietEstimateHint
                      title={`Estimated metrics: ${(detail.inferred_flags ?? []).join(', ')}`}
                    />
                  )}
                </div>
                <span className="cad-num font-mono text-xs text-slate-300">
                  {detail.active_machines} / {detail.machine_count} active
                </span>
              </div>

              <div className="grid grid-cols-3 gap-1.5">
                <div className="cad-surface min-w-0 rounded p-2">
                  <div className="truncate font-mono text-[9.5px] uppercase text-slate-400">
                    Efficiency
                  </div>
                  <div
                    className="cad-num mt-0.5 truncate text-[13px] font-semibold"
                    style={{ color: effBandStyle?.hex ?? '#10b981' }}
                    title={`${formatNumber(detail.avg_efficiency, 1)}%`}
                  >
                    {formatNumber(detail.avg_efficiency, 1)}%
                  </div>
                  <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-slate-800">
                    <div
                      className="h-full"
                      style={{
                        width: `${Math.max(0, Math.min(100, detail.avg_efficiency))}%`,
                        backgroundColor: effBandStyle?.hex ?? '#10b981',
                      }}
                    />
                  </div>
                </div>
                <div className="cad-surface min-w-0 rounded p-2">
                  <div className="truncate font-mono text-[9.5px] uppercase text-slate-400">
                    Power Draw
                  </div>
                  <div
                    className="cad-num mt-0.5 truncate text-[13px] font-semibold text-sky-300"
                    title={formatMw(detail.power_mw)}
                  >
                    {formatMw(detail.power_mw)}
                  </div>
                </div>
                <div className="cad-surface min-w-0 rounded p-2">
                  <div className="truncate font-mono text-[9.5px] uppercase text-slate-400">
                    Alerts
                  </div>
                  <div
                    className={`cad-num mt-0.5 truncate text-[13px] font-semibold ${
                      detail.alert_count > 0 ? 'text-amber-300' : 'text-slate-300'
                    }`}
                  >
                    {detail.alert_count}
                  </div>
                </div>
              </div>
            </div>

            {/* Diagnostic Fix Overlays */}
            {fixOverlays.length > 0 && (
              <div className="space-y-2 rounded-md border border-indigo-400/35 bg-[#0c1222] p-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
                    <Sparkles className="h-3.5 w-3.5 shrink-0 text-indigo-300" />
                    <span className="truncate">Diagnostic Fix Overlays</span>
                  </div>
                  <span className="cad-num shrink-0 rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-200">
                    {fixOverlays.length}
                  </span>
                </div>

                <div className="space-y-2">
                  {fixOverlays.map((ov) => {
                    const orderedHops = [...(ov.machine_hops ?? [])].sort(
                      (a, b) => a.hop_index - b.hop_index,
                    );
                    const fb = ov.fuel_budget ?? null;
                    return (
                      <div
                        key={ov.overlay_id}
                        className="space-y-2 rounded border border-[#22314d] bg-[#080d18] p-2.5"
                      >
                        <div className="flex flex-wrap items-center gap-1.5">
                          <SeverityBadge severity={ov.severity} />
                          <span className="rounded border border-indigo-400/35 bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[9px] uppercase text-indigo-200">
                            {getOverlayKindLabel(ov.kind)}
                          </span>
                          {ov.pipe_network_id !== null && ov.pipe_network_id !== undefined && (
                            <span className="font-mono text-[10px] text-slate-400">
                              PipeNet #{ov.pipe_network_id}
                            </span>
                          )}
                        </div>

                        <div className="min-w-0">
                          <div className="break-words text-xs font-semibold text-slate-100">
                            {ov.title}
                          </div>
                          {ov.summary && (
                            <p className="mt-0.5 break-words text-[11px] leading-relaxed text-slate-400">
                              {ov.summary}
                            </p>
                          )}
                        </div>

                        {orderedHops.length > 0 && (
                          <div className="space-y-1">
                            <div className="flex flex-wrap items-center gap-1">
                              {orderedHops.map((hop) => {
                                const effRounded = Math.round(hop.efficiency_pct);
                                const bufText =
                                  Math.abs(hop.fluid_buffer_m3 - Math.round(hop.fluid_buffer_m3)) <
                                  0.05
                                    ? String(Math.round(hop.fluid_buffer_m3))
                                    : hop.fluid_buffer_m3.toFixed(1);
                                return (
                                  <span
                                    key={`${ov.overlay_id}-${hop.actor_id}-${hop.hop_index}`}
                                    title={`#${hop.hop_index} ${hop.recipe_name || 'Machine'}: ${effRounded}% eff, ${bufText} m3 buffer`}
                                    className={`cad-num inline-flex min-w-[24px] cursor-help items-center justify-center rounded border px-1 py-0.5 font-mono text-[9px] font-semibold ${getOverlayHeatPillClass(hop.efficiency_pct)}`}
                                  >
                                    {effRounded}
                                  </span>
                                );
                              })}
                            </div>
                            <div className="font-mono text-[9px] text-slate-500">
                              Feed -&gt; Dead-End Tail (hover hop for buffer)
                            </div>
                          </div>
                        )}

                        {fb && (
                          <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                            <span className="inline-flex items-center gap-1 rounded border border-fuchsia-400/45 bg-fuchsia-500/15 px-1.5 py-0.5 text-amber-100">
                              <Flame className="h-2.5 w-2.5 text-fuchsia-300" />
                              {fb.total_built_gens} built vs {fb.max_supported_gens} max
                            </span>
                            {fb.dismantle_count > 0 ? (
                              <>
                                <span className="rounded border border-rose-500/50 bg-rose-500/20 px-1.5 py-0.5 font-semibold text-rose-100">
                                  Dismantle/Unpipe {fb.dismantle_count}
                                </span>
                                {fb.wire_count > 0 && (
                                  <span className="rounded border border-emerald-500/50 bg-emerald-500/20 px-1.5 py-0.5 font-semibold text-emerald-100">
                                    Wire {fb.wire_count} to Main Grid
                                  </span>
                                )}
                              </>
                            ) : fb.wire_count > 0 ? (
                              <span className="rounded border border-emerald-500/50 bg-emerald-500/20 px-1.5 py-0.5 font-semibold text-emerald-100">
                                Wire all {fb.wire_count} to Main Grid
                              </span>
                            ) : null}
                          </div>
                        )}

                        <button
                          type="button"
                          onClick={() => open3DWithFixOverlay(detail.factory_id, ov.overlay_id)}
                          className="flex w-full items-center justify-center gap-1.5 rounded border border-indigo-400/65 bg-gradient-to-r from-indigo-500/25 to-cyan-500/25 px-2.5 py-1.5 font-mono text-[11px] font-semibold text-cyan-100 transition hover:from-indigo-500/35 hover:to-cyan-500/35"
                        >
                          <Box className="h-3.5 w-3.5 text-cyan-300" />
                          Show Fix in 3D
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Over-Time Trend & Fix Impact (shown only when history points or fix events exist) */}
            {hasTrendContent && (
            <div className="space-y-2.5 rounded-md border border-[#1e2a3d] bg-[#0b1019] p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-emerald-300">
                    <Activity className="h-3.5 w-3.5 text-emerald-400" />
                    Over-Time Trend &amp; Fix Impact
                  </div>
                  {trendStabilityBadge}
                </div>
                {historySeries.points.length >= 2 && (
                  <span className="cad-num font-mono text-[10px] text-slate-400">
                    {historySeries.points.length} saves
                  </span>
                )}
              </div>

              {factoryHistory?.last_edit_event && (
                <div className="rounded border border-amber-500/35 bg-gradient-to-r from-amber-500/10 to-emerald-500/10 p-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="inline-flex items-center gap-1 font-mono text-[10px] font-semibold text-amber-200">
                      <Wrench className="h-3 w-3 text-amber-400" />
                      Since your last edit ({factoryHistory.last_edit_event.change_summary})
                    </span>
                    <span className="cad-num inline-flex items-center gap-1 font-mono text-[9px] text-slate-400">
                      <Clock className="h-2.5 w-2.5" />
                      {formatElapsedPlaytime(
                        factoryHistory.last_edit_event.play_duration_delta_sec,
                      )}
                    </span>
                  </div>
                  {(factoryHistory.last_edit_event.impact_metrics ?? []).length > 0 && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-1">
                      {factoryHistory.last_edit_event.impact_metrics.map((m, idx) => (
                        <span
                          key={`last-edit-m-${idx}`}
                          className={`cad-num inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[9px] ${
                            m.improved
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                              : 'border-rose-500/40 bg-rose-500/15 text-rose-200'
                          }`}
                        >
                          <span className="text-slate-300">{m.label}:</span>
                          <span>
                            {m.before_value} -&gt; {m.after_value}
                          </span>
                          {m.delta_text && <span className="font-semibold">({m.delta_text})</span>}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {(factoryHistory?.recent_fixes ?? []).length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  {factoryHistory!.recent_fixes.map((fix) => {
                    const summaryMetrics = (fix.metrics ?? [])
                      .map((m) => `${m.label}: ${m.before_value} -> ${m.after_value}`)
                      .join(' | ');
                    return (
                      <span
                        key={`${fix.fingerprint}-${fix.resolved_at_snapshot_id}`}
                        title={
                          summaryMetrics
                            ? `${fix.title} (${formatElapsedPlaytime(fix.play_duration_delta_sec)}): ${summaryMetrics}`
                            : `${fix.title} (${formatElapsedPlaytime(fix.play_duration_delta_sec)})`
                        }
                        className="inline-flex max-w-full items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-emerald-200"
                      >
                        <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-400" />
                        <span className="truncate">Fixed: {fix.title}</span>
                      </span>
                    );
                  })}
                </div>
              )}

              {historyLoading && !factoryHistory ? (
                <div className="flex items-center gap-1.5 py-1 font-mono text-[10px] text-slate-500">
                  <RefreshCw className="h-3 w-3 animate-spin text-emerald-400" />
                  Loading factory trend history...
                </div>
              ) : historySeries.points.length >= 2 ? (
                (() => {
                  const deltas = factoryHistory?.rolling_deltas ?? [];
                  const safeIdx =
                    selectedDeltaIdx >= 0 && selectedDeltaIdx < deltas.length
                      ? selectedDeltaIdx
                      : 0;
                  const activeDelta = deltas[safeIdx] ?? null;

                  const effLatest =
                    historySeries.efficiencyValues[historySeries.efficiencyValues.length - 1] ?? 0;
                  const effDelta =
                    activeDelta !== null
                      ? activeDelta.efficiency_delta
                      : effLatest - (historySeries.efficiencyValues[0] ?? effLatest);

                  const outLatest =
                    historySeries.primaryOutputValues[
                      historySeries.primaryOutputValues.length - 1
                    ] ?? 0;
                  const matchedOutputDelta = activeDelta?.output_deltas?.find(
                    (od) =>
                      od.label.toLowerCase() ===
                      historySeries.primaryOutputName.toLowerCase(),
                  );
                  const fallbackOutDiff =
                    outLatest - (historySeries.primaryOutputValues[0] ?? outLatest);
                  const outDeltaText = matchedOutputDelta?.delta_text
                    ? matchedOutputDelta.delta_text
                    : historySeries.hasOutputSeries
                      ? Math.abs(fallbackOutDiff) >= 0.5
                        ? `${fallbackOutDiff > 0 ? '+' : ''}${formatNumber(fallbackOutDiff, 1)}/m`
                        : null
                      : activeDelta !== null && Math.abs(activeDelta.power_delta_mw) >= 0.5
                        ? `${activeDelta.power_delta_mw > 0 ? '+' : ''}${formatNumber(activeDelta.power_delta_mw, 1)} MW`
                        : null;
                  const outDeltaImproved = matchedOutputDelta
                    ? matchedOutputDelta.improved
                    : historySeries.hasOutputSeries
                      ? fallbackOutDiff >= 0
                      : (activeDelta?.power_delta_mw ?? 0) <= 0;

                  const effStroke =
                    effDelta >= 0.5 ? '#34d399' : effDelta <= -0.5 ? '#f43f5e' : '#38bdf8';
                  const outStroke = historySeries.hasOutputSeries
                    ? outDeltaImproved
                      ? '#34d399'
                      : '#f43f5e'
                    : '#38bdf8';

                  return (
                    <div className="space-y-2">
                      {deltas.length > 1 ? (
                        <div className="flex flex-wrap items-center gap-1 rounded border border-[#1a2538] bg-[#080d16] p-1 font-mono text-[9px]">
                          {deltas.map((d, idx) => (
                            <button
                              key={`${d.window_label}-${d.baseline_snapshot_id}`}
                              type="button"
                              onClick={() => setSelectedDeltaIdx(idx)}
                              className={`rounded px-1.5 py-0.5 transition ${
                                idx === safeIdx
                                  ? 'border border-emerald-500/45 bg-emerald-500/20 font-semibold text-emerald-200'
                                  : 'border border-transparent text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              {d.window_label}
                            </button>
                          ))}
                        </div>
                      ) : activeDelta ? (
                        <div className="font-mono text-[10px] text-slate-400">
                          Window:{' '}
                          <span className="text-slate-200">{activeDelta.window_label}</span>
                        </div>
                      ) : null}

                      <div className="grid grid-cols-2 gap-2">
                        {/* Avg Efficiency % Sparkline */}
                        <div className="cad-surface min-w-0 rounded p-2">
                          <div className="flex items-center justify-between gap-1 font-mono text-[9px] uppercase text-slate-400">
                            <span className="truncate">Avg Efficiency</span>
                            {Math.abs(effDelta) >= 0.1 && (
                              <span
                                className={`cad-num shrink-0 rounded px-1 py-0.25 font-semibold ${
                                  effDelta > 0
                                    ? 'bg-emerald-500/15 text-emerald-300'
                                    : 'bg-rose-500/15 text-rose-300'
                                }`}
                              >
                                {effDelta > 0 ? '+' : ''}
                                {formatNumber(effDelta, 1)}%
                              </span>
                            )}
                          </div>
                          <div className="cad-num mt-0.5 font-mono text-xs font-semibold text-slate-100">
                            {formatNumber(effLatest, 1)}%
                          </div>
                          <div className="mt-1.5">
                            <Sparkline
                              values={historySeries.efficiencyValues}
                              width={168}
                              height={36}
                              responsive
                              strokeColor={effStroke}
                              fillArea
                              markers={historySeries.editMarkers}
                              labels={historySeries.labels}
                              unit="%"
                              minValue={0}
                              maxValue={100}
                              ariaLabel="Factory average efficiency over time"
                            />
                          </div>
                        </div>

                        {/* Primary Output /min (or Power Draw MW fallback) Sparkline */}
                        <div className="cad-surface min-w-0 rounded p-2">
                          <div className="flex items-center justify-between gap-1 font-mono text-[9px] uppercase text-slate-400">
                            <span className="truncate" title={historySeries.primaryOutputName}>
                              {historySeries.hasOutputSeries
                                ? historySeries.primaryOutputName
                                : 'Power Draw'}
                            </span>
                            {outDeltaText && (
                              <span
                                className={`cad-num shrink-0 rounded px-1 py-0.25 font-semibold ${
                                  outDeltaImproved
                                    ? 'bg-emerald-500/15 text-emerald-300'
                                    : 'bg-rose-500/15 text-rose-300'
                                }`}
                              >
                                {outDeltaText}
                              </span>
                            )}
                          </div>
                          <div className="cad-num mt-0.5 font-mono text-xs font-semibold text-slate-100">
                            {historySeries.hasOutputSeries
                              ? `${formatNumber(outLatest, 1)}/m`
                              : formatMw(outLatest)}
                          </div>
                          <div className="mt-1.5">
                            <Sparkline
                              values={historySeries.primaryOutputValues}
                              width={168}
                              height={36}
                              responsive
                              strokeColor={outStroke}
                              fillArea
                              markers={historySeries.editMarkers}
                              labels={historySeries.labels}
                              unit={historySeries.hasOutputSeries ? '/m' : ' MW'}
                              ariaLabel="Factory primary output over time"
                            />
                          </div>
                        </div>
                      </div>

                      {historySeries.editMarkers.length > 0 && (
                        <div className="flex items-center gap-1.5 font-mono text-[9px] text-amber-300/85">
                          <span className="inline-block h-2.5 w-0 border-l border-dashed border-amber-400" />
                          <span>
                            Amber dashed ticks mark detected build edits (hover chart for details)
                          </span>
                        </div>
                      )}

                      {activeDelta && (activeDelta.output_deltas ?? []).length > 1 && (
                        <div className="flex flex-wrap items-center gap-1 pt-0.5">
                          {activeDelta.output_deltas.slice(0, 4).map((od, idx) => (
                            <span
                              key={`rolling-od-${idx}`}
                              className={`cad-num inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[9px] ${
                                od.improved
                                  ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'
                                  : 'border-rose-500/35 bg-rose-500/10 text-rose-200'
                              }`}
                            >
                              <span className="text-slate-300">{od.label}:</span>
                              <span className="font-semibold">{od.delta_text}</span>
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })()
              ) : null}
            </div>
            )}

            {/* Outputs & Inputs */}
            <div className="space-y-3">
              <FlowList title="Outputs" items={outputs} tone="output" />
              <FlowList title="Inputs" items={inputs} tone="input" />
            </div>

            {/* Related Alerts */}
            {alerts.length > 0 && (
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center justify-between gap-1 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                  <span className="flex min-w-0 items-center gap-1.5">
                    <AlertTriangle className="h-3 w-3 shrink-0 text-amber-400" />
                    <span className="truncate">Related Alerts ({alerts.length})</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => setAlertDrawerOpen(true)}
                    className="shrink-0 text-amber-300 hover:underline"
                  >
                    Open Alert Center
                  </button>
                </div>
                <div className="space-y-1.5">
                  {alerts.map((al) => (
                    <div
                      key={al.fingerprint}
                      className="cad-surface flex min-w-0 items-start justify-between gap-2 rounded p-2.5 text-xs"
                    >
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <SeverityBadge severity={al.severity} />
                          <span
                            className="font-mono text-[10px] font-medium text-slate-300"
                            title={al.code}
                          >
                            {humanizeAlertCode(al.code)}
                          </span>
                          {al.inferred && (
                            <QuietEstimateHint title="Estimated from save telemetry" />
                          )}
                        </div>
                        <div className="break-words text-slate-200">{al.title}</div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Recipes / Machines Tabs */}
            <div className="space-y-2">
              <div className="flex items-center justify-between border-b border-[#1e2a3d]">
                <div className="flex gap-1">
                  <button
                    type="button"
                    onClick={() => setActiveTab('recipes')}
                    className={`border-b-2 px-2.5 py-1.5 font-mono text-[11px] transition ${
                      activeTab === 'recipes'
                        ? 'border-amber-400 text-amber-300'
                        : 'border-transparent text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    Recipes ({recipes.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setActiveTab('machines')}
                    className={`border-b-2 px-2.5 py-1.5 font-mono text-[11px] transition ${
                      activeTab === 'machines'
                        ? 'border-amber-400 text-amber-300'
                        : 'border-transparent text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    Machines ({machines.length})
                  </button>
                </div>
              </div>

              {activeTab === 'recipes' ? (
                recipes.length === 0 ? (
                  <div className="rounded border border-dashed border-[#1e2a3d] p-3 font-mono text-[11px] text-slate-500">
                    No recipe breakdown available.
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {recipes.map((r, idx) => (
                      <div
                        key={r.recipe_class ?? `recipe-${idx}`}
                        className="cad-surface flex min-w-0 items-center justify-between gap-2 rounded px-2.5 py-2 text-xs"
                      >
                        <div className="min-w-0 flex-1">
                          <div
                            className="truncate font-medium text-slate-200"
                            title={r.recipe_name ?? r.recipe_class ?? 'Unknown Recipe'}
                          >
                            {r.recipe_name ?? r.recipe_class ?? 'Unknown Recipe'}
                          </div>
                          <div className="truncate font-mono text-[10px] text-slate-400">
                            <Cpu className="mr-1 inline h-3 w-3" />
                            {r.building_name ?? 'Building'} x{r.machine_count ?? 0}
                          </div>
                        </div>
                        <div className="cad-num shrink-0 font-mono text-xs text-emerald-300">
                          {formatNumber(r.avg_efficiency ?? 0, 1)}%
                        </div>
                      </div>
                    ))}
                  </div>
                )
              ) : (
                <div className="max-h-64 space-y-1.5 overflow-y-auto pr-1">
                  {machines.length === 0 ? (
                    <div className="rounded border border-dashed border-[#1e2a3d] p-3 font-mono text-[11px] text-slate-500">
                      No machine telemetry loaded.
                    </div>
                  ) : (
                    machines.map((m) => <MachineRow key={m.actor_id} machine={m} />)
                  )}
                </div>
              )}
            </div>

            {/* Local Raw Extraction: Miners, Oil Extractors, Water Extractors, Resource Wells */}
            <div className="space-y-2.5 rounded-md border border-[#1e2a3d] bg-[#0b1019] p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <Pickaxe className="h-3.5 w-3.5 shrink-0 text-teal-400" />
                  <span className="truncate font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-200">
                    Local Raw Extraction
                  </span>
                  <span className="cad-num shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                    {extractors.length}
                  </span>
                </div>
                {extractors.length > 0 && (
                  <span className="cad-num shrink-0 font-mono text-[10px] text-sky-300">
                    {formatMw(totalExtractorPowerMw)}
                  </span>
                )}
              </div>

              {extractorGroups.length === 0 ? (
                <div className="rounded border border-dashed border-[#1e2a3d] px-3 py-3 text-center font-mono text-[11px] text-slate-500">
                  No local miners, oil pumps, or water extractors traced to this factory.
                </div>
              ) : (
                <div className="space-y-2">
                  {extractorGroups.map((grp) => {
                    const collapsed = Boolean(collapsedExtractorGroups[grp.resourceName]);
                    return (
                      <div
                        key={grp.resourceName}
                        className="rounded border border-[#1a2538] bg-[#080d16]"
                      >
                        <button
                          type="button"
                          onClick={() =>
                            setCollapsedExtractorGroups((prev) => ({
                              ...prev,
                              [grp.resourceName]: !prev[grp.resourceName],
                            }))
                          }
                          className="flex w-full items-center justify-between gap-2 px-2.5 py-2 text-left transition hover:bg-[#0e1624]"
                        >
                          <div className="flex min-w-0 items-center gap-1.5">
                            {collapsed ? (
                              <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                            ) : (
                              <ChevronDown className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                            )}
                            {grp.isFluid ? (
                              <Droplets className="h-3.5 w-3.5 shrink-0 text-sky-400" />
                            ) : (
                              <Pickaxe className="h-3.5 w-3.5 shrink-0 text-teal-400" />
                            )}
                            <span className="truncate text-xs font-semibold text-slate-100">
                              {grp.resourceName}
                            </span>
                            <span className="cad-num shrink-0 rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[9px] text-slate-300">
                              {grp.units.length}x
                            </span>
                            {grp.hasInferred && (
                              <QuietEstimateHint title="One or more extractors have estimated rates due to unmapped node purity." />
                            )}
                          </div>

                          <div className="cad-num shrink-0 font-mono text-[11px] text-teal-300">
                            {formatRate(grp.totalRate, grp.unit)}
                          </div>
                        </button>

                        {!collapsed && (
                          <div className="space-y-1.5 border-t border-[#162033] p-2">
                            {grp.units.map((ext) => {
                              const purityLabel = formatPurityLabel(ext.purity);
                              return (
                                <div
                                  key={ext.actor_id}
                                  className="cad-surface space-y-1.5 rounded p-2 text-xs"
                                >
                                  <div className="flex items-start justify-between gap-2">
                                    <div className="min-w-0 flex-1">
                                      <div className="flex flex-wrap items-center gap-1.5">
                                        <span className="truncate font-medium text-slate-200">
                                          {ext.building_name}
                                        </span>
                                        {purityLabel && (
                                          <span className="rounded border border-teal-500/35 bg-teal-500/10 px-1.5 py-0 font-mono text-[9px] uppercase text-teal-200">
                                            {purityLabel}
                                          </span>
                                        )}
                                        {ext.shared_factory_count > 1 && (
                                          <span
                                            className="inline-flex items-center gap-1 rounded border border-purple-500/40 bg-purple-500/15 px-1.5 py-0 font-mono text-[9px] text-purple-200"
                                            title={`Feeds ${ext.shared_factory_count} factory clusters`}
                                          >
                                            <Share2 className="h-2.5 w-2.5" />
                                            Shared ({ext.shared_factory_count} factories)
                                          </span>
                                        )}
                                      </div>
                                    </div>

                                    <div className="flex shrink-0 items-center gap-1">
                                      <HealthBadge status={ext.health_status} compact />
                                      <button
                                        type="button"
                                        onClick={() =>
                                          focusMapOn(
                                            {
                                              x: ext.pos_m.x,
                                              y: ext.pos_m.y,
                                              zoom: 0.75,
                                              entityType: 'resource',
                                              entityId: ext.actor_id,
                                              label: `${ext.building_name} (${ext.resource_name})`,
                                            },
                                            true,
                                          )
                                        }
                                        className="rounded border border-[#243349] p-1 text-slate-400 hover:border-teal-500/50 hover:text-teal-300"
                                        title={`Jump to ${ext.building_name} on 2D Map (${Math.round(ext.pos_m.x)}, ${Math.round(ext.pos_m.y)}m)`}
                                        aria-label={`Jump to ${ext.building_name} on 2D Map`}
                                      >
                                        <MapPin className="h-3 w-3" />
                                      </button>
                                    </div>
                                  </div>

                                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[10px] text-slate-400">
                                    <span className="cad-num text-teal-300">
                                      {formatRate(ext.rate_per_min, grp.unit)}
                                    </span>
                                    {ext.rate_inferred && (
                                      <QuietEstimateHint title="Extraction rate estimated because resource node purity is unmapped." />
                                    )}
                                    <span className="cad-num">
                                      Clock {formatNumber(ext.clock_pct, 0)}%
                                    </span>
                                    <span className="cad-num">
                                      Eff {formatNumber(ext.live_efficiency, 1)}%
                                    </span>
                                    <span className="cad-num text-sky-300">
                                      {formatMw(ext.power_mw)}
                                    </span>
                                    <span className="cad-num text-slate-400">
                                      {Math.round(ext.distance_m)}m
                                    </span>
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Rail Terminal: Attached Stations grouped by Import / Export / Mixed */}
            <div className="space-y-2.5 rounded-md border border-[#1e2a3d] bg-[#0b1019] p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <TrainFront className="h-3.5 w-3.5 shrink-0 text-sky-400" />
                  <span className="truncate font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-200">
                    Rail Terminal
                  </span>
                  <span className="cad-num shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                    {attachedStations.length}
                  </span>
                </div>

                <button
                  type="button"
                  onClick={() => setAttachPickerOpen((v) => !v)}
                  className="inline-flex shrink-0 items-center gap-1 rounded border border-sky-500/40 bg-sky-500/15 px-2 py-1 font-mono text-[10px] text-sky-200 transition hover:bg-sky-500/25"
                >
                  <Plus className="h-3 w-3" />
                  Attach Station...
                </button>
              </div>

              {stationActionError && (
                <div className="rounded border border-rose-500/35 bg-rose-500/10 px-2.5 py-1.5 font-mono text-[11px] text-rose-200">
                  {stationActionError}
                </div>
              )}

              {/* Searchable Attach Station selector */}
              {attachPickerOpen && (
                <div className="space-y-2 rounded border border-[#2c3e59] bg-[#080d15] p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[10px] uppercase tracking-wider text-sky-300">
                      Attach Station to {detail.name}
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        setAttachPickerOpen(false);
                        setAttachSearch('');
                      }}
                      className="text-slate-400 hover:text-slate-200"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                    <input
                      type="text"
                      value={attachSearch}
                      onChange={(e) => setAttachSearch(e.target.value)}
                      placeholder="Search unassigned or other stations by name, item, factory..."
                      className="w-full rounded border border-[#243349] bg-[#0e141f] py-1.5 pl-8 pr-2.5 text-xs text-slate-100 placeholder-slate-500 focus:border-sky-400 focus:outline-none"
                    />
                  </div>
                  <div className="max-h-48 space-y-1 overflow-y-auto pr-0.5">
                    {attachableStations.length === 0 ? (
                      <div className="py-3 text-center font-mono text-[11px] text-slate-500">
                        No matching stations available to attach.
                      </div>
                    ) : (
                      attachableStations.slice(0, 40).map((cand) => {
                        const busy = stationMutatingId === cand.station_id;
                        return (
                          <button
                            key={cand.station_id}
                            type="button"
                            disabled={busy}
                            onClick={() => handleAttachStation(cand.station_id)}
                            className="flex w-full items-center justify-between gap-2 rounded border border-[#1a2538] bg-[#0d1421] px-2 py-1.5 text-left transition hover:border-sky-500/45 hover:bg-[#131f33] disabled:opacity-50"
                          >
                            <div className="min-w-0 flex-1">
                              <StationPill
                                station={cand}
                                size="sm"
                                disableFactoryJump
                                showRawSubtitle
                              />
                            </div>
                            <span className="shrink-0 font-mono text-[9px] text-slate-400">
                              {busy
                                ? 'Saving...'
                                : cand.parent_factory_name
                                  ? 'Reassign'
                                  : 'Unassigned'}
                            </span>
                          </button>
                        );
                      })
                    )}
                  </div>
                </div>
              )}

              {/* Grouped Attached Stations */}
              {attachedStations.length === 0 ? (
                <div className="rounded border border-dashed border-[#1e2a3d] px-3 py-3 text-center font-mono text-[11px] text-slate-500">
                  No train stations attached to this factory.
                  {servingStations.length > 0 && (
                    <div className="mt-1 text-[10px] text-slate-400">
                      Legacy serving refs: {servingStations.join(', ')}
                    </div>
                  )}
                </div>
              ) : (
                <div className="space-y-3">
                  {(
                    [
                      ['Imports (UNLOAD)', 'text-sky-300', groupedAttachedStations.imports],
                      ['Exports (LOAD)', 'text-emerald-300', groupedAttachedStations.exports],
                      ['Mixed / Empty', 'text-amber-300', groupedAttachedStations.other],
                    ] as const
                  ).map(([groupTitle, titleClass, groupList]) => {
                    if (groupList.length === 0) return null;
                    return (
                      <div key={groupTitle} className="space-y-1.5">
                        <div className={`font-mono text-[10px] font-semibold uppercase tracking-wider ${titleClass}`}>
                          {groupTitle} ({groupList.length})
                        </div>
                        <div className="space-y-1.5">
                          {groupList.map((st) => {
                            const rawName = getStationRawName(st);
                            const visiting = getStationVisitingTrains(st);
                            const busy = stationMutatingId === st.station_id;
                            return (
                              <div
                                key={st.station_id}
                                className="cad-surface space-y-1.5 rounded p-2.5"
                              >
                                <div className="flex items-start justify-between gap-2">
                                  <div className="min-w-0 flex-1">
                                    <StationPill
                                      station={st}
                                      size="md"
                                      disableFactoryJump
                                    />
                                    <div
                                      className="mt-0.5 truncate font-mono text-[10px] text-slate-500"
                                      title={`Raw in-game name: ${rawName}`}
                                    >
                                      {rawName}
                                    </div>
                                  </div>

                                  <div className="flex shrink-0 items-center gap-1">
                                    {st.pos_m && (
                                      <button
                                        type="button"
                                        onClick={() =>
                                          focusMapOn({
                                            x: st.pos_m!.x,
                                            y: st.pos_m!.y,
                                            zoom: 0.65,
                                            entityType: 'station',
                                            entityId: st.station_id,
                                            label: rawName,
                                          })
                                        }
                                        className="rounded border border-[#243349] p-1 text-slate-400 hover:border-sky-500/50 hover:text-sky-300"
                                        title="Focus station on map"
                                      >
                                        <MapPin className="h-3 w-3" />
                                      </button>
                                    )}
                                    <button
                                      type="button"
                                      disabled={busy}
                                      onClick={() => handleDetachStation(st.station_id)}
                                      className="inline-flex items-center gap-1 rounded border border-[#243349] bg-[#0a1019] px-1.5 py-0.5 font-mono text-[10px] text-slate-400 transition hover:border-rose-500/50 hover:text-rose-300 disabled:opacity-50"
                                      title="Detach station from this factory"
                                    >
                                      <Unlink className="h-2.5 w-2.5" />
                                      {busy ? '...' : 'Detach'}
                                    </button>
                                  </div>
                                </div>

                                {visiting.length > 0 && (
                                  <div className="flex flex-wrap items-center gap-1 pt-0.5">
                                    {visiting.map((vt) => (
                                      <button
                                        key={`${st.station_id}-tr-${vt.train_id}`}
                                        type="button"
                                        onClick={() => handleJumpToTrain(vt.train_id)}
                                        className="inline-flex items-center gap-1 rounded border border-sky-500/35 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-200 transition hover:bg-sky-500/20"
                                        title={`Inspect train "${vt.train_name}" in Trains view`}
                                      >
                                        <TrainFront className="h-2.5 w-2.5" />
                                        <span className="max-w-[140px] truncate">{vt.train_name}</span>
                                      </button>
                                    ))}
                                  </div>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Inline Factory Overrides (PATCH /api/factories/{id}/override) */}
            <div className="rounded-md border border-[#1e2a3d] bg-[#0b1019]">
              <button
                type="button"
                onClick={() => setOverridesOpen((o) => !o)}
                className="flex w-full items-center justify-between px-3 py-2 text-left"
              >
                <span className="flex items-center gap-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-slate-200">
                  <Sliders className="h-3.5 w-3.5 text-amber-400" />
                  Factory Overrides
                </span>
                {overridesOpen ? (
                  <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5 text-slate-400" />
                )}
              </button>

              {overridesOpen && (
                <form
                  onSubmit={handleSaveOverrides}
                  className="space-y-3 border-t border-[#1e2a3d] p-3 text-xs"
                >
                  <div>
                    <label className="mb-1 block font-mono text-[10px] uppercase text-slate-400">
                      Custom Name
                    </label>
                    <input
                      type="text"
                      value={customName}
                      onChange={(e) => setCustomName(e.target.value)}
                      placeholder="Factory display name"
                      className="w-full rounded border border-[#243349] bg-[#080c12] px-2.5 py-1.5 text-xs text-slate-100 placeholder-slate-500 focus:border-amber-400 focus:outline-none"
                    />
                  </div>

                  <label className="flex cursor-pointer items-center justify-between rounded border border-[#1e2a3d] bg-[#0e141f] px-2.5 py-2">
                    <div>
                      <div className="font-medium text-slate-200">Mark as Legacy Factory</div>
                      <div className="text-[10px] text-slate-400">
                        Hidden from Map, Alerts, and Balance when Hide Legacy is active.
                      </div>
                    </div>
                    <input
                      type="checkbox"
                      checked={isLegacy}
                      onChange={(e) => setIsLegacy(e.target.checked)}
                      className="ml-2 h-4 w-4 accent-amber-400"
                    />
                  </label>

                  <div
                    className={`grid gap-2 ${
                      !isPhone && clampedDrawerWidth < 330 ? 'grid-cols-1' : 'grid-cols-2'
                    }`}
                  >
                    <div className="min-w-0">
                      <label className="mb-1 block truncate font-mono text-[10px] uppercase text-slate-400">
                        Merge Into Factory
                      </label>
                      <select
                        value={mergedIntoKey}
                        onChange={(e) => setMergedIntoKey(e.target.value)}
                        className="w-full min-w-0 rounded border border-[#243349] bg-[#080c12] px-2 py-1.5 text-xs text-slate-100 focus:border-amber-400 focus:outline-none"
                      >
                        <option value="">None (Standalone)</option>
                        {mergeCandidates.map((cand) => (
                          <option key={cand.factory_id} value={cand.factory_id}>
                            {cand.name}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="min-w-0">
                      <label className="mb-1 block truncate font-mono text-[10px] uppercase text-slate-400">
                        Link Plan ID
                      </label>
                      <input
                        type="text"
                        list="factory-drawer-plan-id-options"
                        value={linkedPlanId}
                        onChange={(e) => setLinkedPlanId(e.target.value)}
                        placeholder="e.g. mf-hmf-main"
                        className="w-full min-w-0 rounded border border-[#243349] bg-[#080c12] px-2.5 py-1.5 font-mono text-xs text-slate-100 placeholder-slate-500 focus:border-amber-400 focus:outline-none"
                      />
                      {planFactoryOptions.length > 0 && (
                        <datalist id="factory-drawer-plan-id-options">
                          {planFactoryOptions.map((opt) => (
                            <option key={opt.plan_id} value={opt.plan_id}>
                              {opt.plan_name}
                            </option>
                          ))}
                        </datalist>
                      )}
                    </div>
                  </div>

                  {detail.linked_plan_id && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-2">
                      <div className="min-w-0">
                        <div className="font-mono text-[10px] uppercase text-cyan-200">
                          Linked Plan Membership
                        </div>
                        <div className="truncate font-mono text-[11px] text-slate-200">
                          {detail.linked_plan_id}
                        </div>
                      </div>
                      <button
                        type="button"
                        disabled={removingFromPlan || saving}
                        onClick={handleRemoveFromPlan}
                        className="inline-flex shrink-0 items-center gap-1 rounded border border-rose-500/45 bg-rose-500/15 px-2.5 py-1 font-mono text-[10px] font-semibold text-rose-200 transition hover:bg-rose-500/25 disabled:opacity-50"
                      >
                        <Unlink className="h-3 w-3" />
                        {removingFromPlan ? 'Removing...' : 'Remove from Plan'}
                      </button>
                    </div>
                  )}

                  <div>
                    <label className="mb-1 block font-mono text-[10px] uppercase text-slate-400">
                      Split / Pin Actor IDs (Optional, comma-separated)
                    </label>
                    <input
                      type="text"
                      value={splitActorIdsText}
                      onChange={(e) => setSplitActorIdsText(e.target.value)}
                      placeholder="Leave empty to keep auto-clustered machines"
                      className="w-full rounded border border-[#243349] bg-[#080c12] px-2.5 py-1.5 font-mono text-[11px] text-slate-100 placeholder-slate-500 focus:border-amber-400 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label className="mb-1 block font-mono text-[10px] uppercase text-slate-400">
                      Notes
                    </label>
                    <textarea
                      rows={2}
                      value={notes}
                      onChange={(e) => setNotes(e.target.value)}
                      placeholder="Operational notes for this microfactory..."
                      className="w-full rounded border border-[#243349] bg-[#080c12] px-2.5 py-1.5 text-xs text-slate-100 placeholder-slate-500 focus:border-amber-400 focus:outline-none"
                    />
                  </div>

                  {saveMessage && (
                    <div
                      className={`flex items-center gap-1.5 rounded px-2.5 py-1.5 font-mono text-[11px] ${
                        saveMessage.kind === 'ok'
                          ? 'border border-emerald-500/35 bg-emerald-500/10 text-emerald-300'
                          : 'border border-rose-500/35 bg-rose-500/10 text-rose-300'
                      }`}
                    >
                      {saveMessage.kind === 'ok' && <Check className="h-3.5 w-3.5" />}
                      <span>{saveMessage.text}</span>
                    </div>
                  )}

                  <div className="flex items-center gap-2">
                    <button
                      type="submit"
                      disabled={saving}
                      className="flex min-w-0 flex-1 items-center justify-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1.5 font-mono text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/25 disabled:opacity-50"
                    >
                      <Save className="h-3.5 w-3.5 shrink-0" />
                      <span className="truncate">
                        {saving ? 'Saving Overrides...' : 'Save Factory Overrides'}
                      </span>
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        if (navigator.clipboard?.writeText) {
                          void navigator.clipboard.writeText(detail.factory_id);
                          setCopiedId(true);
                          window.setTimeout(() => setCopiedId(false), 1800);
                        }
                      }}
                      title={`Copy internal factory ID (${detail.factory_id})`}
                      aria-label="Copy internal factory ID"
                      className="inline-flex shrink-0 items-center gap-1 rounded border border-[#243349] bg-[#0e141f] px-2 py-1.5 font-mono text-[10px] text-slate-400 transition hover:border-slate-500 hover:text-slate-200"
                    >
                      {copiedId ? (
                        <Check className="h-3 w-3 text-emerald-300" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      <span>{copiedId ? 'Copied' : 'ID'}</span>
                    </button>
                  </div>
                </form>
              )}
            </div>

            {!hasTrendContent && !historyLoading && (
              <div className="text-center font-mono text-[10px] text-slate-500">
                Efficiency trends appear automatically after your next autosave.
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}
