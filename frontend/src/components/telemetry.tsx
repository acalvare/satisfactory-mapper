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
