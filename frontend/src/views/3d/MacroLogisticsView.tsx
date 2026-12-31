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
  AlertTriangle,
  Box,
  Compass,
  Factory,
  Filter,
  GitFork,
  MapPin,
  Pickaxe,
  RefreshCw,
  RotateCcw,
  Search,
  TrainFront,
  X,
} from 'lucide-react';
import {
  api,
  type FactorySummary,
  type MacroGraphResponse,
  type TrainSummary,
} from '../../api/client';
import type { components } from '../../types/api';
import { useAppStore } from '../../store';
import type { MacroTransportFilter } from '../../store/slices/view3dSlice';
import {
  HealthBadge,
  LegacyBadge,
  formatMw,
  formatNumber,
  formatRate,
  getHealthStyle,
} from '../../components/telemetry';

type MacroNodeSchema = components['schemas']['MacroGraphNode'];
type MacroEdgeSchema = components['schemas']['MacroGraphEdge'];

type EdgeColorMode = 'utilization' | 'item';
type LayoutMode = 'spatial' | 'tiered';

interface MacroNodeData extends Record<string, unknown> {
  node: MacroNodeSchema;
  efficiencyPct: number | null;
  activeMachines: number | null;
  alertCount: number;
  dimmed: boolean;
  selected: boolean;
  onJumpMap: (node: MacroNodeSchema) => void;
  onOpen3D: (factoryId: string) => void;
}

interface MacroEdgeData extends Record<string, unknown> {
  edge: MacroEdgeSchema;
  edgeColorMode: EdgeColorMode;
  dimmed: boolean;
  selected: boolean;
  onClickEdge: (edge: MacroEdgeSchema) => void;
}

type MacroFlowNode = Node<MacroNodeData, 'macroNode'>;
type MacroFlowEdge = Edge<MacroEdgeData, 'macroEdge'>;

function getUtilizationColor(pct: number): { hex: string; label: string; badgeClass: string } {
  if (pct >= 85) {
    return {
      hex: '#f43f5e',
      label: 'Bottleneck',
      badgeClass: 'bg-rose-500/15 text-rose-300 border-rose-500/45',
    };
  }
  if (pct >= 60) {
    return {
      hex: '#f59e0b',
      label: 'High Load',
      badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/45',
    };
  }
  return {
    hex: '#10b981',
    label: 'Healthy',
    badgeClass: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/45',
  };
}

