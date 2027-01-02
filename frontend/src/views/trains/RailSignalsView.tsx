import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowUpDown,
  CheckCircle2,
  Factory,
  GitFork,
  Loader2,
  Map as MapIcon,
  MapPin,
  Radio,
  RefreshCw,
  Search,
  TrainFront,
  Wrench,
  X,
} from 'lucide-react';
import {
  api,
  type MapRailTrack,
  type RailDiagnosticsResponse,
  type StationDetail,
  type WorldMapResponse,
} from '../../api/client';
import { useAppStore } from '../../store';
import {
  InferredBadge,
  SeverityBadge,
  formatNumber,
} from '../../components/telemetry';
import {
  StationPill,
  getStationConciseLabel,
  getStationRawName,
} from '../../components/StationPill';
import {
  formatDistanceKm,
  type RailSegmentSummary,
  type RailSignalIssue,
} from './trainUtils';

interface MissingSwitchBranchDetail {
  branch_index: number;
  track_actor_id: string;
  connection_id: string;
  is_forced_default?: boolean;
  is_blocked?: boolean;
  polyline_m?: Array<{ x: number; y: number }>;
  sample_station_names?: string[];
}

interface MissingSwitchControlDetail {
  switch_id: string;
  connection_id: string;
  parent_track_id: string;
  pos_m: { x: number; y: number; z: number };
  region_label?: string | null;
  severity?: 'critical' | 'warning' | 'info' | (string & {});
  nearby_signal_ids?: string[];
  branches?: MissingSwitchBranchDetail[];
  cutoff_station_ids?: string[];
  cutoff_station_names?: string[];
  trapped_train_ids?: string[];
  trapped_train_names?: string[];
  actively_targeting_train_names?: string[];
  starved_factory_ids?: string[];
  starved_factory_names?: string[];
  summary?: string;
}

type RailDiagnosticsWithSwitches = Omit<RailDiagnosticsResponse, 'missing_switch_controls'> & {
  missing_switch_controls?: MissingSwitchControlDetail[];
};

type WorldMapWithSwitches = Omit<WorldMapResponse, 'missing_switch_controls'> & {
  missing_switch_controls?: MissingSwitchControlDetail[];
};

function normalizeSwitchSeverity(
  severity: string | null | undefined,
): 'critical' | 'warning' | 'info' {
  if (severity === 'warning' || severity === 'info') return severity;
  return 'critical';
}

const MISSING_SWITCH_FIX_STEPS: ReadonlyArray<string> = [
  'Delete any rail signal placed directly on the split joint.',
  'Dismantle both branching track segments at the fork.',
  'Rebuild both branching tracks from the parent rail until the yellow switch arrow spawns.',
  'Place Block or Path signals back on the tracks away from the split joint.',
];

type IssueRuleMeta = { label: string; shortLabel: string; description: string };

const ISSUE_RULE_META: Record<string, IssueRuleMeta> = {
  MISSING_PATH_BEFORE_JUNCTION: {
    label: 'Path Signal Before Junction',
    shortLabel: 'Path Before Jct',
    description: 'Junction entrances should use Path Signals to prevent cross-track deadlocks.',
  },
  MISSING_BLOCK_AFTER_JUNCTION: {
    label: 'Block Signal After Junction',
    shortLabel: 'Block After Jct',
    description: 'Junction exits should use Block Signals so trains clear the path reservation promptly.',
  },
  UNPAIRED_TWO_WAY_SIGNAL: {
    label: 'Unpaired Two-Way Signal',
    shortLabel: 'Unpaired 2-Way',
    description: 'Two-way track requires paired opposite-facing signals (mIsBiDirectional).',
  },
  MISSING_STATION_EXIT_SIGNAL: {
    label: 'Missing Station Exit Signal',
    shortLabel: 'Station Exit',
    description: 'Stations should have an exit block signal separating the platform from mainline traffic.',
  },
  UNREACHABLE_STOP: {
    label: 'Unreachable Station Pair',
    shortLabel: 'Unreachable Pair',
    description: 'No valid directed rail path (guarded -> observed) exists between consecutive stops.',
  },
  AMBIGUOUS_STATION_DIRECTION: {
    label: 'Ambiguous Station Heading',
    shortLabel: 'Ambiguous Stn',
    description: 'Station forward orientation could not be unambiguously aligned with connected track.',
  },
  MISSING_RAILROAD_SWITCH_CONTROL: {
    label: 'Missing Railroad Switch',
    shortLabel: 'Missing Switch',
    description: 'Diverging rail split has no switch control arrow, forcing trains onto Branch 0.',
  },
};

