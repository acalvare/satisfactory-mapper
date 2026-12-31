import * as THREE from 'three';
import type { components } from '../../types/api';

export type BuildingInstance3D = components['schemas']['BuildingInstance3D'];
export type SplineFlow3D = components['schemas']['SplineFlow3D'];
export type SplineControlPoint3D = components['schemas']['SplineControlPoint3D'];
export type LiftFlow3D = components['schemas']['LiftFlow3D'];
export type FloorLevel3D = components['schemas']['FloorLevel3D'];
export type ItemColorLegend = components['schemas']['ItemColorLegend'];
export type FactoryLayout3D = components['schemas']['FactoryLayout3D'];
export type FactoryDetail = components['schemas']['FactoryDetail'];
export type MachineDetail = components['schemas']['MachineDetail'];

export interface HealthColorSpec {
  key: string;
  label: string;
  hex: string;
  inferred?: boolean;
}

export const HEALTH_3D_COLORS: Record<string, HealthColorSpec> = {
  healthy: { key: 'healthy', label: 'Healthy', hex: '#10b981' },
  back_pressured: { key: 'back_pressured', label: 'Back-Pressured', hex: '#f59e0b' },
  degraded: { key: 'degraded', label: 'Degraded', hex: '#f59e0b' },
  starving: { key: 'starving', label: 'Starving', hex: '#f43f5e' },
  standby: { key: 'standby', label: 'Standby', hex: '#64748b' },
  no_recipe: { key: 'no_recipe', label: 'No Recipe', hex: '#475569' },
  unpowered: { key: 'unpowered', label: 'Unpowered', hex: '#9ca3af', inferred: true },
};

export interface CategoryColorSpec {
  key: string;
  label: string;
  hex: string;
}

export const CATEGORY_3D_COLORS: Record<string, CategoryColorSpec> = {
  manufacturer: { key: 'manufacturer', label: 'Production', hex: '#38bdf8' },
  variable_manufacturer: { key: 'variable_manufacturer', label: 'Quantum / Variable', hex: '#a855f7' },
  generator: { key: 'generator', label: 'Power Generator', hex: '#f59e0b' },
  extractor: { key: 'extractor', label: 'Extractor / Miner', hex: '#10b981' },
  storage: { key: 'storage', label: 'Storage / Buffer', hex: '#eab308' },
  train_station: { key: 'train_station', label: 'Train Station', hex: '#f97316' },
  train_platform: { key: 'train_platform', label: 'Freight Platform', hex: '#fb923c' },
  splitter_merger: { key: 'splitter_merger', label: 'Splitter / Merger', hex: '#94a3b8' },
  sink: { key: 'sink', label: 'AWESOME Sink', hex: '#ec4899' },
  pipe: { key: 'pipe', label: 'Pipeline Fitting', hex: '#0ea5e9' },
  power_storage: { key: 'power_storage', label: 'Power Storage', hex: '#22d3ee' },
  power_booster: { key: 'power_booster', label: 'Alien Augmenter', hex: '#c084fc' },
  power_switch: { key: 'power_switch', label: 'Power Switch', hex: '#facc15' },
  drone_station: { key: 'drone_station', label: 'Drone Port', hex: '#2dd4bf' },
  vehicle_station: { key: 'vehicle_station', label: 'Truck Station', hex: '#fbbf24' },
  portal: { key: 'portal', label: 'Portal', hex: '#e879f9' },
  radar: { key: 'radar', label: 'Radar Tower', hex: '#60a5fa' },
  space_elevator: { key: 'space_elevator', label: 'Space Elevator', hex: '#f43f5e' },
};

export function getHealth3DHex(status: string): string {
  return HEALTH_3D_COLORS[status]?.hex ?? '#64748b';
}

export function getCategory3DHex(category: string): string {
  return CATEGORY_3D_COLORS[category]?.hex ?? '#64748b';
}

export type BuildingSilhouette = 'box' | 'cylinder' | 'compact';

export function getBuildingSilhouette(instance: BuildingInstance3D): BuildingSilhouette {
  const cls = instance.building_class.toLowerCase();
  const cat = instance.category.toLowerCase();
  if (
    cls.includes('tank') ||
    cls.includes('buffer') ||
    cls.includes('powerstorage') ||
    cls.includes('waterpump') ||
    cls.includes('pipelinepump') ||
    cls.includes('fracking')
  ) {
    return 'cylinder';
  }
  if (
    cat === 'splitter_merger' ||
    cat === 'power_switch' ||
    cat === 'pipe' ||
    cat === 'rail_signal'
  ) {
    return 'compact';
  }
  return 'box';
}

