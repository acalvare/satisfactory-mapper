import * as THREE from 'three';
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js';

export type ArchetypeKey =
  | 'smelter'
  | 'foundry'
  | 'constructor'
  | 'assembler'
  | 'manufacturer'
  | 'refinery'
  | 'blender'
  | 'packager'
  | 'particle_accelerator'
  | 'converter'
  | 'quantum_encoder'
  | 'generator'
  | 'extractor'
  | 'water_extractor'
  | 'splitter'
  | 'storage'
  | 'fluid_buffer'
  | 'train_station'
  | 'freight_platform'
  | 'sink'
  | 'pipe_junction'
  | 'pipe_pump_valve'
  | 'passthrough_hole'
  | 'default';

export const ALL_ARCHETYPES: readonly ArchetypeKey[] = [
  'smelter',
  'foundry',
  'constructor',
  'assembler',
  'manufacturer',
  'refinery',
  'blender',
  'packager',
  'particle_accelerator',
  'converter',
  'quantum_encoder',
  'generator',
  'extractor',
  'water_extractor',
  'splitter',
  'storage',
  'fluid_buffer',
  'train_station',
  'freight_platform',
  'sink',
  'pipe_junction',
  'pipe_pump_valve',
  'passthrough_hole',
  'default',
] as const;

export const ARCHETYPE_LABELS: Record<ArchetypeKey, string> = {
  smelter: 'Smelter Furnace',
  foundry: 'Dual-Chute Foundry',
  constructor: 'Gantry Constructor',
  assembler: 'Assembly Bridge',
  manufacturer: 'Industrial Manufacturer',
  refinery: 'Distillation Refinery',
  blender: 'Dome Mixing Blender',
  packager: 'Fluid Packager',
  particle_accelerator: 'Particle Accelerator Ring',
  converter: 'Quantum Converter',
  quantum_encoder: 'Quantum Encoder Lab',
  generator: 'Power Generator',
  extractor: 'Drill Rig Extractor',
  water_extractor: 'Water Pump Dome',
  splitter: 'Directional Splitter / Junction',
  storage: 'Ribbed Storage Container',
  fluid_buffer: 'Cylindrical Fluid Tank',
  train_station: 'Train Station Gantry',
  freight_platform: 'Freight Crane Platform',
  sink: 'AWESOME Sink Hopper',
  pipe_junction: '4-Way Pipe Junction',
  pipe_pump_valve: 'Inline Pipe Pump / Valve',
  passthrough_hole: 'Wall / Floor Passthrough',
  default: 'Industrial Block',
};

export function getArchetypeLabel(archetype: ArchetypeKey): string {
  return ARCHETYPE_LABELS[archetype] ?? ARCHETYPE_LABELS.default;
}

/**
 * Classifies any Satisfactory building class path (covering all 77 classes in
 * building_specs_3d.json plus fallback category/label matching) into a distinct
 * procedural 3D archetype.
 */
export function classifyBuildingArchetype(
  classPath: string,
  category: string,
  label?: string,
): ArchetypeKey {
  const cls = (classPath || '').toLowerCase();
  const cat = (category || '').toLowerCase();
  const lbl = (label || '').toLowerCase();

  // Extract trailing short class name if a full Unreal path was passed
  const short = cls.includes('.') ? cls.slice(cls.lastIndexOf('.') + 1) : cls;

  // 1. Specific production & quantum machines
  if (short.includes('smelter') || lbl.includes('smelter')) return 'smelter';
  if (short.includes('foundry') || lbl.includes('foundry')) return 'foundry';
  if (short.includes('constructor') || lbl.includes('constructor')) return 'constructor';
  if (short.includes('assembler') || lbl.includes('assembler')) return 'assembler';
  if (short.includes('manufacturer') || lbl === 'manufacturer') return 'manufacturer';
  if (short.includes('oilrefinery') || short.includes('refinery') || lbl.includes('refinery')) {
    return 'refinery';
  }
  if (short.includes('blender') || lbl.includes('blender')) return 'blender';
  if (short.includes('packager') || lbl.includes('packager')) return 'packager';
  if (
    short.includes('hadroncollider') ||
    short.includes('particleaccelerator') ||
    short.includes('portal') ||
    cat === 'portal' ||
    lbl.includes('particle accelerator') ||
    lbl.includes('portal')
  ) {
    return 'particle_accelerator';
  }
  if (
    short.includes('quantumencoder') ||
    lbl.includes('quantum encoder')
  ) {
    return 'quantum_encoder';
  }
  if (
    short.includes('converter') ||
    short.includes('alienpowerbuilding') ||
    cat === 'power_booster' ||
    lbl.includes('converter') ||
    lbl.includes('power augmenter')
  ) {
    return 'converter';
  }

  // 2. Generators
  if (short.includes('generator') || cat === 'generator') {
    return 'generator';
  }

  // 3. Extractors (Water Extractor gets dedicated pump dome; drills/miners/oil/fracking get derrick)
  if (short.includes('waterpump') || lbl.includes('water extractor')) {
    return 'water_extractor';
  }
  if (
    short.includes('miner') ||
    short.includes('oilpump') ||
    short.includes('fracking') ||
    short.includes('radartower') ||
    short.includes('spaceelevator') ||
    cat === 'extractor' ||
    cat === 'radar' ||
    cat === 'space_elevator'
  ) {
    return 'extractor';
  }

  // 4. Train stations & freight / vehicle / drone platforms
  if (short.includes('trainstation') || cat === 'train_station') {
    return 'train_station';
  }
  if (
    short.includes('traindockingstation') ||
    short.includes('trainplatform') ||
    short.includes('truckstation') ||
    short.includes('dronestation') ||
    cat === 'train_platform' ||
    cat === 'vehicle_station' ||
    cat === 'drone_station'
  ) {
    return 'freight_platform';
  }

  // 5. AWESOME Sink
  if (short.includes('resourcesink') || cat === 'sink' || lbl.includes('sink')) {
    return 'sink';
  }

  // 5b. Compact pipeline & belt fittings (junctions, pumps, valves, wall/floor passthroughs)
  if (
    short.includes('pipelinejunction_cross') ||
    short.includes('pipelinejunction') ||
    cat === 'pipe_junction'
  ) {
    return 'pipe_junction';
  }
  if (
    short.includes('pipelinepump') ||
    short.includes('valve') ||
    cat === 'pipe_pump_valve'
  ) {
    return 'pipe_pump_valve';
  }
  if (
    short.includes('pipelineholewall') ||
    short.includes('pipelinefloorhole') ||
    short.includes('conveyorbeltwallhole') ||
    short.includes('conveyorliftfloorhole') ||
    short.includes('wallhole') ||
    short.includes('floorhole') ||
    cat === 'passthrough_hole'
  ) {
    return 'passthrough_hole';
  }

  // 6. Fluid buffers and power storage
  if (
    short.includes('industrialtank') ||
    short.includes('pipestoragetank') ||
    short.includes('powerstorage') ||
    cat === 'power_storage' ||
    cat === 'fluid_buffer' ||
    lbl.includes('fluid buffer') ||
    lbl.includes('power storage')
  ) {
    return 'fluid_buffer';
  }

  // 7. Splitters, mergers, and power switches
  if (
    short.includes('splitter') ||
    short.includes('merger') ||
    short.includes('powerswitch') ||
    cat === 'splitter_merger' ||
    cat === 'splitter' ||
    cat === 'merger' ||
    cat === 'power_switch'
  ) {
    return 'splitter';
  }

  // 8. Solid storage containers & dimensional depot
  if (
    short.includes('storage') ||
    short.includes('centralstorage') ||
    cat === 'storage'
  ) {
    return 'storage';
  }

  // 9. Category-level fallbacks for any unknown production / variable buildings
  if (cat === 'variable_manufacturer') return 'converter';
  if (cat === 'manufacturer' || cat === 'production') return 'manufacturer';

  // Belts, lifts, pipelines, rail signals/tracks, and unrecognized classes
  return 'default';
}

