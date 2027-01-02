import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  ArrowRight,
  BellOff,
  BellRing,
  Box,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ClipboardCopy,
  Clock,
  Compass,
  Droplets,
  EyeOff,
  Flame,
  GitBranch,
  Info,
  Layers,
  ListChecks,
  MapPin,
  PackageCheck,
  RefreshCw,
  Search,
  Sparkles,
  Stethoscope,
  TrainFront,
  Volume2,
  Wrench,
  X,
  Zap,
} from 'lucide-react';
import {
  api,
  getStoredApiKey,
  type AlertItem,
  type AlertListResponse,
  type StationDetail,
  type TriageDownstreamImpact,
  type TriageIncident,
  type TriageResponse,
} from '../api/client';
import { useAppStore } from '../store';
import type { StagedPatchOperation } from '../store/slices/trainsSlice';
import { getViewById } from '../views/registry';
import { LegacyBadge, SeverityBadge } from './telemetry';
import {
  StationPill,
  getStationConciseLabel,
  getStationRawName,
} from './StationPill';

type AlertCategory = AlertItem['category'] | 'all';
type AlertViewMode = 'triage' | 'raw';

interface ManifoldHeatHop {
  actor_id: string;
  hop_index: number;
  recipe_name?: string | null;
  efficiency_pct: number;
  fluid_buffer_m3: number;
}

