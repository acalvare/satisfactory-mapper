import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  applyNodeChanges,
  getBezierPath,
  type Edge,
  type EdgeProps,
  type EdgeTypes,
  type Node,
  type NodeChange,
  type NodeProps,
  type NodeTypes,
  type OnNodeDrag,
  type OnNodesChange,
  type ReactFlowInstance,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
  ArrowRightCircle,
  Box,
  Cpu,
  Download,
  Droplets,
  Pickaxe,
  RefreshCw,
  RotateCcw,
  Share2,
  TrainFront,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import {
  api,
  type FactoryDetail,
  type FactoryFlow2D,
} from '../../api/client';
import type { components } from '../../types/api';
import {
  HealthBadge,
  InferredBadge,
  formatMw,
  formatNumber,
  formatRate,
  getHealthStyle,
} from '../../components/telemetry';

type Flow2DNodeSchema = components['schemas']['Flow2DNode'];
type Flow2DEdgeSchema = components['schemas']['Flow2DEdge'];

interface FactoryExtractorDetailLocal {
  actor_id: string;
  building_class: string;
  building_name: string;
  resource_class?: string | null;
  resource_name: string;
  purity: string;
  clock_pct: number;
  live_efficiency: number;
  health_status: string;
  power_mw: number;
  rate_per_min: number;
  rate_inferred: boolean;
  shared_factory_count: number;
  distance_m: number;
  pos_m: { x: number; y: number; z: number };
}

type FactoryDetailWithExtractors = FactoryDetail & {
  extractors?: FactoryExtractorDetailLocal[];
};

type Flow2DNodeExtended = Flow2DNodeSchema & {
  rate_inferred?: boolean;
  inferred?: boolean;
  purity?: string;
  shared_factory_count?: number;
};

interface FlowNodeData extends Record<string, unknown> {
  node: Flow2DNodeExtended;
  clockSumPct: number | null;
  somersloopSum: number;
  isExtractor: boolean;
  isFluidExtractor: boolean;
  rateUnit: 'items/min' | 'm3/min';
  rateInferred: boolean;
  sharedFactoryCount: number;
  dimmed: boolean;
  selected: boolean;
}

interface FlowEdgeData extends Record<string, unknown> {
  edge: Flow2DEdgeSchema;
  dimmed: boolean;
}

type FlowCanvasNode = Node<FlowNodeData, 'flowStage'>;
type FlowCanvasEdge = Edge<FlowEdgeData, 'flowRate'>;

const EXTRACTOR_META = {
  label: 'Raw Extraction',
  border: 'border-teal-500/50',
  headerBg: 'bg-teal-500/15',
  accent: 'text-teal-300',
};

function isExtractorFlowNode(node: Flow2DNodeSchema): boolean {
  if ((node.kind as string) === 'extractor') return true;
  if (node.id.startsWith('ext-')) return true;
  const text = `${node.label} ${node.building_name ?? ''}`;
  return /local extraction|oil extractor|water extractor|resource well|fracking|miner|oil pump|water pump/i.test(
    text,
  );
}

function isFluidExtractorNode(node: Flow2DNodeSchema, outgoingUnit?: 'items/min' | 'm3/min'): boolean {
  if (outgoingUnit === 'm3/min') return true;
  const text = `${node.id} ${node.label} ${node.building_name ?? ''}`;
  return /water|crude oil|liquid ?oil|nitrogen|fluid|pump|oil extractor|resource well/i.test(text);
}

function matchExtractorsForNode(
  node: Flow2DNodeSchema,
  extractors: FactoryExtractorDetailLocal[],
): FactoryExtractorDetailLocal[] {
  if (extractors.length === 0) return [];
  const labelLow = node.label.toLowerCase();
  const idLow = node.id.toLowerCase();
  const bldgLow = (node.building_name ?? '').toLowerCase();

  const byResource = extractors.filter((ext) => {
    const resName = ext.resource_name.toLowerCase();
    const resClass = (ext.resource_class ?? '').toLowerCase();
    const resSlug = resClass.replace(/^desc_/, '').replace(/_c$/, '');
    return (
      (resName.length > 0 && labelLow.includes(resName)) ||
      (resSlug.length > 0 && idLow.includes(resSlug))
    );
  });
  if (byResource.length > 0) return byResource;

  if (bldgLow) {
    const byBldg = extractors.filter((ext) => ext.building_name.toLowerCase() === bldgLow);
    if (byBldg.length > 0) return byBldg;
  }
  return [];
}