/**
 * Evaluates a multi-segment cubic Hermite spline in Three.js Y-up space.
 * Each segment uses p0, p1, m0 = cp0.leave_tangent_m, m1 = cp1.arrive_tangent_m.
 */
export class CubicHermitePathCurve extends THREE.Curve<THREE.Vector3> {
  private readonly points: SplineControlPoint3D[];
  private readonly segmentCount: number;

  constructor(controlPoints: SplineControlPoint3D[]) {
    super();
    this.points = controlPoints;
    this.segmentCount = Math.max(0, controlPoints.length - 1);
  }

  getPoint(t: number, optionalTarget = new THREE.Vector3()): THREE.Vector3 {
    if (this.points.length === 0) {
      return optionalTarget.set(0, 0, 0);
    }
    if (this.points.length === 1) {
      const p = this.points[0].pos_m;
      return optionalTarget.set(p[0], p[1], p[2]);
    }

    const clampedT = Math.max(0, Math.min(1, t));
    const scaled = clampedT * this.segmentCount;
    const segIdx = Math.min(this.segmentCount - 1, Math.floor(scaled));
    const u = clampedT >= 1 ? 1 : scaled - segIdx;

    const cp0 = this.points[segIdx];
    const cp1 = this.points[segIdx + 1];

    const u2 = u * u;
    const u3 = u2 * u;

    const h00 = 2 * u3 - 3 * u2 + 1;
    const h10 = u3 - 2 * u2 + u;
    const h01 = -2 * u3 + 3 * u2;
    const h11 = u3 - u2;

    const p0 = cp0.pos_m;
    const p1 = cp1.pos_m;
    const m0 = cp0.leave_tangent_m;
    const m1 = cp1.arrive_tangent_m;

    // Guard against huge unscaled tangents (some saves store large tangent magnitudes)
    const dx = p1[0] - p0[0];
    const dy = p1[1] - p0[1];
    const dz = p1[2] - p0[2];
    const chordLen = Math.hypot(dx, dy, dz);
    const maxTan = Math.max(chordLen * 2.5, 4.0);

    const clampVec = (v: [number, number, number]): [number, number, number] => {
      const len = Math.hypot(v[0], v[1], v[2]);
      if (!Number.isFinite(len) || len <= 0.0001) return [0, 0, 0];
      if (len <= maxTan) return v;
      const scale = maxTan / len;
      return [v[0] * scale, v[1] * scale, v[2] * scale];
    };

    const t0 = clampVec(m0);
    const t1 = clampVec(m1);

    const x = h00 * p0[0] + h10 * t0[0] + h01 * p1[0] + h11 * t1[0];
    const y = h00 * p0[1] + h10 * t0[1] + h01 * p1[1] + h11 * t1[1];
    const z = h00 * p0[2] + h10 * t0[2] + h01 * p1[2] + h11 * t1[2];

    return optionalTarget.set(
      Number.isFinite(x) ? x : p0[0],
      Number.isFinite(y) ? y : p0[1],
      Number.isFinite(z) ? z : p0[2],
    );
  }
}

export function buildSplineCurve(
  controlPoints: SplineControlPoint3D[],
): CubicHermitePathCurve | null {
  if (!controlPoints || controlPoints.length < 2) return null;
  let totalChord = 0;
  for (let i = 0; i < controlPoints.length - 1; i += 1) {
    const a = controlPoints[i].pos_m;
    const b = controlPoints[i + 1].pos_m;
    totalChord += Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]);
  }
  if (totalChord < 0.05) return null;
  return new CubicHermitePathCurve(controlPoints);
}

export function estimateSplineLength(controlPoints: SplineControlPoint3D[]): number {
  const curve = buildSplineCurve(controlPoints);
  if (!curve) return 0;
  const steps = Math.max(8, (controlPoints.length - 1) * 8);
  let len = 0;
  const prev = curve.getPoint(0, new THREE.Vector3());
  const curr = new THREE.Vector3();
  for (let i = 1; i <= steps; i += 1) {
    curve.getPoint(i / steps, curr);
    len += prev.distanceTo(curr);
    prev.copy(curr);
  }
  return len;
}