interface FuelBudgetSummary {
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

type ActionableAlertItem = AlertItem & {
  diagnosis?: string | null;
  recommended_actions?: string[];
  highlight_item_class?: string | null;
  highlight_item_name?: string | null;
  quick_fix_op?: StagedPatchOperation | null;
  quick_fix_label?: string | null;
  related_factory_id?: string | null;
  related_train_id?: string | null;
  related_circuit_id?: number | null;
  fix_overlay_id?: string | null;
  manifold_heat_strip?: ManifoldHeatHop[] | null;
  fuel_budget_summary?: FuelBudgetSummary | null;
  stability_state?: 'steady' | 'oscillating' | 'batch_wave' | null;
  active_snapshots_count?: number | null;
  window_snapshots_count?: number | null;
  efficiency_range_min?: number | null;
  efficiency_range_max?: number | null;
};

type TriageResponseWithOverbuild = TriageResponse & {
  expected_overbuild?: TriageIncident[];
  summary: TriageResponse['summary'] & {
    expected_overbuild_count?: number;
  };
};

function formatStabilityRange(
  min?: number | null,
  max?: number | null,
): { min: number; max: number; text: string } | null {
  if (
    typeof min !== 'number' ||
    !Number.isFinite(min) ||
    typeof max !== 'number' ||
    !Number.isFinite(max)
  ) {
    return null;
  }
  const minRounded = Math.round(min);
  const maxRounded = Math.round(max);
  return {
    min: minRounded,
    max: maxRounded,
    text: `${minRounded} to ${maxRounded}%`,
  };
}

function getHeatStripPillClass(effPct: number): string {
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

function formatCompactMetric(value: number): string {
  if (!Number.isFinite(value)) return '0';
  if (Math.abs(value - Math.round(value)) < 0.05) {
    return Math.round(value).toLocaleString();
  }
  return value.toFixed(1);
}

const ALERT_CODE_LABELS: Record<string, string> = {
  GENERATOR_ISOLATED_BURNING_FUEL: 'Dead-Circuit Fuel Waste',
  FLUID_MANIFOLD_SLOSHING: 'Pipe Sloshing',
  MACHINE_STARVING: 'Starving',
  MACHINE_BACK_PRESSURED: 'Backed Up',
  POWER_DEFICIT: 'Power Deficit',
  POWER_DEFICIT_INFERRED: 'Power Deficit',
  POWER_CIRCUIT_DEFICIT: 'Power Deficit',
  FACTORY_UNPOWERED: 'Unpowered',
  UNPOWERED_MACHINE: 'Unpowered',
  STATION_STARVING: 'Station Starving',
  STATION_FULL: 'Station Full',
  TRAIN_STALLED: 'Train Stalled',
  TRAIN_EMPTY: 'Empty Train',
  TRAIN_LOOPING_WITHOUT_DOCKING: 'Looping Train',
  TRAIN_TIMETABLE_MISMATCH: 'Timetable Mismatch',
  RAIL_SIGNAL_CONFLICT: 'Signal Issue',
  MISSING_RAILROAD_SWITCH_CONTROL: 'Missing Switch',
  BELT_BOTTLENECK: 'Belt Bottleneck',
  PIPE_BOTTLENECK: 'Pipe Bottleneck',
  RESOURCE_BOTTLENECK: 'Resource Bottleneck',
  FUEL_SUPPLY_DEFICIT: 'Fuel Deficit',
};

function humanizeAlertCode(code: string, category?: string): string {
  const key = (code || '').trim().toUpperCase();
  if (key in ALERT_CODE_LABELS) {
    return ALERT_CODE_LABELS[key];
  }
  if (!key) {
    return category ? category.charAt(0).toUpperCase() + category.slice(1) : 'Alert';
  }
  return key
    .toLowerCase()
    .split('_')
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

function cleanDiagnosisCopy(text: string): string {
  return text
    .replace(/([a-zA-Z])m3\/min\b/g, '$1 m3/min')
    .replace(/\bpower deficit inferred\b/gi, 'Power Deficit')
    .replace(/\bdeficit inferred\b/gi, 'estimated deficit')
    .trim();
}

function deduplicateDiagnosis(
  summaryRaw?: string | null,
  diagnosisRaw?: string | null,
  fallbackRaw?: string | null,
): string {
  const summary = cleanDiagnosisCopy(summaryRaw ?? '');
  const diagnosis = cleanDiagnosisCopy(diagnosisRaw ?? '');
  const fallback = cleanDiagnosisCopy(fallbackRaw ?? '');

  if (!summary && !diagnosis) return fallback;
  if (!summary) return diagnosis;
  if (!diagnosis) return summary;

  const normSummary = summary.replace(/\s+/g, ' ').toLowerCase();
  const normDiag = diagnosis.replace(/\s+/g, ' ').toLowerCase();

  if (normSummary === normDiag || normSummary.includes(normDiag)) {
    return summary;
  }
  if (normDiag.includes(normSummary)) {
    return diagnosis;
  }

  const diagLead = normDiag.slice(0, Math.min(64, normDiag.length));
  if (diagLead.length >= 24 && normSummary.includes(diagLead)) {
    return summary.length >= diagnosis.length ? summary : diagnosis;
  }
  const summaryLead = normSummary.slice(0, Math.min(64, normSummary.length));
  if (summaryLead.length >= 24 && normDiag.includes(summaryLead)) {
    return diagnosis.length >= summary.length ? diagnosis : summary;
  }

  return summary.length >= diagnosis.length ? summary : diagnosis;
}

function MiniManifoldHeatStrip({ hops }: { hops: ManifoldHeatHop[] }) {
  const ordered = [...hops].sort((a, b) => a.hop_index - b.hop_index);
  if (ordered.length === 0) return null;

  const isTrimmed = ordered.length > 10;
  const head = isTrimmed ? ordered.slice(0, 2) : ordered;
  const middle = isTrimmed ? ordered.slice(2, ordered.length - 6) : [];
  const tail = isTrimmed ? ordered.slice(-6) : [];

  const middleAllFull =
    middle.length > 0 && middle.every((h) => Math.round(h.efficiency_pct) >= 98);
  const middleMinEff =
    middle.length > 0
      ? Math.round(Math.min(...middle.map((h) => h.efficiency_pct)))
      : 100;
  const middleMaxEff =
    middle.length > 0
      ? Math.round(Math.max(...middle.map((h) => h.efficiency_pct)))
      : 100;
  const middleTooltip =
    middle.length > 0
      ? `Hops #${middle[0].hop_index}-#${middle[middle.length - 1].hop_index}: ${
          middleMinEff === middleMaxEff
            ? `${middleMinEff}% eff`
            : `${middleMinEff}%-${middleMaxEff}% eff`
        }`
      : '';

  const renderPill = (hop: ManifoldHeatHop) => {
    const effRounded = Math.round(hop.efficiency_pct);
    const bufFormatted = formatCompactMetric(hop.fluid_buffer_m3);
    const tooltip = `#${hop.hop_index} ${hop.recipe_name || 'Machine'}: ${effRounded}% eff, ${bufFormatted} m3 buffer`;
    return (
      <span
        key={`${hop.actor_id}-${hop.hop_index}`}
        title={tooltip}
        className={`cad-num inline-flex min-w-[22px] cursor-help items-center justify-center rounded border px-1 py-0.25 font-mono text-[9px] font-semibold leading-tight ${getHeatStripPillClass(hop.efficiency_pct)}`}
      >
        {effRounded}
      </span>
    );
  };

  return (
    <div
      onClick={(e) => e.stopPropagation()}
      className="mt-1.5 flex flex-wrap items-center gap-1"
      title="Manifold efficiency from feed to dead-end tail"
    >
      <Droplets className="mr-0.5 h-3 w-3 shrink-0 text-cyan-400" />
      <span className="mr-0.5 font-mono text-[9px] text-slate-500">Feed -&gt; Tail</span>
      {head.map(renderPill)}
      {isTrimmed && middle.length > 0 && (
        <span
          title={middleTooltip}
          className="cad-num inline-flex cursor-help items-center rounded border border-[#243349] bg-[#0b1220] px-1.5 py-0.25 font-mono text-[9px] text-slate-400"
        >
          ... +{middle.length} {middleAllFull ? '@ 100%' : `(${middleMinEff}%+)`}
        </span>
      )}
      {tail.map(renderPill)}
    </div>
  );
}

function ManifoldHeatStrip({ hops }: { hops: ManifoldHeatHop[] }) {
  const ordered = [...hops].sort((a, b) => a.hop_index - b.hop_index);
  if (ordered.length === 0) return null;

  return (
    <div
      onClick={(e) => e.stopPropagation()}
      className="mt-2 rounded-md border border-cyan-500/25 bg-[#0a121f] px-2.5 py-1.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
          <Droplets className="h-3 w-3" />
          Manifold Efficiency Heat Strip
        </span>
        <span className="font-mono text-[10px] text-slate-400">
          Feed -&gt; Dead-End Tail (hover hop for buffer)
        </span>
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-1">
        {ordered.map((hop) => {
          const effRounded = Math.round(hop.efficiency_pct);
          const bufFormatted = formatCompactMetric(hop.fluid_buffer_m3);
          const tooltip = `#${hop.hop_index} ${hop.recipe_name || 'Machine'}: ${effRounded}% eff, ${bufFormatted} m3 buffer`;
          return (
            <span
              key={`${hop.actor_id}-${hop.hop_index}`}
              title={tooltip}
              className={`cad-num inline-flex min-w-[26px] cursor-help items-center justify-center rounded border px-1 py-0.5 font-mono text-[10px] font-semibold ${getHeatStripPillClass(hop.efficiency_pct)}`}
            >
              {effRounded}
            </span>
          );
        })}
      </div>
    </div>
  );
}

function FuelBudgetDiagnosticCard({ summary }: { summary: FuelBudgetSummary }) {
  const sharedPipes = summary.shared_pipe_network_ids ?? [];
  const deadCircuits = summary.dead_circuit_ids ?? [];
  const sharedPipeList = sharedPipes.map((id) => `#${id}`).join(', ');
  const fuelName = summary.fuel_item_name || 'Fuel';

  return (
    <div
      onClick={(e) => e.stopPropagation()}
      className="mt-2 space-y-1.5 rounded-md border border-fuchsia-500/35 bg-[#130d1c] px-2.5 py-2"
    >
      {/* Wasted Fuel & MW Metric Strip */}
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[11px]">
        <span className="inline-flex items-center gap-1 font-semibold text-amber-200">
          <Flame className="h-3.5 w-3.5 text-fuchsia-400" />
          Wasting ~{formatCompactMetric(summary.wasted_fuel_per_min)} {fuelName}/min
        </span>
        <span className="text-slate-500">·</span>
        <span className="cad-num font-semibold text-fuchsia-200">
          {formatCompactMetric(summary.wasted_capacity_mw)} MW into 0 MW load
        </span>
        {deadCircuits.length > 0 && (
          <>
            <span className="text-slate-500">·</span>
            <span className="text-[10px] text-slate-300">
              Dead {deadCircuits.length === 1 ? 'Circuit' : 'Circuits'}{' '}
              {deadCircuits.map((id) => `#${id}`).join(', ')}
            </span>
          </>
        )}
      </div>

      {/* Shared PipeNet Fuel-Theft Callout */}
      {sharedPipes.length > 0 && (
        <div className="flex items-center gap-1.5 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 font-mono text-[11px] text-amber-200">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />
          <span>
            Shares PipeNet {sharedPipeList}
            {summary.starved_main_grid_gens > 0
              ? ` with ${summary.starved_main_grid_gens} starved main-grid ${
                  summary.starved_main_grid_gens === 1 ? 'gen' : 'gens'
                }`
              : ' with main-grid generators'}
          </span>
        </div>
      )}

      {/* Fuel Budget Split Box */}
      <div className="flex flex-wrap items-center justify-between gap-1.5 rounded border border-[#2b223d] bg-[#0b0e18] px-2 py-1.5">
        <div className="font-mono text-[11px] text-slate-200">
          <span className="font-semibold text-slate-100">
            {summary.total_built_gens} built vs {summary.max_supported_gens} max supported
          </span>
          <span className="ml-2 text-[10px] text-slate-400">
            ({formatCompactMetric(summary.max_fuel_per_min)} {fuelName}/min @{' '}
            {formatCompactMetric(summary.fuel_per_gen_per_min)}/gen)
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {summary.dismantle_count > 0 ? (
            <>
              <span className="inline-flex items-center rounded border border-rose-500/55 bg-rose-500/20 px-2 py-0.5 font-mono text-[10px] font-semibold text-rose-100">
                Dismantle/Unpipe {summary.dismantle_count}{' '}
                {summary.dismantle_count === 1 ? 'extra' : 'extras'}
              </span>
              {summary.wire_count > 0 && (
                <span className="inline-flex items-center rounded border border-emerald-500/55 bg-emerald-500/20 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-100">
                  Wire {summary.wire_count} to Main Grid
                </span>
              )}
            </>
          ) : summary.wire_count > 0 ? (
            <span className="inline-flex items-center rounded border border-emerald-500/55 bg-emerald-500/20 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-100">
              Wire all {summary.wire_count} to Main Grid
            </span>
          ) : null}
        </div>
      </div>
    </div>
  );
}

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

interface RecentFixesResponse {
  current_snapshot_id: number | null;
  compared_snapshots: number;
  resolved_fixes: ResolvedFixProof[];
  recent_edits: TopologyEditEvent[];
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

async function fetchRecentFixes(signal?: AbortSignal): Promise<RecentFixesResponse | null> {
  try {
    const headers: Record<string, string> = { Accept: 'application/json' };
    const apiKey = getStoredApiKey().trim();
    if (apiKey) headers['X-API-Key'] = apiKey;
    const res = await fetch('/api/history/recent-fixes?window_snapshots=12&limit=25', {
      headers,
      signal,
    });
    if (!res.ok) return null;
    const payload = (await res.json()) as Partial<RecentFixesResponse>;
    return {
      current_snapshot_id:
        typeof payload.current_snapshot_id === 'number' ? payload.current_snapshot_id : null,
      compared_snapshots:
        typeof payload.compared_snapshots === 'number' ? payload.compared_snapshots : 0,
      resolved_fixes: Array.isArray(payload.resolved_fixes) ? payload.resolved_fixes : [],
      recent_edits: Array.isArray(payload.recent_edits) ? payload.recent_edits : [],
    };
  } catch {
    return null;
  }
}

const CATEGORIES: AlertCategory[] = [
  'all',
  'factory',
  'train',
  'rail',
  'power',
  'balance',
  'resource',
  'plan',
];

const SEVERITY_ORDER: ReadonlyArray<AlertItem['severity']> = ['critical', 'warning', 'info'];

function getRankBadgeClass(rank: number, severity: AlertItem['severity']): string {
  if (rank <= 3 || severity === 'critical') {
    return 'border-rose-500/55 bg-rose-500/20 text-rose-100';
  }
  if (severity === 'warning') {
    return 'border-amber-500/50 bg-amber-500/15 text-amber-100';
  }
  return 'border-sky-500/45 bg-sky-500/15 text-sky-100';
}

function getSeverityBorderAccent(severity: AlertItem['severity']): string {
  if (severity === 'critical') return 'border-l-rose-500';
  if (severity === 'warning') return 'border-l-amber-400';
  return 'border-l-sky-400';
}

async function copyTextToClipboard(text: string): Promise<void> {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // Fall back to execCommand below for insecure HTTP contexts
    }
  }
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', '');
  textarea.style.position = 'fixed';
  textarea.style.opacity = '0';
  textarea.style.pointerEvents = 'none';
  document.body.appendChild(textarea);
  textarea.select();
  const ok = document.execCommand('copy');
  document.body.removeChild(textarea);
  if (!ok) {
    throw new Error('Clipboard copy failed.');
  }
}

export function AlertCenter() {
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const setHideLegacy = useAppStore((s) => s.setHideLegacy);
  const planOnly = useAppStore((s) => s.planOnly);
  const includeMutedAlerts = useAppStore((s) => s.includeMutedAlerts);
  const setIncludeMutedAlerts = useAppStore((s) => s.setIncludeMutedAlerts);
  const setAlertDrawerOpen = useAppStore((s) => s.setAlertDrawerOpen);
  const setAlertCounts = useAppStore((s) => s.setAlertCounts);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setSelectedStationId = useAppStore((s) => s.setSelectedStationId);
  const openFactory3D = useAppStore((s) => s.openFactory3D);
  const open3DWithFixOverlay = useAppStore((s) => s.open3DWithFixOverlay);
  const setHighlightedItemClass = useAppStore((s) => s.setHighlightedItemClass);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const activeSnapshotId = useAppStore((s) => s.activeSnapshotId);
  const stageOperation = useAppStore((s) => s.stageOperation);
  const setPatchReviewOpen = useAppStore((s) => s.setPatchReviewOpen);
  const setSelectedPowerCircuitId = useAppStore((s) => s.setSelectedPowerCircuitId);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);

  const [viewMode, setViewMode] = useState<AlertViewMode>('triage');
  const [data, setData] = useState<AlertListResponse | null>(null);
  const [triage, setTriage] = useState<TriageResponseWithOverbuild | null>(null);
  const [triageError, setTriageError] = useState<string | null>(null);
  const [stationsById, setStationsById] = useState<Map<string, StationDetail>>(
    () => new Map(),
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [category, setCategory] = useState<AlertCategory>('all');
  const [query, setQuery] = useState('');
  const [topFixExpanded, setTopFixExpanded] = useState<Record<string, boolean>>({});
  const [expandedFingerprints, setExpandedFingerprints] = useState<Record<string, boolean>>({});
  const [expandedDownstream, setExpandedDownstream] = useState<Record<string, boolean>>({});
  const [expectedDrawerOpen, setExpectedDrawerOpen] = useState(false);
  const [overbuildDrawerOpen, setOverbuildDrawerOpen] = useState(false);
  const [advisoryDrawerOpen, setAdvisoryDrawerOpen] = useState(false);
  const [recentFixes, setRecentFixes] = useState<RecentFixesResponse | null>(null);
  const [recentFixesOpen, setRecentFixesOpen] = useState(true);
  const [recentEditsExpanded, setRecentEditsExpanded] = useState<boolean | null>(null);
  const [mutingFingerprint, setMutingFingerprint] = useState<string | null>(null);
  const [reasonDraftFor, setReasonDraftFor] = useState<string | null>(null);
  const [muteReason, setMuteReason] = useState('');
  const [copyStatus, setCopyStatus] = useState<'idle' | 'copying' | 'copied' | 'error'>('idle');
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const fetchAlerts = useCallback(
    (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      setTriageError(null);

      const alertsPromise = api
        .getAlerts(
          { hide_legacy: hideLegacy, include_muted: includeMutedAlerts, plan_only: planOnly },
          signal,
        )
        .then((res) => ({ ok: true as const, value: res }))
        .catch((err: unknown) => ({ ok: false as const, error: err }));

      const triagePromise = api
        .getTriage(
          { hide_legacy: hideLegacy, include_muted: includeMutedAlerts, plan_only: planOnly },
          signal,
        )
        .then((res) => ({ ok: true as const, value: res }))
        .catch((err: unknown) => ({ ok: false as const, error: err }));

      const stationsPromise = api.listStations(signal).catch(() => null);
      const recentFixesPromise = fetchRecentFixes(signal);

      Promise.all([alertsPromise, triagePromise, stationsPromise, recentFixesPromise])
        .then(([alertsRes, triageRes, stationsRes, recentFixesRes]) => {
          if (signal?.aborted) return;

          if (recentFixesRes) {
            setRecentFixes(recentFixesRes);
          }

          if (alertsRes.ok) {
            setData(alertsRes.value);
            setAlertCounts({
              critical: alertsRes.value.critical_count,
              warning: alertsRes.value.warning_count,
              info: alertsRes.value.info_count,
            });
          } else {
            setError(
              alertsRes.error instanceof Error
                ? alertsRes.error.message
                : 'Unable to load alerts.',
            );
          }

          if (triageRes.ok) {
            setTriage(triageRes.value);
          } else {
            setTriage(null);
            setTriageError(
              triageRes.error instanceof Error
                ? triageRes.error.message
                : 'Unable to load root-cause triage.',
            );
          }

          if (stationsRes?.stations) {
            const stMap = new Map<string, StationDetail>();
            for (const st of stationsRes.stations) {
              stMap.set(st.station_id, st);
            }
            setStationsById(stMap);
          }
        })
        .finally(() => {
          if (!signal?.aborted) setLoading(false);
        });
    },
    [hideLegacy, planOnly, includeMutedAlerts, setAlertCounts],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    fetchAlerts(ctrl.signal);
    return () => ctrl.abort();
  }, [fetchAlerts, dataVersion]);

  const alertsByFingerprint = useMemo(() => {
    const map = new Map<string, ActionableAlertItem>();
    for (const al of (data?.alerts ?? []) as ActionableAlertItem[]) {
      map.set(al.fingerprint, al);
    }
    return map;
  }, [data?.alerts]);

  const matchesAlertFilters = useCallback(
    (
      al: ActionableAlertItem,
      extraText?: string,
    ): boolean => {
      if (category !== 'all' && al.category !== category) return false;
      const q = query.trim().toLowerCase();
      if (!q) return true;
      const st = al.entity_id ? stationsById.get(al.entity_id) : undefined;
      const hay = `${al.title} ${al.detail} ${al.diagnosis ?? ''} ${al.highlight_item_name ?? ''} ${al.fuel_budget_summary?.fuel_item_name ?? ''} ${al.code} ${al.category} ${al.entity_id ?? ''} ${st ? getStationRawName(st) : ''} ${st ? getStationConciseLabel(st) : ''} ${st?.parent_factory_name ?? ''} ${extraText ?? ''}`.toLowerCase();
      return hay.includes(q);
    },
    [category, query, stationsById],
  );

  const matchesIncidentFilters = useCallback(
    (incident: TriageIncident): boolean => {
      const alert = incident.alert as ActionableAlertItem;
      const downstreamHay = (incident.downstream_impacts ?? [])
        .map(
          (imp) =>
            `${imp.title} ${imp.code} ${imp.entity_id ?? ''} ${imp.entity_name ?? ''} ${imp.missing_item ?? ''} ${imp.detail}`,
        )
        .join(' ');
      const extraText = `${incident.root_cause_summary} ${(incident.score_reasons ?? []).join(' ')} ${downstreamHay}`;
      return matchesAlertFilters(alert, extraText);
    },
    [matchesAlertFilters],
  );

  const filteredAlerts = useMemo(() => {
    const all = (data?.alerts ?? []) as ActionableAlertItem[];
    return all.filter((al) => matchesAlertFilters(al));
  }, [data?.alerts, matchesAlertFilters]);

  const filteredTopFixes = useMemo(
    () => (triage?.top_fixes ?? []).filter(matchesIncidentFilters),
    [triage?.top_fixes, matchesIncidentFilters],
  );

  const filteredExpectedBackpressure = useMemo(
    () => (triage?.expected_backpressure ?? []).filter(matchesIncidentFilters),
    [triage?.expected_backpressure, matchesIncidentFilters],
  );

  const filteredExpectedOverbuild = useMemo(
    () => (triage?.expected_overbuild ?? []).filter(matchesIncidentFilters),
    [triage?.expected_overbuild, matchesIncidentFilters],
  );

  const filteredAdvisory = useMemo(
    () => (triage?.advisory ?? []).filter(matchesIncidentFilters),
    [triage?.advisory, matchesIncidentFilters],
  );

  const grouped = useMemo(() => {
    const groups: Record<AlertItem['severity'], ActionableAlertItem[]> = {
      critical: [],
      warning: [],
      info: [],
    };
    for (const alert of filteredAlerts) {
      groups[alert.severity].push(alert);
    }
    return groups;
  }, [filteredAlerts]);

  const hasActiveFilter = category !== 'all' || query.trim().length > 0;

  const toggleExpanded = (fingerprint: string) => {
    setExpandedFingerprints((prev) => ({
      ...prev,
      [fingerprint]: !prev[fingerprint],
    }));
  };

  const toggleTopFixExpanded = (fingerprint: string, currentlyExpanded: boolean) => {
    setTopFixExpanded((prev) => ({
      ...prev,
      [fingerprint]: !currentlyExpanded,
    }));
  };

  const toggleDownstream = (fingerprint: string) => {
    setExpandedDownstream((prev) => ({
      ...prev,
      [fingerprint]: !prev[fingerprint],
    }));
  };

  const handleCopyTriageBrief = async () => {
    if (copyStatus === 'copying') return;
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    setCopyStatus('copying');
    try {
      const markdown = await api.getTriageMarkdown({
        hide_legacy: hideLegacy,
        include_muted: includeMutedAlerts,
        plan_only: planOnly,
      });
      await copyTextToClipboard(markdown);
      setCopyStatus('copied');
      copyTimerRef.current = window.setTimeout(() => {
        setCopyStatus('idle');
        copyTimerRef.current = null;
      }, 2200);
    } catch (err: unknown) {
      setCopyStatus('error');
      setError(
        err instanceof Error ? err.message : 'Unable to copy triage brief to clipboard.',
      );
      copyTimerRef.current = window.setTimeout(() => {
        setCopyStatus('idle');
        copyTimerRef.current = null;
      }, 2500);
    }
  };

  const handleMuteAction = async (
    fingerprint: string,
    muted: boolean,
    durationHours?: number | null,
    reason?: string | null,
  ) => {
    setMutingFingerprint(fingerprint);
    try {
      await api.muteAlert(fingerprint, {
        muted,
        duration_hours: durationHours ?? null,
        reason: reason?.trim() || null,
      });
      setReasonDraftFor(null);
      setMuteReason('');
      bumpDataVersion();
      fetchAlerts();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Unable to update alert mute status.');
    } finally {
      setMutingFingerprint(null);
    }
  };

  const handleShowOnMap = (alert: ActionableAlertItem) => {
    const factoryId =
      alert.related_factory_id ?? (alert.entity_type === 'factory' ? alert.entity_id : null);
    const trainId =
      alert.related_train_id ?? (alert.entity_type === 'train' ? alert.entity_id : null);

    if (factoryId && alert.entity_type === 'factory') {
      setSelectedFactoryId(factoryId);
    } else if (trainId && alert.entity_type === 'train') {
      setSelectedTrainId(trainId);
    } else if (alert.entity_type === 'station' && alert.entity_id) {
      setSelectedStationId(alert.entity_id);
    } else if (factoryId) {
      setSelectedFactoryId(factoryId);
    }

    if (alert.pos_m) {
      focusMapOn(
        {
          x: alert.pos_m.x,
          y: alert.pos_m.y,
          zoom: 0.55,
          entityType:
            alert.entity_type === 'factory' ||
            alert.entity_type === 'train' ||
            alert.entity_type === 'station'
              ? alert.entity_type
              : 'point',
          entityId: alert.entity_id ?? null,
          label: alert.title,
        },
        true,
      );
    } else {
      setActiveView('map');
    }
    setAlertDrawerOpen(false);
  };

  const handleOpen3D = (factoryId: string, highlightItemClass?: string | null) => {
    openFactory3D(factoryId, '3d');
    if (highlightItemClass) {
      setHighlightedItemClass(highlightItemClass);
    }
    setAlertDrawerOpen(false);
  };

  const handleOpen3DWithFixOverlay = (factoryId: string, fixOverlayId: string) => {
    open3DWithFixOverlay(factoryId, fixOverlayId);
    setAlertDrawerOpen(false);
  };

  const handleInspectTrain = (alert: ActionableAlertItem, trainId: string) => {
    setSelectedTrainId(trainId);
    if (getViewById('trains')) {
      setActiveView('trains');
    } else if (alert.pos_m) {
      focusMapOn(
        {
          x: alert.pos_m.x,
          y: alert.pos_m.y,
          zoom: 0.55,
          entityType: 'train',
          entityId: trainId,
          label: alert.title,
        },
        true,
      );
    } else {
      setActiveView('map');
    }
    setAlertDrawerOpen(false);
  };

  const handleStageQuickFix = (op: StagedPatchOperation) => {
    const snapId = activeSnapshotId ?? triage?.snapshot_id ?? data?.snapshot_id ?? null;
    if (snapId === null) {
      setError('No active snapshot available to stage patch operation.');
      return;
    }
    stageOperation(snapId, op);
    setPatchReviewOpen(true);
    setAlertDrawerOpen(false);
  };

  const handleInspectCircuit = (circuitId: number) => {
    setSelectedPowerCircuitId(circuitId);
    if (getViewById('power')) {
      setActiveView('power');
    } else {
      setActiveView('map');
    }
    setAlertDrawerOpen(false);
  };

  const resolveDownstreamFactoryId = (impact: TriageDownstreamImpact): string | null => {
    const matched = alertsByFingerprint.get(impact.fingerprint);
    if (matched) {
      if (matched.related_factory_id) return matched.related_factory_id;
      if (matched.entity_type === 'factory' && matched.entity_id) return matched.entity_id;
    }
    if (impact.entity_id) {
      const st = stationsById.get(impact.entity_id);
      if (st) {
        return st.parent_factory_id ?? null;
      }
      if (!matched || matched.entity_type === 'factory' || !matched.entity_type) {
        return impact.entity_id;
      }
    }
    return null;
  };

  const handleJumpToDownstreamImpact = (impact: TriageDownstreamImpact) => {
    const matched = alertsByFingerprint.get(impact.fingerprint);
    if (matched) {
      handleShowOnMap(matched);
      return;
    }
    if (impact.entity_id) {
      const st = stationsById.get(impact.entity_id);
      if (st) {
        setSelectedStationId(st.station_id);
        if (st.pos_m) {
          focusMapOn(
            {
              x: st.pos_m.x,
              y: st.pos_m.y,
              zoom: 0.55,
              entityType: 'station',
              entityId: st.station_id,
              label: impact.entity_name || impact.title,
            },
            true,
          );
        } else {
          setActiveView('map');
        }
        setAlertDrawerOpen(false);
        return;
      }
      setSelectedFactoryId(impact.entity_id);
    }
    setActiveView('map');
    setAlertDrawerOpen(false);
  };

  const getReferencedStation = (alert: ActionableAlertItem) => {
    if (alert.entity_id && stationsById.has(alert.entity_id)) {
      return stationsById.get(alert.entity_id)!;
    }
    if (alert.entity_type === 'station' && alert.entity_id) {
      return { station_id: alert.entity_id, name: alert.entity_id };
    }
    return null;
  };

  const renderDiagnosticWidgets = (alert: ActionableAlertItem) => {
    const heatStrip = alert.manifold_heat_strip ?? [];
    const showHeatStrip =
      heatStrip.length > 0 &&
      (alert.code === 'FLUID_MANIFOLD_SLOSHING' || heatStrip.length > 0);
    const fuelBudget = alert.fuel_budget_summary ?? null;

    if (!showHeatStrip && !fuelBudget) return null;

    return (
      <>
        {showHeatStrip && <ManifoldHeatStrip hops={heatStrip} />}
        {fuelBudget && <FuelBudgetDiagnosticCard summary={fuelBudget} />}
      </>
    );
  };

  const isDeadCircuitBurningAlert = (alert: ActionableAlertItem): boolean =>
    alert.code === 'GENERATOR_ISOLATED_BURNING_FUEL' ||
    Boolean(alert.fuel_budget_summary);

  // Renders strictly at most 3 high-signal header metadata badges per card
  const renderCardBadges = (
    alert: ActionableAlertItem,
    options?: {
      downstreamCount?: number;
      scoreTooltip?: string;
    },
  ) => {
    const downstreamCount = options?.downstreamCount ?? 0;
    const isDeadBurn = isDeadCircuitBurningAlert(alert);
    const typeLabel = humanizeAlertCode(alert.code, alert.category);
    const stabilityState = alert.stability_state ?? 'steady';
    const stabilityRange = formatStabilityRange(
      alert.efficiency_range_min,
      alert.efficiency_range_max,
    );
    const hasSaveCounts =
      typeof alert.active_snapshots_count === 'number' &&
      Number.isFinite(alert.active_snapshots_count) &&
      typeof alert.window_snapshots_count === 'number' &&
      Number.isFinite(alert.window_snapshots_count) &&
      alert.window_snapshots_count > 0;
    const isNonSteady = stabilityState === 'batch_wave' || stabilityState === 'oscillating';
    const tooltipParts = [
      `${alert.category.toUpperCase()} · ${alert.code}`,
      options?.scoreTooltip,
      downstreamCount > 0 && isNonSteady
        ? `+${downstreamCount} downstream ${downstreamCount === 1 ? 'alert' : 'alerts'}`
        : null,
      alert.inferred ? 'Estimated from save' : null,
    ].filter(Boolean);
    const typeTooltip = tooltipParts.join(' | ');
    const sharedPipes = alert.fuel_budget_summary?.shared_pipe_network_ids ?? [];

    let thirdBadge: JSX.Element | null = null;
    if (alert.muted) {
      thirdBadge = (
        <span className="inline-flex items-center gap-1 rounded border border-slate-600 bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
          <BellOff className="h-2.5 w-2.5" />
          Muted
        </span>
      );
    } else if (stabilityState === 'batch_wave') {
      const waveLabel = stabilityRange
        ? `Batch Wave (${stabilityRange.text})`
        : 'Batch Wave';
      thirdBadge = (
        <span
          title="Factory swings sharply between train/batch deliveries rather than staying steadily starved."
          className="cad-num inline-flex cursor-help items-center gap-1 rounded border border-violet-400/50 bg-gradient-to-r from-amber-500/20 to-violet-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-100"
        >
          <Activity className="h-2.5 w-2.5 text-violet-300" />
          {waveLabel}
        </span>
      );
    } else if (stabilityState === 'oscillating') {
      const oscLabel = hasSaveCounts
        ? `Oscillating (${alert.active_snapshots_count}/${alert.window_snapshots_count} saves)`
        : 'Oscillating';
      const oscTooltip = stabilityRange
        ? `Alert has flipped on and off across recent saves. Efficiency range: ${stabilityRange.text}.`
        : 'Alert has flipped on and off across recent saves.';
      thirdBadge = (
        <span
          title={oscTooltip}
          className="cad-num inline-flex cursor-help items-center gap-1 rounded border border-amber-400/50 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-200"
        >
          <Activity className="h-2.5 w-2.5 text-amber-300" />
          {oscLabel}
        </span>
      );
    } else if (downstreamCount > 0) {
      thirdBadge = (
        <span
          title={`Fixing this unlocks +${downstreamCount} downstream ${
            downstreamCount === 1 ? 'alert' : 'alerts'
          }`}
          className="cad-num inline-flex items-center gap-1 rounded border border-fuchsia-500/45 bg-fuchsia-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-fuchsia-200"
        >
          <GitBranch className="h-2.5 w-2.5" />+{downstreamCount} affected
        </span>
      );
    } else if (sharedPipes.length > 0) {
      thirdBadge = (
        <span
          title={`Shares PipeNet ${sharedPipes.map((id) => `#${id}`).join(', ')} with main-grid generators`}
          className="inline-flex items-center gap-1 rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-200"
        >
          <Droplets className="h-2.5 w-2.5" />
          Shared Pipe
        </span>
      );
    } else if (alert.quick_fix_op) {
      thirdBadge = (
        <span className="inline-flex items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200">
          <Wrench className="h-2.5 w-2.5" />
          1-Click Fix
        </span>
      );
    } else if (alert.is_legacy) {
      thirdBadge = <LegacyBadge />;
    }

    return (
      <>
        <SeverityBadge severity={alert.severity} />
        <span
          title={typeTooltip}
          className={`inline-flex cursor-help items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] font-medium ${
            isDeadBurn
              ? 'border-fuchsia-400/50 bg-fuchsia-500/15 text-amber-100'
              : 'border-[#243349] bg-slate-800/85 text-slate-200'
          }`}
        >
          {isDeadBurn && <Flame className="h-2.5 w-2.5 text-fuchsia-300" />}
          {typeLabel}
        </span>
        {thirdBadge}
      </>
    );
  };

  const renderPrimaryQuickAction = (alert: ActionableAlertItem) => {
    const factoryId =
      alert.related_factory_id ??
      (alert.entity_type === 'factory' ? alert.entity_id : null);
    const trainId =
      alert.related_train_id ??
      (alert.entity_type === 'train' ? alert.entity_id : null);
    const circuitId =
      alert.related_circuit_id !== null && alert.related_circuit_id !== undefined
        ? alert.related_circuit_id
        : null;
    const fixOverlayId = alert.fix_overlay_id ?? null;

    if (fixOverlayId && factoryId) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleOpen3DWithFixOverlay(factoryId, fixOverlayId);
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-indigo-400/65 bg-gradient-to-r from-indigo-500/25 to-cyan-500/25 px-2 py-1 font-mono text-[10px] font-semibold text-cyan-100 transition hover:from-indigo-500/35 hover:to-cyan-500/35"
        >
          <Box className="h-3 w-3 text-cyan-300" />
          Show Fix in 3D
        </button>
      );
    }
    if (alert.quick_fix_op) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleStageQuickFix(alert.quick_fix_op!);
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-emerald-400/55 bg-emerald-500/15 px-2 py-1 font-mono text-[10px] font-medium text-emerald-100 hover:bg-emerald-500/25"
        >
          <Wrench className="h-3 w-3 text-emerald-300" />
          {alert.quick_fix_label || 'Stage Fix'}
        </button>
      );
    }
    if (alert.highlight_item_class && factoryId) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleOpen3D(factoryId, alert.highlight_item_class);
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-cyan-400/50 bg-cyan-500/15 px-2 py-1 font-mono text-[10px] font-medium text-cyan-100 hover:bg-cyan-500/25"
        >
          <Sparkles className="h-3 w-3 text-cyan-300" />
          3D Item Path
        </button>
      );
    }
    if (factoryId) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleOpen3D(factoryId);
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-1 font-mono text-[10px] text-cyan-200 hover:bg-cyan-500/20"
        >
          <Box className="h-3 w-3" />
          Open 3D
        </button>
      );
    }
    if (circuitId !== null) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleInspectCircuit(circuitId);
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-amber-400/50 bg-amber-500/15 px-2 py-1 font-mono text-[10px] text-amber-100 hover:bg-amber-500/25"
        >
          <Zap className="h-3 w-3 text-amber-300" />
          Circuit #{circuitId}
        </button>
      );
    }
    if (trainId) {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleInspectTrain(alert, trainId);
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[10px] text-sky-200 hover:bg-sky-500/20"
        >
          <TrainFront className="h-3 w-3" />
          Train
        </button>
      );
    }
    if (alert.pos_m || alert.entity_type === 'station') {
      return (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleShowOnMap(alert);
          }}
          className="inline-flex shrink-0 items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 font-mono text-[10px] text-amber-200 hover:bg-amber-500/20"
        >
          <MapPin className="h-3 w-3" />
          Map
        </button>
      );
    }
    return null;
  };

  // Single unified footer action row: merges Show Fix in 3D / Open 3D so they never both appear
  const renderFooterActions = (
    alert: ActionableAlertItem,
    options?: { omitPrimary3D?: boolean },
  ) => {
    const isBusy = mutingFingerprint === alert.fingerprint;
    const showReasonBox = reasonDraftFor === alert.fingerprint;
    const factoryId =
      alert.related_factory_id ??
      (alert.entity_type === 'factory' ? alert.entity_id : null);
    const trainId =
      alert.related_train_id ??
      (alert.entity_type === 'train' ? alert.entity_id : null);
    const circuitId =
      alert.related_circuit_id !== null && alert.related_circuit_id !== undefined
        ? alert.related_circuit_id
        : null;
    const fixOverlayId = alert.fix_overlay_id ?? null;
    const canShowFixIn3D = Boolean(!options?.omitPrimary3D && fixOverlayId && factoryId);
    const canHighlightItemIn3D = Boolean(
      !options?.omitPrimary3D && !canShowFixIn3D && alert.highlight_item_class && factoryId,
    );
    const canOpen3DFallback = Boolean(
      !options?.omitPrimary3D && !canShowFixIn3D && !canHighlightItemIn3D && factoryId,
    );
    const hasQuickFix = Boolean(alert.quick_fix_op);
    const canShowOnMap = Boolean(
      alert.pos_m ||
        alert.entity_type === 'factory' ||
        alert.entity_type === 'train' ||
        alert.entity_type === 'station' ||
        factoryId,
    );
    const canInspectTrain = Boolean(trainId);

    return (
      <>
        <div
          onClick={(e) => e.stopPropagation()}
          className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-[#1e2a3d] pt-2"
        >
          <div className="flex flex-wrap items-center gap-1.5">
            {canShowFixIn3D && factoryId && fixOverlayId && (
              <button
                type="button"
                onClick={() => handleOpen3DWithFixOverlay(factoryId, fixOverlayId)}
                className="inline-flex items-center gap-1.5 rounded border border-indigo-400/65 bg-gradient-to-r from-indigo-500/25 to-cyan-500/25 px-2.5 py-1 font-mono text-[11px] font-semibold text-cyan-100 shadow-sm transition hover:from-indigo-500/35 hover:to-cyan-500/35"
              >
                <Box className="h-3.5 w-3.5 text-cyan-300" />
                Show Fix in 3D
              </button>
            )}
            {canHighlightItemIn3D && factoryId && alert.highlight_item_class && (
              <button
                type="button"
                onClick={() => handleOpen3D(factoryId, alert.highlight_item_class)}
                className="inline-flex items-center gap-1.5 rounded border border-cyan-400/50 bg-cyan-500/15 px-2.5 py-1 font-mono text-[11px] font-medium text-cyan-100 hover:bg-cyan-500/25"
              >
                <Sparkles className="h-3 w-3 text-cyan-300" />
                Highlight {alert.highlight_item_name || alert.highlight_item_class} in 3D
              </button>
            )}
            {canOpen3DFallback && factoryId && (
              <button
                type="button"
                onClick={() => handleOpen3D(factoryId)}
                className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-1 font-mono text-[11px] text-cyan-200 hover:bg-cyan-500/20"
              >
                <Box className="h-3 w-3" />
                Open 3D
              </button>
            )}
            {hasQuickFix && alert.quick_fix_op && (
              <button
                type="button"
                onClick={() => handleStageQuickFix(alert.quick_fix_op!)}
                className="inline-flex items-center gap-1 rounded border border-emerald-400/55 bg-emerald-500/15 px-2 py-1 font-mono text-[11px] font-medium text-emerald-100 hover:bg-emerald-500/25"
              >
                <Wrench className="h-3 w-3 text-emerald-300" />
                {alert.quick_fix_label || 'Stage Fix'}
              </button>
            )}
            {circuitId !== null && (
              <button
                type="button"
                onClick={() => handleInspectCircuit(circuitId)}
                className="inline-flex items-center gap-1 rounded border border-amber-400/50 bg-amber-500/15 px-2 py-1 font-mono text-[11px] text-amber-100 hover:bg-amber-500/25"
              >
                <Zap className="h-3 w-3 text-amber-300" />
                Circuit #{circuitId}
              </button>
            )}
            {canShowOnMap && (
              <button
                type="button"
                onClick={() => handleShowOnMap(alert)}
                className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 font-mono text-[11px] text-amber-200 hover:bg-amber-500/20"
              >
                <MapPin className="h-3 w-3" />
                Show on Map
              </button>
            )}
            {canInspectTrain && trainId && (
              <button
                type="button"
                onClick={() => handleInspectTrain(alert, trainId)}
                className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[11px] text-sky-200 hover:bg-sky-500/20"
              >
                <TrainFront className="h-3 w-3" />
                Inspect Train
              </button>
            )}
          </div>

          <div className="flex items-center gap-1">
            {alert.muted ? (
              <button
                type="button"
                disabled={isBusy}
                onClick={() => handleMuteAction(alert.fingerprint, false)}
                className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 font-mono text-[10px] text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-50"
              >
                <Volume2 className="h-3 w-3" />
                Unmute
              </button>
            ) : (
              <>
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => handleMuteAction(alert.fingerprint, true, 1)}
                  className="inline-flex items-center gap-1 rounded border border-[#243349] bg-[#0b1019] px-2 py-1 font-mono text-[10px] text-slate-300 hover:border-slate-500 hover:text-white disabled:opacity-50"
                  title="Snooze for 1 hour"
                >
                  <Clock className="h-3 w-3" />
                  1h
                </button>
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => handleMuteAction(alert.fingerprint, true, 24)}
                  className="inline-flex items-center gap-1 rounded border border-[#243349] bg-[#0b1019] px-2 py-1 font-mono text-[10px] text-slate-300 hover:border-slate-500 hover:text-white disabled:opacity-50"
                  title="Snooze for 24 hours"
                >
                  24h
                </button>
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() =>
                    setReasonDraftFor(showReasonBox ? null : alert.fingerprint)
                  }
                  className="inline-flex items-center gap-1 rounded border border-[#243349] bg-[#0b1019] px-2 py-1 font-mono text-[10px] text-slate-300 hover:border-rose-500/50 hover:text-rose-200 disabled:opacity-50"
                  title="Mute alert indefinitely with optional reason"
                >
                  <BellOff className="h-3 w-3" />
                  Mute
                </button>
              </>
            )}
          </div>
        </div>

        {showReasonBox && (
          <div
            onClick={(e) => e.stopPropagation()}
            className="mt-2.5 flex items-center gap-2 border-t border-[#1e2a3d] pt-2.5"
          >
            <input
              type="text"
              value={muteReason}
              onChange={(e) => setMuteReason(e.target.value)}
              placeholder="Optional mute reason (e.g. intentionally buffered)"
              className="flex-1 rounded border border-[#243349] bg-[#080c12] px-2.5 py-1 text-xs text-slate-100 placeholder-slate-500 focus:border-amber-400 focus:outline-none"
            />
            <button
              type="button"
              disabled={isBusy}
              onClick={() =>
                handleMuteAction(alert.fingerprint, true, null, muteReason)
              }
              className="rounded border border-rose-500/45 bg-rose-500/15 px-2.5 py-1 font-mono text-[11px] text-rose-200 hover:bg-rose-500/25 disabled:opacity-50"
            >
              Confirm Mute
            </button>
          </div>
        )}
      </>
    );
  };

  const renderDownstreamSubPanel = (incident: TriageIncident) => {
    const impacts = incident.downstream_impacts ?? [];
    const totalCount = Math.max(incident.downstream_count, impacts.length);
    if (totalCount === 0) return null;

    const fp = incident.alert.fingerprint;
    const isOpen = Boolean(expandedDownstream[fp]);

    return (
      <div className="mt-2.5 rounded-md border border-fuchsia-500/25 bg-[#0b101b]">
        <button
          type="button"
          onClick={() => toggleDownstream(fp)}
          aria-expanded={isOpen}
          className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition hover:bg-fuchsia-500/10"
        >
          <span className="inline-flex items-center gap-1.5 font-mono text-[11px] font-medium text-fuchsia-200">
            <GitBranch className="h-3.5 w-3.5 text-fuchsia-300" />
            Affected Downstream Factories / Alerts ({totalCount})
          </span>
          <span className="inline-flex items-center gap-1 font-mono text-[10px] text-slate-400">
            {isOpen ? (
              <>
                <ChevronDown className="h-3.5 w-3.5 text-fuchsia-300" />
                Hide
              </>
            ) : (
              <>
                <ChevronRight className="h-3.5 w-3.5 text-slate-400" />
                Inspect
              </>
            )}
          </span>
        </button>

        {isOpen && (
          <div className="space-y-1.5 border-t border-fuchsia-500/20 p-2.5">
            {impacts.length === 0 ? (
              <div className="px-2 py-1 font-mono text-[11px] text-slate-400">
                {totalCount} downstream alerts collapsed into this root cause.
              </div>
            ) : (
              impacts.map((impact) => {
                const targetFactoryId = resolveDownstreamFactoryId(impact);
                const matchedAlert = alertsByFingerprint.get(impact.fingerprint);
                return (
                  <div
                    key={impact.fingerprint}
                    onClick={() => handleJumpToDownstreamImpact(impact)}
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleJumpToDownstreamImpact(impact);
                      }
                    }}
                    className="group flex cursor-pointer items-start justify-between gap-2 rounded border border-[#1e2a3d] bg-[#080d15] px-2.5 py-2 transition hover:border-amber-500/45 hover:bg-[#0d1522]"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <SeverityBadge severity={impact.severity} />
                        <span
                          title={impact.code}
                          className="cursor-help font-mono text-[10px] text-slate-400"
                        >
                          {humanizeAlertCode(impact.code)}
                        </span>
                        {impact.entity_name && (
                          <span className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-200">
                            {impact.entity_name}
                          </span>
                        )}
                        {impact.missing_item && (
                          <span className="rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200">
                            Missing: {impact.missing_item}
                          </span>
                        )}
                      </div>
                      <div className="mt-1 text-xs font-medium text-slate-200 group-hover:text-amber-100">
                        {impact.title}
                      </div>
                      {impact.detail && (
                        <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">
                          {impact.detail}
                        </p>
                      )}
                    </div>

                    <div
                      className="flex shrink-0 items-center gap-1 pt-0.5"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        onClick={() => handleJumpToDownstreamImpact(impact)}
                        className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-1 font-mono text-[10px] text-amber-200 hover:bg-amber-500/20"
                        title="Jump to factory or alert on map"
                      >
                        <MapPin className="h-2.5 w-2.5" />
                        Map
                      </button>
                      {targetFactoryId && (
                        <button
                          type="button"
                          onClick={() =>
                            handleOpen3D(
                              targetFactoryId,
                              matchedAlert?.highlight_item_class ?? null,
                            )
                          }
                          className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-1 font-mono text-[10px] text-cyan-200 hover:bg-cyan-500/20"
                          title="Open affected factory in 3D view"
                        >
                          <Box className="h-2.5 w-2.5" />
                          3D
                        </button>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        )}
      </div>
    );
  };

  const renderTopFixCard = (incident: TriageIncident, index: number) => {
    const alert = incident.alert as ActionableAlertItem;
    const isExpanded = topFixExpanded[alert.fingerprint] ?? index === 0;
    const referencedStation = getReferencedStation(alert);
    const recommendedActions = alert.recommended_actions ?? [];
    const roundedScore = Math.round(incident.priority_score);
    const scoreReasons = incident.score_reasons ?? [];
    const scoreTooltip =
      scoreReasons.length > 0
        ? `Priority Score ${roundedScore}/100: ${scoreReasons.join(' | ')}`
        : `Priority Score ${roundedScore}/100`;

    const primaryCalloutText = deduplicateDiagnosis(
      incident.root_cause_summary,
      alert.diagnosis,
      alert.detail,
    );
    const fuelBudget = alert.fuel_budget_summary ?? null;
    const heatStrip = alert.manifold_heat_strip ?? [];
    const headerFactoryId =
      alert.related_factory_id ??
      (alert.entity_type === 'factory' ? alert.entity_id : null);
    const hasHeader3DCta = Boolean(
      isExpanded && headerFactoryId && (alert.fix_overlay_id || alert.highlight_item_class),
    );

    return (
      <article
        key={alert.fingerprint}
        onClick={
          !isExpanded
            ? () => toggleTopFixExpanded(alert.fingerprint, isExpanded)
            : undefined
        }
        className={`cad-surface rounded-md border-l-2 transition-colors hover:border-[#2c3f5c] ${getSeverityBorderAccent(alert.severity)} ${
          isExpanded ? 'p-3' : 'cursor-pointer px-3.5 py-2.5'
        } ${alert.muted ? 'opacity-65' : ''}`}
      >
        {/* Top Row: Rank + max 3 high-signal badges + Primary 3D CTA (when expanded) + Expand/Collapse toggle */}
        <div className="flex items-start justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span
              title={scoreTooltip}
              className={`cad-num inline-flex cursor-help items-center rounded border px-1.5 py-0.5 font-mono text-[11px] font-bold tracking-tight ${getRankBadgeClass(incident.rank, alert.severity)}`}
            >
              #{incident.rank}
            </span>
            {renderCardBadges(alert, {
              downstreamCount: incident.downstream_count,
              scoreTooltip,
            })}
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {hasHeader3DCta && renderPrimaryQuickAction(alert)}
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                toggleTopFixExpanded(alert.fingerprint, isExpanded);
              }}
              aria-expanded={isExpanded}
              className="inline-flex shrink-0 items-center gap-1 rounded border border-[#243349] bg-[#0b1019] px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-500 hover:text-white"
              title={isExpanded ? 'Collapse fix details' : 'Expand fix details'}
            >
              {isExpanded ? (
                <>
                  <ChevronDown className="h-3 w-3 text-cyan-300" />
                  Less
                </>
              ) : (
                <>
                  <ChevronRight className="h-3 w-3 text-slate-400" />
                  Details
                </>
              )}
            </button>
          </div>
        </div>

        {/* Collapsed Scannable Summary Row (#2+ by default) */}
        {!isExpanded ? (
          <div className="mt-1.5 flex items-center justify-between gap-3">
            <div className="min-w-0 flex-1">
              <h3 className="truncate text-[13px] font-semibold text-slate-100">
                {alert.title}
              </h3>
              {fuelBudget ? (
                <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[10px] text-amber-200/90">
                  <span className="cad-num font-semibold">
                    Wasting ~{formatCompactMetric(fuelBudget.wasted_fuel_per_min)}{' '}
                    {fuelBudget.fuel_item_name || 'Fuel'}/min
                  </span>
                  <span className="text-slate-600">·</span>
                  <span className="cad-num text-fuchsia-200">
                    {formatCompactMetric(fuelBudget.wasted_capacity_mw)} MW into 0 MW
                  </span>
                  <span className="text-slate-600">·</span>
                  <span className="cad-num text-slate-400">
                    {fuelBudget.total_built_gens} built / {fuelBudget.max_supported_gens} max
                  </span>
                </div>
              ) : heatStrip.length > 0 ? (
                <MiniManifoldHeatStrip hops={heatStrip} />
              ) : (
                <p className="mt-0.5 line-clamp-1 text-xs text-slate-400">
                  {primaryCalloutText}
                </p>
              )}
            </div>
            {renderPrimaryQuickAction(alert)}
          </div>
        ) : (
          <>
            {/* Expanded Full Details (#1 by default) */}
            <h3 className="mt-1.5 text-sm font-semibold text-slate-100">{alert.title}</h3>

            {referencedStation && (
              <div className="mt-1">
                <StationPill
                  station={referencedStation}
                  size="sm"
                  onFactoryClick={(fid) => {
                    setSelectedFactoryId(fid);
                    setActiveView('map');
                    setAlertDrawerOpen(false);
                  }}
                />
              </div>
            )}

            {alert.muted && (alert.mute_reason || alert.muted_until) && (
              <div className="mt-1.5 rounded bg-[#0b1019] px-2.5 py-1 font-mono text-[10px] text-slate-400">
                {alert.mute_reason && <span>Reason: {alert.mute_reason}. </span>}
                {alert.muted_until && <span>Until: {alert.muted_until}</span>}
              </div>
            )}

            {/* Deduplicated Root-Cause Diagnosis Callout */}
            <div className="mt-2 rounded border border-cyan-500/25 border-l-2 border-l-cyan-400 bg-[#0c1421] px-2.5 py-2">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
                  <Stethoscope className="h-3 w-3" />
                  Root-Cause Diagnosis
                </span>
                <span
                  title={scoreTooltip}
                  className="cad-num cursor-help font-mono text-[10px] text-slate-400"
                >
                  Priority {roundedScore}/100
                </span>
              </div>
              <p className="mt-1 text-xs leading-snug text-slate-100">
                {primaryCalloutText}
              </p>
            </div>

            {/* Fluid Manifold Heat Strip & Dead-Circuit Fuel Budget */}
            {renderDiagnosticWidgets(alert)}

            {/* Numbered Recommended Actions */}
            {recommendedActions.length > 0 && (
              <div className="mt-2">
                <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-amber-300">
                  <ListChecks className="h-3 w-3" />
                  Recommended Actions
                </div>
                <ol className="mt-1 space-y-1">
                  {recommendedActions.map((step, idx) => (
                    <li
                      key={`${alert.fingerprint}-triage-step-${idx}`}
                      className="flex items-start gap-2 rounded border border-[#1a2536] bg-[#0b111c] px-2 py-1 text-[11px] leading-snug text-slate-300"
                    >
                      <span className="cad-num mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border border-amber-500/40 bg-amber-500/10 font-mono text-[10px] font-semibold text-amber-200">
                        {idx + 1}
                      </span>
                      <span>{step}</span>
                    </li>
                  ))}
                </ol>
              </div>
            )}

            {/* Expandable Affected Downstream Sub-Panel */}
            {renderDownstreamSubPanel(incident)}

            {/* Unified Deep-Link, 3D Fix & Snooze / Mute Footer */}
            {renderFooterActions(alert, { omitPrimary3D: hasHeader3DCta })}
          </>
        )}
      </article>
    );
  };

  const renderSecondaryIncidentCard = (
    incident: TriageIncident,
    accent: 'emerald' | 'sky' | 'slate',
  ) => {
    const alert = incident.alert as ActionableAlertItem;
    const isExpanded = Boolean(expandedFingerprints[alert.fingerprint]);
    const referencedStation = getReferencedStation(alert);
    const recommendedActions = alert.recommended_actions ?? [];
    const roundedScore = Math.round(incident.priority_score);
    const scoreReasons = incident.score_reasons ?? [];
    const scoreTooltip =
      scoreReasons.length > 0
        ? `Priority Score ${roundedScore}/100: ${scoreReasons.join(' | ')}`
        : `Priority Score ${roundedScore}/100`;
    const borderAccent =
      accent === 'emerald'
        ? 'border-l-emerald-500/70'
        : accent === 'slate'
          ? 'border-l-slate-400/60'
          : 'border-l-sky-400/70';
    const summaryText = deduplicateDiagnosis(
      incident.root_cause_summary,
      alert.diagnosis,
      alert.detail,
    );

    return (
      <article
        key={alert.fingerprint}
        onClick={() => toggleExpanded(alert.fingerprint)}
        className={`cad-surface cursor-pointer rounded-md border-l-2 p-3 transition-colors hover:border-[#2c3f5c] ${borderAccent} ${
          isExpanded ? 'ring-1 ring-[#2a3c58]' : ''
        } ${alert.muted ? 'opacity-65' : ''}`}
      >
        <div className="flex items-start justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {renderCardBadges(alert, {
              downstreamCount: incident.downstream_count,
              scoreTooltip,
            })}
          </div>

          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              toggleExpanded(alert.fingerprint);
            }}
            className="inline-flex shrink-0 items-center gap-1 rounded border border-[#243349] bg-[#0b1019] px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-500 hover:text-white"
            aria-expanded={isExpanded}
          >
            {isExpanded ? (
              <>
                <ChevronDown className="h-3 w-3 text-cyan-300" />
                Less
              </>
            ) : (
              <>
                <ChevronRight className="h-3 w-3 text-slate-400" />
                Details
              </>
            )}
          </button>
        </div>

        <h4 className="mt-2 text-xs font-semibold text-slate-100">{alert.title}</h4>

        {referencedStation && (
          <div className="mt-1.5" onClick={(e) => e.stopPropagation()}>
            <StationPill
              station={referencedStation}
              size="sm"
              onFactoryClick={(fid) => {
                setSelectedFactoryId(fid);
                setActiveView('map');
                setAlertDrawerOpen(false);
              }}
            />
          </div>
        )}

        <p className="mt-1 text-xs leading-relaxed text-slate-400">{summaryText}</p>

        {renderDiagnosticWidgets(alert)}

        {isExpanded && (
          <div
            onClick={(e) => e.stopPropagation()}
            className="mt-2.5 space-y-2.5 rounded-md border border-[#243349] bg-[#080d15] p-3"
          >
            {recommendedActions.length > 0 && (
              <div>
                <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-amber-300">
                  <ListChecks className="h-3 w-3" />
                  Notes &amp; Optional Actions
                </div>
                <ol className="mt-1.5 space-y-1">
                  {recommendedActions.map((step, idx) => (
                    <li
                      key={`${alert.fingerprint}-sec-step-${idx}`}
                      className="flex items-start gap-2 rounded border border-[#1a2536] bg-[#0b111c] px-2.5 py-1.5 text-xs text-slate-300"
                    >
                      <span className="cad-num mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border border-amber-500/40 bg-amber-500/10 font-mono text-[10px] font-semibold text-amber-200">
                        {idx + 1}
                      </span>
                      <span>{step}</span>
                    </li>
                  ))}
                </ol>
              </div>
            )}

            {renderDownstreamSubPanel(incident)}
          </div>
        )}

        {renderFooterActions(alert)}
      </article>
    );
  };

  const triageSummary = triage?.summary ?? null;
  const rawTotalCount = data?.alerts?.length ?? triageSummary?.raw_alert_count ?? 0;

  const resolvedFixesList = recentFixes?.resolved_fixes ?? [];
  const recentEditsList = recentFixes?.recent_edits ?? [];
  const recentActivityCount = resolvedFixesList.length + recentEditsList.length;
  const comparedSnapshots = recentFixes?.compared_snapshots ?? 0;
  const showEditsSubRow =
    recentEditsExpanded !== null
      ? recentEditsExpanded
      : resolvedFixesList.length === 0 && recentEditsList.length > 0;

  const handleOpenFactoryFromVerification = (factoryId: string) => {
    setSelectedFactoryId(factoryId);
    setActiveView('map');
    setAlertDrawerOpen(false);
  };

  const renderFixProofChips = (metrics: FixProofMetric[], keyPrefix: string) => {
    if (!Array.isArray(metrics) || metrics.length === 0) return null;
    return (
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        {metrics.map((m, idx) => (
          <span
            key={`${keyPrefix}-metric-${idx}`}
            className={`cad-num inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] ${
              m.improved
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                : 'border-rose-500/40 bg-rose-500/15 text-rose-200'
            }`}
          >
            <span className="text-slate-300">{m.label}:</span>
            <span>
              {m.before_value} -&gt; {m.after_value}
            </span>
            {m.delta_text && (
              <span className="font-semibold">({m.delta_text})</span>
            )}
          </span>
        ))}
      </div>
    );
  };

  const renderRecentFixesBanner = () => {
    if (comparedSnapshots <= 1 && recentActivityCount === 0) return null;
    if (recentActivityCount === 0) return null;

    return (
      <section className="overflow-hidden rounded-md border border-emerald-500/35 bg-[#081513]">
        <button
          type="button"
          onClick={() => setRecentFixesOpen((prev) => !prev)}
          aria-expanded={recentFixesOpen}
          className="flex w-full items-center justify-between gap-3 px-3.5 py-2.5 text-left transition hover:bg-emerald-500/10"
        >
          <div className="flex min-w-0 items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2 font-mono text-xs font-semibold text-emerald-200">
                <span>Recently Fixed &amp; Build Edits ({recentActivityCount})</span>
                {resolvedFixesList.length > 0 && (
                  <span className="cad-num rounded border border-emerald-500/45 bg-emerald-500/20 px-1.5 py-0.25 text-[10px] text-emerald-100">
                    {resolvedFixesList.length} verified
                  </span>
                )}
                {recentEditsList.length > 0 && (
                  <span className="cad-num rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.25 text-[10px] text-amber-200">
                    {recentEditsList.length} {recentEditsList.length === 1 ? 'edit' : 'edits'}
                  </span>
                )}
              </div>
              <div className="text-[11px] text-emerald-300/75">
                Auto-verified across the last {Math.max(2, comparedSnapshots)} autosaves
              </div>
            </div>
          </div>

          <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] text-slate-300">
            {recentFixesOpen ? (
              <>
                <ChevronDown className="h-4 w-4 text-emerald-300" />
                Hide
              </>
            ) : (
              <>
                <ChevronRight className="h-4 w-4 text-emerald-300" />
                Show
              </>
            )}
          </span>
        </button>

        {recentFixesOpen && (
          <div className="space-y-2.5 border-t border-emerald-500/25 p-3">
            {resolvedFixesList.length > 0 && (
              <div className="space-y-2">
                {resolvedFixesList.map((fix) => (
                  <div
                    key={`${fix.fingerprint}-${fix.resolved_at_snapshot_id}`}
                    className="rounded border border-emerald-500/25 bg-[#0a1218] p-2.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="inline-flex items-center gap-1 rounded border border-emerald-500/50 bg-emerald-500/20 px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase tracking-wider text-emerald-100">
                          <Check className="h-2.5 w-2.5" />
                          FIXED
                        </span>
                        <SeverityBadge severity={fix.severity} />
                        <span
                          title={fix.code}
                          className="cursor-help font-mono text-[10px] text-slate-400"
                        >
                          {humanizeAlertCode(fix.code, fix.category)}
                        </span>
                      </div>

                      <span
                        title={`Snapshot #${fix.last_seen_snapshot_id} -> #${fix.resolved_at_snapshot_id}`}
                        className="cad-num inline-flex items-center gap-1 font-mono text-[10px] text-slate-400"
                      >
                        <Clock className="h-2.5 w-2.5 text-emerald-400/80" />
                        {formatElapsedPlaytime(fix.play_duration_delta_sec)}
                      </span>
                    </div>

                    <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2">
                      <div className="text-xs font-semibold text-slate-100">{fix.title}</div>
                      {fix.related_factory_id && (
                        <div className="flex shrink-0 items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() =>
                              handleOpenFactoryFromVerification(fix.related_factory_id!)
                            }
                            className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] text-sky-200 transition hover:bg-sky-500/20"
                          >
                            <MapPin className="h-2.5 w-2.5" />
                            {fix.factory_name || fix.related_factory_id}
                          </button>
                          <button
                            type="button"
                            onClick={() => handleOpen3D(fix.related_factory_id!)}
                            className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 transition hover:bg-cyan-500/20"
                          >
                            <Box className="h-2.5 w-2.5" />
                            3D
                          </button>
                        </div>
                      )}
                    </div>

                    {renderFixProofChips(
                      fix.metrics,
                      `fix-${fix.fingerprint}-${fix.resolved_at_snapshot_id}`,
                    )}
                  </div>
                ))}
              </div>
            )}

            {recentEditsList.length > 0 && (
              <div className="overflow-hidden rounded border border-amber-500/25 bg-[#0b111a]">
                <button
                  type="button"
                  onClick={() => setRecentEditsExpanded(!showEditsSubRow)}
                  aria-expanded={showEditsSubRow}
                  className="flex w-full items-center justify-between gap-2 px-2.5 py-1.5 text-left transition hover:bg-amber-500/10"
                >
                  <span className="inline-flex items-center gap-1.5 font-mono text-[11px] font-semibold text-amber-200">
                    <Wrench className="h-3 w-3 text-amber-400" />
                    Detected Build Edits ({recentEditsList.length})
                  </span>
                  <span className="inline-flex items-center gap-1 font-mono text-[10px] text-slate-400">
                    {showEditsSubRow ? (
                      <>
                        <ChevronDown className="h-3.5 w-3.5 text-amber-300" />
                        Hide
                      </>
                    ) : (
                      <>
                        <ChevronRight className="h-3.5 w-3.5 text-slate-400" />
                        Inspect
                      </>
                    )}
                  </span>
                </button>

                {showEditsSubRow && (
                  <div className="space-y-1.5 border-t border-amber-500/20 p-2">
                    {recentEditsList.map((edit) => (
                      <div
                        key={`${edit.factory_id}-${edit.before_snapshot_id}-${edit.after_snapshot_id}`}
                        className="rounded border border-[#1e2a3d] bg-[#080d15] px-2.5 py-2"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="text-xs text-slate-200">
                            <span className="font-mono text-[10px] font-semibold uppercase text-amber-300">
                              Build change detected on{' '}
                            </span>
                            <button
                              type="button"
                              onClick={() => handleOpenFactoryFromVerification(edit.factory_id)}
                              className="font-semibold text-sky-300 hover:underline"
                            >
                              {edit.factory_name}
                            </button>
                            {edit.change_summary && (
                              <span className="ml-1 font-mono text-[11px] text-amber-200">
                                ({edit.change_summary})
                              </span>
                            )}
                          </div>
                          <span
                            title={`Snapshot #${edit.before_snapshot_id} -> #${edit.after_snapshot_id}`}
                            className="cad-num shrink-0 font-mono text-[10px] text-slate-400"
                          >
                            {formatElapsedPlaytime(edit.play_duration_delta_sec)}
                          </span>
                        </div>

                        {renderFixProofChips(
                          edit.impact_metrics,
                          `edit-${edit.factory_id}-${edit.after_snapshot_id}`,
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </section>
    );
  };

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/60 backdrop-blur-[2px]"
      onClick={(e) => {
        if (e.target === e.currentTarget) setAlertDrawerOpen(false);
      }}
      role="dialog"
      aria-modal="true"
      aria-label="Alert Center"
    >
      <div className="cad-panel flex h-full w-full max-w-2xl flex-col border-l border-[#1e2a3d] shadow-2xl">
        {/* Header */}
        <div className="border-b border-[#1e2a3d] bg-[#0b1019] px-4 py-2.5">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded border border-rose-500/40 bg-rose-500/10 text-rose-400">
                <BellRing className="h-4 w-4" />
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-semibold text-slate-100">Alert Center</h2>
                  {planOnly && (
                    <span className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-200">
                      <span className="h-1.5 w-1.5 rounded-full bg-cyan-300" />
                      Scope: Plan Only
                    </span>
                  )}
                </div>
                <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10px]">
                  <span className="cad-num text-rose-300">
                    {data?.critical_count ?? 0} critical
                  </span>
                  <span className="text-slate-600">|</span>
                  <span className="cad-num text-amber-300">
                    {data?.warning_count ?? 0} warning
                  </span>
                  <span className="text-slate-600">|</span>
                  <span className="cad-num text-sky-300">{data?.info_count ?? 0} info</span>
                </div>
              </div>
            </div>

            <div className="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                onClick={handleCopyTriageBrief}
                disabled={copyStatus === 'copying'}
                className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded border px-2.5 py-1.5 font-mono text-[11px] font-medium transition disabled:opacity-60 ${
                  copyStatus === 'copied'
                    ? 'border-emerald-500/55 bg-emerald-500/15 text-emerald-200'
                    : copyStatus === 'error'
                      ? 'border-rose-500/55 bg-rose-500/15 text-rose-200'
                      : 'border-[#243349] bg-[#101826] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200'
                }`}
                title="Copy markdown summary"
              >
                {copyStatus === 'copying' ? (
                  <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                ) : copyStatus === 'copied' ? (
                  <Check className="h-3.5 w-3.5 text-emerald-300" />
                ) : (
                  <ClipboardCopy className="h-3.5 w-3.5" />
                )}
                <span>
                  {copyStatus === 'copied'
                    ? 'Copied'
                    : copyStatus === 'copying'
                      ? 'Copying...'
                      : 'Copy'}
                </span>
              </button>

              <button
                type="button"
                onClick={() => fetchAlerts()}
                className="rounded border border-[#1e2a3d] p-1.5 text-slate-400 hover:border-slate-600 hover:text-slate-100"
                title="Refresh alerts and triage"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              </button>
              <button
                type="button"
                onClick={() => setAlertDrawerOpen(false)}
                className="rounded border border-[#1e2a3d] p-1.5 text-slate-400 hover:border-slate-600 hover:text-slate-100"
                aria-label="Close alert center"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          {/* Mode Switcher: Top Fixes (Root Causes) vs All Raw Alerts */}
          <div
            className="mt-2 grid grid-cols-2 gap-1 rounded-md border border-[#1e2a3d] bg-[#070b11] p-1"
            role="tablist"
            aria-label="Alert Center view mode"
          >
            <button
              type="button"
              role="tab"
              aria-selected={viewMode === 'triage'}
              onClick={() => setViewMode('triage')}
              className={`inline-flex items-center justify-center gap-2 rounded px-3 py-1.5 font-mono text-xs font-semibold transition ${
                viewMode === 'triage'
                  ? 'border border-amber-500/45 bg-amber-500/15 text-amber-100 shadow-sm'
                  : 'border border-transparent text-slate-400 hover:bg-[#111927] hover:text-slate-200'
              }`}
            >
              <Layers className="h-3.5 w-3.5" />
              <span>Top Fixes (Root Causes)</span>
              <span
                className={`cad-num rounded px-1.5 py-0.5 text-[10px] ${
                  viewMode === 'triage'
                    ? 'bg-amber-500/25 text-amber-100'
                    : 'bg-slate-800 text-slate-300'
                }`}
              >
                {triageSummary ? triageSummary.action_required_count : 0}
              </span>
            </button>

            <button
              type="button"
              role="tab"
              aria-selected={viewMode === 'raw'}
              onClick={() => setViewMode('raw')}
              className={`inline-flex items-center justify-center gap-2 rounded px-3 py-1.5 font-mono text-xs font-semibold transition ${
                viewMode === 'raw'
                  ? 'border border-cyan-500/45 bg-cyan-500/15 text-cyan-100 shadow-sm'
                  : 'border border-transparent text-slate-400 hover:bg-[#111927] hover:text-slate-200'
              }`}
            >
              <BellRing className="h-3.5 w-3.5" />
              <span>All Raw Alerts</span>
              <span
                className={`cad-num rounded px-1.5 py-0.5 text-[10px] ${
                  viewMode === 'raw'
                    ? 'bg-cyan-500/25 text-cyan-100'
                    : 'bg-slate-800 text-slate-300'
                }`}
              >
                {rawTotalCount}
              </span>
            </button>
          </div>

          {/* Compact 1-line Triage Reduction Subtext */}
          {viewMode === 'triage' && triageSummary && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-slate-400">
              <span className="cad-num text-slate-300">
                {triageSummary.raw_alert_count} alerts
              </span>
              <ArrowRight className="h-3 w-3 shrink-0 text-amber-400" />
              <span className="cad-num font-semibold text-amber-200">
                {triageSummary.action_required_count} root{' '}
                {triageSummary.action_required_count === 1 ? 'cause' : 'causes'}
              </span>
              <span>
                (+{triageSummary.collapsed_downstream_count} downstream ·{' '}
                {triageSummary.expected_backpressure_count} full buffers
                {(triageSummary.expected_overbuild_count ??
                  triage?.expected_overbuild?.length ??
                  0) > 0
                  ? ` · ${
                      triageSummary.expected_overbuild_count ??
                      triage?.expected_overbuild?.length ??
                      0
                    } overbuild`
                  : ''}{' '}
                · {triageSummary.advisory_count} advisory)
              </span>
              {hasActiveFilter && (
                <span className="text-sky-300">
                  · showing {filteredTopFixes.length}
                </span>
              )}
            </div>
          )}

          {/* Filter & Toggles Toolbar */}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <div className="relative min-w-[180px] flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter by factory, item, or issue..."
                className="w-full rounded border border-[#243349] bg-[#080c12] py-1.5 pl-8 pr-2.5 text-xs text-slate-100 placeholder-slate-500 focus:border-amber-400 focus:outline-none"
              />
            </div>

            <button
              type="button"
              onClick={() => setHideLegacy(!hideLegacy)}
              className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 font-mono text-[11px] transition ${
                hideLegacy
                  ? 'border-amber-500/45 bg-amber-500/15 text-amber-200'
                  : 'border-[#243349] bg-[#0e141f] text-slate-400 hover:text-slate-200'
              }`}
            >
              <EyeOff className="h-3.5 w-3.5" />
              Hide Legacy
            </button>

            <button
              type="button"
              onClick={() => setIncludeMutedAlerts(!includeMutedAlerts)}
              className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 font-mono text-[11px] transition ${
                includeMutedAlerts
                  ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                  : 'border-[#243349] bg-[#0e141f] text-slate-400 hover:text-slate-200'
              }`}
            >
              <BellOff className="h-3.5 w-3.5" />
              Show Muted
            </button>
          </div>

          {/* Category Filter Chips */}
          <div className="mt-2 flex flex-wrap gap-1">
            {CATEGORIES.map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => setCategory(cat)}
                className={`rounded px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider transition ${
                  category === cat
                    ? 'bg-slate-200 text-slate-950 font-semibold'
                    : 'bg-[#121a28] text-slate-400 hover:text-slate-200'
                }`}
              >
                {cat}
              </button>
            ))}
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 space-y-3.5 overflow-y-auto p-4">
          {error && (
            <div className="rounded border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          )}

          {viewMode === 'triage' ? (
            <>
              {triageError && (
                <div className="rounded border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                  {triageError}
                </div>
              )}

              {loading && !triage && (
                <div className="flex items-center gap-2 py-12 font-mono text-xs text-slate-400">
                  <RefreshCw className="h-4 w-4 animate-spin text-amber-400" />
                  Computing root-cause triage rankings...
                </div>
              )}

              {triage && triageSummary && (
                <>
                  {/* Automatic Fix Verification & Build Edits Banner */}
                  {renderRecentFixesBanner()}

                  {/* Top Fixes Ranked List */}
                  {filteredTopFixes.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-[#1e2a3d] bg-[#0b1019] p-8 text-center">
                      <div className="font-mono text-xs font-semibold uppercase tracking-wider text-emerald-300">
                        {(triage.top_fixes ?? []).length === 0
                          ? 'No Action-Required Root Causes'
                          : 'No Matching Root Causes'}
                      </div>
                      <p className="mt-1 text-xs text-slate-400">
                        {(triage.top_fixes ?? []).length === 0
                          ? 'All urgent factory, train, and power root causes are currently clear.'
                          : 'No ranked root-cause incidents match the active category or search filter.'}
                      </p>
                    </div>
                  ) : (
                    <section className="space-y-2.5">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase tracking-wider text-amber-300">
                          <AlertTriangle className="h-3.5 w-3.5" />
                          <span>Ranked Root-Cause Fixes</span>
                          <span className="cad-num rounded bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300">
                            {filteredTopFixes.length}
                          </span>
                        </div>
                        <span className="font-mono text-[10px] text-slate-500">
                          Click any fix to expand details
                        </span>
                      </div>

                      <div className="space-y-2.5">
                        {filteredTopFixes.map((incident, idx) =>
                          renderTopFixCard(incident, idx),
                        )}
                      </div>
                    </section>
                  )}

                  {/* Collapsed-by-default Secondary Drawers */}
                  <div className="space-y-2.5 border-t border-[#1e2a3d] pt-4">
                    {/* Expected Back-Pressure (Full Buffers) Drawer */}
                    <section className="overflow-hidden rounded-md border border-emerald-500/25 bg-[#0a1119]">
                      <button
                        type="button"
                        onClick={() => setExpectedDrawerOpen((prev) => !prev)}
                        aria-expanded={expectedDrawerOpen}
                        className="flex w-full items-center justify-between gap-3 px-3.5 py-2.5 text-left transition hover:bg-emerald-500/10"
                      >
                        <div className="flex items-center gap-2">
                          <PackageCheck className="h-4 w-4 shrink-0 text-emerald-400" />
                          <div>
                            <div className="flex items-center gap-2 font-mono text-xs font-semibold text-emerald-200">
                              <span>
                                Expected Back-Pressure (Full Buffers) (
                                {filteredExpectedBackpressure.length})
                              </span>
                            </div>
                            <div className="text-[11px] text-slate-400">
                              Healthy full output buffers paused by downstream saturation
                            </div>
                          </div>
                        </div>

                        <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] text-slate-400">
                          {expectedDrawerOpen ? (
                            <>
                              <ChevronDown className="h-4 w-4 text-emerald-300" />
                              Collapse
                            </>
                          ) : (
                            <>
                              <ChevronRight className="h-4 w-4 text-slate-400" />
                              Expand
                            </>
                          )}
                        </span>
                      </button>

                      {expectedDrawerOpen && (
                        <div className="space-y-2 border-t border-emerald-500/20 p-3">
                          {filteredExpectedBackpressure.length === 0 ? (
                            <p className="py-2 text-center font-mono text-[11px] text-slate-500">
                              No expected back-pressure incidents match the current filter.
                            </p>
                          ) : (
                            filteredExpectedBackpressure.map((incident) =>
                              renderSecondaryIncidentCard(incident, 'emerald'),
                            )
                          )}
                        </div>
                      )}
                    </section>

                    {/* Expected Overbuild (Plan-Meeting Surplus Capacity) Drawer */}
                    {(triage.expected_overbuild?.length ?? 0) > 0 && (
                      <section className="overflow-hidden rounded-md border border-slate-500/30 bg-[#0a1119]">
                        <button
                          type="button"
                          onClick={() => setOverbuildDrawerOpen((prev) => !prev)}
                          aria-expanded={overbuildDrawerOpen}
                          className="flex w-full items-center justify-between gap-3 px-3.5 py-2.5 text-left transition hover:bg-slate-500/10"
                        >
                          <div className="flex items-center gap-2">
                            <CheckCircle2 className="h-4 w-4 shrink-0 text-slate-400" />
                            <div>
                              <div className="flex items-center gap-2 font-mono text-xs font-semibold text-slate-200">
                                <span>
                                  Expected Overbuild ({filteredExpectedOverbuild.length})
                                </span>
                              </div>
                              <div className="text-[11px] text-slate-400">
                                Plan-meeting factories with spare machine capacity running below
                                100% by design
                              </div>
                            </div>
                          </div>

                          <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] text-slate-400">
                            {overbuildDrawerOpen ? (
                              <>
                                <ChevronDown className="h-4 w-4 text-slate-300" />
                                Collapse
                              </>
                            ) : (
                              <>
                                <ChevronRight className="h-4 w-4 text-slate-400" />
                                Expand
                              </>
                            )}
                          </span>
                        </button>

                        {overbuildDrawerOpen && (
                          <div className="space-y-2 border-t border-slate-500/20 p-3">
                            <p className="rounded border border-[#1e2a3d] bg-[#080d15] px-2.5 py-1.5 font-mono text-[10px] text-slate-400">
                              These factories already meet or exceed their active plan output
                              targets, so lower machine utilization is expected and kept out of
                              Top Fixes.
                            </p>
                            {filteredExpectedOverbuild.length === 0 ? (
                              <p className="py-2 text-center font-mono text-[11px] text-slate-500">
                                No expected overbuild incidents match the current filter.
                              </p>
                            ) : (
                              filteredExpectedOverbuild.map((incident) =>
                                renderSecondaryIncidentCard(incident, 'slate'),
                              )
                            )}
                          </div>
                        )}
                      </section>
                    )}

                    {/* Advisory / Rail Hygiene Drawer */}
                    <section className="overflow-hidden rounded-md border border-sky-500/25 bg-[#0a1119]">
                      <button
                        type="button"
                        onClick={() => setAdvisoryDrawerOpen((prev) => !prev)}
                        aria-expanded={advisoryDrawerOpen}
                        className="flex w-full items-center justify-between gap-3 px-3.5 py-2.5 text-left transition hover:bg-sky-500/10"
                      >
                        <div className="flex items-center gap-2">
                          <Compass className="h-4 w-4 shrink-0 text-sky-400" />
                          <div>
                            <div className="flex items-center gap-2 font-mono text-xs font-semibold text-sky-200">
                              <span>
                                Advisory / Rail Hygiene ({filteredAdvisory.length})
                              </span>
                            </div>
                            <div className="text-[11px] text-slate-400">
                              Rail signal hygiene, optimization hints, and informational notices
                            </div>
                          </div>
                        </div>

                        <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] text-slate-400">
                          {advisoryDrawerOpen ? (
                            <>
                              <ChevronDown className="h-4 w-4 text-sky-300" />
                              Collapse
                            </>
                          ) : (
                            <>
                              <ChevronRight className="h-4 w-4 text-slate-400" />
                              Expand
                            </>
                          )}
                        </span>
                      </button>

                      {advisoryDrawerOpen && (
                        <div className="space-y-2 border-t border-sky-500/20 p-3">
                          {filteredAdvisory.length === 0 ? (
                            <p className="py-2 text-center font-mono text-[11px] text-slate-500">
                              No advisory or rail hygiene items match the current filter.
                            </p>
                          ) : (
                            filteredAdvisory.map((incident) =>
                              renderSecondaryIncidentCard(incident, 'sky'),
                            )
                          )}
                        </div>
                      )}
                    </section>
                  </div>
                </>
              )}
            </>
          ) : (
            /* All Raw Alerts Mode (Preserved Existing Behavior) */
            <>
              {renderRecentFixesBanner()}

              {loading && !data && (
                <div className="flex items-center gap-2 py-12 font-mono text-xs text-slate-400">
                  <RefreshCw className="h-4 w-4 animate-spin text-amber-400" />
                  Loading diagnostics and alerts...
                </div>
              )}

              {!loading && filteredAlerts.length === 0 && (
                <div className="rounded-lg border border-dashed border-[#1e2a3d] bg-[#0b1019] p-10 text-center">
                  <div className="font-mono text-xs font-semibold uppercase tracking-wider text-emerald-300">
                    All Clear
                  </div>
                  <p className="mt-1 text-xs text-slate-400">
                    No active alerts match the current filter settings.
                  </p>
                </div>
              )}

              {SEVERITY_ORDER.map((sev) => {
                const list = grouped[sev];
                if (list.length === 0) return null;

                const Icon =
                  sev === 'critical'
                    ? AlertOctagon
                    : sev === 'warning'
                      ? AlertTriangle
                      : Info;
                const headerColor =
                  sev === 'critical'
                    ? 'text-rose-300'
                    : sev === 'warning'
                      ? 'text-amber-300'
                      : 'text-sky-300';
                const borderAccent = getSeverityBorderAccent(sev);

                return (
                  <section key={sev} className="space-y-2.5">
                    <div
                      className={`flex items-center gap-2 font-mono text-xs font-semibold uppercase tracking-wider ${headerColor}`}
                    >
                      <Icon className="h-3.5 w-3.5" />
                      <span>{sev}</span>
                      <span className="cad-num rounded bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300">
                        {list.length}
                      </span>
                    </div>

                    <div className="space-y-2">
                      {list.map((alert) => {
                        const isExpanded = Boolean(expandedFingerprints[alert.fingerprint]);
                        const recommendedActions = alert.recommended_actions ?? [];
                        const referencedStation = getReferencedStation(alert);
                        const diagnosisText = deduplicateDiagnosis(
                          null,
                          alert.diagnosis,
                          alert.detail,
                        );

                        return (
                          <article
                            key={alert.fingerprint}
                            onClick={() => toggleExpanded(alert.fingerprint)}
                            className={`cad-surface cursor-pointer rounded-md border-l-2 p-3.5 transition-colors hover:border-[#2c3f5c] ${borderAccent} ${
                              isExpanded ? 'ring-1 ring-[#2a3c58]' : ''
                            } ${alert.muted ? 'opacity-65' : ''}`}
                          >
                            {/* Top Header & Max 3 Badges */}
                            <div className="flex items-start justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-1.5">
                                {renderCardBadges(alert)}
                              </div>

                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  toggleExpanded(alert.fingerprint);
                                }}
                                className="inline-flex shrink-0 items-center gap-1 rounded border border-[#243349] bg-[#0b1019] px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-500 hover:text-white"
                                aria-expanded={isExpanded}
                                title={
                                  isExpanded
                                    ? 'Collapse diagnosis'
                                    : 'Expand diagnosis and actions'
                                }
                              >
                                {isExpanded ? (
                                  <>
                                    <ChevronDown className="h-3 w-3 text-cyan-300" />
                                    Less
                                  </>
                                ) : (
                                  <>
                                    <ChevronRight className="h-3 w-3 text-slate-400" />
                                    Diagnose
                                  </>
                                )}
                              </button>
                            </div>

                            <h3 className="mt-2 text-xs font-semibold text-slate-100">
                              {alert.title}
                            </h3>
                            {referencedStation && (
                              <div
                                className="mt-1.5"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <StationPill
                                  station={referencedStation}
                                  size="sm"
                                  onFactoryClick={(fid) => {
                                    setSelectedFactoryId(fid);
                                    setActiveView('map');
                                    setAlertDrawerOpen(false);
                                  }}
                                />
                              </div>
                            )}
                            <p className="mt-1 text-xs leading-relaxed text-slate-400">
                              {cleanDiagnosisCopy(alert.detail)}
                            </p>

                            {renderDiagnosticWidgets(alert)}

                            {alert.muted && (alert.mute_reason || alert.muted_until) && (
                              <div className="mt-2 rounded bg-[#0b1019] px-2.5 py-1.5 font-mono text-[10px] text-slate-400">
                                {alert.mute_reason && (
                                  <span>Reason: {alert.mute_reason}. </span>
                                )}
                                {alert.muted_until && (
                                  <span>Until: {alert.muted_until}</span>
                                )}
                              </div>
                            )}

                            {/* Expanded Actionable Diagnosis & Remediation Panel */}
                            {isExpanded && (
                              <div
                                onClick={(e) => e.stopPropagation()}
                                className="mt-3 space-y-3 rounded-md border border-[#243349] bg-[#080d15] p-3"
                              >
                                {/* Root-cause Diagnosis callout */}
                                <div className="rounded border border-cyan-500/25 border-l-2 border-l-cyan-400 bg-[#0c1421] px-3 py-2.5">
                                  <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-cyan-300">
                                    <Stethoscope className="h-3.5 w-3.5" />
                                    Root-Cause Diagnosis
                                  </div>
                                  <p className="mt-1.5 text-xs leading-relaxed text-slate-200">
                                    {diagnosisText}
                                  </p>
                                </div>

                                {/* Numbered Recommended Actions checklist */}
                                {recommendedActions.length > 0 && (
                                  <div>
                                    <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-amber-300">
                                      <ListChecks className="h-3.5 w-3.5" />
                                      Recommended Actions
                                    </div>
                                    <ol className="mt-2 space-y-1.5">
                                      {recommendedActions.map((step, idx) => (
                                        <li
                                          key={`${alert.fingerprint}-step-${idx}`}
                                          className="flex items-start gap-2 rounded border border-[#1a2536] bg-[#0b111c] px-2.5 py-2 text-xs leading-relaxed text-slate-300"
                                        >
                                          <span className="cad-num mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border border-amber-500/40 bg-amber-500/10 font-mono text-[10px] font-semibold text-amber-200">
                                            {idx + 1}
                                          </span>
                                          <span>{step}</span>
                                        </li>
                                      ))}
                                    </ol>
                                  </div>
                                )}
                              </div>
                            )}

                            {/* Unified deep-link, 3D fix & Snooze / Mute controls */}
                            {renderFooterActions(alert)}
                          </article>
                        );
                      })}
                    </div>
                  </section>
                );
              })}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
