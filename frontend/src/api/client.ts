import { useEffect, useRef, useState } from 'react';
import type { components } from '../types/api';

export type PhysicalStationDirection = 'import' | 'export' | 'mixed' | 'empty';

export interface StationBayChip {
  bay_index: number;
  kind: 'freight' | 'fluid' | 'empty';
  mode: 'load' | 'unload' | 'empty';
  item_class?: string | null;
  item_name?: string | null;
  fill_pct: number;
  is_reversed?: boolean;
}

export interface StationVisitingTrain {
  train_id: string;
  train_name: string;
}

export interface StationSemanticFields {
  raw_name?: string | null;
  concise_label?: string | null;
  physical_direction?: PhysicalStationDirection | null;
  direction_mismatch?: boolean;
  parent_factory_id?: string | null;
  parent_factory_name?: string | null;
  station_override_active?: boolean;
  bay_strip?: StationBayChip[];
  visiting_trains?: StationVisitingTrain[];
}

export interface FactoryStationFields {
  station_count?: number;
  attached_station_ids?: string[];
}

export type ItemIconsStatusResponse = Schemas['ItemIconsStatusResponse'];
export type ItemIconsFetchResponse = Schemas['ItemIconsFetchResponse'];

export interface PlanScopeFactoryFields {
  in_plan?: boolean;
}

export interface PlanScopeResponseFields {
  plan_only?: boolean;
  in_plan_factory_count?: number;
}

export interface FactoryOverridePlanFields {
  clear_linked_plan?: boolean;
}

export interface StationOverrideRequest {
  factory_id: string | null;
  notes?: string | null;
}

export interface StationOverrideResponse {
  station_id: string;
  factory_id?: string | null;
  notes?: string | null;
  updated_at?: string;
}

// Re-export commonly used OpenAPI schema types for all frontend views
export type Schemas = components['schemas'];
export type HealthResponse = Schemas['HealthResponse'];
export interface ActivateSnapshotResponse {
  snapshot_id?: number;
  active_snapshot_id?: number;
  save_hash?: string;
  filename?: string;
  status?: string;
}

export interface FixProofMetric {
  label: string;
  before_value: string;
  after_value: string;
  delta_text: string;
  unit?: string;
  improved: boolean;
}

