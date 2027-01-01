import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Bot,
  Check,
  CheckCircle2,
  Clock,
  CloudUpload,
  Copy,
  Download,
  Edit3,
  FileCheck2,
  History,
  Info,
  Loader2,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  TrainFront,
  Trash2,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import {
  api,
  type ExportAuditRecord,
  type PatchExportResponse,
  type PatchOperation,
  type PatchPreviewResponse,
  type PatchProposalRecord,
  type PatchProposalStatus,
  type ServerStateResponse,
  type ServerUploadResponse,
} from '../../api/client';
import { useAppStore } from '../../store';
import { formatRelativeAge } from '../../components/telemetry';
import {
  buildDefaultExportName,
  describeStagedOp,
  formatDiffValue,
  formatDurationSec,
} from './trainUtils';

type ProposalFilter = PatchProposalStatus | 'all';

function formatKm(meters: number | undefined): string {
  const km = (meters ?? 0) / 1000;
  return km >= 10 ? km.toFixed(1) : km.toFixed(2);
}

function formatLoopMin(minutes: number | undefined): string {
  return (minutes ?? 0).toFixed(1);
}

function PatchGuardrailCallouts({
  preview,
  compact = false,
}: {
  preview: PatchPreviewResponse | null | undefined;
  compact?: boolean;
}) {
  if (!preview) return null;

  const routeMetrics = preview.route_metrics ?? [];
  const consistWarnings = preview.consist_alignment_warnings ?? [];
  const throughputShortfalls = (preview.item_throughput_impacts ?? []).filter(
    (imp) => imp.is_shortfall,
  );
  const mainlineWarnings = preview.mainline_obstruction_warnings ?? [];

  if (
    routeMetrics.length === 0 &&
    consistWarnings.length === 0 &&
    throughputShortfalls.length === 0 &&
    mainlineWarnings.length === 0
  ) {
    return null;
  }

  const pad = compact ? 'px-3 py-2' : 'p-3.5';

  return (
    <div className="space-y-2.5">
      {/* Route Loop Impact */}
      {routeMetrics.length > 0 && (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-2">
            {routeMetrics.map((rm) => {
              const hasUnreachable = (rm.unreachable_legs?.length ?? 0) > 0;
              return (
                <div
                  key={`rm-${rm.train_id}`}
                  className={`inline-flex flex-wrap items-center gap-x-2 gap-y-1 rounded border px-2.5 py-1.5 font-mono text-[11px] ${
                    hasUnreachable
                      ? 'border-rose-500/45 bg-rose-500/10 text-rose-200'
                      : 'border-sky-500/35 bg-sky-500/10 text-sky-100'
                  }`}
                >
                  <span className="font-semibold text-slate-100">{rm.train_name}</span>
                  <span className="text-slate-500">·</span>
                  <span>
                    Loop distance:{' '}
                    <span className="cad-num font-semibold">
                      {formatKm(rm.before_distance_m)} -&gt; {formatKm(rm.after_distance_m)} km
                    </span>
                  </span>
                  <span className="text-slate-500">·</span>
                  <span>
                    Est. loop:{' '}
                    <span className="cad-num font-semibold">
                      {formatLoopMin(rm.before_est_loop_min)} -&gt; {formatLoopMin(rm.after_est_loop_min)} min
                    </span>
                  </span>
                  {hasUnreachable && (
                    <span className="rounded border border-rose-400/50 bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-rose-200">
                      {rm.unreachable_legs?.length} Unreachable
                    </span>
                  )}
                </div>
              );
            })}
          </div>

          {routeMetrics.some((rm) => (rm.unreachable_legs?.length ?? 0) > 0) && (
            <div className={`rounded border border-rose-500/45 bg-rose-500/10 ${pad} text-xs text-rose-200`}>
              <div className="flex items-center gap-1.5 font-mono text-[11px] font-semibold uppercase text-rose-300">
                <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                <span>Unreachable Track Legs</span>
              </div>
              <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-rose-200/90">
                {routeMetrics.flatMap((rm) =>
                  (rm.unreachable_legs ?? []).map((leg, idx) => (
                    <li key={`uleg-${rm.train_id}-${idx}`}>
                      <span className="font-medium text-rose-100">{rm.train_name}:</span>{' '}
                      {leg.from_station_name} -&gt; {leg.to_station_name} ({leg.reason || 'no directed rail path'})
                    </li>
                  )),
                )}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* Wagon / Bay Alignment Warnings */}
      {consistWarnings.length > 0 && (
        <div className={`rounded border border-amber-500/45 bg-amber-500/10 ${pad} text-xs text-amber-200`}>
          <div className="flex items-center gap-1.5 font-mono text-[11px] font-semibold uppercase text-amber-300">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />
            <span>Wagon / Bay Alignment ({consistWarnings.length})</span>
          </div>
          <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-amber-100/90">
            {consistWarnings.map((w, idx) => {
              const carLabel = w.wagon_count === 1 ? 'car' : 'cars';
              const itemPart = w.item_name ? ` (${w.item_name})` : '';
              return (
                <li key={`cw-${w.train_id}-${w.station_id}-${w.bay_index}-${idx}`}>
                  <span className="font-medium text-amber-100">{w.train_name}</span> has{' '}
                  {w.wagon_count} {carLabel}; Bay {w.bay_index}
                  {itemPart} at {w.station_name} will not transfer
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {/* Fleet Throughput Shortfalls */}
      {throughputShortfalls.length > 0 && (
        <div className={`rounded border border-amber-500/50 bg-amber-950/35 ${pad} text-xs text-amber-100`}>
          <div className="flex items-center gap-1.5 font-mono text-[11px] font-semibold uppercase text-amber-300">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />
            <span>Fleet Throughput Shortfall ({throughputShortfalls.length})</span>
          </div>
          <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-amber-100/90">
            {throughputShortfalls.map((imp, idx) => {
              const unitSuffix = imp.unit === 'm3/min' ? ' m3/m' : '/m';
              const capAfter = Math.round(imp.after_capacity_per_min ?? 0);
              const req = Math.round(imp.required_per_min ?? 0);
              const capBefore = Math.round(imp.before_capacity_per_min ?? 0);
              return (
                <li key={`tp-${imp.item_class}-${idx}`}>
                  <span className="font-medium text-rose-200">{imp.item_name}:</span>{' '}
                  <span className="cad-num font-semibold text-rose-200">
                    {capAfter}
                    {unitSuffix} capacity
                  </span>{' '}
                  vs{' '}
                  <span className="cad-num font-semibold text-amber-100">
                    {req}
                    {unitSuffix} demand
                  </span>
                  {capBefore !== capAfter && (
                    <span className="ml-1.5 font-mono text-[11px] text-amber-300/80">
                      (was {capBefore}
                      {unitSuffix})
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {/* Mainline Blockage Risk */}
      {mainlineWarnings.length > 0 && (
        <div className={`rounded border border-rose-500/55 bg-rose-500/10 ${pad} text-xs text-rose-200`}>
          <div className="flex items-center gap-1.5 font-mono text-[11px] font-semibold uppercase text-rose-300">
            <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-rose-400" />
            <span>Mainline Blockage Risk ({mainlineWarnings.length})</span>
          </div>
          <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-rose-100/90">
            {mainlineWarnings.map((w, idx) => {
              const blocked = w.blocked_train_names ?? [];
              return (
                <li key={`ml-${w.train_id}-${idx}`}>
                  {blocked.length > 0 ? (
                    <>
                      Stopping <span className="font-medium text-rose-100">{w.train_name}</span> on
                      shared track blocks {blocked.length} active{' '}
                      {blocked.length === 1 ? 'train' : 'trains'}:{' '}
                      <span className="font-medium text-rose-100">{blocked.join(', ')}</span>
                    </>
                  ) : (
                    w.message
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

export function PatchReviewModal() {
  const open = useAppStore((s) => s.patchReviewOpen);
  const setOpen = useAppStore((s) => s.setPatchReviewOpen);
  const stagedOperations = useAppStore((s) => s.stagedOperations);
  const stagedSourceSnapshotId = useAppStore((s) => s.stagedSourceSnapshotId);
  const activeSnapshotId = useAppStore((s) => s.activeSnapshotId);
  const setActiveSnapshot = useAppStore((s) => s.setActiveSnapshot);
  const pendingProposalCount = useAppStore((s) => s.pendingProposalCount);
  const setPendingProposalCount = useAppStore((s) => s.setPendingProposalCount);
  const stageOperationsBatch = useAppStore((s) => s.stageOperationsBatch);
  const setPendingDraftTimetable = useAppStore((s) => s.setPendingDraftTimetable);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const removeStagedOperation = useAppStore((s) => s.removeStagedOperation);
  const clearStagedOperations = useAppStore((s) => s.clearStagedOperations);
  const clearStagedQueueOnly = useAppStore((s) => s.clearStagedQueueOnly);
  const rebaseStagedSnapshot = useAppStore((s) => s.rebaseStagedSnapshot);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);

  const [tab, setTab] = useState<'staged' | 'proposals' | 'exports'>('staged');
  const [allowDockedOverride, setAllowDockedOverride] = useState(false);
  const [acknowledgeDrift, setAcknowledgeDrift] = useState(false);
  const [outputSaveName, setOutputSaveName] = useState(() => buildDefaultExportName('patched'));

  const [preview, setPreview] = useState<PatchPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const [exporting, setExporting] = useState(false);
  const [exportAction, setExportAction] = useState<'local' | 'upload' | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [lastExport, setLastExport] = useState<PatchExportResponse | null>(null);

  // Agent proposals approval inbox state
  const [proposalFilter, setProposalFilter] = useState<ProposalFilter>('pending');
  const [proposals, setProposals] = useState<PatchProposalRecord[]>([]);
  const [proposalsLoading, setProposalsLoading] = useState(false);
  const [proposalsError, setProposalsError] = useState<string | null>(null);
  const [actingProposalId, setActingProposalId] = useState<number | null>(null);
  const [proposalActionError, setProposalActionError] = useState<string | null>(null);

  // Audit exports list & direct Dedicated Server upload state
  const [exportsList, setExportsList] = useState<ExportAuditRecord[]>([]);
  const [exportsLoading, setExportsLoading] = useState(false);
  const [selectedExportId, setSelectedExportId] = useState<number | null>(null);

  // Direct Dedicated Server upload state
  const [serverState, setServerState] = useState<ServerStateResponse | null>(null);
  const [uploadTargetName, setUploadTargetName] = useState('');
  const [uploading, setUploading] = useState(false);
  const [uploadResult, setUploadResult] = useState<ServerUploadResponse | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [copiedPath, setCopiedPath] = useState<string | null>(null);

  const effectiveSnapshotId = stagedSourceSnapshotId ?? activeSnapshotId;

  const loadExportsAndServer = useCallback(async (signal?: AbortSignal) => {
    setExportsLoading(true);
    try {
      const [expRes, srvRes] = await Promise.all([
        api.listPatchExports(signal).catch(() => null),
        api.getServerState(signal).catch(() => null),
      ]);
      if (signal?.aborted) return;
      if (expRes?.exports) {
        setExportsList(expRes.exports);
        if (expRes.exports.length > 0) {
          setSelectedExportId((prev) => prev ?? expRes.exports![0].id);
        }
      }
      if (srvRes) setServerState(srvRes);
    } finally {
      if (!signal?.aborted) setExportsLoading(false);
    }
  }, []);

  const loadProposals = useCallback(
    async (filter: ProposalFilter, signal?: AbortSignal) => {
      setProposalsLoading(true);
      setProposalsError(null);
      try {
        const res = await api.getPatchProposals(filter, signal);
        if (signal?.aborted) return;
        setProposals(res.proposals ?? []);
        if (typeof res.pending_count === 'number') {
          setPendingProposalCount(res.pending_count);
        }
      } catch (err: unknown) {
        if (signal?.aborted) return;
        setProposalsError(
          err instanceof Error ? err.message : 'Unable to load agent patch proposals.',
        );
      } finally {
        if (!signal?.aborted) setProposalsLoading(false);
      }
    },
    [setPendingProposalCount],
  );

  useEffect(() => {
    if (!open) return;
    if (stagedOperations.length === 0 && pendingProposalCount > 0) {
      setTab('proposals');
    } else if (stagedOperations.length === 0 && !lastExport && exportsList.length > 0) {
      setTab('exports');
    } else {
      setTab('staged');
    }
    const ctrl = new AbortController();
    loadExportsAndServer(ctrl.signal);
    return () => ctrl.abort();
  }, [open, loadExportsAndServer]);

  // Fetch agent proposals whenever modal opens, filter changes, or live SSE bumps dataVersion
  useEffect(() => {
    if (!open) return;
    const ctrl = new AbortController();
    loadProposals(proposalFilter, ctrl.signal);
    return () => ctrl.abort();
  }, [open, proposalFilter, dataVersion, loadProposals]);

  // Fetch patch preview whenever staged ops, snapshot, docked override, or live dataVersion changes
  useEffect(() => {
    if (!open || stagedOperations.length === 0 || effectiveSnapshotId === null) {
      setPreview(null);
      setPreviewError(null);
      return;
    }
    const ctrl = new AbortController();
    setPreviewLoading(true);
    setPreviewError(null);
    api
      .previewPatch(
        {
          source_snapshot_id: effectiveSnapshotId,
          operations: stagedOperations,
          allow_docked_override: allowDockedOverride,
        },
        ctrl.signal,
      )
      .then((res) => setPreview(res))
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setPreviewError(err instanceof Error ? err.message : 'Unable to compute patch preview.');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setPreviewLoading(false);
      });
    return () => ctrl.abort();
  }, [open, stagedOperations, effectiveSnapshotId, allowDockedOverride, dataVersion]);

  const activeExportRecord = useMemo(() => {
    if (selectedExportId !== null) {
      const found = exportsList.find((e) => e.id === selectedExportId);
      if (found) return found;
    }
    if (lastExport) {
      return {
        id: lastExport.export_id,
        created_at: new Date().toISOString(),
        source_snapshot_id: lastExport.source_snapshot_id,
        source_save: `snapshot #${lastExport.source_snapshot_id}`,
        output_save_name: lastExport.output_save_name,
        output_path: lastExport.output_path,
        backup_path: lastExport.backup_path,
        verified: lastExport.verified,
        local_client_tested: lastExport.local_client_tested,
        uploaded_as: null,
        summary: {},
      } satisfies ExportAuditRecord;
    }
    return exportsList[0] ?? null;
  }, [selectedExportId, exportsList, lastExport]);

  useEffect(() => {
    if (activeExportRecord) {
      setUploadTargetName(activeExportRecord.output_save_name);
    }
  }, [activeExportRecord?.id]);

  if (!open) return null;

  const latestSnapId = preview?.latest_snapshot_id ?? activeSnapshotId;
  const previewMatchesSource =
    preview !== null &&
    effectiveSnapshotId !== null &&
    preview.source_snapshot_id === effectiveSnapshotId;
  const isDrifted = previewMatchesSource
    ? Boolean(
        preview.snapshot_drifted &&
          latestSnapId !== null &&
          latestSnapId !== undefined &&
          latestSnapId !== effectiveSnapshotId,
      )
    : Boolean(
        latestSnapId !== null &&
          latestSnapId !== undefined &&
          stagedSourceSnapshotId !== null &&
          latestSnapId !== stagedSourceSnapshotId,
      );

  const hasDockedIssues = Boolean(
    (preview?.blocking_errors ?? []).some((e) => e.toLowerCase().includes('dock')) ||
      (preview?.warnings ?? []).some((w) => w.toLowerCase().includes('dock')),
  );

  const serverConfigured = serverState === null || serverState.configured;

  const lastExportAuditRecord = lastExport
    ? exportsList.find((e) => e.id === lastExport.export_id) ?? null
    : null;
  const lastExportUploadedAs =
    lastExportAuditRecord?.uploaded_as ??
    (uploadResult?.status === 'uploaded' &&
    lastExport &&
    selectedExportId === lastExport.export_id
      ? uploadResult.uploaded_as ?? null
      : null);

  const canRunExport = Boolean(
    stagedOperations.length > 0 &&
      effectiveSnapshotId !== null &&
      outputSaveName.trim().length > 0 &&
      !exporting &&
      !uploading &&
      (!preview || preview.can_export) &&
      (!isDrifted || acknowledgeDrift),
  );

  const handleRebase = () => {
    if (latestSnapId === null || latestSnapId === undefined) return;
    rebaseStagedSnapshot(latestSnapId);
    setAcknowledgeDrift(false);
    if (activeSnapshotId !== latestSnapId) {
      setActiveSnapshot(latestSnapId, preview?.source_save_hash ?? '');
      bumpDataVersion();
    }
  };

  const handleExportLocal = async () => {
    if (effectiveSnapshotId === null || stagedOperations.length === 0) return;
    setExporting(true);
    setExportAction('local');
    setExportError(null);
    setUploadResult(null);
    setUploadError(null);
    try {
      const res = await api.exportPatch({
        source_snapshot_id: effectiveSnapshotId,
        output_save_name: outputSaveName.trim(),
        operations: stagedOperations,
        allow_docked_override: allowDockedOverride,
        acknowledge_snapshot_drift: acknowledgeDrift,
      });
      setLastExport(res);
      setSelectedExportId(res.export_id);
      setUploadTargetName(res.output_save_name);
      clearStagedQueueOnly();
      setOutputSaveName(buildDefaultExportName('patched'));
      await loadExportsAndServer();
      bumpDataVersion();
    } catch (err: unknown) {
      setExportError(err instanceof Error ? err.message : 'Local export failed.');
    } finally {
      setExporting(false);
      setExportAction(null);
    }
  };

  const handleExportAndUpload = async () => {
    if (effectiveSnapshotId === null || stagedOperations.length === 0) return;
    const trimmedName = outputSaveName.trim();
    if (!trimmedName) return;
    setExporting(true);
    setExportAction('upload');
    setExportError(null);
    setUploadResult(null);
    setUploadError(null);
    try {
      const exportRes = await api.exportPatch({
        source_snapshot_id: effectiveSnapshotId,
        output_save_name: trimmedName,
        operations: stagedOperations,
        allow_docked_override: allowDockedOverride,
        acknowledge_snapshot_drift: acknowledgeDrift,
      });
      setLastExport(exportRes);
      setSelectedExportId(exportRes.export_id);
      setUploadTargetName(exportRes.output_save_name);
      clearStagedQueueOnly();
      setOutputSaveName(buildDefaultExportName('patched'));

      if (exportRes.verified) {
        setUploading(true);
        try {
          const uploadRes = await api.uploadSaveToServer({
            export_id: exportRes.export_id,
            target_save_name: exportRes.output_save_name,
            confirm_local_client_tested: false,
            confirm_server_write: true,
          });
          setUploadResult(uploadRes);
        } catch (err: unknown) {
          setUploadError(err instanceof Error ? err.message : 'Upload to server failed.');
        } finally {
          setUploading(false);
        }
      }

      await loadExportsAndServer();
      bumpDataVersion();
    } catch (err: unknown) {
      setExportError(err instanceof Error ? err.message : 'Export and upload failed.');
    } finally {
      setExporting(false);
      setExportAction(null);
    }
  };

  const handleUploadExport = async (exportId: number, targetName: string) => {
    const cleanTarget = targetName.trim();
    if (!cleanTarget) return;
    setSelectedExportId(exportId);
    setUploading(true);
    setUploadError(null);
    setUploadResult(null);
    try {
      const res = await api.uploadSaveToServer({
        export_id: exportId,
        target_save_name: cleanTarget,
        confirm_local_client_tested: false,
        confirm_server_write: true,
      });
      setUploadResult(res);
      await loadExportsAndServer();
      bumpDataVersion();
    } catch (err: unknown) {
      setUploadError(err instanceof Error ? err.message : 'Upload to server failed.');
    } finally {
      setUploading(false);
    }
  };

  const handleApproveAndStage = async (proposal: PatchProposalRecord) => {
    setActingProposalId(proposal.id);
    setProposalActionError(null);
    try {
      await api.updatePatchProposal(proposal.id, { status: 'staged' });
      stageOperationsBatch(
        activeSnapshotId ?? proposal.source_snapshot_id,
        proposal.operations,
      );
      bumpDataVersion();
      await loadProposals(proposalFilter);
      setTab('staged');
    } catch (err: unknown) {
      setProposalActionError(
        err instanceof Error ? err.message : 'Could not approve and stage proposal.',
      );
    } finally {
      setActingProposalId(null);
    }
  };

  const handleOpenProposalInTimetableEditor = (proposal: PatchProposalRecord) => {
    const timetableOp = proposal.operations.find(
      (op): op is Extract<PatchOperation, { op: 'set_timetable' }> =>
        op.op === 'set_timetable',
    );
    if (!timetableOp) return;
    setPendingDraftTimetable({
      trainId: timetableOp.train_id,
      stops: timetableOp.stops,
      proposalId: proposal.id,
      proposalTitle: proposal.title,
    });
    setSelectedTrainId(timetableOp.train_id);
    setOpen(false);
    setActiveView('trains');
  };

  const handleDismissProposal = async (proposal: PatchProposalRecord) => {
    setActingProposalId(proposal.id);
    setProposalActionError(null);
    try {
      await api.updatePatchProposal(proposal.id, { status: 'dismissed' });
      await loadProposals(proposalFilter);
      bumpDataVersion();
    } catch (err: unknown) {
      setProposalActionError(
        err instanceof Error ? err.message : 'Could not dismiss proposal.',
      );
    } finally {
      setActingProposalId(null);
    }
  };

  const copyToClipboard = (text: string) => {
    if (!navigator.clipboard) return;
    navigator.clipboard
      .writeText(text)
      .then(() => {
        setCopiedPath(text);
        window.setTimeout(() => setCopiedPath((prev) => (prev === text ? null : prev)), 1800);
      })
      .catch(() => {
        // Ignore clipboard denial
      });
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Review and Export Save Changes"
    >
      <div className="cad-panel flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden rounded-lg shadow-2xl">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1e2a3d] bg-[#0b1019] px-5 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-amber-500/40 bg-amber-500/10 text-amber-400">
              <Wrench className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Review &amp; Export Save Changes
              </h2>
              <p className="font-mono text-[11px] text-slate-400">
                Verify train &amp; station edits and upload a new save file to your server (never overwrites or auto-loads).
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="flex flex-wrap rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-xs">
              <button
                type="button"
                onClick={() => setTab('staged')}
                className={`rounded px-2.5 py-1 transition ${
                  tab === 'staged'
                    ? 'bg-amber-500/20 text-amber-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Staged Edits ({stagedOperations.length})
              </button>
              <button
                type="button"
                onClick={() => setTab('proposals')}
                className={`flex items-center gap-1.5 rounded px-2.5 py-1 transition ${
                  tab === 'proposals'
                    ? 'bg-sky-500/20 text-sky-200'
                    : pendingProposalCount > 0
                      ? 'text-sky-300 hover:text-sky-100'
                      : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>Agent Proposals ({pendingProposalCount})</span>
              </button>
              <button
                type="button"
                onClick={() => setTab('exports')}
                className={`flex items-center gap-1 rounded px-2.5 py-1 transition ${
                  tab === 'exports'
                    ? 'bg-cyan-500/20 text-cyan-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <History className="h-3.5 w-3.5" />
                Exports &amp; Upload ({exportsList.length})
              </button>
            </div>

            <button
              type="button"
              onClick={() => setOpen(false)}
              className="rounded border border-[#1e2a3d] p-1.5 text-slate-400 hover:border-slate-600 hover:text-slate-100"
              aria-label="Close patch review"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {tab === 'staged' && (
            <>
              {/* Safety invariants banner: Rollback window + IsEditedSave */}
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div className="rounded border border-amber-500/35 bg-amber-500/10 p-3">
                  <div className="flex items-center gap-2 font-mono text-[11px] font-semibold uppercase text-amber-300">
                    <Clock className="h-3.5 w-3.5" />
                    <span>Rollback Window Since Base Save</span>
                  </div>
                  <div className="cad-num mt-1 text-lg font-bold text-amber-200">
                    {preview ? formatDurationSec(preview.rollback_window_sec) : 'Awaiting preview'}
                  </div>
                  <p className="mt-1 text-[11px] leading-relaxed text-amber-200/80">
                    Base snapshot #{effectiveSnapshotId ?? 'none'}. Loading a patched save resets server progress to that snapshot timestamp.
                  </p>
                </div>

                <div className="rounded border border-sky-500/35 bg-sky-500/10 p-3">
                  <div className="flex items-center gap-2 font-mono text-[11px] font-semibold uppercase text-sky-300">
                    <Info className="h-3.5 w-3.5" />
                    <span>Save Safety Note</span>
                  </div>
                  <p className="mt-1.5 text-xs leading-relaxed text-sky-100/90">
                    Safe New Save File: Uploaded saves are marked as edited by Satisfactory (no gameplay or achievement impact) and never overwrite existing saves.
                  </p>
                </div>
              </div>

              {/* Snapshot drift rebase alert */}
              {isDrifted &&
                stagedOperations.length > 0 &&
                latestSnapId !== null &&
                latestSnapId !== undefined &&
                latestSnapId !== effectiveSnapshotId && (
                <div className="rounded border border-rose-500/50 bg-rose-500/10 p-3.5">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="flex items-start gap-2.5">
                      <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                      <div>
                        <h3 className="font-mono text-xs font-semibold uppercase text-rose-200">
                          Snapshot Drift Detected
                        </h3>
                        <p className="mt-1 text-xs text-rose-200/90">
                          Staged operations are bound to snapshot #{stagedSourceSnapshotId}, but newer autosave snapshot #{latestSnapId} has arrived. Rebase your staged operations to the latest snapshot before exporting to minimize rollback loss.
                        </p>
                      </div>
                    </div>
                    {latestSnapId !== null && latestSnapId !== undefined && (
                      <button
                        type="button"
                        onClick={handleRebase}
                        className="inline-flex shrink-0 items-center gap-1.5 rounded border border-rose-400/60 bg-rose-500/20 px-3 py-1.5 font-mono text-xs font-medium text-rose-100 hover:bg-rose-500/30"
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                        Rebase to Snapshot #{latestSnapId}
                      </button>
                    )}
                  </div>
                  <label className="mt-2.5 flex cursor-pointer items-center gap-2 font-mono text-[11px] text-rose-200">
                    <input
                      type="checkbox"
                      checked={acknowledgeDrift}
                      onChange={(e) => setAcknowledgeDrift(e.target.checked)}
                      className="h-3.5 w-3.5 rounded accent-rose-500"
                    />
                    <span>I acknowledge snapshot drift and still want to export against snapshot #{stagedSourceSnapshotId}.</span>
                  </label>
                </div>
              )}

              {/* Staged operations queue */}
              {stagedOperations.length === 0 ? (
                lastExport ? (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#0b1019] px-3.5 py-2.5 font-mono text-xs text-slate-400">
                    <span>
                      Staged queue cleared after export. Your verified save is ready below.
                    </span>
                    <button
                      type="button"
                      onClick={() => setTab('exports')}
                      className="text-cyan-300 hover:text-cyan-200"
                    >
                      View all exports ({exportsList.length})
                    </button>
                  </div>
                ) : (
                  <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-8 text-center">
                    <p className="text-sm text-slate-200">No save edits are staged yet.</p>
                    <p className="mt-1 text-xs text-slate-400">
                      Edit train timetables, clone routes, flip freight platforms, or rename trains and stations in the Trains view.
                    </p>
                    <button
                      type="button"
                      onClick={() => {
                        setOpen(false);
                        setActiveView('trains');
                      }}
                      className="mt-4 inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/15 px-3.5 py-1.5 font-mono text-xs font-medium text-amber-200 transition hover:bg-amber-500/25"
                    >
                      <TrainFront className="h-3.5 w-3.5" />
                      Go to Trains
                    </button>
                  </div>
                )
              ) : (
                <>
                  <div className="rounded border border-[#1e2a3d] bg-[#0b1019]">
                    <div className="flex items-center justify-between border-b border-[#1e2a3d] px-3.5 py-2">
                      <span className="font-mono text-xs font-semibold uppercase text-slate-300">
                        Staged Edits ({stagedOperations.length})
                      </span>
                      <button
                        type="button"
                        onClick={clearStagedOperations}
                        className="rounded border border-rose-500/40 px-2 py-0.5 font-mono text-[11px] text-rose-300 hover:bg-rose-500/15"
                      >
                        Clear All
                      </button>
                    </div>
                    <div className="divide-y divide-[#1a2538]">
                      {stagedOperations.map((op, index) => {
                        const meta = describeStagedOp(op);
                        return (
                          <div
                            key={`${op.op}-${index}`}
                            className="flex items-center justify-between gap-3 px-3.5 py-2"
                          >
                            <div className="min-w-0 flex-1">
                              <div className="flex items-center gap-2">
                                <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase text-amber-300">
                                  {meta.badge}
                                </span>
                                <span className="truncate text-xs font-medium text-slate-100">
                                  {meta.title}
                                </span>
                              </div>
                              <div className="mt-0.5 truncate font-mono text-[11px] text-slate-400">
                                {meta.detail}
                              </div>
                            </div>
                            <button
                              type="button"
                              onClick={() => removeStagedOperation(index)}
                              className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
                              title="Remove staged operation"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  {/* Preview status, blocking errors, warnings & docked override */}
                  {previewLoading && (
                    <div className="flex items-center gap-2 rounded border border-[#1e2a3d] bg-[#0b1019] px-3.5 py-2.5 font-mono text-xs text-slate-300">
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-amber-400" />
                      Checking safety rules and computing before/after changes...
                    </div>
                  )}

                  {previewError && (
                    <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 font-mono text-xs text-rose-300">
                      Preview failed: {previewError}
                    </div>
                  )}

                  {preview && (
                    <>
                      {(preview.blocking_errors?.length ?? 0) > 0 && (
                        <div className="rounded border border-rose-500/50 bg-rose-500/10 p-3.5">
                          <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase text-rose-200">
                            <XCircle className="h-4 w-4 text-rose-400" />
                            <span>Blocking Safety Checks ({preview.blocking_errors?.length})</span>
                          </div>
                          <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-rose-200/90">
                            {preview.blocking_errors?.map((err, i) => (
                              <li key={`blk-${i}`}>{err}</li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {(preview.warnings?.length ?? 0) > 0 && (
                        <div className="rounded border border-amber-500/40 bg-amber-500/10 p-3.5">
                          <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase text-amber-200">
                            <AlertTriangle className="h-4 w-4 text-amber-400" />
                            <span>Warnings ({preview.warnings?.length})</span>
                          </div>
                          <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-amber-200/90">
                            {preview.warnings?.map((w, i) => (
                              <li key={`warn-${i}`}>{w}</li>
                            ))}
                          </ul>
                        </div>
                      )}

                      <PatchGuardrailCallouts preview={preview} />

                      {(hasDockedIssues || allowDockedOverride) && (
                        <div className="rounded border border-rose-500/45 bg-rose-950/30 p-3">
                          <label className="flex cursor-pointer items-start gap-2.5 text-xs text-rose-200">
                            <input
                              type="checkbox"
                              checked={allowDockedOverride}
                              onChange={(e) => setAllowDockedOverride(e.target.checked)}
                              className="mt-0.5 h-4 w-4 rounded accent-rose-500"
                            />
                            <span>
                              <strong className="font-mono uppercase text-rose-300">
                                Danger Override (Docked Entities):
                              </strong>{' '}
                              Allow patching trains or platforms that are currently docked at save time. Only enable this if you intend to inspect the docked state carefully offline before server upload.
                            </span>
                          </label>
                        </div>
                      )}

                      {/* Structured Before / After Diffs */}
                      <div className="rounded border border-[#1e2a3d] bg-[#0b1019]">
                        <div className="flex items-center justify-between border-b border-[#1e2a3d] px-3.5 py-2">
                          <span className="font-mono text-xs font-semibold uppercase text-slate-300">
                            Before / After Changes ({preview.diffs?.length ?? 0})
                          </span>
                          <span
                            className={`font-mono text-[11px] ${
                              preview.can_export ? 'text-emerald-300' : 'text-rose-300'
                            }`}
                          >
                            {preview.can_export ? 'Preview Validated' : 'Export Blocked'}
                          </span>
                        </div>
                        {(preview.diffs?.length ?? 0) === 0 ? (
                          <div className="p-4 text-center font-mono text-xs text-slate-500">
                            No property diffs returned by preview.
                          </div>
                        ) : (
                          <div className="divide-y divide-[#1a2538]">
                            {preview.diffs?.map((diff, idx) => (
                              <div key={`diff-${idx}`} className="space-y-1.5 px-3.5 py-2.5 text-xs">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="flex items-center gap-2">
                                    <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-cyan-300">
                                      {diff.target_type}
                                    </span>
                                    <span className="font-medium text-slate-100">
                                      {diff.target_name}
                                    </span>
                                    <code className="font-mono text-[11px] text-slate-400">
                                      {diff.field}
                                    </code>
                                  </div>
                                  {diff.warning && (
                                    <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                                      {diff.warning}
                                    </span>
                                  )}
                                </div>
                                <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                                  <div className="rounded border border-rose-500/25 bg-rose-500/5 px-2.5 py-1.5 font-mono text-[11px] text-rose-200">
                                    <span className="mr-1.5 text-[10px] uppercase text-rose-400">Before:</span>
                                    <span className="break-all">{formatDiffValue(diff.before)}</span>
                                  </div>
                                  <div className="rounded border border-emerald-500/25 bg-emerald-500/5 px-2.5 py-1.5 font-mono text-[11px] text-emerald-200">
                                    <span className="mr-1.5 text-[10px] uppercase text-emerald-400">After:</span>
                                    <span className="break-all">{formatDiffValue(diff.after)}</span>
                                  </div>
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    </>
                  )}

                  {/* Export & direct server upload trigger */}
                  <div className="rounded border border-[#2c3e59] bg-[#0c1320] p-4">
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                      <label className="block font-mono text-[11px] uppercase text-slate-400">
                        New Save File Name (saved locally and checked for name conflicts on your server)
                      </label>
                      {serverState && (
                        <span
                          className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                            serverState.configured && serverState.reachable
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                              : 'border-slate-600/50 bg-slate-800/60 text-slate-400'
                          }`}
                        >
                          {serverState.configured
                            ? serverState.reachable
                              ? `Server Online (${serverState.server_name ?? 'Server'})`
                              : 'Server Unreachable'
                            : 'Server Not Connected'}
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-end gap-3">
                      <div className="min-w-[240px] flex-1">
                        <input
                          type="text"
                          value={outputSaveName}
                          onChange={(e) => setOutputSaveName(e.target.value)}
                          placeholder="Grassy_Boi_patched_20261231"
                          className="w-full rounded border border-[#1e2a3d] bg-[#080c12] px-3 py-2 font-mono text-xs text-slate-100 focus:border-amber-500/50 focus:outline-none"
                        />
                      </div>

                      <button
                        type="button"
                        onClick={handleExportLocal}
                        disabled={!canRunExport}
                        className="inline-flex items-center gap-2 rounded border border-emerald-500/50 bg-emerald-500/15 px-3.5 py-2 font-mono text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        {exporting && exportAction === 'local' ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Download className="h-4 w-4" />
                        )}
                        {exporting && exportAction === 'local'
                          ? 'Writing & Verifying...'
                          : 'Export Save Locally'}
                      </button>

                      <button
                        type="button"
                        onClick={handleExportAndUpload}
                        disabled={!canRunExport || !serverConfigured}
                        title={
                          !serverConfigured
                            ? 'Connect your Dedicated Server in Settings to enable direct uploads'
                            : 'Verify your changes and upload a new save file to your Dedicated Server (will not auto-load)'
                        }
                        className="inline-flex items-center gap-2 rounded border border-cyan-400/70 bg-cyan-500/25 px-4 py-2 font-mono text-xs font-semibold text-cyan-100 shadow-sm transition hover:bg-cyan-500/35 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        {exportAction === 'upload' && (exporting || uploading) ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <CloudUpload className="h-4 w-4" />
                        )}
                        {exportAction === 'upload' && uploading
                          ? 'Uploading to Server...'
                          : exportAction === 'upload' && exporting
                            ? 'Verifying & Uploading...'
                            : 'Export & Upload to Server'}
                      </button>
                    </div>

                    {exportError && (
                      <div className="mt-3 rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 font-mono text-xs text-rose-300">
                        Export failed: {exportError}
                      </div>
                    )}
                  </div>
                </>
              )}

              {/* Verification Result immediately after export */}
              {lastExport && (
                <div className="rounded border border-emerald-500/40 bg-emerald-950/20 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {lastExport.verified ? (
                        <ShieldCheck className="h-5 w-5 text-emerald-400" />
                      ) : (
                        <ShieldAlert className="h-5 w-5 text-rose-400" />
                      )}
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="font-mono text-xs font-semibold uppercase text-emerald-200">
                            Save Verification {lastExport.verified ? 'Passed' : 'Failed'} (Export #{lastExport.export_id})
                          </h3>
                          {lastExportUploadedAs && (
                            <span className="rounded border border-emerald-400/50 bg-emerald-500/20 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-200">
                              Uploaded as &quot;{lastExportUploadedAs}&quot;
                            </span>
                          )}
                        </div>
                        <p className="text-[11px] text-slate-300">
                          Automated checks confirmed file integrity, untouched world objects, and valid train data.
                        </p>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {lastExport.verified && (
                        <button
                          type="button"
                          onClick={() =>
                            handleUploadExport(
                              lastExport.export_id,
                              lastExport.output_save_name,
                            )
                          }
                          disabled={uploading || !serverConfigured}
                          title={
                            !serverConfigured
                              ? 'Connect your Dedicated Server in Settings to enable direct uploads'
                              : 'Upload this verified save to your Dedicated Server (will not auto-load)'
                          }
                          className="inline-flex items-center gap-1.5 rounded border border-cyan-400/60 bg-cyan-500/20 px-3 py-1.5 font-mono text-xs font-semibold text-cyan-100 transition hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          {uploading && selectedExportId === lastExport.export_id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <CloudUpload className="h-3.5 w-3.5" />
                          )}
                          {uploading && selectedExportId === lastExport.export_id
                            ? 'Uploading...'
                            : 'Upload to Server'}
                        </button>
                      )}
                      <a
                        href={api.getPatchExportDownloadUrl(lastExport.export_id)}
                        download
                        className="inline-flex items-center gap-1.5 rounded border border-emerald-500/45 bg-emerald-500/15 px-3 py-1.5 font-mono text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/25"
                      >
                        <Download className="h-3.5 w-3.5" />
                        Download .sav
                      </a>
                      <button
                        type="button"
                        onClick={() => setTab('exports')}
                        className="rounded border border-[#243349] bg-[#0e141f] px-3 py-1.5 font-mono text-xs text-slate-300 hover:border-cyan-500/40 hover:text-cyan-200"
                      >
                        Exports &amp; Upload
                      </button>
                    </div>
                  </div>

                  {uploadError && selectedExportId === lastExport.export_id && (
                    <div className="mt-3 rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 font-mono text-xs text-rose-300">
                      Upload error: {uploadError}
                    </div>
                  )}

                  {uploadResult && selectedExportId === lastExport.export_id && (
                    <div
                      className={`mt-3 rounded border px-3 py-2.5 text-xs ${
                        uploadResult.status === 'uploaded'
                          ? 'border-emerald-500/45 bg-emerald-500/10 text-emerald-200'
                          : uploadResult.status === 'blocked'
                            ? 'border-amber-500/45 bg-amber-500/10 text-amber-200'
                            : 'border-rose-500/45 bg-rose-500/10 text-rose-200'
                      }`}
                    >
                      <div className="font-mono font-semibold">
                        Server Upload Status: {uploadResult.status}
                        {uploadResult.uploaded_as ? ` as "${uploadResult.uploaded_as}"` : ''}
                      </div>
                      {uploadResult.message && <div className="mt-1">{uploadResult.message}</div>}
                      {uploadResult.status === 'uploaded' && (
                        <div className="mt-1 text-[11px] opacity-85">
                          Uploaded as a new save file (not auto-loaded). Load it from the in-game Server Manager when ready.
                        </div>
                      )}
                    </div>
                  )}

                  <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
                    {(lastExport.verification_checks ?? []).map((chk) => (
                      <div
                        key={chk.name}
                        className={`flex items-start gap-2 rounded border p-2.5 text-xs ${
                          chk.passed
                            ? 'border-emerald-500/30 bg-emerald-500/5 text-emerald-100'
                            : 'border-rose-500/40 bg-rose-500/10 text-rose-200'
                        }`}
                      >
                        {chk.passed ? (
                          <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                        ) : (
                          <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />
                        )}
                        <div className="min-w-0">
                          <div className="font-mono text-[11px] font-semibold">{chk.name}</div>
                          <div className="text-[11px] text-slate-300">{chk.detail}</div>
                        </div>
                      </div>
                    ))}
                  </div>

                  <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
                    <div className="flex items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#080c12] px-3 py-2">
                      <div className="min-w-0">
                        <div className="font-mono text-[10px] uppercase text-slate-400">Local Output Path</div>
                        <div className="truncate font-mono text-xs text-emerald-300" title={lastExport.output_path}>
                          {lastExport.output_path}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => copyToClipboard(lastExport.output_path)}
                        className="shrink-0 rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
                        title="Copy output path"
                      >
                        {copiedPath === lastExport.output_path ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                        ) : (
                          <Copy className="h-3.5 w-3.5" />
                        )}
                      </button>
                    </div>

                    <div className="flex items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#080c12] px-3 py-2">
                      <div className="min-w-0">
                        <div className="font-mono text-[10px] uppercase text-slate-400">Unmodified Backup Path</div>
                        <div className="truncate font-mono text-xs text-slate-200" title={lastExport.backup_path}>
                          {lastExport.backup_path}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => copyToClipboard(lastExport.backup_path)}
                        className="shrink-0 rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
                        title="Copy backup path"
                      >
                        {copiedPath === lastExport.backup_path ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                        ) : (
                          <Copy className="h-3.5 w-3.5" />
                        )}
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </>
          )}

          {tab === 'proposals' && (
            <div className="space-y-4">
              {/* Filter bar */}
              <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#0b1019] px-3.5 py-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-[11px] font-semibold uppercase text-slate-400">
                    Filter:
                  </span>
                  <div
                    role="group"
                    aria-label="Filter agent proposals by status"
                    className="inline-flex rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]"
                  >
                    {(
                      [
                        { id: 'pending', label: 'Pending' },
                        { id: 'staged', label: 'Staged' },
                        { id: 'dismissed', label: 'Dismissed' },
                        { id: 'all', label: 'All' },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setProposalFilter(opt.id)}
                        className={`rounded px-2.5 py-1 transition ${
                          proposalFilter === opt.id
                            ? 'bg-sky-500/20 font-semibold text-sky-200'
                            : 'text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        {opt.label}
                        {opt.id === 'pending' && pendingProposalCount > 0 && (
                          <span className="cad-num ml-1 text-[10px] text-sky-300">
                            ({pendingProposalCount})
                          </span>
                        )}
                      </button>
                    ))}
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => loadProposals(proposalFilter)}
                  disabled={proposalsLoading}
                  className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#0e141f] px-2.5 py-1 font-mono text-[11px] text-slate-300 hover:border-slate-500 hover:text-slate-100 disabled:opacity-50"
                >
                  <RefreshCw className={`h-3 w-3 ${proposalsLoading ? 'animate-spin text-sky-400' : ''}`} />
                  Refresh
                </button>
              </div>

              {proposalActionError && (
                <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 font-mono text-xs text-rose-300">
                  {proposalActionError}
                </div>
              )}

              {proposalsError && (
                <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 font-mono text-xs text-rose-300">
                  Failed to load proposals: {proposalsError}
                </div>
              )}

              {proposalsLoading && proposals.length === 0 ? (
                <div className="flex items-center gap-2 py-8 font-mono text-xs text-slate-400">
                  <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
                  Loading agent patch proposals...
                </div>
              ) : proposals.length === 0 ? (
                <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-8 text-center">
                  <p className="text-sm text-slate-300">
                    No {proposalFilter === 'all' ? '' : `${proposalFilter} `}agent patch proposals found.
                  </p>
                  <p className="mt-1 text-xs text-slate-500">
                    Connected AI assistants can propose timetable edits, platform flips, or renames for your review here before anything touches a save file.
                  </p>
                </div>
              ) : (
                <div className="space-y-3.5">
                  {proposals.map((proposal) => {
                    const isActing = actingProposalId === proposal.id;
                    const hasTimetableOp = proposal.operations.some(
                      (op) => op.op === 'set_timetable',
                    );
                    const propPreview = proposal.preview ?? null;
                    const propBlockingErrors = propPreview?.blocking_errors ?? [];
                    const propWarnings = propPreview?.warnings ?? [];
                    const propDockedMessages = [
                      ...propBlockingErrors.filter((m) => m.toLowerCase().includes('dock')),
                      ...propWarnings.filter((m) => m.toLowerCase().includes('dock')),
                    ];
                    const propOtherBlocking = propBlockingErrors.filter(
                      (m) => !m.toLowerCase().includes('dock'),
                    );
                    const propOtherWarnings = propWarnings.filter(
                      (m) => !m.toLowerCase().includes('dock'),
                    );
                    const propDiffs = propPreview?.diffs ?? [];

                    const statusClasses =
                      proposal.status === 'pending'
                        ? 'border-sky-500/45 bg-sky-500/15 text-sky-200'
                        : proposal.status === 'staged'
                          ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                          : 'border-slate-600/50 bg-slate-800/60 text-slate-400';

                    return (
                      <div
                        key={proposal.id}
                        className="rounded border border-[#1e2a3d] bg-[#0b1019] p-4 space-y-3"
                      >
                        {/* Proposal Header */}
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="cad-num rounded border border-[#243349] bg-[#0e141f] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-300">
                                #{proposal.id}
                              </span>
                              <h3 className="text-sm font-semibold text-slate-100">
                                {proposal.title}
                              </h3>
                              <span
                                className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${statusClasses}`}
                              >
                                {proposal.status}
                              </span>
                            </div>

                            <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-400">
                              <span className="inline-flex items-center gap-1 rounded border border-violet-500/35 bg-violet-500/10 px-1.5 py-0.5 text-[10px] text-violet-200">
                                <Bot className="h-3 w-3" />
                                {proposal.created_by}
                              </span>
                              <span title={proposal.created_at}>
                                {formatRelativeAge(proposal.created_at)}
                              </span>
                              <span className="text-slate-600">·</span>
                              <span className="cad-num text-slate-400">
                                Snapshot #{proposal.source_snapshot_id}
                              </span>
                              <span className="text-slate-600">·</span>
                              <span className="cad-num text-slate-400">
                                {proposal.operations.length} op{proposal.operations.length === 1 ? '' : 's'}
                              </span>
                            </div>
                          </div>

                          {/* Action buttons for pending proposals */}
                          {proposal.status === 'pending' && (
                            <div className="flex flex-wrap items-center gap-2">
                              <button
                                type="button"
                                disabled={isActing}
                                onClick={() => handleApproveAndStage(proposal)}
                                className="inline-flex items-center gap-1.5 rounded border border-emerald-500/55 bg-emerald-500/20 px-3 py-1.5 font-mono text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/30 disabled:cursor-not-allowed disabled:opacity-40"
                              >
                                {isActing ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  <Check className="h-3.5 w-3.5" />
                                )}
                                Approve & Stage
                              </button>

                              {hasTimetableOp && (
                                <button
                                  type="button"
                                  disabled={isActing}
                                  onClick={() => handleOpenProposalInTimetableEditor(proposal)}
                                  className="inline-flex items-center gap-1.5 rounded border border-sky-500/50 bg-sky-500/15 px-3 py-1.5 font-mono text-xs font-medium text-sky-200 transition hover:bg-sky-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                                >
                                  <Edit3 className="h-3.5 w-3.5" />
                                  Open in Timetable Editor
                                </button>
                              )}

                              <button
                                type="button"
                                disabled={isActing}
                                onClick={() => handleDismissProposal(proposal)}
                                className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 font-mono text-xs text-rose-300 transition hover:bg-rose-500/20 disabled:cursor-not-allowed disabled:opacity-40"
                              >
                                <XCircle className="h-3.5 w-3.5" />
                                Dismiss
                              </button>
                            </div>
                          )}
                        </div>

                        {/* Rationale box */}
                        <div className="rounded border border-[#1a2538] bg-[#080c12] px-3 py-2">
                          <div className="font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                            Rationale
                          </div>
                          <p className="mt-1 whitespace-pre-wrap text-xs leading-relaxed text-slate-200">
                            {proposal.rationale || 'No rationale provided.'}
                          </p>
                          {proposal.resolution_note && (
                            <p className="mt-1.5 border-t border-[#1a2538] pt-1.5 font-mono text-[11px] text-slate-400">
                              Resolution note: {proposal.resolution_note}
                            </p>
                          )}
                        </div>

                        {/* Snapshot drift warning */}
                        {propPreview?.snapshot_drifted && (
                          <div className="flex items-start gap-2 rounded border border-amber-500/45 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
                            <span>
                              <strong className="font-mono uppercase text-amber-300">
                                Snapshot Drift:
                              </strong>{' '}
                              Proposed against snapshot #{proposal.source_snapshot_id}, while newer snapshot #{propPreview.latest_snapshot_id} is active. Approving will stage against your active snapshot (you can review diffs before exporting).
                            </span>
                          </div>
                        )}

                        {/* Docked entity warnings */}
                        {propDockedMessages.length > 0 && (
                          <div className="rounded border border-rose-500/45 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                            <div className="flex items-center gap-1.5 font-mono text-[11px] font-semibold uppercase text-rose-300">
                              <AlertTriangle className="h-3.5 w-3.5 text-rose-400" />
                              <span>Docked Entity Warning</span>
                            </div>
                            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-rose-200/90">
                              {propDockedMessages.map((msg, i) => (
                                <li key={`dock-${proposal.id}-${i}`}>{msg}</li>
                              ))}
                            </ul>
                          </div>
                        )}

                        {/* Other preview blocking errors / warnings */}
                        {propOtherBlocking.length > 0 && (
                          <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                            <div className="font-mono text-[11px] font-semibold uppercase text-rose-300">
                              Blocking Checks ({propOtherBlocking.length})
                            </div>
                            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs">
                              {propOtherBlocking.map((err, i) => (
                                <li key={`pblk-${proposal.id}-${i}`}>{err}</li>
                              ))}
                            </ul>
                          </div>
                        )}

                        {propOtherWarnings.length > 0 && (
                          <div className="rounded border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                            <div className="font-mono text-[11px] font-semibold uppercase text-amber-300">
                              Warnings ({propOtherWarnings.length})
                            </div>
                            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs">
                              {propOtherWarnings.map((w, i) => (
                                <li key={`pwarn-${proposal.id}-${i}`}>{w}</li>
                              ))}
                            </ul>
                          </div>
                        )}

                        <PatchGuardrailCallouts preview={propPreview} compact />

                        {/* Proposed Operations Summary */}
                        <div className="flex flex-wrap gap-1.5">
                          {proposal.operations.map((op, opIdx) => {
                            const meta = describeStagedOp(op);
                            return (
                              <div
                                key={`pop-${proposal.id}-${opIdx}`}
                                className="inline-flex items-center gap-1.5 rounded border border-[#1e2a3d] bg-[#0e141f] px-2 py-1 font-mono text-[11px] text-slate-200"
                              >
                                <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[9px] font-semibold uppercase text-amber-300">
                                  {meta.badge}
                                </span>
                                <span>{meta.title}</span>
                                <span className="text-slate-500">({meta.detail})</span>
                              </div>
                            );
                          })}
                        </div>

                        {/* Structured Before / After Diffs from Proposal Preview */}
                        {propDiffs.length > 0 && (
                          <div className="rounded border border-[#1e2a3d] bg-[#080c12]">
                            <div className="flex items-center justify-between border-b border-[#1e2a3d] px-3 py-1.5">
                              <span className="font-mono text-[10px] font-semibold uppercase text-slate-300">
                                Proposed Before / After Diff ({propDiffs.length})
                              </span>
                              {propPreview && (
                                <span
                                  className={`font-mono text-[10px] ${
                                    propPreview.can_export ? 'text-emerald-300' : 'text-amber-300'
                                  }`}
                                >
                                  {propPreview.can_export ? 'Preview Clean' : 'Needs Review'}
                                </span>
                              )}
                            </div>
                            <div className="divide-y divide-[#1a2538]">
                              {propDiffs.map((diff, dIdx) => (
                                <div
                                  key={`pdiff-${proposal.id}-${dIdx}`}
                                  className="space-y-1.5 px-3 py-2 text-xs"
                                >
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div className="flex items-center gap-2">
                                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-cyan-300">
                                        {diff.target_type}
                                      </span>
                                      <span className="font-medium text-slate-100">
                                        {diff.target_name}
                                      </span>
                                      <code className="font-mono text-[11px] text-slate-400">
                                        {diff.field}
                                      </code>
                                    </div>
                                    {diff.warning && (
                                      <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                                        {diff.warning}
                                      </span>
                                    )}
                                  </div>
                                  <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                                    <div className="rounded border border-rose-500/25 bg-rose-500/5 px-2.5 py-1.5 font-mono text-[11px] text-rose-200">
                                      <span className="mr-1.5 text-[10px] uppercase text-rose-400">
                                        Before:
                                      </span>
                                      <span className="break-all">{formatDiffValue(diff.before)}</span>
                                    </div>
                                    <div className="rounded border border-emerald-500/25 bg-emerald-500/5 px-2.5 py-1.5 font-mono text-[11px] text-emerald-200">
                                      <span className="mr-1.5 text-[10px] uppercase text-emerald-400">
                                        After:
                                      </span>
                                      <span className="break-all">{formatDiffValue(diff.after)}</span>
                                    </div>
                                  </div>
                                </div>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {tab === 'exports' && (
            <div className="space-y-4">
              {exportsLoading && exportsList.length === 0 ? (
                <div className="flex items-center gap-2 py-8 font-mono text-xs text-slate-400">
                  <Loader2 className="h-4 w-4 animate-spin" /> Loading export audit records...
                </div>
              ) : !activeExportRecord ? (
                <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-8 text-center">
                  <p className="text-sm text-slate-200">No exported saves yet.</p>
                  <p className="mt-1 text-xs text-slate-400">
                    Export your changes from the Staged Edits tab first.
                  </p>
                  <button
                    type="button"
                    onClick={() => setTab('staged')}
                    className="mt-4 inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/15 px-3.5 py-1.5 font-mono text-xs font-medium text-amber-200 transition hover:bg-amber-500/25"
                  >
                    View Staged Edits
                  </button>
                </div>
              ) : (
                <>
                  {/* Export selector */}
                  {exportsList.length > 0 && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#0b1019] px-3.5 py-2.5">
                      <label className="font-mono text-xs uppercase text-slate-400">
                        Active Export Record:
                      </label>
                      <select
                        value={activeExportRecord.id}
                        onChange={(e) => {
                          setSelectedExportId(Number(e.target.value));
                          setUploadResult(null);
                          setUploadError(null);
                        }}
                        className="min-w-[280px] flex-1 rounded border border-[#1e2a3d] bg-[#0e141f] px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-500/50 focus:outline-none"
                      >
                        {exportsList.map((exp) => (
                          <option key={exp.id} value={exp.id}>
                            #{exp.id} {exp.output_save_name} ({exp.verified ? 'Verified' : 'Failed'}
                            {exp.uploaded_as ? `, Uploaded as ${exp.uploaded_as}` : ''})
                          </option>
                        ))}
                      </select>
                    </div>
                  )}

                  {/* Selected export details */}
                  <div className="rounded border border-[#1e2a3d] bg-[#0b1019] p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <FileCheck2 className="h-4 w-4 text-emerald-400" />
                        <span className="font-mono text-xs font-semibold text-slate-100">
                          {activeExportRecord.output_save_name}
                        </span>
                        <span className="font-mono text-[11px] text-slate-500">
                          ({formatRelativeAge(activeExportRecord.created_at)})
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span
                          className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                            activeExportRecord.verified
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                              : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                          }`}
                        >
                          {activeExportRecord.verified ? 'Verified' : 'Unverified'}
                        </span>
                        {activeExportRecord.uploaded_as && (
                          <span className="rounded border border-emerald-400/50 bg-emerald-500/20 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-200">
                            Uploaded as &quot;{activeExportRecord.uploaded_as}&quot;
                          </span>
                        )}
                        <a
                          href={api.getPatchExportDownloadUrl(activeExportRecord.id)}
                          download
                          className="inline-flex items-center gap-1.5 rounded border border-emerald-500/45 bg-emerald-500/15 px-2.5 py-1 font-mono text-[11px] font-semibold text-emerald-200 transition hover:bg-emerald-500/25"
                        >
                          <Download className="h-3.5 w-3.5" />
                          Download .sav
                        </a>
                      </div>
                    </div>

                    <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2 font-mono text-[11px]">
                      <div className="flex items-center justify-between gap-2 rounded border border-[#1a2538] bg-[#080c12] px-2.5 py-2">
                        <div className="min-w-0">
                          <div className="text-[10px] uppercase text-slate-500">Patched Local .sav</div>
                          <div className="mt-0.5 break-all text-emerald-300">{activeExportRecord.output_path}</div>
                        </div>
                        <button
                          type="button"
                          onClick={() => copyToClipboard(activeExportRecord.output_path)}
                          className="shrink-0 rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
                          title="Copy output path"
                        >
                          {copiedPath === activeExportRecord.output_path ? (
                            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                          ) : (
                            <Copy className="h-3.5 w-3.5" />
                          )}
                        </button>
                      </div>
                      <div className="flex items-center justify-between gap-2 rounded border border-[#1a2538] bg-[#080c12] px-2.5 py-2">
                        <div className="min-w-0">
                          <div className="text-[10px] uppercase text-slate-500">Original Backup .sav</div>
                          <div className="mt-0.5 break-all text-slate-300">{activeExportRecord.backup_path}</div>
                        </div>
                        <button
                          type="button"
                          onClick={() => copyToClipboard(activeExportRecord.backup_path)}
                          className="shrink-0 rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
                          title="Copy backup path"
                        >
                          {copiedPath === activeExportRecord.backup_path ? (
                            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                          ) : (
                            <Copy className="h-3.5 w-3.5" />
                          )}
                        </button>
                      </div>
                    </div>
                  </div>

                  {/* Direct Upload to Dedicated Server */}
                  <div
                    className={`rounded border p-4 ${
                      activeExportRecord.verified
                        ? 'border-cyan-500/40 bg-cyan-950/15'
                        : 'border-[#1e2a3d] bg-[#0a0f18] opacity-75'
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase text-cyan-300">
                        <CloudUpload className="h-4 w-4" />
                        <span>Upload to Dedicated Server</span>
                      </div>
                      {serverState && (
                        <span
                          className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                            serverState.configured && serverState.reachable
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                              : 'border-slate-600/50 bg-slate-800/60 text-slate-400'
                          }`}
                        >
                          {serverState.configured
                            ? serverState.reachable
                              ? `Server Online (${serverState.server_name ?? 'Server'})`
                              : 'Server Unreachable'
                            : 'Server Not Connected'}
                        </span>
                      )}
                    </div>

                    {!activeExportRecord.verified ? (
                      <p className="mt-2 font-mono text-xs text-rose-300">
                        This export did not pass automated verification and cannot be uploaded to the Dedicated Server.
                      </p>
                    ) : (
                      <div className="mt-3 space-y-3">
                        <p className="text-xs text-slate-300">
                          Uploads this verified save under a brand-new save name. Existing server saves are never overwritten and the server will not auto-load it; load the save manually from the in-game Server Manager when ready.
                        </p>
                        <div className="flex flex-wrap items-end gap-3">
                          <div className="min-w-[220px] flex-1">
                            <label className="mb-1 block font-mono text-[10px] uppercase text-slate-400">
                              Brand-New Target Save Name on Server
                            </label>
                            <input
                              type="text"
                              value={uploadTargetName}
                              onChange={(e) => setUploadTargetName(e.target.value)}
                              className="w-full rounded border border-[#1e2a3d] bg-[#080c12] px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-500/50 focus:outline-none"
                            />
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              handleUploadExport(activeExportRecord.id, uploadTargetName)
                            }
                            disabled={
                              !uploadTargetName.trim() ||
                              uploading ||
                              !activeExportRecord.verified ||
                              !serverConfigured
                            }
                            title={
                              !serverConfigured
                                ? 'Connect your Dedicated Server in Settings to enable direct uploads'
                                : 'Upload to your Dedicated Server as a new save file (will not auto-load)'
                            }
                            className="inline-flex items-center gap-1.5 rounded border border-cyan-500/60 bg-cyan-500/20 px-4 py-1.5 font-mono text-xs font-semibold text-cyan-200 hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            {uploading ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <CloudUpload className="h-3.5 w-3.5" />
                            )}
                            {uploading ? 'Uploading...' : 'Upload to Server'}
                          </button>
                        </div>

                        {uploadError && (
                          <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 font-mono text-xs text-rose-300">
                            {uploadError}
                          </div>
                        )}

                        {uploadResult && (
                          <div
                            className={`rounded border px-3 py-2.5 text-xs ${
                              uploadResult.status === 'uploaded'
                                ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                                : uploadResult.status === 'blocked'
                                  ? 'border-amber-500/40 bg-amber-500/10 text-amber-200'
                                  : 'border-rose-500/40 bg-rose-500/10 text-rose-200'
                            }`}
                          >
                            <div className="font-mono font-semibold">
                              Upload Status: {uploadResult.status}
                              {uploadResult.uploaded_as ? ` as "${uploadResult.uploaded_as}"` : ''}
                            </div>
                            {uploadResult.message && <div className="mt-1">{uploadResult.message}</div>}
                            {uploadResult.status === 'uploaded' && (
                              <div className="mt-1 text-[11px] opacity-85">
                                Uploaded as a new save file (not auto-loaded). Load it from the in-game Server Manager when ready.
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export default PatchReviewModal;
