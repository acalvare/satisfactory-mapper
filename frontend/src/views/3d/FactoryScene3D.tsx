import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ComponentRef,
} from 'react';
import { Canvas, useFrame, useThree, type ThreeEvent } from '@react-three/fiber';
import { Grid, Html, OrbitControls } from '@react-three/drei';
import * as THREE from 'three';
import type { components } from '../../types/api';
import type {
  CameraPreset3D,
  ColorMode3D,
  LabelMode3D,
  LabelScale3D,
  Selected3DEntity,
} from '../../store/slices/view3dSlice';
import {
  buildSplineCurve,
  getCategory3DHex,
  getFlowSpeedMetersPerSec,
  getHealth3DHex,
  inferSplineFlowState,
  type BuildingInstance3D,
  type CubicHermitePathCurve,
  type FactoryLayout3D,
  type FloorElevationBounds,
  type FloorLevel3D,
  type FlowPulseState,
  type ItemPathHighlightSets,
  type LiftFlow3D,
  type SplineFlow3D,
} from './geometry3d';
import {
  ALL_ARCHETYPES,
  buildArchetypeGeometry,
  classifyBuildingArchetype,
  type ArchetypeKey,
} from './buildingGeometries';
import {
  FixOverlay3D,
  computeOverlayFocusSets,
  getPipeRolePalette,
  type DiagnosticFixOverlay3D,
  type OverlayCameraTarget,
} from './FixOverlay3D';

// Overlay types aligned with generated OpenAPI schemas in src/types/api.ts.
export type MachinePortIO3D = components['schemas']['MachinePortIO3D'];

export interface SplitterSortRule3D {
  output_index: number;
  direction: 'Left' | 'Center' | 'Right';
  item_class: string;
  item_name: string;
  color: string;
  is_special?: boolean;
}

export interface BoundaryCapItem3D {
  item_class: string;
  item_name: string;
  color: string;
}

export type BuildingInstance3DWithOverlays = BuildingInstance3D & {
  is_smart_splitter?: boolean;
  sort_rules?: SplitterSortRule3D[];
};

export function isSmartSplitterBuilding(
  b: BuildingInstance3DWithOverlays,
): boolean {
  if (b.is_smart_splitter) return true;
  const cls = (b.building_class || '').toLowerCase();
  const shortCls = (
    (b as { short_class?: string }).short_class || ''
  ).toLowerCase();
  return (
    cls.includes('splittersmart') ||
    cls.includes('splitterprogrammable') ||
    shortCls === 'build_conveyorattachmentsplittersmart_c' ||
    shortCls === 'build_conveyorattachmentsplitterprogrammable_c'
  );
}

export function getSpecialSortRuleKind(
  rule: SplitterSortRule3D,
): 'overflow' | 'any' | 'any_undefined' | 'none' | null {
  const nameLower = (rule.item_name || '').trim().toLowerCase();
  const clsLower = (rule.item_class || '').trim().toLowerCase();
  if (
    nameLower === 'none' ||
    clsLower === 'desc_none_c' ||
    clsLower.includes('fgnonedescriptor') ||
    clsLower.endsWith('.none')
  ) {
    return 'none';
  }
  if (
    nameLower === 'overflow' ||
    clsLower === 'desc_overflow_c' ||
    clsLower.includes('fgoverflowdescriptor')
  ) {
    return 'overflow';
  }
  if (
    nameLower === 'any undefined' ||
    clsLower === 'desc_anyundefined_c' ||
    clsLower.includes('fganyundefineddescriptor')
  ) {
    return 'any_undefined';
  }
  if (
    nameLower === 'any' ||
    nameLower === 'wildcard' ||
    clsLower === 'desc_wildcard_c' ||
    clsLower.includes('fgwildcarddescriptor')
  ) {
    return 'any';
  }
  return rule.is_special ? 'any' : null;
}

export interface StationVisitingTrain3D {
  train_id: string;
  train_name: string;
  is_docked?: boolean;
  consist_slots?:
    | Array<string | number | { vehicle_kind?: string; slot_index?: number }>
    | number;
}

export interface StationBayOverlay3D {
  platform_id: string;
  bay_index: number;
  kind: 'freight' | 'fluid' | string;
  mode: 'LOAD' | 'UNLOAD' | string;
  item_class?: string | null;
  item_name?: string | null;
  item_color?: string | null;
  fill_pct?: number | null;
  live_rate_per_min?: number | null;
  max_rate_per_min?: number | null;
  pos_m: [number, number, number];
  quat: [number, number, number, number];
  connected_spline_ids?: string[];
}

export interface StationOverlay3D {
  station_id: string;
  raw_name: string;
  concise_label: string;
  physical_direction: 'IN' | 'OUT' | 'MIXED' | 'import' | 'export' | 'mixed' | 'empty' | string;
  direction_mismatch?: boolean;
  pos_m: [number, number, number];
  quat: [number, number, number, number];
  total_live_rate_per_min: number;
  rate_unit?: 'items/min' | 'm3/min' | string;
  docked_train_id?: string | null;
  visiting_trains?: StationVisitingTrain3D[];
  bays?: StationBayOverlay3D[];
}

export interface RecipeBank3D {
  bank_id: string;
  floor_index: number;
  building_name: string;
  recipe_name: string;
  machine_count: number;
  avg_efficiency: number;
  health_status: string;
  pos_m: [number, number, number];
  input_summary?: string | null;
  output_summary?: string | null;
  output_item_class?: string | null;
  output_item_color?: string | null;
}

export interface BoundaryCap3D {
  cap_id: string;
  pos_m: [number, number, number];
  direction: [number, number, number];
  flow_role: 'source' | 'sink';
  kind: 'belt' | 'pipe';
  item_class?: string | null;
  item_name?: string | null;
  item_color?: string | null;
  label: string;
  detail?: string | null;
  items?: BoundaryCapItem3D[];
  is_mixed?: boolean;
  station_bay_label?: string | null;
}

type FactoryLayout3DWithOverlays = FactoryLayout3D & {
  stations_3d?: StationOverlay3D[];
  recipe_banks?: RecipeBank3D[];
  boundary_caps?: BoundaryCap3D[];
};

export interface FactoryScene3DProps {
  layout: FactoryLayout3D;
  visibleBuildings: BuildingInstance3D[];
  visibleSplines: SplineFlow3D[];
  visibleLifts: LiftFlow3D[];
  visibleFloors: FloorLevel3D[];
  colorMode: ColorMode3D;
  labelMode?: LabelMode3D;
  labelScale?: LabelScale3D;
  floorRange?: [number, number] | null;
  elevationBounds?: FloorElevationBounds | null;
  showFlowAnimation: boolean;
  showFloorSlabs: boolean;
  showStageLabels?: boolean;
  showStationLabels?: boolean;
  showSplitterTags?: boolean;
  highlightSets: ItemPathHighlightSets | null;
  selectedEntity: Selected3DEntity | null;
  onSelectEntity: (entity: Selected3DEntity | null) => void;
  selectedBoundaryCapId?: string | null;
  onSelectBoundaryCap?: (capId: string | null) => void;
  hoveredTrainId?: string | null;
  onHoverTrain?: (trainId: string | null) => void;
  onSelectTrain?: (trainId: string) => void;
  cameraPreset: CameraPreset3D;
  cameraPresetNonce: number;
  activeOverlay?: DiagnosticFixOverlay3D | null;
  overlayCameraTarget?: OverlayCameraTarget | null;
  onContextLost?: () => void;
}

const EMPTY_STRING_SET = new Set<string>();

const LABEL_SCALE_FACTORS: Record<LabelScale3D, number> = {
  sm: 0.88,
  md: 1.0,
  lg: 1.18,
};

function getLabelScaleStyle(
  labelScale: LabelScale3D,
  origin = 'center center',
): CSSProperties | undefined {
  const factor = LABEL_SCALE_FACTORS[labelScale] ?? 1.0;
  if (factor === 1.0) return undefined;
  return {
    transform: `scale(${factor})`,
    transformOrigin: origin,
  };
}

function safeQuat(q?: [number, number, number, number] | null): THREE.Quaternion {
  if (!q || q.length < 4) return new THREE.Quaternion();
  const quat = new THREE.Quaternion(
    Number.isFinite(q[0]) ? q[0] : 0,
    Number.isFinite(q[1]) ? q[1] : 0,
    Number.isFinite(q[2]) ? q[2] : 0,
    Number.isFinite(q[3]) ? q[3] : 1,
  );
  return quat.lengthSq() < 0.0001 ? new THREE.Quaternion() : quat.normalize();
}

function formatCompactRate(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '0';
  if (Math.abs(value) >= 100) return Math.round(value).toString();
  if (Math.abs(value) >= 10) return value.toFixed(1).replace(/\.0$/, '');
  return value.toFixed(1).replace(/\.0$/, '');
}

interface SceneBoundsInfo {
  center: THREE.Vector3;
  spanX: number;
  spanY: number;
  spanZ: number;
  radius: number;
}

function computeSceneBounds(layout: FactoryLayout3D): SceneBoundsInfo {
  const b = layout.bounds_m;
  const minX = Number.isFinite(b.min_x) ? b.min_x : -30;
  const maxX = Number.isFinite(b.max_x) ? b.max_x : 30;
  const minY = Number.isFinite(b.min_y) ? b.min_y : 0;
  const maxY = Number.isFinite(b.max_y) ? b.max_y : 20;
  const minZ = Number.isFinite(b.min_z) ? b.min_z : -30;
  const maxZ = Number.isFinite(b.max_z) ? b.max_z : 30;

  const spanX = Math.max(24, maxX - minX);
  const spanY = Math.max(12, maxY - minY);
  const spanZ = Math.max(24, maxZ - minZ);
  const center = new THREE.Vector3(
    (minX + maxX) * 0.5,
    (minY + maxY) * 0.35,
    (minZ + maxZ) * 0.5,
  );
  const radius = Math.max(28, Math.hypot(spanX, spanY, spanZ) * 0.65);
  return { center, spanX, spanY, spanZ, radius };
}

function InstancedBuildingGroup({
  archetype,
  buildings,
  colorMode,
  dimmed,
  dimOpacity = 0.18,
  actorColorOverrides = null,
  selectedActorId,
  onSelect,
  onHoverActor,
}: {
  archetype: ArchetypeKey;
  buildings: BuildingInstance3D[];
  colorMode: ColorMode3D;
  dimmed: boolean;
  dimOpacity?: number;
  actorColorOverrides?: Map<string, string> | null;
  selectedActorId: string | null;
  onSelect: (actorId: string) => void;
  onHoverActor?: (actorId: string | null) => void;
}) {
  const meshRef = useRef<THREE.InstancedMesh | null>(null);
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const geometry = useMemo(() => buildArchetypeGeometry(archetype), [archetype]);

  useEffect(() => {
    return () => {
      geometry.dispose();
    };
  }, [geometry]);

  useEffect(() => {
    setHoveredIdx(null);
  }, [buildings]);

  useLayoutEffect(() => {
    const mesh = meshRef.current;
    if (!mesh || buildings.length === 0) return;

    const dummy = new THREE.Object3D();
    const color = new THREE.Color();
    const dimBase = new THREE.Color('#1a2538');
    const selectedTint = new THREE.Color('#ffffff');

    for (let i = 0; i < buildings.length; i += 1) {
      const b = buildings[i];
      const sx = Math.max(1.0, b.size_m[0] || 4);
      const sy = Math.max(1.0, b.size_m[1] || 4);
      const sz = Math.max(1.0, b.size_m[2] || 4);

      // Archetype geometries are normalized to X/Z in [-0.5..0.5] and Y in [0..1]
      dummy.position.set(b.pos_m[0], b.pos_m[1], b.pos_m[2]);
      dummy.quaternion.set(
        b.quat[0] || 0,
        b.quat[1] || 0,
        b.quat[2] || 0,
        Number.isFinite(b.quat[3]) ? b.quat[3] : 1,
      );
      if (dummy.quaternion.lengthSq() < 0.0001) {
        dummy.quaternion.identity();
      } else {
        dummy.quaternion.normalize();
      }
      dummy.scale.set(sx * 0.94, sy * 0.96, sz * 0.94);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);

      const overrideHex = !dimmed ? actorColorOverrides?.get(b.actor_id) : undefined;
      const baseHex =
        overrideHex ??
        (colorMode === 'health'
          ? getHealth3DHex(b.health_status)
          : getCategory3DHex(b.category));
      color.set(baseHex);

      if (dimmed) {
        color.lerp(dimBase, 0.76);
      } else if (selectedActorId === b.actor_id) {
        color.lerp(selectedTint, 0.28);
      } else if (hoveredIdx === i) {
        color.lerp(selectedTint, 0.16);
      }
      mesh.setColorAt(i, color);
    }

    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) {
      mesh.instanceColor.needsUpdate = true;
    }
    mesh.computeBoundingSphere();
  }, [buildings, colorMode, dimmed, actorColorOverrides, selectedActorId, hoveredIdx]);

  if (buildings.length === 0) return null;

  const handleClick = (evt: ThreeEvent<MouseEvent>) => {
    evt.stopPropagation();
    if (evt.instanceId !== undefined && buildings[evt.instanceId]) {
      onSelect(buildings[evt.instanceId].actor_id);
    }
  };

  const handlePointerOver = (evt: ThreeEvent<PointerEvent>) => {
    evt.stopPropagation();
    if (evt.instanceId !== undefined && buildings[evt.instanceId]) {
      setHoveredIdx(evt.instanceId);
      onHoverActor?.(buildings[evt.instanceId].actor_id);
      document.body.style.cursor = 'pointer';
    }
  };

  const handlePointerOut = () => {
    setHoveredIdx(null);
    onHoverActor?.(null);
    document.body.style.cursor = 'auto';
  };

  return (
    <instancedMesh
      key={`${archetype}-${dimmed ? 'dim' : 'lit'}-${buildings.length}`}
      ref={meshRef}
      args={[geometry, undefined, buildings.length]}
      onClick={handleClick}
      onPointerOver={handlePointerOver}
      onPointerOut={handlePointerOut}
      castShadow={!dimmed}
      receiveShadow={!dimmed}
    >
      <meshStandardMaterial
        color="#ffffff"
        roughness={dimmed ? 0.85 : 0.44}
        metalness={dimmed ? 0.1 : 0.30}
        transparent={dimmed}
        opacity={dimmed ? dimOpacity : 0.96}
        depthWrite={!dimmed}
      />
    </instancedMesh>
  );
}

