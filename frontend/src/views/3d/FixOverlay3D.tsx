import { useEffect, useLayoutEffect, useMemo, useRef, type CSSProperties } from 'react';
import { useFrame } from '@react-three/fiber';
import { Html } from '@react-three/drei';
import * as THREE from 'three';
import type { LabelScale3D } from '../../store/slices/view3dSlice';
import type {
  BuildingInstance3D,
  FactoryLayout3D,
  SplineFlow3D,
} from './geometry3d';

export type Vec3Local =
  | { x: number; y: number; z: number }
  | [number, number, number];

export interface DiagnosticMachineHop3D {
  actor_id: string;
  hop_index: number;
  recipe_name?: string | null;
  efficiency_pct: number;
  fluid_buffer_m3: number;
  pos_local_m: Vec3Local;
}

export interface DiagnosticBeacon3D {
  beacon_id: string;
  actor_id?: string | null;
  pos_local_m: Vec3Local;
  label: string;
  sublabel?: string | null;
  role:
    | 'entry_junction'
    | 'tail_junction'
    | 'dismantle_gen'
    | 'wire_gen'
    | 'mk1_upgrade'
    | 'headlift_pump'
    | 'backed_up_extractor'
    | string;
  step_number?: number | null;
}

export interface DiagnosticGuideLine3D {
  line_id: string;
  kind: 'bypass_pipe' | 'power_wire' | string;
  label: string;
  points_local_m: Vec3Local[];
}

export interface DiagnosticFixStep3D {
  step_number: number;
  title: string;
  detail: string;
  focus_pos_local_m?: Vec3Local | null;
}

export interface DiagnosticFuelBudget3D {
  max_fuel_per_min: number;
  fuel_item_name: string;
  fuel_per_gen_per_min: number;
  max_supported_gens: number;
  total_built_gens: number;
  main_grid_gens: number;
  starved_main_grid_gens: number;
  isolated_gens: number;
  isolated_burning_gens: number;
  excess_gens: number;
  dismantle_count: number;
  wire_count: number;
  wasted_fuel_per_min: number;
  wasted_capacity_mw: number;
  shared_pipe_network_ids: number[];
  dead_circuit_ids: number[];
}

export interface DiagnosticFixOverlay3D {
  overlay_id: string;
  kind:
    | 'fluid_sloshing'
    | 'mk1_pipe_bottleneck'
    | 'headlift_deficit'
    | 'isolated_generators'
    | string;
  severity: 'critical' | 'warning' | 'info' | string;
  title: string;
  summary: string;
  pipe_network_id?: number | null;
  fluid_item_class?: string | null;
  fluid_item_name?: string | null;
  demand_m3_min?: number | null;
  min_cut_cap_m3_min?: number | null;
  machine_hops: DiagnosticMachineHop3D[];
  highlighted_pipe_ids: string[];
  highlighted_pipe_role?:
    | 'near_cap_trunk'
    | 'mk1_bottleneck'
    | 'headlift_climb'
    | 'shared_fuel_theft'
    | string
    | null;
  highlighted_actor_ids: string[];
  beacons: DiagnosticBeacon3D[];
  guide_lines: DiagnosticGuideLine3D[];
  steps: DiagnosticFixStep3D[];
  fuel_budget?: DiagnosticFuelBudget3D | null;
}

export interface OverlayCameraTarget {
  pos: [number, number, number];
  radius?: number;
  nonce: number;
}

export interface OverlayFocusSets {
  focusedActorIds: Set<string>;
  highlightedPipeIds: Set<string>;
  actorColorOverrides: Map<string, string>;
}

const LABEL_SCALE_FACTORS: Record<LabelScale3D, number> = {
  sm: 0.88,
  md: 1.0,
  lg: 1.18,
};

function getScaleStyle(labelScale: LabelScale3D): CSSProperties | undefined {
  const factor = LABEL_SCALE_FACTORS[labelScale] ?? 1.0;
  if (factor === 1.0) return undefined;
  return {
    transform: `scale(${factor})`,
    transformOrigin: 'center center',
  };
}

