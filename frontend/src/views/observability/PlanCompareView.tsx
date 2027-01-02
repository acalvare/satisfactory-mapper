import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ClipboardCheck,
  Copy,
  Factory,
  FileJson,
  Loader2,
  Lock,
  MapPin,
  RefreshCw,
  TrainFront,
  Upload,
} from 'lucide-react';
import {
  api,
  type FactoryDetail,
  type PlanCompareResponse,
  type PlanUploadResponse,
  type Schemas,
} from '../../api/client';
import { useAppStore } from '../../store';
import { formatMw, formatNumber, formatRate } from '../../components/telemetry';

type PlanFactoryComparison = Schemas['PlanFactoryComparison'] & {
  unit?: 'items/min' | 'm3/min';
};
type PlanTargetComparison = Schemas['PlanTargetComparison'];

const FLUID_ITEM_CLASSES = new Set([
  'Desc_Water_C',
  'Desc_LiquidOil_C',
  'Desc_HeavyOilResidue_C',
  'Desc_LiquidFuel_C',
  'Desc_LiquidBiofuel_C',
  'Desc_LiquidTurboFuel_C',
  'Desc_RocketFuel_C',
  'Desc_IonizedFuel_C',
  'Desc_AluminaSolution_C',
  'Desc_SulfuricAcid_C',
  'Desc_NitricAcid_C',
  'Desc_NitrogenGas_C',
  'Desc_DissolvedSilica_C',
  'Desc_DarkMatter_C',
  'Desc_QuantumEnergy_C',
]);

function isFluidItemName(name?: string | null): boolean {
  const lower = (name ?? '').trim().toLowerCase();
  if (!lower || lower.startsWith('packaged ')) return false;
  return (
    lower === 'water' ||
    lower === 'fuel' ||
    lower === 'crude oil' ||
    lower === 'heavy oil residue' ||
    lower === 'turbofuel' ||
    lower === 'rocket fuel' ||
    lower === 'ionized fuel' ||
    lower === 'liquid biofuel' ||
    lower === 'alumina solution' ||
    lower === 'sulfuric acid' ||
    lower === 'nitric acid' ||
    lower === 'nitrogen gas' ||
    lower === 'dissolved silica' ||
    lower === 'dark matter residue' ||
    lower === 'excited photonic matter'
  );
}

function resolveFactoryUnit(
  f: PlanFactoryComparison,
  globalTargets: PlanTargetComparison[],
  detail?: FactoryDetail,
): 'items/min' | 'm3/min' {
  if (f.unit === 'm3/min') return 'm3/min';
  if (f.unit === 'items/min') return 'items/min';
  const primaryOutComp =
    (f.output_comparisons ?? []).find((o) => o.is_primary) ?? (f.output_comparisons ?? [])[0];
  const compUnit = (primaryOutComp as { unit?: string } | undefined)?.unit;
  if (compUnit === 'm3/min') return 'm3/min';
  if (primaryOutComp && FLUID_ITEM_CLASSES.has(primaryOutComp.item_class)) return 'm3/min';
  if (detail?.outputs && detail.outputs.length > 0) {
    const matched = primaryOutComp
      ? detail.outputs.find((o) => o.item_class === primaryOutComp.item_class)
      : detail.outputs.find(
          (o) =>
            f.primary_item_name &&
            o.display_name.toLowerCase() === f.primary_item_name.toLowerCase(),
        );
    if (matched?.unit === 'm3/min') return 'm3/min';
  }
  if (f.primary_item_name) {
    const targetMatch = globalTargets.find(
      (gt) => gt.item_name.toLowerCase() === f.primary_item_name!.toLowerCase(),
    );
    if (targetMatch?.unit === 'm3/min') return 'm3/min';
    if (isFluidItemName(f.primary_item_name)) return 'm3/min';
  }
  return 'items/min';
}