// ---------------------------------------------------------------------------
// Low-level Geometry Composition & Normalization Helpers
// ---------------------------------------------------------------------------

function place(
  geo: THREE.BufferGeometry,
  x: number,
  y: number,
  z: number,
  rx = 0,
  ry = 0,
  rz = 0,
  sx = 1,
  sy = 1,
  sz = 1,
): THREE.BufferGeometry {
  if (sx !== 1 || sy !== 1 || sz !== 1) {
    geo.scale(sx, sy, sz);
  }
  if (rx !== 0) geo.rotateX(rx);
  if (ry !== 0) geo.rotateY(ry);
  if (rz !== 0) geo.rotateZ(rz);
  if (x !== 0 || y !== 0 || z !== 0) {
    geo.translate(x, y, z);
  }
  return geo;
}

function box(
  w: number,
  h: number,
  d: number,
  x: number,
  yCenter: number,
  z: number,
  rx = 0,
  ry = 0,
  rz = 0,
): THREE.BufferGeometry {
  return place(new THREE.BoxGeometry(w, h, d), x, yCenter, z, rx, ry, rz);
}

function cyl(
  rTop: number,
  rBot: number,
  h: number,
  radialSegs: number,
  x: number,
  yCenter: number,
  z: number,
  rx = 0,
  ry = 0,
  rz = 0,
): THREE.BufferGeometry {
  return place(
    new THREE.CylinderGeometry(rTop, rBot, h, radialSegs),
    x,
    yCenter,
    z,
    rx,
    ry,
    rz,
  );
}

function sphere(
  radius: number,
  wSegs: number,
  hSegs: number,
  x: number,
  yCenter: number,
  z: number,
  sx = 1,
  sy = 1,
  sz = 1,
): THREE.BufferGeometry {
  return place(
    new THREE.SphereGeometry(radius, wSegs, hSegs),
    x,
    yCenter,
    z,
    0,
    0,
    0,
    sx,
    sy,
    sz,
  );
}

function torus(
  radius: number,
  tube: number,
  rSegs: number,
  tSegs: number,
  x: number,
  yCenter: number,
  z: number,
  rx = 0,
  ry = 0,
  rz = 0,
): THREE.BufferGeometry {
  return place(
    new THREE.TorusGeometry(radius, tube, rSegs, tSegs),
    x,
    yCenter,
    z,
    rx,
    ry,
    rz,
  );
}

/**
 * Creates a triangular roof ridge prism oriented with ridge running along X
 * (width along X, height along Y, depth along Z).
 */
function pitchedPrism(
  widthX: number,
  heightY: number,
  depthZ: number,
  x: number,
  yBottom: number,
  z: number,
): THREE.BufferGeometry {
  const shape = new THREE.Shape();
  shape.moveTo(-depthZ * 0.5, 0);
  shape.lineTo(depthZ * 0.5, 0);
  shape.lineTo(0, heightY);
  shape.closePath();

  const geo = new THREE.ExtrudeGeometry(shape, {
    depth: widthX,
    bevelEnabled: false,
    steps: 1,
  });
  // ExtrudeGeometry extrudes along +Z; rotate around Y so extrusion runs along X
  geo.translate(0, 0, -widthX * 0.5);
  geo.rotateY(Math.PI * 0.5);
  geo.translate(x, yBottom, z);
  return geo;
}

/**
 * Strips inconsistent attributes and converts to non-indexed with clean vertex
 * normals so mergeGeometries succeeds with zero WebGL warnings.
 */
function normalizePartForMerge(raw: THREE.BufferGeometry): THREE.BufferGeometry {
  let geo = raw;
  if (geo.index !== null) {
    const expanded = geo.toNonIndexed();
    geo.dispose();
    geo = expanded;
  }

  if (!geo.getAttribute('normal')) {
    geo.computeVertexNormals();
  }

  // Keep only position and normal so all primitives have identical attribute layouts
  const attrNames = Object.keys(geo.attributes);
  for (const name of attrNames) {
    if (name !== 'position' && name !== 'normal') {
      geo.deleteAttribute(name);
    }
  }

  geo.clearGroups();
  return geo;
}

