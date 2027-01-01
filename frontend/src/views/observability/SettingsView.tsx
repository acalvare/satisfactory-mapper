import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Compass,
  Database,
  Download,
  Eye,
  EyeOff,
  FileJson,
  HardDrive,
  HelpCircle,
  Image as ImageIcon,
  KeyRound,
  Loader2,
  Lock,
  RefreshCw,
  RotateCcw,
  Save,
  Server,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Upload,
} from 'lucide-react';
import {
  api,
  getStoredApiKey,
  setStoredApiKey,
  type AppSettings,
  type ItemIconsStatusResponse,
  type ServerStateResponse,
  type TerrainCalibration,
} from '../../api/client';
import { useAppStore } from '../../store';
import { formatNumber, formatPlayDuration } from '../../components/telemetry';

interface UploadFeedback {
  kind: 'success' | 'error';
  message: string;
}

interface NormalizedCalibration {
  enabled: boolean;
  image_url: string | null;
  opacity: number;
  p1_img: { x: number; y: number };
  p1_world_m: { x: number; y: number };
  p2_img: { x: number; y: number };
  p2_world_m: { x: number; y: number };
}

const OFFICIAL_MAP_BOUNDS = {
  p1_img: { x: 0, y: 0 },
  p1_world_m: { x: -3246, y: -3750 },
  p2_img: { x: 1, y: 1 },
  p2_world_m: { x: 4253, y: 3750 },
};

const DEFAULT_CALIBRATION: NormalizedCalibration = {
  enabled: true,
  image_url: null,
  opacity: 0.55,
  ...OFFICIAL_MAP_BOUNDS,
};

function normalizeCalibration(raw?: TerrainCalibration | null): NormalizedCalibration {
  return {
    enabled: raw?.enabled ?? DEFAULT_CALIBRATION.enabled,
    image_url: raw?.image_url ?? DEFAULT_CALIBRATION.image_url,
    opacity: raw?.opacity ?? DEFAULT_CALIBRATION.opacity,
    p1_img: raw?.p1_img ?? DEFAULT_CALIBRATION.p1_img,
    p1_world_m: raw?.p1_world_m ?? DEFAULT_CALIBRATION.p1_world_m,
    p2_img: raw?.p2_img ?? DEFAULT_CALIBRATION.p2_img,
    p2_world_m: raw?.p2_world_m ?? DEFAULT_CALIBRATION.p2_world_m,
  };
}

function defaultManualSaveName(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `mapper_manual_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}`;
}

