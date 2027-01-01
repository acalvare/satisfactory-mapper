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

  // Local X-API-Key (browser localStorage only)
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
      apiKeyInput.trim() ? 'API key stored in browser localStorage.' : 'API key cleared.',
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
        message: `Custom terrain backdrop uploaded (${res.image_url}). Adjust 2-point calibration and save below.`,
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
        message: (err as Error).message || 'Failed to upload factory-plan.v1.json',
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
                System Settings, Asset Uploads &amp; Dedicated Server API
              </h1>
              <p className="font-mono text-[11px] text-slate-400">
                Save watcher status, local API authentication, custom catalog/terrain/plan files, and server controls
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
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

            {/* Row 1: Save Watcher Status + Local API Key */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {/* Save Watcher & Analysis */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center gap-2">
                  <HardDrive className="h-4 w-4 text-sky-400" />
                  <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                    Read-Only Save Watcher &amp; Clustering
                  </h2>
                </div>

                <div className="mt-3 space-y-3">
                  <div>
                    <div className="flex items-center justify-between font-mono text-[10px] uppercase text-slate-500">
                      <span>Watched Save Directory (Read-Only)</span>
                      <span className="text-emerald-400">RO Copy Only</span>
                    </div>
                    <div className="mt-1 rounded border border-[#1e2a3d] bg-[#070b11] px-3 py-2 font-mono text-xs text-slate-300 break-all">
                      {settings?.save_dir || '(not configured)'}
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <label className="block">
                      <span className="font-mono text-[10px] uppercase text-slate-400">
                        Poll Interval (sec)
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
                    <label className="block">
                      <span className="font-mono text-[10px] uppercase text-slate-400">
                        Belt Cut Threshold (m)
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

                  <label className="flex items-center gap-2 text-xs text-slate-300">
                    <input
                      type="checkbox"
                      checked={hideLegacyDefault}
                      onChange={(e) => setHideLegacyDefault(e.target.checked)}
                      className="rounded border-[#2c3e59] bg-[#0a1019] text-sky-500"
                    />
                    <span>Enable &quot;Hide Legacy&quot; filter by default</span>
                  </label>
                </div>
              </div>

              {/* Local API Key (X-API-Key header stored in browser localStorage) */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <KeyRound className="h-4 w-4 text-amber-400" />
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      Local Mapper API Key (X-API-Key)
                    </h2>
                  </div>
                  <span
                    className={`rounded border px-2 py-0.5 font-mono text-[10px] uppercase ${
                      apiKeyRequired
                        ? 'border-amber-500/45 bg-amber-500/15 text-amber-300'
                        : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                    }`}
                  >
                    {apiKeyRequired ? 'Required by Server' : 'Optional (Local)'}
                  </span>
                </div>

                <p className="mt-2 text-xs text-slate-400">
                  Sent as the <code className="font-mono text-sky-300">X-API-Key</code> header on
                  API requests when <code className="font-mono text-slate-300">MAPPER_API_KEY</code>{' '}
                  is enabled on the backend. Stored locally in your browser{' '}
                  <code className="font-mono text-slate-300">localStorage</code> only.
                </p>

                <div className="mt-3 flex items-center gap-2">
                  <div className="relative flex-1">
                    <input
                      type={showApiKey ? 'text' : 'password'}
                      value={apiKeyInput}
                      onChange={(e) => setApiKeyInput(e.target.value)}
                      placeholder="Enter MAPPER_API_KEY..."
                      className="w-full rounded border border-[#243349] bg-[#0a1019] py-1.5 pl-3 pr-9 font-mono text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500/60 focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => setShowApiKey((v) => !v)}
                      className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
                      aria-label={showApiKey ? 'Hide API key' : 'Show API key'}
                    >
                      {showApiKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                    </button>
                  </div>
                  <button
                    type="button"
                    onClick={handleSaveApiKey}
                    className="rounded border border-sky-500/45 bg-sky-500/15 px-3 py-1.5 font-mono text-xs text-sky-200 hover:bg-sky-500/25"
                  >
                    Store Key
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setApiKeyInput('');
                      setStoredApiKey('');
                      setApiKeySavedMsg('API key cleared from localStorage.');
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
            </div>

            {/* Row 2: Custom Data, Item Icons & Asset Uploads */}
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {/* Satisfactory Item Icons Cache */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Sparkles className="h-4 w-4 text-cyan-400" />
                    <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      Satisfactory Item Icons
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
                  Cache official Satisfactory item sprites for compact circular factory tokens on the
                  2D world map. Unraid persists downloaded icons in{' '}
                  <code className="font-mono text-slate-300">/data/item-icons/</code>.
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
                      : 'Download Satisfactory Item Icons'}
                  </button>
                </div>
                {renderFeedback(iconsFeedback)}
              </div>

              {/* Custom Docs.json */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <FileJson className="h-4 w-4 text-sky-400" />
                    <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      Docs.json (en-US.json)
                    </h3>
                  </div>
                  <span
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                      settings?.docs_override_active
                        ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                        : 'border-slate-600/50 bg-slate-700/30 text-slate-400'
                    }`}
                  >
                    {settings?.docs_override_active ? 'Custom Active' : 'Bundled 1.2.6'}
                  </span>
                </div>
                <p className="mt-2 text-xs text-slate-400">
                  Override the bundled Satisfactory 1.2.6 item, stack size, recipe, and power
                  catalog with a fresh <code className="font-mono text-slate-300">Docs/en-US.json</code>.
                </p>
                <label className="mt-3 inline-flex cursor-pointer items-center gap-1.5 rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-200 hover:border-sky-500/50 hover:text-sky-300">
                  {uploadingSlot === 'docs' ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Upload className="h-3.5 w-3.5" />
                  )}
                  Upload en-US.json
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

              {/* Resource Node Purity Lookup JSON */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Database className="h-4 w-4 text-emerald-400" />
                    <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      Resource Purity Lookup
                    </h3>
                  </div>
                  <span className="cad-num rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                    {settings?.resource_lookup_count ?? 0} entries
                  </span>
                </div>
                <p className="mt-2 text-xs text-slate-400">
                  Upload a JSON mapping <code className="font-mono text-slate-300">InstanceName</code>{' '}
                  to resource type and purity for untapped resource nodes.
                </p>
                <label className="mt-3 inline-flex cursor-pointer items-center gap-1.5 rounded border border-[#243349] bg-[#0a1019] px-3 py-1.5 font-mono text-xs text-slate-200 hover:border-emerald-500/50 hover:text-emerald-300">
                  {uploadingSlot === 'resources' ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Upload className="h-3.5 w-3.5" />
                  )}
                  Upload Purity Lookup JSON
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

              {/* Factory Plan JSON */}
              <div className="cad-surface rounded-md p-4">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <FileJson className="h-4 w-4 text-amber-400" />
                    <h3 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      factory-plan.v1.json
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
                    : 'Upload your Phase 4 factory and train logistics plan JSON for live gap analysis.'}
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

            {/* Row 3: Custom Terrain Backdrop PNG + 2-Point Coordinate Calibration */}
            <div className="cad-surface rounded-md p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <ImageIcon className="h-4 w-4 text-sky-400" />
                  <div>
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      Terrain Backdrop PNG &amp; 2-Point Coordinate Calibration
                    </h2>
                    <p className="font-mono text-[10px] text-slate-500">
                      Map normalized image coordinates (0..1) to Satisfactory world coordinates (meters, Unreal cm / 100)
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={handleApplyOfficialBounds}
                    className="inline-flex items-center gap-1.5 rounded border border-emerald-500/45 bg-emerald-500/10 px-3 py-1.5 font-mono text-xs text-emerald-200 hover:bg-emerald-500/20"
                  >
                    <Compass className="h-3.5 w-3.5" />
                    Apply Official 1.0/1.2 Map Bounds
                  </button>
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
                    Upload Terrain PNG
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

              <div className="mt-3 rounded border border-[#1e2a3d] bg-[#0a1019] px-3 py-2 text-xs text-slate-400">
                <span className="font-mono text-[11px] font-semibold text-sky-300">Tip:</span>{' '}
                Run{' '}
                <code className="font-mono text-[11px] text-slate-200">
                  python3 scripts/fetch_wiki_map.py --out data/docker-dev/terrain_map.png
                </code>{' '}
                to download the official high-resolution Satisfactory wiki terrain map into your
                local data directory (auto-discovered with official 1.0/1.2 bounds on load), or
                upload a custom PNG, JPEG, or WebP above.
              </div>

              {renderFeedback(terrainFeedback)}

              <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
                <div className="space-y-3 rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                  <div className="font-mono text-[10px] uppercase text-slate-400">
                    Backdrop Display
                  </div>
                  <div className="font-mono text-[11px] text-slate-400 break-all">
                    Source:{' '}
                    <span className={calibration.image_url ? 'text-sky-300' : 'text-emerald-300'}>
                      {calibration.image_url ?? 'Built-in Biome Map (MASSAGE-2(A-B)b)'}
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
                    <span>Enable terrain backdrop layer</span>
                  </label>
                  <label className="block">
                    <div className="flex justify-between font-mono text-[10px] text-slate-400">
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
                      className="mt-1 w-full accent-sky-400"
                    />
                  </label>
                </div>

                {/* Calibration Point 1 */}
                <div className="space-y-2.5 rounded border border-[#1e2a3d] bg-[#0a1019] p-3">
                  <div className="font-mono text-[10px] uppercase text-sky-400">
                    Anchor Point 1 (Top-Left / Ref A)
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
                      <span className="font-mono text-[10px] text-slate-500">World X (m)</span>
                      <input
                        type="number"
                        step="1"
                        value={calibration.p1_world_m.x}
                        onChange={(e) => updateCalibPoint('p1_world_m', 'x', e.target.value)}
                        className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                      />
                    </label>
                    <label className="block">
                      <span className="font-mono text-[10px] text-slate-500">World Y (m)</span>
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
                    Anchor Point 2 (Bottom-Right / Ref B)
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
                      <span className="font-mono text-[10px] text-slate-500">World X (m)</span>
                      <input
                        type="number"
                        step="1"
                        value={calibration.p2_world_m.x}
                        onChange={(e) => updateCalibPoint('p2_world_m', 'x', e.target.value)}
                        className="cad-num mt-0.5 w-full rounded border border-[#243349] bg-[#070b11] px-2 py-1 font-mono text-xs text-slate-100"
                      />
                    </label>
                    <label className="block">
                      <span className="font-mono text-[10px] text-slate-500">World Y (m)</span>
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

            {/* Row 4: Dedicated Server HTTPS API Panel */}
            <div className="cad-surface rounded-md p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <Server className="h-4 w-4 text-sky-400" />
                  <div>
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-200">
                      Dedicated Server HTTPS API
                    </h2>
                    <p className="font-mono text-[10px] text-slate-500">
                      Read-only server telemetry plus explicit user-confirmed SaveGame trigger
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
                  <span className="font-semibold">Application Token Security:</span> The Dedicated
                  Server API token (generated via{' '}
                  <code className="font-mono text-cyan-300">server.GenerateAPIToken</code>) is
                  configured strictly via server environment variable (
                  <code className="font-mono text-cyan-300">SERVER_API_TOKEN</code>) or mounted
                  secret file on the backend host. It is never stored in the browser or in SQLite.{' '}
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
                        ? 'Configured on backend'
                        : 'Not set in backend env/secret'}
                    </strong>
                  </span>
                </div>
              </div>

              {/* Endpoint & Pinned Fingerprint Inputs */}
              <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2">
                <label className="block">
                  <span className="font-mono text-[10px] uppercase text-slate-400">
                    Dedicated Server HTTPS URL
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
                    Pinned TLS Certificate SHA-256 Fingerprint
                  </span>
                  <input
                    type="text"
                    value={serverTlsFingerprint}
                    onChange={(e) => setServerTlsFingerprint(e.target.value)}
                    placeholder="AA:BB:CC:... (pinned on first verified connect)"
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

              {/* Explicit User-Confirmed Trigger Server Save */}
              <div className="mt-4 rounded border border-amber-500/35 bg-amber-500/5 p-3.5">
                <div className="flex items-center gap-2 font-mono text-xs font-semibold uppercase tracking-wider text-amber-300">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  Manual Server Save Trigger (Requires Explicit Confirmation)
                </div>
                <p className="mt-1 text-xs text-slate-400">
                  Creates a fresh snapshot of the server&apos;s current live world state (does not
                  apply staged patches; use Patch Review to export and upload patched saves).
                  Instructs the Dedicated Server HTTPS API to execute{' '}
                  <code className="font-mono text-slate-300">SaveGame</code> with a brand-new save
                  name. Never called automatically.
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
                    <span>I confirm writing a new save file on the live Dedicated Server</span>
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
                    Trigger Server Save
                  </button>
                </div>

                {renderFeedback(serverSaveFeedback)}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