/**
 * Merges multiple parts and normalizes the combined mesh to exactly
 * X in [-0.5, 0.5], Z in [-0.5, 0.5], and Y in [0, 1].
 */
function mergeAndNormalize(parts: THREE.BufferGeometry[]): THREE.BufferGeometry {
  const prepared = parts.map(normalizePartForMerge);
  const merged = mergeGeometries(prepared, false);
  for (const p of prepared) {
    p.dispose();
  }

  if (!merged) {
    const fallback = new THREE.BoxGeometry(1, 1, 1);
    fallback.translate(0, 0.5, 0);
    return normalizePartForMerge(fallback);
  }

  merged.computeBoundingBox();
  const bb = merged.boundingBox;
  if (bb) {
    const cx = (bb.min.x + bb.max.x) * 0.5;
    const cz = (bb.min.z + bb.max.z) * 0.5;
    const ex = Math.max(0.0001, bb.max.x - bb.min.x);
    const ey = Math.max(0.0001, bb.max.y - bb.min.y);
    const ez = Math.max(0.0001, bb.max.z - bb.min.z);

    merged.translate(-cx, -bb.min.y, -cz);
    merged.scale(1 / ex, 1 / ey, 1 / ez);
  }

  // Re-normalize vertex normals after unit-fit scaling so lighting stays crisp
  const normAttr = merged.getAttribute('normal');
  if (normAttr) {
    const v = new THREE.Vector3();
    for (let i = 0; i < normAttr.count; i += 1) {
      v.fromBufferAttribute(normAttr, i);
      if (v.lengthSq() > 0.00001) {
        v.normalize();
        normAttr.setXYZ(i, v.x, v.y, v.z);
      }
    }
    normAttr.needsUpdate = true;
  }

  merged.computeBoundingBox();
  merged.computeBoundingSphere();
  return merged;
}

// ---------------------------------------------------------------------------
// Archetype Builders (authored in [-0.5..0.5] X/Z and [0..1] Y)
// ---------------------------------------------------------------------------

function buildSmelter(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Heavy base plinth
    box(0.96, 0.14, 0.96, 0, 0.07, 0),
    // Furnace core housing
    box(0.84, 0.40, 0.62, 0, 0.34, -0.06),
    // Sloped upper furnace hood
    cyl(0.32, 0.46, 0.14, 4, 0, 0.61, -0.06, 0, Math.PI * 0.25, 0),
    // Tall tapered chimney stack
    cyl(0.11, 0.17, 0.56, 12, 0.16, 0.70, -0.18),
    // Chimney exhaust collar
    cyl(0.14, 0.13, 0.05, 12, 0.16, 0.975, -0.18),
    // Front intake bay shroud
    box(0.56, 0.28, 0.28, 0, 0.28, 0.34),
    // Intake feeder lip
    box(0.44, 0.10, 0.12, 0, 0.19, 0.44),
    // Rear discharge collar
    box(0.44, 0.22, 0.14, 0, 0.25, -0.42),
    // Side heat-exchanger fins
    box(0.08, 0.30, 0.10, -0.44, 0.34, -0.18),
    box(0.08, 0.30, 0.10, -0.44, 0.34, 0.04),
  ]);
}

function buildFoundry(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Wide industrial base slab
    box(1.0, 0.14, 0.96, 0, 0.07, 0),
    // Wide dual-chamber furnace block
    box(0.94, 0.42, 0.58, 0, 0.35, -0.05),
    // Upper furnace crown block
    box(0.82, 0.10, 0.46, 0, 0.61, -0.06),
    // Dual front intake chutes side-by-side
    box(0.30, 0.28, 0.28, -0.25, 0.28, 0.34),
    box(0.30, 0.28, 0.28, 0.25, 0.28, 0.34),
    // Angled hopper shields over chutes
    box(0.28, 0.08, 0.24, -0.25, 0.44, 0.30, 0.32, 0, 0),
    box(0.28, 0.08, 0.24, 0.25, 0.44, 0.30, 0.32, 0, 0),
    // Rear output bay
    box(0.44, 0.24, 0.14, 0, 0.26, -0.42),
    // Twin vertical exhaust stacks
    cyl(0.10, 0.14, 0.46, 12, -0.24, 0.75, -0.14),
    cyl(0.10, 0.14, 0.46, 12, 0.24, 0.75, -0.14),
    // Exhaust stack rims
    cyl(0.125, 0.115, 0.05, 12, -0.24, 0.975, -0.14),
    cyl(0.125, 0.115, 0.05, 12, 0.24, 0.975, -0.14),
    // Cross-duct bracing between stacks
    box(0.44, 0.08, 0.10, 0, 0.74, -0.14),
  ]);
}

function buildConstructor(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Compact base frame
    box(0.96, 0.16, 0.98, 0, 0.08, 0),
    // Side conveyor guide rails
    box(0.10, 0.12, 0.92, -0.42, 0.22, 0),
    box(0.10, 0.12, 0.92, 0.42, 0.22, 0),
    // Central conveyor workbed
    box(0.52, 0.10, 0.96, 0, 0.21, 0),
    // Overhead gantry left & right pillars
    box(0.18, 0.70, 0.36, -0.39, 0.51, 0),
    box(0.18, 0.70, 0.36, 0.39, 0.51, 0),
    // Angled shoulder gussets
    box(0.16, 0.16, 0.30, -0.28, 0.78, 0, 0, 0, -0.55),
    box(0.16, 0.16, 0.30, 0.28, 0.78, 0, 0, 0, 0.55),
    // Overhead gantry arch beam
    box(0.98, 0.16, 0.38, 0, 0.92, 0),
    // Central stamping piston cylinder & press head
    cyl(0.13, 0.13, 0.36, 12, 0, 0.66, 0),
    box(0.36, 0.11, 0.28, 0, 0.44, 0),
    // Front and rear port frames
    box(0.46, 0.24, 0.10, 0, 0.28, 0.44),
    box(0.46, 0.24, 0.10, 0, 0.28, -0.44),
  ]);
}