export function SettingsView() {
  const bumpDataVersion = useAppStore((s) => s.bumpDataVersion);
  const setLayerVisibility = useAppStore((s) => s.setLayerVisibility);
  const setTerrainOpacity = useAppStore((s) => s.setTerrainOpacity);
  const setHideLegacy = useAppStore((s) => s.setHideLegacy);

  const [activeTab, setActiveTab] = useState<'general' | 'advanced'>('general');
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [serverState, setServerState] = useState<ServerStateResponse | null>(null);
  const [apiKeyRequired, setApiKeyRequired] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Editable general settings form
  const [pollIntervalSec, setPollIntervalSec] = useState<number>(15);
  const [beltCutThresholdM, setBeltCutThresholdM] = useState<number>(120);
  const [hideLegacyDefault, setHideLegacyDefault] = useState<boolean>(true);
  const [serverApiUrl, setServerApiUrl] = useState<string>('');
  const [serverTlsFingerprint, setServerTlsFingerprint] = useState<string>('');
  const [calibration, setCalibration] = useState<NormalizedCalibration>(DEFAULT_CALIBRATION);

  const [savingSettings, setSavingSettings] = useState(false);
  const [saveMessage, setSaveMessage] = useState<UploadFeedback | null>(null);

  // Local access key (stored in browser only)
  const [apiKeyInput, setApiKeyInput] = useState(() => getStoredApiKey());
  const [showApiKey, setShowApiKey] = useState(false);
  const [apiKeySavedMsg, setApiKeySavedMsg] = useState<string | null>(null);

  // Upload states
  const [uploadingSlot, setUploadingSlot] = useState<string | null>(null);
  const [docsFeedback, setDocsFeedback] = useState<UploadFeedback | null>(null);
  const [terrainFeedback, setTerrainFeedback] = useState<UploadFeedback | null>(null);
  const [resourceFeedback, setResourceFeedback] = useState<UploadFeedback | null>(null);
  const [planFeedback, setPlanFeedback] = useState<UploadFeedback | null>(null);

  // Satisfactory Item Icons cache state
  const [itemIconsStatus, setItemIconsStatus] = useState<ItemIconsStatusResponse | null>(null);
  const [fetchingIcons, setFetchingIcons] = useState(false);
  const [iconsFeedback, setIconsFeedback] = useState<UploadFeedback | null>(null);

  // Trigger Server Save (explicit confirmation required)
  const [manualSaveName, setManualSaveName] = useState(defaultManualSaveName);
  const [confirmServerWrite, setConfirmServerWrite] = useState(false);
  const [triggeringSave, setTriggeringSave] = useState(false);
  const [serverSaveFeedback, setServerSaveFeedback] = useState<UploadFeedback | null>(null);

  const syncFormFromSettings = (s: AppSettings) => {
    setPollIntervalSec(s.poll_interval_sec);
    setBeltCutThresholdM(s.belt_cut_threshold_m);
    setHideLegacyDefault(s.hide_legacy_default);
    setServerApiUrl(s.server_api_url ?? '');
    setServerTlsFingerprint(s.server_tls_fingerprint ?? '');
    setCalibration(normalizeCalibration(s.terrain_calibration));
  };

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const [settingsRes, serverRes, healthRes, iconsRes] = await Promise.all([
        api.getSettings(signal),
        api.getServerState(signal).catch(() => null),
        api.getHealth(signal).catch(() => null),
        api.getItemIconsStatus(signal).catch(() => null),
      ]);
      setSettings(settingsRes);
      syncFormFromSettings(settingsRes);
      if (serverRes) setServerState(serverRes);
      if (healthRes) setApiKeyRequired(healthRes.api_key_required);
      if (iconsRes) setItemIconsStatus(iconsRes);
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setError((err as Error).message || 'Failed to load application settings');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    void loadAll(ctrl.signal);
    return () => ctrl.abort();
  }, [loadAll]);

  const handleSaveSettings = async () => {
    setSavingSettings(true);
    setSaveMessage(null);
    try {
      const updated = await api.updateSettings({
        poll_interval_sec: pollIntervalSec,
        belt_cut_threshold_m: beltCutThresholdM,
        hide_legacy_default: hideLegacyDefault,
        server_api_url: serverApiUrl.trim() || null,
        server_tls_fingerprint: serverTlsFingerprint.trim() || null,
        terrain_calibration: calibration,
      });
      setSettings(updated);
      syncFormFromSettings(updated);
      setLayerVisibility('terrain', updated.terrain_calibration?.enabled ?? calibration.enabled);
      setTerrainOpacity(updated.terrain_calibration?.opacity ?? calibration.opacity);
      setHideLegacy(updated.hide_legacy_default);
      setSaveMessage({ kind: 'success', message: 'Settings saved.' });
      bumpDataVersion();
      // Refresh server state in case URL or TLS fingerprint changed
      api
        .getServerState()
        .then((st) => setServerState(st))
        .catch(() => {});
    } catch (err) {
      setSaveMessage({
        kind: 'error',
        message: (err as Error).message || 'Failed to update settings',
      });
    } finally {
      setSavingSettings(false);
    }
  };

  const handleSaveApiKey = () => {
    setStoredApiKey(apiKeyInput);
    setApiKeySavedMsg(
      apiKeyInput.trim() ? 'Access key saved in this browser.' : 'Access key cleared.',
    );
    window.setTimeout(() => setApiKeySavedMsg(null), 3000);
  };

  const handleDocsUpload = async (file: File | null) => {
    if (!file) return;
    setUploadingSlot('docs');
    setDocsFeedback(null);
    try {
      const res = await api.uploadDocsJson(file);
      setDocsFeedback({
        kind: 'success',
        message: `Loaded ${res.items_count} items, ${res.recipes_count} recipes, ${res.buildings_count} buildings.`,
      });
      await loadAll();
      bumpDataVersion();
    } catch (err) {
      setDocsFeedback({
        kind: 'error',
        message: (err as Error).message || 'Failed to upload Docs.json',
      });
    } finally {
      setUploadingSlot(null);
    }
  };

  const handleTerrainUpload = async (file: File | null) => {
    if (!file) return;
    setUploadingSlot('terrain');
    setTerrainFeedback(null);
    try {
      const res = await api.uploadTerrainMap(file);
      const nextCalib = normalizeCalibration(res.calibration);
      setCalibration(nextCalib);
      setLayerVisibility('terrain', true);
      setTerrainOpacity(nextCalib.opacity);
      setTerrainFeedback({
        kind: 'success',
        message: `Custom map backdrop uploaded. Fine-tune calibration in the Advanced tab if needed.`,
      });
      await loadAll();
      bumpDataVersion();
    } catch (err) {
      setTerrainFeedback({
        kind: 'error',
        message: (err as Error).message || 'Failed to upload terrain PNG',
      });
    } finally {
      setUploadingSlot(null);
    }
  };

  const handleApplyOfficialBounds = () => {
    setCalibration((prev) => ({
      ...prev,
      p1_img: { ...OFFICIAL_MAP_BOUNDS.p1_img },
      p1_world_m: { ...OFFICIAL_MAP_BOUNDS.p1_world_m },
      p2_img: { ...OFFICIAL_MAP_BOUNDS.p2_img },
      p2_world_m: { ...OFFICIAL_MAP_BOUNDS.p2_world_m },
    }));
    setTerrainFeedback({
      kind: 'success',
      message:
        'Applied official Satisfactory 1.0/1.2 map bounds: (0, 0) -> (-3246, -3750) m and (1, 1) -> (4253, 3750) m. Click Save Settings to persist.',
    });
  };

  const handleResetTerrainMap = async () => {
    setUploadingSlot('terrain_reset');
    setTerrainFeedback(null);
    try {
      const res = await api.deleteTerrainMap();
      const nextCalib = normalizeCalibration(res);
      setCalibration(nextCalib);
      setLayerVisibility('terrain', true);
      setTerrainOpacity(nextCalib.opacity);
      setTerrainFeedback({
        kind: 'success',
        message: 'Custom terrain PNG cleared. Reverted to built-in MASSAGE-2(A-B)b biome map.',
      });
      await loadAll();
      bumpDataVersion();
    } catch (err) {
      setTerrainFeedback({
        kind: 'error',
        message: (err as Error).message || 'Failed to reset terrain backdrop',
      });
    } finally {
      setUploadingSlot(null);
    }
  };

  const handleResourceLookupUpload = async (file: File | null) => {
    if (!file) return;
    setUploadingSlot('resources');
    setResourceFeedback(null);
    try {
      const res = await api.uploadResourceLookup(file);
      setResourceFeedback({
        kind: 'success',
        message: `Imported ${res.entries_loaded} resource node purity entries.`,
      });
      await loadAll();
      bumpDataVersion();
    } catch (err) {
      setResourceFeedback({
        kind: 'error',
        message: (err as Error).message || 'Failed to upload resource lookup JSON',
      });
    } finally {
      setUploadingSlot(null);
    }
  };

  const handlePlanUpload = async (file: File | null) => {
    if (!file) return;
    setUploadingSlot('plan');
    setPlanFeedback(null);
    try {
      const res = await api.uploadPlanFile(file);
      setPlanFeedback({
        kind: 'success',
        message: `Loaded "${res.plan_name}" (${res.factories_count} factories, ${res.train_routes_count} routes, ${res.stations_count} stations).`,
      });
      await loadAll();
      bumpDataVersion();
    } catch (err) {
      setPlanFeedback({
        kind: 'error',
        message: (err as Error).message || 'Failed to upload factory plan JSON',
      });
    } finally {
      setUploadingSlot(null);
    }
  };

  const handleFetchItemIcons = async () => {
    setFetchingIcons(true);
    setIconsFeedback(null);
    try {
      const res = await api.fetchItemIcons();
      setItemIconsStatus((prev) => ({
        cached_count: res.total_cached,
        total_catalog_items: Math.max(prev?.total_catalog_items ?? 0, res.total_cached),
        cached_item_classes: res.cached_item_classes,
      }));
      setIconsFeedback({
        kind: res.total_cached > 0 || res.failed === 0 ? 'success' : 'error',
        message: `Downloaded ${res.downloaded}, skipped ${res.skipped}, failed ${res.failed} (${res.total_cached} cached).`,
      });
      api
        .getItemIconsStatus()
        .then((status) => setItemIconsStatus(status))
        .catch(() => {});
      bumpDataVersion();
    } catch (err) {
      setIconsFeedback({
        kind: 'error',
        message: (err as Error).message || 'Failed to download Satisfactory item icons',
      });
    } finally {
      setFetchingIcons(false);
    }
  };

  const handleTriggerServerSave = async () => {
    if (!confirmServerWrite || !manualSaveName.trim()) return;
    setTriggeringSave(true);
    setServerSaveFeedback(null);
    try {
      const res = await api.triggerServerSave({
        save_name: manualSaveName.trim(),
        confirm_server_write: true,
      });
      setServerSaveFeedback({
        kind: res.status === 'saved' ? 'success' : 'error',
        message: res.message || `Server save "${res.save_name}" completed (${res.status}).`,
      });
      setConfirmServerWrite(false);
      setManualSaveName(defaultManualSaveName());
      api
        .getServerState()
        .then((st) => setServerState(st))
        .catch(() => {});
    } catch (err) {
      setServerSaveFeedback({
        kind: 'error',
        message: (err as Error).message || 'Failed to trigger server save',
      });
    } finally {
      setTriggeringSave(false);
    }
  };

  const updateCalibPoint = (
    field: 'p1_img' | 'p1_world_m' | 'p2_img' | 'p2_world_m',
    axis: 'x' | 'y',
    raw: string,
  ) => {
    const num = Number(raw);
    if (Number.isNaN(num)) return;
    setCalibration((prev) => ({
      ...prev,
      [field]: {
        ...prev[field],
        [axis]: num,
      },
    }));
  };

  const renderFeedback = (fb: UploadFeedback | null) => {
    if (!fb) return null;
    return (
      <div
        className={`mt-2 rounded border px-2.5 py-1.5 font-mono text-[11px] ${
          fb.kind === 'success'
            ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
            : 'border-rose-500/40 bg-rose-500/10 text-rose-300'
        }`}
      >
        {fb.message}
      </div>
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-[#080c12] text-slate-200">
      {/* Header */}
      <div className="shrink-0 border-b border-[#1e2a3d] bg-[#0c121c] px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded border border-slate-500/40 bg-slate-500/10 text-slate-300">
              <Settings className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-sm font-semibold tracking-wide text-slate-100">
                Settings
              </h1>
              <p className="font-mono text-[11px] text-slate-400">
                Save folder, map visuals, dedicated server connection, and advanced tools
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* General / Advanced Tabs */}
            <div
              role="tablist"
              aria-label="Settings sections"
              className="flex rounded border border-[#1e2a3d] bg-[#0a1019] p-0.5 font-mono text-xs"
            >
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'general'}
                onClick={() => setActiveTab('general')}
                className={`inline-flex items-center gap-1.5 rounded px-3 py-1 transition ${
                  activeTab === 'general'
                    ? 'bg-sky-500/20 font-medium text-sky-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Settings className="h-3.5 w-3.5" />
                General
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'advanced'}
                onClick={() => setActiveTab('advanced')}
                className={`inline-flex items-center gap-1.5 rounded px-3 py-1 transition ${
                  activeTab === 'advanced'
                    ? 'bg-amber-500/20 font-medium text-amber-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <SlidersHorizontal className="h-3.5 w-3.5" />
                Advanced
                {apiKeyRequired && !apiKeyInput.trim() && (
                  <span className="h-1.5 w-1.5 rounded-full bg-amber-400" title="Access key required" />
                )}
              </button>
            </div>

            <button
              type="button"
              onClick={() => void loadAll()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded border border-[#243349] bg-[#121a28] px-2.5 py-1.5 font-mono text-[11px] text-slate-300 transition hover:border-sky-500/50 hover:text-sky-300 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
            <button
              type="button"
              onClick={() => void handleSaveSettings()}
              disabled={savingSettings || !settings}
              className="inline-flex items-center gap-1.5 rounded border border-sky-500/50 bg-sky-500/20 px-3 py-1.5 font-mono text-[11px] font-medium text-sky-200 transition hover:bg-sky-500/30 disabled:opacity-50"
            >
              {savingSettings ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              Save Settings
            </button>
          </div>
        </div>
      </div>

      {/* Scrollable Body */}
      <div className="min-h-0 flex-1 overflow-y-auto p-5">
        {error ? (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
            {error}
          </div>
        ) : loading && !settings ? (
          <div className="flex h-64 items-center justify-center gap-2 font-mono text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
            Loading settings...
          </div>
        ) : (
          <div className="mx-auto max-w-6xl space-y-5">
            {renderFeedback(saveMessage)}

            {activeTab === 'general' && (
              <>
                {/* General Row 1: Save Folder & Polling + Item Icons */}
                <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                  {/* Save Folder & Polling */}
                  <div className="cad-surface rounded-md p-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <HardDrive className="h-4 w-4 text-sky-400" />
                        <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Save Folder &amp; Polling
                        </h2>
                      </div>
                      <span
                        className="rounded border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300"
                        title="Never modifies your original save files"
                      >
                        Read-only
                      </span>
                    </div>

                    <div className="mt-3 space-y-3">
                      <div>
                        <div className="font-mono text-[10px] uppercase text-slate-500">
                          Watched Save Folder
                        </div>
                        <div className="mt-1 rounded border border-[#1e2a3d] bg-[#070b11] px-3 py-2 font-mono text-xs text-slate-300 break-all">
                          {settings?.save_dir || '(not configured)'}
                        </div>
                      </div>

                      <label className="block max-w-xs">
                        <span className="font-mono text-[10px] uppercase text-slate-400">
                          Refresh Interval (seconds)
                        </span>
                        <input
                          type="number"
                          min={5}
                          max={3600}
                          value={pollIntervalSec}
                          onChange={(e) => setPollIntervalSec(Number(e.target.value))}
                          className="cad-num mt-1 w-full rounded border border-[#243349] bg-[#0a1019] px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-sky-500/60 focus:outline-none"
                        />
                      </label>

                      <label className="flex items-center gap-2 text-xs text-slate-300">
                        <input
                          type="checkbox"
                          checked={hideLegacyDefault}
                          onChange={(e) => setHideLegacyDefault(e.target.checked)}
                          className="rounded border-[#2c3e59] bg-[#0a1019] text-sky-500"
                        />
                        <span>Hide legacy factories by default</span>
                      </label>
                    </div>
                  </div>

                  {/* Satisfactory Item Icons */}
                  <div className="cad-surface rounded-md p-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Sparkles className="h-4 w-4 text-cyan-400" />
                        <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Item Icons
                        </h3>
                      </div>
                      <span
                        className={`cad-num rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                          (itemIconsStatus?.cached_count ?? 0) > 0
                            ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200'
                            : 'border-slate-600/50 bg-slate-700/30 text-slate-400'
                        }`}
                      >
                        {itemIconsStatus
                          ? `${itemIconsStatus.cached_count} / ${itemIconsStatus.total_catalog_items} cached`
                          : '0 / 0 cached'}
                      </span>
                    </div>
                    <p className="mt-2 text-xs text-slate-400">
                      Download official Satisfactory item icons for the world map and item balance
                      sheet. Cached locally for fast map loading.
                    </p>
                    <div className="mt-3 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={fetchingIcons}
                        onClick={() => void handleFetchItemIcons()}
                        className="inline-flex items-center gap-1.5 rounded border border-cyan-500/45 bg-cyan-500/15 px-3 py-1.5 font-mono text-xs text-cyan-200 transition hover:bg-cyan-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {fetchingIcons ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Download className="h-3.5 w-3.5" />
                        )}
                        {fetchingIcons
                          ? 'Downloading Item Icons...'
                          : 'Download Item Icons'}
                      </button>
                    </div>
                    {renderFeedback(iconsFeedback)}
                  </div>
                </div>

                {/* General Row 2: Terrain Map Backdrop */}
                <div className="cad-surface rounded-md p-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2">
                      <ImageIcon className="h-4 w-4 text-sky-400" />
                      <div>
                        <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Terrain Map Backdrop
                        </h2>
                        <p className="font-mono text-[10px] text-slate-500">
                          Customize the 2D world map image and default opacity
                        </p>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {calibration.image_url && (
                        <button
                          type="button"
                          disabled={uploadingSlot !== null}
                          onClick={() => void handleResetTerrainMap()}
                          className="inline-flex items-center gap-1.5 rounded border border-amber-500/45 bg-amber-500/10 px-3 py-1.5 font-mono text-xs text-amber-200 hover:bg-amber-500/20 disabled:opacity-50"
                        >
                          {uploadingSlot === 'terrain_reset' ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <RotateCcw className="h-3.5 w-3.5" />
                          )}
                          Reset to Built-in Biome Map
                        </button>
                      )}
                      <label className="inline-flex cursor-pointer items-center gap-1.5 rounded border border-sky-500/45 bg-sky-500/10 px-3 py-1.5 font-mono text-xs text-sky-200 hover:bg-sky-500/20">
                        {uploadingSlot === 'terrain' ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Upload className="h-3.5 w-3.5" />
                        )}
                        Upload Custom Map Image
                        <input
                          type="file"
                          accept="image/png,image/webp,image/jpeg"
                          className="hidden"
                          disabled={uploadingSlot !== null}
                          onChange={(e) => {
                            void handleTerrainUpload(e.target.files?.[0] ?? null);
                            e.target.value = '';
                          }}
                        />
                      </label>
                    </div>
                  </div>

                  {renderFeedback(terrainFeedback)}

                  <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
                    <div className="space-y-2.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-400">
                        Active Map Image
                      </div>
                      <div className="font-mono text-[11px] text-slate-400">
                        <span
                          className={calibration.image_url ? 'text-sky-300' : 'text-emerald-300'}
                          title={calibration.image_url ?? undefined}
                        >
                          {calibration.image_url
                            ? 'Custom map PNG (loaded)'
                            : 'Built-in Biome Map (MASSAGE-2(A-B)b)'}
                        </span>
                      </div>
                      <label className="flex items-center gap-2 text-xs text-slate-300">
                        <input
                          type="checkbox"
                          checked={calibration.enabled}
                          onChange={(e) =>
                            setCalibration((prev) => ({ ...prev, enabled: e.target.checked }))
                          }
                          className="rounded border-[#2c3e59] bg-[#0a1019]"
                        />
                        <span>Show terrain backdrop on the 2D map</span>
                      </label>
                    </div>

                    <div className="flex flex-col justify-between space-y-2.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <label className="block">
                        <div className="flex justify-between font-mono text-[10px] uppercase text-slate-400">
                          <span>Default Opacity</span>
                          <span className="cad-num text-slate-200">
                            {Math.round(calibration.opacity * 100)}%
                          </span>
                        </div>
                        <input
                          type="range"
                          min={0}
                          max={1}
                          step={0.05}
                          value={calibration.opacity}
                          onChange={(e) =>
                            setCalibration((prev) => ({
                              ...prev,
                              opacity: Number(e.target.value),
                            }))
                          }
                          className="mt-2 w-full accent-sky-400"
                        />
                      </label>
                      <div className="flex items-center justify-between text-[11px] text-slate-400">
                        <span>Need to align a custom map image?</span>
                        <button
                          type="button"
                          onClick={() => setActiveTab('advanced')}
                          className="font-mono text-sky-300 hover:underline"
                        >
                          Open Calibration
                        </button>
                      </div>
                    </div>
                  </div>
                </div>

                {/* General Row 3: Dedicated Server Connection & Manual Server Save */}
                <div className="cad-surface rounded-md p-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2">
                      <Server className="h-4 w-4 text-sky-400" />
                      <div>
                        <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Dedicated Server Connection
                        </h2>
                        <p className="font-mono text-[10px] text-slate-500">
                          Live server status, direct save uploads, and manual server saves
                        </p>
                      </div>
                    </div>

                    <div className="flex items-center gap-2">
                      <span
                        className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                          serverState?.reachable
                            ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                            : serverState?.configured
                              ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                              : 'border-slate-600/50 bg-slate-700/30 text-slate-400'
                        }`}
                      >
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${
                            serverState?.reachable
                              ? 'bg-emerald-400'
                              : serverState?.configured
                                ? 'bg-amber-400'
                                : 'bg-slate-400'
                          }`}
                        />
                        {serverState?.reachable
                          ? 'Connected'
                          : serverState?.configured
                            ? 'Unreachable'
                            : 'Not Configured'}
                      </span>

                      <span
                        className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                          serverState?.tls_fingerprint_pinned
                            ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                            : 'border-slate-600/50 bg-slate-700/30 text-slate-400'
                        }`}
                      >
                        <ShieldCheck className="h-3 w-3" />
                        {serverState?.tls_fingerprint_pinned ? 'TLS Pinned' : 'TLS Unpinned'}
                      </span>
                    </div>
                  </div>

                  {/* Security Notice about Server Application Token */}
                  <div className="mt-3 flex items-start gap-2.5 rounded border border-cyan-500/30 bg-cyan-500/5 p-3 text-xs text-cyan-200/90">
                    <Lock className="mt-0.5 h-4 w-4 shrink-0 text-cyan-400" />
                    <div>
                      <span className="font-semibold">Server Token Security:</span> Your Dedicated
                      Server API token is configured on the server host and is never stored in this
                      browser.{' '}
                      <span className="font-mono text-[11px]">
                        Status:{' '}
                        <strong
                          className={
                            settings?.server_api_token_configured
                              ? 'text-emerald-300'
                              : 'text-amber-300'
                          }
                        >
                          {settings?.server_api_token_configured
                            ? 'Configured'
                            : 'Not configured on host'}
                        </strong>
                      </span>
                    </div>
                  </div>

                  {/* Endpoint & Pinned Fingerprint Inputs */}
                  <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2">
                    <label className="block">
                      <span className="font-mono text-[10px] uppercase text-slate-400">
                        Dedicated Server URL
                      </span>
                      <input
                        type="text"
                        value={serverApiUrl}
                        onChange={(e) => setServerApiUrl(e.target.value)}
                        placeholder="https://192.168.1.50:7777"
                        className="mt-1 w-full rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500/60 focus:outline-none"
                      />
                    </label>
                    <label className="block">
                      <span className="font-mono text-[10px] uppercase text-slate-400">
                        Pinned TLS Certificate Fingerprint
                      </span>
                      <input
                        type="text"
                        value={serverTlsFingerprint}
                        onChange={(e) => setServerTlsFingerprint(e.target.value)}
                        placeholder="Pinned automatically on first verified connect"
                        className="mt-1 w-full rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500/60 focus:outline-none"
                      />
                    </label>
                  </div>

                  {/* Live Read-Only Server Telemetry Grid */}
                  <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">
                        Server / Session
                      </div>
                      <div className="mt-1 truncate text-xs font-medium text-slate-100">
                        {serverState?.server_name ?? 'Unavailable'}
                      </div>
                      <div className="truncate font-mono text-[10px] text-slate-400">
                        {serverState?.active_session_name ?? 'No active session'}
                      </div>
                    </div>
                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">Game State</div>
                      <div className="mt-1 flex items-center gap-1.5 font-mono text-xs text-slate-100">
                        {serverState?.is_game_running ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                        ) : (
                          <AlertTriangle className="h-3.5 w-3.5 text-slate-500" />
                        )}
                        <span>
                          {!serverState?.reachable
                            ? 'Offline'
                            : serverState.is_game_paused
                              ? 'Paused'
                              : serverState.is_game_running
                                ? 'Running'
                                : 'Idle / Lobby'}
                        </span>
                      </div>
                    </div>
                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">Tick Rate</div>
                      <div className="cad-num mt-1 text-xs font-semibold text-sky-300">
                        {serverState?.average_tick_rate !== null &&
                        serverState?.average_tick_rate !== undefined
                          ? `${formatNumber(serverState.average_tick_rate, 1)} Hz`
                          : 'n/a'}
                      </div>
                    </div>
                    <div className="rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">Players</div>
                      <div className="cad-num mt-1 text-xs font-semibold text-slate-100">
                        {serverState
                          ? `${serverState.num_connected_players} / ${serverState.player_limit}`
                          : '0 / 0'}
                      </div>
                    </div>
                  </div>

                  {serverState?.error && (
                    <div className="mt-3 rounded border border-amber-500/35 bg-amber-500/10 px-3 py-2 font-mono text-[11px] text-amber-300">
                      {serverState.error}
                    </div>
                  )}

                  {serverState && (serverState.sessions ?? []).length > 0 && (
                    <div className="mt-3 rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-slate-500">
                        Server Sessions ({(serverState.sessions ?? []).length})
                      </div>
                      <div className="mt-2 space-y-1 font-mono text-[11px]">
                        {(serverState.sessions ?? []).slice(0, 5).map((sess, idx) => (
                          <div
                            key={`${sess.session_name}-${sess.save_name}-${idx}`}
                            className="flex items-center justify-between text-slate-300"
                          >
                            <span className="truncate">
                              {sess.session_name} / <strong className="text-slate-100">{sess.save_name}</strong>
                            </span>
                            <span className="cad-num shrink-0 text-slate-500">
                              {formatPlayDuration(sess.play_duration_sec)}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Explicit User-Confirmed Manual Server Save */}
                  <div className="mt-4 rounded border border-amber-500/35 bg-amber-500/5 p-3.5">
                    <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase tracking-wider text-amber-300">
                      <AlertTriangle className="h-3.5 w-3.5" />
                      Manual Server Save
                    </div>
                    <p className="mt-1 text-xs text-slate-400">
                      Creates a fresh save file of your live server world state under a new name
                      (does not apply staged edits; use Review &amp; Export to upload edited saves).
                      Never runs automatically.
                    </p>

                    <div className="mt-3 flex flex-wrap items-center gap-3">
                      <input
                        type="text"
                        value={manualSaveName}
                        onChange={(e) => setManualSaveName(e.target.value)}
                        placeholder="Save name..."
                        className="min-w-[220px] flex-1 max-w-sm rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-amber-500/60 focus:outline-none"
                      />

                      <label className="flex items-center gap-2 text-xs text-amber-200/90">
                        <input
                          type="checkbox"
                          checked={confirmServerWrite}
                          onChange={(e) => setConfirmServerWrite(e.target.checked)}
                          className="rounded border-amber-500/50 bg-[#0a1019]"
                        />
                        <span>Confirm creating a new save file on the live server</span>
                      </label>

                      <button
                        type="button"
                        onClick={() => void handleTriggerServerSave()}
                        disabled={
                          !confirmServerWrite ||
                          !manualSaveName.trim() ||
                          triggeringSave ||
                          !serverState?.reachable
                        }
                        className="inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/15 px-3 py-1.5 font-mono text-xs font-medium text-amber-200 transition hover:bg-amber-500/25 disabled:cursor-not-allowed disabled:opacity-45"
                      >
                        {triggeringSave ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Save className="h-3.5 w-3.5" />
                        )}
                        Save Server Now
                      </button>
                    </div>

                    {renderFeedback(serverSaveFeedback)}
                  </div>
                </div>
              </>
            )}

            {activeTab === 'advanced' && (
              <>
                {/* Advanced Row 1: Access Key + Factory Split Distance */}
                <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                  {/* Access Key */}
                  <div className="cad-surface rounded-md p-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <KeyRound className="h-4 w-4 text-amber-400" />
                        <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Access Key
                        </h2>
                      </div>
                      <span
                        className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                          apiKeyRequired
                            ? 'border-amber-500/45 bg-amber-500/15 text-amber-300'
                            : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                        }`}
                      >
                        {apiKeyRequired ? 'Required by Server' : 'Optional'}
                      </span>
                    </div>

                    <p className="mt-2 text-xs text-slate-400">
                      Only needed if your server has an access key enabled. Saved in this browser.
                    </p>

                    <div className="mt-3 flex items-center gap-2">
                      <div className="relative flex-1">
                        <input
                          type={showApiKey ? 'text' : 'password'}
                          value={apiKeyInput}
                          onChange={(e) => setApiKeyInput(e.target.value)}
                          placeholder="Enter access key..."
                          className="w-full rounded border border-[#243349] bg-[#0a1019] py-1.5 pl-3 pr-9 font-mono text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500/60 focus:outline-none"
                        />
                        <button
                          type="button"
                          onClick={() => setShowApiKey((v) => !v)}
                          className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
                          aria-label={showApiKey ? 'Hide access key' : 'Show access key'}
                        >
                          {showApiKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                        </button>
                      </div>
                      <button
                        type="button"
                        onClick={handleSaveApiKey}
                        className="rounded border border-sky-500/45 bg-sky-500/15 px-3 py-1.5 font-mono text-xs text-sky-200 hover:bg-sky-500/25"
                      >
                        Save Key
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setApiKeyInput('');
                          setStoredApiKey('');
                          setApiKeySavedMsg('Access key cleared.');
                        }}
                        className="rounded border border-[#243349] bg-[#0a1019] px-2.5 py-1.5 font-mono text-xs text-slate-400 hover:text-slate-200"
                      >
                        Clear
                      </button>
                    </div>

                    {apiKeySavedMsg && (
                      <div className="mt-2 font-mono text-[11px] text-emerald-300">
                        {apiKeySavedMsg}
                      </div>
                    )}
                  </div>

                  {/* Factory Clustering / Split Distance */}
                  <div className="cad-surface rounded-md p-4">
                    <div className="flex items-center gap-2">
                      <SlidersHorizontal className="h-4 w-4 text-sky-400" />
                      <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                        Factory Grouping
                      </h2>
                    </div>
                    <p className="mt-2 text-xs text-slate-400">
                      Control how long-distance belts divide connected buildings into separate
                      factories on the map.
                    </p>
                    <label className="mt-3 block max-w-xs">
                      <span className="flex items-center gap-1.5 font-mono text-[10px] uppercase text-slate-400">
                        <span>Factory Split Distance (m)</span>
                        <span
                          className="cursor-help text-slate-500 hover:text-sky-300"
                          title="Belts longer than this split buildings into separate factories"
                        >
                          <HelpCircle className="h-3 w-3" />
                        </span>
                      </span>
                      <input
                        type="number"
                        min={10}
                        max={2000}
                        value={beltCutThresholdM}
                        onChange={(e) => setBeltCutThresholdM(Number(e.target.value))}
                        className="cad-num mt-1 w-full rounded border border-[#243349] bg-[#0a1019] px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-sky-500/60 focus:outline-none"
                      />
                    </label>
                  </div>
                </div>

                {/* Advanced Row 2: Custom Game Catalog, Resource Purity & Target Plan */}
                <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                  {/* Game Data Catalog */}
                  <div className="cad-surface rounded-md p-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <FileJson className="h-4 w-4 text-sky-400" />
                        <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Game Data Catalog
                        </h3>
                      </div>
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                          settings?.docs_override_active
                            ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                            : 'border-slate-600/50 bg-slate-700/30 text-slate-400'
                        }`}
                      >
                        {settings?.docs_override_active ? 'Custom' : 'Built-in 1.2.6'}
                      </span>
                    </div>
                    <p className="mt-2 text-xs text-slate-400">
                      Override the built-in Satisfactory 1.2.6 items, recipes, and buildings with a
                      custom <code className="font-mono text-slate-300">Docs.json</code> file.
                    </p>
                    <label className="mt-3 inline-flex cursor-pointer items-center gap-1.5 rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-200 hover:border-sky-500/50 hover:text-sky-300">
                      {uploadingSlot === 'docs' ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Upload className="h-3.5 w-3.5" />
                      )}
                      Upload Docs.json
                      <input
                        type="file"
                        accept=".json,application/json"
                        className="hidden"
                        disabled={uploadingSlot !== null}
                        onChange={(e) => void handleDocsUpload(e.target.files?.[0] ?? null)}
                      />
                    </label>
                    {renderFeedback(docsFeedback)}
                  </div>

                  {/* Resource Node Purity Data */}
                  <div className="cad-surface rounded-md p-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Database className="h-4 w-4 text-emerald-400" />
                        <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Node Purity Data
                        </h3>
                      </div>
                      <span className="cad-num rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                        {settings?.resource_lookup_count ?? 0} nodes
                      </span>
                    </div>
                    <p className="mt-2 text-xs text-slate-400">
                      Upload a JSON file mapping untapped resource nodes to their resource type and
                      purity.{' '}
                      <span
                        className="inline-flex cursor-help align-middle text-slate-500 hover:text-emerald-300"
                        title="Maps each resource node identifier (InstanceName) to its resource type and purity."
                      >
                        <HelpCircle className="h-3 w-3" />
                      </span>
                    </p>
                    <label className="mt-3 inline-flex cursor-pointer items-center gap-1.5 rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-200 hover:border-emerald-500/50 hover:text-emerald-300">
                      {uploadingSlot === 'resources' ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Upload className="h-3.5 w-3.5" />
                      )}
                      Upload Purity JSON
                      <input
                        type="file"
                        accept=".json,application/json"
                        className="hidden"
                        disabled={uploadingSlot !== null}
                        onChange={(e) => void handleResourceLookupUpload(e.target.files?.[0] ?? null)}
                      />
                    </label>
                    {renderFeedback(resourceFeedback)}
                  </div>

                  {/* Target Factory Plan JSON */}
                  <div className="cad-surface rounded-md p-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <FileJson className="h-4 w-4 text-amber-400" />
                        <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Target Factory Plan
                        </h3>
                      </div>
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                          settings?.plan_loaded
                            ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                            : 'border-slate-600/50 bg-slate-700/30 text-slate-400'
                        }`}
                      >
                        {settings?.plan_loaded ? 'Loaded' : 'Not Loaded'}
                      </span>
                    </div>
                    <p className="mt-2 text-xs text-slate-400">
                      {settings?.plan_loaded && settings.plan_name
                        ? `Active plan: ${settings.plan_name}`
                        : 'Upload a target factory and train logistics plan JSON for live gap tracking.'}
                    </p>
                    <label className="mt-3 inline-flex cursor-pointer items-center gap-1.5 rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-200 hover:border-amber-500/50 hover:text-amber-300">
                      {uploadingSlot === 'plan' ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Upload className="h-3.5 w-3.5" />
                      )}
                      Upload Plan JSON
                      <input
                        type="file"
                        accept=".json,application/json"
                        className="hidden"
                        disabled={uploadingSlot !== null}
                        onChange={(e) => void handlePlanUpload(e.target.files?.[0] ?? null)}
                      />
                    </label>
                    {renderFeedback(planFeedback)}
                  </div>
                </div>

                {/* Advanced Row 3: 2-Point Map Coordinate Calibration */}
                <div className="cad-surface rounded-md p-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2">
                      <Compass className="h-4 w-4 text-sky-400" />
                      <div>
                        <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                          Map Coordinate Calibration
                        </h2>
                        <p className="font-mono text-[10px] text-slate-500">
                          Align custom map image corners (0..1) to Satisfactory world meters
                        </p>
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={handleApplyOfficialBounds}
                      className="inline-flex items-center gap-1.5 rounded border border-emerald-500/45 bg-emerald-500/10 px-3 py-1.5 font-mono text-xs text-emerald-200 hover:bg-emerald-500/20"
                    >
                      <Compass className="h-3.5 w-3.5" />
                      Apply Official 1.0/1.2 Map Bounds
                    </button>
                  </div>

                  {renderFeedback(terrainFeedback)}

                  <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
                    {/* Calibration Point 1 */}
                    <div className="space-y-2.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-sky-400">
                        Anchor Point 1 (Top-Left)
                      </div>
                      <div className="grid grid-cols-2 gap-2">
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">Image X (0..1)</span>
                          <input
                            type="number"
                            step="0.01"
                            value={calibration.p1_img.x}
                            onChange={(e) => updateCalibPoint('p1_img', 'x', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">Image Y (0..1)</span>
                          <input
                            type="number"
                            step="0.01"
                            value={calibration.p1_img.y}
                            onChange={(e) => updateCalibPoint('p1_img', 'y', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">World X (meters)</span>
                          <input
                            type="number"
                            step="1"
                            value={calibration.p1_world_m.x}
                            onChange={(e) => updateCalibPoint('p1_world_m', 'x', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">World Y (meters)</span>
                          <input
                            type="number"
                            step="1"
                            value={calibration.p1_world_m.y}
                            onChange={(e) => updateCalibPoint('p1_world_m', 'y', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                      </div>
                    </div>

                    {/* Calibration Point 2 */}
                    <div className="space-y-2.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                      <div className="font-mono text-[10px] uppercase text-emerald-400">
                        Anchor Point 2 (Bottom-Right)
                      </div>
                      <div className="grid grid-cols-2 gap-2">
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">Image X (0..1)</span>
                          <input
                            type="number"
                            step="0.01"
                            value={calibration.p2_img.x}
                            onChange={(e) => updateCalibPoint('p2_img', 'x', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">Image Y (0..1)</span>
                          <input
                            type="number"
                            step="0.01"
                            value={calibration.p2_img.y}
                            onChange={(e) => updateCalibPoint('p2_img', 'y', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">World X (meters)</span>
                          <input
                            type="number"
                            step="1"
                            value={calibration.p2_world_m.x}
                            onChange={(e) => updateCalibPoint('p2_world_m', 'x', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                        <label className="block">
                          <span className="font-mono text-[10px] text-slate-500">World Y (meters)</span>
                          <input
                            type="number"
                            step="1"
                            value={calibration.p2_world_m.y}
                            onChange={(e) => updateCalibPoint('p2_world_m', 'y', e.target.value)}
                            className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                          />
                        </label>
                      </div>
                    </div>
                  </div>
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
