import type { MouseEvent } from 'react';
import { AlertTriangle, Factory } from 'lucide-react';
import type {
  PhysicalStationDirection,
  StationBayChip,
  StationSemanticFields,
  StationVisitingTrain,
} from '../api/client';
import { useAppStore } from '../store';

export interface StationPillData extends StationSemanticFields {
  station_id?: string;
  name?: string;
  station_name?: string;
  is_docked?: boolean;
  platform_count?: number;
  platforms?: Array<{
    bay_index: number;
    platform_kind: 'freight' | 'fluid' | 'empty';
    is_load_mode?: boolean | null;
    is_orientation_reversed?: boolean;
    fill_pct?: number;
    inventory?: Array<{ item_class: string; display_name: string }>;
  }>;
  serving_train_ids?: string[];
  serving_train_names?: string[];
}

export interface DirectionVisualStyle {
  tag: 'IN' | 'OUT' | 'MIXED' | 'EMPTY';
  longLabel: string;
  badgeClass: string;
  hex: string;
  bgRgba: string;
  borderRgba: string;
}

export const DIRECTION_STYLES: Record<PhysicalStationDirection, DirectionVisualStyle> = {
  import: {
    tag: 'IN',
    longLabel: 'Import (UNLOAD)',
    badgeClass: 'border-sky-500/45 bg-sky-500/15 text-sky-300',
    hex: '#38bdf8',
    bgRgba: 'rgba(14, 165, 233, 0.2)',
    borderRgba: 'rgba(56, 189, 248, 0.75)',
  },
  export: {
    tag: 'OUT',
    longLabel: 'Export (LOAD)',
    badgeClass: 'border-emerald-500/45 bg-emerald-500/15 text-emerald-300',
    hex: '#10b981',
    bgRgba: 'rgba(16, 185, 129, 0.2)',
    borderRgba: 'rgba(16, 185, 129, 0.75)',
  },
  mixed: {
    tag: 'MIXED',
    longLabel: 'Mixed (LOAD + UNLOAD)',
    badgeClass: 'border-amber-500/45 bg-amber-500/15 text-amber-300',
    hex: '#f59e0b',
    bgRgba: 'rgba(245, 158, 11, 0.2)',
    borderRgba: 'rgba(245, 158, 11, 0.75)',
  },
  empty: {
    tag: 'EMPTY',
    longLabel: 'Empty / No Active Bays',
    badgeClass: 'border-slate-600/50 bg-slate-800/70 text-slate-400',
    hex: '#94a3b8',
    bgRgba: 'rgba(100, 116, 139, 0.2)',
    borderRgba: 'rgba(148, 163, 184, 0.65)',
  },
};

export function getStationRawName(station: StationPillData): string {
  const raw = station.raw_name?.trim();
  if (raw) return raw;
  const fallback = station.name?.trim() || station.station_name?.trim() || station.station_id;
  return fallback || 'Unknown Station';
}

export function getStationBayStrip(station: StationPillData): StationBayChip[] {
  if (station.bay_strip && station.bay_strip.length > 0) {
    return station.bay_strip;
  }
  if (!station.platforms || station.platforms.length === 0) {
    return [];
  }
  return station.platforms.map((plat) => {
    const primary = plat.inventory?.[0];
    const mode: StationBayChip['mode'] =
      plat.platform_kind === 'empty'
        ? 'empty'
        : plat.is_load_mode
          ? 'load'
          : 'unload';
    return {
      bay_index: plat.bay_index,
      kind: plat.platform_kind,
      mode,
      item_class: primary?.item_class ?? null,
      item_name: primary?.display_name ?? null,
      fill_pct: plat.fill_pct ?? 0,
      is_reversed: plat.is_orientation_reversed,
    };
  });
}

export function getStationDirection(station: StationPillData): PhysicalStationDirection {
  if (station.physical_direction) {
    return station.physical_direction;
  }
  const bays = getStationBayStrip(station);
  let hasLoad = false;
  let hasUnload = false;
  for (const bay of bays) {
    if (bay.mode === 'load') hasLoad = true;
    else if (bay.mode === 'unload') hasUnload = true;
  }
  if (hasLoad && hasUnload) return 'mixed';
  if (hasLoad) return 'export';
  if (hasUnload) return 'import';
  return 'empty';
}