function buildAssembler(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Wide dual-input chassis base
    box(0.98, 0.16, 0.98, 0, 0.08, 0),
    // Dual front input port housings
    box(0.32, 0.24, 0.22, -0.27, 0.28, 0.38),
    box(0.32, 0.24, 0.22, 0.27, 0.28, 0.38),
    // Rear single output port housing
    box(0.42, 0.24, 0.20, 0, 0.28, -0.39),
    // Central assembly floor deck
    box(0.84, 0.12, 0.60, 0, 0.22, 0),
    // Twin side arm towers
    box(0.22, 0.68, 0.42, -0.38, 0.50, 0.04),
    box(0.22, 0.68, 0.42, 0.38, 0.50, 0.04),
    // Twin inward manipulator arms
    box(0.24, 0.10, 0.12, -0.19, 0.58, 0.06, 0, 0, -0.38),
    box(0.24, 0.10, 0.12, 0.19, 0.58, 0.06, 0, 0, 0.38),
    // Angled overhead assembly bridge
    box(0.98, 0.15, 0.36, 0, 0.88, 0.02, 0.18, 0, 0),
    // Crown gantry rail
    box(0.76, 0.08, 0.18, 0, 0.96, 0.0),
    // Rear motor and gearbox block
    box(0.74, 0.36, 0.26, 0, 0.44, -0.26),
  ]);
}

function buildManufacturer(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Broad 4-input industrial floor foundation
    box(1.0, 0.14, 1.0, 0, 0.07, 0),
    // 4-input front port bays
    box(0.17, 0.22, 0.18, -0.36, 0.25, 0.41),
    box(0.17, 0.22, 0.18, -0.12, 0.25, 0.41),
    box(0.17, 0.22, 0.18, 0.12, 0.25, 0.41),
    box(0.17, 0.22, 0.18, 0.36, 0.25, 0.41),
    // Main wide production hall
    box(0.94, 0.48, 0.70, 0, 0.38, -0.02),
    // Exterior structural side pilasters
    box(0.06, 0.46, 0.10, -0.47, 0.38, 0.22),
    box(0.06, 0.46, 0.10, -0.47, 0.38, -0.04),
    box(0.06, 0.46, 0.10, -0.47, 0.38, -0.28),
    box(0.06, 0.46, 0.10, 0.47, 0.38, 0.22),
    box(0.06, 0.46, 0.10, 0.47, 0.38, -0.04),
    box(0.06, 0.46, 0.10, 0.47, 0.38, -0.28),
    // Pitched industrial roof ridges (3 bays)
    pitchedPrism(0.92, 0.22, 0.22, 0, 0.62, 0.21),
    pitchedPrism(0.92, 0.22, 0.22, 0, 0.62, -0.01),
    pitchedPrism(0.92, 0.22, 0.22, 0, 0.62, -0.23),
    // Rear exhaust hood & twin vents
    box(0.76, 0.24, 0.22, 0, 0.74, -0.36),
    cyl(0.08, 0.10, 0.16, 10, -0.20, 0.92, -0.36),
    cyl(0.08, 0.10, 0.16, 10, 0.20, 0.92, -0.36),
    // Rear output chute
    box(0.32, 0.22, 0.14, 0, 0.25, -0.43),
  ]);
}

function buildRefinery(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Industrial deck base
    box(0.98, 0.10, 0.98, 0, 0.05, 0),
    // Pipe deck & manifold platform
    box(0.88, 0.16, 0.86, 0, 0.18, 0),
    // Tall central vertical distillation tower
    cyl(0.23, 0.27, 0.66, 16, -0.10, 0.54, -0.06),
    // Distillation tower dome cap
    sphere(0.23, 14, 10, -0.10, 0.87, -0.06, 1, 0.45, 1),
    // Distillation tower structural collars
    torus(0.26, 0.025, 6, 16, -0.10, 0.42, -0.06, Math.PI * 0.5, 0, 0),
    torus(0.25, 0.025, 6, 16, -0.10, 0.66, -0.06, Math.PI * 0.5, 0, 0),
    // Cylindrical side cracking tank
    cyl(0.20, 0.20, 0.46, 14, 0.27, 0.34, 0.18),
    sphere(0.20, 12, 8, 0.27, 0.57, 0.18, 1, 0.4, 1),
    // Tall slender smokestack reaching full height
    cyl(0.075, 0.105, 0.78, 12, 0.30, 0.61, -0.30),
    cyl(0.10, 0.09, 0.04, 12, 0.30, 0.98, -0.30),
    // Overhead transfer pipes across pipe deck
    cyl(0.045, 0.045, 0.46, 8, 0.08, 0.44, 0.08, 0, 0, Math.PI * 0.5),
    cyl(0.045, 0.045, 0.46, 8, 0.10, 0.58, -0.18, 0, 0, Math.PI * 0.5),
    // Front & rear dual port housings
    box(0.68, 0.16, 0.18, 0, 0.18, 0.40),
    box(0.68, 0.16, 0.18, 0, 0.18, -0.40),
  ]);
}

