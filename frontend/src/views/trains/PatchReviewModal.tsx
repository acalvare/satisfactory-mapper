import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  CloudUpload,
  Copy,
  Download,
  FileCheck2,
  History,
  Info,
  Loader2,
  Lock,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import {
  api,
  type ExportAuditRecord,
  type PatchExportResponse,
  type PatchPreviewResponse,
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

export function PatchReviewModal() {
  const open = useAppStore((s) => s.patchReviewOpen);
  const setOpen = useAppStore((s) => s.setPatchReviewOpen);
  const stagedOperations = useAppStore((s) => s.stagedOperations);
  const stagedSourceSnapshotId = useAppStore((s) => s.stagedSourceSnapshotId);
  const activeSnapshotId = useAppStore((s) => s.activeSnapshotId);
  const removeStagedOperation = useAppStore((s) => s.removeStagedOperation);
  const clearStagedOperations = useAppStore((s) => s.clearStagedOperations);
  const rebaseStagedSnapshot = useAppStore((s) => s.rebaseStagedSnapshot);
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);

  const [tab, setTab] = useState<'staged' | 'exports'>('staged');
  const [allowDockedOverride, setAllowDockedOverride] = useState(false);
  const [acknowledgeDrift, setAcknowledgeDrift] = useState(false);
  const [outputSaveName, setOutputSaveName] = useState(() => buildDefaultExportName('patched'));

  const [preview, setPreview] = useState<PatchPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [lastExport, setLastExport] = useState<PatchExportResponse | null>(null);

  // Audit exports list & local-client test gate / server upload
  const [exportsList, setExportsList] = useState<ExportAuditRecord[]>([]);
  const [exportsLoading, setExportsLoading] = useState(false);
  const [selectedExportId, setSelectedExportId] = useState<number | null>(null);
  const [localTestChecked, setLocalTestChecked] = useState(false);
  const [localTestNotes, setLocalTestNotes] = useState('');
  const [markingTested, setMarkingTested] = useState(false);
  const [markTestedError, setMarkTestedError] = useState<string | null>(null);

  // Optional Dedicated Server upload state
  const [serverState, setServerState] = useState<ServerStateResponse | null>(null);
  const [uploadTargetName, setUploadTargetName] = useState('');
  const [confirmServerWrite, setConfirmServerWrite] = useState(false);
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

  useEffect(() => {
    if (!open) return;
    if (stagedOperations.length === 0 && !lastExport) {
      setTab('exports');
    } else {
      setTab('staged');
    }
    const ctrl = new AbortController();
    loadExportsAndServer(ctrl.signal);
    return () => ctrl.abort();
  }, [open, loadExportsAndServer]);

  // Fetch patch preview whenever staged ops, snapshot, or docked override changes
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
  }, [open, stagedOperations, effectiveSnapshotId, allowDockedOverride]);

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
      setUploadTargetName((prev) => prev || activeExportRecord.output_save_name);
      setLocalTestChecked(activeExportRecord.local_client_tested);
    }
  }, [activeExportRecord?.id, activeExportRecord?.local_client_tested]);

  if (!open) return null;

  const isDrifted = Boolean(
    preview?.snapshot_drifted ||
      (activeSnapshotId !== null &&
        stagedSourceSnapshotId !== null &&
        activeSnapshotId !== stagedSourceSnapshotId),
  );
  const latestSnapId = preview?.latest_snapshot_id ?? activeSnapshotId;

  const hasDockedIssues = Boolean(
    (preview?.blocking_errors ?? []).some((e) => e.toLowerCase().includes('dock')) ||
      (preview?.warnings ?? []).some((w) => w.toLowerCase().includes('dock')),
  );

  const canRunExport = Boolean(
    stagedOperations.length > 0 &&
      effectiveSnapshotId !== null &&
      outputSaveName.trim().length > 0 &&
      !exporting &&
      (!preview || preview.can_export) &&
      (!isDrifted || acknowledgeDrift),
  );

  const handleRebase = () => {
    if (latestSnapId === null || latestSnapId === undefined) return;
    rebaseStagedSnapshot(latestSnapId);
    setAcknowledgeDrift(false);
  };

  const handleExportLocal = async () => {
    if (effectiveSnapshotId === null || stagedOperations.length === 0) return;
    setExporting(true);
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
      setLocalTestChecked(res.local_client_tested);
      setConfirmServerWrite(false);
      await loadExportsAndServer();
      bumpDataVersion();
    } catch (err: unknown) {
      setExportError(err instanceof Error ? err.message : 'Local export failed.');
    } finally {
      setExporting(false);
    }
  };

  const handleMarkTested = async () => {
    if (!activeExportRecord || !localTestChecked) return;
    setMarkingTested(true);
    setMarkTestedError(null);
    try {
      const updated = await api.markExportTested(activeExportRecord.id, {
        tested: true,
        notes: localTestNotes.trim() || null,
      });
      setExportsList((prev) => {
        const exists = prev.some((e) => e.id === updated.id);
        return exists ? prev.map((e) => (e.id === updated.id ? updated : e)) : [updated, ...prev];
      });
      if (lastExport && lastExport.export_id === updated.id) {
        setLastExport({ ...lastExport, local_client_tested: updated.local_client_tested });
      }
      bumpDataVersion();
    } catch (err: unknown) {
      setMarkTestedError(
        err instanceof Error ? err.message : 'Could not record local-client verification.',
      );
    } finally {
      setMarkingTested(false);
    }
  };

  const handleUploadToServer = async () => {
    if (!activeExportRecord || !activeExportRecord.verified || !activeExportRecord.local_client_tested) {
      return;
    }
    if (!confirmServerWrite || !uploadTargetName.trim()) return;
    setUploading(true);
    setUploadError(null);
    setUploadResult(null);
    try {
      const res = await api.uploadSaveToServer({
        export_id: activeExportRecord.id,
        target_save_name: uploadTargetName.trim(),
        confirm_local_client_tested: true,
        confirm_server_write: true,
      });
      setUploadResult(res);
      await loadExportsAndServer();
    } catch (err: unknown) {
      setUploadError(err instanceof Error ? err.message : 'Upload to server failed.');
    } finally {
      setUploading(false);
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
      aria-label="Surgical Patch Review and Verification Modal"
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
                Surgical .sav Patch Review & 4-Layer Verification Gate
              </h2>
              <p className="font-mono text-[11px] text-slate-400">
                Snapshot-bound edits, byte-verified local export, mandatory offline local-client test gate.
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <div className="flex rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-xs">
              <button
                type="button"
                onClick={() => setTab('staged')}
                className={`rounded px-2.5 py-1 transition ${
                  tab === 'staged'
                    ? 'bg-amber-500/20 text-amber-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Staged ({stagedOperations.length})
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
                Exports & Test Gate ({exportsList.length})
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
                    <span>IsEditedSave Notice (Option A)</span>
                  </div>
                  <p className="mt-1.5 text-xs leading-relaxed text-sky-100/90">
                    {preview?.is_edited_save_notice ??
                      'Exported save leaves SaveDataHash unmodified per Option A guidance and will be marked IsEditedSave with zero gameplay or achievement penalty.'}
                  </p>
                </div>
              </div>

              {/* Snapshot drift rebase alert */}
              {isDrifted && stagedOperations.length > 0 && (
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
                <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-8 text-center">
                  <p className="text-sm text-slate-300">No surgical patch operations are currently staged.</p>
                  <p className="mt-1 text-xs text-slate-500">
                    Stage timetable edits, clones, freight platform flips, train/station renames, or self-driving toggles in the Trains view.
                  </p>
                </div>
              ) : (
                <>
                  <div className="rounded border border-[#1e2a3d] bg-[#0b1019]">
                    <div className="flex items-center justify-between border-b border-[#1e2a3d] px-3.5 py-2">
                      <span className="font-mono text-xs font-semibold uppercase text-slate-300">
                        Staged Operations ({stagedOperations.length})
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
                      Computing structured before/after diffs via /api/patch/preview...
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
                            Structured Before / After Diff ({preview.diffs?.length ?? 0})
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

                  {/* Local export trigger */}
                  <div className="rounded border border-[#2c3e59] bg-[#0c1320] p-4">
                    <div className="flex flex-wrap items-end gap-3">
                      <div className="min-w-[240px] flex-1">
                        <label className="mb-1 block font-mono text-[11px] uppercase text-slate-400">
                          Output Save Name (Written Locally to data/exports/)
                        </label>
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
                        className="inline-flex items-center gap-2 rounded border border-emerald-500/60 bg-emerald-500/20 px-4 py-2 font-mono text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/30 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        {exporting ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Download className="h-4 w-4" />
                        )}
                        {exporting ? 'Writing & Verifying...' : 'Export Verified .sav Locally'}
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

              {/* 4-Layer Verification Result immediately after export */}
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
                        <h3 className="font-mono text-xs font-semibold uppercase text-emerald-200">
                          4-Layer Verification {lastExport.verified ? 'Passed' : 'Failed'} (Export #{lastExport.export_id})
                        </h3>
                        <p className="text-[11px] text-slate-300">
                          Round-trip re-parse confirmed chunk EOF alignment, object count, untouched object SHA-256 identity, and semantic validity.
                        </p>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setTab('exports')}
                      className="rounded border border-cyan-500/40 bg-cyan-500/15 px-3 py-1 font-mono text-xs text-cyan-200 hover:bg-cyan-500/25"
                    >
                      Proceed to Local-Client Test Gate
                    </button>
                  </div>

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

          {tab === 'exports' && (
            <div className="space-y-4">
              {exportsLoading && exportsList.length === 0 ? (
                <div className="flex items-center gap-2 py-8 font-mono text-xs text-slate-400">
                  <Loader2 className="h-4 w-4 animate-spin" /> Loading export audit records...
                </div>
              ) : !activeExportRecord ? (
                <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-8 text-center">
                  <p className="text-sm text-slate-300">No verified local exports recorded yet.</p>
                  <p className="mt-1 text-xs text-slate-500">
                    Export a verified .sav locally from the Staged tab first.
                  </p>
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
                            #{exp.id} {exp.output_save_name} ({exp.verified ? 'Verified' : 'Failed'},{' '}
                            {exp.local_client_tested ? 'Local-Tested' : 'Awaiting Local Test'})
                          </option>
                        ))}
                      </select>
                    </div>
                  )}

                  {/* Selected export details */}
                  <div className="rounded border border-[#1e2a3d] bg-[#0b1019] p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <FileCheck2 className="h-4 w-4 text-emerald-400" />
                        <span className="font-mono text-xs font-semibold text-slate-100">
                          {activeExportRecord.output_save_name}
                        </span>
                        <span className="font-mono text-[11px] text-slate-500">
                          ({formatRelativeAge(activeExportRecord.created_at)})
                        </span>
                      </div>
                      <div className="flex items-center gap-2">
                        <span
                          className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                            activeExportRecord.verified
                              ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                              : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                          }`}
                        >
                          {activeExportRecord.verified ? '4-Layer Verified' : 'Unverified'}
                        </span>
                        <span
                          className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                            activeExportRecord.local_client_tested
                              ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300'
                              : 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                          }`}
                        >
                          {activeExportRecord.local_client_tested
                            ? 'Local Windows Tested'
                            : 'Offline Test Required'}
                        </span>
                      </div>
                    </div>

                    <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2 font-mono text-[11px]">
                      <div className="rounded border border-[#1a2538] bg-[#080c12] px-2.5 py-2">
                        <div className="text-[10px] uppercase text-slate-500">Patched Local .sav</div>
                        <div className="mt-0.5 break-all text-emerald-300">{activeExportRecord.output_path}</div>
                      </div>
                      <div className="rounded border border-[#1a2538] bg-[#080c12] px-2.5 py-2">
                        <div className="text-[10px] uppercase text-slate-500">Original Backup .sav</div>
                        <div className="mt-0.5 break-all text-slate-300">{activeExportRecord.backup_path}</div>
                      </div>
                    </div>
                  </div>

                  {/* Step 1: Mandatory Offline Local-Client Test Gate */}
                  <div className="rounded border border-amber-500/40 bg-amber-950/15 p-4">
                    <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase text-amber-300">
                      <ShieldCheck className="h-4 w-4" />
                      <span>Mandatory Gate: Manual Offline Local-Client Test</span>
                    </div>
                    <p className="mt-1.5 text-xs leading-relaxed text-slate-300">
                      Before any server upload is unlocked, copy{' '}
                      <code className="font-mono text-amber-200">{activeExportRecord.output_path}</code>{' '}
                      to your local Windows Satisfactory save directory, load it offline in the local game client, and verify that all edited trains, timetables, and platforms behave as expected.
                    </p>

                    {activeExportRecord.local_client_tested ? (
                      <div className="mt-3 flex items-center gap-2 rounded border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 font-mono text-xs text-emerald-200">
                        <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                        <span>
                          Verified offline in local Windows client. Optional Server Upload is now unlocked below.
                        </span>
                      </div>
                    ) : (
                      <div className="mt-3 space-y-2.5">
                        <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-100">
                          <input
                            type="checkbox"
                            checked={localTestChecked}
                            onChange={(e) => setLocalTestChecked(e.target.checked)}
                            className="h-4 w-4 rounded accent-amber-500"
                          />
                          <span>
                            I loaded this exported .sav offline in my local Windows Satisfactory client and verified it cleanly.
                          </span>
                        </label>
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            type="text"
                            value={localTestNotes}
                            onChange={(e) => setLocalTestNotes(e.target.value)}
                            placeholder="Optional test notes (e.g. checked HMF train docking & stop order)"
                            className="min-w-[240px] flex-1 rounded border border-[#1e2a3d] bg-[#080c12] px-3 py-1.5 text-xs text-slate-100 focus:border-amber-500/50 focus:outline-none"
                          />
                          <button
                            type="button"
                            onClick={handleMarkTested}
                            disabled={!localTestChecked || !activeExportRecord.verified || markingTested}
                            className="inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/20 px-3.5 py-1.5 font-mono text-xs font-semibold text-amber-200 hover:bg-amber-500/30 disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            {markingTested ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <CheckCircle2 className="h-3.5 w-3.5" />
                            )}
                            Mark Tested in Local Client
                          </button>
                        </div>
                        {markTestedError && (
                          <div className="font-mono text-xs text-rose-300">{markTestedError}</div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Step 2: Optional Upload to Server (LoadSaveGame=false) */}
                  <div
                    className={`rounded border p-4 ${
                      activeExportRecord.verified && activeExportRecord.local_client_tested
                        ? 'border-cyan-500/40 bg-cyan-950/15'
                        : 'border-[#1e2a3d] bg-[#0a0f18] opacity-75'
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase text-cyan-300">
                        {activeExportRecord.verified && activeExportRecord.local_client_tested ? (
                          <CloudUpload className="h-4 w-4" />
                        ) : (
                          <Lock className="h-4 w-4 text-slate-400" />
                        )}
                        <span>Optional: Upload to Dedicated Server (LoadSaveGame=false)</span>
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
                              ? `Server Online (${serverState.server_name ?? 'DS'})`
                              : 'Server Unreachable'
                            : 'DS API Not Configured'}
                        </span>
                      )}
                    </div>

                    {!activeExportRecord.local_client_tested ? (
                      <p className="mt-2 font-mono text-xs text-slate-400">
                        Locked until you complete the Manual Offline Local-Client Test Gate above.
                      </p>
                    ) : (
                      <div className="mt-3 space-y-3">
                        <p className="text-xs text-slate-300">
                          Uploads to a collision-checked brand-new save name with{' '}
                          <code className="font-mono text-cyan-300">LoadSaveGame: false</code>. LoadGame is never invoked automatically; load the save manually from the in-game Server Manager when ready.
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
                            onClick={handleUploadToServer}
                            disabled={
                              !confirmServerWrite ||
                              !uploadTargetName.trim() ||
                              uploading ||
                              !activeExportRecord.verified ||
                              !activeExportRecord.local_client_tested
                            }
                            className="inline-flex items-center gap-1.5 rounded border border-cyan-500/60 bg-cyan-500/20 px-4 py-1.5 font-mono text-xs font-semibold text-cyan-200 hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            {uploading ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <CloudUpload className="h-3.5 w-3.5" />
                            )}
                            Upload to Server (LoadSaveGame=false)
                          </button>
                        </div>

                        <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-200">
                          <input
                            type="checkbox"
                            checked={confirmServerWrite}
                            onChange={(e) => setConfirmServerWrite(e.target.checked)}
                            className="h-3.5 w-3.5 rounded accent-cyan-500"
                          />
                          <span>
                            Confirm uploading this locally verified save to the Dedicated Server without auto-loading it.
                          </span>
                        </label>

                        {uploadError && (
                          <div className="rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 font-mono text-xs text-rose-300">
                            {uploadError}
                          </div>
                        )}

                        {uploadResult && (
                          <div className="rounded border border-emerald-500/40 bg-emerald-500/10 px-3 py-2.5 text-xs text-emerald-200">
                            <div className="font-mono font-semibold">
                              Upload Status: {uploadResult.status}
                              {uploadResult.uploaded_as ? ` as "${uploadResult.uploaded_as}"` : ''} (LoadSaveGame=false)
                            </div>
                            {uploadResult.message && <div className="mt-1">{uploadResult.message}</div>}
                            <div className="mt-1 text-[11px] text-emerald-200/80">
                              {uploadResult.is_edited_save_notice}
                            </div>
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