const KIND_META: Record<
  Flow2DNodeSchema['kind'],
  { label: string; border: string; headerBg: string; accent: string }
> = {
  input: {
    label: 'External Input',
    border: 'border-sky-500/45',
    headerBg: 'bg-sky-500/12',
    accent: 'text-sky-300',
  },
  recipe_stage: {
    label: 'Recipe Stage',
    border: 'border-amber-500/40',
    headerBg: 'bg-amber-500/10',
    accent: 'text-amber-300',
  },
  output: {
    label: 'Factory Output',
    border: 'border-emerald-500/45',
    headerBg: 'bg-emerald-500/12',
    accent: 'text-emerald-300',
  },
  station: {
    label: 'Train Station',
    border: 'border-orange-500/45',
    headerBg: 'bg-orange-500/12',
    accent: 'text-orange-300',
  },
  storage: {
    label: 'Storage / Buffer',
    border: 'border-yellow-500/45',
    headerBg: 'bg-yellow-500/10',
    accent: 'text-yellow-300',
  },
  sink: {
    label: 'AWESOME Sink',
    border: 'border-pink-500/45',
    headerBg: 'bg-pink-500/12',
    accent: 'text-pink-300',
  },
};

function KindIcon({ kind, className }: { kind: Flow2DNodeSchema['kind']; className?: string }) {
  switch (kind) {
    case 'input':
      return <Download className={className} />;
    case 'output':
      return <Upload className={className} />;
    case 'station':
      return <TrainFront className={className} />;
    case 'sink':
      return <Trash2 className={className} />;
    case 'storage':
      return <Box className={className} />;
    default:
      return <Cpu className={className} />;
  }
}