function buildBlender(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Structural base frame
    box(0.98, 0.14, 0.96, 0, 0.07, 0),
    // Iconic central spherical mixing vessel
    sphere(0.31, 18, 14, 0, 0.52, 0.02),
    // Equatorial structural ring around mixing vessel
    torus(0.33, 0.035, 8, 20, 0, 0.52, 0.02, Math.PI * 0.5, 0, 0),
    // Top agitator motor & shaft cap
    cyl(0.10, 0.15, 0.22, 12, 0, 0.89, 0.02),
    // Twin cylindrical side tanks
    cyl(0.135, 0.135, 0.54, 14, -0.36, 0.41, -0.12),
    sphere(0.135, 12, 8, -0.36, 0.68, -0.12, 1, 0.55, 1),
    cyl(0.135, 0.135, 0.54, 14, 0.36, 0.41, -0.12),
    sphere(0.135, 12, 8, 0.36, 0.68, -0.12, 1, 0.55, 1),
    // Feed ducts linking side tanks to central dome
    cyl(0.045, 0.045, 0.28, 8, -0.22, 0.62, -0.05, 0, 0, Math.PI * 0.5),
    cyl(0.045, 0.045, 0.28, 8, 0.22, 0.62, -0.05, 0, 0, Math.PI * 0.5),
    // 4 frame support struts
    box(0.08, 0.44, 0.08, -0.32, 0.32, 0.28, -0.25, 0, -0.25),
    box(0.08, 0.44, 0.08, 0.32, 0.32, 0.28, -0.25, 0, 0.25),
    box(0.08, 0.44, 0.08, -0.32, 0.32, -0.32, 0.25, 0, -0.25),
    box(0.08, 0.44, 0.08, 0.32, 0.32, -0.32, 0.25, 0, 0.25),
    // Front manifold ports
    box(0.62, 0.20, 0.18, 0, 0.24, 0.39),
  ]);
}

function buildPackager(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Compact square base
    box(0.96, 0.14, 0.96, 0, 0.07, 0),
    // Stepped box-conveyor tower in rear
    box(0.76, 0.56, 0.50, 0, 0.42, -0.18),
    // Upper packaging chute & hopper
    box(0.54, 0.30, 0.40, 0, 0.85, -0.16),
    // Front cylindrical fluid tank
    cyl(0.19, 0.19, 0.50, 14, 0.23, 0.39, 0.24),
    sphere(0.19, 12, 8, 0.23, 0.64, 0.24, 1, 0.45, 1),
    // Pipe connecting tank top to upper tower
    cyl(0.05, 0.05, 0.34, 8, 0.23, 0.72, 0.06, Math.PI * 0.5, 0, 0),
    // Front box-conveyor intake/output bay
    box(0.40, 0.26, 0.34, -0.24, 0.27, 0.27),
    // Conveyor hood lip
    box(0.36, 0.08, 0.20, -0.24, 0.43, 0.22, 0.22, 0, 0),
  ]);
}

function buildParticleAccelerator(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Heavy collider foundation pad
    box(0.98, 0.12, 0.98, 0, 0.06, 0),
    // Dramatic large accelerator torus ring (slightly canted for strong 3D silhouette)
    torus(0.38, 0.095, 12, 28, 0, 0.56, 0, Math.PI * 0.5 + 0.18, 0, 0),
    // Secondary upper stabilization ring
    torus(0.24, 0.035, 8, 22, 0, 0.80, 0, Math.PI * 0.5, 0, 0),
    // Central collider core column
    cyl(0.13, 0.19, 0.82, 14, 0, 0.53, 0),
    // Collider core top emitter cap
    cyl(0.08, 0.15, 0.12, 12, 0, 0.94, 0),
    // 4 heavy support pylons anchoring the torus ring
    box(0.14, 0.52, 0.14, -0.35, 0.34, -0.32),
    box(0.14, 0.52, 0.14, 0.35, 0.34, -0.32),
    box(0.14, 0.52, 0.14, -0.35, 0.34, 0.32),
    box(0.14, 0.52, 0.14, 0.35, 0.34, 0.32),
    // Magnetic containment clamp collars on the ring
    box(0.18, 0.22, 0.18, -0.37, 0.56, 0),
    box(0.18, 0.22, 0.18, 0.37, 0.56, 0),
    // Front & rear particle beam feed bays
    box(0.34, 0.26, 0.16, 0, 0.25, 0.40),
    box(0.34, 0.26, 0.16, 0, 0.25, -0.40),
  ]);
}

function buildConverter(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Octagonal base platform
    cyl(0.49, 0.50, 0.14, 8, 0, 0.07, 0, 0, Math.PI / 8, 0),
    // Hexagonal quantum conversion chamber
    cyl(0.28, 0.34, 0.56, 6, 0, 0.42, 0),
    // Twin side cooling fin arrays (3 stacked angled fins per side)
    box(0.22, 0.06, 0.44, -0.38, 0.26, 0, 0, 0, 0.22),
    box(0.24, 0.06, 0.40, -0.38, 0.42, 0, 0, 0, 0.22),
    box(0.20, 0.06, 0.34, -0.36, 0.58, 0, 0, 0, 0.22),
    box(0.22, 0.06, 0.44, 0.38, 0.26, 0, 0, 0, -0.22),
    box(0.24, 0.06, 0.40, 0.38, 0.42, 0, 0, 0, -0.22),
    box(0.20, 0.06, 0.34, 0.36, 0.58, 0, 0, 0, -0.22),
    // Upper containment ring
    torus(0.24, 0.04, 8, 18, 0, 0.72, 0, Math.PI * 0.5, 0, 0),
    // Top electromagnetic coil spire
    cyl(0.09, 0.17, 0.26, 8, 0, 0.87, 0),
    torus(0.15, 0.028, 8, 16, 0, 0.86, 0, Math.PI * 0.5, 0, 0),
    // Front & rear material ports
    box(0.32, 0.20, 0.16, 0, 0.22, 0.40),
    box(0.32, 0.20, 0.16, 0, 0.22, -0.40),
  ]);
}

