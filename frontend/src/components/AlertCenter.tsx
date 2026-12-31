import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertOctagon,
  AlertTriangle,
  BellOff,
  BellRing,
  Box,
  ChevronDown,
  ChevronRight,
  Clock,
  EyeOff,
  Info,
  ListChecks,
  MapPin,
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
  type AlertItem,
  type AlertListResponse,
  type StationDetail,
} from '../api/client';
import { useAppStore } from '../store';
import type { StagedPatchOperation } from '../store/slices/trainsSlice';
import { getViewById } from '../views/registry';
import { InferredBadge, LegacyBadge, SeverityBadge } from './telemetry';
import {
  StationPill,
  getStationConciseLabel,
  getStationRawName,
} from './StationPill';

type AlertCategory = AlertItem['category'] | 'all';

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
};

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

export function AlertCenter() {
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const setHideLegacy = useAppStore((s) => s.setHideLegacy);
  const includeMutedAlerts = useAppStore((s) => s.includeMutedAlerts);
  const setIncludeMutedAlerts = useAppStore((s) => s.setIncludeMutedAlerts);
  const setAlertDrawerOpen = useAppStore((s) => s.setAlertDrawerOpen);
  const setAlertCounts = useAppStore((s) => s.setAlertCounts);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setSelectedStationId = useAppStore((s) => s.setSelectedStationId);
  const openFactory3D = useAppStore((s) => s.openFactory3D);
  const setHighlightedItemClass = useAppStore((s) => s.setHighlightedItemClass);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const activeSnapshotId = useAppStore((s) => s.activeSnapshotId);
  const stageOperation = useAppStore((s) => s.stageOperation);
  const setPatchReviewOpen = useAppStore((s) => s.setPatchReviewOpen);
  const setSelectedPowerCircuitId = useAppStore((s) => s.setSelectedPowerCircuitId);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);

  const [data, setData] = useState<AlertListResponse | null>(null);
  const [stationsById, setStationsById] = useState<Map<string, StationDetail>>(
    () => new Map(),
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [category, setCategory] = useState<AlertCategory>('all');
  const [query, setQuery] = useState('');
  const [expandedFingerprints, setExpandedFingerprints] = useState<Record<string, boolean>>({});
  const [mutingFingerprint, setMutingFingerprint] = useState<string | null>(null);
  const [reasonDraftFor, setReasonDraftFor] = useState<string | null>(null);
  const [muteReason, setMuteReason] = useState('');

  const fetchAlerts = useCallback(
    (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      Promise.all([
        api.getAlerts(
          { hide_legacy: hideLegacy, include_muted: includeMutedAlerts },
          signal,
        ),
        api.listStations(signal).catch(() => null),
      ])
        .then(([res, stationsRes]) => {
          setData(res);
          setAlertCounts({
            critical: res.critical_count,
            warning: res.warning_count,
            info: res.info_count,
          });
          if (stationsRes?.stations) {
            const stMap = new Map<string, StationDetail>();
            for (const st of stationsRes.stations) {
              stMap.set(st.station_id, st);
            }
            setStationsById(stMap);
          }
        })
        .catch((err: unknown) => {
          if (signal?.aborted) return;
          setError(err instanceof Error ? err.message : 'Unable to load alerts.');
        })
        .finally(() => {
          if (!signal?.aborted) setLoading(false);
        });
    },
    [hideLegacy, includeMutedAlerts, setAlertCounts],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    fetchAlerts(ctrl.signal);
    return () => ctrl.abort();
  }, [fetchAlerts, dataVersion]);

  const filteredAlerts = useMemo(() => {
    const all = (data?.alerts ?? []) as ActionableAlertItem[];
    const q = query.trim().toLowerCase();
    return all.filter((al) => {
      if (category !== 'all' && al.category !== category) return false;
      if (q) {
        const st = al.entity_id ? stationsById.get(al.entity_id) : undefined;
        const hay = `${al.title} ${al.detail} ${al.diagnosis ?? ''} ${al.highlight_item_name ?? ''} ${al.code} ${al.category} ${al.entity_id ?? ''} ${st ? getStationRawName(st) : ''} ${st ? getStationConciseLabel(st) : ''} ${st?.parent_factory_name ?? ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [data?.alerts, category, query, stationsById]);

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

  const toggleExpanded = (fingerprint: string) => {
    setExpandedFingerprints((prev) => ({
      ...prev,
      [fingerprint]: !prev[fingerprint],
    }));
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
    const snapId = activeSnapshotId ?? data?.snapshot_id ?? null;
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
        <div className="border-b border-[#1e2a3d] bg-[#0b1019] px-5 py-3.5">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded border border-rose-500/40 bg-rose-500/10 text-rose-400">
                <BellRing className="h-4 w-4" />
              </div>
              <div>
                <h2 className="text-sm font-semibold text-slate-100">Alert Center</h2>
                <div className="mt-0.5 flex items-center gap-2 font-mono text-[10px]">
                  <span className="cad-num text-rose-300">
                    {data?.critical_count ?? 0} critical
                  </span>
                  <span className="text-slate-600">|</span>
                  <span className="cad-num text-amber-300">
                    {data?.warning_count ?? 0} warning
                  </span>
                  <span className="text-slate-600">|</span>
                  <span className="cad-num text-sky-300">{data?.info_count ?? 0} info</span>
                  <span className="text-slate-600">|</span>
                  <span className="text-slate-400">Click any alert for diagnosis</span>
                </div>
              </div>
            </div>

            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => fetchAlerts()}
                className="rounded border border-[#1e2a3d] p-1.5 text-slate-400 hover:border-slate-600 hover:text-slate-100"
                title="Refresh alerts"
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

          {/* Filter & Toggles Toolbar */}
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <div className="relative min-w-[180px] flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter by code, item, entity, or diagnosis..."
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
          <div className="mt-2.5 flex flex-wrap gap-1">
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

        {/* Severity-Grouped List */}
        <div className="flex-1 space-y-5 overflow-y-auto p-5">
          {error && (
            <div className="rounded border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          )}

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
            const borderAccent =
              sev === 'critical'
                ? 'border-l-rose-500'
                : sev === 'warning'
                  ? 'border-l-amber-400'
                  : 'border-l-sky-400';

            return (
              <section key={sev} className="space-y-2.5">
                <div className={`flex items-center gap-2 font-mono text-xs font-semibold uppercase tracking-wider ${headerColor}`}>
                  <Icon className="h-3.5 w-3.5" />
                  <span>{sev}</span>
                  <span className="cad-num rounded bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-slate-300">
                    {list.length}
                  </span>
                </div>

                <div className="space-y-2">
                  {list.map((alert) => {
                    const isBusy = mutingFingerprint === alert.fingerprint;
                    const isExpanded = Boolean(expandedFingerprints[alert.fingerprint]);
                    const showReasonBox = reasonDraftFor === alert.fingerprint;

                    const factoryId =
                      alert.related_factory_id ??
                      (alert.entity_type === 'factory' ? alert.entity_id : null);
                    const trainId =
                      alert.related_train_id ??
                      (alert.entity_type === 'train' ? alert.entity_id : null);
                    const circuitId =
                      alert.related_circuit_id !== null &&
                      alert.related_circuit_id !== undefined
                        ? alert.related_circuit_id
                        : null;

                    const canShowOnMap = Boolean(
                      alert.pos_m ||
                        alert.entity_type === 'factory' ||
                        alert.entity_type === 'train' ||
                        alert.entity_type === 'station',
                    );
                    const canOpen3D = Boolean(factoryId);
                    const canInspectTrain = Boolean(trainId);
                    const canHighlightItemIn3D = Boolean(
                      alert.highlight_item_class && factoryId,
                    );
                    const hasQuickFix = Boolean(alert.quick_fix_op);
                    const recommendedActions = alert.recommended_actions ?? [];
                    const referencedStation =
                      alert.entity_id && stationsById.has(alert.entity_id)
                        ? stationsById.get(alert.entity_id)!
                        : alert.entity_type === 'station' && alert.entity_id
                          ? { station_id: alert.entity_id, name: alert.entity_id }
                          : null;
                    const diagnosisText =
                      alert.diagnosis && alert.diagnosis.trim().length > 0
                        ? alert.diagnosis
                        : alert.detail;

                    return (
                      <article
                        key={alert.fingerprint}
                        onClick={() => toggleExpanded(alert.fingerprint)}
                        className={`cad-surface cursor-pointer rounded-md border-l-2 p-3.5 transition-colors hover:border-[#2c3f5c] ${borderAccent} ${
                          isExpanded ? 'ring-1 ring-[#2a3c58]' : ''
                        } ${alert.muted ? 'opacity-65' : ''}`}
                      >
                        {/* Top Header & Badges */}
                        <div className="flex items-start justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <SeverityBadge severity={alert.severity} />
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                              {alert.category}
                            </span>
                            <span className="font-mono text-[10px] text-slate-400">
                              {alert.code}
                            </span>
                            {alert.inferred && <InferredBadge />}
                            {alert.is_legacy && <LegacyBadge />}
                            {hasQuickFix && (
                              <span className="inline-flex items-center gap-1 rounded border border-emerald-500/45 bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-200">
                                <Wrench className="h-2.5 w-2.5" />
                                1-CLICK FIX
                              </span>
                            )}
                            {alert.muted && (
                              <span className="inline-flex items-center gap-1 rounded border border-slate-600 bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                                <BellOff className="h-2.5 w-2.5" />
                                MUTED
                              </span>
                            )}
                          </div>

                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              toggleExpanded(alert.fingerprint);
                            }}
                            className="inline-flex shrink-0 items-center gap-1 rounded border border-[#243349] bg-[#0b1019] px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-500 hover:text-white"
                            aria-expanded={isExpanded}
                            title={isExpanded ? 'Collapse diagnosis' : 'Expand diagnosis and actions'}
                          >
                            {isExpanded ? (
                              <>
                                <ChevronDown className="h-3 w-3 text-cyan-300" />
                                Hide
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
                          {alert.detail}
                        </p>

                        {alert.muted && (alert.mute_reason || alert.muted_until) && (
                          <div className="mt-2 rounded bg-[#0b1019] px-2.5 py-1.5 font-mono text-[10px] text-slate-400">
                            {alert.mute_reason && <span>Reason: {alert.mute_reason}. </span>}
                            {alert.muted_until && <span>Until: {alert.muted_until}</span>}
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

                            {/* Direct Contextual Action Buttons inside Expanded Panel */}
                            {(canHighlightItemIn3D || hasQuickFix || circuitId !== null) && (
                              <div className="flex flex-wrap items-center gap-2 border-t border-[#1a2536] pt-2.5">
                                {canHighlightItemIn3D && factoryId && alert.highlight_item_class && (
                                  <button
                                    type="button"
                                    onClick={() =>
                                      handleOpen3D(factoryId, alert.highlight_item_class)
                                    }
                                    className="inline-flex items-center gap-1.5 rounded border border-cyan-400/50 bg-cyan-500/15 px-2.5 py-1.5 font-mono text-[11px] font-medium text-cyan-100 hover:bg-cyan-500/25"
                                  >
                                    <Sparkles className="h-3.5 w-3.5 text-cyan-300" />
                                    Highlight {alert.highlight_item_name || alert.highlight_item_class} in 3D
                                  </button>
                                )}

                                {hasQuickFix && alert.quick_fix_op && (
                                  <button
                                    type="button"
                                    onClick={() => handleStageQuickFix(alert.quick_fix_op!)}
                                    className="inline-flex items-center gap-1.5 rounded border border-emerald-400/55 bg-emerald-500/15 px-2.5 py-1.5 font-mono text-[11px] font-medium text-emerald-100 hover:bg-emerald-500/25"
                                  >
                                    <Wrench className="h-3.5 w-3.5 text-emerald-300" />
                                    {alert.quick_fix_label || 'Stage Fix in Patcher'}
                                  </button>
                                )}

                                {circuitId !== null && (
                                  <button
                                    type="button"
                                    onClick={() => handleInspectCircuit(circuitId)}
                                    className="inline-flex items-center gap-1.5 rounded border border-amber-400/50 bg-amber-500/15 px-2.5 py-1.5 font-mono text-[11px] font-medium text-amber-100 hover:bg-amber-500/25"
                                  >
                                    <Zap className="h-3.5 w-3.5 text-amber-300" />
                                    Inspect Circuit #{circuitId} in Power Grid
                                  </button>
                                )}
                              </div>
                            )}
                          </div>
                        )}

                        {/* Deep-link jump buttons + Snooze / Mute controls */}
                        <div
                          onClick={(e) => e.stopPropagation()}
                          className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[#1e2a3d] pt-2.5"
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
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
                            {canOpen3D && factoryId && (
                              <button
                                type="button"
                                onClick={() => handleOpen3D(factoryId)}
                                className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-1 font-mono text-[11px] text-cyan-200 hover:bg-cyan-500/20"
                              >
                                <Box className="h-3 w-3" />
                                Open 3D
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
                      </article>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>
      </div>
    </div>
  );
}
