import { useEffect, useState, type ComponentType } from 'react';
import {
  AlertTriangle,
  Box,
  GitBranch,
  Layers,
  Trash2,
  Wrench,
  X,
} from 'lucide-react';
import { useAppStore } from '../store';
import { api, type FactoryDetail, type PatchPreviewResponse } from '../api/client';
import { HealthBadge, InferredBadge, formatMw, formatNumber } from './telemetry';

export type ModalSlotName = 'factory3d' | 'patchReview' | 'alertCenter';

const manualSlots = new Map<ModalSlotName, ComponentType>();

export function registerModalSlot(name: ModalSlotName, component: ComponentType): void {
  manualSlots.set(name, component);
}

// Auto-discover Wave 2 modal components without modifying App.tsx.
type ComponentModule = {
  default?: ComponentType;
  Factory3DModal?: ComponentType;
  PatchReviewModal?: ComponentType;
};

const discovered3DModules = import.meta.glob<ComponentModule>(
  '../views/**/Factory3DModal.tsx',
  { eager: true },
);
const discoveredPatchModules = import.meta.glob<ComponentModule>(
  '../views/**/PatchReviewModal.tsx',
  { eager: true },
);

function pickDiscoveredComponent(
  modules: Record<string, ComponentModule>,
  namedExport: 'Factory3DModal' | 'PatchReviewModal',
): ComponentType | null {
  for (const mod of Object.values(modules)) {
    const candidate = mod.default ?? mod[namedExport];
    if (candidate) return candidate;
  }
  return null;
}

export function getModalSlotComponent(name: ModalSlotName): ComponentType | null {
  const registered = manualSlots.get(name);
  if (registered) return registered;
  if (name === 'factory3d') {
    return pickDiscoveredComponent(discovered3DModules, 'Factory3DModal');
  }
  if (name === 'patchReview') {
    return pickDiscoveredComponent(discoveredPatchModules, 'PatchReviewModal');
  }
  return null;
}