function SelectedBuildingOutline({ building }: { building: BuildingInstance3D }) {
  const sx = Math.max(1.0, building.size_m[0] || 4);
  const sy = Math.max(1.0, building.size_m[1] || 4);
  const sz = Math.max(1.0, building.size_m[2] || 4);

  const quat = useMemo(() => {
    const q = new THREE.Quaternion(
      building.quat[0] || 0,
      building.quat[1] || 0,
      building.quat[2] || 0,
      Number.isFinite(building.quat[3]) ? building.quat[3] : 1,
    );
    return q.lengthSq() < 0.0001 ? new THREE.Quaternion() : q.normalize();
  }, [building.quat]);

  const edgesGeo = useMemo(() => {
    const box = new THREE.BoxGeometry(sx + 0.5, sy + 0.5, sz + 0.5);
    const edges = new THREE.EdgesGeometry(box);
    box.dispose();
    return edges;
  }, [sx, sy, sz]);

  useEffect(() => {
    return () => {
      edgesGeo.dispose();
    };
  }, [edgesGeo]);

  return (
    <group
      position={[building.pos_m[0], building.pos_m[1] + sy * 0.5, building.pos_m[2]]}
      quaternion={quat}
    >
      <lineSegments geometry={edgesGeo}>
        <lineBasicMaterial color="#38bdf8" />
      </lineSegments>
    </group>
  );
}

function UnpoweredInferredRings({ buildings }: { buildings: BuildingInstance3D[] }) {
  const meshRef = useRef<THREE.InstancedMesh | null>(null);
  const unpowered = useMemo(
    () => buildings.filter((b) => b.health_status === 'unpowered'),
    [buildings],
  );

  const geometry = useMemo(() => new THREE.BoxGeometry(1, 1, 1), []);

  useEffect(() => {
    return () => {
      geometry.dispose();
    };
  }, [geometry]);

  useLayoutEffect(() => {
    const mesh = meshRef.current;
    if (!mesh || unpowered.length === 0) return;

    const dummy = new THREE.Object3D();
    for (let i = 0; i < unpowered.length; i += 1) {
      const b = unpowered[i];
      const sx = Math.max(1.0, b.size_m[0] || 4);
      const sy = Math.max(1.0, b.size_m[1] || 4);
      const sz = Math.max(1.0, b.size_m[2] || 4);
      dummy.position.set(b.pos_m[0], b.pos_m[1] + sy + 0.35, b.pos_m[2]);
      dummy.quaternion.set(
        b.quat[0] || 0,
        b.quat[1] || 0,
        b.quat[2] || 0,
        Number.isFinite(b.quat[3]) ? b.quat[3] : 1,
      );
      if (dummy.quaternion.lengthSq() < 0.0001) {
        dummy.quaternion.identity();
      } else {
        dummy.quaternion.normalize();
      }
      dummy.scale.set(sx * 0.88, 0.25, sz * 0.88);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);
    }
    mesh.instanceMatrix.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [unpowered]);

  if (unpowered.length === 0) return null;

  return (
    <instancedMesh
      key={`unpowered-cap-${unpowered.length}`}
      ref={meshRef}
      args={[geometry, undefined, unpowered.length]}
    >
      <meshBasicMaterial color="#cbd5e1" wireframe transparent opacity={0.65} />
    </instancedMesh>
  );
}

interface PreparedSpline {
  spline: SplineFlow3D;
  curve: CubicHermitePathCurve;
  length: number;
  flowState: FlowPulseState;
  dimmed: boolean;
  selected: boolean;
  trainHighlighted: boolean;
  fixPipeRole: string | null;
}

function SplineTubeItem({
  prepared,
  onSelect,
}: {
  prepared: PreparedSpline;
  onSelect: (actorId: string) => void;
}) {
  const { spline, curve, dimmed, selected, trainHighlighted, fixPipeRole } = prepared;
  const matRef = useRef<THREE.MeshStandardMaterial | null>(null);
  const radius = spline.kind === 'pipe' ? 0.38 : 0.52;
  const effectiveRadius = fixPipeRole
    ? radius * 1.72
    : trainHighlighted
      ? radius * 1.28
      : radius;
  const tubularSegments = Math.max(10, Math.min(48, Math.round(prepared.length * 1.4)));
  const radialSegments = spline.kind === 'pipe' ? 10 : 6;

  const geometry = useMemo(
    () => new THREE.TubeGeometry(curve, tubularSegments, effectiveRadius, radialSegments, false),
    [curve, tubularSegments, effectiveRadius, radialSegments],
  );

  useEffect(() => {
    return () => {
      geometry.dispose();
    };
  }, [geometry]);

  const fixPalette = useMemo(
    () => (fixPipeRole ? getPipeRolePalette(fixPipeRole) : null),
    [fixPipeRole],
  );
  const baseColorObj = useMemo(
    () => (fixPalette ? new THREE.Color(fixPalette.base) : null),
    [fixPalette],
  );
  const pulseColorObj = useMemo(
    () => (fixPalette ? new THREE.Color(fixPalette.pulse) : null),
    [fixPalette],
  );
  const animColorObj = useMemo(() => new THREE.Color(), []);

  useFrame(({ clock }) => {
    if (!fixPipeRole || !matRef.current || !baseColorObj || !pulseColorObj) return;
    const wave = 0.5 + 0.5 * Math.sin(clock.getElapsedTime() * 5.0);
    animColorObj.copy(baseColorObj).lerp(pulseColorObj, wave);
    matRef.current.color.copy(animColorObj);
    matRef.current.emissive.copy(animColorObj);
    matRef.current.emissiveIntensity = 0.55 + 0.65 * wave;
  });

  const color = useMemo(() => {
    if (selected) return '#38bdf8';
    if (fixPalette) return fixPalette.base;
    if (trainHighlighted) return spline.traced_color || '#38bdf8';
    if (dimmed) return '#1e293b';
    return spline.traced_color || '#64748b';
  }, [selected, fixPalette, trainHighlighted, dimmed, spline.traced_color]);

  return (
    <mesh
      geometry={geometry}
      onClick={(evt) => {
        evt.stopPropagation();
        onSelect(spline.actor_id);
      }}
      onPointerOver={(evt) => {
        evt.stopPropagation();
        document.body.style.cursor = 'pointer';
      }}
      onPointerOut={() => {
        document.body.style.cursor = 'auto';
      }}
    >
      <meshStandardMaterial
        ref={matRef}
        color={color}
        emissive={
          selected
            ? '#0ea5e9'
            : fixPalette
              ? fixPalette.base
              : trainHighlighted
                ? color
                : dimmed
                  ? '#000000'
                  : color
        }
        emissiveIntensity={
          selected ? 0.45 : fixPalette ? 0.85 : trainHighlighted ? 0.58 : dimmed ? 0 : 0.16
        }
        roughness={fixPalette ? 0.25 : 0.4}
        metalness={fixPalette ? 0.2 : 0.35}
        toneMapped={!fixPalette}
        transparent={dimmed}
        opacity={dimmed ? 0.14 : 0.94}
        depthWrite={!dimmed}
      />
    </mesh>
  );
}

interface PreparedLift {
  lift: LiftFlow3D;
  bottom: THREE.Vector3;
  top: THREE.Vector3;
  height: number;
  flowState: FlowPulseState;
  dimmed: boolean;
  selected: boolean;
}

function LiftColumnItem({
  prepared,
  onSelect,
}: {
  prepared: PreparedLift;
  onSelect: (actorId: string) => void;
}) {
  const { lift, bottom, top, height, dimmed, selected } = prepared;
  const mid = useMemo(
    () => new THREE.Vector3().addVectors(bottom, top).multiplyScalar(0.5),
    [bottom, top],
  );
  const quat = useMemo(() => {
    const q = new THREE.Quaternion(
      lift.quat[0] || 0,
      lift.quat[1] || 0,
      lift.quat[2] || 0,
      Number.isFinite(lift.quat[3]) ? lift.quat[3] : 1,
    );
    return q.lengthSq() < 0.0001 ? new THREE.Quaternion() : q.normalize();
  }, [lift.quat]);

  const color = selected ? '#38bdf8' : dimmed ? '#1e293b' : lift.traced_color || '#64748b';

  return (
    <group
      position={[mid.x, mid.y, mid.z]}
      quaternion={quat}
      onClick={(evt) => {
        evt.stopPropagation();
        onSelect(lift.actor_id);
      }}
      onPointerOver={(evt) => {
        evt.stopPropagation();
        document.body.style.cursor = 'pointer';
      }}
      onPointerOut={() => {
        document.body.style.cursor = 'auto';
      }}
    >
      <mesh>
        <boxGeometry args={[1.6, Math.max(1.0, height), 1.6]} />
        <meshStandardMaterial
          color={color}
          emissive={selected ? '#0ea5e9' : dimmed ? '#000000' : color}
          emissiveIntensity={selected ? 0.45 : dimmed ? 0 : 0.14}
          roughness={0.42}
          metalness={0.35}
          transparent
          opacity={dimmed ? 0.15 : 0.72}
          depthWrite={!dimmed}
        />
      </mesh>
    </group>
  );
}

interface PulseDescriptor {
  kind: 'spline' | 'lift';
  splineCurve?: CubicHermitePathCurve;
  liftBottom?: THREE.Vector3;
  liftTop?: THREE.Vector3;
  length: number;
  speed: number;
  phaseOffset: number;
  color: THREE.Color;
  flowState: FlowPulseState;
  isPipe: boolean;
}