export function humanizeOverlayText(
  text: string | null | undefined,
): string {
  if (!text) return '';
  return text
    .trim()
    .replace(/\bPipeNet\s*#(\d+)/gi, 'Pipe Network #$1')
    .replace(/\bPipe Net\s*#(\d+)/gi, 'Pipe Network #$1')
    .replace(/\bis_smart_splitter\b/gi, 'Smart Splitter')
    .replace(/\bFuelm3\/min\b/g, 'Fuel m3/min')
    .replace(/\u2014/g, ' - ');
}

export function extractFixOverlays(
  layout: FactoryLayout3D | null | undefined,
): DiagnosticFixOverlay3D[] {
  if (!layout) return [];
  const raw = (
    layout as unknown as { fix_overlays?: DiagnosticFixOverlay3D[] | null }
  ).fix_overlays;
  return Array.isArray(raw) ? raw : [];
}

export function toTuple3(
  v: Vec3Local | null | undefined,
): [number, number, number] | null {
  if (!v) return null;
  if (Array.isArray(v)) {
    if (
      v.length >= 3 &&
      Number.isFinite(v[0]) &&
      Number.isFinite(v[1]) &&
      Number.isFinite(v[2])
    ) {
      return [v[0], v[1], v[2]];
    }
    return null;
  }
  if (
    Number.isFinite(v.x) &&
    Number.isFinite(v.y) &&
    Number.isFinite(v.z)
  ) {
    return [v.x, v.y, v.z];
  }
  return null;
}

export function getHopEfficiencyHex(efficiencyPct: number): string {
  if (efficiencyPct >= 95) return '#10b981';
  if (efficiencyPct >= 70) return '#eab308';
  if (efficiencyPct >= 40) return '#f97316';
  return '#f43f5e';
}

export function getHopBadgeClasses(efficiencyPct: number): string {
  if (efficiencyPct >= 95) {
    return 'border-emerald-400/80 bg-emerald-950/92 text-emerald-100';
  }
  if (efficiencyPct >= 70) {
    return 'border-amber-400/85 bg-amber-950/92 text-amber-100';
  }
  if (efficiencyPct >= 40) {
    return 'border-orange-400/90 bg-orange-950/92 text-orange-100';
  }
  return 'border-rose-400/95 bg-rose-950/95 text-rose-100';
}

export function getPipeRolePalette(role: string | null | undefined): {
  base: string;
  pulse: string;
  label: string;
} {
  switch (role) {
    case 'mk1_bottleneck':
      return {
        base: '#ef4444',
        pulse: '#ff2e63',
        label: 'Upgrade Mk.1 -> Mk.2',
      };
    case 'headlift_climb':
      return {
        base: '#f97316',
        pulse: '#fbbf24',
        label: 'Add Pipeline Pump',
      };
    case 'shared_fuel_theft':
      return {
        base: '#fb923c',
        pulse: '#f59e0b',
        label: 'Shared Fuel Pipe',
      };
    case 'near_cap_trunk':
    default:
      return {
        base: '#f59e0b',
        pulse: '#ef4444',
        label: 'Near-Capacity Pipe',
      };
  }
}

export function computeOverlayFocusSets(
  overlay: DiagnosticFixOverlay3D | null | undefined,
): OverlayFocusSets | null {
  if (!overlay) return null;

  const focusedActorIds = new Set<string>();
  const highlightedPipeIds = new Set<string>(overlay.highlighted_pipe_ids ?? []);
  const actorColorOverrides = new Map<string, string>();

  for (const id of overlay.highlighted_actor_ids ?? []) {
    if (id) focusedActorIds.add(id);
  }

  for (const hop of overlay.machine_hops ?? []) {
    if (hop.actor_id) {
      focusedActorIds.add(hop.actor_id);
      actorColorOverrides.set(hop.actor_id, getHopEfficiencyHex(hop.efficiency_pct));
    }
  }

  for (const beacon of overlay.beacons ?? []) {
    if (!beacon.actor_id) continue;
    focusedActorIds.add(beacon.actor_id);
    if (beacon.role === 'dismantle_gen') {
      actorColorOverrides.set(beacon.actor_id, '#e11d48');
    } else if (beacon.role === 'wire_gen') {
      actorColorOverrides.set(beacon.actor_id, '#10b981');
    } else if (beacon.role === 'backed_up_extractor') {
      actorColorOverrides.set(beacon.actor_id, '#f59e0b');
    }
  }

  return {
    focusedActorIds,
    highlightedPipeIds,
    actorColorOverrides,
  };
}

export function computeOverlayBounds(
  overlay: DiagnosticFixOverlay3D,
  buildings: BuildingInstance3D[],
  splines: SplineFlow3D[],
): { center: [number, number, number]; radius: number } | null {
  const box = new THREE.Box3();
  const pt = new THREE.Vector3();
  let count = 0;

  const pushTuple = (t: [number, number, number] | null) => {
    if (!t) return;
    pt.set(t[0], t[1], t[2]);
    box.expandByPoint(pt);
    count += 1;
  };

  for (const hop of overlay.machine_hops ?? []) {
    pushTuple(toTuple3(hop.pos_local_m));
  }
  for (const beacon of overlay.beacons ?? []) {
    pushTuple(toTuple3(beacon.pos_local_m));
  }
  for (const line of overlay.guide_lines ?? []) {
    for (const p of line.points_local_m ?? []) {
      pushTuple(toTuple3(p));
    }
  }
  for (const step of overlay.steps ?? []) {
    pushTuple(toTuple3(step.focus_pos_local_m));
  }

  const focusSets = computeOverlayFocusSets(overlay);
  if (focusSets) {
    for (const b of buildings) {
      if (!focusSets.focusedActorIds.has(b.actor_id)) continue;
      pushTuple(b.pos_m);
      pushTuple([b.pos_m[0], b.pos_m[1] + (b.size_m[1] || 4), b.pos_m[2]]);
    }
    for (const s of splines) {
      if (!focusSets.highlightedPipeIds.has(s.actor_id)) continue;
      for (const cp of s.control_points ?? []) {
        pushTuple(cp.pos_m);
      }
    }
  }

  if (count === 0) return null;

  const centerVec = new THREE.Vector3();
  const sizeVec = new THREE.Vector3();
  box.getCenter(centerVec);
  box.getSize(sizeVec);

  const radius = Math.max(18, sizeVec.length() * 0.62);
  return {
    center: [centerVec.x, centerVec.y, centerVec.z],
    radius,
  };
}

interface BeaconVisualSpec {
  color: string;
  accent: string;
  badgeClass: string;
  tagText: string;
  fallbackLabel: string;
}

function getBeaconSpec(role: string): BeaconVisualSpec {
  switch (role) {
    case 'entry_junction':
      return {
        color: '#10b981',
        accent: '#6ee7b7',
        badgeClass: 'border-emerald-400/90 bg-emerald-950/95 text-emerald-100',
        tagText: 'Split Here',
        fallbackLabel: 'Split Mk.2 pipe here',
      };
    case 'tail_junction':
      return {
        color: '#22d3ee',
        accent: '#67e8f9',
        badgeClass: 'border-cyan-400/90 bg-cyan-950/95 text-cyan-100',
        tagText: 'Loop-Back',
        fallbackLabel: 'Connect loop-back here',
      };
    case 'backed_up_extractor':
      return {
        color: '#f59e0b',
        accent: '#fcd34d',
        badgeClass: 'border-amber-400/90 bg-amber-950/95 text-amber-100',
        tagText: 'Backed Up',
        fallbackLabel: 'Backed-up extractor',
      };
    case 'dismantle_gen':
      return {
        color: '#f43f5e',
        accent: '#fb7185',
        badgeClass: 'border-rose-400/95 bg-rose-950/95 text-rose-100',
        tagText: 'Dismantle',
        fallbackLabel: 'Dismantle or unpipe',
      };
    case 'wire_gen':
      return {
        color: '#10b981',
        accent: '#fde047',
        badgeClass: 'border-emerald-400/95 bg-emerald-950/95 text-emerald-100',
        tagText: 'Wire to Grid',
        fallbackLabel: 'Wire to Main Grid (+250 MW)',
      };
    case 'mk1_upgrade':
      return {
        color: '#ef4444',
        accent: '#fca5a5',
        badgeClass: 'border-rose-400/95 bg-rose-950/95 text-rose-100',
        tagText: 'Upgrade Pipe',
        fallbackLabel: 'Upgrade Mk.1 pipe to Mk.2',
      };
    case 'headlift_pump':
      return {
        color: '#f97316',
        accent: '#fdba74',
        badgeClass: 'border-orange-400/95 bg-orange-950/95 text-orange-100',
        tagText: 'Add Pump',
        fallbackLabel: 'Add pipeline pump',
      };
    default:
      return {
        color: '#38bdf8',
        accent: '#7dd3fc',
        badgeClass: 'border-sky-400/90 bg-sky-950/95 text-sky-100',
        tagText: 'Fix Target',
        fallbackLabel: 'Inspect target',
      };
  }
}

function BeaconMarker3D({
  beacon,
  building,
  labelScale,
}: {
  beacon: DiagnosticBeacon3D;
  building: BuildingInstance3D | undefined;
  labelScale: LabelScale3D;
}) {
  const ringRef = useRef<THREE.Mesh | null>(null);
  const outerRingRef = useRef<THREE.Mesh | null>(null);
  const markerRef = useRef<THREE.Group | null>(null);
  const genGlowRef = useRef<THREE.Mesh | null>(null);

  const rawPos = toTuple3(beacon.pos_local_m);
  const spec = getBeaconSpec(beacon.role);
  const pillarHeight = building
    ? Math.max(8, (building.size_m[1] || 8) + 4.5)
    : 9.5;
  const markerY = pillarHeight + 1.2;

  const isDismantle = beacon.role === 'dismantle_gen';
  const isWire = beacon.role === 'wire_gen';
  const isPump = beacon.role === 'headlift_pump' || beacon.role === 'mk1_upgrade';

  const buildingQuat = useMemo(() => {
    if (!building?.quat || building.quat.length < 4) return new THREE.Quaternion();
    const q = new THREE.Quaternion(
      Number.isFinite(building.quat[0]) ? building.quat[0] : 0,
      Number.isFinite(building.quat[1]) ? building.quat[1] : 0,
      Number.isFinite(building.quat[2]) ? building.quat[2] : 0,
      Number.isFinite(building.quat[3]) ? building.quat[3] : 1,
    );
    return q.lengthSq() < 0.0001 ? new THREE.Quaternion() : q.normalize();
  }, [building]);

  useFrame(({ clock }) => {
    if (!rawPos) return;
    const t = clock.getElapsedTime();
    const pulse = 1 + 0.14 * Math.sin(t * 4.2);
    if (ringRef.current) {
      ringRef.current.scale.set(pulse, pulse, 1);
    }
    if (outerRingRef.current) {
      const expand = (t * 0.7) % 1;
      const s = 1.0 + expand * 0.55;
      outerRingRef.current.scale.set(s, s, 1);
      const mat = outerRingRef.current.material as THREE.MeshBasicMaterial;
      mat.opacity = (1 - expand) * 0.65;
    }
    if (markerRef.current) {
      markerRef.current.position.y = markerY + Math.sin(t * 3.0) * 0.55;
      if (!isDismantle) {
        markerRef.current.rotation.y = t * 1.4;
      } else {
        markerRef.current.rotation.y = Math.sin(t * 1.6) * 0.35;
      }
    }
    if (genGlowRef.current) {
      const mat = genGlowRef.current.material as THREE.MeshBasicMaterial;
      mat.opacity = 0.12 + 0.14 * (0.5 + 0.5 * Math.sin(t * 4.6));
    }
  });

  if (!rawPos) return null;

  const basePos: [number, number, number] = building
    ? [building.pos_m[0], building.pos_m[1] + 0.35, building.pos_m[2]]
    : [rawPos[0], rawPos[1], rawPos[2]];

  const ringRadius = building
    ? Math.max(3.2, Math.max(building.size_m[0], building.size_m[2]) * 0.58)
    : 2.8;

  const displayLabel = humanizeOverlayText(beacon.label) || spec.fallbackLabel;
  const displaySublabel = humanizeOverlayText(beacon.sublabel);
  const labelLower = displayLabel.toLowerCase();
  const showRoleTag =
    (isDismantle &&
      !labelLower.includes('dismantle') &&
      !labelLower.includes('unpipe')) ||
    (isWire && !labelLower.includes('wire')) ||
    (beacon.role === 'mk1_upgrade' &&
      !labelLower.includes('mk.1') &&
      !labelLower.includes('upgrade')) ||
    (beacon.role === 'headlift_pump' &&
      !labelLower.includes('pump') &&
      !labelLower.includes('headlift'));

  return (
    <group position={basePos}>
      {/* Pulsing generator glow aura for isolated dead-circuit generators */}
      {building && (isDismantle || isWire) && (
        <mesh
          ref={genGlowRef}
          position={[0, (building.size_m[1] || 8) * 0.5, 0]}
          quaternion={buildingQuat}
        >
          <boxGeometry
            args={[
              Math.max(2, (building.size_m[0] || 6) * 1.08),
              Math.max(2, (building.size_m[1] || 8) * 1.04),
              Math.max(2, (building.size_m[2] || 6) * 1.08),
            ]}
          />
          <meshBasicMaterial
            color={isDismantle ? '#e879f9' : '#10b981'}
            transparent
            opacity={0.2}
            toneMapped={false}
            depthWrite={false}
          />
        </mesh>
      )}
      {/* Ground / junction pulsing halo ring */}
      <mesh ref={ringRef} rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.15, 0]}>
        <ringGeometry args={[ringRadius * 0.82, ringRadius, 36]} />
        <meshBasicMaterial
          color={spec.color}
          transparent
          opacity={0.92}
          side={THREE.DoubleSide}
          toneMapped={false}
          depthWrite={false}
        />
      </mesh>

      {/* Expanding sonar wave ring */}
      <mesh
        ref={outerRingRef}
        rotation={[-Math.PI / 2, 0, 0]}
        position={[0, 0.1, 0]}
      >
        <ringGeometry args={[ringRadius * 0.94, ringRadius * 1.06, 36]} />
        <meshBasicMaterial
          color={spec.accent}
          transparent
          opacity={0.5}
          side={THREE.DoubleSide}
          toneMapped={false}
          depthWrite={false}
        />
      </mesh>

      {/* Vertical translucent light pillar */}
      <mesh position={[0, pillarHeight * 0.5, 0]}>
        <cylinderGeometry args={[0.16, 0.42, pillarHeight, 12, 1, true]} />
        <meshBasicMaterial
          color={spec.color}
          transparent
          opacity={0.42}
          side={THREE.DoubleSide}
          toneMapped={false}
          depthWrite={false}
        />
      </mesh>

      {/* Role-specific 3D floating icon above the target */}
      <group ref={markerRef} position={[0, markerY, 0]}>
        {isDismantle ? (
          /* Vivid 3D red X marker */
          <group>
            <mesh rotation={[0, 0, Math.PI / 4]}>
              <boxGeometry args={[3.4, 0.65, 0.65]} />
              <meshStandardMaterial
                color="#f43f5e"
                emissive="#f43f5e"
                emissiveIntensity={1.2}
                roughness={0.2}
                toneMapped={false}
              />
            </mesh>
            <mesh rotation={[0, 0, -Math.PI / 4]}>
              <boxGeometry args={[3.4, 0.65, 0.65]} />
              <meshStandardMaterial
                color="#f43f5e"
                emissive="#f43f5e"
                emissiveIntensity={1.2}
                roughness={0.2}
                toneMapped={false}
              />
            </mesh>
          </group>
        ) : isWire ? (
          /* Vivid 3D emerald + yellow power plus/diamond beacon */
          <group>
            <mesh>
              <boxGeometry args={[2.8, 0.62, 0.62]} />
              <meshStandardMaterial
                color="#10b981"
                emissive="#10b981"
                emissiveIntensity={1.1}
                roughness={0.2}
                toneMapped={false}
              />
            </mesh>
            <mesh>
              <boxGeometry args={[0.62, 2.8, 0.62]} />
              <meshStandardMaterial
                color="#10b981"
                emissive="#10b981"
                emissiveIntensity={1.1}
                roughness={0.2}
                toneMapped={false}
              />
            </mesh>
            <mesh>
              <octahedronGeometry args={[0.85, 0]} />
              <meshStandardMaterial
                color="#fde047"
                emissive="#facc15"
                emissiveIntensity={1.4}
                roughness={0.15}
                toneMapped={false}
              />
            </mesh>
          </group>
        ) : isPump ? (
          /* Upward upgrade / headlift cone chevron */
          <group>
            <mesh position={[0, 0.6, 0]}>
              <coneGeometry args={[1.25, 2.2, 6]} />
              <meshStandardMaterial
                color={spec.color}
                emissive={spec.color}
                emissiveIntensity={1.1}
                roughness={0.2}
                toneMapped={false}
              />
            </mesh>
            <mesh position={[0, -0.7, 0]}>
              <cylinderGeometry args={[0.5, 0.5, 1.3, 8]} />
              <meshStandardMaterial
                color={spec.accent}
                emissive={spec.color}
                emissiveIntensity={0.85}
                roughness={0.25}
                toneMapped={false}
              />
            </mesh>
          </group>
        ) : (
          /* Junction / extractor glowing octahedron diamond */
          <mesh>
            <octahedronGeometry args={[1.25, 0]} />
            <meshStandardMaterial
              color={spec.color}
              emissive={spec.color}
              emissiveIntensity={1.15}
              roughness={0.2}
              toneMapped={false}
            />
          </mesh>
        )}
      </group>

      {/* Crisp screen-space Html callout badge */}
      <Html
        position={[0, markerY + 2.8, 0]}
        center
        zIndexRange={[35, 15]}
        style={{ pointerEvents: 'none' }}
      >
        <div
          style={getScaleStyle(labelScale)}
          className={`max-w-[240px] rounded-md border px-2.5 py-1.5 font-mono text-xs shadow-2xl backdrop-blur-md ${spec.badgeClass}`}
        >
          <div className="flex items-center gap-1.5">
            {beacon.step_number !== null && beacon.step_number !== undefined && (
              <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-white/20 text-[10px] font-bold">
                {beacon.step_number}
              </span>
            )}
            {showRoleTag && (
              <span className="shrink-0 rounded bg-black/35 px-1.5 py-0.5 text-[10px] font-semibold">
                {spec.tagText}
              </span>
            )}
            <span className="truncate font-semibold">{displayLabel}</span>
          </div>
          {displaySublabel && (
            <div className="mt-0.5 truncate text-[11px] opacity-90">
              {displaySublabel}
            </div>
          )}
        </div>
      </Html>
    </group>
  );
}