export type FlowPulseState = 'active' | 'warning' | 'stalled';

export function getFlowSpeedMetersPerSec(kind: 'belt' | 'pipe', tier: number, maxRate: number): number {
  if (kind === 'pipe') {
    const effectiveTier = Math.max(1, tier || (maxRate >= 500 ? 2 : 1));
    return effectiveTier >= 2 ? 9.5 : 6.0;
  }
  // Belt tiers Mk.1 (60) through Mk.6 (1200)
  const clampedTier = Math.max(1, Math.min(6, tier || 1));
  const table = [2.4, 3.8, 5.5, 7.6, 10.2, 13.4];
  return table[clampedTier - 1] ?? 4.0;
}

export interface FloorElevationBounds {
  minY: number;
  maxY: number;
}

export function getFloorRangeElevationBounds(
  floors: FloorLevel3D[],
  floorRange: [number, number] | null,
): FloorElevationBounds | null {
  if (!floorRange || floors.length === 0) return null;
  const sorted = [...floors].sort((a, b) => a.level_index - b.level_index);
  const [minIdx, maxIdx] = floorRange;
  const lower = sorted.find((f) => f.level_index >= minIdx) ?? sorted[0];
  const upperPos = sorted.findIndex((f) => f.level_index === maxIdx);
  const upper = upperPos >= 0 ? sorted[upperPos] : sorted[sorted.length - 1];
  const nextAbove =
    upperPos >= 0 && upperPos + 1 < sorted.length ? sorted[upperPos + 1] : null;

  const minY = lower.z_m - 2.5;
  const maxY = nextAbove ? nextAbove.z_m - 0.5 : upper.z_m + 36.0;
  return { minY, maxY };
}

export function isBuildingInFloorRange(
  instance: BuildingInstance3D,
  floorRange: [number, number] | null,
): boolean {
  if (!floorRange) return true;
  return instance.floor_index >= floorRange[0] && instance.floor_index <= floorRange[1];
}

export function isSplineInFloorRange(
  spline: SplineFlow3D,
  bounds: FloorElevationBounds | null,
): boolean {
  if (!bounds) return true;
  if (!spline.control_points || spline.control_points.length === 0) return false;
  return spline.control_points.some(
    (cp) => cp.pos_m[1] >= bounds.minY && cp.pos_m[1] <= bounds.maxY,
  );
}

export function isLiftInFloorRange(
  lift: LiftFlow3D,
  bounds: FloorElevationBounds | null,
): boolean {
  if (!bounds) return true;
  const lo = Math.min(lift.bottom_m[1], lift.top_m[1]);
  const hi = Math.max(lift.bottom_m[1], lift.top_m[1]);
  return hi >= bounds.minY && lo <= bounds.maxY;
}

export interface ItemPathHighlightSets {
  buildingIds: Set<string>;
  splineIds: Set<string>;
  liftIds: Set<string>;
  itemDisplayName: string | null;
  itemColor: string;
}