export interface ResolvedFixProof {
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

export interface TopologyEditEvent {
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

export interface RecentFixesResponse {
  current_snapshot_id: number | null;
  compared_snapshots: number;
  resolved_fixes: ResolvedFixProof[];
  recent_edits: TopologyEditEvent[];
}

export type SnapshotSummary = Schemas['SnapshotSummary'];
export type SnapshotListResponse = Schemas['SnapshotListResponse'];
export type RescanResponse = Schemas['RescanResponse'];
export type MapRailTrack = Schemas['MapRailTrack'];
export type MapRailSignal = Schemas['MapRailSignal'];
export type MapTrainStation = Schemas['MapTrainStation'] & StationSemanticFields;
export type MapActiveTrain = Schemas['MapActiveTrain'];
export type MapFactoryFootprint = Schemas['MapFactoryFootprint'] &
  FactoryStationFields &
  PlanScopeFactoryFields;
export type WorldMapResponse = Omit<Schemas['WorldMapResponse'], 'stations' | 'factories'> &
  PlanScopeResponseFields & {
    stations?: MapTrainStation[];
    factories?: MapFactoryFootprint[];
  };
export type MapPowerCircuitSummary = Schemas['MapPowerCircuitSummary'];
export type MapResourceNode = Schemas['MapResourceNode'];
export type TerrainCalibration = Schemas['TerrainCalibration'];
export type AppSettings = Schemas['AppSettings'];
export type AppSettingsUpdate = Schemas['AppSettingsUpdate'];
export type ServerStateResponse = Schemas['ServerStateResponse'];
export type ServerSaveRequest = Schemas['ServerSaveRequest'];
export type ServerSaveResponse = Schemas['ServerSaveResponse'];
export type ServerUploadRequest = Schemas['ServerUploadRequest'];
export type ServerUploadResponse = Schemas['ServerUploadResponse'];
export type FactorySummary = Schemas['FactorySummary'] &
  FactoryStationFields &
  PlanScopeFactoryFields;
export type FactoryListResponse = Omit<Schemas['FactoryListResponse'], 'factories'> &
  PlanScopeResponseFields & {
    factories?: FactorySummary[];
  };
export type StationDetail = Schemas['StationDetail'] & StationSemanticFields;
export type StationListResponse = Omit<Schemas['StationListResponse'], 'stations'> & {
  stations?: StationDetail[];
};
export type AttachedStationItem = Partial<StationDetail> &
  StationSemanticFields & {
    station_id: string;
    name?: string;
    is_docked?: boolean;
    platform_count?: number;
    pos_m?: { x: number; y: number; z?: number };
  };
export type FactoryDetail = Schemas['FactoryDetail'] &
  FactoryStationFields &
  PlanScopeFactoryFields & {
    attached_stations?: AttachedStationItem[];
  };
export type FactoryOverrideRequest = Omit<Schemas['FactoryOverrideRequest'], 'clear_linked_plan'> &
  FactoryOverridePlanFields;
export type FactoryOverrideResponse = Schemas['FactoryOverrideResponse'];
export type FactoryLayout3D = Schemas['FactoryLayout3D'];
export type FactoryFlow2D = Schemas['FactoryFlow2D'];
export type MachineDetail = Schemas['MachineDetail'];
export type ItemRate = Schemas['ItemRate'];
export type TrainSummary = Schemas['TrainSummary'];
export type TrainListResponse = Schemas['TrainListResponse'] & {
  plan_only?: boolean;
};
export type TimetableStopDetailWithStation = Schemas['TimetableStopDetail'] & StationSemanticFields;
export type TrainDetail = Omit<Schemas['TrainDetail'], 'stops'> & {
  stops?: TimetableStopDetailWithStation[];
};
export type OptimizeLoopRequest = Schemas['OptimizeLoopRequest'];
export type OptimizeLoopResponse = Schemas['OptimizeLoopResponse'];
export type PatchOperation =
  | Schemas['PatchOpSetTimetable']
  | Schemas['PatchOpCloneTimetable']
  | Schemas['PatchOpFlipPlatformMode']
  | Schemas['PatchOpRenameTrain']
  | Schemas['PatchOpRenameStation']
  | Schemas['PatchOpSetSelfDriving'];
export type TimetableStopInput = Schemas['TimetableStopDetail'];
export type PatchPreviewRequest = Schemas['PatchPreviewRequest'];
export type PatchPreviewResponse = Schemas['PatchPreviewResponse'];
export type PatchExportRequest = Schemas['PatchExportRequest'];
export type PatchExportResponse = Schemas['PatchExportResponse'];
export type ExportAuditListResponse = Schemas['ExportAuditListResponse'];
export type ExportAuditRecord = Schemas['ExportAuditRecord'];
export type MarkTestedRequest = Schemas['MarkTestedRequest'];

export type PatchProposalRecord = Schemas['PatchProposalRecord'];
export type PatchProposalStatus = PatchProposalRecord['status'];
export type PatchProposalListResponse = Schemas['PatchProposalListResponse'];
export type PatchProposalCreateRequest = Omit<
  Schemas['PatchProposalCreateRequest'],
  'rationale' | 'created_by'
> & {
  rationale?: string;
  created_by?: string;
};
export type PatchProposalUpdateRequest = Schemas['PatchProposalUpdateRequest'];
export type BalanceSheetResponse = Schemas['BalanceSheetResponse'] & {
  plan_only?: boolean;
};
export type ItemBalanceRow = Schemas['ItemBalanceRow'];
export type ItemTierKey = ItemBalanceRow['tier'];
export type ItemLocationsResponse = Schemas['ItemLocationsResponse'];
export type PowerGridResponse = Schemas['PowerGridResponse'];
export type RailDiagnosticsResponse = Schemas['RailDiagnosticsResponse'];
export type MacroGraphResponse = Schemas['MacroGraphResponse'] & {
  plan_only?: boolean;
};
export type HistoryTrendsResponse = Schemas['HistoryTrendsResponse'];
export type HistoryDiffResponse = Schemas['HistoryDiffResponse'];
export type ResourcesAuditResponse = Schemas['ResourcesAuditResponse'];
export type AlertItem = Schemas['AlertItem'];
export type AlertListResponse = Schemas['AlertListResponse'] & {
  plan_only?: boolean;
};
export type AlertMuteRequest = Schemas['AlertMuteRequest'];
export type AlertMuteResponse = Schemas['AlertMuteResponse'];

export type TriageDownstreamImpact = Schemas['TriageDownstreamImpact'];
export type TriageIncident = Schemas['TriageIncident'];
export type TriageBucket = TriageIncident['bucket'];
export type TriageSummary = Schemas['TriageSummary'];
export type TriageResponse = Schemas['TriageResponse'] & {
  plan_only?: boolean;
};
export type PlanCompareResponse = Schemas['PlanCompareResponse'];
export type MapperEventType =
  | Schemas['EventPayload']['event_type']
  | 'proposal_created'
  | 'proposal_updated';
export type EventPayload = Omit<Schemas['EventPayload'], 'event_type'> & {
  event_type: MapperEventType;
};
export type CatalogUploadResponse = Schemas['CatalogUploadResponse'];
export type TerrainMapUploadResponse = Schemas['TerrainMapUploadResponse'];
export type ResourceLookupUploadResponse = Schemas['ResourceLookupUploadResponse'];
export type PlanUploadResponse = Schemas['PlanUploadResponse'];
export type Vec2M = Schemas['Vec2M'];
export type Vec3M = Schemas['Vec3M'];

const API_KEY_STORAGE_KEY = 'satisfactory_mapper_api_key';

export function getStoredApiKey(): string {
  try {
    return window.localStorage.getItem(API_KEY_STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

export function setStoredApiKey(key: string): void {
  try {
    const trimmed = key.trim();
    if (trimmed.length === 0) {
      window.localStorage.removeItem(API_KEY_STORAGE_KEY);
    } else {
      window.localStorage.setItem(API_KEY_STORAGE_KEY, trimmed);
    }
  } catch {
    // Ignore storage quota / privacy mode errors
  }
}

export class ApiError extends Error {
  status: number;
  detail: string;
  body: unknown;

  constructor(status: number, detail: string, body?: unknown) {
    super(detail || `Request failed with status ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.body = body;
  }
}

function buildQuery(params?: Record<string, string | number | boolean | undefined | null>): string {
  if (!params) return '';
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null) {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : '';
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';
  body?: unknown;
  formData?: FormData;
  signal?: AbortSignal;
}

async function requestJson<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, formData, signal } = opts;
  const headers: Record<string, string> = {
    Accept: 'application/json',
  };

  const apiKey = getStoredApiKey();
  if (apiKey) {
    headers['X-API-Key'] = apiKey;
  }

  let fetchBody: BodyInit | undefined;
  if (formData) {
    fetchBody = formData;
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    fetchBody = JSON.stringify(body);
  }

  const res = await fetch(path, {
    method,
    headers,
    body: fetchBody,
    signal,
  });

  const text = await res.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = text;
    }
  }

  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
      const rawDetail = (parsed as { detail: unknown }).detail;
      if (typeof rawDetail === 'string') {
        detail = rawDetail;
      } else if (Array.isArray(rawDetail)) {
        detail = rawDetail
          .map((item) => {
            if (item && typeof item === 'object' && 'msg' in item) {
              return String((item as { msg: unknown }).msg);
            }
            return JSON.stringify(item);
          })
          .join('; ');
      }
    } else if (typeof parsed === 'string' && parsed.trim().length > 0) {
      detail = parsed.trim();
    }
    throw new ApiError(res.status, detail, parsed);
  }

  return parsed as T;
}

async function requestText(
  path: string,
  opts: { method?: 'GET' | 'POST'; signal?: AbortSignal; accept?: string } = {},
): Promise<string> {
  const { method = 'GET', signal, accept = 'text/markdown, text/plain;q=0.9' } = opts;
  const headers: Record<string, string> = {
    Accept: accept,
  };

  const apiKey = getStoredApiKey();
  if (apiKey) {
    headers['X-API-Key'] = apiKey;
  }

  const res = await fetch(path, {
    method,
    headers,
    signal,
  });

  const text = await res.text();
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    if (text) {
      try {
        const parsed = JSON.parse(text) as { detail?: unknown };
        if (parsed && typeof parsed === 'object' && typeof parsed.detail === 'string') {
          detail = parsed.detail;
        } else if (text.trim().length > 0) {
          detail = text.trim();
        }
      } catch {
        if (text.trim().length > 0) {
          detail = text.trim();
        }
      }
    }
    throw new ApiError(res.status, detail, text);
  }

  return text;
}

function makeFileFormData(file: File): FormData {
  const fd = new FormData();
  fd.append('file', file);
  return fd;
}

export function getPatchExportDownloadUrl(exportId: number): string {
  return `/api/patch/exports/${encodeURIComponent(String(exportId))}/download`;
}

export const api = {
  // World, Health, Snapshots & Settings
  getHealth: (signal?: AbortSignal) =>
    requestJson<HealthResponse>('/api/health', { signal }),

  listSnapshots: (signal?: AbortSignal) =>
    requestJson<SnapshotListResponse>('/api/snapshots', { signal }),

  rescanSnapshots: (signal?: AbortSignal) =>
    requestJson<RescanResponse>('/api/snapshots/rescan', { method: 'POST', signal }),

  activateSnapshot: (snapshotId: number, signal?: AbortSignal) =>
    requestJson<ActivateSnapshotResponse>(
      `/api/snapshots/${encodeURIComponent(String(snapshotId))}/activate`,
      { method: 'POST', signal },
    ),

  getWorldMap: (params?: { hide_legacy?: boolean; plan_only?: boolean }, signal?: AbortSignal) =>
    requestJson<WorldMapResponse>(`/api/world/map${buildQuery(params)}`, { signal }),

  getSettings: (signal?: AbortSignal) =>
    requestJson<AppSettings>('/api/settings', { signal }),

  updateSettings: (body: AppSettingsUpdate, signal?: AbortSignal) =>
    requestJson<AppSettings>('/api/settings', { method: 'PUT', body, signal }),

  uploadDocsJson: (file: File, signal?: AbortSignal) =>
    requestJson<CatalogUploadResponse>('/api/settings/docs-json', {
      method: 'POST',
      formData: makeFileFormData(file),
      signal,
    }),

  uploadTerrainMap: (file: File, signal?: AbortSignal) =>
    requestJson<TerrainMapUploadResponse>('/api/settings/terrain-map', {
      method: 'POST',
      formData: makeFileFormData(file),
      signal,
    }),

  deleteTerrainMap: (signal?: AbortSignal) =>
    requestJson<TerrainCalibration>('/api/settings/terrain-map', {
      method: 'DELETE',
      signal,
    }),

  uploadResourceLookup: (file: File, signal?: AbortSignal) =>
    requestJson<ResourceLookupUploadResponse>('/api/settings/resource-lookup', {
      method: 'POST',
      formData: makeFileFormData(file),
      signal,
    }),

  uploadPlanFile: (file: File, signal?: AbortSignal) =>
    requestJson<PlanUploadResponse>('/api/settings/plan-file', {
      method: 'POST',
      formData: makeFileFormData(file),
      signal,
    }),

  getItemIconsStatus: (signal?: AbortSignal) =>
    requestJson<ItemIconsStatusResponse>('/api/settings/item-icons/status', { signal }),

  fetchItemIcons: (signal?: AbortSignal) =>
    requestJson<ItemIconsFetchResponse>('/api/settings/item-icons/fetch', {
      method: 'POST',
      signal,
    }),

  getServerState: (signal?: AbortSignal) =>
    requestJson<ServerStateResponse>('/api/server/state', { signal }),

  triggerServerSave: (body: ServerSaveRequest, signal?: AbortSignal) =>
    requestJson<ServerSaveResponse>('/api/server/save', { method: 'POST', body, signal }),

  uploadSaveToServer: (body: ServerUploadRequest, signal?: AbortSignal) =>
    requestJson<ServerUploadResponse>('/api/server/upload', { method: 'POST', body, signal }),

  // Factories & 3D
  listFactories: (
    params?: { hide_legacy?: boolean; plan_only?: boolean },
    signal?: AbortSignal,
  ) => requestJson<FactoryListResponse>(`/api/factories${buildQuery(params)}`, { signal }),

  getFactoryDetail: (factoryId: string, signal?: AbortSignal) =>
    requestJson<FactoryDetail>(`/api/factories/${encodeURIComponent(factoryId)}`, { signal }),

  patchFactoryOverride: (
    factoryId: string,
    body: FactoryOverrideRequest,
    signal?: AbortSignal,
  ) =>
    requestJson<FactoryOverrideResponse>(
      `/api/factories/${encodeURIComponent(factoryId)}/override`,
      { method: 'PATCH', body, signal },
    ),

  getFactoryLayout3D: (factoryId: string, signal?: AbortSignal) =>
    requestJson<FactoryLayout3D>(
      `/api/factories/${encodeURIComponent(factoryId)}/layout3d`,
      { signal },
    ),

  getFactoryFlow2D: (factoryId: string, signal?: AbortSignal) =>
    requestJson<FactoryFlow2D>(
      `/api/factories/${encodeURIComponent(factoryId)}/flow2d`,
      { signal },
    ),

  // Trains, Stations & Surgical Patcher
  listTrains: (
    paramsOrSignal?: { hide_legacy?: boolean; plan_only?: boolean } | AbortSignal,
    signal?: AbortSignal,
  ) => {
    const isSignal =
      typeof AbortSignal !== 'undefined' && paramsOrSignal instanceof AbortSignal;
    const params = isSignal
      ? undefined
      : (paramsOrSignal as { hide_legacy?: boolean; plan_only?: boolean } | undefined);
    const effectiveSignal = isSignal ? paramsOrSignal : signal;
    return requestJson<TrainListResponse>(`/api/trains${buildQuery(params)}`, {
      signal: effectiveSignal,
    });
  },

  getTrainDetail: (trainId: string, signal?: AbortSignal) =>
    requestJson<TrainDetail>(`/api/trains/${encodeURIComponent(trainId)}`, { signal }),

  listStations: (
    paramsOrSignal?: { hide_legacy?: boolean; plan_only?: boolean } | AbortSignal,
    signal?: AbortSignal,
  ) => {
    const isSignal =
      typeof AbortSignal !== 'undefined' && paramsOrSignal instanceof AbortSignal;
    const params = isSignal
      ? undefined
      : (paramsOrSignal as { hide_legacy?: boolean; plan_only?: boolean } | undefined);
    const effectiveSignal = isSignal ? paramsOrSignal : signal;
    return requestJson<StationListResponse>(`/api/stations${buildQuery(params)}`, {
      signal: effectiveSignal,
    });
  },

  overrideStation: (
    stationId: string,
    body: StationOverrideRequest,
    signal?: AbortSignal,
  ) =>
    requestJson<StationOverrideResponse>(
      `/api/stations/${encodeURIComponent(stationId)}/override`,
      { method: 'PATCH', body, signal },
    ),

  optimizeTrainLoop: (
    trainId: string,
    body: OptimizeLoopRequest,
    signal?: AbortSignal,
  ) =>
    requestJson<OptimizeLoopResponse>(
      `/api/trains/${encodeURIComponent(trainId)}/optimize-loop`,
      { method: 'POST', body, signal },
    ),

  previewPatch: (body: PatchPreviewRequest, signal?: AbortSignal) =>
    requestJson<PatchPreviewResponse>('/api/patch/preview', { method: 'POST', body, signal }),

  exportPatch: (body: PatchExportRequest, signal?: AbortSignal) =>
    requestJson<PatchExportResponse>('/api/patch/export', { method: 'POST', body, signal }),

  listPatchExports: (signal?: AbortSignal) =>
    requestJson<ExportAuditListResponse>('/api/patch/exports', { signal }),

  getPatchExportDownloadUrl: (exportId: number) => getPatchExportDownloadUrl(exportId),

  markExportTested: (exportId: number, body: MarkTestedRequest, signal?: AbortSignal) =>
    requestJson<ExportAuditRecord>(
      `/api/patch/exports/${encodeURIComponent(String(exportId))}/mark-tested`,
      { method: 'POST', body, signal },
    ),

  getPatchProposals: (
    status: PatchProposalStatus | 'all' = 'pending',
    signal?: AbortSignal,
  ) =>
    requestJson<PatchProposalListResponse>(
      `/api/patch/proposals${buildQuery({ status })}`,
      { signal },
    ),

  createPatchProposal: (body: PatchProposalCreateRequest, signal?: AbortSignal) =>
    requestJson<PatchProposalRecord>('/api/patch/proposals', {
      method: 'POST',
      body,
      signal,
    }),

  updatePatchProposal: (
    proposalId: number,
    body: PatchProposalUpdateRequest,
    signal?: AbortSignal,
  ) =>
    requestJson<PatchProposalRecord>(
      `/api/patch/proposals/${encodeURIComponent(String(proposalId))}`,
      { method: 'PATCH', body, signal },
    ),

  // Observability Suite
  getBalanceSheet: (
    params?: { hide_legacy?: boolean; plan_only?: boolean },
    signal?: AbortSignal,
  ) => requestJson<BalanceSheetResponse>(`/api/balance${buildQuery(params)}`, { signal }),

  getItemLocations: (
    itemClass: string,
    optsOrSignal?:
      | { hide_legacy?: boolean; plan_only?: boolean; signal?: AbortSignal }
      | AbortSignal,
    signal?: AbortSignal,
  ) => {
    const isSignal =
      typeof AbortSignal !== 'undefined' && optsOrSignal instanceof AbortSignal;
    const opts = isSignal
      ? undefined
      : (optsOrSignal as
          | { hide_legacy?: boolean; plan_only?: boolean; signal?: AbortSignal }
          | undefined);
    const params = opts
      ? { hide_legacy: opts.hide_legacy, plan_only: opts.plan_only }
      : undefined;
    const effectiveSignal = isSignal ? optsOrSignal : (opts?.signal ?? signal);
    return requestJson<ItemLocationsResponse>(
      `/api/balance/${encodeURIComponent(itemClass)}/locations${buildQuery(params)}`,
      { signal: effectiveSignal },
    );
  },

  getPowerGrid: (signal?: AbortSignal) =>
    requestJson<PowerGridResponse>('/api/power', { signal }),

  getRailDiagnostics: (signal?: AbortSignal) =>
    requestJson<RailDiagnosticsResponse>('/api/rails/diagnostics', { signal }),

  getMacroGraph: (
    params?: { hide_legacy?: boolean; plan_only?: boolean },
    signal?: AbortSignal,
  ) => requestJson<MacroGraphResponse>(`/api/macro-graph${buildQuery(params)}`, { signal }),

  getHistoryTrends: (signal?: AbortSignal) =>
    requestJson<HistoryTrendsResponse>('/api/history/trends', { signal }),

  getHistoryDiff: (params?: { from_id?: number; to_id?: number }, signal?: AbortSignal) =>
    requestJson<HistoryDiffResponse>(`/api/history/diff${buildQuery(params)}`, { signal }),

  getRecentFixes: (
    paramsOrSignal?:
      | {
          window_snapshots?: number;
          limit?: number;
          hide_legacy?: boolean;
          plan_only?: boolean;
        }
      | AbortSignal,
    signal?: AbortSignal,
  ) => {
    const isSignal =
      typeof AbortSignal !== 'undefined' && paramsOrSignal instanceof AbortSignal;
    const params = isSignal
      ? undefined
      : (paramsOrSignal as
          | {
              window_snapshots?: number;
              limit?: number;
              hide_legacy?: boolean;
              plan_only?: boolean;
            }
          | undefined);
    const effectiveSignal = isSignal ? paramsOrSignal : signal;
    return requestJson<RecentFixesResponse>(
      `/api/history/recent-fixes${buildQuery({
        window_snapshots: params?.window_snapshots ?? 12,
        limit: params?.limit ?? 25,
        hide_legacy: params?.hide_legacy,
        plan_only: params?.plan_only,
      })}`,
      { signal: effectiveSignal },
    );
  },

  getResourcesAudit: (signal?: AbortSignal) =>
    requestJson<ResourcesAuditResponse>('/api/resources', { signal }),

  getAlerts: (
    params?: { hide_legacy?: boolean; include_muted?: boolean; plan_only?: boolean },
    signal?: AbortSignal,
  ) => requestJson<AlertListResponse>(`/api/alerts${buildQuery(params)}`, { signal }),

  getTriage: (
    params?: { hide_legacy?: boolean; include_muted?: boolean; plan_only?: boolean },
    signal?: AbortSignal,
  ) => requestJson<TriageResponse>(`/api/triage${buildQuery(params)}`, { signal }),

  getTriageMarkdown: (
    params?: { hide_legacy?: boolean; include_muted?: boolean; plan_only?: boolean },
    signal?: AbortSignal,
  ) => requestText(`/api/triage/markdown${buildQuery(params)}`, { signal }),

  muteAlert: (fingerprint: string, body: AlertMuteRequest, signal?: AbortSignal) =>
    requestJson<AlertMuteResponse>(
      `/api/alerts/${encodeURIComponent(fingerprint)}/mute`,
      { method: 'POST', body, signal },
    ),

  getPlanCompare: (signal?: AbortSignal) =>
    requestJson<PlanCompareResponse>('/api/plan/compare', { signal }),
};

export type SseConnectionStatus = 'connecting' | 'connected' | 'reconnecting' | 'disconnected';

export interface UseEventStreamOptions {
  enabled?: boolean;
  url?: string;
  onEvent?: (event: EventPayload) => void;
}

export interface UseEventStreamResult {
  status: SseConnectionStatus;
  lastEvent: EventPayload | null;
  lastEventAt: number | null;
  reconnectAttempt: number;
}

const KNOWN_SSE_EVENT_NAMES: ReadonlyArray<MapperEventType> = [
  'snapshot_ingested',
  'alert_updated',
  'export_verified',
  'proposal_created',
  'proposal_updated',
  'watcher_error',
  'heartbeat',
];

export function useEventStream(options: UseEventStreamOptions = {}): UseEventStreamResult {
  const { enabled = true, url = '/api/events', onEvent } = options;
  const [status, setStatus] = useState<SseConnectionStatus>(
    enabled ? 'connecting' : 'disconnected',
  );
  const [lastEvent, setLastEvent] = useState<EventPayload | null>(null);
  const [lastEventAt, setLastEventAt] = useState<number | null>(null);
  const [reconnectAttempt, setReconnectAttempt] = useState<number>(0);

  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;

  useEffect(() => {
    if (!enabled) {
      setStatus('disconnected');
      return;
    }

    let disposed = false;
    let source: EventSource | null = null;
    let retryTimer: number | null = null;
    let attempt = 0;

    const handleFrame = (raw: string) => {
      if (!raw) return;
      try {
        const payload = JSON.parse(raw) as EventPayload;
        const now = Date.now();
        setLastEvent(payload);
        setLastEventAt(now);
        onEventRef.current?.(payload);
      } catch {
        // Ignore malformed or keep-alive frames
      }
    };

    const connect = () => {
      if (disposed) return;
      setStatus(attempt === 0 ? 'connecting' : 'reconnecting');

      try {
        source = new EventSource(url);
      } catch {
        scheduleReconnect();
        return;
      }

      source.onopen = () => {
        if (disposed) return;
        attempt = 0;
        setReconnectAttempt(0);
        setStatus('connected');
      };

      source.onmessage = (evt: MessageEvent<string>) => {
        if (disposed) return;
        handleFrame(evt.data);
      };

      for (const eventName of KNOWN_SSE_EVENT_NAMES) {
        source.addEventListener(eventName, (evt) => {
          if (disposed) return;
          const messageEvent = evt as MessageEvent<string>;
          handleFrame(messageEvent.data);
        });
      }

      source.onerror = () => {
        if (disposed) return;
        if (source) {
          source.close();
          source = null;
        }
        scheduleReconnect();
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      attempt += 1;
      setReconnectAttempt(attempt);
      setStatus('reconnecting');
      const delayMs = Math.min(1000 * Math.pow(2, Math.min(attempt - 1, 4)), 15000);
      retryTimer = window.setTimeout(() => {
        retryTimer = null;
        connect();
      }, delayMs);
    };

    connect();

    return () => {
      disposed = true;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
      }
      if (source) {
        source.close();
      }
    };
  }, [enabled, url]);

  return {
    status,
    lastEvent,
    lastEventAt,
    reconnectAttempt,
  };
}