function FallbackFactory3DModal() {
  const factoryId = useAppStore((s) => s.inspect3DFactoryId);
  const inspectMode = useAppStore((s) => s.inspectMode);
  const setInspectMode = useAppStore((s) => s.setInspectMode);
  const closeFactory3D = useAppStore((s) => s.closeFactory3D);

  const [detail, setDetail] = useState<FactoryDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!factoryId) return;
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    api
      .getFactoryDetail(factoryId, ctrl.signal)
      .then((res) => {
        setDetail(res);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setError(err instanceof Error ? err.message : 'Unable to load factory details.');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [factoryId]);

  if (!factoryId) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-6 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Factory 3D Deep-Dive Modal"
    >
      <div className="cad-panel flex h-[80vh] w-full max-w-5xl flex-col overflow-hidden rounded-lg shadow-2xl">
        <div className="flex items-center justify-between border-b border-[#1e2a3d] bg-[#0b1019] px-5 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-amber-500/40 bg-amber-500/10 text-amber-400">
              <Box className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-slate-100">
                  {detail?.name ?? factoryId}
                </h2>
                {detail && <HealthBadge status={detail.health_status} compact />}
              </div>
              <p className="font-mono text-[11px] text-slate-400">
                3D Factory Deep-Dive & 2D Logical Flow Slot
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <div className="flex rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 text-xs font-mono">
              <button
                type="button"
                onClick={() => setInspectMode('3d')}
                className={`flex items-center gap-1.5 rounded px-2.5 py-1 transition ${
                  inspectMode === '3d'
                    ? 'bg-amber-500/20 text-amber-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Layers className="h-3.5 w-3.5" />
                3D Layout
              </button>
              <button
                type="button"
                onClick={() => setInspectMode('flow2d')}
                className={`flex items-center gap-1.5 rounded px-2.5 py-1 transition ${
                  inspectMode === 'flow2d'
                    ? 'bg-amber-500/20 text-amber-300'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <GitBranch className="h-3.5 w-3.5" />
                2D Flow
              </button>
            </div>

            <button
              type="button"
              onClick={closeFactory3D}
              className="rounded border border-[#1e2a3d] p-1.5 text-slate-400 hover:border-slate-600 hover:text-slate-100"
              aria-label="Close 3D inspector"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="cad-grid-bg flex flex-1 flex-col items-center justify-center gap-4 p-8 text-center">
          <div className="flex h-14 w-14 items-center justify-center rounded-xl border border-amber-500/30 bg-amber-500/10 text-amber-400">
            {inspectMode === '3d' ? (
              <Box className="h-7 w-7" />
            ) : (
              <GitBranch className="h-7 w-7" />
            )}
          </div>
          <div className="max-w-lg space-y-2">
            <h3 className="text-base font-semibold text-slate-100">
              {inspectMode === '3d'
                ? 'Three.js Instanced 3D Viewport Slot Ready'
                : '2D Logical Flow Graph Slot Ready'}
            </h3>
            <p className="text-xs leading-relaxed text-slate-400">
              This modal slot is bound to <code className="font-mono text-amber-300">inspect3DFactoryId</code>{' '}
              and will automatically mount <code className="font-mono text-slate-200">src/views/3d/Factory3DModal.tsx</code>{' '}
              once the 3D module is registered.
            </p>
          </div>

          {loading && (
            <div className="font-mono text-xs text-slate-400">Loading factory telemetry...</div>
          )}
          {error && (
            <div className="rounded border border-rose-500/30 bg-rose-500/10 px-3 py-2 font-mono text-xs text-rose-300">
              {error}
            </div>
          )}
          {detail && (
            <div className="grid w-full max-w-2xl grid-cols-4 gap-3 pt-2 text-left">
              <div className="cad-surface rounded p-3">
                <div className="text-[10px] font-mono uppercase text-slate-400">Machines</div>
                <div className="cad-num mt-1 text-base font-semibold text-slate-100">
                  {detail.active_machines} / {detail.machine_count}
                </div>
              </div>
              <div className="cad-surface rounded p-3">
                <div className="text-[10px] font-mono uppercase text-slate-400">Efficiency</div>
                <div className="cad-num mt-1 text-base font-semibold text-emerald-300">
                  {formatNumber(detail.avg_efficiency, 1)}%
                </div>
              </div>
              <div className="cad-surface rounded p-3">
                <div className="text-[10px] font-mono uppercase text-slate-400">Power</div>
                <div className="cad-num mt-1 text-base font-semibold text-sky-300">
                  {formatMw(detail.power_mw)}
                </div>
              </div>
              <div className="cad-surface rounded p-3">
                <div className="text-[10px] font-mono uppercase text-slate-400">Coordinates</div>
                <div className="cad-num mt-1 text-xs font-medium text-slate-200">
                  {Math.round(detail.centroid_m.x)}, {Math.round(detail.centroid_m.y)}m
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function FallbackPatchReviewModal() {
  const open = useAppStore((s) => s.patchReviewOpen);
  const setOpen = useAppStore((s) => s.setPatchReviewOpen);
  const stagedOperations = useAppStore((s) => s.stagedOperations);
  const stagedSourceSnapshotId = useAppStore((s) => s.stagedSourceSnapshotId);
  const removeStagedOperation = useAppStore((s) => s.removeStagedOperation);
  const clearStagedOperations = useAppStore((s) => s.clearStagedOperations);

  const [preview, setPreview] = useState<PatchPreviewResponse | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open || stagedOperations.length === 0 || stagedSourceSnapshotId === null) {
      setPreview(null);
      setPreviewError(null);
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    setPreviewError(null);
    api
      .previewPatch(
        {
          source_snapshot_id: stagedSourceSnapshotId,
          operations: stagedOperations,
          allow_docked_override: false,
        },
        ctrl.signal,
      )
      .then((res) => setPreview(res))
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setPreviewError(err instanceof Error ? err.message : 'Preview request unavailable.');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [open, stagedOperations, stagedSourceSnapshotId]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-6 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Staged Patch Review Modal"
    >
      <div className="cad-panel flex max-h-[82vh] w-full max-w-3xl flex-col overflow-hidden rounded-lg shadow-2xl">
        <div className="flex items-center justify-between border-b border-[#1e2a3d] bg-[#0b1019] px-5 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-amber-500/40 bg-amber-500/10 text-amber-400">
              <Wrench className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Staged Surgical .sav Patches ({stagedOperations.length})
              </h2>
              <p className="font-mono text-[11px] text-slate-400">
                Snapshot-bound edits with 4-layer verification gate
              </p>
            </div>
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

        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {stagedOperations.length === 0 ? (
            <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-8 text-center">
              <p className="text-sm text-slate-300">No surgical patch operations are currently staged.</p>
              <p className="mt-1 text-xs text-slate-500">
                Edit timetables, flip freight platform modes, or rename trains and stations in the Trains view to stage edits for export.
              </p>
            </div>
          ) : (
            <>
              <div className="flex items-center justify-between rounded border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                <div className="flex items-center gap-2">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
                  <span>
                    Source Snapshot #{stagedSourceSnapshotId}. Exported saves write locally to data/exports/ and leave SaveDataHash unmodified (IsEditedSave).
                  </span>
                </div>
                <button
                  type="button"
                  onClick={clearStagedOperations}
                  className="ml-3 shrink-0 rounded border border-amber-500/40 px-2 py-1 font-mono text-[11px] text-amber-200 hover:bg-amber-500/20"
                >
                  Clear All
                </button>
              </div>

              <div className="space-y-2">
                {stagedOperations.map((op, index) => (
                  <div
                    key={`${op.op}-${index}`}
                    className="cad-surface flex items-center justify-between rounded px-3 py-2"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-amber-300">
                          {op.op}
                        </span>
                        <span className="truncate font-mono text-xs text-slate-200">
                          {JSON.stringify(op)}
                        </span>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => removeStagedOperation(index)}
                      className="ml-2 rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
                      title="Remove staged operation"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>

              {loading && (
                <div className="font-mono text-xs text-slate-400">Computing patch preview...</div>
              )}
              {previewError && (
                <div className="rounded border border-slate-700 bg-slate-900/80 px-3 py-2 font-mono text-xs text-slate-300">
                  Preview endpoint status: {previewError}
                </div>
              )}
              {preview && (
                <div className="space-y-2 rounded border border-[#1e2a3d] bg-[#0b1019] p-3">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-mono text-slate-300">
                      Diff items: {preview.diffs?.length ?? 0}
                    </span>
                    <div className="flex items-center gap-2">
                      {preview.snapshot_drifted && (
                        <InferredBadge label="snapshot drifted" title="A newer autosave arrived after staging." />
                      )}
                      <span
                        className={`font-mono ${
                          preview.can_export ? 'text-emerald-300' : 'text-rose-300'
                        }`}
                      >
                        {preview.can_export ? 'Ready to export' : 'Blocked'}
                      </span>
                    </div>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

export function ModalSlotHost() {
  const inspect3DFactoryId = useAppStore((s) => s.inspect3DFactoryId);
  const patchReviewOpen = useAppStore((s) => s.patchReviewOpen);
  const alertDrawerOpen = useAppStore((s) => s.alertDrawerOpen);

  const CustomFactory3DModal = getModalSlotComponent('factory3d');
  const CustomPatchReviewModal = getModalSlotComponent('patchReview');
  const RegisteredAlertCenter = getModalSlotComponent('alertCenter');

  return (
    <>
      {inspect3DFactoryId !== null &&
        (CustomFactory3DModal ? <CustomFactory3DModal /> : <FallbackFactory3DModal />)}
      {patchReviewOpen &&
        (CustomPatchReviewModal ? <CustomPatchReviewModal /> : <FallbackPatchReviewModal />)}
      {alertDrawerOpen && RegisteredAlertCenter && <RegisteredAlertCenter />}
    </>
  );
}