function FlowPulsesLayer({
  preparedSplines,
  preparedLifts,
  animate,
}: {
  preparedSplines: PreparedSpline[];
  preparedLifts: PreparedLift[];
  animate: boolean;
}) {
  const meshRef = useRef<THREE.InstancedMesh | null>(null);
  const clockRef = useRef(0);

  const pulses = useMemo<PulseDescriptor[]>(() => {
    const list: PulseDescriptor[] = [];
    const maxTotalPulses = 1400;

    for (const ps of preparedSplines) {
      if (ps.dimmed) continue;
      const count = Math.max(1, Math.min(8, Math.floor(ps.length / 4.2)));
      const speed = getFlowSpeedMetersPerSec(ps.spline.kind, ps.spline.tier, ps.spline.max_rate);
      const baseColor = new THREE.Color(
        ps.flowState === 'stalled'
          ? '#64748b'
          : ps.spline.traced_color || '#38bdf8',
      );
      if (ps.flowState === 'active') {
        baseColor.lerp(new THREE.Color('#ffffff'), 0.25);
      }

      for (let i = 0; i < count; i += 1) {
        if (list.length >= maxTotalPulses) break;
        list.push({
          kind: 'spline',
          splineCurve: ps.curve,
          length: Math.max(1, ps.length),
          speed,
          phaseOffset: i / count,
          color: baseColor,
          flowState: ps.flowState,
          isPipe: ps.spline.kind === 'pipe',
        });
      }
      if (list.length >= maxTotalPulses) break;
    }

    for (const pl of preparedLifts) {
      if (pl.dimmed || list.length >= maxTotalPulses) continue;
      const count = Math.max(1, Math.min(5, Math.floor(pl.height / 3.5)));
      const speed = getFlowSpeedMetersPerSec('belt', pl.lift.tier, pl.lift.max_rate);
      const baseColor = new THREE.Color(
        pl.flowState === 'stalled'
          ? '#64748b'
          : pl.lift.traced_color || '#38bdf8',
      );
      if (pl.flowState === 'active') {
        baseColor.lerp(new THREE.Color('#ffffff'), 0.25);
      }

      for (let i = 0; i < count; i += 1) {
        if (list.length >= maxTotalPulses) break;
        list.push({
          kind: 'lift',
          liftBottom: pl.bottom,
          liftTop: pl.top,
          length: Math.max(1, pl.height),
          speed,
          phaseOffset: i / count,
          color: baseColor,
          flowState: pl.flowState,
          isPipe: false,
        });
      }
    }

    return list;
  }, [preparedSplines, preparedLifts]);

  const geometry = useMemo(() => new THREE.ConeGeometry(0.42, 1.05, 8), []);
  const upAxis = useMemo(() => new THREE.Vector3(0, 1, 0), []);
  const dummy = useMemo(() => new THREE.Object3D(), []);
  const pos = useMemo(() => new THREE.Vector3(), []);
  const tangent = useMemo(() => new THREE.Vector3(), []);
  const warnColor = useMemo(() => new THREE.Color('#f59e0b'), []);
  const tmpColor = useMemo(() => new THREE.Color(), []);

  useEffect(() => {
    return () => {
      geometry.dispose();
    };
  }, [geometry]);

  const updateInstances = (elapsed: number) => {
    const mesh = meshRef.current;
    if (!mesh || pulses.length === 0) return;

    const warnWave = 0.5 + 0.5 * Math.sin(elapsed * 5.2);

    for (let i = 0; i < pulses.length; i += 1) {
      const p = pulses[i];
      const speedMult =
        p.flowState === 'stalled' ? 0 : p.flowState === 'warning' ? 0.35 : 1.0;
      const t = (p.phaseOffset + (elapsed * p.speed * speedMult) / p.length) % 1;

      if (p.kind === 'spline' && p.splineCurve) {
        p.splineCurve.getPoint(t, pos);
        const tNext = Math.min(1, t + 0.02);
        const tPrev = Math.max(0, t - 0.02);
        p.splineCurve.getPoint(tNext, tangent);
        const back = p.splineCurve.getPoint(tPrev, new THREE.Vector3());
        tangent.sub(back);
        if (tangent.lengthSq() > 0.0001) {
          tangent.normalize();
        } else {
          tangent.set(0, 0, 1);
        }
        dummy.position.copy(pos);
        dummy.quaternion.setFromUnitVectors(upAxis, tangent);
      } else if (p.kind === 'lift' && p.liftBottom && p.liftTop) {
        pos.lerpVectors(p.liftBottom, p.liftTop, t);
        tangent.subVectors(p.liftTop, p.liftBottom).normalize();
        dummy.position.copy(pos);
        dummy.quaternion.setFromUnitVectors(upAxis, tangent);
      }

      const scaleBase = p.isPipe ? 0.82 : 1.0;
      const pulseScale =
        p.flowState === 'warning'
          ? scaleBase * (0.8 + 0.35 * warnWave)
          : p.flowState === 'stalled'
            ? scaleBase * 0.65
            : scaleBase;
      dummy.scale.set(pulseScale, pulseScale * 1.1, pulseScale);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);

      tmpColor.copy(p.color);
      if (p.flowState === 'warning') {
        tmpColor.lerp(warnColor, 0.35 + 0.45 * warnWave);
      }
      mesh.setColorAt(i, tmpColor);
    }

    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) {
      mesh.instanceColor.needsUpdate = true;
    }
  };

  useLayoutEffect(() => {
    updateInstances(clockRef.current);
  }, [pulses]);

  useFrame((_, delta) => {
    if (animate) {
      clockRef.current += Math.min(delta, 0.05);
    }
    updateInstances(clockRef.current);
  });

  if (pulses.length === 0) return null;

  return (
    <instancedMesh
      key={`flow-pulses-${pulses.length}`}
      ref={meshRef}
      args={[geometry, undefined, pulses.length]}
    >
      <meshBasicMaterial color="#ffffff" toneMapped={false} />
    </instancedMesh>
  );
}

function FloorSlabsLayer({
  floors,
  bounds,
  labelMode,
  labelScale,
}: {
  floors: FloorLevel3D[];
  bounds: SceneBoundsInfo;
  labelMode: LabelMode3D;
  labelScale: LabelScale3D;
}) {
  const slabWidth = bounds.spanX + 16;
  const slabDepth = bounds.spanZ + 16;

  const borderGeo = useMemo(() => {
    const plane = new THREE.PlaneGeometry(slabWidth, slabDepth);
    const edges = new THREE.EdgesGeometry(plane);
    plane.dispose();
    return edges;
  }, [slabWidth, slabDepth]);

  useEffect(() => {
    return () => {
      borderGeo.dispose();
    };
  }, [borderGeo]);

  return (
    <group>
      {floors.map((floor) => (
        <group
          key={floor.level_index}
          position={[bounds.center.x, floor.z_m - 0.15, bounds.center.z]}
        >
          <mesh rotation={[-Math.PI / 2, 0, 0]} receiveShadow>
            <planeGeometry args={[slabWidth, slabDepth]} />
            <meshStandardMaterial
              color="#111d30"
              roughness={0.9}
              metalness={0.1}
              transparent
              opacity={0.34}
              side={THREE.DoubleSide}
              depthWrite={false}
            />
          </mesh>
          <lineSegments rotation={[-Math.PI / 2, 0, 0]} geometry={borderGeo}>
            <lineBasicMaterial color="#2c4466" transparent opacity={0.65} />
          </lineSegments>
          {labelMode !== 'off' && (
            <Html
              position={[-slabWidth * 0.5 + 2, 0.4, -slabDepth * 0.5 + 2]}
              zIndexRange={[20, 0]}
              style={{ pointerEvents: 'none' }}
            >
              <div
                style={getLabelScaleStyle(labelScale, 'left top')}
                className="whitespace-nowrap rounded border border-sky-500/40 bg-[#080d16]/92 px-2.5 py-1 font-mono text-xs font-medium text-sky-200 shadow-lg backdrop-blur-sm"
              >
                {floor.label} ({floor.machine_count})
              </div>
            </Html>
          )}
        </group>
      ))}
    </group>
  );
}

function CameraController({
  bounds,
  preset,
  presetNonce,
  factoryId,
  overlayCameraTarget = null,
}: {
  bounds: SceneBoundsInfo;
  preset: CameraPreset3D;
  presetNonce: number;
  factoryId: string;
  overlayCameraTarget?: OverlayCameraTarget | null;
}) {
  const { camera } = useThree();
  const controlsRef = useRef<ComponentRef<typeof OrbitControls> | null>(null);
  const lastPresetNonceRef = useRef<number>(presetNonce);
  const lastFactoryIdRef = useRef<string | null>(null);
  const lastOverlayNonceRef = useRef<number>(-1);
  const overlayTargetRef = useRef<OverlayCameraTarget | null>(overlayCameraTarget);
  overlayTargetRef.current = overlayCameraTarget;
  const animRef = useRef<{
    active: boolean;
    targetPos: THREE.Vector3;
    targetLook: THREE.Vector3;
  }>({
    active: false,
    targetPos: new THREE.Vector3(),
    targetLook: new THREE.Vector3(),
  });

  useEffect(() => {
    const isFactoryChange = lastFactoryIdRef.current !== factoryId;
    const isExplicitPreset = lastPresetNonceRef.current !== presetNonce;
    lastFactoryIdRef.current = factoryId;
    lastPresetNonceRef.current = presetNonce;

    // If an overlay focus target is already active on initial factory load, let overlay framing win
    if (isFactoryChange && !isExplicitPreset && overlayTargetRef.current) {
      return;
    }

    const dist = Math.max(45, bounds.radius * 1.45);
    const look = bounds.center.clone();
    const nextPos = new THREE.Vector3();

    if (preset === 'top') {
      nextPos.set(look.x, look.y + dist * 1.45, look.z + 0.01);
    } else {
      // Both 'isometric' and 'reset' frame the factory from an elevated 45-deg CAD angle
      nextPos.set(
        look.x + dist * 0.78,
        look.y + dist * 0.68,
        look.z + dist * 0.78,
      );
    }

    animRef.current = {
      active: true,
      targetPos: nextPos,
      targetLook: look,
    };
  }, [bounds.center, bounds.radius, preset, presetNonce, factoryId]);

  useEffect(() => {
    if (!overlayCameraTarget) return;
    if (lastOverlayNonceRef.current === overlayCameraTarget.nonce) return;
    lastOverlayNonceRef.current = overlayCameraTarget.nonce;

    const look = new THREE.Vector3(
      overlayCameraTarget.pos[0],
      overlayCameraTarget.pos[1],
      overlayCameraTarget.pos[2],
    );
    const nextPos = new THREE.Vector3();

    if (overlayCameraTarget.radius && overlayCameraTarget.radius > 0) {
      const dist = Math.max(26, overlayCameraTarget.radius * 1.5);
      nextPos.set(
        look.x + dist * 0.74,
        look.y + dist * 0.64,
        look.z + dist * 0.74,
      );
    } else {
      // Preserve current horizontal viewing azimuth when stepping between fix targets
      const dist = 28;
      const curTarget = controlsRef.current?.target ?? bounds.center;
      const dx = camera.position.x - curTarget.x;
      const dz = camera.position.z - curTarget.z;
      const horizLen = Math.hypot(dx, dz);
      const dirX = horizLen > 1 ? dx / horizLen : 0.707;
      const dirZ = horizLen > 1 ? dz / horizLen : 0.707;
      nextPos.set(
        look.x + dirX * dist * 0.86,
        look.y + dist * 0.62,
        look.z + dirZ * dist * 0.86,
      );
    }

    animRef.current = {
      active: true,
      targetPos: nextPos,
      targetLook: look,
    };
  }, [overlayCameraTarget, camera, bounds.center]);

  useFrame((_, delta) => {
    if (!animRef.current.active) return;
    const step = Math.min(1, delta * 7.5);
    camera.position.lerp(animRef.current.targetPos, step);
    if (controlsRef.current) {
      controlsRef.current.target.lerp(animRef.current.targetLook, step);
      controlsRef.current.update();
    } else {
      camera.lookAt(animRef.current.targetLook);
    }
    if (
      camera.position.distanceTo(animRef.current.targetPos) < 0.25 &&
      (!controlsRef.current ||
        controlsRef.current.target.distanceTo(animRef.current.targetLook) < 0.25)
    ) {
      animRef.current.active = false;
    }
  });

  return (
    <OrbitControls
      ref={controlsRef}
      makeDefault
      enableDamping
      dampingFactor={0.08}
      minDistance={8}
      maxDistance={Math.max(400, bounds.radius * 6)}
      maxPolarAngle={Math.PI * 0.495}
      onStart={() => {
        animRef.current.active = false;
      }}
    />
  );
}

function OutputItemAccentCaps({
  buildings,
  highlightSets,
}: {
  buildings: BuildingInstance3DWithOverlays[];
  highlightSets: ItemPathHighlightSets | null;
}) {
  const meshRef = useRef<THREE.InstancedMesh | null>(null);

  const accented = useMemo(() => {
    return buildings.filter((b) => {
      const hex = b.output_item_color;
      return typeof hex === 'string' && hex.trim().length > 0;
    });
  }, [buildings]);

  const geometry = useMemo(() => new THREE.BoxGeometry(1, 1, 1), []);

  useEffect(() => {
    return () => {
      geometry.dispose();
    };
  }, [geometry]);

  useLayoutEffect(() => {
    const mesh = meshRef.current;
    if (!mesh || accented.length === 0) return;

    const dummy = new THREE.Object3D();
    const color = new THREE.Color();
    const dimColor = new THREE.Color('#1a2538');

    for (let i = 0; i < accented.length; i += 1) {
      const b = accented[i];
      const sx = Math.max(1.0, b.size_m[0] || 4);
      const sy = Math.max(1.0, b.size_m[1] || 4);
      const sz = Math.max(1.0, b.size_m[2] || 4);
      const capW = Math.min(Math.max(1.4, sx * 0.54), 5.2);
      const capD = Math.min(Math.max(1.4, sz * 0.54), 5.2);
      const capH = Math.min(Math.max(0.28, sy * 0.045), 0.52);

      dummy.position.set(
        b.pos_m[0],
        b.pos_m[1] + sy * 0.96 + capH * 0.5 + 0.08,
        b.pos_m[2],
      );
      dummy.quaternion.copy(safeQuat(b.quat));
      dummy.scale.set(capW, capH, capD);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);

      const isDimmed =
        highlightSets !== null && !highlightSets.buildingIds.has(b.actor_id);
      color.set(b.output_item_color || '#38bdf8');
      if (isDimmed) {
        color.lerp(dimColor, 0.78);
      }
      mesh.setColorAt(i, color);
    }

    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) {
      mesh.instanceColor.needsUpdate = true;
    }
    mesh.computeBoundingSphere();
  }, [accented, highlightSets]);

  if (accented.length === 0) return null;

  return (
    <instancedMesh
      key={`output-accent-caps-${accented.length}`}
      ref={meshRef}
      args={[geometry, undefined, accented.length]}
    >
      <meshStandardMaterial
        color="#ffffff"
        roughness={0.28}
        metalness={0.14}
        toneMapped={false}
      />
    </instancedMesh>
  );
}

