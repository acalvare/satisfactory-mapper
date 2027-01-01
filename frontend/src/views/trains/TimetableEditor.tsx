import { useEffect, useMemo, useRef, useState } from 'react';
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useSensor,
  useSensors,
  type DragEndEvent,
} from '@dnd-kit/core';
import {
  SortableContext,
  arrayMove,
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import {
  AlertTriangle,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  Factory,
  GripVertical,
  Loader2,
  Package,
  Plus,
  RotateCcw,
  Route,
  Search,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import {
  api,
  type OptimizeLoopResponse,
  type StationDetail,
  type TimetableStopDetailWithStation,
  type TimetableStopInput,
  type TrainDetail,
  type TrainSummary,
  type Vec2M,
} from '../../api/client';
import { useAppStore } from '../../store';
import { formatNumber } from '../../components/telemetry';
import {
  StationPill,
  getStationBayStrip,
  getStationConciseLabel,
  getStationRawName,
  type StationPillData,
} from '../../components/StationPill';
import {
  FG_NONE_DESCRIPTOR,
  MAX_TIMETABLE_STOPS,
  classifyFilterList,
  formatDistanceKm,
  isNoneDescriptor,
  shortItemLabel,
  type CatalogItemOption,
  type DockingRuleSetSchema,
  type TimetableStopDetail,
} from './trainUtils';

interface DraftStop extends TimetableStopDetailWithStation {
  uid: string;
}

function normalizeItemClassKey(raw: string | null | undefined): string {
  if (!raw) return '';
  const trimmed = raw.trim();
  const tail = trimmed.includes('.') ? trimmed.split('.').pop() ?? trimmed : trimmed;
  return tail.toLowerCase();
}

interface StationStopPickerProps {
  stations: StationDetail[];
  trainCargoItemKeys: Set<string>;
  selectedStationId?: string;
  triggerLabel: string;
  triggerVariant?: 'add' | 'swap';
  disabled?: boolean;
  onSelect: (station: StationDetail) => void;
}

function StationStopPicker({
  stations,
  trainCargoItemKeys,
  selectedStationId,
  triggerLabel,
  triggerVariant = 'add',
  disabled = false,
  onSelect,
}: StationStopPickerProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    window.setTimeout(() => inputRef.current?.focus(), 20);
    const onMouseDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onMouseDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const { matchingCargo, factoryGroups, unassigned } = useMemo(() => {
    const q = query.trim().toLowerCase();
    const matched: Array<{ station: StationDetail; matchedItems: string[] }> = [];
    const byFactory = new Map<string, { factoryName: string; stations: StationDetail[] }>();
    const ungrouped: StationDetail[] = [];

    for (const st of stations) {
      const bays = getStationBayStrip(st);
      const rawName = getStationRawName(st);
      const concise = getStationConciseLabel(st);
      const parentName = st.parent_factory_name ?? '';
      const bayNames = bays.map((b) => b.item_name ?? '').filter(Boolean);
      const bayClasses = bays.map((b) => b.item_class ?? '').filter(Boolean);

      if (q) {
        const hay = [rawName, concise, parentName, st.station_id, ...bayNames, ...bayClasses]
          .join(' ')
          .toLowerCase();
        if (!hay.includes(q)) continue;
      }

      if (trainCargoItemKeys.size > 0) {
        const hits: string[] = [];
        for (const bay of bays) {
          if (!bay.item_class) continue;
          const fullKey = bay.item_class.toLowerCase();
          const normKey = normalizeItemClassKey(bay.item_class);
          if (trainCargoItemKeys.has(fullKey) || trainCargoItemKeys.has(normKey)) {
            const label = bay.item_name ?? bay.item_class;
            if (!hits.includes(label)) hits.push(label);
          }
        }
        if (hits.length > 0) {
          matched.push({ station: st, matchedItems: hits });
        }
      }

      if (parentName) {
        const key = st.parent_factory_id ?? parentName;
        const bucket = byFactory.get(key);
        if (bucket) {
          bucket.stations.push(st);
        } else {
          byFactory.set(key, { factoryName: parentName, stations: [st] });
        }
      } else {
        ungrouped.push(st);
      }
    }

    const groups = Array.from(byFactory.values())
      .map((g) => ({
        ...g,
        stations: [...g.stations].sort((a, b) =>
          getStationRawName(a).localeCompare(getStationRawName(b)),
        ),
      }))
      .sort((a, b) => a.factoryName.localeCompare(b.factoryName));

    ungrouped.sort((a, b) => getStationRawName(a).localeCompare(getStationRawName(b)));
    matched.sort((a, b) =>
      (a.station.parent_factory_name ?? getStationRawName(a.station)).localeCompare(
        b.station.parent_factory_name ?? getStationRawName(b.station),
      ),
    );

    return {
      matchingCargo: matched,
      factoryGroups: groups,
      unassigned: ungrouped,
    };
  }, [stations, trainCargoItemKeys, query]);

  const handlePick = (st: StationDetail) => {
    onSelect(st);
    setOpen(false);
    setQuery('');
  };

  return (
    <div ref={rootRef} className="relative inline-block">
      {triggerVariant === 'add' ? (
        <button
          type="button"
          disabled={disabled}
          onClick={() => setOpen((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded border border-sky-500/45 bg-sky-500/15 px-3 py-1.5 font-mono text-xs font-medium text-sky-200 transition hover:bg-sky-500/25 disabled:cursor-not-allowed disabled:opacity-40"
        >
          <Plus className="h-3.5 w-3.5" />
          <span>{triggerLabel}</span>
          <ChevronDown className="h-3.5 w-3.5 opacity-75" />
        </button>
      ) : (
        <button
          type="button"
          disabled={disabled}
          onClick={() => setOpen((v) => !v)}
          className="inline-flex items-center gap-1 rounded border border-[#243349] bg-[#0e141f] px-2 py-0.5 font-mono text-[10px] text-slate-300 transition hover:border-amber-500/50 hover:text-amber-200 disabled:opacity-40"
          title="Change stop station"
        >
          <span>{triggerLabel}</span>
          <ChevronDown className="h-3 w-3" />
        </button>
      )}

      {open && (
        <div
          className={`cad-panel absolute z-50 mt-1.5 w-[440px] max-w-[90vw] overflow-hidden rounded-lg border border-[#2c3e59] shadow-2xl ${
            triggerVariant === 'swap' ? 'left-0' : 'left-0'
          }`}
        >
          <div className="border-b border-[#1e2a3d] bg-[#0b1019] p-2.5">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
              <input
                ref={inputRef}
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search factory, concise label, bay item, or raw station name..."
                className="w-full rounded border border-[#243349] bg-[#080c12] py-1.5 pl-8 pr-7 text-xs text-slate-100 placeholder-slate-500 focus:border-sky-400 focus:outline-none"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => setQuery('')}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>

          <div className="max-h-80 space-y-2.5 overflow-y-auto bg-[#080d15] p-2.5">
            {/* Top section: Matching This Train's Cargo */}
            {matchingCargo.length > 0 && (
              <div className="space-y-1 rounded border border-emerald-500/30 bg-emerald-500/5 p-2">
                <div className="flex items-center justify-between gap-2 px-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-emerald-300">
                  <span className="inline-flex items-center gap-1.5">
                    <Package className="h-3 w-3" />
                    Matching This Train&apos;s Cargo
                  </span>
                  <span className="cad-num text-emerald-200/80">{matchingCargo.length}</span>
                </div>
                <div className="space-y-1">
                  {matchingCargo.map(({ station: st, matchedItems }) => {
                    const isCurrent = st.station_id === selectedStationId;
                    return (
                      <button
                        key={`cargo-${st.station_id}`}
                        type="button"
                        onClick={() => handlePick(st)}
                        className={`flex w-full items-center justify-between gap-2 rounded border px-2 py-1.5 text-left transition ${
                          isCurrent
                            ? 'border-amber-400/60 bg-amber-500/15'
                            : 'border-emerald-500/20 bg-[#0c1420] hover:border-emerald-400/50 hover:bg-[#121f31]'
                        }`}
                      >
                        <div className="min-w-0 flex-1">
                          <StationPill station={st} size="sm" disableFactoryJump showRawSubtitle />
                        </div>
                        <span className="shrink-0 rounded border border-emerald-500/35 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[9px] text-emerald-200">
                          {matchedItems.slice(0, 2).join(', ')}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Grouped by Parent Factory */}
            {factoryGroups.map((group) => (
              <div key={group.factoryName} className="space-y-1">
                <div className="flex items-center gap-1.5 px-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-amber-300/90">
                  <Factory className="h-3 w-3" />
                  <span className="truncate">{group.factoryName}</span>
                  <span className="cad-num text-slate-400">({group.stations.length})</span>
                </div>
                <div className="space-y-1">
                  {group.stations.map((st) => {
                    const isCurrent = st.station_id === selectedStationId;
                    return (
                      <button
                        key={`grp-${st.station_id}`}
                        type="button"
                        onClick={() => handlePick(st)}
                        className={`flex w-full items-center justify-between gap-2 rounded border px-2 py-1.5 text-left transition ${
                          isCurrent
                            ? 'border-amber-400/60 bg-amber-500/15'
                            : 'border-[#1a2538] bg-[#0b111c] hover:border-sky-500/45 hover:bg-[#121d2f]'
                        }`}
                      >
                        <div className="min-w-0 flex-1">
                          <StationPill station={st} size="sm" disableFactoryJump showRawSubtitle />
                        </div>
                        <span className="cad-num shrink-0 font-mono text-[9px] text-slate-500">
                          {st.platforms?.length ?? 0}b
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}

            {/* Unassigned Stations */}
            {unassigned.length > 0 && (
              <div className="space-y-1">
                <div className="flex items-center gap-1.5 px-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  <span>Unassigned Stations</span>
                  <span className="cad-num text-slate-500">({unassigned.length})</span>
                </div>
                <div className="space-y-1">
                  {unassigned.map((st) => {
                    const isCurrent = st.station_id === selectedStationId;
                    return (
                      <button
                        key={`unassigned-${st.station_id}`}
                        type="button"
                        onClick={() => handlePick(st)}
                        className={`flex w-full items-center justify-between gap-2 rounded border px-2 py-1.5 text-left transition ${
                          isCurrent
                            ? 'border-amber-400/60 bg-amber-500/15'
                            : 'border-[#1a2538] bg-[#0b111c] hover:border-sky-500/45 hover:bg-[#121d2f]'
                        }`}
                      >
                        <div className="min-w-0 flex-1">
                          <StationPill station={st} size="sm" disableFactoryJump showRawSubtitle />
                        </div>
                        <span className="cad-num shrink-0 font-mono text-[9px] text-slate-500">
                          {st.platforms?.length ?? 0}b
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {matchingCargo.length === 0 && factoryGroups.length === 0 && unassigned.length === 0 && (
              <div className="py-6 text-center font-mono text-xs text-slate-500">
                No stations match "{query}".
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

interface TimetableEditorProps {
  snapshotId: number;
  train: TrainDetail;
  allTrains: TrainSummary[];
  stations: StationDetail[];
  catalogItems: CatalogItemOption[];
  focusOptimizerNonce?: number;
}

function makeDefaultRuleSet(): DockingRuleSetSchema {
  return {
    docking_definition: 'TDD_LoadUnloadOnce',
    dock_for_duration: 15.0,
    is_duration_and_rule: false,
    ignore_if_blocked_by_filters: false,
    load_filter_descriptors: [],
    unload_filter_descriptors: [FG_NONE_DESCRIPTOR],
  };
}

function cloneStopsWithUid(
  stops: TimetableStopDetail[],
  counterRef: { current: number },
): DraftStop[] {
  return stops.map((s) => {
    counterRef.current += 1;
    return {
      ...s,
      docking_rule_set: {
        docking_definition: s.docking_rule_set.docking_definition,
        dock_for_duration: s.docking_rule_set.dock_for_duration,
        is_duration_and_rule: s.docking_rule_set.is_duration_and_rule,
        ignore_if_blocked_by_filters: s.docking_rule_set.ignore_if_blocked_by_filters,
        load_filter_descriptors: [...(s.docking_rule_set.load_filter_descriptors ?? [])],
        unload_filter_descriptors: [...(s.docking_rule_set.unload_filter_descriptors ?? [])],
      },
      uid: `stop-${counterRef.current}`,
    };
  });
}

function stripUidsAndReindex(drafts: DraftStop[]): TimetableStopDetail[] {
  return drafts.map(({ uid: _uid, ...rest }, idx) => ({
    ...rest,
    stop_index: idx,
  }));
}

function normalizeProposalStops(
  stops: TimetableStopInput[],
  stationsById: Map<string, StationDetail>,
): TimetableStopDetail[] {
  return stops.map((s, idx) => {
    const st = stationsById.get(s.station_id);
    const rule = s.docking_rule_set ?? makeDefaultRuleSet();
    return {
      stop_index: idx,
      station_id: s.station_id,
      station_identifier_path: s.station_identifier_path || st?.identifier_path || '',
      station_name: s.station_name || st?.name || s.station_id,
      is_current_stop: Boolean(s.is_current_stop),
      docking_rule_set: {
        docking_definition: rule.docking_definition ?? 'TDD_LoadUnloadOnce',
        dock_for_duration:
          typeof rule.dock_for_duration === 'number' ? rule.dock_for_duration : 15.0,
        is_duration_and_rule: Boolean(rule.is_duration_and_rule),
        ignore_if_blocked_by_filters: Boolean(rule.ignore_if_blocked_by_filters),
        load_filter_descriptors: [...(rule.load_filter_descriptors ?? [])],
        unload_filter_descriptors: [...(rule.unload_filter_descriptors ?? [])],
      },
      distance_to_next_m: s.distance_to_next_m ?? null,
      reachable_from_prev: s.reachable_from_prev ?? true,
      raw_name: s.raw_name || st?.raw_name || st?.name || s.station_name || s.station_id,
      concise_label:
        s.concise_label || st?.concise_label || st?.name || s.station_name || s.station_id,
      physical_direction: s.physical_direction ?? st?.physical_direction ?? 'empty',
      direction_mismatch: Boolean(s.direction_mismatch ?? st?.direction_mismatch),
      parent_factory_id: s.parent_factory_id ?? st?.parent_factory_id ?? null,
      parent_factory_name: s.parent_factory_name ?? st?.parent_factory_name ?? null,
      station_override_active: Boolean(
        s.station_override_active ?? st?.station_override_active,
      ),
      bay_strip: s.bay_strip ?? st?.bay_strip,
      visiting_trains: s.visiting_trains ?? st?.visiting_trains,
    };
  });
}

interface FilterChipEditorProps {
  label: string;
  tone: 'load' | 'unload';
  descriptors: string[];
  catalogItems: CatalogItemOption[];
  itemLookup: Map<string, CatalogItemOption>;
  onChange: (next: string[]) => void;
}

function FilterChipEditor({
  label,
  tone,
  descriptors,
  catalogItems,
  itemLookup,
  onChange,
}: FilterChipEditorProps) {
  const [pickerOpen, setPickerOpen] = useState(false);
  const [query, setQuery] = useState('');

  const mode = classifyFilterList(descriptors);

  const filteredCatalog = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = q
      ? catalogItems.filter(
          (item) =>
            item.display_name.toLowerCase().includes(q) ||
            item.item_class.toLowerCase().includes(q),
        )
      : catalogItems;
    return list.slice(0, 40);
  }, [catalogItems, query]);

  const setAll = () => {
    onChange([]);
    setPickerOpen(false);
  };

  const setNone = () => {
    onChange([FG_NONE_DESCRIPTOR]);
    setPickerOpen(false);
  };

  const addItem = (itemClass: string) => {
    const cleaned = descriptors.filter((d) => !isNoneDescriptor(d));
    if (!cleaned.includes(itemClass)) {
      onChange([...cleaned, itemClass]);
    }
    setQuery('');
  };

  const removeItem = (itemClass: string) => {
    const next = descriptors.filter((d) => d !== itemClass);
    onChange(next);
  };

  const toneBorder =
    tone === 'load'
      ? 'border-emerald-500/30 bg-emerald-500/5'
      : 'border-amber-500/30 bg-amber-500/5';
  const toneTitle = tone === 'load' ? 'text-emerald-300' : 'text-amber-300';

  return (
    <div className={`rounded border p-2 ${toneBorder}`}>
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
        <span className={`font-mono text-[10px] font-semibold uppercase tracking-wider ${toneTitle}`}>
          {label} Filter
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={setAll}
            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] transition ${
              mode === 'all'
                ? 'border-sky-400/60 bg-sky-500/20 text-sky-200'
                : 'border-[#1e2a3d] bg-[#0b1019] text-slate-400 hover:text-slate-200'
            }`}
            title="Empty filter array in Satisfactory allows all items."
          >
            All (*)
          </button>
          <button
            type="button"
            onClick={setNone}
            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] transition ${
              mode === 'none'
                ? 'border-rose-400/60 bg-rose-500/20 text-rose-200'
                : 'border-[#1e2a3d] bg-[#0b1019] text-slate-400 hover:text-slate-200'
            }`}
            title="Sets FGNoneDescriptor to explicitly block transfer."
          >
            None (FGNone)
          </button>
          <button
            type="button"
            onClick={() => setPickerOpen((v) => !v)}
            className="inline-flex items-center gap-1 rounded border border-[#2c3e59] bg-[#0e141f] px-1.5 py-0.5 font-mono text-[10px] text-slate-200 hover:border-amber-500/50 hover:text-amber-200"
          >
            <Plus className="h-2.5 w-2.5" />
            Item
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-1">
        {mode === 'all' && (
          <span className="rounded border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 font-mono text-[11px] text-sky-200">
            All Items (*)
          </span>
        )}
        {mode === 'none' && (
          <span className="rounded border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 font-mono text-[11px] text-rose-200">
            None (FGNoneDescriptor)
          </span>
        )}
        {mode === 'specific' &&
          descriptors.map((desc) => (
            <span
              key={desc}
              className="inline-flex items-center gap-1 rounded border border-slate-600/60 bg-[#0b1019] px-2 py-0.5 font-mono text-[11px] text-slate-100"
              title={desc}
            >
              <span>{shortItemLabel(desc, itemLookup)}</span>
              <button
                type="button"
                onClick={() => removeItem(desc)}
                className="text-slate-400 hover:text-rose-300"
                aria-label={`Remove ${desc}`}
              >
                <X className="h-3 w-3" />
              </button>
            </span>
          ))}
      </div>

      {pickerOpen && (
        <div className="mt-2 rounded border border-[#2c3e59] bg-[#0a0f18] p-2 shadow-lg">
          <div className="relative mb-2">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search 1.2.6 item name or Desc_* class..."
              className="w-full rounded border border-[#1e2a3d] bg-[#0e141f] py-1 pl-7 pr-2 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-amber-500/50 focus:outline-none"
            />
          </div>
          <div className="max-h-36 space-y-0.5 overflow-y-auto">
            {filteredCatalog.map((item) => {
              const selected = descriptors.includes(item.item_class);
              return (
                <button
                  key={item.item_class}
                  type="button"
                  onClick={() => addItem(item.item_class)}
                  className={`flex w-full items-center justify-between rounded px-2 py-1 text-left text-xs transition ${
                    selected
                      ? 'bg-emerald-500/15 text-emerald-200'
                      : 'text-slate-300 hover:bg-slate-800/70'
                  }`}
                >
                  <span className="truncate">{item.display_name}</span>
                  <span className="ml-2 shrink-0 font-mono text-[10px] text-slate-500">
                    {item.item_class}
                  </span>
                </button>
              );
            })}
            {filteredCatalog.length === 0 && (
              <div className="px-2 py-1.5 font-mono text-[11px] text-slate-500">
                No catalog matches. Enter a custom Desc_* class below.
              </div>
            )}
          </div>
          {query.trim().length > 0 && (
            <div className="mt-1.5 flex items-center justify-between border-t border-[#1e2a3d] pt-1.5">
              <button
                type="button"
                onClick={() => addItem(query.trim())}
                className="font-mono text-[10px] text-amber-300 hover:underline"
              >
                + Add raw descriptor "{query.trim()}"
              </button>
              <button
                type="button"
                onClick={() => setPickerOpen(false)}
                className="font-mono text-[10px] text-slate-400 hover:text-slate-200"
              >
                Close
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

interface SortableStopCardProps {
  stop: DraftStop;
  index: number;
  stations: StationDetail[];
  stationsById: Map<string, StationDetail>;
  trainCargoItemKeys: Set<string>;
  catalogItems: CatalogItemOption[];
  itemLookup: Map<string, CatalogItemOption>;
  onUpdate: (uid: string, updater: (prev: DraftStop) => DraftStop) => void;
  onRemove: (uid: string) => void;
}

function SortableStopCard({
  stop,
  index,
  stations,
  stationsById,
  trainCargoItemKeys,
  catalogItems,
  itemLookup,
  onUpdate,
  onRemove,
}: SortableStopCardProps) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: stop.uid,
  });

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
  };

  const rule = stop.docking_rule_set;
  const resolvedStation: StationPillData = stationsById.get(stop.station_id) ?? stop;

  const updateRule = (patch: Partial<DockingRuleSetSchema>) => {
    onUpdate(stop.uid, (prev) => ({
      ...prev,
      docking_rule_set: {
        ...prev.docking_rule_set,
        ...patch,
      },
    }));
  };

  const handleStationSelect = (st: StationDetail) => {
    onUpdate(stop.uid, (prev) => ({
      ...prev,
      station_id: st.station_id,
      station_identifier_path: st.identifier_path,
      station_name: st.name,
      raw_name: st.raw_name,
      concise_label: st.concise_label,
      physical_direction: st.physical_direction,
      direction_mismatch: st.direction_mismatch,
      parent_factory_id: st.parent_factory_id,
      parent_factory_name: st.parent_factory_name,
      station_override_active: Boolean(st.station_override_active),
      bay_strip: st.bay_strip,
    }));
  };

  return (
    <div
      ref={setNodeRef}
      style={style}
      className={`rounded border transition ${
        isDragging
          ? 'z-30 border-amber-400/70 bg-[#152033] shadow-xl'
          : 'border-[#1e2a3d] bg-[#0d1420]'
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1e2a3d] bg-[#0b1019] px-3 py-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <button
            type="button"
            className="cursor-grab touch-none rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100 active:cursor-grabbing"
            aria-label={`Drag stop ${index + 1}`}
            {...attributes}
            {...listeners}
          >
            <GripVertical className="h-4 w-4" />
          </button>
          <span className="cad-num flex h-5 w-6 shrink-0 items-center justify-center rounded bg-slate-800 text-[11px] font-semibold text-amber-300">
            {index + 1}
          </span>
          <div className="min-w-0 flex-1">
            <StationPill station={resolvedStation} size="sm" />
          </div>
          <StationStopPicker
            stations={stations}
            trainCargoItemKeys={trainCargoItemKeys}
            selectedStationId={stop.station_id}
            triggerLabel="Change"
            triggerVariant="swap"
            onSelect={handleStationSelect}
          />
          {stop.is_current_stop && (
            <span className="shrink-0 rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 font-mono text-[10px] uppercase text-cyan-300">
              Current Target
            </span>
          )}
          {!stop.reachable_from_prev && (
            <span
              className="shrink-0 rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] uppercase text-rose-300"
              title="Directed rail path from previous stop could not be resolved."
            >
              Unreachable
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          {stop.distance_to_next_m !== null && stop.distance_to_next_m !== undefined && (
            <span className="cad-num text-[11px] text-slate-400" title="Directed track distance to next stop">
              Next: {formatDistanceKm(stop.distance_to_next_m)}
            </span>
          )}
          <button
            type="button"
            onClick={() => onRemove(stop.uid)}
            className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
            title="Remove stop"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <div className="space-y-2.5 p-3">
        <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
          <FilterChipEditor
            label="Load"
            tone="load"
            descriptors={rule.load_filter_descriptors ?? []}
            catalogItems={catalogItems}
            itemLookup={itemLookup}
            onChange={(next) => updateRule({ load_filter_descriptors: next })}
          />
          <FilterChipEditor
            label="Unload"
            tone="unload"
            descriptors={rule.unload_filter_descriptors ?? []}
            catalogItems={catalogItems}
            itemLookup={itemLookup}
            onChange={(next) => updateRule({ unload_filter_descriptors: next })}
          />
        </div>

        <div className="flex flex-wrap items-center gap-3 rounded border border-[#1a2538] bg-[#0a1019] px-2.5 py-2 text-xs">
          <div className="flex items-center gap-1.5">
            <span className="font-mono text-[10px] uppercase text-slate-400">Wait Rule:</span>
            <select
              value={rule.docking_definition}
              onChange={(e) =>
                updateRule({
                  docking_definition: e.target.value as DockingRuleSetSchema['docking_definition'],
                })
              }
              className="rounded border border-[#1e2a3d] bg-[#0e141f] px-2 py-1 font-mono text-[11px] text-slate-200 focus:border-amber-500/50 focus:outline-none"
            >
              <option value="TDD_LoadUnloadOnce">Load / Unload Once</option>
              <option value="TDD_FullyLoadUnload">Fully Load / Unload</option>
            </select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="font-mono text-[10px] uppercase text-slate-400">Duration:</span>
            <input
              type="number"
              min={0}
              step={1}
              value={rule.dock_for_duration}
              onChange={(e) => {
                const parsed = Number.parseFloat(e.target.value);
                updateRule({ dock_for_duration: Number.isNaN(parsed) ? 0 : Math.max(0, parsed) });
              }}
              className="cad-num w-16 rounded border border-[#1e2a3d] bg-[#0e141f] px-2 py-1 text-[11px] text-slate-100 focus:border-amber-500/50 focus:outline-none"
            />
            <span className="font-mono text-[10px] text-slate-500">sec</span>
          </div>

          <div className="flex items-center gap-1 rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[10px]">
            <button
              type="button"
              onClick={() => updateRule({ is_duration_and_rule: false })}
              className={`rounded px-2 py-0.5 transition ${
                !rule.is_duration_and_rule
                  ? 'bg-amber-500/20 text-amber-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
              title="Depart when either docking rule OR duration timer completes."
            >
              OR
            </button>
            <button
              type="button"
              onClick={() => updateRule({ is_duration_and_rule: true })}
              className={`rounded px-2 py-0.5 transition ${
                rule.is_duration_and_rule
                  ? 'bg-amber-500/20 text-amber-300'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
              title="Depart only after both docking rule AND duration timer complete."
            >
              AND
            </button>
          </div>

          <label
            className="flex cursor-pointer items-center gap-1.5 font-mono text-[11px] text-slate-300"
            title="UE5 property: IgnoreFullLoadUnloadIfTransferBlockedByFilters"
          >
            <input
              type="checkbox"
              checked={rule.ignore_if_blocked_by_filters}
              onChange={(e) => updateRule({ ignore_if_blocked_by_filters: e.target.checked })}
              className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-900 accent-amber-500"
            />
            <span>Ignore if blocked by filters</span>
          </label>
        </div>
      </div>
    </div>
  );
}

function MiniRouteComparisonSvg({
  before,
  after,
}: {
  before: Vec2M[];
  after: Vec2M[];
}) {
  const allPts = [...before, ...after];
  if (allPts.length < 2) {
    return (
      <div className="flex h-36 items-center justify-center rounded border border-[#1e2a3d] bg-[#080c12] font-mono text-[11px] text-slate-500">
        Route geometry unavailable for mini-map preview.
      </div>
    );
  }

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const pt of allPts) {
    if (pt.x < minX) minX = pt.x;
    if (pt.x > maxX) maxX = pt.x;
    if (pt.y < minY) minY = pt.y;
    if (pt.y > maxY) maxY = pt.y;
  }

  const pad = 20;
  const width = 340;
  const height = 160;
  const spanX = Math.max(maxX - minX, 1);
  const spanY = Math.max(maxY - minY, 1);
  const scale = Math.min((width - pad * 2) / spanX, (height - pad * 2) / spanY);
  const offsetX = (width - spanX * scale) / 2;
  const offsetY = (height - spanY * scale) / 2;

  // Y-flipped north-up projection matching World Map
  const project = (pt: Vec2M) => ({
    x: offsetX + (pt.x - minX) * scale,
    y: offsetY + (maxY - pt.y) * scale,
  });

  const toPath = (pts: Vec2M[]) =>
    pts
      .map((p, idx) => {
        const proj = project(p);
        return `${idx === 0 ? 'M' : 'L'} ${proj.x.toFixed(1)} ${proj.y.toFixed(1)}`;
      })
      .join(' ');

  const beforePath = before.length >= 2 ? toPath(before) : '';
  const afterPath = after.length >= 2 ? toPath(after) : '';
  const afterProj = after.map(project);

  return (
    <div className="rounded border border-[#1e2a3d] bg-[#080c12] p-2">
      <div className="mb-1 flex items-center justify-between font-mono text-[10px] text-slate-400">
        <span>Before / After Directed Loop (North Up)</span>
        <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1 text-amber-300">
            <span className="inline-block h-0.5 w-3 border-t border-dashed border-amber-400" />
            Before
          </span>
          <span className="inline-flex items-center gap-1 text-emerald-300">
            <span className="inline-block h-0.5 w-3 bg-emerald-400" />
            After
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} className="h-36 w-full">
        {beforePath && (
          <path
            d={beforePath}
            fill="none"
            stroke="#f59e0b"
            strokeOpacity={0.55}
            strokeWidth={2}
            strokeDasharray="5 4"
          />
        )}
        {afterPath && (
          <path
            d={afterPath}
            fill="none"
            stroke="#10b981"
            strokeWidth={2.5}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        )}
        {afterProj.map((pt, idx) => (
          <circle
            key={`pt-${idx}`}
            cx={pt.x}
            cy={pt.y}
            r={idx === 0 ? 4.5 : 3}
            fill={idx === 0 ? '#38bdf8' : '#10b981'}
            stroke="#080c12"
            strokeWidth={1.2}
          />
        ))}
      </svg>
    </div>
  );
}

interface CloneTimetableModalProps {
  open: boolean;
  onClose: () => void;
  snapshotId: number;
  sourceTrain: TrainDetail;
  allTrains: TrainSummary[];
  stationsById: Map<string, StationDetail>;
  onStageClone: (targetTrainId: string) => void;
}

function CloneTimetableModal({
  open,
  onClose,
  sourceTrain,
  allTrains,
  stationsById,
  onStageClone,
}: CloneTimetableModalProps) {
  const eligibleTargets = useMemo(
    () =>
      allTrains.filter(
        (t) =>
          t.train_id !== sourceTrain.train_id &&
          t.has_timetable &&
          Boolean(t.timetable_actor_id),
      ),
    [allTrains, sourceTrain.train_id],
  );

  const ineligibleCount = useMemo(
    () =>
      allTrains.filter(
        (t) =>
          t.train_id !== sourceTrain.train_id &&
          (!t.has_timetable || !t.timetable_actor_id),
      ).length,
    [allTrains, sourceTrain.train_id],
  );

  const [selectedTargetId, setSelectedTargetId] = useState<string>('');
  const [targetDetail, setTargetDetail] = useState<TrainDetail | null>(null);
  const [loadingTarget, setLoadingTarget] = useState(false);

  useEffect(() => {
    if (!open) return;
    if (eligibleTargets.length > 0 && !eligibleTargets.some((t) => t.train_id === selectedTargetId)) {
      setSelectedTargetId(eligibleTargets[0].train_id);
    }
  }, [open, eligibleTargets, selectedTargetId]);

  useEffect(() => {
    if (!open || !selectedTargetId) {
      setTargetDetail(null);
      return;
    }
    const ctrl = new AbortController();
    setLoadingTarget(true);
    api
      .getTrainDetail(selectedTargetId, ctrl.signal)
      .then((res) => setTargetDetail(res))
      .catch(() => {
        if (!ctrl.signal.aborted) setTargetDetail(null);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoadingTarget(false);
      });
    return () => ctrl.abort();
  }, [open, selectedTargetId]);

  if (!open) return null;

  const sourceStops = sourceTrain.stops ?? [];
  const targetStops = targetDetail?.stops ?? [];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Clone Timetable Modal"
    >
      <div className="cad-panel flex max-h-[84vh] w-full max-w-3xl flex-col overflow-hidden rounded-lg shadow-2xl">
        <div className="flex items-center justify-between border-b border-[#1e2a3d] bg-[#0b1019] px-5 py-3">
          <div className="flex items-center gap-2.5">
            <Copy className="h-4 w-4 text-amber-400" />
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                Clone Timetable From "{sourceTrain.name}"
              </h3>
              <p className="font-mono text-[11px] text-slate-400">
                Only trains that already own an FGRailroadTimeTable actor can be targeted.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-[#1e2a3d] p-1 text-slate-400 hover:text-slate-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {ineligibleCount > 0 && (
            <div className="rounded border border-slate-700/70 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
              {ineligibleCount} train{ineligibleCount === 1 ? '' : 's'} without an existing timetable actor{' '}
              {ineligibleCount === 1 ? 'is' : 'are'} excluded because surgical patching only mutates existing{' '}
              <code className="font-mono text-amber-300">FGRailroadTimeTable</code> objects.
            </div>
          )}

          {eligibleTargets.length === 0 ? (
            <div className="rounded border border-dashed border-[#1e2a3d] p-6 text-center text-xs text-slate-400">
              No other trains in this snapshot own an existing timetable actor.
            </div>
          ) : (
            <>
              <div>
                <label className="mb-1.5 block font-mono text-[11px] uppercase text-slate-400">
                  Target Train (Owns Existing Timetable)
                </label>
                <select
                  value={selectedTargetId}
                  onChange={(e) => setSelectedTargetId(e.target.value)}
                  className="w-full rounded border border-[#1e2a3d] bg-[#0e141f] px-3 py-2 text-xs text-slate-100 focus:border-amber-500/50 focus:outline-none"
                >
                  {eligibleTargets.map((t) => (
                    <option key={t.train_id} value={t.train_id}>
                      {t.name} ({t.consist}, {t.stop_count} stops{t.is_docked ? ', DOCKED' : ''})
                    </option>
                  ))}
                </select>
              </div>

              {targetDetail?.is_docked && (
                <div className="flex items-center gap-2 rounded border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
                  <span>
                    Target train is currently docked at save time. Exporting this clone will require explicit danger-override in Patch Review.
                  </span>
                </div>
              )}

              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div className="rounded border border-[#1e2a3d] bg-[#0b1019] p-3">
                  <div className="mb-2 flex items-center justify-between font-mono text-[11px] uppercase text-rose-300">
                    <span>Before (Target Current)</span>
                    <span>{targetStops.length} stops</span>
                  </div>
                  {loadingTarget ? (
                    <div className="flex items-center gap-2 py-4 font-mono text-xs text-slate-400">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading target stops...
                    </div>
                  ) : targetStops.length === 0 ? (
                    <div className="py-3 font-mono text-xs text-slate-500">No stops currently assigned.</div>
                  ) : (
                    <ol className="space-y-1.5 text-xs">
                      {targetStops.map((s, idx) => (
                        <li
                          key={`tgt-${idx}`}
                          className="flex items-center justify-between gap-2 rounded border border-rose-500/20 bg-rose-500/5 px-2 py-1 text-slate-200"
                        >
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span className="cad-num shrink-0 font-mono text-[10px] text-slate-400">
                              {idx + 1}.
                            </span>
                            <StationPill
                              station={stationsById.get(s.station_id) ?? s}
                              size="sm"
                              disableFactoryJump
                              showBayStrip={false}
                            />
                          </div>
                          <span className="ml-2 shrink-0 font-mono text-[10px] text-slate-400">
                            {s.docking_rule_set.docking_definition === 'TDD_FullyLoadUnload' ? 'Full' : 'Once'}
                          </span>
                        </li>
                      ))}
                    </ol>
                  )}
                </div>

                <div className="rounded border border-[#1e2a3d] bg-[#0b1019] p-3">
                  <div className="mb-2 flex items-center justify-between font-mono text-[11px] uppercase text-emerald-300">
                    <span>After (Cloned From Source)</span>
                    <span>{sourceStops.length} stops</span>
                  </div>
                  {sourceStops.length === 0 ? (
                    <div className="py-3 font-mono text-xs text-slate-500">Source has 0 stops.</div>
                  ) : (
                    <ol className="space-y-1.5 text-xs">
                      {sourceStops.map((s, idx) => (
                        <li
                          key={`src-${idx}`}
                          className="flex items-center justify-between gap-2 rounded border border-emerald-500/25 bg-emerald-500/5 px-2 py-1 text-slate-100"
                        >
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span className="cad-num shrink-0 font-mono text-[10px] text-slate-400">
                              {idx + 1}.
                            </span>
                            <StationPill
                              station={stationsById.get(s.station_id) ?? s}
                              size="sm"
                              disableFactoryJump
                              showBayStrip={false}
                            />
                          </div>
                          <span className="ml-2 shrink-0 font-mono text-[10px] text-emerald-300">
                            {s.docking_rule_set.docking_definition === 'TDD_FullyLoadUnload' ? 'Full' : 'Once'}
                          </span>
                        </li>
                      ))}
                    </ol>
                  )}
                </div>
              </div>
            </>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-[#1e2a3d] bg-[#0b1019] px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-[#1e2a3d] px-3 py-1.5 font-mono text-xs text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={!selectedTargetId || eligibleTargets.length === 0}
            onClick={() => {
              if (!selectedTargetId) return;
              onStageClone(selectedTargetId);
              onClose();
            }}
            className="inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/20 px-3 py-1.5 font-mono text-xs font-medium text-amber-200 transition hover:bg-amber-500/30 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <Copy className="h-3.5 w-3.5" />
            Stage Clone Patch
          </button>
        </div>
      </div>
    </div>
  );
}

export function TimetableEditor({
  snapshotId,
  train,
  allTrains,
  stations,
  catalogItems,
  focusOptimizerNonce = 0,
}: TimetableEditorProps) {
  const stageOperation = useAppStore((s) => s.stageOperation);
  const stagedOperations = useAppStore((s) => s.stagedOperations);
  const optimizerMode = useAppStore((s) => s.optimizerMode);
  const setOptimizerMode = useAppStore((s) => s.setOptimizerMode);
  const setPatchReviewOpen = useAppStore((s) => s.setPatchReviewOpen);
  const pendingDraftTimetable = useAppStore((s) => s.pendingDraftTimetable);
  const setPendingDraftTimetable = useAppStore((s) => s.setPendingDraftTimetable);

  const uidCounterRef = useRef(0);
  const optimizerPanelRef = useRef<HTMLDivElement | null>(null);

  const [draftStops, setDraftStops] = useState<DraftStop[]>(() =>
    cloneStopsWithUid(train.stops ?? [], uidCounterRef),
  );
  const [dirty, setDirty] = useState(false);
  const [stagedFeedback, setStagedFeedback] = useState<string | null>(null);
  const [cloneModalOpen, setCloneModalOpen] = useState(false);
  const [loadedProposalDraft, setLoadedProposalDraft] = useState<{
    proposalId: number;
    proposalTitle: string;
  } | null>(null);

  // Optimizer state
  const [optimizing, setOptimizing] = useState(false);
  const [optError, setOptError] = useState<string | null>(null);
  const [optResult, setOptResult] = useState<OptimizeLoopResponse | null>(null);

  const stationsById = useMemo(() => {
    const map = new Map<string, StationDetail>();
    for (const st of stations) {
      map.set(st.station_id, st);
    }
    return map;
  }, [stations]);

  const stationsByIdRef = useRef(stationsById);
  stationsByIdRef.current = stationsById;

  // Sync draft when switching trains or when a staged timetable exists for this train
  useEffect(() => {
    const pending = useAppStore.getState().pendingDraftTimetable;
    if (pending && pending.trainId === train.train_id) {
      return;
    }
    const stagedTimetable = stagedOperations.find(
      (op) => op.op === 'set_timetable' && op.train_id === train.train_id,
    );
    const initialStops =
      stagedTimetable && stagedTimetable.op === 'set_timetable'
        ? stagedTimetable.stops
        : train.stops ?? [];
    setDraftStops(cloneStopsWithUid(initialStops, uidCounterRef));
    setDirty(false);
    setLoadedProposalDraft(null);
    setStagedFeedback(null);
    setOptResult(null);
    setOptError(null);
  }, [train.train_id, train.stops]);

  // Consume handoff draft from Agent Proposals ("Open in Timetable Editor")
  useEffect(() => {
    if (!pendingDraftTimetable || pendingDraftTimetable.trainId !== train.train_id) {
      return;
    }
    const normalized = normalizeProposalStops(
      pendingDraftTimetable.stops,
      stationsByIdRef.current,
    );
    setDraftStops(cloneStopsWithUid(normalized, uidCounterRef));
    setDirty(true);
    setLoadedProposalDraft({
      proposalId: pendingDraftTimetable.proposalId,
      proposalTitle: pendingDraftTimetable.proposalTitle,
    });
    setStagedFeedback(null);
    setOptResult(null);
    setOptError(null);
    setPendingDraftTimetable(null);
  }, [pendingDraftTimetable, train.train_id, setPendingDraftTimetable]);

  useEffect(() => {
    if (focusOptimizerNonce > 0) {
      optimizerPanelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [focusOptimizerNonce]);

  // Build item class set currently carried by the train's wagons or configured in its timetable filters
  const trainCargoItemKeys = useMemo(() => {
    const keys = new Set<string>();
    const pushItem = (raw: string | null | undefined) => {
      if (!raw || isNoneDescriptor(raw)) return;
      keys.add(raw.trim().toLowerCase());
      const norm = normalizeItemClassKey(raw);
      if (norm) keys.add(norm);
    };
    for (const v of train.vehicles ?? []) {
      for (const inv of v.inventory ?? []) {
        pushItem(inv.item_class);
      }
    }
    for (const cap of train.car_capacities ?? []) {
      pushItem(cap.item_class);
    }
    for (const st of draftStops) {
      for (const desc of st.docking_rule_set.load_filter_descriptors ?? []) {
        pushItem(desc);
      }
      for (const desc of st.docking_rule_set.unload_filter_descriptors ?? []) {
        pushItem(desc);
      }
    }
    return keys;
  }, [train.vehicles, train.car_capacities, draftStops]);

  const itemLookup = useMemo(() => {
    const map = new Map<string, CatalogItemOption>();
    for (const item of catalogItems) {
      map.set(item.item_class, item);
    }
    return map;
  }, [catalogItems]);

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 5 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    if (!over || active.id === over.id) return;
    setDraftStops((items) => {
      const oldIndex = items.findIndex((i) => i.uid === active.id);
      const newIndex = items.findIndex((i) => i.uid === over.id);
      if (oldIndex < 0 || newIndex < 0) return items;
      return arrayMove(items, oldIndex, newIndex);
    });
    setDirty(true);
    setStagedFeedback(null);
  };

  const handleAddStationStop = (st: StationDetail) => {
    if (draftStops.length >= MAX_TIMETABLE_STOPS) return;
    uidCounterRef.current += 1;
    const newStop: DraftStop = {
      uid: `stop-${uidCounterRef.current}`,
      stop_index: draftStops.length,
      station_id: st.station_id,
      station_identifier_path: st.identifier_path,
      station_name: st.name,
      raw_name: st.raw_name,
      concise_label: st.concise_label,
      physical_direction: st.physical_direction,
      direction_mismatch: st.direction_mismatch,
      parent_factory_id: st.parent_factory_id,
      parent_factory_name: st.parent_factory_name,
      station_override_active: Boolean(st.station_override_active),
      bay_strip: st.bay_strip,
      is_current_stop: false,
      docking_rule_set: makeDefaultRuleSet(),
      distance_to_next_m: null,
      reachable_from_prev: true,
    };
    setDraftStops((prev) => [...prev, newStop]);
    setDirty(true);
    setStagedFeedback(null);
  };

  const handleRemoveStop = (uid: string) => {
    setDraftStops((prev) => prev.filter((s) => s.uid !== uid));
    setDirty(true);
    setStagedFeedback(null);
  };

  const handleUpdateStop = (uid: string, updater: (prev: DraftStop) => DraftStop) => {
    setDraftStops((prev) => prev.map((s) => (s.uid === uid ? updater(s) : s)));
    setDirty(true);
    setStagedFeedback(null);
  };

  const handleResetDraft = () => {
    setDraftStops(cloneStopsWithUid(train.stops ?? [], uidCounterRef));
    setDirty(false);
    setLoadedProposalDraft(null);
    setPendingDraftTimetable(null);
    setStagedFeedback(null);
  };

  const handleDiscardProposalDraft = () => {
    const stagedTimetable = stagedOperations.find(
      (op) => op.op === 'set_timetable' && op.train_id === train.train_id,
    );
    const baseline =
      stagedTimetable && stagedTimetable.op === 'set_timetable'
        ? stagedTimetable.stops
        : train.stops ?? [];
    setDraftStops(cloneStopsWithUid(baseline, uidCounterRef));
    setDirty(false);
    setLoadedProposalDraft(null);
    setPendingDraftTimetable(null);
    setStagedFeedback(null);
  };

  const handleStageTimetable = () => {
    if (!train.has_timetable) return;
    const normalized = stripUidsAndReindex(draftStops);
    stageOperation(snapshotId, {
      op: 'set_timetable',
      train_id: train.train_id,
      stops: normalized,
    });
    const sourceProposal = loadedProposalDraft;
    setDirty(false);
    setLoadedProposalDraft(null);
    setPendingDraftTimetable(null);
    setStagedFeedback(
      sourceProposal
        ? `Staged timetable from Agent Proposal #${sourceProposal.proposalId} (${normalized.length} stops).`
        : `Staged timetable with ${normalized.length} stops.`,
    );
  };

  const handleRunOptimizer = async () => {
    setOptimizing(true);
    setOptError(null);
    try {
      const res = await api.optimizeTrainLoop(train.train_id, { mode: optimizerMode });
      setOptResult(res);
    } catch (err: unknown) {
      setOptError(err instanceof Error ? err.message : 'Loop optimization request failed.');
    } finally {
      setOptimizing(false);
    }
  };

  const handleApplyOptimizedToPatch = () => {
    if (!optResult || !train.has_timetable) return;
    let proposed: TimetableStopDetail[] = [];
    if (optResult.proposed_stops && optResult.proposed_stops.length > 0) {
      proposed = optResult.proposed_stops;
    } else if (optResult.optimized_order.length > 0) {
      const baseStops = train.stops ?? [];
      proposed = optResult.optimized_order
        .map((origIdx) => baseStops[origIdx])
        .filter((s): s is TimetableStopDetail => Boolean(s));
    }
    if (proposed.length === 0) return;

    const reindexed = proposed.map((s, idx) => ({ ...s, stop_index: idx }));
    setDraftStops(cloneStopsWithUid(reindexed, uidCounterRef));
    stageOperation(snapshotId, {
      op: 'set_timetable',
      train_id: train.train_id,
      stops: reindexed,
    });
    setDirty(false);
    setStagedFeedback(
      `Applied ${optResult.mode === 'car_simulated' ? 'Car-Simulated' : 'Cyclic'} loop order (${reindexed.length} stops) to staged patch.`,
    );
  };

  const hasStagedTimetable = stagedOperations.some(
    (op) => op.op === 'set_timetable' && op.train_id === train.train_id,
  );

  if (!train.has_timetable) {
    return (
      <div className="rounded border border-amber-500/35 bg-amber-500/10 p-5 text-xs text-amber-200">
        <div className="flex items-center gap-2 font-semibold">
          <AlertTriangle className="h-4 w-4 text-amber-400" />
          <span>No Existing FGRailroadTimeTable Actor</span>
        </div>
        <p className="mt-1.5 leading-relaxed text-amber-200/85">
          This train does not currently own a timetable actor in the save file. Surgical patching only edits existing{' '}
          <code className="font-mono">FGRailroadTimeTable</code> objects to guarantee byte-safe persistent level serialization.
          Create an initial timetable in-game before staging timetable edits or cloning onto this train.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {train.is_docked && (
        <div className="flex items-center gap-2.5 rounded border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
          <span>
            Train is currently docked at save time ({train.docked_station_id ?? 'station'}). Staged timetable edits will be blocked by default in Patch Review unless you enable the explicit danger override.
          </span>
        </div>
      )}

      {loadedProposalDraft && (
        <div className="flex flex-wrap items-center justify-between gap-2.5 rounded border border-sky-500/45 bg-sky-500/15 px-3.5 py-2.5 text-xs text-sky-100">
          <div className="flex items-start gap-2">
            <Bot className="mt-0.5 h-4 w-4 shrink-0 text-sky-300" />
            <span>
              Loaded draft from Agent Proposal #{loadedProposalDraft.proposalId}:{' '}
              <strong className="font-semibold text-sky-50">
                {loadedProposalDraft.proposalTitle}
              </strong>
              ; tweak stops/filters below and click Stage Timetable Changes when ready.
            </span>
          </div>
          <button
            type="button"
            onClick={handleDiscardProposalDraft}
            className="inline-flex shrink-0 items-center gap-1 rounded border border-sky-400/45 bg-[#0b1019]/80 px-2.5 py-1 font-mono text-[11px] text-sky-200 transition hover:border-rose-400/50 hover:text-rose-200"
          >
            <X className="h-3 w-3" />
            Discard Draft
          </button>
        </div>
      )}

      {/* Action toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#0b1019] px-3 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-xs font-semibold text-slate-200">
            Timetable Stops
          </span>
          <span
            className={`cad-num rounded border px-1.5 py-0.5 text-[11px] ${
              draftStops.length >= MAX_TIMETABLE_STOPS
                ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
                : 'border-[#1e2a3d] bg-[#0e141f] text-slate-300'
            }`}
          >
            {draftStops.length} / {MAX_TIMETABLE_STOPS}
          </span>
          {hasStagedTimetable && !dirty && (
            <span className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-mono text-[10px] uppercase text-emerald-300">
              <CheckCircle2 className="h-3 w-3" /> Staged
            </span>
          )}
          {dirty && (
            <span className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] uppercase text-amber-300">
              Unsaved Draft Changes
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setCloneModalOpen(true)}
            className="inline-flex items-center gap-1.5 rounded border border-[#2c3e59] bg-[#0e141f] px-2.5 py-1 font-mono text-xs text-slate-200 hover:border-sky-500/50 hover:text-sky-200"
          >
            <Copy className="h-3.5 w-3.5" />
            Clone Timetable To...
          </button>
          <button
            type="button"
            onClick={handleResetDraft}
            disabled={!dirty}
            className="inline-flex items-center gap-1 rounded border border-[#1e2a3d] px-2.5 py-1 font-mono text-xs text-slate-400 hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Reset
          </button>
          <button
            type="button"
            onClick={handleStageTimetable}
            disabled={draftStops.length > MAX_TIMETABLE_STOPS}
            className="inline-flex items-center gap-1.5 rounded border border-amber-500/50 bg-amber-500/20 px-3 py-1 font-mono text-xs font-medium text-amber-200 hover:bg-amber-500/30 disabled:opacity-40"
          >
            <Check className="h-3.5 w-3.5" />
            {loadedProposalDraft ? 'Stage Timetable Changes' : 'Stage Timetable Patch'}
          </button>
        </div>
      </div>

      {stagedFeedback && (
        <div className="flex items-center justify-between rounded border border-emerald-500/35 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
          <span className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            {stagedFeedback}
          </span>
          <button
            type="button"
            onClick={() => setPatchReviewOpen(true)}
            className="font-mono text-[11px] font-semibold text-emerald-300 underline hover:text-emerald-200"
          >
            Open Patch Review
          </button>
        </div>
      )}

      {/* Drag-and-drop sortable stop list */}
      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={handleDragEnd}>
        <SortableContext items={draftStops.map((s) => s.uid)} strategy={verticalListSortingStrategy}>
          <div className="space-y-2.5">
            {draftStops.map((stop, idx) => (
              <SortableStopCard
                key={stop.uid}
                stop={stop}
                index={idx}
                stations={stations}
                stationsById={stationsById}
                trainCargoItemKeys={trainCargoItemKeys}
                catalogItems={catalogItems}
                itemLookup={itemLookup}
                onUpdate={handleUpdateStop}
                onRemove={handleRemoveStop}
              />
            ))}
            {draftStops.length === 0 && (
              <div className="rounded border border-dashed border-[#1e2a3d] bg-[#0b1019] p-6 text-center font-mono text-xs text-slate-500">
                No stops in draft timetable. Add a station below.
              </div>
            )}
          </div>
        </SortableContext>
      </DndContext>

      {/* Factory-Grouped & Item-Aware Add Stop Picker */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#1e2a3d] bg-[#0b1019] p-2.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <StationStopPicker
            stations={stations}
            trainCargoItemKeys={trainCargoItemKeys}
            triggerLabel="Add Stop..."
            triggerVariant="add"
            disabled={draftStops.length >= MAX_TIMETABLE_STOPS || stations.length === 0}
            onSelect={handleAddStationStop}
          />
          <span className="font-mono text-[11px] text-slate-400">
            Grouped by parent factory with cargo-matching stations highlighted on top.
          </span>
        </div>
        {draftStops.length >= MAX_TIMETABLE_STOPS && (
          <span className="font-mono text-[11px] text-rose-300">
            MAX_STOPS ({MAX_TIMETABLE_STOPS}) reached.
          </span>
        )}
      </div>

      {/* Optimize Loop Order panel */}
      <div
        ref={optimizerPanelRef}
        className="rounded border border-[#1e2a3d] bg-[#0b1019] p-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1e2a3d] pb-3">
          <div className="flex items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded border border-cyan-500/40 bg-cyan-500/10 text-cyan-300">
              <Route className="h-4 w-4" />
            </div>
            <div>
              <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-100">
                Optimize Loop Order
              </h4>
              <p className="font-mono text-[11px] text-slate-400">
                Exact directed rail distances with Held-Karp DP (&lt;= 12 stops) or 2-opt annealing.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded border border-[#1e2a3d] bg-[#0e141f] p-0.5 font-mono text-[11px]">
              <button
                type="button"
                onClick={() => setOptimizerMode('cyclic')}
                className={`rounded px-2.5 py-1 transition ${
                  optimizerMode === 'cyclic'
                    ? 'bg-sky-500/20 text-sky-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Unconstrained Cyclic
              </button>
              <button
                type="button"
                onClick={() => setOptimizerMode('car_simulated')}
                className={`rounded px-2.5 py-1 transition ${
                  optimizerMode === 'car_simulated'
                    ? 'bg-cyan-500/20 text-cyan-200'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Car-Simulated / Precedence
              </button>
            </div>

            <button
              type="button"
              onClick={handleRunOptimizer}
              disabled={optimizing || (train.stops?.length ?? 0) < 2}
              className="inline-flex items-center gap-1.5 rounded border border-cyan-500/50 bg-cyan-500/20 px-3 py-1.5 font-mono text-xs font-medium text-cyan-200 hover:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {optimizing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="h-3.5 w-3.5" />
              )}
              {optimizing ? 'Optimizing...' : 'Run Optimizer'}
            </button>
          </div>
        </div>

        {optError && (
          <div className="mt-3 rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 font-mono text-xs text-rose-300">
            {optError}
          </div>
        )}

        {optResult && (
          <div className="mt-4 space-y-3">
            <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-4">
              <div className="cad-surface rounded p-2.5">
                <div className="font-mono text-[10px] uppercase text-slate-400">Distance Saved</div>
                <div className="cad-num mt-0.5 text-base font-semibold text-emerald-300">
                  {optResult.distance_saved_m > 0 ? '-' : ''}
                  {formatDistanceKm(Math.abs(optResult.distance_saved_m))}
                </div>
                <div className="cad-num text-[10px] text-slate-500">
                  {formatDistanceKm(optResult.current_distance_m)} {'->'}{' '}
                  {formatDistanceKm(optResult.optimized_distance_m)}
                </div>
              </div>

              <div className="cad-surface rounded p-2.5">
                <div className="font-mono text-[10px] uppercase text-slate-400">Time Saved</div>
                <div className="cad-num mt-0.5 text-base font-semibold text-cyan-300">
                  {optResult.time_saved_min > 0 ? '-' : ''}
                  {formatNumber(Math.abs(optResult.time_saved_min), 2)} min
                </div>
                <div className="cad-num text-[10px] text-slate-500">
                  {formatNumber(optResult.current_loop_min, 1)}m {'->'}{' '}
                  {formatNumber(optResult.optimized_loop_min, 1)}m
                </div>
              </div>

              <div className="cad-surface rounded p-2.5">
                <div className="font-mono text-[10px] uppercase text-slate-400">Solver</div>
                <div className="mt-1 font-mono text-xs font-medium text-slate-100">
                  {optResult.algorithm_used}
                </div>
                <div className="font-mono text-[10px] text-slate-500">
                  Mode: {optResult.mode}
                </div>
              </div>

              <div className="cad-surface rounded p-2.5">
                <div className="font-mono text-[10px] uppercase text-slate-400">Feasibility</div>
                <div
                  className={`mt-1 font-mono text-xs font-semibold ${
                    optResult.feasible ? 'text-emerald-300' : 'text-rose-300'
                  }`}
                >
                  {optResult.feasible ? 'Feasible' : 'Infeasible'}
                </div>
                {optResult.infeasibility_reason && (
                  <div className="mt-0.5 text-[10px] text-rose-300/90">
                    {optResult.infeasibility_reason}
                  </div>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <MiniRouteComparisonSvg
                before={optResult.map_polyline_before ?? []}
                after={optResult.map_polyline_after ?? []}
              />

              <div className="rounded border border-[#1e2a3d] bg-[#080c12] p-2.5">
                <div className="mb-1.5 flex items-center justify-between font-mono text-[10px] uppercase text-slate-400">
                  <span>Proposed Order & Car Simulation</span>
                  <span className="cad-num text-slate-300">
                    [{optResult.current_order.map((i) => i + 1).join(',')}]
                    <ArrowRight className="mx-1 inline h-3 w-3 text-cyan-400" />
                    [{optResult.optimized_order.map((i) => i + 1).join(',')}]
                  </span>
                </div>
                <div className="max-h-36 space-y-1.5 overflow-y-auto">
                  {(optResult.car_simulation_trace ?? []).map((step, idx) => {
                    const fills = Object.entries(step.car_fills_pct ?? {});
                    return (
                      <div
                        key={`sim-${idx}`}
                        className="rounded border border-[#1a2538] bg-[#0e141f] px-2 py-1 text-[11px]"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-slate-200">
                            {idx + 1}. {step.station_name}
                          </span>
                          <div className="flex items-center gap-1.5">
                            {step.overflow_detected && (
                              <span className="rounded bg-rose-500/20 px-1 font-mono text-[9px] uppercase text-rose-300">
                                Overflow
                              </span>
                            )}
                            {step.contamination_detected && (
                              <span className="rounded bg-amber-500/20 px-1 font-mono text-[9px] uppercase text-amber-300">
                                Contam
                              </span>
                            )}
                          </div>
                        </div>
                        {fills.length > 0 && (
                          <div className="mt-1 flex flex-wrap gap-1.5 font-mono text-[10px] text-slate-400">
                            {fills.map(([slot, pct]) => (
                              <span key={slot} className="cad-num rounded bg-slate-800/80 px-1.5 py-0.5 text-slate-300">
                                Slot {slot}: {formatNumber(pct, 0)}%
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
                  {(optResult.car_simulation_trace ?? []).length === 0 && (
                    <div className="py-4 text-center font-mono text-[11px] text-slate-500">
                      No per-car simulation steps returned.
                    </div>
                  )}
                </div>
              </div>
            </div>

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={handleApplyOptimizedToPatch}
                disabled={!optResult.feasible}
                className="inline-flex items-center gap-1.5 rounded border border-emerald-500/50 bg-emerald-500/20 px-3 py-1.5 font-mono text-xs font-medium text-emerald-200 hover:bg-emerald-500/30 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <CheckCircle2 className="h-3.5 w-3.5" />
                Apply to Staged Patch
              </button>
            </div>
          </div>
        )}
      </div>

      <CloneTimetableModal
        open={cloneModalOpen}
        onClose={() => setCloneModalOpen(false)}
        snapshotId={snapshotId}
        sourceTrain={train}
        allTrains={allTrains}
        stationsById={stationsById}
        onStageClone={(targetTrainId) => {
          stageOperation(snapshotId, {
            op: 'clone_timetable',
            source_train_id: train.train_id,
            target_train_id: targetTrainId,
          });
          setStagedFeedback(`Staged timetable clone onto ${targetTrainId}.`);
        }}
      />
    </div>
  );
}