const BASE_ISSUE_CODES: ReadonlyArray<string> = [
  'MISSING_PATH_BEFORE_JUNCTION',
  'MISSING_BLOCK_AFTER_JUNCTION',
  'UNPAIRED_TWO_WAY_SIGNAL',
  'MISSING_STATION_EXIT_SIGNAL',
  'UNREACHABLE_STOP',
  'AMBIGUOUS_STATION_DIRECTION',
];

function getIssueRuleMeta(code: string): IssueRuleMeta {
  if (code in ISSUE_RULE_META) {
    return ISSUE_RULE_META[code];
  }
  const readable = code
    .toLowerCase()
    .split('_')
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
  return {
    label: readable || code,
    shortLabel: readable || code,
    description: 'Rail signaling diagnostic rule.',
  };
}

export function RailSignalsView() {
  const dataVersion = useAppStore((s) => s.dataVersion);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setLayerVisibility = useAppStore((s) => s.setLayerVisibility);
  const setHighlightedRoute = useAppStore((s) => s.setHighlightedRoute);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const setActiveView = useAppStore((s) => s.setActiveView);

  const [data, setData] = useState<RailDiagnosticsWithSwitches | null>(null);
  const [missingSwitchControls, setMissingSwitchControls] = useState<
    MissingSwitchControlDetail[]
  >([]);
  const [tracksByActorId, setTracksByActorId] = useState<Map<string, MapRailTrack>>(
    () => new Map(),
  );
  const [stationsById, setStationsById] = useState<Map<string, StationDetail>>(
    () => new Map(),
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Filters for audit findings
  const [selectedCode, setSelectedCode] = useState<string>('ALL');
  const [selectedSeverity, setSelectedSeverity] = useState<'ALL' | 'critical' | 'warning' | 'info'>(
    'ALL',
  );
  const [searchQuery, setSearchQuery] = useState('');

  // Corridor sorting & filtering
  const [corridorSort, setCorridorSort] = useState<'traffic' | 'length' | 'signals'>('traffic');
  const [onlyBidirectional, setOnlyBidirectional] = useState(false);

  const loadDiagnostics = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const [diagRes, mapRes, stationsRes] = await Promise.all([
        api.getRailDiagnostics(signal),
        api.getWorldMap({ hide_legacy: false }, signal).catch(() => null),
        api.listStations(signal).catch(() => null),
      ]);
      if (signal?.aborted) return;
      const diagWithSwitches = diagRes as RailDiagnosticsWithSwitches;
      const mapWithSwitches = mapRes as WorldMapWithSwitches | null;
      setData(diagWithSwitches);
      const switchesFromDiag = diagWithSwitches.missing_switch_controls ?? [];
      const switchesFromMap = mapWithSwitches?.missing_switch_controls ?? [];
      setMissingSwitchControls(
        switchesFromDiag.length > 0 ? switchesFromDiag : switchesFromMap,
      );
      if (mapRes?.rail_tracks) {
        const trackMap = new Map<string, MapRailTrack>();
        for (const trk of mapRes.rail_tracks) {
          trackMap.set(trk.actor_id, trk);
        }
        setTracksByActorId(trackMap);
      }
      if (stationsRes?.stations) {
        const stMap = new Map<string, StationDetail>();
        for (const st of stationsRes.stations) {
          stMap.set(st.station_id, st);
        }
        setStationsById(stMap);
      }
    } catch (err: unknown) {
      if (signal?.aborted) return;
      setError(err instanceof Error ? err.message : 'Unable to load rail signaling diagnostics.');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    loadDiagnostics(ctrl.signal);
    return () => ctrl.abort();
  }, [dataVersion, loadDiagnostics]);

  const issues = data?.issues ?? [];
  const segments = data?.segments ?? [];

  const issueCountsByCode = useMemo(() => {
    const counts: Record<string, number> = {
      MISSING_PATH_BEFORE_JUNCTION: 0,
      MISSING_BLOCK_AFTER_JUNCTION: 0,
      UNPAIRED_TWO_WAY_SIGNAL: 0,
      MISSING_STATION_EXIT_SIGNAL: 0,
      UNREACHABLE_STOP: 0,
      AMBIGUOUS_STATION_DIRECTION: 0,
      MISSING_RAILROAD_SWITCH_CONTROL: 0,
    };
    for (const iss of issues) {
      counts[iss.code] = (counts[iss.code] ?? 0) + 1;
    }
    return counts;
  }, [issues]);

  const visibleIssueCodes = useMemo(() => {
    const codes = [...BASE_ISSUE_CODES];
    for (const iss of issues) {
      if (!codes.includes(iss.code)) {
        codes.push(iss.code);
      }
    }
    return codes;
  }, [issues]);

  const filteredIssues = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return issues.filter((iss) => {
      if (selectedCode !== 'ALL' && iss.code !== selectedCode) return false;
      if (selectedSeverity !== 'ALL' && iss.severity !== selectedSeverity) return false;
      if (q) {
        const st = iss.station_id ? stationsById.get(iss.station_id) : undefined;
        const hay = [
          iss.code,
          iss.title,
          iss.detail,
          iss.actor_id ?? '',
          iss.station_id ?? '',
          iss.train_id ?? '',
          st ? getStationRawName(st) : '',
          st ? getStationConciseLabel(st) : '',
          st?.parent_factory_name ?? '',
        ]
          .join(' ')
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [issues, selectedCode, selectedSeverity, searchQuery, stationsById]);

  const sortedSegments = useMemo(() => {
    const base = onlyBidirectional ? segments.filter((s) => s.is_bidirectional) : [...segments];
    base.sort((a, b) => {
      if (corridorSort === 'traffic') {
        return b.traffic_trains - a.traffic_trains || b.length_m - a.length_m;
      }
      if (corridorSort === 'length') {
        return b.length_m - a.length_m;
      }
      return b.signal_count - a.signal_count;
    });
    return base;
  }, [segments, corridorSort, onlyBidirectional]);

  const maxTraffic = useMemo(
    () => Math.max(1, ...segments.map((s) => s.traffic_trains)),
    [segments],
  );

  const handleShowIssueOnMap = (issue: RailSignalIssue) => {
    setLayerVisibility('railTracks', true);
    setLayerVisibility('railSignals', true);
    setLayerVisibility('stations', true);

    if (issue.pos_m) {
      focusMapOn(
        {
          x: issue.pos_m.x,
          y: issue.pos_m.y,
          zoom: 0.7,
          entityType: 'signal',
          entityId: issue.actor_id ?? issue.station_id ?? issue.train_id ?? null,
          label: issue.title,
        },
        true,
      );
      return;
    }

    if (issue.actor_id) {
      const trk = tracksByActorId.get(issue.actor_id);
      if (trk && trk.points.length > 0) {
        const mid = trk.points[Math.floor(trk.points.length / 2)];
        setHighlightedRoute(
          trk.points.map((p) => ({ x: p.x, y: p.y })),
          issue.title,
        );
        focusMapOn(
          {
            x: mid.x,
            y: mid.y,
            zoom: 0.6,
            entityType: 'signal',
            entityId: issue.actor_id,
            label: issue.title,
          },
          true,
        );
      }
    }
  };

  const handleShowSegmentOnMap = (seg: RailSegmentSummary) => {
    const trk = tracksByActorId.get(seg.actor_id);
    setLayerVisibility('railTracks', true);
    setLayerVisibility('railSignals', true);
    setLayerVisibility('trafficHeatmap', true);
    if (trk && trk.points.length > 0) {
      const mid = trk.points[Math.floor(trk.points.length / 2)];
      setHighlightedRoute(
        trk.points.map((p) => ({ x: p.x, y: p.y })),
        `Corridor ${seg.actor_id.split('.').pop() ?? seg.actor_id} (${seg.traffic_trains} trains)`,
      );
      focusMapOn(
        {
          x: mid.x,
          y: mid.y,
          zoom: 0.55,
          entityType: 'point',
          entityId: seg.actor_id,
          label: `${seg.traffic_trains} trains`,
        },
        true,
      );
    } else {
      setActiveView('map');
    }
  };

  const handleInspectTrain = (trainId: string) => {
    setSelectedTrainId(trainId);
    setActiveView('trains');
  };

  const handleInspectFactory = (factoryId: string) => {
    setSelectedFactoryId(factoryId);
    setActiveView('map');
  };

  const handleLocateMissingSwitch = (sw: MissingSwitchControlDetail) => {
    setLayerVisibility('railTracks', true);
    setLayerVisibility('railSignals', true);
    setLayerVisibility('stations', true);
    focusMapOn(
      {
        x: sw.pos_m.x,
        y: sw.pos_m.y,
        zoom: 0.9,
        entityType: 'signal',
        entityId: sw.switch_id,
        label: sw.region_label
          ? `Missing Switch (${sw.region_label})`
          : 'Missing Railroad Switch',
      },
      true,
    );
  };

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[#080c12] text-slate-100">
      {/* Header */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1e2a3d] bg-[#0b1019] px-5 py-3.5">
        <div className="flex items-center gap-3">
          <div className="flex h-8 w-8 items-center justify-center rounded border border-cyan-500/40 bg-cyan-500/10 text-cyan-300">
            <Radio className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-sm font-bold text-slate-100">
              Rail Signaling Diagnostics & Traffic Corridors
            </h1>
            <p className="font-mono text-[11px] text-slate-400">
              Header-exact guarded-to-observed signal topology, Hermite track lengths, and junction audit rules.
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={() => loadDiagnostics()}
          className="inline-flex items-center gap-1.5 rounded border border-[#1e2a3d] bg-[#0e141f] px-3 py-1.5 font-mono text-xs text-slate-300 hover:border-slate-600 hover:text-slate-100"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh Audit
        </button>
      </header>

      <div className="flex-1 space-y-5 overflow-y-auto p-5">
        {error && (
          <div className="rounded border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
            {error}
          </div>
        )}

        {loading && !data && (
          <div className="flex items-center gap-2 py-10 font-mono text-xs text-slate-400">
            <Loader2 className="h-4 w-4 animate-spin text-cyan-400" /> Loading rail diagnostics...
          </div>
        )}

        {data && (
          <>
            {/* Broken Y-Switches (Missing Switch Control) Prominent Panel */}
            {missingSwitchControls.length > 0 && (
              <section className="rounded-lg border border-rose-500/45 bg-gradient-to-b from-rose-950/35 via-[#140c12] to-[#0b1019] p-4 shadow-lg">
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-rose-500/25 pb-3">
                  <div className="flex items-start gap-2.5">
                    <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded border border-rose-500/50 bg-rose-500/15 text-rose-300">
                      <AlertTriangle className="h-4 w-4" />
                    </div>
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="font-mono text-xs font-bold uppercase tracking-wider text-rose-100">
                          Broken Y-Switches (Missing Switch Control)
                        </h2>
                        <span className="cad-num rounded border border-rose-500/50 bg-rose-500/20 px-1.5 py-0.5 font-mono text-[10px] font-bold text-rose-200">
                          {missingSwitchControls.length}{' '}
                          {missingSwitchControls.length === 1 ? 'fault' : 'faults'}
                        </span>
                      </div>
                      <p className="mt-0.5 text-xs text-rose-100/75">
                        Diverging rail splits without a switch arrow lock trains onto Branch 0 and cut off downstream stations on Branch 1+.
                      </p>
                    </div>
                  </div>
                </div>

                <div className="mt-3.5 space-y-3">
                  {missingSwitchControls.map((sw) => {
                    const severity = normalizeSwitchSeverity(sw.severity);
                    const nearbySignals = sw.nearby_signal_ids ?? [];
                    const branches = sw.branches ?? [];
                    const forcedBranches = branches.filter((b) => b.is_forced_default);
                    const blockedBranches = branches.filter((b) => b.is_blocked);
                    const forcedStations = Array.from(
                      new Set(forcedBranches.flatMap((b) => b.sample_station_names ?? [])),
                    );
                    const blockedStations =
                      (sw.cutoff_station_names ?? []).length > 0
                        ? (sw.cutoff_station_names ?? [])
                        : Array.from(
                            new Set(blockedBranches.flatMap((b) => b.sample_station_names ?? [])),
                          );
                    const trappedTrainNames = sw.trapped_train_names ?? [];
                    const trappedTrainIds = sw.trapped_train_ids ?? [];
                    const targetingOnlyNames = (sw.actively_targeting_train_names ?? []).filter(
                      (name) => !trappedTrainNames.includes(name),
                    );
                    const starvedFactoryNames = sw.starved_factory_names ?? [];
                    const starvedFactoryIds = sw.starved_factory_ids ?? [];

                    return (
                      <div
                        key={sw.switch_id}
                        className="rounded-md border border-rose-500/35 bg-[#0c111a]/90 p-3.5"
                      >
                        <div className="flex flex-wrap items-start justify-between gap-3">
                          <div className="min-w-0 flex-1 space-y-1.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <SeverityBadge severity={severity} />
                              {sw.region_label && (
                                <span className="inline-flex items-center gap-1 rounded border border-slate-600/70 bg-slate-800/80 px-2 py-0.5 font-mono text-[10px] font-medium text-slate-200">
                                  <MapPin className="h-2.5 w-2.5 text-rose-300" />
                                  {sw.region_label}
                                </span>
                              )}
                              <span className="cad-num rounded border border-[#243349] bg-[#0e1522] px-2 py-0.5 font-mono text-[10px] text-slate-300">
                                ({Math.round(sw.pos_m.x)}, {Math.round(sw.pos_m.y)})
                              </span>
                              {nearbySignals.length > 0 && (
                                <span className="rounded border border-amber-500/50 bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-amber-200">
                                  Signal on split joint
                                </span>
                              )}
                            </div>

                            {sw.summary && (
                              <p className="text-xs leading-relaxed text-slate-200">{sw.summary}</p>
                            )}
                          </div>

                          <button
                            type="button"
                            onClick={() => handleLocateMissingSwitch(sw)}
                            className="inline-flex shrink-0 items-center gap-1.5 rounded border border-rose-400/55 bg-rose-500/20 px-3 py-1.5 font-mono text-xs font-semibold text-rose-100 transition hover:bg-rose-500/30"
                          >
                            <MapIcon className="h-3.5 w-3.5" />
                            Locate on Map
                          </button>
                        </div>

                        {/* Branch 0 (Forced) vs Branch 1+ (Blocked) */}
                        <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
                          <div className="rounded border border-amber-500/35 bg-amber-950/20 px-2.5 py-2">
                            <div className="flex items-center gap-2 font-mono text-[11px] font-semibold text-amber-200">
                              <span className="h-1.5 w-4 shrink-0 rounded-full bg-amber-500" />
                              <span>Branch 0 (Forced)</span>
                            </div>
                            <div className="mt-1 font-mono text-[11px] text-amber-100/85">
                              {forcedStations.length > 0
                                ? `-> ${forcedStations.join(', ')}`
                                : 'All trains are forced down this default lane.'}
                            </div>
                          </div>

                          <div className="rounded border border-rose-500/40 bg-rose-950/25 px-2.5 py-2">
                            <div className="flex items-center gap-2 font-mono text-[11px] font-semibold text-rose-200">
                              <span className="w-4 shrink-0 border-t-2 border-dashed border-rose-500" />
                              <span>
                                Branch 1+ (Blocked
                                {blockedStations.length > 0
                                  ? `: -> ${blockedStations.slice(0, 3).join(', ')}${
                                      blockedStations.length > 3
                                        ? ` +${blockedStations.length - 3}`
                                        : ''
                                    }`
                                  : ''}
                                )
                              </span>
                            </div>
                            <div className="mt-1 font-mono text-[11px] text-rose-100/85">
                              {blockedStations.length > 0
                                ? `Cut-off stations: ${blockedStations.join(', ')}`
                                : 'Diverging track is unreachable without a switch arrow.'}
                            </div>
                          </div>
                        </div>

                        {/* Trapped trains & starved factories pills */}
                        {(trappedTrainNames.length > 0 ||
                          targetingOnlyNames.length > 0 ||
                          starvedFactoryNames.length > 0) && (
                          <div className="mt-3 flex flex-wrap items-center gap-4 border-t border-[#1c2638] pt-2.5">
                            {(trappedTrainNames.length > 0 || targetingOnlyNames.length > 0) && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
                                  Trapped Trains:
                                </span>
                                {trappedTrainNames.map((trainName, idx) => {
                                  const trainId = trappedTrainIds[idx];
                                  if (trainId) {
                                    return (
                                      <button
                                        key={`${sw.switch_id}-tr-${trainId}`}
                                        type="button"
                                        onClick={() => handleInspectTrain(trainId)}
                                        className="inline-flex items-center gap-1 rounded border border-amber-500/45 bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-amber-100 transition hover:bg-amber-500/25"
                                      >
                                        <TrainFront className="h-3 w-3 text-amber-300" />
                                        {trainName}
                                      </button>
                                    );
                                  }
                                  return (
                                    <span
                                      key={`${sw.switch_id}-tr-${trainName}-${idx}`}
                                      className="inline-flex items-center gap-1 rounded border border-amber-500/45 bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-amber-100"
                                    >
                                      <TrainFront className="h-3 w-3 text-amber-300" />
                                      {trainName}
                                    </span>
                                  );
                                })}
                                {targetingOnlyNames.map((trainName) => (
                                  <span
                                    key={`${sw.switch_id}-tgt-${trainName}`}
                                    className="inline-flex items-center gap-1 rounded border border-amber-500/35 bg-amber-500/10 px-2 py-0.5 font-mono text-[10px] text-amber-200"
                                  >
                                    <TrainFront className="h-3 w-3 text-amber-300" />
                                    {trainName}
                                  </span>
                                ))}
                              </div>
                            )}

                            {starvedFactoryNames.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
                                  Starved Factories:
                                </span>
                                {starvedFactoryNames.map((facName, idx) => {
                                  const facId = starvedFactoryIds[idx];
                                  if (facId) {
                                    return (
                                      <button
                                        key={`${sw.switch_id}-fac-${facId}`}
                                        type="button"
                                        onClick={() => handleInspectFactory(facId)}
                                        className="inline-flex items-center gap-1 rounded border border-rose-500/45 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-rose-100 transition hover:bg-rose-500/25"
                                      >
                                        <Factory className="h-3 w-3 text-rose-300" />
                                        {facName}
                                      </button>
                                    );
                                  }
                                  return (
                                    <span
                                      key={`${sw.switch_id}-fac-${facName}-${idx}`}
                                      className="inline-flex items-center gap-1 rounded border border-rose-500/45 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-rose-100"
                                    >
                                      <Factory className="h-3 w-3 text-rose-300" />
                                      {facName}
                                    </span>
                                  );
                                })}
                              </div>
                            )}
                          </div>
                        )}

                        {/* Concise 4-step plain-English fix checklist */}
                        <div className="mt-3 rounded border border-[#223047] bg-[#090e17] px-3 py-2.5">
                          <div className="flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider text-amber-300">
                            <Wrench className="h-3 w-3" />
                            <span>4-Step In-Game Fix Checklist</span>
                          </div>
                          <ol className="mt-1.5 grid grid-cols-1 gap-1.5 text-xs text-slate-300 md:grid-cols-2">
                            {MISSING_SWITCH_FIX_STEPS.map((step, stepIdx) => (
                              <li key={`${sw.switch_id}-step-${stepIdx}`} className="flex items-start gap-2">
                                <span className="cad-num mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-amber-500/45 bg-amber-500/15 font-mono text-[10px] font-bold text-amber-200">
                                  {stepIdx + 1}
                                </span>
                                <span className="leading-snug">{step}</span>
                              </li>
                            ))}
                          </ol>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            {/* Signal & Network Telemetry Strip */}
            <section className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
              <div className="cad-surface rounded p-3">
                <div className="font-mono text-[10px] uppercase text-slate-400">Block Signals</div>
                <div className="cad-num mt-1 text-xl font-bold text-emerald-300">
                  {formatNumber(data.block_signals, 0)}
                </div>
                <div className="font-mono text-[10px] text-slate-500">Build_RailroadBlockSignal_C</div>
              </div>

              <div className="cad-surface rounded p-3">
                <div className="font-mono text-[10px] uppercase text-slate-400">Path Signals</div>
                <div className="cad-num mt-1 text-xl font-bold text-cyan-300">
                  {formatNumber(data.path_signals, 0)}
                </div>
                <div className="font-mono text-[10px] text-slate-500">Build_RailroadPathSignal_C</div>
              </div>

              <div className="cad-surface rounded p-3">
                <div className="font-mono text-[10px] uppercase text-slate-400">
                  Bi-Directional Pairs
                </div>
                <div className="cad-num mt-1 text-xl font-bold text-indigo-300">
                  {formatNumber(data.bidirectional_pairs, 0)}
                </div>
                <div className="font-mono text-[10px] text-slate-500">mIsBiDirectional paired</div>
              </div>

              <div className="cad-surface rounded p-3">
                <div className="font-mono text-[10px] uppercase text-slate-400">Total Rail Track</div>
                <div className="cad-num mt-1 text-xl font-bold text-slate-100">
                  {formatDistanceKm(data.total_length_m)}
                </div>
                <div className="cad-num text-[10px] text-slate-500">
                  {formatNumber(data.total_tracks, 0)} spline segments
                </div>
              </div>

              <div className="cad-surface rounded p-3">
                <div className="font-mono text-[10px] uppercase text-slate-400">Train Stations</div>
                <div className="cad-num mt-1 text-xl font-bold text-amber-300">
                  {formatNumber(data.stations_count, 0)}
                </div>
                <div className="font-mono text-[10px] text-slate-500">Directed station nodes</div>
              </div>

              <div className="cad-surface rounded p-3">
                <div className="font-mono text-[10px] uppercase text-slate-400">Audit Findings</div>
                <div
                  className={`cad-num mt-1 text-xl font-bold ${
                    issues.some((i) => i.severity === 'critical')
                      ? 'text-rose-300'
                      : issues.length > 0
                        ? 'text-amber-300'
                        : 'text-emerald-300'
                  }`}
                >
                  {formatNumber(issues.length, 0)}
                </div>
                <div className="cad-num text-[10px] text-slate-500">
                  {issues.filter((i) => i.severity === 'critical').length} crit /{' '}
                  {issues.filter((i) => i.severity === 'warning').length} warn
                </div>
              </div>
            </section>

            {/* Rule Category Summary Grid */}
            <section
              className={`grid grid-cols-2 gap-2.5 lg:grid-cols-3 ${
                visibleIssueCodes.length > 6 ? 'xl:grid-cols-7' : 'xl:grid-cols-6'
              }`}
            >
              {visibleIssueCodes.map((code) => {
                const meta = getIssueRuleMeta(code);
                const count = issueCountsByCode[code] ?? 0;
                const active = selectedCode === code;
                return (
                  <button
                    key={code}
                    type="button"
                    onClick={() => setSelectedCode(active ? 'ALL' : code)}
                    title={meta.description}
                    className={`rounded border p-2.5 text-left transition ${
                      active
                        ? 'border-amber-500/60 bg-amber-500/15'
                        : 'border-[#1e2a3d] bg-[#0b1019] hover:border-[#2c3e59]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="truncate font-mono text-[10px] uppercase text-slate-300">
                        {meta.shortLabel}
                      </span>
                      <span
                        className={`cad-num rounded px-1.5 py-0.5 text-[11px] font-bold ${
                          count > 0
                            ? 'bg-amber-500/20 text-amber-300'
                            : 'bg-emerald-500/15 text-emerald-300'
                        }`}
                      >
                        {count}
                      </span>
                    </div>
                    <div className="mt-1 line-clamp-2 text-[10px] leading-snug text-slate-500">
                      {meta.description}
                    </div>
                  </button>
                );
              })}
            </section>

            {/* Two-column main content: Audit Findings + Heaviest Traffic Corridors */}
            <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
              {/* Audit Findings */}
              <section className="flex flex-col rounded border border-[#1e2a3d] bg-[#0b1019] xl:col-span-7">
                <div className="space-y-2.5 border-b border-[#1e2a3d] p-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <AlertTriangle className="h-4 w-4 text-amber-400" />
                      <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-100">
                        Signaling Audit Findings ({filteredIssues.length}/{issues.length})
                      </h2>
                    </div>

                    <div className="flex items-center gap-1 font-mono text-[10px]">
                      {(['ALL', 'critical', 'warning', 'info'] as const).map((sev) => (
                        <button
                          key={sev}
                          type="button"
                          onClick={() => setSelectedSeverity(sev)}
                          className={`rounded border px-2 py-0.5 uppercase transition ${
                            selectedSeverity === sev
                              ? 'border-amber-500/60 bg-amber-500/20 text-amber-200'
                              : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                          }`}
                        >
                          {sev}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <div className="relative min-w-[200px] flex-1">
                      <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                      <input
                        type="text"
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        placeholder="Filter findings by rule, actor, station, train..."
                        className="w-full rounded border border-[#1e2a3d] bg-[#0e141f] py-1.5 pl-8 pr-7 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-amber-500/50 focus:outline-none"
                      />
                      {searchQuery && (
                        <button
                          type="button"
                          onClick={() => setSearchQuery('')}
                          className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                    {selectedCode !== 'ALL' && (
                      <button
                        type="button"
                        onClick={() => setSelectedCode('ALL')}
                        className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-2 py-1 font-mono text-[10px] text-amber-200"
                      >
                        {getIssueRuleMeta(selectedCode).shortLabel}
                        <X className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                </div>

                <div className="max-h-[560px] divide-y divide-[#172234] overflow-y-auto">
                  {filteredIssues.length === 0 ? (
                    <div className="flex flex-col items-center justify-center gap-2 p-8 text-center">
                      <CheckCircle2 className="h-6 w-6 text-emerald-400" />
                      <p className="font-mono text-xs text-slate-300">
                        {issues.length === 0
                          ? 'All rail signaling audit checks passed.'
                          : 'No findings match your active filters.'}
                      </p>
                    </div>
                  ) : (
                    filteredIssues.map((iss, idx) => {
                      const canMap = Boolean(
                        iss.pos_m || (iss.actor_id && tracksByActorId.has(iss.actor_id)),
                      );
                      const resolvedStation = iss.station_id
                        ? stationsById.get(iss.station_id)
                        : undefined;
                      return (
                        <div key={`${iss.code}-${idx}`} className="space-y-2 p-3.5">
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="min-w-0 flex-1 space-y-1">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <SeverityBadge severity={iss.severity} />
                                <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                                  {iss.code}
                                </span>
                                {iss.inferred && <InferredBadge />}
                              </div>
                              <h3 className="text-xs font-semibold text-slate-100">{iss.title}</h3>
                              {iss.station_id && (
                                <div className="pt-0.5">
                                  <StationPill
                                    station={
                                      resolvedStation ?? {
                                        station_id: iss.station_id,
                                        name: iss.station_id,
                                      }
                                    }
                                    size="sm"
                                  />
                                </div>
                              )}
                              <p className="text-xs leading-relaxed text-slate-300">{iss.detail}</p>
                            </div>

                            <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                              {iss.train_id && (
                                <button
                                  type="button"
                                  onClick={() => handleInspectTrain(iss.train_id!)}
                                  className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-2 py-1 font-mono text-[11px] text-amber-200 hover:bg-amber-500/25"
                                >
                                  <TrainFront className="h-3 w-3" />
                                  Train
                                </button>
                              )}
                              <button
                                type="button"
                                disabled={!canMap}
                                onClick={() => handleShowIssueOnMap(iss)}
                                className="inline-flex items-center gap-1 rounded border border-sky-500/45 bg-sky-500/15 px-2.5 py-1 font-mono text-[11px] text-sky-200 hover:bg-sky-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                              >
                                <MapIcon className="h-3 w-3" />
                                Show on Map
                              </button>
                            </div>
                          </div>

                          <div className="flex flex-wrap items-center gap-3 font-mono text-[10px] text-slate-500">
                            {iss.pos_m && (
                              <span className="cad-num">
                                Coords: {Math.round(iss.pos_m.x)}, {Math.round(iss.pos_m.y)},{' '}
                                {Math.round(iss.pos_m.z)}m
                              </span>
                            )}
                            {iss.actor_id && (
                              <span className="truncate" title={iss.actor_id}>
                                Actor: {iss.actor_id.split('.').pop()}
                              </span>
                            )}
                            {iss.station_id && <span>Station: {iss.station_id}</span>}
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              </section>

              {/* Heaviest Traffic Corridors */}
              <section className="flex flex-col rounded border border-[#1e2a3d] bg-[#0b1019] xl:col-span-5">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1e2a3d] p-3.5">
                  <div className="flex items-center gap-2">
                    <Activity className="h-4 w-4 text-cyan-400" />
                    <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-slate-100">
                      Heaviest Traffic Corridors ({sortedSegments.length})
                    </h2>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                    <button
                      type="button"
                      onClick={() => setOnlyBidirectional((v) => !v)}
                      className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 transition ${
                        onlyBidirectional
                          ? 'border-indigo-500/60 bg-indigo-500/20 text-indigo-200'
                          : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      <GitFork className="h-3 w-3" />
                      Bi-Dir Only
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        setCorridorSort((prev) =>
                          prev === 'traffic' ? 'length' : prev === 'length' ? 'signals' : 'traffic',
                        )
                      }
                      className="inline-flex items-center gap-1 rounded border border-[#1e2a3d] bg-[#0e141f] px-2 py-0.5 text-slate-300 hover:border-slate-600"
                    >
                      <ArrowUpDown className="h-3 w-3" />
                      Sort: {corridorSort}
                    </button>
                  </div>
                </div>

                <div className="max-h-[560px] divide-y divide-[#172234] overflow-y-auto">
                  {sortedSegments.length === 0 ? (
                    <div className="p-8 text-center font-mono text-xs text-slate-500">
                      No rail traffic segments available.
                    </div>
                  ) : (
                    sortedSegments.slice(0, 60).map((seg, idx) => {
                      const pct = Math.min(100, (seg.traffic_trains / maxTraffic) * 100);
                      const shortActor = seg.actor_id.split('.').pop() ?? seg.actor_id;
                      const hasTrackGeom = tracksByActorId.has(seg.actor_id);
                      return (
                        <div key={seg.actor_id} className="space-y-1.5 px-3.5 py-2.5">
                          <div className="flex items-center justify-between gap-2">
                            <div className="min-w-0 flex-1">
                              <div className="flex items-center gap-2">
                                <span className="cad-num text-[10px] text-slate-500">#{idx + 1}</span>
                                <span
                                  className="truncate font-mono text-xs font-medium text-slate-100"
                                  title={seg.actor_id}
                                >
                                  {shortActor}
                                </span>
                                {seg.is_bidirectional && (
                                  <span className="rounded border border-indigo-500/40 bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[9px] uppercase text-indigo-300">
                                    Bi-Dir
                                  </span>
                                )}
                              </div>
                              <div className="mt-0.5 flex items-center gap-3 font-mono text-[10px] text-slate-400">
                                <span className="cad-num">{formatNumber(seg.length_m, 1)} m</span>
                                <span className="cad-num">
                                  {seg.signal_count} {seg.signal_count === 1 ? 'signal' : 'signals'}
                                </span>
                              </div>
                            </div>

                            <div className="flex shrink-0 items-center gap-2">
                              <span className="cad-num rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 text-xs font-semibold text-cyan-200">
                                {seg.traffic_trains} {seg.traffic_trains === 1 ? 'train' : 'trains'}
                              </span>
                              <button
                                type="button"
                                onClick={() => handleShowSegmentOnMap(seg)}
                                title={
                                  hasTrackGeom
                                    ? 'Highlight corridor segment on World Map'
                                    : 'Open World Map with traffic heatmap'
                                }
                                className="inline-flex items-center gap-1 rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 font-mono text-[10px] text-sky-200 hover:bg-sky-500/20"
                              >
                                <MapIcon className="h-3 w-3" />
                                Show on Map
                              </button>
                            </div>
                          </div>

                          <div className="h-1.5 w-full overflow-hidden rounded bg-slate-800">
                            <div
                              className={`h-full rounded ${
                                pct >= 80
                                  ? 'bg-rose-400'
                                  : pct >= 45
                                    ? 'bg-amber-400'
                                    : 'bg-cyan-400'
                              }`}
                              style={{ width: `${Math.max(4, pct)}%` }}
                            />
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              </section>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