function GuideLine3D({
  line,
  labelScale,
}: {
  line: DiagnosticGuideLine3D;
  labelScale: LabelScale3D;
}) {
  const dashMeshRef = useRef<THREE.InstancedMesh | null>(null);
  const clockRef = useRef(0);

  const isPowerWire = line.kind === 'power_wire';

  const { curve, length, startPt, endPt, midPt } = useMemo(() => {
    const rawPts: THREE.Vector3[] = [];
    for (const p of line.points_local_m ?? []) {
      const t = toTuple3(p);
      if (!t) continue;
      const v = new THREE.Vector3(t[0], t[1], t[2]);
      if (rawPts.length === 0 || rawPts[rawPts.length - 1].distanceTo(v) > 0.25) {
        rawPts.push(v);
      }
    }
    if (rawPts.length < 2) {
      return {
        curve: null,
        length: 0,
        startPt: null,
        endPt: null,
        midPt: null,
      };
    }

    let pts = rawPts;
    if (rawPts.length === 2) {
      const a = rawPts[0];
      const b = rawPts[1];
      const span = a.distanceTo(b);
      const lift = isPowerWire
        ? Math.min(12, Math.max(4.5, span * 0.16))
        : Math.min(4, Math.max(1.5, span * 0.06));
      const mid = new THREE.Vector3()
        .addVectors(a, b)
        .multiplyScalar(0.5);
      mid.y = Math.max(a.y, b.y) + lift;
      pts = [a, mid, b];
    }

    const c = new THREE.CatmullRomCurve3(pts, false, 'catmullrom', 0.35);
    const len = Math.max(2, c.getLength());
    return {
      curve: c,
      length: len,
      startPt: pts[0],
      endPt: pts[pts.length - 1],
      midPt: c.getPoint(0.5),
    };
  }, [line.points_local_m, isPowerWire]);

  const sheathGeo = useMemo(() => {
    if (!curve) return null;
    const segs = Math.max(16, Math.min(96, Math.round(length * 1.4)));
    return new THREE.TubeGeometry(curve, segs, isPowerWire ? 0.16 : 0.44, 8, false);
  }, [curve, length, isPowerWire]);

  const dashCount = useMemo(() => {
    if (!curve) return 0;
    const spacing = isPowerWire ? 2.4 : 3.2;
    return Math.max(4, Math.min(120, Math.floor(length / spacing)));
  }, [curve, length, isPowerWire]);

  const dashGeo = useMemo(() => {
    if (isPowerWire) {
      return new THREE.CylinderGeometry(0.18, 0.18, 1.35, 8);
    }
    return new THREE.ConeGeometry(0.56, 1.65, 8);
  }, [isPowerWire]);

  useEffect(() => {
    return () => {
      sheathGeo?.dispose();
    };
  }, [sheathGeo]);

  useEffect(() => {
    return () => {
      dashGeo.dispose();
    };
  }, [dashGeo]);

  const upAxis = useMemo(() => new THREE.Vector3(0, 1, 0), []);
  const dummy = useMemo(() => new THREE.Object3D(), []);
  const pos = useMemo(() => new THREE.Vector3(), []);
  const nextPos = useMemo(() => new THREE.Vector3(), []);
  const tangent = useMemo(() => new THREE.Vector3(), []);

  const updateDashes = (elapsed: number) => {
    const mesh = dashMeshRef.current;
    if (!mesh || !curve || dashCount === 0) return;

    const speed = isPowerWire ? 4.5 : 8.5;
    for (let i = 0; i < dashCount; i += 1) {
      const t = ((i / dashCount) + (elapsed * speed) / length) % 1;
      curve.getPoint(t, pos);
      const t2 = Math.min(1, t + 0.015);
      const t1 = Math.max(0, t - 0.015);
      curve.getPoint(t2, nextPos);
      curve.getPoint(t1, tangent);
      tangent.subVectors(nextPos, tangent);
      if (tangent.lengthSq() > 0.0001) {
        tangent.normalize();
      } else {
        tangent.set(0, 1, 0);
      }

      dummy.position.copy(pos);
      dummy.quaternion.setFromUnitVectors(upAxis, tangent);
      dummy.scale.set(1, 1, 1);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);
    }
    mesh.instanceMatrix.needsUpdate = true;
  };

  useLayoutEffect(() => {
    updateDashes(clockRef.current);
  }, [curve, dashCount]);

  useFrame((_, delta) => {
    clockRef.current += Math.min(delta, 0.05);
    updateDashes(clockRef.current);
  });

  if (!curve || !sheathGeo || !startPt || !endPt || !midPt) return null;

  const primaryColor = isPowerWire ? '#facc15' : '#22d3ee';
  const sheathColor = isPowerWire ? '#eab308' : '#06b6d4';
  const defaultLabel = isPowerWire
    ? 'Connect Power Wire to Main Grid'
    : 'Suggested Mk.2 Loop-Back Pipe';
  const badgeText = humanizeOverlayText(line.label) || defaultLabel;

  return (
    <group>
      {/* Translucent continuous glowing sheath */}
      <mesh geometry={sheathGeo}>
        <meshBasicMaterial
          color={sheathColor}
          transparent
          opacity={isPowerWire ? 0.24 : 0.30}
          toneMapped={false}
          depthWrite={false}
        />
      </mesh>

      {/* Animated dashed segments / directional flow chevrons */}
      {dashCount > 0 && (
        <instancedMesh
          key={`${line.line_id}-dashes-${dashCount}`}
          ref={dashMeshRef}
          args={[dashGeo, undefined, dashCount]}
        >
          <meshBasicMaterial color={primaryColor} toneMapped={false} />
        </instancedMesh>
      )}

      {/* Glowing endpoint anchors */}
      <mesh position={[startPt.x, startPt.y, startPt.z]}>
        <sphereGeometry args={[isPowerWire ? 0.55 : 0.85, 14, 14]} />
        <meshBasicMaterial color={primaryColor} toneMapped={false} />
      </mesh>
      <mesh position={[endPt.x, endPt.y, endPt.z]}>
        <sphereGeometry args={[isPowerWire ? 0.55 : 0.85, 14, 14]} />
        <meshBasicMaterial color={primaryColor} toneMapped={false} />
      </mesh>

      {/* Midpoint screen-space pill */}
      <Html
        position={[midPt.x, midPt.y + 2.4, midPt.z]}
        center
        zIndexRange={[32, 15]}
        style={{ pointerEvents: 'none' }}
      >
        <div
          style={getScaleStyle(labelScale)}
          className={`max-w-[240px] truncate rounded-full border px-3 py-1 font-mono text-xs font-semibold shadow-2xl backdrop-blur-md ${
            isPowerWire
              ? 'border-yellow-300/90 bg-yellow-950/92 text-yellow-100'
              : 'border-cyan-300/90 bg-cyan-950/92 text-cyan-100'
          }`}
        >
          {badgeText}
        </div>
      </Html>
    </group>
  );
}