const PLAN_AGENT_PROMPT = `Generate a strict JSON file named factory-plan.v1.json conforming to schemas/factory-plan.v1.schema.json for Satisfactory 1.2.6 (Build 588266).

CRITICAL REQUIREMENTS:
1. Validate every item, fluid, recipe, and building against Satisfactory 1.2.6 (catalog_1_2.json / CommunityResources/Docs/en-US.json), NOT 1.0.
2. Item and recipe strings may use either official 1.2.6 ClassNames (e.g. Desc_ModularFrameHeavy_C) or exact display names (e.g. Heavy Modular Frame). Ambiguous or unknown names fail validation.
3. Discard any legacy pre-flight notes derived from buggy mIsInLoadMode or rail signal reference scripts (remember: omitted mIsInLoadMode defaults to LOAD, and signals permit travel guarded -> observed).
4. Units: target_per_min and target_net_per_min are items/min for solids and m3/min for fluids/gases.
5. Coordinates: approx_coords_m uses Unreal X, Y divided by 100 (meters).
6. Merged stations: declare shared stations under top-level stations[] with is_merged: true and explicit bays[] (1-based bay_index, direction: load|unload|empty, item, owner_train).
7. Train routes & fleets: declare train_routes[] with route_id, name, train_name_hint, locked, fleet_count, consist regex (e.g. L-W-W-L or L-Wr-W-Lr), expected_loop_min, cars[], and stops[].
8. Explicit filter semantics on stops[]: load and unload MUST be [] for None (FGNoneDescriptor), "*" for All, or ["ItemName", ...] for explicit items.
9. Factories: declare factories[] with plan_id, name, category, priority, status, match_hints, outputs[], inputs[], byproducts[] (with disposition: sink|rail|local|recycle|burn), sinks[], recipes[] (recipe, building, target_machine_count, target_clock_sum, somersloop_count, power_shard_count), and target_power_mw.
10. Top-level required keys: schema_version ("1.0"), game_build (588266), plan_name, phase, tolerance_pct, global_targets[], stations[], factories[], train_routes[]. Output valid JSON only.`;

function factoryStatusStyle(status: PlanFactoryComparison['status']): string {
  switch (status) {
    case 'on_target':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'over_producing':
      return 'bg-sky-500/15 text-sky-300 border-sky-500/40';
    case 'under_producing':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    case 'missing':
    case 'unmatched':
      return 'bg-rose-500/15 text-rose-300 border-rose-500/45';
  }
}

function matchStatusStyle(status: 'matched' | 'mismatch' | 'missing'): string {
  switch (status) {
    case 'matched':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'mismatch':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    case 'missing':
      return 'bg-rose-500/15 text-rose-300 border-rose-500/45';
  }
}

function targetStatusStyle(status: 'met' | 'shortfall' | 'surplus'): string {
  switch (status) {
    case 'met':
    case 'surplus':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'shortfall':
      return 'bg-rose-500/15 text-rose-300 border-rose-500/45';
  }
}