function buildQuantumEncoder(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Wide elongated laboratory base deck
    box(0.96, 0.14, 1.0, 0, 0.07, 0),
    // Central raised accelerator spine
    box(0.44, 0.18, 0.90, 0, 0.23, 0),
    // Rear vertical crystal pylon (pedestal + faceted crystal spire)
    cyl(0.16, 0.22, 0.36, 6, 0, 0.40, -0.26),
    cyl(0.04, 0.17, 0.42, 6, 0, 0.79, -0.26),
    // Front vertical crystal pylon (pedestal + faceted crystal spire)
    cyl(0.16, 0.22, 0.36, 6, 0, 0.40, 0.26),
    cyl(0.04, 0.17, 0.42, 6, 0, 0.79, 0.26),
    // Flanking side stabilizer wings
    box(0.18, 0.38, 0.26, -0.38, 0.33, -0.26),
    box(0.18, 0.38, 0.26, 0.38, 0.33, -0.26),
    box(0.18, 0.38, 0.26, -0.38, 0.33, 0.26),
    box(0.18, 0.38, 0.26, 0.38, 0.33, 0.26),
    // Central overhead encoding bridge spanning across & linking pylons
    box(0.86, 0.14, 0.28, 0, 0.62, 0),
    box(0.10, 0.10, 0.56, -0.22, 0.66, 0),
    box(0.10, 0.10, 0.56, 0.22, 0.66, 0),
    // Bridge support columns
    box(0.14, 0.44, 0.18, -0.38, 0.36, 0),
    box(0.14, 0.44, 0.18, 0.38, 0.36, 0),
  ]);
}

function buildGenerator(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Industrial turbine base
    box(0.96, 0.18, 0.96, 0, 0.09, 0),
    // Front turbine generator hall
    box(0.76, 0.28, 0.50, 0, 0.32, 0.18),
    // Cylindrical horizontal turbine rotor housing
    cyl(0.16, 0.16, 0.46, 12, 0, 0.46, 0.18, Math.PI * 0.5, 0, 0),
    // Twin tall cylindrical cooling silos / stacks in rear
    cyl(0.15, 0.21, 0.78, 14, -0.23, 0.57, -0.20),
    cyl(0.15, 0.21, 0.78, 14, 0.23, 0.57, -0.20),
    // Flared exhaust rims
    cyl(0.18, 0.16, 0.05, 14, -0.23, 0.975, -0.20),
    cyl(0.18, 0.16, 0.05, 14, 0.23, 0.975, -0.20),
    // Exhaust collector pipes bridging turbine to stacks
    cyl(0.055, 0.055, 0.42, 8, -0.23, 0.48, 0.0, Math.PI * 0.42, 0, 0),
    cyl(0.055, 0.055, 0.42, 8, 0.23, 0.48, 0.0, Math.PI * 0.42, 0, 0),
    // Side intake louver boxes
    box(0.10, 0.22, 0.34, -0.43, 0.30, 0.18),
    box(0.10, 0.22, 0.34, 0.43, 0.30, 0.18),
  ]);
}

function buildExtractor(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Anchored drill platform base
    box(0.92, 0.12, 0.92, 0, 0.06, 0),
    // Central vertical drill shaft
    cyl(0.14, 0.08, 0.44, 10, 0, 0.26, -0.04),
    // Tall tapered derrick tower
    cyl(0.09, 0.24, 0.86, 4, 0, 0.55, -0.04, 0, Math.PI * 0.25, 0),
    // Crown derrick head
    box(0.24, 0.08, 0.24, 0, 0.96, -0.04),
    // 4 angled structural support legs
    box(0.09, 0.56, 0.09, -0.28, 0.34, -0.28, -0.34, 0, -0.34),
    box(0.09, 0.56, 0.09, 0.28, 0.34, -0.28, -0.34, 0, 0.34),
    box(0.09, 0.56, 0.09, -0.28, 0.34, 0.22, 0.34, 0, -0.34),
    box(0.09, 0.56, 0.09, 0.28, 0.34, 0.22, 0.34, 0, 0.34),
    // Front material discharge bay
    box(0.40, 0.24, 0.30, 0, 0.24, 0.34),
  ]);
}

function buildWaterExtractor(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Twin side flotation pontoons
    box(0.24, 0.16, 0.96, -0.37, 0.08, 0),
    box(0.24, 0.16, 0.96, 0.37, 0.08, 0),
    // Deck cross-bridges connecting pontoons
    box(0.86, 0.10, 0.24, 0, 0.14, -0.28),
    box(0.86, 0.10, 0.24, 0, 0.14, 0.28),
    // Submerged intake turbine ring
    cyl(0.32, 0.36, 0.24, 16, 0, 0.18, -0.04),
    // Iconic pump dome housing
    sphere(0.34, 16, 12, 0, 0.34, -0.04, 1, 0.85, 1),
    // Vertical pressure tower & discharge riser
    cyl(0.11, 0.15, 0.46, 12, 0, 0.75, 0.12),
    cyl(0.14, 0.14, 0.06, 12, 0, 0.97, 0.12),
    // Front pipeline output collar
    cyl(0.09, 0.09, 0.28, 10, 0, 0.44, 0.34, Math.PI * 0.5, 0, 0),
  ]);
}

function buildSplitter(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Bottom chamfer step
    box(0.80, 0.10, 0.80, 0, 0.05, 0),
    // Main chamfered cube body
    box(0.92, 0.60, 0.92, 0, 0.40, 0),
    // Top chamfer step
    box(0.80, 0.10, 0.80, 0, 0.75, 0),
    // 4 directional belt/pipe port collars
    box(0.46, 0.34, 0.08, 0, 0.38, 0.46),
    box(0.46, 0.34, 0.08, 0, 0.38, -0.46),
    box(0.08, 0.34, 0.46, 0.46, 0.38, 0),
    box(0.08, 0.34, 0.46, -0.46, 0.38, 0),
    // Raised directional arrow / chevron plate on top pointing +Z
    box(0.18, 0.18, 0.36, 0, 0.89, -0.10),
    box(0.12, 0.18, 0.34, -0.12, 0.89, 0.14, 0, 0.68, 0),
    box(0.12, 0.18, 0.34, 0.12, 0.89, 0.14, 0, -0.68, 0),
  ]);
}

