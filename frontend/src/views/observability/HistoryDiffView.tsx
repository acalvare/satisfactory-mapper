import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeftRight,
  Check,
  CheckCircle2,
  Clock,
  Factory,
  History,
  Loader2,
  MinusCircle,
  PlusCircle,
  RefreshCw,
  Sparkles,
  TrainFront,
  TrendingDown,
  TrendingUp,
  Wrench,
} from 'lucide-react';
import {
  api,
  getStoredApiKey,
  type HistoryDiffResponse,
  type HistoryTrendsResponse,
  type SnapshotSummary,
} from '../../api/client';
import { useAppStore } from '../../store';
import {
  HealthBadge,
  InferredBadge,
  SeverityBadge,
  formatMw,
  formatNumber,
  formatPlayDuration,
} from '../../components/telemetry';

interface TrendSeries {
  label: string;
  color: string;
  values: number[];
  dashed?: boolean;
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

function SvgTrendChart({
  title,
  subtitle,
  labels,
  series,
  unitSuffix = '',
}: {
  title: string;
  subtitle: string;
  labels: string[];
  series: TrendSeries[];
  unitSuffix?: string;
}) {
  const width = 460;
  const height = 164;
  const padL = 48;
  const padR = 16;
  const padT = 16;
  const padB = 26;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const allVals = series.flatMap((s) => s.values);
  const rawMax = allVals.length > 0 ? Math.max(...allVals) : 1;
  const rawMin = allVals.length > 0 ? Math.min(0, ...allVals) : 0;
  const span = Math.max(1e-6, rawMax - rawMin);
  const yMax = rawMax + span * 0.1;
  const yMin = rawMin;

  const count = labels.length;
  const xFor = (idx: number) =>
    count <= 1 ? padL + plotW / 2 : padL + (idx / (count - 1)) * plotW;
  const yFor = (val: number) =>
    padT + plotH - ((val - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;

  const gridTicks = [0, 0.5, 1].map((frac) => ({
    y: padT + plotH * (1 - frac),
    val: yMin + (yMax - yMin) * frac,
  }));

  return (
    <div className="cad-surface rounded-md p-3.5">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
            {title}
          </h3>
          <p className="font-mono text-[10px] text-slate-500">{subtitle}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5 font-mono text-[10px]">
          {series.map((s) => (
            <span key={s.label} className="inline-flex items-center gap-1 text-slate-300">
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: s.color }}
              />
              {s.label}
            </span>
          ))}
        </div>
      </div>

      {count === 0 ? (
        <div className="flex h-36 items-center justify-center font-mono text-xs text-slate-500">
          No snapshots ingested yet
        </div>
      ) : (
        <svg viewBox={`0 0 ${width} ${height}`} className="mt-2 h-40 w-full overflow-visible">
          {/* Grid lines */}
          {gridTicks.map((t, i) => (
            <g key={i}>
              <line
                x1={padL}
                y1={t.y}
                x2={width - padR}
                y2={t.y}
                stroke="#1e2a3d"
                strokeDasharray="3 3"
                strokeWidth="1"
              />
              <text
                x={padL - 6}
                y={t.y + 3}
                textAnchor="end"
                className="fill-slate-500 font-mono text-[9px]"
              >
                {formatNumber(t.val, t.val >= 100 ? 0 : 1)}
              </text>
            </g>
          ))}

          {/* Series paths & points */}
          {series.map((s) => {
            const pts = s.values.map((v, idx) => `${xFor(idx)},${yFor(v)}`).join(' ');
            return (
              <g key={s.label}>
                {count > 1 && (
                  <polyline
                    fill="none"
                    stroke={s.color}
                    strokeWidth="2"
                    strokeDasharray={s.dashed ? '4 3' : undefined}
                    points={pts}
                  />
                )}
                {s.values.map((v, idx) => (
                  <circle
                    key={idx}
                    cx={xFor(idx)}
                    cy={yFor(v)}
                    r="3.2"
                    fill="#0b111b"
                    stroke={s.color}
                    strokeWidth="2"
                  >
                    <title>
                      {labels[idx]}: {s.label} = {formatNumber(v, 1)}
                      {unitSuffix}
                    </title>
                  </circle>
                ))}
              </g>
            );
          })}

          {/* X-axis labels (first, middle, last) */}
          {labels.map((lbl, idx) => {
            const show =
              count <= 4 ||
              idx === 0 ||
              idx === count - 1 ||
              idx === Math.floor(count / 2);
            if (!show) return null;
            return (
              <text
                key={`${lbl}-${idx}`}
                x={xFor(idx)}
                y={height - 6}
                textAnchor={idx === 0 ? 'start' : idx === count - 1 ? 'end' : 'middle'}
                className="fill-slate-500 font-mono text-[9px]"
              >
                {lbl}
              </text>
            );
          })}
        </svg>
      )}
    </div>
  );
}

function shortTimestamp(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function formatSigned(val: number, digits = 1, suffix = ''): string {
  const prefix = val > 0 ? '+' : '';
  return `${prefix}${formatNumber(val, digits)}${suffix}`;
}

export function HistoryDiffView() {
  const dataVersion = useAppStore((s) => s.dataVersion);
  const fromId = useAppStore((s) => s.historyFromSnapshotId);
  const toId = useAppStore((s) => s.historyToSnapshotId);
  const setHistoryCompareIds = useAppStore((s) => s.setHistoryCompareIds);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setActiveView = useAppStore((s) => s.setActiveView);

  const [trends, setTrends] = useState<HistoryTrendsResponse | null>(null);
  const [recentFixes, setRecentFixes] = useState<RecentFixesResponse | null>(null);
  const [snapshots, setSnapshots] = useState<SnapshotSummary[]>([]);
  const [diff, setDiff] = useState<HistoryDiffResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [diffLoading, setDiffLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [factoryFilter, setFactoryFilter] = useState<'all' | 'regressions' | 'added' | 'removed'>(
    'all',
  );

  const loadTrendsAndSnapshots = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const [trendsRes, snapRes, recentFixesRes] = await Promise.all([
          api.getHistoryTrends(signal),
          api.listSnapshots(signal),
          fetchRecentFixes(signal),
        ]);
        setTrends(trendsRes);
        if (recentFixesRes) {
          setRecentFixes(recentFixesRes);
        }
        const list = snapRes.snapshots ?? [];
        setSnapshots(list);

        if (list.length >= 2) {
          const hasFrom = fromId !== null && list.some((s) => s.id === fromId);
          const hasTo = toId !== null && list.some((s) => s.id === toId);
          if (!hasFrom || !hasTo) {
            // list is usually newest-first; pick oldest vs newest or previous vs latest
            const sortedAsc = [...list].sort((a, b) => a.id - b.id);
            const latest = sortedAsc[sortedAsc.length - 1];
            const prev = sortedAsc[sortedAsc.length - 2];
            setHistoryCompareIds(prev.id, latest.id);
          }
        }
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          setError((err as Error).message || 'Failed to load history trends');
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [fromId, toId, setHistoryCompareIds],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void loadTrendsAndSnapshots(ctrl.signal);
    return () => ctrl.abort();
  }, [loadTrendsAndSnapshots, dataVersion]);

  useEffect(() => {
    if (fromId === null || toId === null || fromId === toId) {
      setDiff(null);
      setDiffError(null);
      return;
    }
    const ctrl = new AbortController();
    setDiffLoading(true);
    setDiffError(null);
    api
      .getHistoryDiff({ from_id: fromId, to_id: toId }, ctrl.signal)
      .then((res) => setDiff(res))
      .catch((err) => {
        if ((err as Error).name !== 'AbortError') {
          setDiffError((err as Error).message || 'Failed to compute snapshot diff');
        }
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setDiffLoading(false);
      });
    return () => ctrl.abort();
  }, [fromId, toId, dataVersion]);

  const trendPoints = useMemo(() => {
    const pts = trends?.points ?? [];
    return [...pts].sort((a, b) => a.snapshot_id - b.snapshot_id);
  }, [trends]);

  const chartLabels = useMemo(
    () => trendPoints.map((p) => `#${p.snapshot_id} (${shortTimestamp(p.save_timestamp)})`),
    [trendPoints],
  );

  const filteredFactoryDeltas = useMemo(() => {
    const list = diff?.factory_deltas ?? [];
    return list.filter((fd) => {
      if (factoryFilter === 'added') return fd.status === 'added';
      if (factoryFilter === 'removed') return fd.status === 'removed';
      if (factoryFilter === 'regressions') {
        return fd.efficiency_delta < -0.5 || fd.health_after === 'critical' || fd.health_after === 'degraded';
      }
      return true;
    });
  }, [diff, factoryFilter]);

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-[#080c12] text-slate-200">
      {/* Header */}
      <div className="shrink-0 border-b border-[#1e2a3d] bg-[#0c121c] px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-indigo-500/35 bg-indigo-500/10 text-indigo-300">
              <History className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-sm font-semibold tracking-wide text-slate-100">
                Save-to-Save History &amp; Regression Diff
              </h1>
              <p className="font-mono text-[11px] text-slate-400">
                Multi-snapshot trends and side-by-side factory, power, item, and timetable diffs
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={() => void loadTrendsAndSnapshots()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#121a28] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* Main Content */}
      <div className="min-h-0 flex-1 overflow-y-auto p-5">
        {error ? (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
            {error}
          </div>
        ) : loading && !trends ? (
          <div className="flex h-64 items-center justify-center gap-2 font-mono text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
            Loading snapshot history...
          </div>
        ) : (
          <div className="mx-auto max-w-7xl space-y-5">
            {/* Automatic Fix Verification & Build Edits Summary Card */}
            {recentFixes && (
              <section className="rounded-md border border-emerald-500/30 bg-[#091315] p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Sparkles className="h-4 w-4 text-emerald-400" />
                    <div>
                      <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-emerald-200">
                        Automatic Fix Verification &amp; Build Edits
                      </h2>
                      <p className="font-mono text-[10px] text-slate-400">
                        Hands-free before-and-after verification across recent autosaves
                      </p>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                    <span className="cad-num rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-emerald-200">
                      {recentFixes.resolved_fixes.length} verified{' '}
                      {recentFixes.resolved_fixes.length === 1 ? 'fix' : 'fixes'}
                    </span>
                    <span className="cad-num rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-amber-200">
                      {recentFixes.recent_edits.length} build{' '}
                      {recentFixes.recent_edits.length === 1 ? 'edit' : 'edits'}
                    </span>
                    <span className="cad-num rounded border border-[#243349] bg-[#0b1019] px-2 py-0.5 text-slate-400">
                      {recentFixes.compared_snapshots}{' '}
                      {recentFixes.compared_snapshots === 1 ? 'save' : 'saves'}
                    </span>
                  </div>
                </div>

                {recentFixes.compared_snapshots <= 1 &&
                recentFixes.resolved_fixes.length === 0 &&
                recentFixes.recent_edits.length === 0 ? (
                  <div className="mt-3 rounded border border-dashed border-[#1e2a3d] bg-[#0a1019] px-3 py-2.5 font-mono text-[11px] text-slate-400">
                    Auto fix tracking active: verified fixes and build edits will appear automatically after the next autosave.
                  </div>
                ) : recentFixes.resolved_fixes.length === 0 &&
                  recentFixes.recent_edits.length === 0 ? (
                  <div className="mt-3 rounded border border-dashed border-[#1e2a3d] bg-[#0a1019] px-3 py-2.5 font-mono text-[11px] text-slate-500">
                    No resolved alerts or topology edits detected across the last{' '}
                    {recentFixes.compared_snapshots} snapshots.
                  </div>
                ) : (
                  <div className="mt-3 grid grid-cols-1 gap-4 lg:grid-cols-2">
                    {/* Automatically Verified Fixes */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-emerald-300">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Verified Resolved Fixes ({recentFixes.resolved_fixes.length})
                      </div>
                      {recentFixes.resolved_fixes.length === 0 ? (
                        <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0a1019] p-3 font-mono text-[11px] text-slate-500">
                          No resolved alerts in this window yet.
                        </div>
                      ) : (
                        <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
                          {recentFixes.resolved_fixes.map((fix) => (
                            <div
                              key={`${fix.fingerprint}-${fix.resolved_at_snapshot_id}`}
                              className="rounded border border-emerald-500/25 bg-[#0a1019] p-2.5"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="inline-flex items-center gap-1 rounded border border-emerald-500/50 bg-emerald-500/20 px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase text-emerald-100">
                                    <Check className="h-2.5 w-2.5" />
                                    FIXED
                                  </span>
                                  <SeverityBadge severity={fix.severity} />
                                  <span className="font-mono text-[10px] text-slate-400">
                                    {fix.code}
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
                                <span className="text-xs font-semibold text-slate-100">
                                  {fix.title}
                                </span>
                                {fix.related_factory_id && (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setSelectedFactoryId(fix.related_factory_id!);
                                      setActiveView('map');
                                    }}
                                    className="font-mono text-[10px] text-sky-300 hover:underline"
                                  >
                                    {fix.factory_name || fix.related_factory_id}
                                  </button>
                                )}
                              </div>

                              {(fix.metrics ?? []).length > 0 && (
                                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                                  {fix.metrics.map((m, idx) => (
                                    <span
                                      key={`h-fix-${fix.fingerprint}-${idx}`}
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
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* Detected Topology / Build Edits */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-amber-300">
                        <Wrench className="h-3.5 w-3.5" />
                        Detected Build Edits ({recentFixes.recent_edits.length})
                      </div>
                      {recentFixes.recent_edits.length === 0 ? (
                        <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0a1019] p-3 font-mono text-[11px] text-slate-500">
                          No factory build or pipe topology edits detected in this window.
                        </div>
                      ) : (
                        <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
                          {recentFixes.recent_edits.map((edit) => (
                            <div
                              key={`${edit.factory_id}-${edit.before_snapshot_id}-${edit.after_snapshot_id}`}
                              className="rounded border border-amber-500/25 bg-[#0a1019] p-2.5"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="rounded border border-amber-500/45 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase text-amber-200">
                                    BUILD EDIT
                                  </span>
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setSelectedFactoryId(edit.factory_id);
                                      setActiveView('map');
                                    }}
                                    className="text-xs font-semibold text-sky-300 hover:underline"
                                  >
                                    {edit.factory_name}
                                  </button>
                                </div>
                                <span
                                  title={`Snapshot #${edit.before_snapshot_id} -> #${edit.after_snapshot_id}`}
                                  className="cad-num inline-flex items-center gap-1 font-mono text-[10px] text-slate-400"
                                >
                                  <Clock className="h-2.5 w-2.5 text-amber-400/80" />
                                  {formatElapsedPlaytime(edit.play_duration_delta_sec)}
                                </span>
                              </div>

                              <div className="mt-1 font-mono text-[11px] text-slate-300">
                                {edit.change_summary}
                              </div>

                              {(edit.impact_metrics ?? []).length > 0 && (
                                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                                  {edit.impact_metrics.map((m, idx) => (
                                    <span
                                      key={`h-edit-${edit.factory_id}-${edit.after_snapshot_id}-${idx}`}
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
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </section>
            )}

            {/* Trend Charts Grid */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              <SvgTrendChart
                title="Power Capacity vs Load"
                subtitle="Total grid capacity & consumption (MW)"
                labels={chartLabels}
                unitSuffix=" MW"
                series={[
                  {
                    label: 'Capacity',
                    color: '#10b981',
                    values: trendPoints.map((p) => p.total_power_capacity_mw),
                  },
                  {
                    label: 'Consumption',
                    color: '#38bdf8',
                    values: trendPoints.map((p) => p.total_power_consumption_mw),
                  },
                ]}
              />

              <SvgTrendChart
                title="Grid Utilization & Scale"
                subtitle="Power utilization % and factory/train counts"
                labels={chartLabels}
                series={[
                  {
                    label: 'Util %',
                    color: '#a78bfa',
                    values: trendPoints.map((p) =>
                      p.total_power_capacity_mw > 0
                        ? (p.total_power_consumption_mw / p.total_power_capacity_mw) * 100
                        : 0,
                    ),
                  },
                  {
                    label: 'Factories',
                    color: '#34d399',
                    values: trendPoints.map((p) => p.factory_count),
                    dashed: true,
                  },
                  {
                    label: 'Trains',
                    color: '#fbbf24',
                    values: trendPoints.map((p) => p.train_count),
                    dashed: true,
                  },
                ]}
              />

              <SvgTrendChart
                title="Alerts Over Snapshots"
                subtitle="Critical and warning alert counts"
                labels={chartLabels}
                series={[
                  {
                    label: 'Critical',
                    color: '#f43f5e',
                    values: trendPoints.map((p) => p.alert_count_critical),
                  },
                  {
                    label: 'Warning',
                    color: '#f59e0b',
                    values: trendPoints.map((p) => p.alert_count_warning),
                  },
                ]}
              />
            </div>

            {/* Side-by-Side Snapshot Comparison Selector */}
            <div className="cad-surface rounded-md p-4">
              <div className="flex flex-wrap items-end justify-between gap-3">
                <div>
                  <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                    Side-by-Side Snapshot Comparison
                  </h2>
                  <p className="font-mono text-[11px] text-slate-400">
                    Compare any two ingested saves to isolate regressions, new builds, and rail changes
                  </p>
                </div>

                {snapshots.length < 2 ? (
                  <div className="rounded border border-amber-500/35 bg-amber-500/10 px-3 py-1.5 font-mono text-[11px] text-amber-300">
                    Ingest at least 2 distinct saves to enable snapshot diffing.
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-2">
                    <label className="flex flex-col gap-1 font-mono text-[10px] uppercase text-slate-400">
                      Baseline (From)
                      <select
                        value={fromId ?? ''}
                        onChange={(e) =>
                          setHistoryCompareIds(
                            e.target.value ? Number(e.target.value) : null,
                            toId,
                          )
                        }
                        className="rounded border border-[#243349] bg-[#0a1019] px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-sky-500/60 focus:outline-none"
                      >
                        {snapshots.map((s) => (
                          <option key={s.id} value={s.id}>
                            #{s.id} {s.filename} ({shortTimestamp(s.save_timestamp)})
                          </option>
                        ))}
                      </select>
                    </label>

                    <button
                      type="button"
                      onClick={() => setHistoryCompareIds(toId, fromId)}
                      title="Swap baseline and target snapshots"
                      className="mt-4 rounded border border-[#243349] bg-[#121a28] p-1.5 text-slate-400 hover:border-sky-500/50 hover:text-sky-300"
                    >
                      <ArrowLeftRight className="h-3.5 w-3.5" />
                    </button>

                    <label className="flex flex-col gap-1 font-mono text-[10px] uppercase text-slate-400">
                      Target (To)
                      <select
                        value={toId ?? ''}
                        onChange={(e) =>
                          setHistoryCompareIds(
                            fromId,
                            e.target.value ? Number(e.target.value) : null,
                          )
                        }
                        className="rounded border border-[#243349] bg-[#0a1019] px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-sky-500/60 focus:outline-none"
                      >
                        {snapshots.map((s) => (
                          <option key={s.id} value={s.id}>
                            #{s.id} {s.filename} ({shortTimestamp(s.save_timestamp)})
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                )}
              </div>

              {fromId !== null && toId !== null && fromId === toId && (
                <div className="mt-3 rounded border border-amber-500/35 bg-amber-500/10 p-3 font-mono text-xs text-amber-300">
                  Select two different snapshots to view their differences.
                </div>
              )}

              {diffError && (
                <div className="mt-3 rounded border border-rose-500/40 bg-rose-500/10 p-3 font-mono text-xs text-rose-300">
                  {diffError}
                </div>
              )}

              {diffLoading && (
                <div className="mt-4 flex items-center justify-center gap-2 py-8 font-mono text-xs text-slate-400">
                  <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
                  Computing snapshot diff...
                </div>
              )}

              {diff && !diffLoading && (
                <div className="mt-4 space-y-5">
                  {/* Snapshot Side-by-Side Summary Cards */}
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">
                        Play Time Delta
                      </div>
                      <div className="cad-num mt-1 text-sm font-semibold text-slate-100">
                        {formatPlayDuration(
                          Math.abs(
                            diff.to_snapshot.play_duration_sec -
                              diff.from_snapshot.play_duration_sec,
                          ),
                        )}
                      </div>
                      <div className="font-mono text-[10px] text-slate-500">
                        #{diff.from_snapshot.id} to #{diff.to_snapshot.id}
                      </div>
                    </div>

                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">
                        Power Capacity Delta
                      </div>
                      <div
                        className={`cad-num mt-1 text-sm font-semibold ${
                          diff.power_capacity_delta_mw >= 0
                            ? 'text-emerald-300'
                            : 'text-rose-400'
                        }`}
                      >
                        {diff.power_capacity_delta_mw > 0 ? '+' : ''}
                        {formatMw(diff.power_capacity_delta_mw)}
                      </div>
                      <div className="font-mono text-[10px] text-slate-500">
                        Now {formatMw(diff.to_snapshot.total_power_capacity_mw)}
                      </div>
                    </div>

                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">
                        Power Load Delta
                      </div>
                      <div
                        className={`cad-num mt-1 text-sm font-semibold ${
                          diff.power_consumption_delta_mw > diff.power_capacity_delta_mw
                            ? 'text-amber-300'
                            : 'text-sky-300'
                        }`}
                      >
                        {diff.power_consumption_delta_mw > 0 ? '+' : ''}
                        {formatMw(diff.power_consumption_delta_mw)}
                      </div>
                      <div className="font-mono text-[10px] text-slate-500">
                        Now {formatMw(diff.to_snapshot.total_power_consumption_mw)}
                      </div>
                    </div>

                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">
                        Alerts Changed
                      </div>
                      <div className="cad-num mt-1 flex items-center gap-2 text-sm font-semibold">
                        <span className="text-rose-400">
                          +{(diff.new_alerts ?? []).length} new
                        </span>
                        <span className="text-slate-600">/</span>
                        <span className="text-emerald-400">
                          -{(diff.resolved_alerts ?? []).length} resolved
                        </span>
                      </div>
                      <div className="font-mono text-[10px] text-slate-500">
                        {(diff.factory_deltas ?? []).length} factories,{' '}
                        {(diff.train_deltas ?? []).length} trains
                      </div>
                    </div>
                  </div>

                  {/* Factory Deltas & Efficiency Regressions */}
                  <div>
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                      <h3 className="flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                        <Factory className="h-3.5 w-3.5 text-sky-400" />
                        Factory Changes &amp; Efficiency Regressions ({filteredFactoryDeltas.length})
                      </h3>
                      <div className="flex items-center gap-1 rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-[10px]">
                        {(['all', 'regressions', 'added', 'removed'] as const).map((f) => (
                          <button
                            key={f}
                            type="button"
                            onClick={() => setFactoryFilter(f)}
                            className={`rounded px-2 py-0.5 capitalize ${
                              factoryFilter === f
                                ? 'bg-sky-500/20 text-sky-300'
                                : 'text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            {f}
                          </button>
                        ))}
                      </div>
                    </div>

                    {filteredFactoryDeltas.length === 0 ? (
                      <div className="rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                        No factory changes in this category.
                      </div>
                    ) : (
                      <div className="overflow-x-auto rounded border border-[#1e2a3d] bg-[#0a1019]">
                        <table className="w-full text-left text-xs">
                          <thead className="border-b border-[#1e2a3d] font-mono text-[10px] uppercase text-slate-500">
                            <tr>
                              <th className="px-3 py-2">Factory</th>
                              <th className="px-3 py-2">Change</th>
                              <th className="px-3 py-2 text-right">Machines</th>
                              <th className="px-3 py-2 text-right">Efficiency Delta</th>
                              <th className="px-3 py-2 text-right">Power Delta</th>
                              <th className="px-3 py-2">Health Transition</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-[#162030]">
                            {filteredFactoryDeltas.map((fd) => (
                              <tr
                                key={fd.factory_id}
                                className="hover:bg-[#101826]"
                              >
                                <td className="px-3 py-2">
                                  {fd.status !== 'removed' ? (
                                    <button
                                      type="button"
                                      onClick={() => {
                                        setSelectedFactoryId(fd.factory_id);
                                        setActiveView('map');
                                      }}
                                      className="font-medium text-sky-300 hover:underline"
                                    >
                                      {fd.name}
                                    </button>
                                  ) : (
                                    <span className="text-slate-400 line-through">{fd.name}</span>
                                  )}
                                </td>
                                <td className="px-3 py-2">
                                  {fd.status === 'added' ? (
                                    <span className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] uppercase text-emerald-300">
                                      <PlusCircle className="h-2.5 w-2.5" />
                                      Added
                                    </span>
                                  ) : fd.status === 'removed' ? (
                                    <span className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] uppercase text-rose-300">
                                      <MinusCircle className="h-2.5 w-2.5" />
                                      Removed
                                    </span>
                                  ) : (
                                    <span className="rounded border border-sky-500/35 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] uppercase text-sky-300">
                                      Changed
                                    </span>
                                  )}
                                </td>
                                <td className="cad-num px-3 py-2 text-right text-slate-300">
                                  {formatSigned(fd.machine_delta, 0)}
                                </td>
                                <td className="cad-num px-3 py-2 text-right">
                                  <span
                                    className={`inline-flex items-center gap-1 font-medium ${
                                      fd.efficiency_delta < -0.5
                                        ? 'text-rose-400'
                                        : fd.efficiency_delta > 0.5
                                          ? 'text-emerald-400'
                                          : 'text-slate-400'
                                    }`}
                                  >
                                    {fd.efficiency_delta < -0.5 && (
                                      <TrendingDown className="h-3 w-3" />
                                    )}
                                    {fd.efficiency_delta > 0.5 && (
                                      <TrendingUp className="h-3 w-3" />
                                    )}
                                    {formatSigned(fd.efficiency_delta, 1, '%')}
                                  </span>
                                </td>
                                <td className="cad-num px-3 py-2 text-right text-slate-300">
                                  {fd.power_delta_mw > 0 ? '+' : ''}
                                  {formatMw(fd.power_delta_mw)}
                                </td>
                                <td className="px-3 py-2">
                                  <div className="flex items-center gap-1.5">
                                    {fd.health_before && (
                                      <HealthBadge status={fd.health_before} compact />
                                    )}
                                    {fd.health_before && fd.health_after && (
                                      <span className="font-mono text-[10px] text-slate-500">
                                        -&gt;
                                      </span>
                                    )}
                                    {fd.health_after && (
                                      <HealthBadge status={fd.health_after} compact />
                                    )}
                                  </div>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>

                  {/* Train / Timetable Changes + Item Output Deltas */}
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    {/* Timetable & Train Changes */}
                    <div>
                      <h3 className="mb-2 flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                        <TrainFront className="h-3.5 w-3.5 text-amber-400" />
                        Train &amp; Timetable Changes ({(diff.train_deltas ?? []).length})
                      </h3>
                      {(diff.train_deltas ?? []).length === 0 ? (
                        <div className="rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                          No train or timetable changes between these snapshots.
                        </div>
                      ) : (
                        <div className="overflow-x-auto rounded border border-[#1e2a3d] bg-[#0a1019]">
                          <table className="w-full text-left text-xs">
                            <thead className="border-b border-[#1e2a3d] font-mono text-[10px] uppercase text-slate-500">
                              <tr>
                                <th className="px-3 py-2">Train</th>
                                <th className="px-2 py-2">Status</th>
                                <th className="px-2 py-2 text-right">Stops</th>
                                <th className="px-2 py-2 text-right">Issues</th>
                                <th className="px-3 py-2 text-right">Loop Dist</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-[#162030]">
                              {(diff.train_deltas ?? []).map((td) => (
                                <tr key={td.train_id} className="hover:bg-[#101826]">
                                  <td className="px-3 py-2">
                                    {td.status !== 'removed' ? (
                                      <button
                                        type="button"
                                        onClick={() => {
                                          setSelectedTrainId(td.train_id);
                                          setActiveView('trains');
                                        }}
                                        className="font-medium text-sky-300 hover:underline"
                                      >
                                        {td.train_name}
                                      </button>
                                    ) : (
                                      <span className="text-slate-400 line-through">
                                        {td.train_name}
                                      </span>
                                    )}
                                  </td>
                                  <td className="px-2 py-2 font-mono text-[10px] uppercase text-slate-300">
                                    {td.status}
                                  </td>
                                  <td className="cad-num px-2 py-2 text-right text-slate-300">
                                    {formatSigned(td.stop_count_delta, 0)}
                                  </td>
                                  <td
                                    className={`cad-num px-2 py-2 text-right ${
                                      td.issue_count_delta > 0
                                        ? 'text-rose-400'
                                        : td.issue_count_delta < 0
                                          ? 'text-emerald-400'
                                          : 'text-slate-400'
                                    }`}
                                  >
                                    {formatSigned(td.issue_count_delta, 0)}
                                  </td>
                                  <td className="cad-num px-3 py-2 text-right text-slate-300">
                                    {formatSigned(td.loop_distance_delta_m, 0, ' m')}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>

                    {/* Item Production & Storage Deltas */}
                    <div>
                      <h3 className="mb-2 font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                        Item Output &amp; Storage Deltas ({(diff.item_deltas ?? []).length})
                      </h3>
                      {(diff.item_deltas ?? []).length === 0 ? (
                        <div className="rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                          No significant item rate deltas detected.
                        </div>
                      ) : (
                        <div className="max-h-[260px] overflow-y-auto rounded border border-[#1e2a3d] bg-[#0a1019]">
                          <table className="w-full text-left text-xs">
                            <thead className="sticky top-0 border-b border-[#1e2a3d] bg-[#0e1522] font-mono text-[10px] uppercase text-slate-500">
                              <tr>
                                <th className="px-3 py-2">Item</th>
                                <th className="px-2 py-2 text-right">Prod/m</th>
                                <th className="px-2 py-2 text-right">Cons/m</th>
                                <th className="px-3 py-2 text-right">Stored</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-[#162030]">
                              {(diff.item_deltas ?? []).map((item) => (
                                <tr key={item.item_class}>
                                  <td className="px-3 py-2 font-medium text-slate-200">
                                    {item.display_name}
                                  </td>
                                  <td
                                    className={`cad-num px-2 py-2 text-right ${
                                      item.live_prod_delta > 0
                                        ? 'text-emerald-400'
                                        : item.live_prod_delta < 0
                                          ? 'text-rose-400'
                                          : 'text-slate-400'
                                    }`}
                                  >
                                    {formatSigned(item.live_prod_delta, 1)}
                                  </td>
                                  <td className="cad-num px-2 py-2 text-right text-sky-300">
                                    {formatSigned(item.live_cons_delta, 1)}
                                  </td>
                                  <td className="cad-num px-3 py-2 text-right text-slate-300">
                                    {formatSigned(
                                      item.stored_delta,
                                      item.unit === 'm3/min' ? 1 : 0,
                                    )}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* New vs Resolved Alerts */}
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3.5">
                      <h3 className="flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-rose-300">
                        <AlertTriangle className="h-3.5 w-3.5" />
                        New Alerts ({(diff.new_alerts ?? []).length})
                      </h3>
                      {(diff.new_alerts ?? []).length === 0 ? (
                        <div className="mt-2 font-mono text-xs text-slate-500">
                          No new alerts introduced.
                        </div>
                      ) : (
                        <div className="mt-2.5 space-y-2">
                          {(diff.new_alerts ?? []).map((a) => (
                            <div
                              key={a.fingerprint}
                              className="flex items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#101826] px-2.5 py-2 text-xs"
                            >
                              <div className="flex min-w-0 items-center gap-2">
                                <SeverityBadge severity={a.severity} />
                                <span className="truncate text-slate-200">{a.title}</span>
                              </div>
                              {a.inferred && <InferredBadge />}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3.5">
                      <h3 className="flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-emerald-300">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Resolved Alerts ({(diff.resolved_alerts ?? []).length})
                      </h3>
                      {(diff.resolved_alerts ?? []).length === 0 ? (
                        <div className="mt-2 font-mono text-xs text-slate-500">
                          No alerts resolved in this interval.
                        </div>
                      ) : (
                        <div className="mt-2.5 space-y-2">
                          {(diff.resolved_alerts ?? []).map((a) => (
                            <div
                              key={a.fingerprint}
                              className="flex items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#101826] px-2.5 py-2 text-xs opacity-80"
                            >
                              <div className="flex min-w-0 items-center gap-2">
                                <SeverityBadge severity={a.severity} />
                                <span className="truncate text-slate-300 line-through">
                                  {a.title}
                                </span>
                              </div>
                              {a.inferred && <InferredBadge />}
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
        )}
      </div>
    </div>
  );
}
