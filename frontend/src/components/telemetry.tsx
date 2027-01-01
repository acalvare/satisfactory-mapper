import type { ReactNode } from 'react';
import { Sparkles } from 'lucide-react';

export type HealthTone = 'healthy' | 'amber' | 'crimson' | 'slate';

export interface StatusStyle {
  tone: HealthTone;
  label: string;
  hex: string;
  fillHex: string;
  badgeClass: string;
  dotClass: string;
}

const STATUS_MAP: Record<string, StatusStyle> = {
  healthy: {
    tone: 'healthy',
    label: 'Healthy',
    hex: '#10b981',
    fillHex: 'rgba(16, 185, 129, 0.16)',
    badgeClass: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
    dotClass: 'bg-emerald-400',
  },
  back_pressured: {
    tone: 'amber',
    label: 'Back-Pressured',
    hex: '#f59e0b',
    fillHex: 'rgba(245, 158, 11, 0.18)',
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
    dotClass: 'bg-amber-400',
  },
  degraded: {
    tone: 'amber',
    label: 'Degraded',
    hex: '#f59e0b',
    fillHex: 'rgba(245, 158, 11, 0.16)',
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
    dotClass: 'bg-amber-400',
  },
  warning: {
    tone: 'amber',
    label: 'Warning',
    hex: '#f59e0b',
    fillHex: 'rgba(245, 158, 11, 0.16)',
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
    dotClass: 'bg-amber-400',
  },
  starving: {
    tone: 'crimson',
    label: 'Starving',
    hex: '#f43f5e',
    fillHex: 'rgba(244, 63, 94, 0.18)',
    badgeClass: 'bg-rose-500/15 text-rose-300 border-rose-500/40',
    dotClass: 'bg-rose-400',
  },
  critical: {
    tone: 'crimson',
    label: 'Critical',
    hex: '#f43f5e',
    fillHex: 'rgba(244, 63, 94, 0.2)',
    badgeClass: 'bg-rose-500/15 text-rose-300 border-rose-500/40',
    dotClass: 'bg-rose-500',
  },
  standby: {
    tone: 'slate',
    label: 'Standby',
    hex: '#64748b',
    fillHex: 'rgba(100, 116, 139, 0.16)',
    badgeClass: 'bg-slate-600/20 text-slate-300 border-slate-500/40',
    dotClass: 'bg-slate-400',
  },
  idle: {
    tone: 'slate',
    label: 'Idle',
    hex: '#64748b',
    fillHex: 'rgba(100, 116, 139, 0.16)',
    badgeClass: 'bg-slate-600/20 text-slate-300 border-slate-500/40',
    dotClass: 'bg-slate-400',
  },
  no_recipe: {
    tone: 'slate',
    label: 'No Recipe',
    hex: '#64748b',
    fillHex: 'rgba(100, 116, 139, 0.16)',
    badgeClass: 'bg-slate-600/20 text-slate-300 border-slate-500/40',
    dotClass: 'bg-slate-400',
  },
  unpowered: {
    tone: 'slate',
    label: 'Unpowered',
    hex: '#94a3b8',
    fillHex: 'rgba(148, 163, 184, 0.16)',
    badgeClass: 'bg-slate-700/30 text-slate-200 border-slate-500/50',
    dotClass: 'bg-slate-300',
  },
};

export type EfficiencyBandKey =
  | 'eff_100'
  | 'eff_95_99'
  | 'eff_80_94'
  | 'eff_50_79'
  | 'eff_under_50'
  | 'offline'
  | 'back_pressured'
  | 'legacy';

export interface EfficiencyBandStyle {
  key: EfficiencyBandKey;
  label: string;
  shortLabel: string;
  hex: string;
  fillHex: string;
  hoverFillHex: string;
  dashed: boolean;
  badgeClass: string;
  dotClass: string;
}

export const LEGACY_EFFICIENCY_BAND: EfficiencyBandStyle = {
  key: 'legacy',
  label: 'Legacy',
  shortLabel: 'Legacy',
  hex: '#64748b',
  fillHex: 'rgba(100, 116, 139, 0.14)',
  hoverFillHex: 'rgba(100, 116, 139, 0.26)',
  dashed: true,
  badgeClass: 'bg-slate-600/20 text-slate-300 border-slate-500/45 border-dashed',
  dotClass: 'bg-slate-400',
};