function buildStorage(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Heavy base skids
    box(0.96, 0.10, 0.96, 0, 0.05, 0),
    // Main container shell
    box(0.86, 0.80, 0.86, 0, 0.50, 0),
    // 5 exterior structural ribs along Z
    box(0.98, 0.86, 0.07, 0, 0.53, -0.34),
    box(0.98, 0.86, 0.07, 0, 0.53, -0.17),
    box(0.98, 0.86, 0.07, 0, 0.53, 0.0),
    box(0.98, 0.86, 0.07, 0, 0.53, 0.17),
    box(0.98, 0.86, 0.07, 0, 0.53, 0.34),
    // Corner crane lifting lugs on roof
    box(0.12, 0.06, 0.12, -0.38, 0.97, -0.38),
    box(0.12, 0.06, 0.12, 0.38, 0.97, -0.38),
    box(0.12, 0.06, 0.12, -0.38, 0.97, 0.38),
    box(0.12, 0.06, 0.12, 0.38, 0.97, 0.38),
    // Dual conveyor end port collars
    box(0.48, 0.38, 0.12, 0, 0.30, 0.44),
    box(0.48, 0.38, 0.12, 0, 0.30, -0.44),
  ]);
}

function buildFluidBuffer(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Circular/octagonal pedestal base
    cyl(0.46, 0.48, 0.12, 12, 0, 0.06, 0),
    // Vertical cylindrical pressure tank
    cyl(0.34, 0.34, 0.52, 18, 0, 0.52, 0),
    // Top & bottom hemispherical domes
    sphere(0.34, 16, 10, 0, 0.78, 0, 1, 0.42, 1),
    sphere(0.34, 16, 10, 0, 0.26, 0, 1, 0.42, 1),
    // Top pressure relief valve cap
    cyl(0.09, 0.12, 0.09, 10, 0, 0.955, 0),
    // Structural exterior support rings
    torus(0.42, 0.032, 8, 20, 0, 0.34, 0, Math.PI * 0.5, 0, 0),
    torus(0.42, 0.032, 8, 20, 0, 0.68, 0, Math.PI * 0.5, 0, 0),
    // 4 exterior structural frame stanchions
    box(0.075, 0.80, 0.075, -0.31, 0.48, -0.31),
    box(0.075, 0.80, 0.075, 0.31, 0.48, -0.31),
    box(0.075, 0.80, 0.075, -0.31, 0.48, 0.31),
    box(0.075, 0.80, 0.075, 0.31, 0.48, 0.31),
    // Dual pipeline port collars
    cyl(0.09, 0.09, 0.16, 10, 0, 0.20, 0.42, Math.PI * 0.5, 0, 0),
    cyl(0.09, 0.09, 0.16, 10, 0, 0.20, -0.42, Math.PI * 0.5, 0, 0),
  ]);
}

function buildTrainStation(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Raised station platform deck
    box(0.98, 0.22, 1.0, 0, 0.11, 0),
    // Embedded rail track ridges running along X
    box(0.98, 0.05, 0.07, 0, 0.245, 0.14),
    box(0.98, 0.05, 0.07, 0, 0.245, 0.34),
    // Rear terminal control building wing
    box(0.94, 0.46, 0.30, 0, 0.45, -0.34),
    // 3 tall portal gantry arch pillars along back
    box(0.14, 0.74, 0.16, -0.38, 0.59, -0.38),
    box(0.14, 0.74, 0.16, 0.0, 0.59, -0.38),
    box(0.14, 0.74, 0.16, 0.38, 0.59, -0.38),
    // Tall overhanging station gantry canopy roof
    box(0.98, 0.11, 0.80, 0, 0.945, -0.06),
    // Angled cantilever truss brackets
    box(0.10, 0.26, 0.10, -0.38, 0.80, -0.18, 0.72, 0, 0),
    box(0.10, 0.26, 0.10, 0.0, 0.80, -0.18, 0.72, 0, 0),
    box(0.10, 0.26, 0.10, 0.38, 0.80, -0.18, 0.72, 0, 0),
    // Front signage fascia beam
    box(0.96, 0.12, 0.08, 0, 0.86, 0.32),
  ]);
}

function buildFreightPlatform(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Raised cargo bay platform deck
    box(0.98, 0.20, 1.0, 0, 0.10, 0),
    // Rear cargo buffer warehouse bay
    box(0.84, 0.42, 0.38, 0, 0.41, -0.28),
    // 4 tall overhead loading crane gantry legs
    box(0.11, 0.76, 0.11, -0.42, 0.58, -0.38),
    box(0.11, 0.76, 0.11, 0.42, 0.58, -0.38),
    box(0.11, 0.76, 0.11, -0.42, 0.58, 0.38),
    box(0.11, 0.76, 0.11, 0.42, 0.58, 0.38),
    // Longitudinal crane gantry rails
    box(0.10, 0.10, 0.86, -0.42, 0.95, 0),
    box(0.10, 0.10, 0.86, 0.42, 0.95, 0),
    // Cross-bridge crane trolley beam
    box(0.94, 0.12, 0.18, 0, 0.92, 0.10),
    // Hanging cargo hoist spreader
    box(0.38, 0.10, 0.26, 0, 0.72, 0.10),
    box(0.05, 0.16, 0.05, -0.14, 0.82, 0.10),
    box(0.05, 0.16, 0.05, 0.14, 0.82, 0.10),
  ]);
}

function buildSink(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Compact shredder base housing
    box(0.94, 0.34, 0.94, 0, 0.17, 0),
    // Front conveyor intake bay
    box(0.44, 0.24, 0.18, 0, 0.18, 0.41),
    // Flared shredder hopper funnel
    cyl(0.42, 0.24, 0.34, 4, 0, 0.51, 0.04, 0, Math.PI * 0.25, 0),
    // Hopper rim collar
    box(0.64, 0.08, 0.64, 0, 0.69, 0.04),
    // Rear shredder gearbox tower
    box(0.76, 0.36, 0.30, 0, 0.52, -0.30),
    // Twin rear exhaust vents
    box(0.18, 0.38, 0.18, -0.22, 0.81, -0.30),
    box(0.18, 0.38, 0.18, 0.22, 0.81, -0.30),
    // Vent louvre caps
    box(0.22, 0.06, 0.22, -0.22, 0.97, -0.30),
    box(0.22, 0.06, 0.22, 0.22, 0.97, -0.30),
  ]);
}