function FlowStageNode({ data }: NodeProps<FlowCanvasNode>) {
  const {
    node,
    clockSumPct,
    somersloopSum,
    isExtractor,
    isFluidExtractor,
    rateUnit,
    rateInferred,
    sharedFactoryCount,
    dimmed,
    selected,
  } = data;
  const meta = isExtractor ? EXTRACTOR_META : (KIND_META[node.kind] ?? KIND_META.recipe_stage);
  const health = getHealthStyle(node.health_status);
  const effPct = Math.max(0, Math.min(100, node.avg_efficiency));

  return (
    <div
      className={`w-[258px] cursor-grab rounded-md border bg-[#0d1420] shadow-xl transition-opacity active:cursor-grabbing ${
        selected ? 'border-sky-400 ring-2 ring-sky-400/35' : meta.border
      } ${dimmed ? 'opacity-25' : 'opacity-100'}`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-2.5 !w-2.5 !border-[#0d1420] !bg-sky-400"
      />
      <Handle
        type="source"
        position={Position.Right}
        className="!h-2.5 !w-2.5 !border-[#0d1420] !bg-emerald-400"
      />

      <div
        className={`flex items-center justify-between gap-2 border-b border-[#1e2a3d] px-3 py-1.5 ${meta.headerBg}`}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          {isExtractor ? (
            isFluidExtractor ? (
              <Droplets className={`h-3.5 w-3.5 shrink-0 ${meta.accent}`} />
            ) : (
              <Pickaxe className={`h-3.5 w-3.5 shrink-0 ${meta.accent}`} />
            )
          ) : (
            <KindIcon kind={node.kind} className={`h-3.5 w-3.5 shrink-0 ${meta.accent}`} />
          )}
          <span className={`truncate font-mono text-[10px] uppercase tracking-wider ${meta.accent}`}>
            {meta.label}
          </span>
          {isExtractor && (
            <span className="shrink-0 rounded border border-teal-400/40 bg-teal-500/20 px-1 py-0 font-mono text-[9px] font-semibold uppercase text-teal-200">
              {isFluidExtractor ? 'Pump' : 'Drill'}
            </span>
          )}
        </div>
        <HealthBadge status={node.health_status} compact />
      </div>

      <div className="space-y-2 p-3">
        <div>
          <div className="truncate text-xs font-semibold text-slate-100" title={node.label}>
            {node.label}
          </div>
          {node.building_name && (
            <div className="mt-0.5 flex items-center justify-between font-mono text-[10px] text-slate-400">
              <span className="truncate">{node.building_name}</span>
              <span className="cad-num shrink-0 text-slate-200">
                {node.machine_count}x
              </span>
            </div>
          )}
        </div>

        <div className="grid grid-cols-3 gap-1.5 rounded border border-[#1a2538] bg-[#080d16] px-2 py-1.5 font-mono text-[10px]">
          <div>
            <div className="text-[9px] uppercase text-slate-500">Clock Sum</div>
            <div className="cad-num text-slate-200">
              {clockSumPct !== null
                ? `${formatNumber(clockSumPct, 0)}%`
                : `${node.machine_count * 100}%`}
            </div>
          </div>
          <div>
            <div className="text-[9px] uppercase text-slate-500">Eff 5m</div>
            <div className="cad-num" style={{ color: health.hex }}>
              {formatNumber(node.avg_efficiency, 1)}%
            </div>
          </div>
          <div>
            <div className="text-[9px] uppercase text-slate-500">Power</div>
            <div className="cad-num text-sky-300">{formatMw(node.power_mw)}</div>
          </div>
        </div>

        <div className="space-y-1">
          <div className="flex items-center justify-between gap-1 font-mono text-[10px]">
            <span className="text-slate-500">
              {isExtractor ? 'Extract Rate' : 'Live / Theoretical'}
            </span>
            <span className="cad-num text-slate-200">
              <span className={isExtractor ? 'text-teal-300' : 'text-emerald-300'}>
                {formatRate(node.live_rate_per_min, rateUnit)}
              </span>
              <span className="text-slate-500">
                {' '}
                / {formatNumber(node.theoretical_rate_per_min, 1)}
              </span>
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full transition-all"
              style={{
                width: `${effPct}%`,
                backgroundColor: health.hex,
              }}
            />
          </div>
        </div>

        {(rateInferred || sharedFactoryCount > 1 || somersloopSum > 0) && (
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            {rateInferred && (
              <InferredBadge
                label="rate inferred"
                title="Extraction rate inferred because resource node purity is unmapped."
              />
            )}
            {sharedFactoryCount > 1 && (
              <span className="inline-flex items-center gap-1 rounded border border-purple-500/40 bg-purple-500/15 px-1.5 py-0.5 font-mono text-[9px] text-purple-200">
                <Share2 className="h-2.5 w-2.5" />
                Shared ({sharedFactoryCount})
              </span>
            )}
            {somersloopSum > 0 && (
              <span className="font-mono text-[10px] text-purple-300">
                Sloops: {somersloopSum}
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function FlowRateEdge(props: EdgeProps<FlowCanvasEdge>) {
  const {
    id,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    markerEnd,
    data,
  } = props;

  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  const edge = data?.edge;
  const dimmed = data?.dimmed ?? false;
  const strokeColor = edge?.color || '#64748b';
  const strokeWidth = edge
    ? Math.max(2, Math.min(6, 1.8 + Math.log10(Math.max(1, edge.theoretical_rate_per_min)) * 1.4))
    : 2;

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        style={{
          stroke: strokeColor,
          strokeWidth,
          opacity: dimmed ? 0.14 : 0.88,
        }}
      />
      {edge && !dimmed && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
              pointerEvents: 'all',
            }}
            className="rounded border border-[#24344d] bg-[#090f19]/95 px-2 py-1 shadow-lg backdrop-blur"
          >
            <div className="flex items-center gap-1.5 font-mono text-[10px]">
              <span
                className="h-2 w-2 shrink-0 rounded-full"
                style={{ backgroundColor: strokeColor }}
              />
              <span className="max-w-[130px] truncate text-slate-200">{edge.item_name}</span>
              {edge.inferred && <InferredBadge />}
            </div>
            <div className="cad-num mt-0.5 font-mono text-[10px] text-slate-400">
              <span className="text-emerald-300">
                {formatRate(edge.live_rate_per_min, edge.unit)}
              </span>
              <span> / {formatRate(edge.theoretical_rate_per_min, edge.unit)}</span>
            </div>
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const nodeTypes: NodeTypes = {
  flowStage: FlowStageNode,
};

const edgeTypes: EdgeTypes = {
  flowRate: FlowRateEdge,
};

/**
 * Deterministic left-to-right layered layout for 2D logical flow DAGs:
 * Inputs / incoming stations -> topologically ranked recipe stages -> outputs / sinks.
 */
function layoutFlowNodes(
  rawNodes: Flow2DNodeSchema[],
  rawEdges: Flow2DEdgeSchema[],
): Map<string, { x: number; y: number }> {
  const incoming = new Map<string, string[]>();
  const outgoing = new Map<string, string[]>();
  for (const n of rawNodes) {
    incoming.set(n.id, []);
    outgoing.set(n.id, []);
  }
  for (const e of rawEdges) {
    if (incoming.has(e.target) && outgoing.has(e.source)) {
      incoming.get(e.target)!.push(e.source);
      outgoing.get(e.source)!.push(e.target);
    }
  }

  const rank = new Map<string, number>();
  for (const n of rawNodes) {
    const inDeg = incoming.get(n.id)?.length ?? 0;
    const outDeg = outgoing.get(n.id)?.length ?? 0;
    if (
      n.kind === 'input' ||
      isExtractorFlowNode(n) ||
      (n.kind === 'station' && inDeg === 0 && outDeg > 0)
    ) {
      rank.set(n.id, 0);
    }
  }

  // Relax longest-path ranks while guarding against cycles
  const maxPasses = Math.max(1, rawNodes.length);
  for (let pass = 0; pass < maxPasses; pass += 1) {
    let changed = false;
    for (const e of rawEdges) {
      const sr = rank.get(e.source);
      if (sr === undefined) continue;
      const nextRank = Math.min(sr + 1, rawNodes.length);
      const tr = rank.get(e.target);
      if (tr === undefined || nextRank > tr) {
        rank.set(e.target, nextRank);
        changed = true;
      }
    }
    if (!changed) break;
  }

  let maxAssigned = 0;
  for (const r of rank.values()) {
    if (r > maxAssigned) maxAssigned = r;
  }

  // Assign any remaining unranked nodes and snap terminal outputs/sinks to the rightmost column
  const sinkCol = Math.max(2, maxAssigned);
  for (const n of rawNodes) {
    if (!rank.has(n.id)) {
      if (n.kind === 'output' || n.kind === 'sink') {
        rank.set(n.id, sinkCol);
      } else if (n.kind === 'input' || isExtractorFlowNode(n)) {
        rank.set(n.id, 0);
      } else {
        rank.set(n.id, 1);
      }
    } else if (
      (n.kind === 'output' || n.kind === 'sink') &&
      (outgoing.get(n.id)?.length ?? 0) === 0
    ) {
      rank.set(n.id, Math.max(rank.get(n.id)!, sinkCol));
    }
  }

  // Group nodes by column
  const columns = new Map<number, Flow2DNodeSchema[]>();
  for (const n of rawNodes) {
    const col = rank.get(n.id) ?? 0;
    if (!columns.has(col)) columns.set(col, []);
    columns.get(col)!.push(n);
  }

  const colKeys = Array.from(columns.keys()).sort((a, b) => a - b);
  const positions = new Map<string, { x: number; y: number }>();
  const colSpacingX = 360;
  const rowSpacingY = 210;

  for (let cIdx = 0; cIdx < colKeys.length; cIdx += 1) {
    const col = colKeys[cIdx];
    const items = columns.get(col)!;

    // Column 0: group extractors cleanly above other external inputs; later columns use barycenter sort
    if (cIdx === 0) {
      items.sort((a, b) => {
        const ae = isExtractorFlowNode(a) ? 0 : 1;
        const be = isExtractorFlowNode(b) ? 0 : 1;
        if (ae !== be) return ae - be;
        return a.label.localeCompare(b.label);
      });
    } else {
      items.sort((a, b) => {
        const avgY = (id: string) => {
          const preds = incoming.get(id) ?? [];
          const ys = preds
            .map((pid) => positions.get(pid)?.y)
            .filter((v): v is number => v !== undefined);
          if (ys.length === 0) return 0;
          return ys.reduce((acc, v) => acc + v, 0) / ys.length;
        };
        return avgY(a.id) - avgY(b.id);
      });
    }

    const totalHeight = (items.length - 1) * rowSpacingY;
    const startY = -totalHeight * 0.5;
    for (let rIdx = 0; rIdx < items.length; rIdx += 1) {
      positions.set(items[rIdx].id, {
        x: cIdx * colSpacingX,
        y: startY + rIdx * rowSpacingY,
      });
    }
  }

  return positions;
}

export interface FactoryFlow2DProps {
  factoryId: string;
  factoryDetail?: FactoryDetail | null;
}

export function FactoryFlow2D({ factoryId, factoryDetail = null }: FactoryFlow2DProps) {
  const [flow, setFlow] = useState<FactoryFlow2D | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedItemClass, setSelectedItemClass] = useState<string | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  const manualPositionsRef = useRef<Map<string, { x: number; y: number }>>(new Map());
  const prevLayoutKeyRef = useRef<string>('');
  const [hasManualPositions, setHasManualPositions] = useState(false);
  const [nodesState, setNodesState] = useState<{ key: string; nodes: FlowCanvasNode[] }>({
    key: '',
    nodes: [],
  });
  const [rfInstance, setRfInstance] = useState<ReactFlowInstance<
    FlowCanvasNode,
    FlowCanvasEdge
  > | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    setSelectedNodeId(null);
    setSelectedItemClass(null);
    manualPositionsRef.current.clear();
    setHasManualPositions(false);

    api
      .getFactoryFlow2D(factoryId, ctrl.signal)
      .then((res) => setFlow(res))
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setError(err instanceof Error ? err.message : 'Unable to load 2D logical flow.');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });

    return () => ctrl.abort();
  }, [factoryId, reloadNonce]);

  const factoryExtractors = useMemo<FactoryExtractorDetailLocal[]>(() => {
    const ext = (factoryDetail as FactoryDetailWithExtractors | null)?.extractors;
    return Array.isArray(ext) ? ext : [];
  }, [factoryDetail]);

  // Compute clock sums & somersloop sums per recipe label from FactoryDetail machines
  const recipeStatsMap = useMemo(() => {
    const map = new Map<string, { clockSum: number; somersloops: number }>();
    for (const m of factoryDetail?.machines ?? []) {
      const key = (m.recipe_name ?? m.building_name).toLowerCase();
      const prev = map.get(key) ?? { clockSum: 0, somersloops: 0 };
      prev.clockSum += m.clock_pct || 100;
      prev.somersloops += m.somersloop_count || 0;
      map.set(key, prev);
    }
    return map;
  }, [factoryDetail]);

  const uniqueItems = useMemo(() => {
    const byClass = new Map<string, { itemClass: string; name: string; color: string }>();
    for (const e of flow?.edges ?? []) {
      if (!byClass.has(e.item_class)) {
        byClass.set(e.item_class, {
          itemClass: e.item_class,
          name: e.item_name,
          color: e.color || '#94a3b8',
        });
      }
    }
    return Array.from(byClass.values()).sort((a, b) => a.name.localeCompare(b.name));
  }, [flow]);

  const basePositions = useMemo(
    () => layoutFlowNodes(flow?.nodes ?? [], flow?.edges ?? []),
    [flow],
  );

  const { computedNodes, edges, nodeMetaById } = useMemo(() => {
    const rawNodes = (flow?.nodes ?? []) as Flow2DNodeExtended[];
    const rawEdges = flow?.edges ?? [];

    const outgoingUnitByNode = new Map<string, 'items/min' | 'm3/min'>();
    const incomingUnitByNode = new Map<string, 'items/min' | 'm3/min'>();
    for (const e of rawEdges) {
      if (!outgoingUnitByNode.has(e.source)) {
        outgoingUnitByNode.set(e.source, e.unit);
      }
      if (!incomingUnitByNode.has(e.target)) {
        incomingUnitByNode.set(e.target, e.unit);
      }
    }

    const activeNodeIds = new Set<string>();
    if (selectedItemClass) {
      for (const e of rawEdges) {
        if (e.item_class === selectedItemClass) {
          activeNodeIds.add(e.source);
          activeNodeIds.add(e.target);
        }
      }
    }

    const metaMap = new Map<
      string,
      {
        isExtractor: boolean;
        isFluidExtractor: boolean;
        rateUnit: 'items/min' | 'm3/min';
        rateInferred: boolean;
        sharedFactoryCount: number;
      }
    >();

    const flowNodes: FlowCanvasNode[] = rawNodes.map((n) => {
      const pos = basePositions.get(n.id) ?? { x: 0, y: 0 };
      const stats = recipeStatsMap.get(n.label.toLowerCase());
      const isExtractor = isExtractorFlowNode(n);
      const outUnit = outgoingUnitByNode.get(n.id);
      const inUnit = incomingUnitByNode.get(n.id);
      const isFluidExtractor = isExtractor && isFluidExtractorNode(n, outUnit);
      const rateUnit: 'items/min' | 'm3/min' =
        outUnit ?? inUnit ?? (isFluidExtractor ? 'm3/min' : 'items/min');
      const matchedExtractors = isExtractor ? matchExtractorsForNode(n, factoryExtractors) : [];

      const extClockSum =
        matchedExtractors.length > 0
          ? matchedExtractors.reduce((acc, ex) => acc + (ex.clock_pct || 100), 0)
          : null;
      const rateInferred = Boolean(
        n.rate_inferred ||
          n.inferred ||
          matchedExtractors.some((ex) => ex.rate_inferred),
      );
      const sharedFactoryCount = Math.max(
        n.shared_factory_count ?? 1,
        ...matchedExtractors.map((ex) => ex.shared_factory_count || 1),
      );

      metaMap.set(n.id, {
        isExtractor,
        isFluidExtractor,
        rateUnit,
        rateInferred,
        sharedFactoryCount,
      });

      return {
        id: n.id,
        type: 'flowStage',
        position: pos,
        data: {
          node: n,
          clockSumPct: extClockSum ?? (stats ? stats.clockSum : null),
          somersloopSum: stats ? stats.somersloops : 0,
          isExtractor,
          isFluidExtractor,
          rateUnit,
          rateInferred,
          sharedFactoryCount,
          dimmed: selectedItemClass !== null && !activeNodeIds.has(n.id),
          selected: selectedNodeId === n.id,
        },
      };
    });

    const flowEdges: FlowCanvasEdge[] = rawEdges.map((e) => {
      const dimmed = selectedItemClass !== null && e.item_class !== selectedItemClass;
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        type: 'flowRate',
        animated: !dimmed && e.live_rate_per_min > 0,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: dimmed ? '#334155' : e.color || '#94a3b8',
          width: 16,
          height: 16,
        },
        data: {
          edge: e,
          dimmed,
        },
      };
    });

    return { computedNodes: flowNodes, edges: flowEdges, nodeMetaById: metaMap };
  }, [flow, basePositions, recipeStatsMap, factoryExtractors, selectedItemClass, selectedNodeId]);

  const layoutKey = `${factoryId}-${flow?.snapshot_id ?? 0}-${reloadNonce}`;

  useEffect(() => {
    const layoutChanged = prevLayoutKeyRef.current !== layoutKey;
    if (layoutChanged) {
      prevLayoutKeyRef.current = layoutKey;
      manualPositionsRef.current.clear();
      setHasManualPositions(false);
    }

    setNodesState((prev) => {
      const prevById = layoutChanged
        ? new Map<string, FlowCanvasNode>()
        : new Map(prev.nodes.map((pn) => [pn.id, pn]));
      const mergedNodes = computedNodes.map((cn) => {
        const existing = prevById.get(cn.id);
        const manualPos = manualPositionsRef.current.get(cn.id);
        return {
          ...(existing ?? {}),
          ...cn,
          position: manualPos ?? cn.position,
        };
      });
      return { key: layoutKey, nodes: mergedNodes };
    });
  }, [computedNodes, layoutKey]);

  const handleNodesChange: OnNodesChange<FlowCanvasNode> = useCallback(
    (changes: NodeChange<FlowCanvasNode>[]) => {
      let moved = false;
      for (const ch of changes) {
        if (ch.type === 'position' && ch.position) {
          manualPositionsRef.current.set(ch.id, { x: ch.position.x, y: ch.position.y });
          moved = true;
        }
      }
      if (moved) {
        setHasManualPositions(true);
      }
      setNodesState((prev) => ({
        ...prev,
        nodes: applyNodeChanges(changes, prev.nodes),
      }));
    },
    [],
  );

  const handleNodeDragStop: OnNodeDrag<FlowCanvasNode> = useCallback((_, node) => {
    manualPositionsRef.current.set(node.id, { x: node.position.x, y: node.position.y });
    setHasManualPositions(true);
  }, []);

  const handleResetLayout = useCallback(() => {
    manualPositionsRef.current.clear();
    setHasManualPositions(false);
    setNodesState((prev) => ({
      ...prev,
      nodes: prev.nodes.map((n) => ({
        ...n,
        position: basePositions.get(n.id) ?? n.position,
      })),
    }));
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        rfInstance?.fitView({ padding: 0.2, duration: 250 });
      });
    });
  }, [basePositions, rfInstance]);

  const selectedNode = useMemo(() => {
    if (!selectedNodeId || !flow) return null;
    return (flow.nodes ?? []).find((n) => n.id === selectedNodeId) ?? null;
  }, [selectedNodeId, flow]);

  const selectedNodeMeta = selectedNode ? nodeMetaById.get(selectedNode.id) : undefined;

  const connectedEdges = useMemo(() => {
    if (!selectedNodeId || !flow) return { incoming: [], outgoing: [] };
    const all = flow.edges ?? [];
    return {
      incoming: all.filter((e) => e.target === selectedNodeId),
      outgoing: all.filter((e) => e.source === selectedNodeId),
    };
  }, [selectedNodeId, flow]);

  const handleNodeClick = useCallback((_: React.MouseEvent, node: FlowCanvasNode) => {
    setSelectedNodeId((prev) => (prev === node.id ? null : node.id));
  }, []);

  if (loading) {
    return (
      <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-3">
        <RefreshCw className="h-6 w-6 animate-spin text-amber-400" />
        <div className="font-mono text-xs text-slate-400">
          Building 2D logical flow DAG for {factoryId}...
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-3 p-6">
        <div className="rounded border border-rose-500/40 bg-rose-500/10 px-4 py-3 font-mono text-xs text-rose-300">
          {error}
        </div>
        <button
          type="button"
          onClick={() => setReloadNonce((n) => n + 1)}
          className="rounded border border-[#1e2a3d] bg-[#121a28] px-3 py-1.5 font-mono text-xs text-slate-200 hover:border-amber-500/50"
        >
          Retry
        </button>
      </div>
    );
  }

  if (!flow || (flow.nodes ?? []).length === 0) {
    return (
      <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-2 p-6 text-center">
        <ArrowRightCircle className="h-7 w-7 text-slate-500" />
        <div className="text-sm font-medium text-slate-200">No logical flow stages detected</div>
        <p className="max-w-md font-mono text-xs text-slate-400">
          This factory cluster does not have recipe stages or traced boundary flows in the current snapshot.
        </p>
      </div>
    );
  }

  return (
    <div className="relative flex h-full w-full flex-col bg-[#070b11]">
      {/* Toolbar: Item filter chips + Reset Layout */}
      <div className="flex items-center justify-between gap-3 border-b border-[#1e2a3d] bg-[#0b1019] px-4 py-2">
        <div className="flex min-w-0 flex-1 items-center gap-2 overflow-x-auto">
          {uniqueItems.length > 0 ? (
            <>
              <span className="shrink-0 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                Trace Item:
              </span>
              <button
                type="button"
                onClick={() => setSelectedItemClass(null)}
                className={`shrink-0 rounded border px-2 py-0.5 font-mono text-[11px] transition ${
                  selectedItemClass === null
                    ? 'border-sky-500/60 bg-sky-500/15 text-sky-200'
                    : 'border-[#1e2a3d] bg-[#101724] text-slate-400 hover:text-slate-200'
                }`}
              >
                All ({uniqueItems.length})
              </button>
              {uniqueItems.map((item) => {
                const active = selectedItemClass === item.itemClass;
                return (
                  <button
                    key={item.itemClass}
                    type="button"
                    onClick={() =>
                      setSelectedItemClass(active ? null : item.itemClass)
                    }
                    className={`flex shrink-0 items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[11px] transition ${
                      active
                        ? 'border-amber-400/70 bg-amber-500/15 text-amber-200'
                        : 'border-[#1e2a3d] bg-[#101724] text-slate-300 hover:border-slate-600'
                    }`}
                  >
                    <span
                      className="h-2 w-2 rounded-full"
                      style={{ backgroundColor: item.color }}
                    />
                    <span>{item.name}</span>
                  </button>
                );
              })}
            </>
          ) : (
            <span className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
              Logical Flow DAG (drag nodes to rearrange)
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={handleResetLayout}
          className={`inline-flex shrink-0 items-center gap-1.5 rounded border px-2.5 py-1 font-mono text-[11px] transition ${
            hasManualPositions
              ? 'border-amber-500/50 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25'
              : 'border-[#1e2a3d] bg-[#101724] text-slate-300 hover:border-sky-500/50 hover:text-sky-200'
          }`}
          title="Reset dragged node positions and fit graph to view"
        >
          <RotateCcw className="h-3 w-3" />
          Reset Layout
        </button>
      </div>

      <div className="relative flex-1">
        {nodesState.nodes.length > 0 && (
          <ReactFlow
            key={nodesState.key}
            nodes={nodesState.nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            onInit={setRfInstance}
            onNodesChange={handleNodesChange}
            onNodeDragStop={handleNodeDragStop}
            onNodeClick={handleNodeClick}
            onPaneClick={() => setSelectedNodeId(null)}
            nodesDraggable
            nodesConnectable={false}
            fitView
            fitViewOptions={{ padding: 0.2 }}
            minZoom={0.25}
            maxZoom={2}
            proOptions={{ hideAttribution: true }}
            colorMode="dark"
          >
            <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="#1e2d45" />
            <Controls className="!border-[#1e2a3d] !bg-[#0e141f] !text-slate-200" />
            <MiniMap
              className="!border-[#1e2a3d] !bg-[#0b1019]"
              maskColor="rgba(7, 11, 17, 0.72)"
              nodeColor={(n) => {
                const d = n.data as FlowNodeData | undefined;
                if (d?.isExtractor) return '#14b8a6';
                return getHealthStyle(d?.node.health_status).hex;
              }}
            />
          </ReactFlow>
        )}

        {/* Selected Stage Inspector Card */}
        {selectedNode && (
          <div className="cad-panel absolute right-4 top-4 z-10 w-80 rounded-lg p-3.5 shadow-2xl">
            <div className="flex items-start justify-between gap-2 border-b border-[#1e2a3d] pb-2">
              <div className="min-w-0">
                <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-400">
                  <span>
                    {selectedNodeMeta?.isExtractor
                      ? EXTRACTOR_META.label
                      : (KIND_META[selectedNode.kind]?.label ?? selectedNode.kind)}
                  </span>
                  {selectedNodeMeta?.isExtractor && (
                    <span className="rounded border border-teal-400/40 bg-teal-500/20 px-1 py-0 text-[9px] text-teal-200">
                      {selectedNodeMeta.isFluidExtractor ? 'Pump' : 'Drill'}
                    </span>
                  )}
                </div>
                <div className="truncate text-sm font-semibold text-slate-100">
                  {selectedNode.label}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedNodeId(null)}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                aria-label="Close stage inspector"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="mt-2.5 flex flex-wrap items-center justify-between gap-1.5">
              <div className="flex items-center gap-1.5">
                <HealthBadge status={selectedNode.health_status} compact />
                {selectedNodeMeta?.rateInferred && <InferredBadge label="rate inferred" />}
                {(selectedNodeMeta?.sharedFactoryCount ?? 1) > 1 && (
                  <span className="inline-flex items-center gap-1 rounded border border-purple-500/40 bg-purple-500/15 px-1.5 py-0.5 font-mono text-[9px] text-purple-200">
                    Shared ({selectedNodeMeta?.sharedFactoryCount})
                  </span>
                )}
              </div>
              <span className="font-mono text-[11px] text-slate-300">
                {selectedNode.machine_count}x {selectedNode.building_name ?? 'Building'}
              </span>
            </div>

            <div className="mt-2.5 grid grid-cols-3 gap-2 font-mono text-[11px]">
              <div className="cad-surface rounded p-2">
                <div className="text-[9px] uppercase text-slate-500">Efficiency</div>
                <div className="cad-num text-emerald-300">
                  {formatNumber(selectedNode.avg_efficiency, 1)}%
                </div>
              </div>
              <div className="cad-surface rounded p-2">
                <div className="text-[9px] uppercase text-slate-500">Power</div>
                <div className="cad-num text-sky-300">{formatMw(selectedNode.power_mw)}</div>
              </div>
              <div className="cad-surface rounded p-2">
                <div className="text-[9px] uppercase text-slate-500">Live Rate</div>
                <div className="cad-num text-amber-300">
                  {formatRate(selectedNode.live_rate_per_min, selectedNodeMeta?.rateUnit)}
                </div>
              </div>
            </div>

            <div className="mt-3 space-y-2 text-xs">
              {connectedEdges.incoming.length > 0 && (
                <div>
                  <div className="mb-1 font-mono text-[10px] uppercase text-slate-400">
                    Incoming Flows
                  </div>
                  <div className="space-y-1">
                    {connectedEdges.incoming.map((e) => (
                      <div
                        key={e.id}
                        className="cad-surface flex items-center justify-between rounded px-2 py-1 font-mono text-[10px]"
                      >
                        <span className="truncate text-slate-200">{e.item_name}</span>
                        <span className="cad-num shrink-0 text-sky-300">
                          {formatRate(e.live_rate_per_min, e.unit)} /{' '}
                          {formatNumber(e.theoretical_rate_per_min, 1)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {connectedEdges.outgoing.length > 0 && (
                <div>
                  <div className="mb-1 font-mono text-[10px] uppercase text-slate-400">
                    Outgoing Flows
                  </div>
                  <div className="space-y-1">
                    {connectedEdges.outgoing.map((e) => (
                      <div
                        key={e.id}
                        className="cad-surface flex items-center justify-between rounded px-2 py-1 font-mono text-[10px]"
                      >
                        <span className="truncate text-slate-200">{e.item_name}</span>
                        <span className="cad-num shrink-0 text-emerald-300">
                          {formatRate(e.live_rate_per_min, e.unit)} /{' '}
                          {formatNumber(e.theoretical_rate_per_min, 1)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