export const EFFICIENCY_BANDS: ReadonlyArray<EfficiencyBandStyle> = [
  {
    key: 'eff_100',
    label: '100%',
    shortLabel: '100%',
    hex: '#10b981',
    fillHex: 'rgba(16, 185, 129, 0.18)',
    hoverFillHex: 'rgba(16, 185, 129, 0.30)',
    dashed: false,
    badgeClass: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/45',
    dotClass: 'bg-emerald-400',
  },
  {
    key: 'eff_95_99',
    label: '95 to 99%',
    shortLabel: '95-99%',
    hex: '#84cc16',
    fillHex: 'rgba(132, 204, 22, 0.18)',
    hoverFillHex: 'rgba(132, 204, 22, 0.30)',
    dashed: false,
    badgeClass: 'bg-lime-500/15 text-lime-300 border-lime-500/45',
    dotClass: 'bg-lime-400',
  },
  {
    key: 'eff_80_94',
    label: '80 to 94%',
    shortLabel: '80-94%',
    hex: '#eab308',
    fillHex: 'rgba(234, 179, 8, 0.18)',
    hoverFillHex: 'rgba(234, 179, 8, 0.30)',
    dashed: false,
    badgeClass: 'bg-yellow-500/15 text-yellow-300 border-yellow-500/45',
    dotClass: 'bg-yellow-400',
  },
  {
    key: 'eff_50_79',
    label: '50 to 79%',
    shortLabel: '50-79%',
    hex: '#f59e0b',
    fillHex: 'rgba(245, 158, 11, 0.18)',
    hoverFillHex: 'rgba(245, 158, 11, 0.30)',
    dashed: false,
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/45',
    dotClass: 'bg-amber-400',
  },
  {
    key: 'eff_under_50',
    label: '1 to 49%',
    shortLabel: '<50%',
    hex: '#ea580c',
    fillHex: 'rgba(234, 88, 12, 0.18)',
    hoverFillHex: 'rgba(234, 88, 12, 0.30)',
    dashed: false,
    badgeClass: 'bg-orange-600/20 text-orange-300 border-orange-500/50',
    dotClass: 'bg-orange-500',
  },
  {
    key: 'offline',
    label: '0% / Offline',
    shortLabel: '0%',
    hex: '#dc2626',
    fillHex: 'rgba(220, 38, 38, 0.20)',
    hoverFillHex: 'rgba(220, 38, 38, 0.32)',
    dashed: false,
    badgeClass: 'bg-red-600/20 text-red-300 border-red-500/55',
    dotClass: 'bg-red-500',
  },
  {
    key: 'back_pressured',
    label: 'Full / Backed Up',
    shortLabel: 'Full',
    hex: '#38bdf8',
    fillHex: 'rgba(56, 189, 248, 0.16)',
    hoverFillHex: 'rgba(56, 189, 248, 0.28)',
    dashed: true,
    badgeClass: 'bg-sky-500/15 text-sky-300 border-sky-500/45 border-dashed',
    dotClass: 'bg-sky-400',
  },
];

const EFFICIENCY_BAND_BY_KEY: Record<EfficiencyBandKey, EfficiencyBandStyle> = {
  eff_100: EFFICIENCY_BANDS[0],
  eff_95_99: EFFICIENCY_BANDS[1],
  eff_80_94: EFFICIENCY_BANDS[2],
  eff_50_79: EFFICIENCY_BANDS[3],
  eff_under_50: EFFICIENCY_BANDS[4],
  offline: EFFICIENCY_BANDS[5],
  back_pressured: EFFICIENCY_BANDS[6],
  legacy: LEGACY_EFFICIENCY_BAND,
};