function buildPipeJunction(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Central spherical manifold hub
    sphere(0.32, 12, 10, 0, 0.5, 0),
    // X-axis cross pipe bore
    cyl(0.19, 0.19, 0.94, 12, 0, 0.5, 0, 0, 0, Math.PI * 0.5),
    // Z-axis cross pipe bore
    cyl(0.19, 0.19, 0.94, 12, 0, 0.5, 0, Math.PI * 0.5, 0, 0),
    // Subtle vertical hub collar pedestal & top cap
    cyl(0.22, 0.24, 0.92, 10, 0, 0.5, 0),
    // 4 horizontal flanged collar rings on +X, -X, +Z, -Z
    cyl(0.27, 0.27, 0.08, 12, 0.45, 0.5, 0, 0, 0, Math.PI * 0.5),
    cyl(0.27, 0.27, 0.08, 12, -0.45, 0.5, 0, 0, 0, Math.PI * 0.5),
    cyl(0.27, 0.27, 0.08, 12, 0, 0.5, 0.45, Math.PI * 0.5, 0, 0),
    cyl(0.27, 0.27, 0.08, 12, 0, 0.5, -0.45, Math.PI * 0.5, 0, 0),
    // Top & bottom hub flange rings
    cyl(0.28, 0.28, 0.07, 12, 0, 0.96, 0),
    cyl(0.28, 0.28, 0.07, 12, 0, 0.04, 0),
  ]);
}

function buildPipePumpValve(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Lower mounting saddle foot
    box(0.54, 0.14, 0.56, 0, 0.07, 0),
    // Main inline cylindrical pump / valve barrel along Z
    cyl(0.25, 0.25, 0.94, 14, 0, 0.44, 0, Math.PI * 0.5, 0, 0),
    // Bulged central impeller / valve actuator chamber
    cyl(0.34, 0.34, 0.40, 14, 0, 0.44, 0, Math.PI * 0.5, 0, 0),
    // Front and rear pipe flange collars
    cyl(0.31, 0.31, 0.08, 14, 0, 0.44, 0.45, Math.PI * 0.5, 0, 0),
    cyl(0.31, 0.31, 0.08, 14, 0, 0.44, -0.45, Math.PI * 0.5, 0, 0),
    // Top valve stem and pressure gauge / handwheel ring
    cyl(0.08, 0.10, 0.26, 10, 0, 0.78, 0),
    torus(0.22, 0.045, 8, 18, 0, 0.94, 0, Math.PI * 0.5, 0, 0),
    // Side pressure manifold ribs
    box(0.76, 0.12, 0.18, 0, 0.44, 0),
  ]);
}

function buildPassthroughHole(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Sleek outer octagonal bulkhead collar plate
    cyl(0.49, 0.49, 0.22, 8, 0, 0.5, 0, 0, Math.PI / 8, 0),
    // Upper and lower gasket bevel rings
    torus(0.41, 0.055, 8, 18, 0, 0.65, 0, Math.PI * 0.5, 0, 0),
    torus(0.41, 0.055, 8, 18, 0, 0.35, 0, Math.PI * 0.5, 0, 0),
    // Recessed inner pass-through sleeve
    cyl(0.30, 0.30, 0.92, 14, 0, 0.5, 0),
    // End retention lip collars
    cyl(0.36, 0.34, 0.08, 14, 0, 0.96, 0),
    cyl(0.34, 0.36, 0.08, 14, 0, 0.04, 0),
    // 4 perimeter bolt lugs
    box(0.14, 0.30, 0.14, 0.38, 0.5, 0),
    box(0.14, 0.30, 0.14, -0.38, 0.5, 0),
    box(0.14, 0.30, 0.14, 0, 0.5, 0.38),
    box(0.14, 0.30, 0.14, 0, 0.5, -0.38),
  ]);
}

function buildDefaultBlock(): THREE.BufferGeometry {
  return mergeAndNormalize([
    // Bottom chamfer step
    box(0.86, 0.10, 0.86, 0, 0.05, 0),
    // Main industrial block core
    box(0.98, 0.78, 0.98, 0, 0.49, 0),
    // Top chamfer step
    box(0.86, 0.10, 0.86, 0, 0.93, 0),
    // Subtle top equipment hatch
    box(0.42, 0.05, 0.42, 0, 0.975, 0),
  ]);
}

/**
 * Builds a fresh unit-normalized Three.js BufferGeometry (X/Z in [-0.5..0.5],
 * Y in [0..1]) for the given building archetype. Caller owns disposal.
 */
export function buildArchetypeGeometry(archetype: ArchetypeKey): THREE.BufferGeometry {
  switch (archetype) {
    case 'smelter':
      return buildSmelter();
    case 'foundry':
      return buildFoundry();
    case 'constructor':
      return buildConstructor();
    case 'assembler':
      return buildAssembler();
    case 'manufacturer':
      return buildManufacturer();
    case 'refinery':
      return buildRefinery();
    case 'blender':
      return buildBlender();
    case 'packager':
      return buildPackager();
    case 'particle_accelerator':
      return buildParticleAccelerator();
    case 'converter':
      return buildConverter();
    case 'quantum_encoder':
      return buildQuantumEncoder();
    case 'generator':
      return buildGenerator();
    case 'extractor':
      return buildExtractor();
    case 'water_extractor':
      return buildWaterExtractor();
    case 'splitter':
      return buildSplitter();
    case 'storage':
      return buildStorage();
    case 'fluid_buffer':
      return buildFluidBuffer();
    case 'train_station':
      return buildTrainStation();
    case 'freight_platform':
      return buildFreightPlatform();
    case 'sink':
      return buildSink();
    case 'pipe_junction':
      return buildPipeJunction();
    case 'pipe_pump_valve':
      return buildPipePumpValve();
    case 'passthrough_hole':
      return buildPassthroughHole();
    case 'default':
    default:
      return buildDefaultBlock();
  }
}