function MachineHopOverlays({
  hops,
  buildingByActorId,
  labelScale,
}: {
  hops: DiagnosticMachineHop3D[];
  buildingByActorId: Map<string, BuildingInstance3D>;
  labelScale: LabelScale3D;
}) {
  const sortedHops = useMemo(
    () => [...hops].sort((a, b) => a.hop_index - b.hop_index),
    [hops],
  );

  // Select key hops for full Html badges so labels remain clean and legible
  const labeledHopIds = useMemo(() => {
    const selected = new Set<string>();
    if (sortedHops.length === 0) return selected;

    if (sortedHops.length <= 8) {
      for (const h of sortedHops) selected.add(h.actor_id);
      return selected;
    }

    // Always include hop #1 and hop #N
    selected.add(sortedHops[0].actor_id);
    selected.add(sortedHops[sortedHops.length - 1].actor_id);

    const degraded = sortedHops.filter((h) => h.efficiency_pct < 95);
    if (degraded.length <= 10) {
      for (const h of degraded) selected.add(h.actor_id);
    } else {
      // Include first degraded, worst 4, and evenly sampled degraded hops
      selected.add(degraded[0].actor_id);
      const worst = [...degraded]
        .sort((a, b) => a.efficiency_pct - b.efficiency_pct)
        .slice(0, 4);
      for (const h of worst) selected.add(h.actor_id);
      const step = Math.max(1, Math.floor(degraded.length / 6));
      for (let i = 0; i < degraded.length; i += step) {
        selected.add(degraded[i].actor_id);
      }
    }

    // Also include one midpoint healthy hop if all degraded are near the tail
    const midIdx = Math.floor(sortedHops.length / 2);
    selected.add(sortedHops[midIdx].actor_id);

    return selected;
  }, [sortedHops]);

  if (sortedHops.length === 0) return null;

  return (
    <group>
      {sortedHops.map((hop) => {
        const rawPos = toTuple3(hop.pos_local_m);
        const building = buildingByActorId.get(hop.actor_id);
        const x = building ? building.pos_m[0] : rawPos?.[0];
        const yBase = building ? building.pos_m[1] : rawPos?.[1];
        const z = building ? building.pos_m[2] : rawPos?.[2];
        if (x === undefined || yBase === undefined || z === undefined) return null;

        const sy = building ? Math.max(2, building.size_m[1] || 4) : 4;
        const hex = getHopEfficiencyHex(hop.efficiency_pct);
        const showBadge = labeledHopIds.has(hop.actor_id);
        const effRound = Math.round(hop.efficiency_pct);
        const bufRound = Math.round(hop.fluid_buffer_m3);

        return (
          <group key={`hop-${hop.actor_id}-${hop.hop_index}`} position={[x, yBase, z]}>
            {/* Glowing hop status orb atop every manifold machine */}
            <mesh position={[0, sy + 0.9, 0]}>
              <sphereGeometry args={[showBadge ? 0.65 : 0.45, 12, 12]} />
              <meshBasicMaterial color={hex} toneMapped={false} />
            </mesh>

            {/* Compact screen-space hop badge on key hops */}
            {showBadge && (
              <Html
                position={[0, sy + 2.6, 0]}
                center
                zIndexRange={[30, 12]}
                style={{ pointerEvents: 'none' }}
              >
                <div
                  style={getScaleStyle(labelScale)}
                  className={`whitespace-nowrap rounded border px-2 py-0.5 font-mono text-[11px] font-semibold shadow-xl backdrop-blur-sm ${getHopBadgeClasses(hop.efficiency_pct)}`}
                >
                  <span>#{hop.hop_index}</span>
                  <span className="ml-1.5">{effRound}%</span>
                  {hop.efficiency_pct < 95 && (
                    <span className="ml-1.5 opacity-85">
                      {bufRound}m3
                    </span>
                  )}
                </div>
              </Html>
            )}
          </group>
        );
      })}
    </group>
  );
}

