import type { Schemas, StationDetail, TrainDetail } from '../../api/client';
import type { StagedPatchOperation } from '../../store/slices/trainsSlice';

export type TrainDiagnostic = Schemas['TrainDiagnostic'];
export type TrainVehicleSlot = Schemas['TrainVehicleSlot'];
export type TimetableStopDetail = Schemas['TimetableStopDetail'];
export type DockingRuleSetSchema = Schemas['DockingRuleSetSchema'];
export type StopBayAlignment = Schemas['StopBayAlignment'];
export type SlotBayMatch = Schemas['SlotBayMatch'];
export type CarCapacityDetail = Schemas['CarCapacityDetail'];
export type PlatformBayDetail = Schemas['PlatformBayDetail'];
export type PatchDiffItem = Schemas['PatchDiffItem'];
export type RailSignalIssue = Schemas['RailSignalIssue'];
export type RailSegmentSummary = Schemas['RailSegmentSummary'];

export const FG_NONE_DESCRIPTOR = '/Script/FactoryGame.FGNoneDescriptor';
export const MAX_TIMETABLE_STOPS = 100;

export interface CatalogItemOption {
  item_class: string;
  display_name: string;
  form?: string;
  color?: string;
}

export function isNoneDescriptor(descriptor: string): boolean {
  const lower = descriptor.trim().toLowerCase();
  return (
    lower === FG_NONE_DESCRIPTOR.toLowerCase() ||
    lower === 'fgnonedescriptor' ||
    lower.endsWith('.fgnonedescriptor')
  );
}

export function classifyFilterList(
  descriptors: string[] | undefined,
): 'all' | 'none' | 'specific' {
  if (!descriptors || descriptors.length === 0) return 'all';
  if (descriptors.some(isNoneDescriptor)) return 'none';
  return 'specific';
}

export function shortItemLabel(
  descriptor: string,
  itemLookup: Map<string, CatalogItemOption>,
): string {
  if (isNoneDescriptor(descriptor)) return 'None (FGNoneDescriptor)';
  const direct = itemLookup.get(descriptor);
  if (direct) return direct.display_name;

  // Match class suffix after dot (e.g. /Game/.../Desc_SteelIngot.Desc_SteelIngot_C)
  const dotPart = descriptor.includes('.') ? descriptor.split('.').pop() ?? descriptor : descriptor;
  const byClass = itemLookup.get(dotPart);
  if (byClass) return byClass.display_name;

  // Clean fallback readable label
  return dotPart
    .replace(/^Desc_/, '')
    .replace(/_C$/, '')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/_/g, ' ');
}

export function formatDistanceKm(meters: number | null | undefined): string {
  if (meters === null || meters === undefined || Number.isNaN(meters)) return '0.00 km';
  return `${(meters / 1000).toFixed(2)} km`;
}

export function formatDurationSec(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '0s';
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const mins = Math.floor(total / 60);
  const remSec = total % 60;
  if (mins < 60) return remSec > 0 ? `${mins}m ${remSec}s` : `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remMin = mins % 60;
  return `${hrs}h ${remMin}m`;
}

export function computeThroughputMargin(capacities: CarCapacityDetail[] | undefined): {
  worstMarginPct: number | null;
  totalMaxThroughput: number;
  totalDemand: number;
  hasShortfall: boolean;
} {
  if (!capacities || capacities.length === 0) {
    return {
      worstMarginPct: null,
      totalMaxThroughput: 0,
      totalDemand: 0,
      hasShortfall: false,
    };
  }
  let totalMax = 0;
  let totalDemand = 0;
  let worstMargin: number | null = null;
  let hasShortfall = false;

  for (const cap of capacities) {
    totalMax += cap.max_throughput_per_min;
    if (cap.estimated_demand_per_min !== null && cap.estimated_demand_per_min !== undefined && cap.estimated_demand_per_min > 0) {
      totalDemand += cap.estimated_demand_per_min;
      const marginPct = ((cap.max_throughput_per_min - cap.estimated_demand_per_min) / cap.estimated_demand_per_min) * 100;
      if (worstMargin === null || marginPct < worstMargin) {
        worstMargin = marginPct;
      }
      if (cap.max_throughput_per_min < cap.estimated_demand_per_min) {
        hasShortfall = true;
      }
    }
  }

  return {
    worstMarginPct: worstMargin,
    totalMaxThroughput: totalMax,
    totalDemand,
    hasShortfall,
  };
}

export function buildTrainRoutePolyline(
  detail: TrainDetail,
  stationsById: Map<string, StationDetail>,
): Array<{ x: number; y: number }> {
  if (detail.route_polyline && detail.route_polyline.length >= 2) {
    return detail.route_polyline.map((pt) => ({ x: pt.x, y: pt.y }));
  }
  const pts: Array<{ x: number; y: number }> = [];
  for (const stop of detail.stops ?? []) {
    const st = stationsById.get(stop.station_id);
    if (st) {
      pts.push({ x: st.pos_m.x, y: st.pos_m.y });
    }
  }
  if (pts.length >= 2) {
    pts.push({ ...pts[0] });
  }
  return pts;
}

export function describeStagedOp(op: StagedPatchOperation): {
  badge: string;
  title: string;
  detail: string;
} {
  switch (op.op) {
    case 'set_timetable':
      return {
        badge: 'TIMETABLE',
        title: `Update timetable (${op.stops.length} stops)`,
        detail: `Train ${op.train_id}`,
      };
    case 'clone_timetable':
      return {
        badge: 'CLONE',
        title: `Clone timetable to ${op.target_train_id}`,
        detail: `Source: ${op.source_train_id}`,
      };
    case 'flip_platform_mode':
      return {
        badge: 'PLATFORM',
        title: `Flip platform to ${op.target_is_load_mode ? 'LOAD' : 'UNLOAD'}`,
        detail: op.platform_actor_id,
      };
    case 'rename_train':
      return {
        badge: 'RENAME TRAIN',
        title: `Rename train to "${op.new_name}"`,
        detail: op.train_id,
      };
    case 'rename_station':
      return {
        badge: 'RENAME STATION',
        title: `Rename station to "${op.new_name}"`,
        detail: op.station_id,
      };
    case 'set_self_driving':
      return {
        badge: 'SELF-DRIVING',
        title: `Set self-driving ${op.enabled ? 'ON' : 'OFF'}`,
        detail: op.train_id,
      };
  }
}

export function buildDefaultExportName(prefix = 'patched'): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}`;
  return `${prefix}_${stamp}`;
}

export function formatDiffValue(val: unknown): string {
  if (val === null || val === undefined) return 'null';
  if (typeof val === 'boolean') return val ? 'true' : 'false';
  if (typeof val === 'number') return String(val);
  if (typeof val === 'string') return val;
  if (Array.isArray(val)) {
    if (val.length === 0) return '[] (All)';
    return val
      .map((item) => {
        if (typeof item === 'string') {
          if (isNoneDescriptor(item)) return 'None (FGNoneDescriptor)';
          return item.includes('.') ? item.split('.').pop() ?? item : item;
        }
        return JSON.stringify(item);
      })
      .join(', ');
  }
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}