export function getEfficiencyBandStyle(
  avgEfficiencyPct: number,
  healthStatus?: string | null,
  isLegacy?: boolean,
): EfficiencyBandStyle {
  if (isLegacy === true) {
    return EFFICIENCY_BAND_BY_KEY.legacy;
  }
  if (healthStatus === 'back_pressured') {
    return EFFICIENCY_BAND_BY_KEY.back_pressured;
  }
  if (healthStatus === 'unpowered') {
    return { ...EFFICIENCY_BAND_BY_KEY.offline, dashed: true };
  }
  if (!Number.isFinite(avgEfficiencyPct) || avgEfficiencyPct <= 0.05) {
    return EFFICIENCY_BAND_BY_KEY.offline;
  }
  if (avgEfficiencyPct >= 99.5) {
    return EFFICIENCY_BAND_BY_KEY.eff_100;
  }
  if (avgEfficiencyPct >= 95.0) {
    return EFFICIENCY_BAND_BY_KEY.eff_95_99;
  }
  if (avgEfficiencyPct >= 80.0) {
    return EFFICIENCY_BAND_BY_KEY.eff_80_94;
  }
  if (avgEfficiencyPct >= 50.0) {
    return EFFICIENCY_BAND_BY_KEY.eff_50_79;
  }
  return EFFICIENCY_BAND_BY_KEY.eff_under_50;
}

export function getHealthStyle(status: string | undefined | null): StatusStyle {
  if (!status) return STATUS_MAP.idle;
  return STATUS_MAP[status] ?? STATUS_MAP.idle;
}

export function HealthBadge({
  status,
  compact = false,
}: {
  status: string;
  compact?: boolean;
}) {
  const style = getHealthStyle(status);
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded border font-mono uppercase tracking-wider ${
        compact ? 'px-1.5 py-0.5 text-[10px]' : 'px-2 py-0.5 text-[11px]'
      } ${style.badgeClass}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${style.dotClass}`} />
      {style.label}
    </span>
  );
}

export function InferredBadge({
  label = 'inferred',
  title = 'Derived from save telemetry rather than a directly saved runtime flag.',
}: {
  label?: string;
  title?: string;
}) {
  return (
    <span className="cad-badge-inferred" title={title}>
      <Sparkles className="h-2.5 w-2.5 shrink-0" />
      <span>{label}</span>
    </span>
  );
}

export function LegacyBadge() {
  return (
    <span
      className="cad-badge-legacy"
      title="Marked as a legacy factory and excluded when Hide Legacy is enabled."
    >
      legacy
    </span>
  );
}

export function SeverityBadge({
  severity,
  children,
}: {
  severity: 'critical' | 'warning' | 'info';
  children?: ReactNode;
}) {
  const cls =
    severity === 'critical'
      ? 'bg-rose-500/15 text-rose-300 border-rose-500/45'
      : severity === 'warning'
        ? 'bg-amber-500/15 text-amber-300 border-amber-500/45'
        : 'bg-sky-500/15 text-sky-300 border-sky-500/40';
  return (
    <span
      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider ${cls}`}
    >
      {children ?? severity}
    </span>
  );
}

export function formatNumber(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '0';
  if (Math.abs(value) >= 10000) {
    return value.toLocaleString(undefined, { maximumFractionDigits: 0 });
  }
  return value.toLocaleString(undefined, {
    minimumFractionDigits: 0,
    maximumFractionDigits: digits,
  });
}

export function formatRate(value: number | null | undefined, unit = 'items/min'): string {
  const unitShort = unit === 'm3/min' ? 'm3/m' : '/m';
  return `${formatNumber(value, 1)}${unitShort}`;
}

export function formatMw(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '0 MW';
  if (Math.abs(value) >= 1000) {
    return `${(value / 1000).toFixed(2)} GW`;
  }
  return `${formatNumber(value, 1)} MW`;
}

export function formatRelativeAge(isoTimestamp: string | null | undefined, nowMs = Date.now()): string {
  if (!isoTimestamp) return 'no snapshot';
  const parsed = Date.parse(isoTimestamp);
  if (Number.isNaN(parsed)) return isoTimestamp;
  const diffSec = Math.max(0, Math.floor((nowMs - parsed) / 1000));
  if (diffSec < 10) return 'just now';
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 48) return `${diffHr}h ${diffMin % 60}m ago`;
  const diffDays = Math.floor(diffHr / 24);
  return `${diffDays}d ago`;
}

export function formatPlayDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return '0h';
  const hours = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  return `${hours}h ${mins}m`;
}
