import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentRef,
} from 'react';
import { Canvas, useFrame, useThree, type ThreeEvent } from '@react-three/fiber';
import { Grid, Html, OrbitControls } from '@react-three/drei';
import * as THREE from 'three';
import type {
  CameraPreset3D,
  ColorMode3D,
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

export interface FactoryScene3DProps {
  layout: FactoryLayout3D;
  visibleBuildings: BuildingInstance3D[];
  visibleSplines: SplineFlow3D[];
  visibleLifts: LiftFlow3D[];
  visibleFloors: FloorLevel3D[];
  colorMode: ColorMode3D;
  showFlowAnimation: boolean;
  showFloorSlabs: boolean;
  highlightSets: ItemPathHighlightSets | null;
  selectedEntity: Selected3DEntity | null;
  onSelectEntity: (entity: Selected3DEntity | null) => void;
  cameraPreset: CameraPreset3D;
  cameraPresetNonce: number;
  onContextLost?: () => void;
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
  selectedActorId,
  onSelect,
}: {
  archetype: ArchetypeKey;
  buildings: BuildingInstance3D[];
  colorMode: ColorMode3D;
  dimmed: boolean;
  selectedActorId: string | null;
  onSelect: (actorId: string) => void;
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

      const baseHex =
        colorMode === 'health'
          ? getHealth3DHex(b.health_status)
          : getCategory3DHex(b.category);
      color.set(baseHex);

      if (dimmed) {
        color.lerp(dimBase, 0.72);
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
  }, [buildings, colorMode, dimmed, selectedActorId, hoveredIdx]);

  if (buildings.length === 0) return null;

  const handleClick = (evt: ThreeEvent<MouseEvent>) => {
    evt.stopPropagation();
    if (evt.instanceId !== undefined && buildings[evt.instanceId]) {
      onSelect(buildings[evt.instanceId].actor_id);
    }
  };

  const handlePointerOver = (evt: ThreeEvent<PointerEvent>) => {
    evt.stopPropagation();
    if (evt.instanceId !== undefined) {
      setHoveredIdx(evt.instanceId);
      document.body.style.cursor = 'pointer';
    }
  };

  const handlePointerOut = () => {
    setHoveredIdx(null);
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
        opacity={dimmed ? 0.18 : 0.96}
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
}

function SplineTubeItem({
  prepared,
  onSelect,
}: {
  prepared: PreparedSpline;
  onSelect: (actorId: string) => void;
}) {
  const { spline, curve, dimmed, selected } = prepared;
  const radius = spline.kind === 'pipe' ? 0.38 : 0.52;
  const tubularSegments = Math.max(10, Math.min(48, Math.round(prepared.length * 1.4)));
  const radialSegments = spline.kind === 'pipe' ? 10 : 6;

  const geometry = useMemo(
    () => new THREE.TubeGeometry(curve, tubularSegments, radius, radialSegments, false),
    [curve, tubularSegments, radius, radialSegments],
  );

  useEffect(() => {
    return () => {
      geometry.dispose();
    };
  }, [geometry]);

  const color = useMemo(() => {
    if (selected) return '#38bdf8';
    if (dimmed) return '#1e293b';
    return spline.traced_color || '#64748b';
  }, [selected, dimmed, spline.traced_color]);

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
        color={color}
        emissive={selected ? '#0ea5e9' : dimmed ? '#000000' : color}
        emissiveIntensity={selected ? 0.45 : dimmed ? 0 : 0.16}
        roughness={0.4}
        metalness={0.35}
        transparent={dimmed}
        opacity={dimmed ? 0.15 : 0.88}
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
}: {
  floors: FloorLevel3D[];
  bounds: SceneBoundsInfo;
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
          <Html
            position={[-slabWidth * 0.5 + 2, 0.4, -slabDepth * 0.5 + 2]}
            distanceFactor={90}
            style={{ pointerEvents: 'none' }}
          >
            <div className="whitespace-nowrap rounded border border-sky-500/30 bg-[#080d16]/85 px-2 py-0.5 font-mono text-[10px] text-sky-300 shadow">
              {floor.label} ({floor.machine_count})
            </div>
          </Html>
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
}: {
  bounds: SceneBoundsInfo;
  preset: CameraPreset3D;
  presetNonce: number;
  factoryId: string;
}) {
  const { camera } = useThree();
  const controlsRef = useRef<ComponentRef<typeof OrbitControls> | null>(null);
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

function SceneContents({
  layout,
  visibleBuildings,
  visibleSplines,
  visibleLifts,
  visibleFloors,
  colorMode,
  showFlowAnimation,
  showFloorSlabs,
  highlightSets,
  selectedEntity,
  onSelectEntity,
  cameraPreset,
  cameraPresetNonce,
}: FactoryScene3DProps) {
  const bounds = useMemo(() => computeSceneBounds(layout), [layout]);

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
        highlightSets !== null && !highlightSets.buildingIds.has(inst.actor_id);
      if (isDimmed) {
        groups[arch].dim.push(inst);
      } else {
        groups[arch].lit.push(inst);
      }
    }
    return groups;
  }, [visibleBuildings, highlightSets]);

  const selectedBuilding = useMemo(() => {
    if (!selectedEntity || selectedEntity.kind !== 'building') return null;
    return visibleBuildings.find((b) => b.actor_id === selectedEntity.actorId) ?? null;
  }, [selectedEntity, visibleBuildings]);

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
      const dimmed =
        highlightSets !== null && !highlightSets.splineIds.has(spline.actor_id);
      const selected =
        selectedEntity?.kind === 'spline' && selectedEntity.actorId === spline.actor_id;

      result.push({
        spline,
        curve,
        length: Math.max(1, chordLen),
        flowState,
        dimmed,
        selected,
      });
    }
    return result;
  }, [visibleSplines, visibleBuildings, highlightSets, selectedEntity]);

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
        highlightSets !== null && !highlightSets.liftIds.has(lift.actor_id);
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
  }, [visibleLifts, visibleBuildings, highlightSets, selectedEntity]);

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
        <FloorSlabsLayer floors={visibleFloors} bounds={bounds} />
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
                selectedActorId={selectedBuildingActorId}
                onSelect={(actorId) => onSelectEntity({ kind: 'building', actorId })}
              />
            )}
            {bucket.dim.length > 0 && (
              <InstancedBuildingGroup
                archetype={arch}
                buildings={bucket.dim}
                colorMode={colorMode}
                dimmed
                selectedActorId={selectedBuildingActorId}
                onSelect={(actorId) => onSelectEntity({ kind: 'building', actorId })}
              />
            )}
          </group>
        );
      })}

      {/* Subtle inferred wireframe cap on unpowered buildings */}
      {colorMode === 'health' && <UnpoweredInferredRings buildings={visibleBuildings} />}

      {/* Selection wireframe highlight */}
      {selectedBuilding && <SelectedBuildingOutline building={selectedBuilding} />}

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
      />
    </>
  );
}

export function FactoryScene3D(props: FactoryScene3DProps) {
  const { onContextLost, onSelectEntity } = props;

  return (
    <Canvas
      dpr={[1, 2]}
      camera={{ fov: 45, near: 0.5, far: 4000, position: [60, 50, 60] }}
      gl={{
        antialias: true,
        powerPreference: 'high-performance',
        alpha: false,
      }}
      onPointerMissed={() => onSelectEntity(null)}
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