export function PlanCompareView() {
  const dataVersion = useAppStore((s) => s.dataVersion);
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setActiveView = useAppStore((s) => s.setActiveView);

  const [data, setData] = useState<PlanCompareResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [uploading, setUploading] = useState(false);
  const [uploadResult, setUploadResult] = useState<PlanUploadResponse | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [copiedPrompt, setCopiedPrompt] = useState(false);
  const [showPromptPreview, setShowPromptPreview] = useState(false);
  const [showUploaderDrawer, setShowUploaderDrawer] = useState(false);

  const [expandedPlanId, setExpandedPlanId] = useState<string | null>(null);
  const [factoryDetails, setFactoryDetails] = useState<Record<string, FactoryDetail>>({});
  const [detailLoadingId, setDetailLoadingId] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const fetchPlanCompare = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getPlanCompare(signal);
      setData(res);
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setError((err as Error).message || 'Failed to load plan comparison');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    void fetchPlanCompare(ctrl.signal);
    return () => ctrl.abort();
  }, [fetchPlanCompare, dataVersion]);

  const handleCopyPrompt = async () => {
    try {
      await navigator.clipboard.writeText(PLAN_AGENT_PROMPT);
      setCopiedPrompt(true);
      window.setTimeout(() => setCopiedPrompt(false), 2500);
    } catch {
      setShowPromptPreview(true);
    }
  };

  const handlePlanFileUpload = async (file: File | null) => {
    if (!file) return;
    setUploading(true);
    setUploadError(null);
    setUploadResult(null);
    try {
      const res = await api.uploadPlanFile(file);
      setUploadResult(res);
      setShowUploaderDrawer(false);
      bumpDataVersion();
      await fetchPlanCompare();
    } catch (err) {
      setUploadError((err as Error).message || 'Failed to upload plan file');
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleToggleFactoryRow = async (
    planId: string,
    matchedFactoryId: string | null | undefined,
  ) => {
    if (expandedPlanId === planId) {
      setExpandedPlanId(null);
      return;
    }
    setExpandedPlanId(planId);
    if (matchedFactoryId && !factoryDetails[matchedFactoryId]) {
      setDetailLoadingId(matchedFactoryId);
      try {
        const detail = await api.getFactoryDetail(matchedFactoryId);
        setFactoryDetails((prev) => ({ ...prev, [matchedFactoryId]: detail }));
      } catch {
        // Soft fail on optional drilldown
      } finally {
        setDetailLoadingId(null);
      }
    }
  };

  const renderSetupCard = (compact = false) => (
    <div className="cad-surface mx-auto max-w-4xl rounded-md p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-start gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded border border-sky-500/40 bg-sky-500/10 text-sky-400">
            <FileJson className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              {compact
                ? 'Upload Replacement factory-plan.v1.json'
                : 'No Factory Plan Loaded Yet'}
            </h2>
            <p className="mt-1 text-xs text-slate-400">
              Upload a <code className="font-mono text-sky-300">factory-plan.v1.json</code> file
              validated against Satisfactory 1.2.6 (<code className="font-mono">catalog_1_2.json</code>)
              to compare live save telemetry against your Phase 4 build targets.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void handleCopyPrompt()}
            className="inline-flex items-center gap-1.5 rounded border border-emerald-500/45 bg-emerald-500/10 px-3 py-1.5 font-mono text-xs text-emerald-300 transition hover:bg-emerald-500/20"
          >
            {copiedPrompt ? (
              <>
                <Check className="h-3.5 w-3.5" />
                Copied Prompt!
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" />
                Copy Prompt for Plan Agent
              </>
            )}
          </button>
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            disabled={uploading}
            className="inline-flex items-center gap-1.5 rounded border border-sky-500/50 bg-sky-500/15 px-3 py-1.5 font-mono text-xs text-sky-200 transition hover:bg-sky-500/25 disabled:opacity-50"
          >
            {uploading ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Upload className="h-3.5 w-3.5" />
            )}
            {uploading ? 'Validating & Loading...' : 'Upload Plan JSON'}
          </button>
        </div>
      </div>

      {uploadError && (
        <div className="mt-4 rounded border border-rose-500/45 bg-rose-500/10 p-3 font-mono text-xs text-rose-300">
          {uploadError}
        </div>
      )}

      {uploadResult && (
        <div className="mt-4 rounded border border-emerald-500/40 bg-emerald-500/10 p-3 font-mono text-xs text-emerald-200">
          Loaded <strong>{uploadResult.plan_name}</strong> ({uploadResult.factories_count}{' '}
          factories, {uploadResult.stations_count} stations, {uploadResult.train_routes_count}{' '}
          train routes).
          {(uploadResult.warnings ?? []).length > 0 && (
            <ul className="mt-1.5 list-disc pl-5 text-amber-300">
              {(uploadResult.warnings ?? []).map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Schema Contract Summary */}
      <div className="mt-5 grid grid-cols-1 gap-3 md:grid-cols-3">
        <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
          <div className="font-mono text-[10px] uppercase tracking-wider text-sky-400">
            1.2.6 Catalog Resolution
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Accepts official 1.2.6 <code className="font-mono text-slate-300">ClassName</code> or
            exact display name for items and recipes. Solid rates use items/min; fluids/gases use
            m3/min.
          </p>
        </div>
        <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
          <div className="font-mono text-[10px] uppercase tracking-wider text-emerald-400">
            Factories, Recipes &amp; Sinks
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Models <code className="font-mono text-slate-300">outputs[]</code>,{' '}
            <code className="font-mono text-slate-300">inputs[]</code>,{' '}
            <code className="font-mono text-slate-300">byproducts[]</code>,{' '}
            <code className="font-mono text-slate-300">sinks[]</code>,{' '}
            <code className="font-mono text-slate-300">recipes[]</code>, and Unreal meter
            match hints.
          </p>
        </div>
        <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
          <div className="font-mono text-[10px] uppercase tracking-wider text-amber-400">
            Merged Stations &amp; Fleets
          </div>
          <p className="mt-1 text-xs text-slate-400">
            First-class <code className="font-mono text-slate-300">stations[].bays[]</code> for
            shared stations plus <code className="font-mono text-slate-300">fleet_count</code>,{' '}
            <code className="font-mono text-slate-300">consist</code>, and explicit{' '}
            <code className="font-mono text-slate-300">[]</code> = None filter rules.
          </p>
        </div>
      </div>

      {/* Expandable Plan Agent Prompt Preview */}
      <div className="mt-4">
        <button
          type="button"
          onClick={() => setShowPromptPreview((v) => !v)}
          className="inline-flex items-center gap-1 font-mono text-[11px] text-slate-400 hover:text-slate-200"
        >
          {showPromptPreview ? (
            <ChevronDown className="h-3.5 w-3.5" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5" />
          )}
          {showPromptPreview ? 'Hide Plan Agent Prompt' : 'Preview Plan Agent Prompt'}
        </button>
        {showPromptPreview && (
          <pre className="mt-2 max-h-60 overflow-auto rounded border border-[#1e2a3d] bg-[#070b11] p-3 font-mono text-[11px] leading-relaxed text-slate-300 whitespace-pre-wrap">
            {PLAN_AGENT_PROMPT}
          </pre>
        )}
      </div>
    </div>
  );

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-[#080c12] text-slate-200">
      <input
        ref={fileInputRef}
        type="file"
        accept=".json,application/json"
        className="hidden"
        onChange={(e) => void handlePlanFileUpload(e.target.files?.[0] ?? null)}
      />

      {/* Header */}
      <div className="shrink-0 border-b border-[#1e2a3d] bg-[#0c121c] px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-emerald-500/35 bg-emerald-500/10 text-emerald-400">
              <ClipboardCheck className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-semibold tracking-wide text-slate-100">
                  Plan vs Live Comparison
                </h1>
                {data?.plan_loaded && data.plan_name && (
                  <span className="rounded border border-sky-500/40 bg-sky-500/10 px-2 py-0.5 font-mono text-[10px] text-sky-300">
                    {data.plan_name}
                    {data.phase ? ` | Phase ${data.phase}` : ''}
                  </span>
                )}
              </div>
              <p className="font-mono text-[11px] text-slate-400">
                Global targets, factory build progress, merged station bay alignment, and train route coverage
                {data?.plan_loaded ? ` (tolerance +/-${formatNumber(data.tolerance_pct, 1)}%)` : ''}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {data?.plan_loaded && (
              <>
                <button
                  type="button"
                  onClick={() => void handleCopyPrompt()}
                  className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#121a28] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 hover:border-emerald-500/50 hover:text-emerald-300"
                >
                  {copiedPrompt ? (
                    <Check className="h-3.5 w-3.5 text-emerald-400" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                  {copiedPrompt ? 'Copied!' : 'Copy Plan Prompt'}
                </button>
                <button
                  type="button"
                  onClick={() => setShowUploaderDrawer((v) => !v)}
                  className="inline-flex items-center gap-1.5 rounded border border-sky-500/40 bg-sky-500/10 px-2.5 py-1.5 font-mono text-[11px] text-sky-300 hover:bg-sky-500/20"
                >
                  <Upload className="h-3.5 w-3.5" />
                  Replace Plan
                </button>
              </>
            )}
            <button
              type="button"
              onClick={() => void fetchPlanCompare()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#121a28] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
        </div>
      </div>

      {/* Main Content */}
      <div className="min-h-0 flex-1 overflow-y-auto p-5">
        {error ? (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
            {error}
          </div>
        ) : loading && !data ? (
          <div className="flex h-64 items-center justify-center gap-2 font-mono text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
            Comparing live save against factory plan...
          </div>
        ) : !data || !data.plan_loaded ? (
          renderSetupCard(false)
        ) : (
          (() => {
            const globalTargets = data.global_targets ?? [];
            const planFactories = data.factories ?? [];
            const planStations = data.stations ?? [];
            const planTrains = data.trains ?? [];
            const summary = data.summary ?? {};
            return (
          <div className="mx-auto max-w-7xl space-y-5">
            {showUploaderDrawer && renderSetupCard(true)}

            {/* Summary KPI Cards */}
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="cad-surface rounded-md p-3.5">
                <div className="font-mono text-[10px] uppercase text-slate-500">
                  Factories On Target
                </div>
                <div className="cad-num mt-1 text-xl font-bold text-emerald-300">
                  {summary.factories_on_target ??
                    planFactories.filter((f) => f.status === 'on_target').length}{' '}
                  <span className="text-xs font-normal text-slate-500">
                    / {planFactories.length}
                  </span>
                </div>
              </div>
              <div className="cad-surface rounded-md p-3.5">
                <div className="font-mono text-[10px] uppercase text-slate-500">
                  Under Producing
                </div>
                <div className="cad-num mt-1 text-xl font-bold text-amber-300">
                  {summary.factories_under_producing ??
                    planFactories.filter((f) => f.status === 'under_producing').length}
                </div>
              </div>
              <div className="cad-surface rounded-md p-3.5">
                <div className="font-mono text-[10px] uppercase text-slate-500">
                  Missing / Unmatched
                </div>
                <div className="cad-num mt-1 text-xl font-bold text-rose-400">
                  {summary.factories_missing ??
                    planFactories.filter(
                      (f) => f.status === 'missing' || f.status === 'unmatched',
                    ).length}
                </div>
              </div>
              <div className="cad-surface rounded-md p-3.5">
                <div className="font-mono text-[10px] uppercase text-slate-500">
                  Train Routes Matched
                </div>
                <div className="cad-num mt-1 text-xl font-bold text-sky-300">
                  {summary.trains_matched ??
                    planTrains.filter((t) => t.status === 'matched').length}{' '}
                  <span className="text-xs font-normal text-slate-500">
                    / {planTrains.length}
                  </span>
                </div>
              </div>
            </div>

            {/* Global Targets Progress Bars */}
            <div className="cad-surface rounded-md p-4">
              <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                Global Target Progress ({globalTargets.length})
              </h2>
              {globalTargets.length === 0 ? (
                <div className="mt-3 font-mono text-xs text-slate-500">
                  No global targets defined in this plan.
                </div>
              ) : (
                <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2">
                  {globalTargets.map((t) => {
                    const rawPct =
                      t.target_net_per_min > 0
                        ? (t.actual_net_per_min / t.target_net_per_min) * 100
                        : 100;
                    const barPct = Math.min(100, Math.max(0, rawPct));
                    const targetUnitSuffix = t.unit === 'm3/min' ? ' m3/m' : '/m';
                    return (
                      <div
                        key={t.item_class}
                        className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex min-w-0 items-center gap-2">
                            <span className="truncate text-xs font-medium text-slate-100">
                              {t.item_name}
                            </span>
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[9px] uppercase text-slate-400">
                              {t.purpose.replace('_', ' ')}
                            </span>
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[9px] uppercase text-slate-400">
                              {t.priority}
                            </span>
                          </div>
                          <span
                            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${targetStatusStyle(
                              t.status,
                            )}`}
                          >
                            {t.status}
                          </span>
                        </div>
                        <div className="mt-2 h-2 w-full overflow-hidden rounded bg-[#141d2c]">
                          <div
                            className={`h-full transition-all ${
                              t.status === 'shortfall' ? 'bg-amber-400' : 'bg-emerald-500'
                            }`}
                            style={{ width: `${barPct}%` }}
                          />
                        </div>
                        <div className="mt-1.5 flex items-center justify-between font-mono text-[11px]">
                          <span className="cad-num text-slate-300">
                            Live {formatRate(t.actual_net_per_min, t.unit)} / Target{' '}
                            {formatRate(t.target_net_per_min, t.unit)}
                          </span>
                          <span
                            className={`cad-num ${
                              t.delta_per_min < 0 ? 'text-rose-400' : 'text-emerald-400'
                            }`}
                          >
                            {t.delta_per_min > 0 ? '+' : ''}
                            {formatNumber(t.delta_per_min, 1)}
                            {targetUnitSuffix} ({formatNumber(rawPct, 0)}%)
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Planned vs Live Factories Table */}
            <div className="cad-surface rounded-md p-4">
              <div className="mb-3 flex items-center justify-between">
                <h2 className="flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                  <Factory className="h-3.5 w-3.5 text-sky-400" />
                  Planned vs Live Factories ({planFactories.length})
                </h2>
                <span className="font-mono text-[10px] text-slate-500">
                  Click any matched row to inspect live recipes, machines, and outputs
                </span>
              </div>

              <div className="overflow-x-auto rounded border border-[#1e2a3d] bg-[#0a1019]">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#1e2a3d] font-mono text-[10px] uppercase text-slate-500">
                    <tr>
                      <th className="px-3 py-2">Planned Factory</th>
                      <th className="px-3 py-2">Match</th>
                      <th className="px-3 py-2">Status</th>
                      <th className="px-3 py-2">Build / Output %</th>
                      <th className="px-3 py-2 text-right">Live vs Target</th>
                      <th className="px-3 py-2 text-right">Power (Live / Plan)</th>
                      <th className="px-3 py-2 text-right">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#162030]">
                    {planFactories.map((rawF) => {
                      const f = rawF as PlanFactoryComparison;
                      const rawPct =
                        f.target_per_min > 0
                          ? (f.actual_per_min / f.target_per_min) * 100
                          : f.matched_factory_id
                            ? 100
                            : 0;
                      const barPct = Math.min(100, Math.max(0, rawPct));
                      const isExpanded = expandedPlanId === f.plan_id;
                      const detail = f.matched_factory_id
                        ? factoryDetails[f.matched_factory_id]
                        : undefined;
                      const facUnit = resolveFactoryUnit(f, globalTargets, detail);
                      const facUnitSuffix = facUnit === 'm3/min' ? ' m3/m' : '/m';
                      return (
                        <tr
                          key={f.plan_id}
                          onClick={() =>
                            void handleToggleFactoryRow(f.plan_id, f.matched_factory_id)
                          }
                          className="cursor-pointer hover:bg-[#101826]"
                        >
                          <td className="px-3 py-2.5" colSpan={isExpanded ? 7 : undefined}>
                            {!isExpanded ? (
                              <div>
                                <div className="flex items-center gap-1.5 font-medium text-slate-100">
                                  <ChevronRight className="h-3.5 w-3.5 text-slate-500" />
                                  <span>{f.plan_name}</span>
                                </div>
                                <div className="ml-5 font-mono text-[10px] text-slate-500">
                                  {f.primary_item_name ?? f.plan_id} | priority {f.priority}
                                </div>
                              </div>
                            ) : (
                              <div className="space-y-3">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="flex items-center gap-2">
                                    <ChevronDown className="h-3.5 w-3.5 text-sky-400" />
                                    <span className="font-semibold text-slate-100">
                                      {f.plan_name}
                                    </span>
                                    <span
                                      className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${factoryStatusStyle(
                                        f.status,
                                      )}`}
                                    >
                                      {f.status.replace('_', ' ')}
                                    </span>
                                  </div>
                                  <div className="flex items-center gap-3 font-mono text-[11px]">
                                    <span className="cad-num text-slate-300">
                                      {formatNumber(f.actual_per_min, 1)} /{' '}
                                      {formatNumber(f.target_per_min, 1)}
                                      {facUnitSuffix} ({f.delta_per_min >= 0 ? '+' : ''}
                                      {formatNumber(f.delta_per_min, 1)}
                                      {facUnitSuffix})
                                    </span>
                                    {f.matched_factory_id && (
                                      <button
                                        type="button"
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          setSelectedFactoryId(f.matched_factory_id!);
                                          setActiveView('map');
                                        }}
                                        className="rounded border border-sky-500/40 bg-sky-500/10 px-2 py-0.5 text-[10px] text-sky-300 hover:bg-sky-500/20"
                                      >
                                        Inspect on Map
                                      </button>
                                    )}
                                  </div>
                                </div>

                                {!f.matched_factory_id ? (
                                  <div className="rounded border border-dashed border-[#1e2a3d] p-3 font-mono text-xs text-slate-400">
                                    Not yet matched to a live factory cluster. Link this plan ID (
                                    <code className="text-sky-300">{f.plan_id}</code>) manually
                                    from a factory drawer if built under a different name.
                                  </div>
                                ) : detailLoadingId === f.matched_factory_id ? (
                                  <div className="flex items-center gap-2 py-3 font-mono text-xs text-slate-400">
                                    <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-400" />
                                    Loading live recipes, machines, and boundary flows...
                                  </div>
                                ) : detail ? (
                                  <div className="grid grid-cols-1 gap-3 rounded border border-[#1e2a3d] bg-[#070b11] p-3 md:grid-cols-3">
                                    <div>
                                      <div className="font-mono text-[10px] uppercase text-slate-500">
                                        Live Machines &amp; Efficiency
                                      </div>
                                      <div className="cad-num mt-1 text-xs text-slate-200">
                                        {detail.active_machines} / {detail.machine_count} active (
                                        {formatNumber(detail.avg_efficiency, 1)}% avg eff)
                                      </div>
                                      <div className="mt-1 font-mono text-[10px] text-slate-400">
                                        Live power: {formatMw(detail.power_mw)}
                                        {f.target_power_mw
                                          ? ` vs Plan ${formatMw(f.target_power_mw)}`
                                          : ''}
                                      </div>
                                    </div>
                                    <div>
                                      <div className="font-mono text-[10px] uppercase text-slate-500">
                                        Live Boundary Outputs &amp; Byproducts
                                      </div>
                                      <div className="mt-1 space-y-0.5 font-mono text-[11px]">
                                        {(detail.outputs ?? []).length === 0 ? (
                                          <span className="text-slate-500">No net outputs</span>
                                        ) : (
                                          (detail.outputs ?? []).map((o) => (
                                            <div key={o.item_class} className="text-emerald-300">
                                              {o.display_name}: {formatRate(o.rate_per_min, o.unit)}
                                            </div>
                                          ))
                                        )}
                                      </div>
                                    </div>
                                    <div>
                                      <div className="font-mono text-[10px] uppercase text-slate-500">
                                        Active Recipes ({(detail.recipe_summary ?? []).length})
                                      </div>
                                      <div className="mt-1 space-y-0.5 font-mono text-[11px] text-slate-300">
                                        {(detail.recipe_summary ?? []).length === 0 ? (
                                          <span className="text-slate-500">No recipes reported</span>
                                        ) : (
                                          (detail.recipe_summary ?? []).slice(0, 4).map((r, idx) => (
                                            <div key={idx} className="truncate">
                                              {String(r.recipe_name ?? r.recipe_class ?? 'Recipe')}{' '}
                                              x{String(r.machine_count ?? 1)}
                                            </div>
                                          ))
                                        )}
                                      </div>
                                    </div>
                                  </div>
                                ) : null}
                              </div>
                            )}
                          </td>
                          {!isExpanded && (
                            <>
                              <td className="px-3 py-2.5">
                                {f.matched_factory_name ? (
                                  <div>
                                    <div className="text-slate-200">{f.matched_factory_name}</div>
                                    <div className="font-mono text-[10px] text-slate-500">
                                      via {f.match_confidence}
                                    </div>
                                  </div>
                                ) : (
                                  <span className="font-mono text-[11px] text-slate-500">
                                    Unmatched
                                  </span>
                                )}
                              </td>
                              <td className="px-3 py-2.5">
                                <span
                                  className={`inline-flex rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${factoryStatusStyle(
                                    f.status,
                                  )}`}
                                >
                                  {f.status.replace('_', ' ')}
                                </span>
                              </td>
                              <td className="px-3 py-2.5">
                                <div className="flex items-center gap-2">
                                  <div className="h-1.5 w-20 overflow-hidden rounded bg-[#141d2c]">
                                    <div
                                      className={`h-full ${
                                        f.status === 'on_target' || f.status === 'over_producing'
                                          ? 'bg-emerald-500'
                                          : f.status === 'under_producing'
                                            ? 'bg-amber-400'
                                            : 'bg-rose-500'
                                      }`}
                                      style={{ width: `${barPct}%` }}
                                    />
                                  </div>
                                  <span className="cad-num font-mono text-[11px] text-slate-300">
                                    {formatNumber(rawPct, 0)}%
                                  </span>
                                </div>
                              </td>
                              <td className="cad-num px-3 py-2.5 text-right">
                                <div className="text-slate-100">
                                  {formatNumber(f.actual_per_min, 1)}{' '}
                                  <span className="text-slate-500">
                                    / {formatNumber(f.target_per_min, 1)}
                                    {facUnitSuffix}
                                  </span>
                                </div>
                                <div
                                  className={`text-[10px] ${
                                    f.delta_per_min < -0.05
                                      ? 'text-rose-400'
                                      : f.delta_per_min > 0.05
                                        ? 'text-emerald-400'
                                        : 'text-slate-500'
                                  }`}
                                >
                                  {f.delta_per_min > 0 ? '+' : ''}
                                  {formatNumber(f.delta_per_min, 1)}
                                  {facUnitSuffix}
                                </div>
                              </td>
                              <td className="cad-num px-3 py-2.5 text-right text-slate-300">
                                {f.actual_power_mw !== null && f.actual_power_mw !== undefined
                                  ? formatMw(f.actual_power_mw)
                                  : 'n/a'}
                                {f.target_power_mw !== null && f.target_power_mw !== undefined && (
                                  <div className="text-[10px] text-slate-500">
                                    plan {formatMw(f.target_power_mw)}
                                  </div>
                                )}
                              </td>
                              <td className="px-3 py-2.5 text-right">
                                {f.matched_factory_id ? (
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setSelectedFactoryId(f.matched_factory_id!);
                                      setActiveView('map');
                                    }}
                                    className="rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[10px] text-sky-300 hover:bg-sky-500/20"
                                  >
                                    Inspect
                                  </button>
                                ) : (
                                  <span className="font-mono text-[10px] text-slate-600">
                                    Not built
                                  </span>
                                )}
                              </td>
                            </>
                          )}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>

            {/* Bottom Row: Merged Station Bay Alignment + Planned Train Route Coverage */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {/* Merged Station Bay Alignment */}
              <div className="cad-surface rounded-md p-4">
                <h2 className="flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                  <MapPin className="h-3.5 w-3.5 text-amber-400" />
                  Station &amp; Merged Bay Alignment ({planStations.length})
                </h2>

                {planStations.length === 0 ? (
                  <div className="mt-3 rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                    No planned stations declared in this plan.
                  </div>
                ) : (
                  <div className="mt-3 space-y-2.5">
                    {planStations.map((st) => {
                      const bayMismatches = st.bay_mismatches ?? [];
                      return (
                      <div
                        key={st.station_id}
                        className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex min-w-0 items-center gap-2">
                            <span className="truncate text-xs font-medium text-slate-100">
                              {st.name_hint}
                            </span>
                            {st.is_merged && (
                              <span className="rounded border border-violet-500/40 bg-violet-500/15 px-1.5 py-0.5 font-mono text-[9px] uppercase text-violet-300">
                                Merged
                              </span>
                            )}
                          </div>
                          <span
                            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${matchStatusStyle(
                              st.status,
                            )}`}
                          >
                            {st.status}
                          </span>
                        </div>

                        <div className="mt-1 font-mono text-[11px] text-slate-400">
                          Matched:{' '}
                          <span className="text-slate-200">
                            {st.matched_station_name ?? 'None'}
                          </span>
                        </div>

                        {bayMismatches.length > 0 ? (
                          <ul className="mt-2 space-y-1 font-mono text-[11px] text-amber-300">
                            {bayMismatches.map((msg, idx) => (
                              <li key={idx} className="flex items-start gap-1.5">
                                <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                                <span>{msg}</span>
                              </li>
                            ))}
                          </ul>
                        ) : (
                          st.status === 'matched' && (
                            <div className="mt-1.5 flex items-center gap-1 font-mono text-[10px] text-emerald-400">
                              <CheckCircle2 className="h-3 w-3" />
                              All planned bays aligned
                            </div>
                          )
                        )}
                      </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* Planned Train Route Coverage */}
              <div className="cad-surface rounded-md p-4">
                <h2 className="flex items-center gap-1.5 font-mono text-xs font-semibold uppercase tracking-wider text-slate-300">
                  <TrainFront className="h-3.5 w-3.5 text-sky-400" />
                  Planned Train Route Coverage ({planTrains.length})
                </h2>

                {planTrains.length === 0 ? (
                  <div className="mt-3 rounded border border-dashed border-[#1e2a3d] p-4 text-center font-mono text-xs text-slate-500">
                    No planned train routes declared in this plan.
                  </div>
                ) : (
                  <div className="mt-3 space-y-2.5">
                    {planTrains.map((tr) => {
                      const trainIssues = tr.issues ?? [];
                      return (
                      <div
                        key={tr.route_id}
                        className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex min-w-0 items-center gap-2">
                            <span className="truncate text-xs font-medium text-slate-100">
                              {tr.plan_name}
                            </span>
                            {tr.locked && (
                              <span
                                className="inline-flex items-center gap-0.5 rounded border border-slate-600/60 bg-slate-700/30 px-1.5 py-0.5 font-mono text-[9px] uppercase text-slate-300"
                                title="Route locked in plan"
                              >
                                <Lock className="h-2.5 w-2.5" />
                                Locked
                              </span>
                            )}
                          </div>
                          <span
                            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${matchStatusStyle(
                              tr.status,
                            )}`}
                          >
                            {tr.status}
                          </span>
                        </div>

                        <div className="mt-2 grid grid-cols-3 gap-2 font-mono text-[11px]">
                          <div>
                            <div className="text-[10px] text-slate-500">Fleet</div>
                            <div className="cad-num text-slate-200">
                              {tr.fleet_count_actual} / {tr.fleet_count_planned}
                            </div>
                          </div>
                          <div>
                            <div className="text-[10px] text-slate-500">Consist</div>
                            <div className="truncate text-slate-200">
                              {tr.consist_actual ?? 'none'}{' '}
                              {tr.consist_planned ? `(plan ${tr.consist_planned})` : ''}
                            </div>
                          </div>
                          <div>
                            <div className="text-[10px] text-slate-500">Loop Time</div>
                            <div className="cad-num text-slate-200">
                              {tr.actual_loop_min !== null && tr.actual_loop_min !== undefined
                                ? `${formatNumber(tr.actual_loop_min, 1)}m`
                                : 'n/a'}
                              {tr.expected_loop_min !== null && tr.expected_loop_min !== undefined
                                ? ` / ${formatNumber(tr.expected_loop_min, 1)}m`
                                : ''}
                            </div>
                          </div>
                        </div>

                        {trainIssues.length > 0 && (
                          <ul className="mt-2 space-y-1 font-mono text-[11px] text-amber-300">
                            {trainIssues.map((issue, idx) => (
                              <li key={idx} className="flex items-start gap-1.5">
                                <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                                <span>{issue}</span>
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          </div>
            );
          })()
        )}
      </div>
    </div>
  );
}