export function computeItemPathSets(
  layout: FactoryLayout3D,
  detail: FactoryDetail | null,
  highlightedItemClass: string | null,
): ItemPathHighlightSets | null {
  if (!highlightedItemClass) return null;

  const legend = (layout.item_legend ?? []).find(
    (item) => item.item_class === highlightedItemClass,
  );
  const itemDisplayName = legend?.display_name ?? null;
  const itemColor = legend?.color ?? '#38bdf8';

  const splineIds = new Set<string>();
  const liftIds = new Set<string>();
  const buildingIds = new Set<string>();
  const activeEndpoints: Array<[number, number, number]> = [];

  for (const spline of layout.splines ?? []) {
    if (spline.traced_item_class === highlightedItemClass) {
      splineIds.add(spline.actor_id);
      if (spline.control_points.length > 0) {
        activeEndpoints.push(spline.control_points[0].pos_m);
        activeEndpoints.push(spline.control_points[spline.control_points.length - 1].pos_m);
      }
    }
  }

  for (const lift of layout.lifts ?? []) {
    if (lift.traced_item_class === highlightedItemClass) {
      liftIds.add(lift.actor_id);
      activeEndpoints.push(lift.bottom_m);
      activeEndpoints.push(lift.top_m);
    }
  }

  const machineMap = new Map<string, MachineDetail>();
  for (const m of detail?.machines ?? []) {
    machineMap.set(m.actor_id, m);
  }

  const normalizedItemName = itemDisplayName?.toLowerCase() ?? '';

  for (const inst of layout.instances ?? []) {
    const machine = machineMap.get(inst.actor_id);
    if (machine) {
      const touchesInput = (machine.input_inventory ?? []).some(
        (inv) => inv.item_class === highlightedItemClass,
      );
      const touchesOutput = (machine.output_inventory ?? []).some(
        (inv) => inv.item_class === highlightedItemClass,
      );
      if (touchesInput || touchesOutput) {
        buildingIds.add(inst.actor_id);
        continue;
      }
    }

    if (
      normalizedItemName &&
      inst.recipe_name &&
      inst.recipe_name.toLowerCase().includes(normalizedItemName)
    ) {
      buildingIds.add(inst.actor_id);
      continue;
    }

    // Spatial adjacency to any matching spline/lift endpoint connects splitters, mergers, platforms
    if (activeEndpoints.length > 0) {
      const bx = inst.pos_m[0];
      const by = inst.pos_m[1] + inst.size_m[1] * 0.5;
      const bz = inst.pos_m[2];
      const reach = Math.max(inst.size_m[0], inst.size_m[2]) * 0.65 + 4.5;
      const reachY = inst.size_m[1] * 0.65 + 4.0;
      for (const ep of activeEndpoints) {
        if (
          Math.abs(ep[1] - by) <= reachY &&
          Math.hypot(ep[0] - bx, ep[2] - bz) <= reach
        ) {
          buildingIds.add(inst.actor_id);
          break;
        }
      }
    }
  }

  return {
    buildingIds,
    splineIds,
    liftIds,
    itemDisplayName,
    itemColor,
  };
}

/**
 * Infers flow animation state for a spline/lift based on whether it has a traced item
 * and the health status of nearby machines.
 */
export function inferSplineFlowState(
  tracedItemClass: string | null | undefined,
  endpoints: Array<[number, number, number]>,
  instances: BuildingInstance3D[],
): FlowPulseState {
  if (!tracedItemClass) return 'stalled';
  let sawHealthy = false;
  let sawWarning = false;
  let sawStopped = false;

  for (const inst of instances) {
    const bx = inst.pos_m[0];
    const by = inst.pos_m[1] + inst.size_m[1] * 0.5;
    const bz = inst.pos_m[2];
    const reach = Math.max(inst.size_m[0], inst.size_m[2]) * 0.65 + 4.5;
    const reachY = inst.size_m[1] * 0.65 + 4.0;

    let near = false;
    for (const ep of endpoints) {
      if (
        Math.abs(ep[1] - by) <= reachY &&
        Math.hypot(ep[0] - bx, ep[2] - bz) <= reach
      ) {
        near = true;
        break;
      }
    }
    if (!near) continue;

    if (inst.health_status === 'healthy') {
      sawHealthy = true;
    } else if (
      inst.health_status === 'back_pressured' ||
      inst.health_status === 'starving' ||
      inst.health_status === 'degraded'
    ) {
      sawWarning = true;
    } else if (
      inst.health_status === 'unpowered' ||
      inst.health_status === 'standby' ||
      inst.health_status === 'no_recipe'
    ) {
      sawStopped = true;
    }
  }

  if (sawHealthy) return 'active';
  if (sawWarning) return 'warning';
  if (sawStopped) return 'stalled';
  return 'active';
}

export function detectWebGLSupport(): { supported: boolean; reason?: string } {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return { supported: false, reason: 'No browser DOM environment available.' };
  }
  try {
    const canvas = document.createElement('canvas');
    const gl =
      canvas.getContext('webgl2', { failIfMajorPerformanceCaveat: false }) ||
      canvas.getContext('webgl', { failIfMajorPerformanceCaveat: false });
    if (!gl) {
      return {
        supported: false,
        reason: 'WebGL rendering context could not be initialized on this browser or GPU.',
      };
    }
    return { supported: true };
  } catch (err) {
    return {
      supported: false,
      reason: err instanceof Error ? err.message : 'WebGL initialization threw an error.',
    };
  }
}