function PipeRoleMidpointCallout({
  overlay,
  splines,
  labelScale,
}: {
  overlay: DiagnosticFixOverlay3D;
  splines: SplineFlow3D[];
  labelScale: LabelScale3D;
}) {
  // Only synthesize a pipe midpoint callout for Mk.1 / Headlift overlays if no beacon already exists
  const shouldSynthesize =
    (overlay.kind === 'mk1_pipe_bottleneck' || overlay.kind === 'headlift_deficit') &&
    (overlay.beacons?.length ?? 0) === 0;

  const anchor = useMemo(() => {
    if (!shouldSynthesize) return null;
    const pipeIds = new Set(overlay.highlighted_pipe_ids ?? []);
    const matching = splines.filter((s) => pipeIds.has(s.actor_id));
    if (matching.length === 0) return null;

    // Pick the midpoint of the middle highlighted pipe
    const target = matching[Math.floor(matching.length / 2)];
    const pts = target.control_points ?? [];
    if (pts.length === 0) return null;
    const mid = pts[Math.floor(pts.length / 2)].pos_m;
    return [mid[0], mid[1] + 3.2, mid[2]] as [number, number, number];
  }, [shouldSynthesize, overlay.highlighted_pipe_ids, splines]);

  if (!anchor) return null;

  const isMk1 = overlay.kind === 'mk1_pipe_bottleneck';
  return (
    <Html
      position={anchor}
      center
      zIndexRange={[34, 15]}
      style={{ pointerEvents: 'none' }}
    >
      <div
        style={getScaleStyle(labelScale)}
        className={`whitespace-nowrap rounded-md border px-2.5 py-1 font-mono text-xs font-semibold shadow-2xl backdrop-blur-md ${
          isMk1
            ? 'border-rose-400 bg-rose-950/95 text-rose-100'
            : 'border-orange-400 bg-orange-950/95 text-orange-100'
        }`}
      >
        {isMk1 ? 'Upgrade Mk.1 -> Mk.2' : 'Add Pipeline Pump'}
      </div>
    </Html>
  );
}