export function getStationConciseLabel(station: StationPillData): string {
  const explicit = station.concise_label?.trim();
  if (explicit) return explicit;

  const bays = getStationBayStrip(station);
  const counts = new Map<string, number>();
  for (const bay of bays) {
    if (bay.kind === 'empty' || !bay.item_name) continue;
    counts.set(bay.item_name, (counts.get(bay.item_name) ?? 0) + 1);
  }
  if (counts.size > 0) {
    const parts = Array.from(counts.entries())
      .slice(0, 3)
      .map(([name, cnt]) => (cnt > 1 ? `${name} x${cnt}` : name));
    if (counts.size > 3) {
      parts.push(`+${counts.size - 3}`);
    }
    return parts.join(', ');
  }
  return getStationRawName(station);
}

export function getStationVisitingTrains(station: StationPillData): StationVisitingTrain[] {
  if (station.visiting_trains && station.visiting_trains.length > 0) {
    return station.visiting_trains;
  }
  const ids = station.serving_train_ids ?? [];
  const names = station.serving_train_names ?? [];
  return ids.map((id, idx) => ({
    train_id: id,
    train_name: names[idx] ?? id,
  }));
}

export function getDirectionStyle(dir: PhysicalStationDirection): DirectionVisualStyle {
  return DIRECTION_STYLES[dir] ?? DIRECTION_STYLES.empty;
}

export function formatCanvasStationLabel(
  station: StationPillData,
  showRawStationNames: boolean,
): string {
  const rawName = getStationRawName(station);
  if (showRawStationNames) return rawName;

  const dir = getStationDirection(station);
  const tag = DIRECTION_STYLES[dir].tag;
  const concise = getStationConciseLabel(station);
  const upper = concise.toUpperCase();
  if (
    upper.startsWith('IN:') ||
    upper.startsWith('OUT:') ||
    upper.startsWith('MIXED:') ||
    upper.startsWith('EMPTY:')
  ) {
    return concise;
  }
  return `${tag}: ${concise}`;
}

export function StationBayStripChips({
  bays,
  size = 'md',
}: {
  bays: StationBayChip[];
  size?: 'sm' | 'md';
}) {
  if (bays.length === 0) return null;
  const boxSize = size === 'sm' ? 'h-2.5 w-2.5' : 'h-3 w-3';

  return (
    <span className="inline-flex shrink-0 items-center gap-0.5" aria-label="Station bay strip">
      {bays.map((bay) => {
        const isFluid = bay.kind === 'fluid';
        const isEmpty = bay.kind === 'empty' || bay.mode === 'empty';
        const colorClass = isEmpty
          ? 'border-slate-600/80 bg-transparent'
          : bay.mode === 'load'
            ? 'border-emerald-400/80 bg-emerald-500/80'
            : 'border-sky-400/80 bg-sky-500/80';
        const fluidRing = isFluid ? 'ring-1 ring-cyan-300 ring-offset-1 ring-offset-[#0b1019]' : '';
        const modeLabel = isEmpty ? 'EMPTY' : bay.mode.toUpperCase();
        const itemText = bay.item_name ?? (isEmpty ? 'Empty Spacer' : 'No Cargo');
        const tip = `Bay ${bay.bay_index}: ${modeLabel} (${bay.kind}), ${itemText}, ${Math.round(
          bay.fill_pct ?? 0,
        )}% fill${bay.is_reversed ? ' [REV]' : ''}`;

        return (
          <span
            key={`bay-${bay.bay_index}`}
            title={tip}
            className={`inline-block rounded-[2px] border ${boxSize} ${colorClass} ${fluidRing}`}
          />
        );
      })}
    </span>
  );
}

export interface StationPillProps {
  station: StationPillData;
  size?: 'sm' | 'md';
  showBayStrip?: boolean;
  showRawSubtitle?: boolean;
  overrideLabel?: string;
  disableFactoryJump?: boolean;
  onFactoryClick?: (factoryId: string) => void;
  className?: string;
}