function MacroFactoryNode({ data }: NodeProps<MacroFlowNode>) {
  const {
    node,
    efficiencyPct,
    activeMachines,
    alertCount,
    dimmed,
    selected,
    onJumpMap,
    onOpen3D,
  } = data;
  const health = getHealthStyle(node.health_status);

  const KindIcon =
    node.kind === 'station'
      ? TrainFront
      : node.kind === 'resource_hub'
        ? Pickaxe
        : Factory;

  const kindAccent =
    node.kind === 'station'
      ? 'text-orange-300 border-orange-500/40'
      : node.kind === 'resource_hub'
        ? 'text-emerald-300 border-emerald-500/40'
        : 'text-sky-300 border-[#243652]';

  return (
    <div
      className={`w-[258px] cursor-grab rounded-md border bg-[#0d1420] shadow-xl transition-opacity active:cursor-grabbing ${
        selected ? 'border-amber-400 ring-2 ring-amber-400/35' : kindAccent
      } ${dimmed ? 'opacity-20' : 'opacity-100'}`}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-2.5 !w-2.5 !border-[#0d1420] !bg-sky-400"
      />
      <Handle
        type="source"
        position={Position.Right}
        className="!h-2.5 !w-2.5 !border-[#0d1420] !bg-amber-400"
      />

      <div className="flex items-center justify-between gap-2 border-b border-[#1e2a3d] bg-[#101826] px-3 py-1.5">
        <div className="flex min-w-0 items-center gap-1.5">
          <KindIcon className="h-3.5 w-3.5 shrink-0 text-sky-400" />
          <span className="truncate font-mono text-[10px] uppercase tracking-wider text-slate-400">
            {node.kind.replace(/_/g, ' ')}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {node.is_legacy && <LegacyBadge />}
          <HealthBadge status={node.health_status} compact />
        </div>
      </div>

      <div className="space-y-2 p-3">
        <div className="flex items-start justify-between gap-2">
          <div className="truncate text-xs font-semibold text-slate-100" title={node.label}>
            {node.label}
          </div>
          {alertCount > 0 && (
            <span className="inline-flex shrink-0 items-center gap-0.5 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[9px] text-amber-300">
              <AlertTriangle className="h-2.5 w-2.5" />
              {alertCount}
            </span>
          )}
        </div>

        <div className="grid grid-cols-3 gap-1.5 rounded border border-[#1a2538] bg-[#080d16] px-2 py-1.5 font-mono text-[10px]">
          <div>
            <div className="text-[9px] uppercase text-slate-500">Machines</div>
            <div className="cad-num text-slate-200">
              {activeMachines !== null
                ? `${activeMachines}/${node.machine_count}`
                : node.machine_count}
            </div>
          </div>
          <div>
            <div className="text-[9px] uppercase text-slate-500">Eff 5m</div>
            <div className="cad-num" style={{ color: health.hex }}>
              {efficiencyPct !== null ? `${formatNumber(efficiencyPct, 1)}%` : 'n/a'}
            </div>
          </div>
          <div>
            <div className="text-[9px] uppercase text-slate-500">Power</div>
            <div className="cad-num text-sky-300">{formatMw(node.power_mw)}</div>
          </div>
        </div>

        <div className="flex items-center justify-between gap-1.5 pt-0.5">
          <button
            type="button"
            onClick={(evt) => {
              evt.stopPropagation();
              onJumpMap(node);
            }}
            className="flex flex-1 items-center justify-center gap-1 rounded border border-[#1e2a3d] bg-[#121a28] px-2 py-1 font-mono text-[10px] text-slate-300 hover:border-sky-500/50 hover:text-sky-200"
          >
            <MapPin className="h-3 w-3" />
            Map
          </button>
          {node.kind === 'factory' && (
            <button
              type="button"
              onClick={(evt) => {
                evt.stopPropagation();
                onOpen3D(node.id);
              }}
              className="flex flex-1 items-center justify-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 font-mono text-[10px] text-amber-200 hover:bg-amber-500/20"
            >
              <Box className="h-3 w-3" />
              3D View
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function MacroRouteEdge(props: EdgeProps<MacroFlowEdge>) {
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
  const selected = data?.selected ?? false;
  const edgeColorMode = data?.edgeColorMode ?? 'utilization';

  const utilStyle = getUtilizationColor(edge?.utilization_pct ?? 0);
  const strokeColor = selected
    ? '#38bdf8'
    : edgeColorMode === 'utilization'
      ? utilStyle.hex
      : edge?.color || '#64748b';

  const weight = edge
    ? Math.max(
        2,
        Math.min(7.5, 2 + (edge.utilization_pct / 100) * 3.5 + Math.log10(Math.max(1, edge.rate_per_min)) * 0.7),
      )
    : 2.5;

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        style={{
          stroke: strokeColor,
          strokeWidth: selected ? weight + 1.5 : weight,
          opacity: dimmed ? 0.12 : 0.9,
        }}
      />
      {edge && !dimmed && (
        <EdgeLabelRenderer>
          <button
            type="button"
            onClick={(evt) => {
              evt.stopPropagation();
              data?.onClickEdge(edge);
            }}
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
              pointerEvents: 'all',
            }}
            className={`cursor-pointer rounded border px-2 py-1 text-left shadow-lg backdrop-blur transition ${
              selected
                ? 'border-sky-400 bg-[#0d1829]/95 ring-1 ring-sky-400/50'
                : 'border-[#24344d] bg-[#090f19]/95 hover:border-amber-400/60'
            }`}
          >
            <div className="flex items-center gap-1.5 font-mono text-[10px]">
              {edge.transport_mode === 'train' && (
                <TrainFront className="h-3 w-3 shrink-0 text-amber-400" />
              )}
              <span
                className="h-2 w-2 shrink-0 rounded-full"
                style={{ backgroundColor: edge.color || '#94a3b8' }}
              />
              <span className="max-w-[140px] truncate font-medium text-slate-100">
                {edge.item_name}
              </span>
              <span
                className={`cad-num rounded border px-1 py-0 text-[9px] ${utilStyle.badgeClass}`}
              >
                {formatNumber(edge.utilization_pct, 0)}%
              </span>
            </div>
            <div className="cad-num mt-0.5 flex items-center justify-between gap-2 font-mono text-[9px] text-slate-400">
              <span className="truncate">
                {edge.train_name ?? edge.transport_mode.toUpperCase()}
              </span>
              <span className="shrink-0 text-slate-200">
                {formatRate(edge.rate_per_min, edge.unit)} / {formatNumber(edge.capacity_per_min, 0)}
              </span>
            </div>
          </button>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const nodeTypes: NodeTypes = {
  macroNode: MacroFactoryNode,
};

const edgeTypes: EdgeTypes = {
  macroEdge: MacroRouteEdge,
};

/**
 * Spatial world projection with simple iterative collision separation so
 * factories preserve their geographic orientation without overlapping.
 */
function computeMacroPositions(
  nodes: MacroNodeSchema[],
  edges: MacroEdgeSchema[],
  mode: LayoutMode,
): Map<string, { x: number; y: number }> {
  const positions = new Map<string, { x: number; y: number }>();
  if (nodes.length === 0) return positions;

  if (mode === 'tiered') {
    const incoming = new Map<string, string[]>();
    for (const n of nodes) incoming.set(n.id, []);
    for (const e of edges) {
      if (incoming.has(e.target) && e.source !== e.target) {
        incoming.get(e.target)!.push(e.source);
      }
    }

    const rank = new Map<string, number>();
    for (const n of nodes) {
      if ((incoming.get(n.id)?.length ?? 0) === 0) {
        rank.set(n.id, 0);
      }
    }
    for (let pass = 0; pass < nodes.length; pass += 1) {
      let changed = false;
      for (const e of edges) {
        const sr = rank.get(e.source) ?? 0;
        const tr = rank.get(e.target);
        const next = Math.min(sr + 1, Math.max(4, nodes.length));
        if (tr === undefined || next > tr) {
          rank.set(e.target, next);
          changed = true;
        }
      }
      if (!changed) break;
    }

    const cols = new Map<number, MacroNodeSchema[]>();
    for (const n of nodes) {
      const r = rank.get(n.id) ?? 0;
      if (!cols.has(r)) cols.set(r, []);
      cols.get(r)!.push(n);
    }
    const keys = Array.from(cols.keys()).sort((a, b) => a - b);
    for (let ci = 0; ci < keys.length; ci += 1) {
      const colNodes = cols.get(keys[ci])!;
      colNodes.sort((a, b) => a.label.localeCompare(b.label));
      const startY = -((colNodes.length - 1) * 220) * 0.5;
      for (let ri = 0; ri < colNodes.length; ri += 1) {
        positions.set(colNodes[ri].id, { x: ci * 400, y: startY + ri * 220 });
      }
    }
    return positions;
  }

  // Spatial layout: normalize world coordinates (meters) into clean canvas pixels
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const n of nodes) {
    if (n.pos_m.x < minX) minX = n.pos_m.x;
    if (n.pos_m.x > maxX) maxX = n.pos_m.x;
    if (n.pos_m.y < minY) minY = n.pos_m.y;
    if (n.pos_m.y > maxY) maxY = n.pos_m.y;
  }

  const spanX = Math.max(400, maxX - minX);
  const spanY = Math.max(400, maxY - minY);
  const targetWidth = Math.max(960, Math.min(2600, nodes.length * 260));
  const targetHeight = Math.max(640, Math.min(1800, nodes.length * 180));
  const scale = Math.min(targetWidth / spanX, targetHeight / spanY);

  const coords = nodes.map((n) => ({
    id: n.id,
    x: (n.pos_m.x - minX) * scale,
    // Keep north up (Unreal Y increases south)
    y: (n.pos_m.y - minY) * scale,
  }));

  // Repel overlapping cards cleanly
  const minDistX = 310;
  const minDistY = 195;
  for (let iter = 0; iter < 18; iter += 1) {
    let moved = false;
    for (let i = 0; i < coords.length; i += 1) {
      for (let j = i + 1; j < coords.length; j += 1) {
        const dx = coords[j].x - coords[i].x;
        const dy = coords[j].y - coords[i].y;
        const ox = minDistX - Math.abs(dx);
        const oy = minDistY - Math.abs(dy);
        if (ox > 0 && oy > 0) {
          moved = true;
          if (ox < oy) {
            const push = (ox * 0.52) * (dx >= 0 ? 1 : -1);
            coords[i].x -= push;
            coords[j].x += push;
          } else {
            const push = (oy * 0.52) * (dy >= 0 ? 1 : -1);
            coords[i].y -= push;
            coords[j].y += push;
          }
        }
      }
    }
    if (!moved) break;
  }

  for (const c of coords) {
    positions.set(c.id, { x: c.x, y: c.y });
  }
  return positions;
}

export function MacroLogisticsView() {
  const hideLegacy = useAppStore((s) => s.hideLegacy);
  const planOnly = useAppStore((s) => s.planOnly);
  const dataVersion = useAppStore((s) => s.dataVersion);
  const setActiveView = useAppStore((s) => s.setActiveView);
  const focusMapOn = useAppStore((s) => s.focusMapOn);
  const setSelectedFactoryId = useAppStore((s) => s.setSelectedFactoryId);
  const setSelectedTrainId = useAppStore((s) => s.setSelectedTrainId);
  const openFactory3D = useAppStore((s) => s.openFactory3D);

  const macroItemFilter = useAppStore((s) => s.macroItemFilter);
  const setMacroItemFilter = useAppStore((s) => s.setMacroItemFilter);
  const macroTransportFilter = useAppStore((s) => s.macroTransportFilter);
  const setMacroTransportFilter = useAppStore((s) => s.setMacroTransportFilter);
  const macroShowBottlenecksOnly = useAppStore((s) => s.macroShowBottlenecksOnly);
  const setMacroShowBottlenecksOnly = useAppStore((s) => s.setMacroShowBottlenecksOnly);
  const macroSearchQuery = useAppStore((s) => s.macroSearchQuery);
  const setMacroSearchQuery = useAppStore((s) => s.setMacroSearchQuery);

  const [graph, setGraph] = useState<MacroGraphResponse | null>(null);
  const [factoriesById, setFactoriesById] = useState<Map<string, FactorySummary>>(
    () => new Map(),
  );
  const [trainsByName, setTrainsByName] = useState<Map<string, TrainSummary>>(
    () => new Map(),
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [edgeColorMode, setEdgeColorMode] = useState<EdgeColorMode>('utilization');
  const [layoutMode, setLayoutMode] = useState<LayoutMode>('spatial');
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);

  const manualPositionsRef = useRef<Map<string, { x: number; y: number }>>(new Map());
  const prevLayoutKeyRef = useRef<string>('');
  const [hasManualPositions, setHasManualPositions] = useState(false);
  const [nodesState, setNodesState] = useState<{ key: string; nodes: MacroFlowNode[] }>({
    key: '',
    nodes: [],
  });
  const [rfInstance, setRfInstance] = useState<ReactFlowInstance<
    MacroFlowNode,
    MacroFlowEdge
  > | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);

    Promise.all([
      api.getMacroGraph({ hide_legacy: hideLegacy, plan_only: planOnly }, ctrl.signal),
      api.listFactories({ hide_legacy: hideLegacy, plan_only: planOnly }, ctrl.signal).catch(() => null),
      api.listTrains({ plan_only: planOnly }, ctrl.signal).catch(() => null),
    ])
      .then(([macroRes, facRes, trainRes]) => {
        if (ctrl.signal.aborted) return;
        setGraph(macroRes);

        const fMap = new Map<string, FactorySummary>();
        for (const f of facRes?.factories ?? []) {
          fMap.set(f.factory_id, f);
        }
        setFactoriesById(fMap);

        const tMap = new Map<string, TrainSummary>();
        for (const t of trainRes?.trains ?? []) {
          tMap.set(t.name.toLowerCase(), t);
        }
        setTrainsByName(tMap);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        setError(
          err instanceof Error ? err.message : 'Unable to load macro logistics graph.',
        );
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });

    return () => ctrl.abort();
  }, [hideLegacy, planOnly, dataVersion, reloadNonce]);

  const uniqueItems = useMemo(() => {
    const map = new Map<string, { itemClass: string; name: string; color: string; count: number }>();
    for (const e of graph?.edges ?? []) {
      const prev = map.get(e.item_class);
      if (prev) {
        prev.count += 1;
      } else {
        map.set(e.item_class, {
          itemClass: e.item_class,
          name: e.item_name,
          color: e.color || '#94a3b8',
          count: 1,
        });
      }
    }
    return Array.from(map.values()).sort((a, b) => a.name.localeCompare(b.name));
  }, [graph]);

  const jumpToMap = useCallback(
    (node: MacroNodeSchema) => {
      if (node.kind === 'factory') {
        setSelectedFactoryId(node.id);
      }
      focusMapOn(
        {
          x: node.pos_m.x,
          y: node.pos_m.y,
          zoom: 1.5,
          entityType: node.kind === 'station' ? 'station' : 'factory',
          entityId: node.id,
          label: node.label,
        },
        true,
      );
    },
    [focusMapOn, setSelectedFactoryId],
  );

  const jumpToTrains = useCallback(
    (edge: MacroEdgeSchema) => {
      const matched = edge.train_name
        ? trainsByName.get(edge.train_name.toLowerCase())
        : undefined;
      if (matched) {
        setSelectedTrainId(matched.train_id);
      }
      setActiveView('trains');
    },
    [trainsByName, setSelectedTrainId, setActiveView],
  );

  const handleEdgeClick = useCallback(
    (edge: MacroEdgeSchema) => {
      setSelectedNodeId(null);
      setSelectedEdgeId((prev) => (prev === edge.id ? null : edge.id));
    },
    [],
  );

  const basePositions = useMemo(
    () => computeMacroPositions(graph?.nodes ?? [], graph?.edges ?? [], layoutMode),
    [graph, layoutMode],
  );

  const { flowNodes, flowEdges, stats } = useMemo(() => {
    const rawNodes = graph?.nodes ?? [];
    const rawEdges = graph?.edges ?? [];
    const q = macroSearchQuery.trim().toLowerCase();

    const matchingEdgeIds = new Set<string>();
    const activeNodeIds = new Set<string>();

    const hasEdgeFilters =
      macroItemFilter !== null ||
      macroTransportFilter !== 'all' ||
      macroShowBottlenecksOnly;

    for (const e of rawEdges) {
      if (macroItemFilter && e.item_class !== macroItemFilter) continue;
      if (macroTransportFilter !== 'all' && e.transport_mode !== macroTransportFilter) {
        continue;
      }
      if (macroShowBottlenecksOnly && e.utilization_pct < 60) continue;
      if (
        q &&
        !e.item_name.toLowerCase().includes(q) &&
        !(e.train_name ?? '').toLowerCase().includes(q)
      ) {
        // Still allow if source or target node matches search
        const srcMatch = rawNodes
          .find((n) => n.id === e.source)
          ?.label.toLowerCase()
          .includes(q);
        const tgtMatch = rawNodes
          .find((n) => n.id === e.target)
          ?.label.toLowerCase()
          .includes(q);
        if (!srcMatch && !tgtMatch) continue;
      }
      matchingEdgeIds.add(e.id);
      activeNodeIds.add(e.source);
      activeNodeIds.add(e.target);
    }

    if (q) {
      for (const n of rawNodes) {
        if (n.label.toLowerCase().includes(q)) {
          activeNodeIds.add(n.id);
        }
      }
    }

    const filterActive = hasEdgeFilters || q.length > 0;

    const nodesOut: MacroFlowNode[] = rawNodes.map((n) => {
      const pos = basePositions.get(n.id) ?? { x: 0, y: 0 };
      const fac = factoriesById.get(n.id);
      return {
        id: n.id,
        type: 'macroNode',
        position: pos,
        data: {
          node: n,
          efficiencyPct: fac ? fac.avg_efficiency : null,
          activeMachines: fac ? fac.active_machines : null,
          alertCount: fac ? fac.alert_count : 0,
          dimmed: filterActive && !activeNodeIds.has(n.id),
          selected: selectedNodeId === n.id,
          onJumpMap: jumpToMap,
          onOpen3D: (id) => openFactory3D(id, '3d'),
        },
      };
    });

    const edgesOut: MacroFlowEdge[] = rawEdges.map((e) => {
      const dimmed = filterActive && !matchingEdgeIds.has(e.id);
      const utilStyle = getUtilizationColor(e.utilization_pct);
      const markerColor = dimmed
        ? '#334155'
        : edgeColorMode === 'utilization'
          ? utilStyle.hex
          : e.color || '#64748b';
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        type: 'macroEdge',
        animated: !dimmed && e.rate_per_min > 0,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: markerColor,
          width: 16,
          height: 16,
        },
        data: {
          edge: e,
          edgeColorMode,
          dimmed,
          selected: selectedEdgeId === e.id,
          onClickEdge: handleEdgeClick,
        },
      };
    });

    const bottlenecks = rawEdges.filter((e) => e.utilization_pct >= 85).length;
    const highLoad = rawEdges.filter(
      (e) => e.utilization_pct >= 60 && e.utilization_pct < 85,
    ).length;
    const trainRoutes = rawEdges.filter((e) => e.transport_mode === 'train').length;

    return {
      flowNodes: nodesOut,
      flowEdges: edgesOut,
      stats: {
        nodes: rawNodes.length,
        edges: rawEdges.length,
        trainRoutes,
        bottlenecks,
        highLoad,
      },
    };
  }, [
    graph,
    basePositions,
    macroSearchQuery,
    macroItemFilter,
    macroTransportFilter,
    macroShowBottlenecksOnly,
    factoriesById,
    selectedNodeId,
    selectedEdgeId,
    edgeColorMode,
    jumpToMap,
    openFactory3D,
    handleEdgeClick,
  ]);

  const layoutKey = `${layoutMode}-${graph?.snapshot_id ?? 0}-${hideLegacy ? 'h' : 's'}-${planOnly ? 'p' : 'a'}`;

  useEffect(() => {
    const layoutChanged = prevLayoutKeyRef.current !== layoutKey;
    if (layoutChanged) {
      prevLayoutKeyRef.current = layoutKey;
      manualPositionsRef.current.clear();
      setHasManualPositions(false);
    }

    setNodesState((prev) => {
      const prevById = layoutChanged
        ? new Map<string, MacroFlowNode>()
        : new Map(prev.nodes.map((pn) => [pn.id, pn]));
      const mergedNodes = flowNodes.map((cn) => {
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
  }, [flowNodes, layoutKey]);

  const handleNodesChange: OnNodesChange<MacroFlowNode> = useCallback(
    (changes: NodeChange<MacroFlowNode>[]) => {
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

  const handleNodeDragStop: OnNodeDrag<MacroFlowNode> = useCallback((_, node) => {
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
        rfInstance?.fitView({ padding: 0.18, duration: 250 });
      });
    });
  }, [basePositions, rfInstance]);

  const selectedNode = useMemo(() => {
    if (!selectedNodeId || !graph) return null;
    return (graph.nodes ?? []).find((n) => n.id === selectedNodeId) ?? null;
  }, [selectedNodeId, graph]);

  const selectedEdge = useMemo(() => {
    if (!selectedEdgeId || !graph) return null;
    return (graph.edges ?? []).find((e) => e.id === selectedEdgeId) ?? null;
  }, [selectedEdgeId, graph]);

  const selectedNodeEdges = useMemo(() => {
    if (!selectedNodeId || !graph) return { incoming: [], outgoing: [] };
    const all = graph.edges ?? [];
    return {
      incoming: all.filter((e) => e.target === selectedNodeId),
      outgoing: all.filter((e) => e.source === selectedNodeId),
    };
  }, [selectedNodeId, graph]);

  const nodeLabelById = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of graph?.nodes ?? []) {
      map.set(n.id, n.label);
    }
    return map;
  }, [graph]);

  return (
    <div className="flex h-full flex-col bg-[#070b11]">
      {/* Top Toolbar & KPI Summary */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1e2a3d] bg-[#0b1019] px-4 py-2.5">
        <div className="flex items-center gap-3">
          <div className="flex h-8 w-8 items-center justify-center rounded border border-sky-500/40 bg-sky-500/10 text-sky-400">
            <GitFork className="h-4 w-4" />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-sm font-semibold text-slate-100">
                Macro Factory Logistics Graph
              </h1>
              {planOnly && (
                <span className="inline-flex items-center gap-1 rounded border border-cyan-500/45 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-200">
                  <span className="h-1.5 w-1.5 rounded-full bg-cyan-300" />
                  Scope: Plan Only
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-x-3 font-mono text-[10px] text-slate-400">
              <span className="cad-num">{stats.nodes} nodes</span>
              <span className="cad-num">{stats.edges} routes ({stats.trainRoutes} rail)</span>
              {stats.bottlenecks > 0 && (
                <span className="cad-num text-rose-300">
                  {stats.bottlenecks} bottleneck(s) &gt;=85%
                </span>
              )}
              {stats.highLoad > 0 && (
                <span className="cad-num text-amber-300">
                  {stats.highLoad} high load (60-84%)
                </span>
              )}
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Search Input */}
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={macroSearchQuery}
              onChange={(e) => setMacroSearchQuery(e.target.value)}
              placeholder="Filter factory, train, item..."
              className="w-52 rounded border border-[#1e2a3d] bg-[#0e141f] py-1 pl-8 pr-6 font-mono text-xs text-slate-200 placeholder:text-slate-500 focus:border-sky-500/60 focus:outline-none"
            />
            {macroSearchQuery && (
              <button
                type="button"
                onClick={() => setMacroSearchQuery('')}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          {/* Transport Mode Filter */}
          <div className="flex rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
            {(['all', 'train', 'belt', 'pipe', 'drone'] as MacroTransportFilter[]).map(
              (mode) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => setMacroTransportFilter(mode)}
                  className={`rounded px-2 py-0.5 uppercase transition ${
                    macroTransportFilter === mode
                      ? 'bg-amber-500/20 text-amber-300'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {mode}
                </button>
              ),
            )}
          </div>

          {/* Bottleneck Toggle */}
          <button
            type="button"
            onClick={() => setMacroShowBottlenecksOnly(!macroShowBottlenecksOnly)}
            className={`flex items-center gap-1 rounded border px-2 py-1 font-mono text-[11px] transition ${
              macroShowBottlenecksOnly
                ? 'border-rose-500/50 bg-rose-500/15 text-rose-200'
                : 'border-[#1e2a3d] bg-[#0e141f] text-slate-400 hover:text-slate-200'
            }`}
          >
            <Filter className="h-3 w-3" />
            High Load &gt;=60%
          </button>

          {/* Edge Coloring Mode */}
          <div className="flex rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
            <button
              type="button"
              onClick={() => setEdgeColorMode('utilization')}
              className={`rounded px-2 py-0.5 transition ${
                edgeColorMode === 'utilization'
                  ? 'bg-emerald-500/20 text-emerald-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              Utilization
            </button>
            <button
              type="button"
              onClick={() => setEdgeColorMode('item')}
              className={`rounded px-2 py-0.5 transition ${
                edgeColorMode === 'item'
                  ? 'bg-sky-500/20 text-sky-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              Item Color
            </button>
          </div>

          {/* Layout Mode */}
          <div className="flex rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
            <button
              type="button"
              onClick={() => setLayoutMode('spatial')}
              className={`flex items-center gap-1 rounded px-2 py-0.5 transition ${
                layoutMode === 'spatial'
                  ? 'bg-sky-500/20 text-sky-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              <Compass className="h-3 w-3" />
              Spatial
            </button>
            <button
              type="button"
              onClick={() => setLayoutMode('tiered')}
              className={`rounded px-2 py-0.5 transition ${
                layoutMode === 'tiered'
                  ? 'bg-sky-500/20 text-sky-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              Flow Tiers
            </button>
          </div>

          <button
            type="button"
            onClick={handleResetLayout}
            className={`inline-flex items-center gap-1 rounded border px-2 py-1 font-mono text-[11px] transition ${
              hasManualPositions
                ? 'border-amber-500/50 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25'
                : 'border-[#1e2a3d] bg-[#0e141f] text-slate-300 hover:border-sky-500/50 hover:text-sky-200'
            }`}
            title="Clear dragged positions and re-center graph"
          >
            <RotateCcw className="h-3 w-3" />
            Reset Layout
          </button>

          <button
            type="button"
            onClick={() => setReloadNonce((n) => n + 1)}
            className="rounded border border-[#1e2a3d] bg-[#0e141f] p-1.5 text-slate-400 hover:border-slate-600 hover:text-slate-200"
            title="Refresh macro graph"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {/* Item Filter Chip Bar */}
      {uniqueItems.length > 0 && (
        <div className="flex items-center gap-2 overflow-x-auto border-b border-[#1e2a3d] bg-[#090e17] px-4 py-2">
          <span className="shrink-0 font-mono text-[10px] uppercase tracking-wider text-slate-400">
            Item Filter:
          </span>
          <button
            type="button"
            onClick={() => setMacroItemFilter(null)}
            className={`shrink-0 rounded border px-2 py-0.5 font-mono text-[11px] transition ${
              macroItemFilter === null
                ? 'border-sky-500/60 bg-sky-500/15 text-sky-200'
                : 'border-[#1e2a3d] bg-[#101724] text-slate-400 hover:text-slate-200'
            }`}
          >
            All ({uniqueItems.length})
          </button>
          {uniqueItems.map((item) => {
            const active = macroItemFilter === item.itemClass;
            return (
              <button
                key={item.itemClass}
                type="button"
                onClick={() => setMacroItemFilter(active ? null : item.itemClass)}
                className={`flex shrink-0 items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[11px] transition ${
                  active
                    ? 'border-amber-400 bg-amber-500/20 text-amber-100'
                    : 'border-[#1e2a3d] bg-[#101724] text-slate-300 hover:border-slate-600'
                }`}
              >
                <span
                  className="h-2 w-2 rounded-full"
                  style={{ backgroundColor: item.color }}
                />
                <span>{item.name}</span>
                <span className="text-[9px] text-slate-500">({item.count})</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Graph Canvas + Side Inspector */}
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {loading && !graph ? (
          <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-3">
            <RefreshCw className="h-6 w-6 animate-spin text-amber-400" />
            <div className="font-mono text-xs text-slate-400">
              Loading macro factory logistics graph...
            </div>
          </div>
        ) : error ? (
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
        ) : flowNodes.length === 0 ? (
          <div className="cad-grid-bg flex h-full w-full flex-col items-center justify-center gap-2 p-6 text-center">
            <GitFork className="h-7 w-7 text-slate-500" />
            <div className="text-sm font-medium text-slate-200">
              No inter-factory logistics routes found
            </div>
            <p className="max-w-md font-mono text-xs text-slate-400">
              {planOnly
                ? 'No routes connect factories in the active plan. Switch the top-bar scope to Active or All, or link factories to your plan.'
                : 'Try switching the top-bar scope to All or rescanning the latest save snapshot.'}
            </p>
          </div>
        ) : (
          <div className="relative min-w-0 flex-1">
            {nodesState.nodes.length > 0 && (
              <ReactFlow
                key={nodesState.key}
                nodes={nodesState.nodes}
                edges={flowEdges}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}
                onInit={setRfInstance}
                onNodesChange={handleNodesChange}
                onNodeDragStop={handleNodeDragStop}
                onNodeClick={(_, node) => {
                  setSelectedEdgeId(null);
                  setSelectedNodeId((prev) => (prev === node.id ? null : node.id));
                }}
                onEdgeClick={(_, edge) => {
                  const payload = edge.data?.edge;
                  if (payload) handleEdgeClick(payload);
                }}
                onPaneClick={() => {
                  setSelectedNodeId(null);
                  setSelectedEdgeId(null);
                }}
                nodesDraggable
                nodesConnectable={false}
                fitView
                fitViewOptions={{ padding: 0.18 }}
                minZoom={0.18}
                maxZoom={2.2}
                proOptions={{ hideAttribution: true }}
                colorMode="dark"
              >
                <Background variant={BackgroundVariant.Dots} gap={24} size={1} color="#1d2b42" />
                <Controls className="!border-[#1e2a3d] !bg-[#0e141f] !text-slate-200" />
                <MiniMap
                  className="!border-[#1e2a3d] !bg-[#0b1019]"
                  maskColor="rgba(7, 11, 17, 0.72)"
                  nodeColor={(n) => {
                    const d = n.data as MacroNodeData | undefined;
                    return getHealthStyle(d?.node.health_status).hex;
                  }}
                />
              </ReactFlow>
            )}

            {/* Bottom-Left Utilization Legend */}
            <div className="cad-panel pointer-events-none absolute bottom-4 left-4 z-10 rounded-lg px-3 py-2 font-mono text-[10px] shadow-xl">
              <div className="mb-1 uppercase tracking-wider text-slate-400">
                Route Utilization
              </div>
              <div className="flex items-center gap-3 text-slate-200">
                <span className="flex items-center gap-1">
                  <span className="h-2 w-4 rounded bg-emerald-500" />
                  &lt;60% Healthy
                </span>
                <span className="flex items-center gap-1">
                  <span className="h-2 w-4 rounded bg-amber-500" />
                  60-84% High
                </span>
                <span className="flex items-center gap-1">
                  <span className="h-2 w-4 rounded bg-rose-500" />
                  &gt;=85% Bottleneck
                </span>
              </div>
            </div>
          </div>
        )}

        {/* Right Detail Side Panel for Selected Factory Node or Logistics Edge */}
        {(selectedNode || selectedEdge) && (
          <aside className="cad-panel flex h-full w-80 shrink-0 flex-col border-l border-[#1e2a3d] bg-[#0b1019]/95">
            {selectedNode && (
              <>
                <div className="flex items-start justify-between gap-2 border-b border-[#1e2a3d] px-4 py-3">
                  <div className="min-w-0">
                    <div className="font-mono text-[10px] uppercase tracking-wider text-sky-400">
                      {selectedNode.kind.replace(/_/g, ' ')}
                    </div>
                    <h3 className="truncate text-sm font-semibold text-slate-100">
                      {selectedNode.label}
                    </h3>
                  </div>
                  <button
                    type="button"
                    onClick={() => setSelectedNodeId(null)}
                    className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
                    aria-label="Close node inspector"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>

                <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
                  <div className="flex items-center gap-2">
                    <HealthBadge status={selectedNode.health_status} />
                    {selectedNode.is_legacy && <LegacyBadge />}
                  </div>

                  <div className="grid grid-cols-2 gap-2 font-mono">
                    <div className="cad-surface rounded p-2.5">
                      <div className="text-[10px] uppercase text-slate-400">Machines</div>
                      <div className="cad-num mt-0.5 text-sm font-semibold text-slate-100">
                        {selectedNode.machine_count}
                      </div>
                    </div>
                    <div className="cad-surface rounded p-2.5">
                      <div className="text-[10px] uppercase text-slate-400">Power</div>
                      <div className="cad-num mt-0.5 text-sm font-semibold text-sky-300">
                        {formatMw(selectedNode.power_mw)}
                      </div>
                    </div>
                    <div className="cad-surface rounded p-2.5">
                      <div className="text-[10px] uppercase text-slate-400">Efficiency</div>
                      <div className="cad-num mt-0.5 text-sm font-semibold text-emerald-300">
                        {factoriesById.has(selectedNode.id)
                          ? `${formatNumber(factoriesById.get(selectedNode.id)!.avg_efficiency, 1)}%`
                          : 'n/a'}
                      </div>
                    </div>
                    <div className="cad-surface rounded p-2.5">
                      <div className="text-[10px] uppercase text-slate-400">World Coords</div>
                      <div className="cad-num mt-0.5 text-[11px] font-semibold text-slate-200">
                        {Math.round(selectedNode.pos_m.x)}, {Math.round(selectedNode.pos_m.y)}m
                      </div>
                    </div>
                  </div>

                  <div className="flex flex-col gap-2">
                    <button
                      type="button"
                      onClick={() => jumpToMap(selectedNode)}
                      className="flex w-full items-center justify-center gap-2 rounded border border-sky-500/45 bg-sky-500/15 px-3 py-2 font-mono text-xs text-sky-200 hover:bg-sky-500/25"
                    >
                      <MapPin className="h-3.5 w-3.5" />
                      Jump to Spatial Map
                    </button>
                    {selectedNode.kind === 'factory' && (
                      <button
                        type="button"
                        onClick={() => openFactory3D(selectedNode.id, '3d')}
                        className="flex w-full items-center justify-center gap-2 rounded border border-amber-500/45 bg-amber-500/15 px-3 py-2 font-mono text-xs text-amber-200 hover:bg-amber-500/25"
                      >
                        <Box className="h-3.5 w-3.5" />
                        Open 3D Factory Deep-Dive
                      </button>
                    )}
                  </div>

                  {selectedNodeEdges.incoming.length > 0 && (
                    <div>
                      <div className="mb-1.5 font-mono text-[10px] uppercase text-slate-400">
                        Inbound Logistics ({selectedNodeEdges.incoming.length})
                      </div>
                      <div className="space-y-1.5">
                        {selectedNodeEdges.incoming.map((e) => (
                          <button
                            key={e.id}
                            type="button"
                            onClick={() => handleEdgeClick(e)}
                            className="cad-surface w-full rounded p-2 text-left hover:border-amber-400/50"
                          >
                            <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                              <span className="truncate text-slate-100">{e.item_name}</span>
                              <span className="cad-num shrink-0 text-sky-300">
                                {formatRate(e.rate_per_min, e.unit)}
                              </span>
                            </div>
                            <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400">
                              From: {nodeLabelById.get(e.source) ?? e.source}
                            </div>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {selectedNodeEdges.outgoing.length > 0 && (
                    <div>
                      <div className="mb-1.5 font-mono text-[10px] uppercase text-slate-400">
                        Outbound Logistics ({selectedNodeEdges.outgoing.length})
                      </div>
                      <div className="space-y-1.5">
                        {selectedNodeEdges.outgoing.map((e) => (
                          <button
                            key={e.id}
                            type="button"
                            onClick={() => handleEdgeClick(e)}
                            className="cad-surface w-full rounded p-2 text-left hover:border-amber-400/50"
                          >
                            <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
                              <span className="truncate text-slate-100">{e.item_name}</span>
                              <span className="cad-num shrink-0 text-emerald-300">
                                {formatRate(e.rate_per_min, e.unit)}
                              </span>
                            </div>
                            <div className="mt-0.5 truncate font-mono text-[10px] text-slate-400">
                              To: {nodeLabelById.get(e.target) ?? e.target}
                            </div>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </>
            )}

            {selectedEdge && (
              <>
                <div className="flex items-start justify-between gap-2 border-b border-[#1e2a3d] px-4 py-3">
                  <div className="min-w-0">
                    <div className="font-mono text-[10px] uppercase tracking-wider text-amber-400">
                      {selectedEdge.transport_mode} Route
                    </div>
                    <h3 className="truncate text-sm font-semibold text-slate-100">
                      {selectedEdge.train_name ?? selectedEdge.item_name}
                    </h3>
                  </div>
                  <button
                    type="button"
                    onClick={() => setSelectedEdgeId(null)}
                    className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
                    aria-label="Close route inspector"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>

                <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
                  <div className="cad-surface space-y-2 rounded p-3">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <span
                          className="h-3 w-3 rounded-full"
                          style={{ backgroundColor: selectedEdge.color || '#94a3b8' }}
                        />
                        <span className="font-semibold text-slate-100">
                          {selectedEdge.item_name}
                        </span>
                      </div>
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                          getUtilizationColor(selectedEdge.utilization_pct).badgeClass
                        }`}
                      >
                        {formatNumber(selectedEdge.utilization_pct, 1)}% util
                      </span>
                    </div>

                    <div className="space-y-1 font-mono text-[10px] text-slate-400">
                      <div>
                        Source:{' '}
                        <span className="text-slate-200">
                          {nodeLabelById.get(selectedEdge.source) ?? selectedEdge.source}
                        </span>
                      </div>
                      <div>
                        Target:{' '}
                        <span className="text-slate-200">
                          {nodeLabelById.get(selectedEdge.target) ?? selectedEdge.target}
                        </span>
                      </div>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-2 font-mono">
                    <div className="cad-surface rounded p-2.5">
                      <div className="text-[10px] uppercase text-slate-400">Active Rate</div>
                      <div className="cad-num mt-0.5 text-sm font-semibold text-emerald-300">
                        {formatRate(selectedEdge.rate_per_min, selectedEdge.unit)}
                      </div>
                    </div>
                    <div className="cad-surface rounded p-2.5">
                      <div className="text-[10px] uppercase text-slate-400">Capacity</div>
                      <div className="cad-num mt-0.5 text-sm font-semibold text-sky-300">
                        {formatRate(selectedEdge.capacity_per_min, selectedEdge.unit)}
                      </div>
                    </div>
                  </div>

                  {selectedEdge.transport_mode === 'train' && (
                    <button
                      type="button"
                      onClick={() => jumpToTrains(selectedEdge)}
                      className="flex w-full items-center justify-center gap-2 rounded border border-amber-500/45 bg-amber-500/15 px-3 py-2 font-mono text-xs text-amber-200 hover:bg-amber-500/25"
                    >
                      <TrainFront className="h-4 w-4" />
                      Inspect in Trains View
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() =>
                      setMacroItemFilter(
                        macroItemFilter === selectedEdge.item_class
                          ? null
                          : selectedEdge.item_class,
                      )
                    }
                    className="flex w-full items-center justify-center gap-2 rounded border border-[#1e2a3d] bg-[#121a28] px-3 py-2 font-mono text-xs text-slate-200 hover:border-sky-500/50"
                  >
                    <Filter className="h-3.5 w-3.5" />
                    {macroItemFilter === selectedEdge.item_class
                      ? 'Clear Item Filter'
                      : `Filter Graph by ${selectedEdge.item_name}`}
                  </button>
                </div>
              </>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}

export default MacroLogisticsView;