export function FixOverlay3D({
  overlay,
  buildings,
  splines,
  labelScale,
}: {
  overlay: DiagnosticFixOverlay3D;
  buildings: BuildingInstance3D[];
  splines: SplineFlow3D[];
  labelScale: LabelScale3D;
}) {
  const buildingByActorId = useMemo(() => {
    const map = new Map<string, BuildingInstance3D>();
    for (const b of buildings) {
      map.set(b.actor_id, b);
    }
    return map;
  }, [buildings]);

  return (
    <group>
      {/* Machine hop heat markers & key hop Html badges */}
      {(overlay.machine_hops?.length ?? 0) > 0 && (
        <MachineHopOverlays
          hops={overlay.machine_hops}
          buildingByActorId={buildingByActorId}
          labelScale={labelScale}
        />
      )}

      {/* Pulsing 3D beacons + vertical light pillars + numbered Html callouts */}
      {(overlay.beacons ?? []).map((beacon) => (
        <BeaconMarker3D
          key={beacon.beacon_id}
          beacon={beacon}
          building={beacon.actor_id ? buildingByActorId.get(beacon.actor_id) : undefined}
          labelScale={labelScale}
        />
      ))}

      {/* Animated dashed bypass pipe / power wire 3D guide lines */}
      {(overlay.guide_lines ?? []).map((line) => (
        <GuideLine3D
          key={line.line_id}
          line={line}
          labelScale={labelScale}
        />
      ))}

      {/* Fallback midpoint callout for Mk.1 / Headlift overlays without explicit beacons */}
      <PipeRoleMidpointCallout
        overlay={overlay}
        splines={splines}
        labelScale={labelScale}
      />
    </group>
  );
}