function resolveConsistKinds(
  train: StationVisitingTrain3D | null | undefined,
  bayCount: number,
): Array<'locomotive' | 'wagon'> {
  const slots = train?.consist_slots;
  if (Array.isArray(slots) && slots.length > 0) {
    return slots.map((entry, idx) => {
      if (typeof entry === 'string') {
        const s = entry.trim().toLowerCase();
        return s === 'l' || s === 'lr' || s.includes('loco') ? 'locomotive' : 'wagon';
      }
      if (typeof entry === 'object' && entry !== null) {
        const kind = (entry.vehicle_kind || '').toLowerCase();
        if (kind.includes('loco')) return 'locomotive';
        return 'wagon';
      }
      return idx === 0 ? 'locomotive' : 'wagon';
    });
  }
  if (typeof slots === 'number' && slots > 0) {
    const count = Math.min(12, Math.max(1, Math.round(slots)));
    return Array.from({ length: count }, (_, idx) =>
      idx === 0 ? 'locomotive' : 'wagon',
    );
  }
  const wagonCount = Math.max(1, Math.min(8, bayCount));
  return ['locomotive', ...Array.from({ length: wagonCount }, () => 'wagon' as const)];
}

function StationGhostConsist({
  station,
  train,
  emphasized,
}: {
  station: StationOverlay3D;
  train: StationVisitingTrain3D | null;
  emphasized: boolean;
}) {
  const stationQuat = useMemo(() => safeQuat(station.quat), [station.quat]);
  const sortedBays = useMemo(
    () => [...(station.bays ?? [])].sort((a, b) => a.bay_index - b.bay_index),
    [station.bays],
  );

  const carTransforms = useMemo(() => {
    const kinds = resolveConsistKinds(train, sortedBays.length);
    const stationPos = new THREE.Vector3(...station.pos_m);

    // Derive step vector from station head toward Bay 1 (16m per platform)
    let stepVec: THREE.Vector3;
    if (sortedBays.length > 0) {
      const bay0Pos = new THREE.Vector3(...sortedBays[0].pos_m);
      const diff = bay0Pos.clone().sub(stationPos);
      if (diff.lengthSq() > 1) {
        stepVec = diff.normalize().multiplyScalar(16);
      } else {
        stepVec = new THREE.Vector3(16, 0, 0).applyQuaternion(stationQuat);
      }
    } else {
      stepVec = new THREE.Vector3(16, 0, 0).applyQuaternion(stationQuat);
    }

    const railLocalOffset = new THREE.Vector3(0, 7.1, 8.16);
    const results: Array<{
      key: string;
      kind: 'locomotive' | 'wagon';
      position: [number, number, number];
      quaternion: THREE.Quaternion;
    }> = [];

    for (let idx = 0; idx < kinds.length; idx += 1) {
      const kind = kinds[idx];
      let basePos: THREE.Vector3;
      let q: THREE.Quaternion;

      if (idx === 0) {
        basePos = stationPos.clone();
        q = stationQuat.clone();
      } else {
        const matchedBay =
          sortedBays.find((b) => b.bay_index === idx) ?? sortedBays[idx - 1];
        if (matchedBay) {
          basePos = new THREE.Vector3(...matchedBay.pos_m);
          q = safeQuat(matchedBay.quat);
        } else {
          basePos = stationPos.clone().addScaledVector(stepVec, idx);
          q = stationQuat.clone();
        }
      }

      const worldOffset = railLocalOffset.clone().applyQuaternion(q);
      basePos.add(worldOffset);

      results.push({
        key: `${station.station_id}-ghost-${idx}`,
        kind,
        position: [basePos.x, basePos.y, basePos.z],
        quaternion: q,
      });
    }

    return results;
  }, [station.station_id, station.pos_m, stationQuat, sortedBays, train]);

  const locoEdges = useMemo(() => {
    const b = new THREE.BoxGeometry(14.4, 4.6, 4.8);
    const e = new THREE.EdgesGeometry(b);
    b.dispose();
    return e;
  }, []);

  const wagonEdges = useMemo(() => {
    const b = new THREE.BoxGeometry(14.2, 4.1, 4.5);
    const e = new THREE.EdgesGeometry(b);
    b.dispose();
    return e;
  }, []);

  useEffect(() => {
    return () => {
      locoEdges.dispose();
      wagonEdges.dispose();
    };
  }, [locoEdges, wagonEdges]);

  const bodyColor = emphasized ? '#38bdf8' : '#7dd3fc';
  const accentColor = emphasized ? '#f59e0b' : '#38bdf8';
  const opacity = emphasized ? 0.36 : 0.20;
  const edgeOpacity = emphasized ? 0.85 : 0.45;

  return (
    <group>
      {carTransforms.map((car) => (
        <group
          key={car.key}
          position={car.position}
          quaternion={car.quaternion}
        >
          {car.kind === 'locomotive' ? (
            <>
              <mesh>
                <boxGeometry args={[14.4, 4.6, 4.8]} />
                <meshStandardMaterial
                  color={accentColor}
                  emissive={accentColor}
                  emissiveIntensity={emphasized ? 0.55 : 0.3}
                  transparent
                  opacity={opacity}
                  depthWrite={false}
                />
              </mesh>
              <mesh position={[-5.2, 1.4, 0]}>
                <boxGeometry args={[3.4, 2.0, 4.2]} />
                <meshStandardMaterial
                  color="#f8fafc"
                  emissive={bodyColor}
                  emissiveIntensity={0.45}
                  transparent
                  opacity={opacity + 0.1}
                  depthWrite={false}
                />
              </mesh>
              <lineSegments geometry={locoEdges}>
                <lineBasicMaterial
                  color={accentColor}
                  transparent
                  opacity={edgeOpacity}
                />
              </lineSegments>
            </>
          ) : (
            <>
              <mesh>
                <boxGeometry args={[14.2, 4.1, 4.5]} />
                <meshStandardMaterial
                  color={bodyColor}
                  emissive={bodyColor}
                  emissiveIntensity={emphasized ? 0.48 : 0.22}
                  transparent
                  opacity={opacity}
                  depthWrite={false}
                />
              </mesh>
              <lineSegments geometry={wagonEdges}>
                <lineBasicMaterial
                  color={bodyColor}
                  transparent
                  opacity={edgeOpacity}
                />
              </lineSegments>
            </>
          )}
        </group>
      ))}
    </group>
  );
}

function StationBayVisual({
  bay,
  labelMode,
  labelScale,
  highlighted,
}: {
  bay: StationBayOverlay3D;
  labelMode: LabelMode3D;
  labelScale: LabelScale3D;
  highlighted: boolean;
}) {
  const quat = useMemo(() => safeQuat(bay.quat), [bay.quat]);
  const isUnload = bay.mode.toUpperCase() === 'UNLOAD';
  const modeColor = isUnload ? '#38bdf8' : '#10b981';
  const fillPct = Math.max(0, Math.min(100, Number(bay.fill_pct ?? 0)));
  const fillFrac = fillPct / 100;
  const barColor =
    fillPct >= 97
      ? '#f59e0b'
      : bay.item_color || modeColor;
  const barMaxWidth = 11.4;
  const filledWidth = Math.max(0.18, barMaxWidth * fillFrac);

  const highlightRingGeo = useMemo(() => {
    const plane = new THREE.BoxGeometry(16.6, 0.8, 34.6);
    const edges = new THREE.EdgesGeometry(plane);
    plane.dispose();
    return edges;
  }, []);

  useEffect(() => {
    return () => {
      highlightRingGeo.dispose();
    };
  }, [highlightRingGeo]);

  // Arrow points into factory (-Z) for UNLOAD, toward track (+Z) for LOAD
  const arrowRotX = isUnload ? -Math.PI * 0.5 : Math.PI * 0.5;
  const coneZ = isUnload ? -4.2 : 4.2;
  const shaftZ = isUnload ? 0.6 : -0.6;

  return (
    <group position={bay.pos_m} quaternion={quat}>
      {/* Pure WebGL 3D directional arrow/chevron above platform gantry */}
      <group position={[0, 21.4, -0.5]}>
        <mesh position={[0, 0, shaftZ]}>
          <boxGeometry args={[2.0, 0.65, 5.4]} />
          <meshStandardMaterial
            color={modeColor}
            emissive={modeColor}
            emissiveIntensity={highlighted ? 0.95 : 0.5}
            roughness={0.25}
            toneMapped={false}
          />
        </mesh>
        <mesh position={[0, 0, coneZ]} rotation={[arrowRotX, 0, 0]}>
          <coneGeometry args={[2.6, 4.4, 4]} />
          <meshStandardMaterial
            color={modeColor}
            emissive={modeColor}
            emissiveIntensity={highlighted ? 1.0 : 0.55}
            roughness={0.25}
            toneMapped={false}
          />
        </mesh>
      </group>

      {/* Pure WebGL 3D live buffer fill bar (0..100%) atop rear buffer wing */}
      <group position={[0, 20.8, -11.4]}>
        <mesh>
          <boxGeometry args={[barMaxWidth + 0.8, 1.15, 1.9]} />
          <meshStandardMaterial
            color="#0c1320"
            roughness={0.7}
            metalness={0.2}
          />
        </mesh>
        {fillPct > 0.2 && (
          <mesh
            position={[-barMaxWidth * 0.5 + filledWidth * 0.5, 0.16, 0]}
          >
            <boxGeometry args={[filledWidth, 0.98, 1.48]} />
            <meshStandardMaterial
              color={barColor}
              emissive={barColor}
              emissiveIntensity={highlighted ? 0.72 : 0.42}
              roughness={0.25}
              toneMapped={false}
            />
          </mesh>
        )}
      </group>

      {/* Hovered visiting-train bay highlight frame */}
      {highlighted && (
        <lineSegments position={[0, 2.0, 0]} geometry={highlightRingGeo}>
          <lineBasicMaterial color="#38bdf8" />
        </lineSegments>
      )}

      {/* Compact floating bay item + throughput callout in stations_rows mode */}
      {labelMode === 'stations_rows' && (
        <Html
          position={[0, 24.6, -9.8]}
          center
          zIndexRange={[20, 0]}
          style={{ pointerEvents: 'none' }}
        >
          <div
            style={getLabelScaleStyle(labelScale)}
            className={`whitespace-nowrap rounded border px-2 py-1 font-mono text-xs shadow-lg backdrop-blur-sm ${
              highlighted
                ? 'border-sky-400 bg-[#071324]/95 text-sky-100'
                : 'border-[#253650] bg-[#080d16]/92 text-slate-200'
            }`}
          >
            <div className="flex items-center gap-1.5">
              <span
                className={`rounded px-1.5 py-0.5 text-[11px] font-semibold leading-none ${
                  isUnload
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'bg-emerald-500/20 text-emerald-300'
                }`}
              >
                B{bay.bay_index} {isUnload ? 'UNLOAD' : 'LOAD'}
              </span>
              {bay.item_color && (
                <span
                  className="inline-block h-2.5 w-2.5 shrink-0 rounded-full"
                  style={{ backgroundColor: bay.item_color }}
                />
              )}
              <span className="max-w-[140px] truncate font-medium text-slate-100">
                {bay.item_name || 'Empty'}
              </span>
            </div>
            <div className="mt-0.5 flex items-center justify-between gap-2.5 text-[11px] text-slate-300">
              <span>
                {formatCompactRate(bay.live_rate_per_min)}
                {bay.kind === 'fluid' ? ' m3/m' : '/m'}
              </span>
              <span className={fillPct >= 95 ? 'text-amber-300' : 'text-slate-300'}>
                {Math.round(fillPct)}% buf
              </span>
            </div>
          </div>
        </Html>
      )}
    </group>
  );
}