export function StationPill({
  station,
  size = 'md',
  showBayStrip = true,
  showRawSubtitle = false,
  overrideLabel,
  disableFactoryJump = false,
  onFactoryClick,
  className = '',
}: StationPillProps) {
  const showRawStationNames = useAppStore((s) => s.showRawStationNames);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setAlertDrawerOpen = useAppStore((s) => s.setAlertDrawerOpen);
  const setActiveView = useAppStore((s) => s.setActiveView);

  const rawName = getStationRawName(station);
  const dir = getStationDirection(station);
  const dirStyle = getDirectionStyle(dir);
  const bays = getStationBayStrip(station);
  const concise = getStationConciseLabel(station);
  const parentFactoryId = station.parent_factory_id ?? null;
  const parentFactoryName = station.parent_factory_name ?? null;
  const mismatch = Boolean(station.direction_mismatch);

  const tooltipLines = [`Raw in-game name: ${rawName}`];
  if (parentFactoryName) {
    tooltipLines.push(`Parent factory: ${parentFactoryName}`);
  }
  tooltipLines.push(`Physical direction: ${dirStyle.longLabel}`);
  if (mismatch) {
    tooltipLines.push(
      'Direction mismatch: physical platform mode (mIsInLoadMode) disagrees with arrow hint in station name.',
    );
  }
  const pillTooltip = tooltipLines.join('\n');

  const handleFactoryJump = (e: MouseEvent) => {
    e.stopPropagation();
    if (!parentFactoryId || disableFactoryJump) return;
    if (onFactoryClick) {
      onFactoryClick(parentFactoryId);
      return;
    }
    setAlertDrawerOpen(false);
    setSelectedFactoryId(parentFactoryId);
    setActiveView('map');
  };

  const isSm = size === 'sm';

  return (
    <div
      className={`inline-flex max-w-full flex-col gap-0.5 ${className}`}
      title={pillTooltip}
    >
      <div className="inline-flex min-w-0 flex-wrap items-center gap-1.5">
        {/* Physical direction badge */}
        <span
          className={`inline-flex shrink-0 items-center gap-1 rounded border font-mono font-bold uppercase tracking-wide ${
            isSm ? 'px-1 py-0.2 text-[9px]' : 'px-1.5 py-0.5 text-[10px]'
          } ${dirStyle.badgeClass}`}
          title={`Physical direction from mIsInLoadMode: ${dirStyle.longLabel}`}
        >
          {dirStyle.tag}
          {mismatch && (
            <AlertTriangle
              className={`${isSm ? 'h-2.5 w-2.5' : 'h-3 w-3'} text-amber-300`}
              aria-label="Direction mismatch warning"
            />
          )}
        </span>

        {/* Station label: raw name when toggle ON, else clickable parent factory + concise bay summary */}
        {overrideLabel ? (
          <span
            className={`truncate font-medium text-amber-200 ${isSm ? 'text-[11px]' : 'text-xs'}`}
          >
            {overrideLabel}
          </span>
        ) : showRawStationNames ? (
          <span
            className={`truncate font-mono text-slate-100 ${isSm ? 'text-[11px]' : 'text-xs font-medium'}`}
          >
            {rawName}
          </span>
        ) : (
          <span className="inline-flex min-w-0 items-center gap-1 truncate">
            {parentFactoryName && (
              <>
                {parentFactoryId && !disableFactoryJump ? (
                  <button
                    type="button"
                    onClick={handleFactoryJump}
                    className={`inline-flex shrink-0 items-center gap-1 rounded bg-amber-500/10 px-1 py-0.2 font-medium text-amber-200 transition hover:bg-amber-500/20 hover:text-amber-100 hover:underline ${
                      isSm ? 'text-[10px]' : 'text-[11px]'
                    }`}
                    title={`Inspect parent factory: ${parentFactoryName}`}
                  >
                    <Factory className={isSm ? 'h-2.5 w-2.5' : 'h-3 w-3'} />
                    <span className="max-w-[140px] truncate">{parentFactoryName}</span>
                  </button>
                ) : (
                  <span
                    className={`inline-flex shrink-0 items-center gap-1 rounded bg-slate-800/80 px-1 py-0.2 font-medium text-slate-300 ${
                      isSm ? 'text-[10px]' : 'text-[11px]'
                    }`}
                  >
                    <Factory className={isSm ? 'h-2.5 w-2.5 text-amber-400/80' : 'h-3 w-3 text-amber-400/80'} />
                    <span className="max-w-[140px] truncate">{parentFactoryName}</span>
                  </span>
                )}
                <span className="text-slate-600">/</span>
              </>
            )}
            <span
              className={`truncate text-slate-100 ${isSm ? 'text-[11px] font-medium' : 'text-xs font-semibold'}`}
            >
              {concise}
            </span>
          </span>
        )}

        {/* Compact visual bay strip */}
        {showBayStrip && bays.length > 0 && (
          <StationBayStripChips bays={bays} size={size} />
        )}
      </div>

      {/* Optional muted raw in-game name subtitle */}
      {showRawSubtitle && !showRawStationNames && rawName !== concise && (
        <div
          className={`truncate font-mono text-slate-500 ${isSm ? 'text-[9px]' : 'text-[10px]'}`}
          title={`Raw in-game name: ${rawName}`}
        >
          {rawName}
        </div>
      )}
    </div>
  );
}