function StationsOverlayLayer({
  stations,
  labelMode,
  labelScale,
  elevationBounds,
  hoveredTrainId,
  highlightedBayIds,
  onHoverTrain,
  onSelectTrain,
}: {
  stations: StationOverlay3D[];
  labelMode: LabelMode3D;
  labelScale: LabelScale3D;
  elevationBounds: FloorElevationBounds | null;
  hoveredTrainId: string | null;
  highlightedBayIds: Set<string>;
  onHoverTrain?: (trainId: string | null) => void;
  onSelectTrain?: (trainId: string) => void;
}) {
  const visibleStations = useMemo(() => {
    if (!elevationBounds) return stations;
    return stations.filter((st) => {
      const y = st.pos_m[1];
      if (y >= elevationBounds.minY - 2 && y <= elevationBounds.maxY + 20) {
        return true;
      }
      return (st.bays ?? []).some(
        (b) =>
          b.pos_m[1] >= elevationBounds.minY - 2 &&
          b.pos_m[1] <= elevationBounds.maxY + 20,
      );
    });
  }, [stations, elevationBounds]);

  if (visibleStations.length === 0) return null;

  return (
    <group>
      {visibleStations.map((station) => {
        const visiting = station.visiting_trains ?? [];
        const hoveredVisitingTrain = hoveredTrainId
          ? visiting.find((t) => t.train_id === hoveredTrainId) ?? null
          : null;
        const dockedVisitingTrain = station.docked_train_id
          ? visiting.find((t) => t.train_id === station.docked_train_id) ??
            visiting.find((t) => t.is_docked) ??
            null
          : visiting.find((t) => t.is_docked) ?? null;
        const showGhost = Boolean(hoveredVisitingTrain) || Boolean(station.docked_train_id) || Boolean(dockedVisitingTrain);
        const dirUpper = (station.physical_direction || 'IDLE').toUpperCase();
        const dirBadgeClass =
          dirUpper === 'IN' || dirUpper === 'UNLOAD' || dirUpper === 'IMPORT'
            ? 'border-sky-400/60 bg-sky-500/20 text-sky-200'
            : dirUpper === 'OUT' || dirUpper === 'LOAD' || dirUpper === 'EXPORT'
              ? 'border-emerald-400/60 bg-emerald-500/20 text-emerald-200'
              : dirUpper === 'MIXED'
                ? 'border-amber-400/60 bg-amber-500/20 text-amber-200'
                : 'border-slate-500/50 bg-slate-700/30 text-slate-300';
        const stationBays = station.bays ?? [];
        const fluidBays = stationBays.filter((b) => b.kind === 'fluid');
        const solidBays = stationBays.filter((b) => b.kind !== 'fluid' && b.kind !== 'empty');
        const fluidRateSum = fluidBays.reduce((sum, b) => sum + (b.live_rate_per_min ?? 0), 0);
        const solidRateSum = solidBays.reduce((sum, b) => sum + (b.live_rate_per_min ?? 0), 0);
        const isFluidHeader =
          station.rate_unit === 'm3/min' ||
          (fluidBays.length > 0 && solidBays.length === 0);
        const stationRateText =
          fluidBays.length > 0 && solidBays.length > 0 && fluidRateSum > 0 && solidRateSum > 0
            ? `${formatCompactRate(solidRateSum)}/m + ${formatCompactRate(fluidRateSum)} m3/m`
            : `${formatCompactRate(station.total_live_rate_per_min)}${
                isFluidHeader ? ' m3/m' : '/m'
              }`;

        return (
          <group key={station.station_id}>
            {/* Ghost consist when hovered train visits OR a train is docked */}
            {showGhost && (
              <StationGhostConsist
                station={station}
                train={hoveredVisitingTrain ?? dockedVisitingTrain}
                emphasized={Boolean(hoveredVisitingTrain)}
              />
            )}

            {/* Per-bay 3D directional arrows, live fill bars, and optional bay callouts */}
            {(station.bays ?? []).map((bay) => (
              <StationBayVisual
                key={bay.platform_id}
                bay={bay}
                labelMode={labelMode}
                labelScale={labelScale}
                highlighted={highlightedBayIds.has(bay.platform_id)}
              />
            ))}

            {/* Floating station gantry signboard (visible when labelMode !== 'off') */}
            {labelMode !== 'off' && (
              <Html
                position={[
                  station.pos_m[0],
                  station.pos_m[1] + 23.0,
                  station.pos_m[2],
                ]}
                center
                zIndexRange={[20, 0]}
              >
                <div
                  style={getLabelScaleStyle(labelScale)}
                  className={`min-w-[200px] max-w-[300px] rounded-md border px-3 py-2 font-mono text-xs shadow-xl backdrop-blur-md transition ${
                    hoveredVisitingTrain
                      ? 'border-sky-400 bg-[#071324]/95'
                      : 'border-[#2a3d5a] bg-[#080d16]/92'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1.5">
                      <span
                        className={`shrink-0 rounded border px-1.5 py-0.5 text-[11px] font-bold leading-none ${dirBadgeClass}`}
                      >
                        {dirUpper}
                      </span>
                      {station.direction_mismatch && (
                        <span
                          className="shrink-0 rounded border border-amber-400/60 bg-amber-500/20 px-1.5 py-0.5 text-[11px] font-bold leading-none text-amber-200"
                          title="Station name direction disagrees with physical bay load/unload mode"
                        >
                          !
                        </span>
                      )}
                      <span
                        className="truncate text-[13px] font-semibold text-slate-100"
                        title={station.raw_name}
                      >
                        {station.concise_label || station.raw_name}
                      </span>
                    </div>
                    <span className="shrink-0 text-xs font-semibold text-emerald-300">
                      {stationRateText}
                    </span>
                  </div>

                  {visiting.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1.5">
                      {visiting.map((vt) => {
                        const isHovered = hoveredTrainId === vt.train_id;
                        const isDocked =
                          Boolean(vt.is_docked) ||
                          station.docked_train_id === vt.train_id;
                        return (
                          <button
                            key={vt.train_id}
                            type="button"
                            onMouseEnter={() => onHoverTrain?.(vt.train_id)}
                            onMouseLeave={() => onHoverTrain?.(null)}
                            onClick={(evt) => {
                              evt.stopPropagation();
                              onSelectTrain?.(vt.train_id);
                            }}
                            className={`flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] transition ${
                              isHovered
                                ? 'border-sky-300 bg-sky-500/30 text-white'
                                : 'border-[#253650] bg-[#0e1726] text-slate-200 hover:border-sky-400/70 hover:text-sky-100'
                            }`}
                            title={`Inspect train ${vt.train_name} in Trains view`}
                          >
                            {isDocked && (
                              <span
                                className="inline-block h-1.5 w-1.5 rounded-full bg-emerald-400"
                                title="Docked at save"
                              />
                            )}
                            <span className="max-w-[140px] truncate">
                              {vt.train_name}
                            </span>
                          </button>
                        );
                      })}
                    </div>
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

function compactRecipeTitle(recipeName: string | null | undefined, buildingName: string): string {
  const raw = (recipeName || buildingName || '').trim();
  const stripped = raw.replace(/^Alternate:\s*/i, '').trim();
  return stripped || raw || buildingName;
}

function RecipeBanksLayer({
  banks,
  floors,
  floorRange,
  labelScale,
}: {
  banks: RecipeBank3D[];
  floors: FloorLevel3D[];
  floorRange: [number, number] | null;
  labelScale: LabelScale3D;
}) {
  const [hoveredBankId, setHoveredBankId] = useState<string | null>(null);
  const [pinnedBankId, setPinnedBankId] = useState<string | null>(null);

  const floorZByIndex = useMemo(() => {
    const map = new Map<number, number>();
    for (const fl of floors) {
      map.set(fl.level_index, fl.z_m);
    }
    return map;
  }, [floors]);

  const visibleBanks = useMemo(() => {
    const filtered = !floorRange
      ? banks
      : banks.filter(
          (b) => b.floor_index >= floorRange[0] && b.floor_index <= floorRange[1],
        );
    // Group per floor and stagger heights gently so adjacent banks on the same floor
    // separate cleanly instead of overlapping into a wall of boxes.
    const floorSeen = new Map<number, number>();
    return filtered.map((bank) => {
      const idxOnFloor = floorSeen.get(bank.floor_index) ?? 0;
      floorSeen.set(bank.floor_index, idxOnFloor + 1);
      return { bank, idxOnFloor };
    });
  }, [banks, floorRange]);

  if (visibleBanks.length === 0) return null;

  return (
    <group>
      {visibleBanks.map(({ bank, idxOnFloor }) => {
        const floorZ = floorZByIndex.get(bank.floor_index);
        const baseLift =
          floorZ !== undefined && bank.pos_m[1] - floorZ < 4.5 ? 9.5 : 5.0;
        const staggerLift = (idxOnFloor % 3) * 3.4;
        const yLift = baseLift + staggerLift;
        const eff = Math.round(bank.avg_efficiency ?? 0);
        const healthHex = getHealth3DHex(bank.health_status);
        const isExpanded =
          hoveredBankId === bank.bank_id || pinnedBankId === bank.bank_id;
        const hasAnyExpanded = hoveredBankId !== null || pinnedBankId !== null;
        const shortTitle = compactRecipeTitle(bank.recipe_name, bank.building_name);
        const ioLine =
          bank.input_summary && bank.output_summary
            ? `${bank.input_summary} -> ${bank.output_summary}`
            : bank.output_summary || bank.input_summary || null;
        const pinHeight = Math.max(1.2, yLift - 1.4);
        const pinCenterY = bank.pos_m[1] + 1.4 + pinHeight / 2;

        return (
          <group key={bank.bank_id}>
            {/* Subtle vertical leader pin connecting bank machines to compact pill */}
            <mesh position={[bank.pos_m[0], pinCenterY, bank.pos_m[2]]}>
              <cylinderGeometry args={[0.05, 0.05, pinHeight, 6]} />
              <meshBasicMaterial
                color={isExpanded ? '#38bdf8' : healthHex}
                transparent
                opacity={isExpanded ? 0.85 : 0.35}
              />
            </mesh>
            <Html
              position={[bank.pos_m[0], bank.pos_m[1] + yLift, bank.pos_m[2]]}
              center
              zIndexRange={isExpanded ? [70, 50] : [16, 0]}
              style={{ pointerEvents: 'auto' }}
            >
              <div
                style={getLabelScaleStyle(labelScale)}
                onMouseEnter={() => setHoveredBankId(bank.bank_id)}
                onMouseLeave={() =>
                  setHoveredBankId((cur) => (cur === bank.bank_id ? null : cur))
                }
                onClick={(evt) => {
                  evt.stopPropagation();
                  setPinnedBankId((cur) =>
                    cur === bank.bank_id ? null : bank.bank_id,
                  );
                }}
                className={`cursor-pointer select-none rounded-md border font-mono shadow-lg backdrop-blur-md transition-all ${
                  isExpanded
                    ? 'border-sky-400/80 bg-[#071120]/96 px-2.5 py-1.5 opacity-100'
                    : hasAnyExpanded
                      ? 'border-[#243652]/70 bg-[#080d16]/75 px-2 py-0.5 opacity-55 hover:opacity-100'
                      : 'border-[#243652]/85 bg-[#080d16]/88 px-2 py-0.5 opacity-92 hover:border-sky-400/70'
                }`}
                title="Hover or click to inspect recipe stage I/O rates"
              >
                <div className="flex items-center gap-1.5 whitespace-nowrap">
                  <span
                    className="inline-block h-2 w-2 shrink-0 rounded-full"
                    style={{
                      backgroundColor: bank.output_item_color || healthHex,
                    }}
                  />
                  <span className="text-[11px] font-semibold text-slate-100">
                    {bank.machine_count}x {shortTitle}
                  </span>
                  <span
                    className="rounded px-1 py-0.5 text-[10px] font-semibold leading-none"
                    style={{
                      color: healthHex,
                      backgroundColor: `${healthHex}24`,
                    }}
                  >
                    {eff}%
                  </span>
                </div>
                {isExpanded && (
                  <div className="mt-1 space-y-0.5 border-t border-[#1e2d44] pt-1 text-[10px] text-slate-300">
                    <div className="text-slate-400">
                      {bank.building_name}: {bank.recipe_name}
                    </div>
                    {ioLine && (
                      <div className="max-w-[340px] whitespace-normal leading-snug text-slate-200">
                        {ioLine}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </Html>
          </group>
        );
      })}
    </group>
  );
}

function describeMachineProblem(b: BuildingInstance3DWithOverlays): {
  tag: string;
  detail: string;
  toneClass: string;
} {
  if (b.health_status === 'unpowered') {
    return {
      tag: 'UNPOWERED',
      detail: b.recipe_name || b.building_name,
      toneClass: 'border-slate-400/70 bg-slate-900/95 text-slate-200',
    };
  }
  if (b.health_status === 'starving') {
    const starvingInput =
      (b.inputs_io ?? []).find((io) => io.status === 'starving') ??
      (b.inputs_io ?? [])[0];
    return {
      tag: 'STARVING',
      detail: starvingInput
        ? `Low ${starvingInput.item_name}`
        : b.recipe_name || b.building_name,
      toneClass: 'border-rose-500/80 bg-rose-950/92 text-rose-100',
    };
  }
  const fullOutput =
    (b.outputs_io ?? []).find((io) => io.status === 'full') ??
    (b.outputs_io ?? [])[0];
  return {
    tag: 'BACKED UP',
    detail: fullOutput
      ? `Full ${fullOutput.item_name}`
      : b.recipe_name || b.building_name,
    toneClass: 'border-amber-500/80 bg-amber-950/92 text-amber-100',
  };
}

function ProblemBadgesLayer({
  buildings,
  labelScale,
}: {
  buildings: BuildingInstance3DWithOverlays[];
  labelScale: LabelScale3D;
}) {
  // Group problem machines by (recipe/building, tag, detail) so a row of 6 starving
  // machines renders ONE crisp grouped badge instead of 6 overlapping pills.
  const problemGroups = useMemo(() => {
    const priority: Record<string, number> = {
      starving: 0,
      unpowered: 1,
      back_pressured: 2,
    };
    const grouped = new Map<
      string,
      {
        key: string;
        tag: string;
        detail: string;
        recipeLabel: string;
        toneClass: string;
        healthStatus: string;
        count: number;
        sumX: number;
        sumY: number;
        sumZ: number;
        maxSy: number;
      }
    >();

    for (const b of buildings) {
      if (
        b.health_status !== 'starving' &&
        b.health_status !== 'back_pressured' &&
        b.health_status !== 'unpowered'
      ) {
        continue;
      }
      const info = describeMachineProblem(b);
      const recipeLabel = compactRecipeTitle(b.recipe_name, b.building_name);
      const key = `${b.health_status}|${recipeLabel}|${info.detail}`;
      const sy = Math.max(1.0, b.size_m[1] || 4);
      const existing = grouped.get(key);
      if (existing) {
        existing.count += 1;
        existing.sumX += b.pos_m[0];
        existing.sumY += b.pos_m[1];
        existing.sumZ += b.pos_m[2];
        existing.maxSy = Math.max(existing.maxSy, sy);
      } else {
        grouped.set(key, {
          key,
          tag: info.tag,
          detail: info.detail,
          recipeLabel,
          toneClass: info.toneClass,
          healthStatus: b.health_status,
          count: 1,
          sumX: b.pos_m[0],
          sumY: b.pos_m[1],
          sumZ: b.pos_m[2],
          maxSy: sy,
        });
      }
    }

    return Array.from(grouped.values())
      .sort((a, b) => {
        const pDiff =
          (priority[a.healthStatus] ?? 9) - (priority[b.healthStatus] ?? 9);
        if (pDiff !== 0) return pDiff;
        return b.count - a.count;
      })
      .slice(0, 12);
  }, [buildings]);

  if (problemGroups.length === 0) return null;

  return (
    <group>
      {problemGroups.map((grp, idx) => {
        const cx = grp.sumX / grp.count;
        const cy = grp.sumY / grp.count;
        const cz = grp.sumZ / grp.count;
        const lift = grp.maxSy + 2.6 + (idx % 3) * 2.6;
        return (
          <Html
            key={`prob-grp-${grp.key}`}
            position={[cx, cy + lift, cz]}
            center
            zIndexRange={[24, 0]}
            style={{ pointerEvents: 'none' }}
          >
            <div
              style={getLabelScaleStyle(labelScale)}
              className={`whitespace-nowrap rounded border px-2 py-0.5 font-mono text-[11px] shadow-lg backdrop-blur-sm ${grp.toneClass}`}
            >
              <span className="font-bold">
                {grp.count}x {grp.tag}
              </span>
              <span className="mx-1 opacity-70">·</span>
              <span>{grp.detail}</span>
            </div>
          </Html>
        );
      })}
    </group>
  );
}

function MachinePortIOPills({
  building,
  labelScale,
}: {
  building: BuildingInstance3DWithOverlays;
  labelScale: LabelScale3D;
}) {
  const inputs = building.inputs_io ?? [];
  const outputs = building.outputs_io ?? [];
  if (inputs.length === 0 && outputs.length === 0) return null;

  const sy = Math.max(1.0, building.size_m[1] || 4);

  const renderPortRow = (port: MachinePortIO3D, direction: 'IN' | 'OUT', idx: number) => {
    const unit = port.is_fluid ? 'm3/m' : '/m';
    const isStarving = direction === 'IN' && port.status === 'starving';
    const isFull = direction === 'OUT' && port.status === 'full';
    const fillPct =
      port.fill_pct !== null && port.fill_pct !== undefined
        ? Math.max(0, Math.min(100, port.fill_pct))
        : null;

    const pillClass = isStarving
      ? 'border-rose-500/85 bg-rose-950/92 text-rose-100'
      : isFull
        ? 'border-amber-400/85 bg-amber-950/92 text-amber-100'
        : 'border-[#253652] bg-[#080d16]/94 text-slate-200';

    const barColor = isStarving
      ? '#f43f5e'
      : isFull
        ? '#f59e0b'
        : port.item_color || (direction === 'IN' ? '#38bdf8' : '#10b981');

    return (
      <div
        key={`${direction}-${port.item_class ?? port.item_name}-${idx}`}
        className={`rounded border px-2.5 py-1.5 font-mono text-xs shadow-md ${pillClass}`}
      >
        <div className="flex items-center justify-between gap-2.5">
          <div className="flex min-w-0 items-center gap-1.5">
            <span
              className={`rounded px-1.5 py-0.5 text-[11px] font-bold leading-none ${
                direction === 'IN'
                  ? isStarving
                    ? 'bg-rose-500/30 text-rose-200'
                    : 'bg-sky-500/20 text-sky-300'
                  : isFull
                    ? 'bg-amber-500/30 text-amber-200'
                    : 'bg-emerald-500/20 text-emerald-300'
              }`}
            >
              {direction}
            </span>
            {port.item_color && (
              <span
                className="inline-block h-2.5 w-2.5 shrink-0 rounded-full"
                style={{ backgroundColor: port.item_color }}
              />
            )}
            <span className="max-w-[150px] truncate font-medium">
              {port.item_name}
            </span>
          </div>
          <span className="shrink-0 text-[11px] tabular-nums">
            {formatCompactRate(port.live_per_min)}/{formatCompactRate(port.max_per_min)}
            {unit}
          </span>
        </div>
        {fillPct !== null && (
          <div className="mt-1 flex items-center gap-1.5">
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-800/90">
              <div
                className="h-full rounded-full"
                style={{ width: `${fillPct}%`, backgroundColor: barColor }}
              />
            </div>
            <span className="w-8 text-right text-[11px] opacity-85">
              {Math.round(fillPct)}%
            </span>
          </div>
        )}
      </div>
    );
  };

  return (
    <Html
      position={[building.pos_m[0], building.pos_m[1] + sy + 2.6, building.pos_m[2]]}
      center
      zIndexRange={[40, 20]}
      style={{ pointerEvents: 'none' }}
    >
      <div
        style={getLabelScaleStyle(labelScale)}
        className="flex flex-col gap-1.5 rounded-md border border-sky-500/45 bg-[#080d16]/92 p-2 shadow-2xl backdrop-blur-md"
      >
        <div className="flex items-center justify-between gap-2.5 px-1 font-mono text-xs text-slate-300">
          <span className="max-w-[240px] truncate text-[13px] font-semibold text-slate-100">
            {building.building_name}
            {building.recipe_name ? `: ${building.recipe_name}` : ''}
          </span>
          <span className="shrink-0 font-semibold text-emerald-300">
            {Math.round(building.efficiency_5m)}%
          </span>
        </div>
        <div className="flex items-start gap-2">
          {inputs.length > 0 && (
            <div className="flex min-w-[200px] flex-col gap-1.5">
              {inputs.map((p, idx) => renderPortRow(p, 'IN', idx))}
            </div>
          )}
          {outputs.length > 0 && (
            <div className="flex min-w-[200px] flex-col gap-1.5">
              {outputs.map((p, idx) => renderPortRow(p, 'OUT', idx))}
            </div>
          )}
        </div>
      </div>
    </Html>
  );
}

const SPLITTER_DIRECTION_ORDER: ReadonlyArray<'Left' | 'Center' | 'Right'> = [
  'Left',
  'Center',
  'Right',
];

const SPLITTER_DIRECTION_SHORT: Record<'Left' | 'Center' | 'Right', string> = {
  Left: 'L',
  Center: 'C',
  Right: 'R',
};

function SmartSplitterTagsLayer({
  buildings,
  labelScale,
  highlightSets,
  selectedBuildingActorId,
  hoveredBuildingActorId,
  showAllTags,
}: {
  buildings: BuildingInstance3DWithOverlays[];
  labelScale: LabelScale3D;
  highlightSets: ItemPathHighlightSets | null;
  selectedBuildingActorId: string | null;
  hoveredBuildingActorId: string | null;
  showAllTags: boolean;
}) {
  const smartEntries = useMemo(() => {
    const out: Array<{
      building: BuildingInstance3DWithOverlays;
      groups: Array<{
        direction: 'Left' | 'Center' | 'Right';
        rules: SplitterSortRule3D[];
      }>;
    }> = [];

    for (const b of buildings) {
      if (!isSmartSplitterBuilding(b)) continue;
      if (!showAllTags) {
        const isFocused =
          selectedBuildingActorId === b.actor_id ||
          hoveredBuildingActorId === b.actor_id ||
          (highlightSets !== null && highlightSets.buildingIds.has(b.actor_id));
        if (!isFocused) continue;
      }
      const rules = b.sort_rules ?? [];
      if (rules.length === 0) continue;

      const byDir: Record<'Left' | 'Center' | 'Right', SplitterSortRule3D[]> = {
        Left: [],
        Center: [],
        Right: [],
      };
      for (const rule of rules) {
        if (getSpecialSortRuleKind(rule) === 'none') continue;
        if (
          rule.direction === 'Left' ||
          rule.direction === 'Center' ||
          rule.direction === 'Right'
        ) {
          byDir[rule.direction].push(rule);
        }
      }

      const groups = SPLITTER_DIRECTION_ORDER.filter(
        (dir) => byDir[dir].length > 0,
      ).map((direction) => ({
        direction,
        rules: byDir[direction],
      }));

      if (groups.length > 0) {
        out.push({ building: b, groups });
      }
    }

    return out;
  }, [
    buildings,
    showAllTags,
    selectedBuildingActorId,
    hoveredBuildingActorId,
    highlightSets,
  ]);

  if (smartEntries.length === 0) return null;

  return (
    <group>
      {smartEntries.map(({ building, groups }) => {
        const sy = Math.max(1.0, building.size_m[1] || 2);
        const isSelected = selectedBuildingActorId === building.actor_id;
        const isDimmed =
          highlightSets !== null &&
          !highlightSets.buildingIds.has(building.actor_id);

        return (
          <Html
            key={`smart-splitter-${building.actor_id}`}
            position={[
              building.pos_m[0],
              building.pos_m[1] + sy + 1.35,
              building.pos_m[2],
            ]}
            center
            zIndexRange={[18, 0]}
            style={{ pointerEvents: 'none' }}
          >
            <div
              style={getLabelScaleStyle(labelScale)}
              className={`whitespace-nowrap rounded border px-2 py-0.5 font-mono text-[11px] shadow-md backdrop-blur-sm transition-opacity ${
                isDimmed ? 'opacity-25' : 'opacity-100'
              } ${
                isSelected
                  ? 'border-sky-400/90 bg-[#071324]/95 text-sky-100'
                  : 'border-amber-400/55 bg-[#080d16]/92 text-slate-100'
              }`}
            >
              <div className="flex items-center gap-1.5">
                {groups.map((grp, gIdx) => (
                  <span
                    key={grp.direction}
                    className="inline-flex items-center gap-1"
                  >
                    {gIdx > 0 && <span className="text-slate-500">·</span>}
                    <span className="font-bold text-slate-400">
                      {SPLITTER_DIRECTION_SHORT[grp.direction]}:
                    </span>
                    {grp.rules.slice(0, 2).map((rule, rIdx) => {
                      const special = getSpecialSortRuleKind(rule);
                      return (
                        <span
                          key={`${rule.item_class}-${rIdx}`}
                          className="inline-flex items-center gap-1"
                        >
                          {rIdx > 0 && <span className="text-slate-500">,</span>}
                          {special === 'overflow' ? (
                            <span className="font-semibold text-amber-300">
                              {rule.item_name || 'Overflow'}
                            </span>
                          ) : special === 'any_undefined' ? (
                            <span className="font-semibold text-fuchsia-300">
                              {rule.item_name || 'Any Undefined'}
                            </span>
                          ) : special === 'any' ? (
                            <span className="font-semibold text-sky-300">
                              {rule.item_name || 'Any'}
                            </span>
                          ) : (
                            <>
                              <span
                                className="inline-block h-2 w-2 shrink-0 rounded-full"
                                style={{
                                  backgroundColor: rule.color || '#94a3b8',
                                }}
                              />
                              <span className="font-medium text-slate-100">
                                {rule.item_name}
                              </span>
                            </>
                          )}
                        </span>
                      );
                    })}
                    {grp.rules.length > 2 && (
                      <span className="text-[10px] text-slate-400">
                        +{grp.rules.length - 2}
                      </span>
                    )}
                  </span>
                ))}
              </div>
            </div>
          </Html>
        );
      })}
    </group>
  );
}

function parseBoundaryCapDisplay(cap: BoundaryCap3D): {
  isMixed: boolean;
  items: BoundaryCapItem3D[];
  bayLabel: string | null;
  headerText: string;
} {
  const items = cap.items ?? [];
  const isMixed = Boolean(cap.is_mixed) || items.length >= 2;
  const rawBay =
    typeof cap.station_bay_label === 'string' &&
    cap.station_bay_label.trim().length > 0
      ? cap.station_bay_label.trim()
      : null;

  let headerText = (cap.label || '').trim();

  // For mixed caps with explicit item pills, strip redundant ": Item A + Item B" suffix
  if (isMixed && items.length >= 2) {
    const colonIdx = headerText.indexOf(':');
    if (colonIdx > 0) {
      const suffix = headerText.slice(colonIdx + 1).toLowerCase();
      const mentionsItems = items.some(
        (it) => it.item_name && suffix.includes(it.item_name.toLowerCase()),
      );
      if (mentionsItems) {
        headerText = headerText.slice(0, colonIdx).trim();
      }
    }
  }

  let showBayPill = Boolean(rawBay);
  if (rawBay) {
    const escaped = rawBay.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const parenRegex = new RegExp(`\\s*\\(${escaped}\\)`, 'i');
    if (parenRegex.test(headerText)) {
      headerText = headerText.replace(parenRegex, '').trim();
    } else if (headerText.toLowerCase().includes(rawBay.toLowerCase())) {
      showBayPill = false;
    }
  }

  return {
    isMixed,
    items,
    bayLabel: showBayPill ? rawBay : null,
    headerText: headerText || cap.label,
  };
}

function BoundaryCapItem({
  cap,
  showLabel,
  labelScale,
  selected,
  onSelect,
}: {
  cap: BoundaryCap3D;
  showLabel: boolean;
  labelScale: LabelScale3D;
  selected: boolean;
  onSelect?: (capId: string) => void;
}) {
  const { isMixed, items, bayLabel, headerText } = useMemo(
    () => parseBoundaryCapDisplay(cap),
    [cap],
  );
  const color = selected
    ? '#38bdf8'
    : cap.item_color ||
      items[0]?.color ||
      (cap.flow_role === 'source' ? '#10b981' : '#f59e0b');
  const isSource = cap.flow_role === 'source';
  const isBayUnload = bayLabel?.toUpperCase().includes('UNLOAD') ?? false;

  const quat = useMemo(() => {
    const dir = new THREE.Vector3(
      cap.direction?.[0] ?? 0,
      cap.direction?.[1] ?? 1,
      cap.direction?.[2] ?? 0,
    );
    if (dir.lengthSq() < 0.0001) {
      dir.set(0, 1, 0);
    } else {
      dir.normalize();
    }
    const q = new THREE.Quaternion();
    q.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
    return q;
  }, [cap.direction]);

  return (
    <group position={cap.pos_m}>
      {/* Sleek glowing WebGL end-cap collar and directional chevron */}
      <group
        quaternion={quat}
        onClick={(evt) => {
          if (!onSelect) return;
          evt.stopPropagation();
          onSelect(cap.cap_id);
        }}
        onPointerOver={(evt) => {
          if (!onSelect) return;
          evt.stopPropagation();
          document.body.style.cursor = 'pointer';
        }}
        onPointerOut={() => {
          if (!onSelect) return;
          document.body.style.cursor = 'auto';
        }}
      >
        <mesh rotation={[Math.PI * 0.5, 0, 0]}>
          <torusGeometry args={[1.05, 0.22, 10, 22]} />
          <meshStandardMaterial
            color={isMixed && !selected ? '#f59e0b' : color}
            emissive={isMixed && !selected ? '#f59e0b' : color}
            emissiveIntensity={isMixed || selected ? 1.0 : 0.8}
            roughness={0.25}
            toneMapped={false}
          />
        </mesh>
        {/* Dual-ring bright fuchsia halo for mixed / sushi boundary caps */}
        {(isMixed || selected) && (
          <mesh rotation={[Math.PI * 0.5, 0, 0]}>
            <torusGeometry args={[1.58, 0.14, 10, 28]} />
            <meshStandardMaterial
              color={selected ? '#38bdf8' : '#e879f9'}
              emissive={selected ? '#0ea5e9' : '#d946ef'}
              emissiveIntensity={1.1}
              roughness={0.2}
              toneMapped={false}
            />
          </mesh>
        )}
        <mesh position={[0, 1.0, 0]}>
          <coneGeometry args={[0.85, 1.9, 6]} />
          <meshStandardMaterial
            color={isMixed && !selected ? '#e879f9' : color}
            emissive={isMixed && !selected ? '#d946ef' : color}
            emissiveIntensity={0.95}
            roughness={0.2}
            toneMapped={false}
          />
        </mesh>
        <mesh>
          <cylinderGeometry args={[0.68, 0.68, 0.24, 14]} />
          <meshStandardMaterial
            color="#0b1220"
            emissive={color}
            emissiveIntensity={0.35}
            roughness={0.4}
          />
        </mesh>
      </group>

      {/* Compact floating boundary source/sink label */}
      {showLabel && (
        <Html
          position={[0, isMixed ? 3.5 : 3.0, 0]}
          center
          zIndexRange={[20, 0]}
          style={{ pointerEvents: 'none' }}
        >
          <div
            style={getLabelScaleStyle(labelScale)}
            className={`rounded border px-2.5 py-1.5 font-mono text-xs shadow-lg backdrop-blur-sm ${
              isMixed
                ? 'max-w-[360px] border-fuchsia-400/75 bg-[#0b0d1a]/95'
                : selected
                  ? 'whitespace-nowrap border-sky-400 bg-[#071324]/95'
                  : 'whitespace-nowrap border-[#2a3f5f] bg-[#080d16]/92'
            }`}
          >
            <div className="flex flex-wrap items-center gap-1.5">
              <span
                className={`rounded px-1.5 py-0.5 text-[11px] font-bold leading-none ${
                  isSource
                    ? 'bg-emerald-500/20 text-emerald-300'
                    : 'bg-amber-500/20 text-amber-300'
                }`}
              >
                {isSource ? '-> SRC' : 'SINK ->'}
              </span>
              {isMixed && (
                <span className="rounded border border-fuchsia-400/70 bg-gradient-to-r from-amber-500/25 to-fuchsia-500/30 px-1.5 py-0.5 text-[11px] font-bold leading-none text-fuchsia-200">
                  SUSHI
                </span>
              )}
              {!isMixed && (
                <span
                  className="inline-block h-2.5 w-2.5 shrink-0 rounded-full"
                  style={{ backgroundColor: color }}
                />
              )}
              <span className="font-semibold text-slate-100">{headerText}</span>
              {bayLabel && (
                <span
                  className={`rounded border px-1.5 py-0.5 text-[10px] font-bold leading-none ${
                    isBayUnload
                      ? 'border-sky-400/55 bg-sky-500/20 text-sky-200'
                      : 'border-emerald-400/55 bg-emerald-500/20 text-emerald-200'
                  }`}
                >
                  {bayLabel}
                </span>
              )}
            </div>
            {isMixed && items.length > 0 && (
              <div className="mt-1.5 flex flex-wrap items-center gap-1">
                {items.map((item, idx) => (
                  <span
                    key={`${item.item_class}-${idx}`}
                    className="inline-flex items-center gap-1"
                  >
                    {idx > 0 && (
                      <span className="text-[11px] font-bold text-amber-300/90">
                        +
                      </span>
                    )}
                    <span className="inline-flex items-center gap-1 rounded border border-slate-700/85 bg-slate-900/90 px-1.5 py-0.5 text-[11px] font-medium text-slate-100">
                      <span
                        className="inline-block h-2 w-2 shrink-0 rounded-full"
                        style={{ backgroundColor: item.color || '#94a3b8' }}
                      />
                      <span>{item.item_name}</span>
                    </span>
                  </span>
                ))}
              </div>
            )}
            {cap.detail && (
              <div className="mt-0.5 text-[11px] text-slate-300">
                {cap.detail}
              </div>
            )}
          </div>
        </Html>
      )}
    </group>
  );
}

function BoundaryCapsLayer({
  caps,
  labelMode,
  labelScale,
  elevationBounds,
  selectedBoundaryCapId,
  onSelectBoundaryCap,
}: {
  caps: BoundaryCap3D[];
  labelMode: LabelMode3D;
  labelScale: LabelScale3D;
  elevationBounds: FloorElevationBounds | null;
  selectedBoundaryCapId: string | null;
  onSelectBoundaryCap?: (capId: string | null) => void;
}) {
  const visibleCaps = useMemo(() => {
    if (!elevationBounds) return caps;
    return caps.filter(
      (c) =>
        c.pos_m[1] >= elevationBounds.minY - 2 &&
        c.pos_m[1] <= elevationBounds.maxY + 4,
    );
  }, [caps, elevationBounds]);

  if (visibleCaps.length === 0) return null;

  return (
    <group>
      {visibleCaps.map((cap) => (
        <BoundaryCapItem
          key={cap.cap_id}
          cap={cap}
          showLabel={labelMode !== 'off'}
          labelScale={labelScale}
          selected={selectedBoundaryCapId === cap.cap_id}
          onSelect={
            onSelectBoundaryCap
              ? (capId) => onSelectBoundaryCap(capId)
              : undefined
          }
        />
      ))}
    </group>
  );
}

function SceneContents({
  layout,
  visibleBuildings,
  visibleSplines,
  visibleLifts,
  visibleFloors,
  colorMode,
  labelMode = 'stations_rows',
  labelScale = 'md',
  floorRange = null,
  elevationBounds = null,
  showFlowAnimation,
  showFloorSlabs,
  showStageLabels = true,
  showStationLabels = true,
  showSplitterTags = false,
  highlightSets,
  selectedEntity,
  onSelectEntity,
  selectedBoundaryCapId = null,
  onSelectBoundaryCap,
  hoveredTrainId = null,
  onHoverTrain,
  onSelectTrain,
  cameraPreset,
  cameraPresetNonce,
  activeOverlay = null,
  overlayCameraTarget = null,
}: FactoryScene3DProps) {
  const extLayout = layout as FactoryLayout3DWithOverlays;
  const extVisibleBuildings = visibleBuildings as BuildingInstance3DWithOverlays[];
  const bounds = useMemo(() => computeSceneBounds(layout), [layout]);
  const [hoveredBuildingActorId, setHoveredBuildingActorId] = useState<string | null>(null);

  const overlayFocusSets = useMemo(
    () => computeOverlayFocusSets(activeOverlay),
    [activeOverlay],
  );
  const isDiagnosticFocus = overlayFocusSets !== null;
  const effectiveLabelMode: LabelMode3D = isDiagnosticFocus ? 'off' : labelMode;

  useEffect(() => {
    setHoveredBuildingActorId(null);
  }, [layout.factory_id, visibleBuildings]);

  // Compute hovered visiting train highlight sets (connected bays & splines)
  const hoveredTrainHighlight = useMemo(() => {
    if (!hoveredTrainId) return null;
    const stations = extLayout.stations_3d ?? [];
    const bayIds = new Set<string>();
    const splineIds = new Set<string>();
    for (const st of stations) {
      const visits =
        st.docked_train_id === hoveredTrainId ||
        (st.visiting_trains ?? []).some((vt) => vt.train_id === hoveredTrainId);
      if (!visits) continue;
      for (const bay of st.bays ?? []) {
        bayIds.add(bay.platform_id);
        for (const sid of bay.connected_spline_ids ?? []) {
          splineIds.add(sid);
        }
      }
    }
    if (bayIds.size === 0 && splineIds.size === 0) return null;
    return { bayIds, splineIds };
  }, [hoveredTrainId, extLayout.stations_3d]);

  // Partition buildings into procedural archetypes x (lit vs dimmed) for GPU instancing
  const buildingBuckets = useMemo(() => {
    const groups = {} as Record<
      ArchetypeKey,
      { lit: BuildingInstance3D[]; dim: BuildingInstance3D[] }
    >;
    for (const arch of ALL_ARCHETYPES) {
      groups[arch] = { lit: [], dim: [] };
    }

    for (const inst of visibleBuildings) {
      const arch = classifyBuildingArchetype(
        inst.building_class,
        inst.category,
        inst.building_name,
      );
      const isDimmed =
        overlayFocusSets !== null
          ? !overlayFocusSets.focusedActorIds.has(inst.actor_id)
          : highlightSets !== null && !highlightSets.buildingIds.has(inst.actor_id);
      if (isDimmed) {
        groups[arch].dim.push(inst);
      } else {
        groups[arch].lit.push(inst);
      }
    }
    return groups;
  }, [visibleBuildings, highlightSets, overlayFocusSets]);

  const selectedBuilding = useMemo(() => {
    if (!selectedEntity || selectedEntity.kind !== 'building') return null;
    return extVisibleBuildings.find((b) => b.actor_id === selectedEntity.actorId) ?? null;
  }, [selectedEntity, extVisibleBuildings]);

  const inspectedIOBuilding = useMemo(() => {
    if (hoveredBuildingActorId) {
      const hovered = extVisibleBuildings.find(
        (b) => b.actor_id === hoveredBuildingActorId,
      );
      if (hovered) return hovered;
    }
    return selectedBuilding;
  }, [hoveredBuildingActorId, extVisibleBuildings, selectedBuilding]);

  const preparedSplines = useMemo<PreparedSpline[]>(() => {
    const result: PreparedSpline[] = [];
    for (const spline of visibleSplines) {
      const curve = buildSplineCurve(spline.control_points);
      if (!curve) continue;
      const pts = spline.control_points;
      const endpoints: Array<[number, number, number]> = [
        pts[0].pos_m,
        pts[pts.length - 1].pos_m,
      ];
      let chordLen = 0;
      for (let i = 0; i < pts.length - 1; i += 1) {
        chordLen += Math.hypot(
          pts[i + 1].pos_m[0] - pts[i].pos_m[0],
          pts[i + 1].pos_m[1] - pts[i].pos_m[1],
          pts[i + 1].pos_m[2] - pts[i].pos_m[2],
        );
      }
      const flowState = inferSplineFlowState(
        spline.traced_item_class,
        endpoints,
        visibleBuildings,
      );
      const trainHighlighted = Boolean(
        !isDiagnosticFocus && hoveredTrainHighlight?.splineIds.has(spline.actor_id),
      );
      const isFixPipe = Boolean(
        overlayFocusSets?.highlightedPipeIds.has(spline.actor_id),
      );
      const fixPipeRole = isFixPipe
        ? activeOverlay?.highlighted_pipe_role || 'near_cap_trunk'
        : null;
      const dimmed =
        overlayFocusSets !== null
          ? !isFixPipe
          : highlightSets !== null
            ? !highlightSets.splineIds.has(spline.actor_id) && !trainHighlighted
            : hoveredTrainHighlight !== null &&
              hoveredTrainHighlight.splineIds.size > 0 &&
              !trainHighlighted;
      const selected =
        selectedEntity?.kind === 'spline' && selectedEntity.actorId === spline.actor_id;

      result.push({
        spline,
        curve,
        length: Math.max(1, chordLen),
        flowState,
        dimmed,
        selected,
        trainHighlighted,
        fixPipeRole,
      });
    }
    return result;
  }, [
    visibleSplines,
    visibleBuildings,
    highlightSets,
    hoveredTrainHighlight,
    selectedEntity,
    overlayFocusSets,
    isDiagnosticFocus,
    activeOverlay?.highlighted_pipe_role,
  ]);

  const preparedLifts = useMemo<PreparedLift[]>(() => {
    const result: PreparedLift[] = [];
    for (const lift of visibleLifts) {
      const bottom = new THREE.Vector3(...lift.bottom_m);
      const top = new THREE.Vector3(...lift.top_m);
      const height = Math.max(1.0, bottom.distanceTo(top));
      const flowState = inferSplineFlowState(
        lift.traced_item_class,
        [lift.bottom_m, lift.top_m],
        visibleBuildings,
      );
      const dimmed =
        overlayFocusSets !== null
          ? true
          : highlightSets !== null && !highlightSets.liftIds.has(lift.actor_id);
      const selected =
        selectedEntity?.kind === 'lift' && selectedEntity.actorId === lift.actor_id;

      result.push({
        lift,
        bottom,
        top,
        height,
        flowState,
        dimmed,
        selected,
      });
    }
    return result;
  }, [visibleLifts, visibleBuildings, highlightSets, overlayFocusSets, selectedEntity]);

  const selectedBuildingActorId =
    selectedEntity?.kind === 'building' ? selectedEntity.actorId : null;

  return (
    <>
      <color attach="background" args={['#070b11']} />
      <fog attach="fog" args={['#070b11', bounds.radius * 3.2, bounds.radius * 9]} />

      <ambientLight intensity={0.48} />
      <hemisphereLight args={['#94c5ff', '#101827', 0.65]} />
      <directionalLight
        position={[
          bounds.center.x + bounds.radius,
          bounds.center.y + bounds.radius * 1.4,
          bounds.center.z + bounds.radius * 0.7,
        ]}
        intensity={1.05}
        color="#f8fafc"
      />
      <directionalLight
        position={[
          bounds.center.x - bounds.radius,
          bounds.center.y + bounds.radius * 0.6,
          bounds.center.z - bounds.radius,
        ]}
        intensity={0.42}
        color="#38bdf8"
      />

      {/* Base CAD Grid */}
      <Grid
        position={[bounds.center.x, (layout.bounds_m.min_y || 0) - 0.35, bounds.center.z]}
        args={[bounds.spanX + 80, bounds.spanZ + 80]}
        cellSize={4}
        cellThickness={0.5}
        cellColor="#152236"
        sectionSize={16}
        sectionThickness={1}
        sectionColor="#223757"
        fadeDistance={Math.max(160, bounds.radius * 4.5)}
        fadeStrength={1.2}
      />

      {/* Translucent floor slabs */}
      {showFloorSlabs && visibleFloors.length > 0 && (
        <FloorSlabsLayer
          floors={visibleFloors}
          bounds={bounds}
          labelMode={effectiveLabelMode}
          labelScale={labelScale}
        />
      )}

      {/* GPU-instanced stylized buildings grouped by procedural archetype */}
      {ALL_ARCHETYPES.map((arch) => {
        const bucket = buildingBuckets[arch];
        if (bucket.lit.length === 0 && bucket.dim.length === 0) return null;
        return (
          <group key={arch}>
            {bucket.lit.length > 0 && (
              <InstancedBuildingGroup
                archetype={arch}
                buildings={bucket.lit}
                colorMode={colorMode}
                dimmed={false}
                actorColorOverrides={overlayFocusSets?.actorColorOverrides ?? null}
                selectedActorId={selectedBuildingActorId}
                onSelect={(actorId) => onSelectEntity({ kind: 'building', actorId })}
                onHoverActor={setHoveredBuildingActorId}
              />
            )}
            {bucket.dim.length > 0 && (
              <InstancedBuildingGroup
                archetype={arch}
                buildings={bucket.dim}
                colorMode={colorMode}
                dimmed
                dimOpacity={isDiagnosticFocus ? 0.14 : 0.18}
                selectedActorId={selectedBuildingActorId}
                onSelect={(actorId) => onSelectEntity({ kind: 'building', actorId })}
                onHoverActor={setHoveredBuildingActorId}
              />
            )}
          </group>
        );
      })}

      {/* Zero-cost WebGL output-item color accent caps atop production machines */}
      {!isDiagnosticFocus && (
        <OutputItemAccentCaps
          buildings={extVisibleBuildings}
          highlightSets={highlightSets}
        />
      )}

      {/* Subtle inferred wireframe cap on unpowered buildings */}
      {!isDiagnosticFocus && colorMode === 'health' && (
        <UnpoweredInferredRings buildings={visibleBuildings} />
      )}

      {/* Selection wireframe highlight */}
      {selectedBuilding && <SelectedBuildingOutline building={selectedBuilding} />}

      {/* 3D Station signboards, per-bay arrows, live buffer bars & ghost consists */}
      {(extLayout.stations_3d?.length ?? 0) > 0 && (
        <StationsOverlayLayer
          stations={extLayout.stations_3d ?? []}
          labelMode={showStationLabels ? effectiveLabelMode : 'off'}
          labelScale={labelScale}
          elevationBounds={elevationBounds}
          hoveredTrainId={isDiagnosticFocus ? null : hoveredTrainId}
          highlightedBayIds={
            isDiagnosticFocus
              ? EMPTY_STRING_SET
              : (hoveredTrainHighlight?.bayIds ?? EMPTY_STRING_SET)
          }
          onHoverTrain={onHoverTrain}
          onSelectTrain={onSelectTrain}
        />
      )}

      {/* External boundary caps (WebGL collars + floating source/sink labels) */}
      {(extLayout.boundary_caps?.length ?? 0) > 0 && (
        <BoundaryCapsLayer
          caps={extLayout.boundary_caps ?? []}
          labelMode={showStationLabels ? effectiveLabelMode : 'off'}
          labelScale={labelScale}
          elevationBounds={elevationBounds}
          selectedBoundaryCapId={selectedBoundaryCapId}
          onSelectBoundaryCap={onSelectBoundaryCap}
        />
      )}

      {/* Compact screen-space filter tags above Smart / Programmable Splitters (hover/select or toggled) */}
      {!isDiagnosticFocus && (
        <SmartSplitterTagsLayer
          buildings={extVisibleBuildings}
          labelScale={labelScale}
          highlightSets={highlightSets}
          selectedBuildingActorId={selectedBuildingActorId}
          hoveredBuildingActorId={hoveredBuildingActorId}
          showAllTags={showSplitterTags && effectiveLabelMode !== 'off'}
        />
      )}

      {/* Progressive-disclosure 3D labels: compact 1-line stage pills OR grouped problem badges */}
      {showStageLabels &&
        effectiveLabelMode === 'stations_rows' &&
        (extLayout.recipe_banks?.length ?? 0) > 0 && (
          <RecipeBanksLayer
            banks={extLayout.recipe_banks ?? []}
            floors={visibleFloors}
            floorRange={floorRange}
            labelScale={labelScale}
          />
        )}
      {showStageLabels && effectiveLabelMode === 'problems_only' && (
        <ProblemBadgesLayer
          buildings={extVisibleBuildings}
          labelScale={labelScale}
        />
      )}

      {/* Diagnostic Fix Overlay (beacons, hop gradient badges, animated loop-back/wire guides) */}
      {activeOverlay && (
        <FixOverlay3D
          overlay={activeOverlay}
          buildings={visibleBuildings}
          splines={visibleSplines}
          labelScale={labelScale}
        />
      )}

      {/* Hover / click port-level I/O rate & buffer-fill pills */}
      {inspectedIOBuilding && (
        <MachinePortIOPills
          building={inspectedIOBuilding}
          labelScale={labelScale}
        />
      )}

      {/* Cubic Hermite belt & pipe tubes */}
      {preparedSplines.map((ps) => (
        <SplineTubeItem
          key={ps.spline.actor_id}
          prepared={ps}
          onSelect={(actorId) => onSelectEntity({ kind: 'spline', actorId })}
        />
      ))}

      {/* Vertical conveyor lift columns */}
      {preparedLifts.map((pl) => (
        <LiftColumnItem
          key={pl.lift.actor_id}
          prepared={pl}
          onSelect={(actorId) => onSelectEntity({ kind: 'lift', actorId })}
        />
      ))}

      {/* Animated directional flow pulses */}
      <FlowPulsesLayer
        preparedSplines={preparedSplines}
        preparedLifts={preparedLifts}
        animate={showFlowAnimation}
      />

      <CameraController
        bounds={bounds}
        preset={cameraPreset}
        presetNonce={cameraPresetNonce}
        factoryId={layout.factory_id}
        overlayCameraTarget={overlayCameraTarget}
      />
    </>
  );
}

export function FactoryScene3D(props: FactoryScene3DProps) {
  const { onContextLost, onSelectEntity, onSelectBoundaryCap } = props;

  return (
    <Canvas
      dpr={[1, 2]}
      camera={{ fov: 45, near: 0.5, far: 4000, position: [60, 50, 60] }}
      gl={{
        antialias: true,
        powerPreference: 'high-performance',
        alpha: false,
      }}
      onPointerMissed={() => {
        onSelectEntity(null);
        onSelectBoundaryCap?.(null);
      }}
      onCreated={({ gl }) => {
        const canvas = gl.domElement;
        const handleLost = (evt: Event) => {
          evt.preventDefault();
          onContextLost?.();
        };
        canvas.addEventListener('webglcontextlost', handleLost, false);
      }}
    >
      <SceneContents {...props} />
    </Canvas>
  );
}
