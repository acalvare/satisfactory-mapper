"""Exact directed rail graph, Hermite curve arc-length integration, and signal audit.

Implements Satisfactory 1.2.6 header-exact signal semantics (FGBuildableRailroadSignal.h:222-288):
- Legal forward travel crosses from guarded connection -> observed connection.
- Reverse travel (observed -> guarded) is blocked UNLESS the signal sets
  `mIsBiDirectional` OR an opposite-facing signal is paired at the same junction.
- Parses both `Build_RailroadBlockSignal_C` and `Build_RailroadPathSignal_C`.
- Integrates true cubic Hermite arc lengths on `mSplineData` (actor-local float64).
- Derives station entry/exit orientation from the station actor's quaternion forward
  vector, flagging any ambiguous station cleanly.
- Computes pairwise directed Dijkstra shortest paths (supporting push-pull reverse
  departures when requested), map polylines, corridor traffic heatmaps, and M6 signal
  audit rules.
"""

from __future__ import annotations

import heapq
import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.analysis.regions import classify_region_label
from app.parser.domain_extract import (
    PlatformConnectionData,
    RailSignalData,
    RailTrackConnectionData,
    RailTrackData,
    SplinePointData,
    TrainData,
    TrainPlatformData,
    TrainStationData,
    extract_controlled_rail_connections,
    extract_platform_connections,
    extract_rail_signals,
    extract_rail_tracks,
    extract_track_connections,
    extract_train_platforms,
    extract_train_stations,
    heading_deg_from_xy,
    local_to_world_unreal,
    quat_rotate_vec,
    short_class_name,
    unreal_cm_to_m,
    unreal_to_map_2d,
)
from app.parser.save_model import SaveWorld
from app.schemas import (
    AlertSeverity,
    MissingSwitchBranchDetail,
    MissingSwitchControlDetail,
    RailDiagnosticsResponse,
    RailSegmentSummary,
    RailSignalIssue,
    Vec2M,
    Vec3M,
)

# 8-point Gauss-Legendre quadrature nodes and weights mapped to [0, 1]
_GL8_NODES: tuple[float, ...] = (
    0.019855071751231884,
    0.10166676129318663,
    0.2372337950418355,
    0.4082826787521751,
    0.5917173212478249,
    0.7627662049581645,
    0.8983332387068134,
    0.9801449282487681,
)
_GL8_WEIGHTS: tuple[float, ...] = (
    0.05061426814518813,
    0.11119051722668723,
    0.15685332293894364,
    0.18134189168918099,
    0.18134189168918099,
    0.15685332293894364,
    0.11119051722668723,
    0.05061426814518813,
)


def canonical_station_id(actor_id: str) -> str:
    """Return URL-safe canonical station ID from a Build_TrainStation_C actor_id."""
    return short_class_name(actor_id)


def evaluate_hermite_point(
    p0: tuple[float, float, float],
    t0: tuple[float, float, float],
    p1: tuple[float, float, float],
    t1: tuple[float, float, float],
    u: float,
) -> tuple[float, float, float]:
    """Evaluate cubic Hermite spline position P(u) for u in [0, 1]."""
    u2 = u * u
    u3 = u2 * u
    h00 = 2.0 * u3 - 3.0 * u2 + 1.0
    h10 = u3 - 2.0 * u2 + u
    h01 = -2.0 * u3 + 3.0 * u2
    h11 = u3 - u2
    return (
        h00 * p0[0] + h10 * t0[0] + h01 * p1[0] + h11 * t1[0],
        h00 * p0[1] + h10 * t0[1] + h01 * p1[1] + h11 * t1[1],
        h00 * p0[2] + h10 * t0[2] + h01 * p1[2] + h11 * t1[2],
    )


def evaluate_hermite_derivative(
    p0: tuple[float, float, float],
    t0: tuple[float, float, float],
    p1: tuple[float, float, float],
    t1: tuple[float, float, float],
    u: float,
) -> tuple[float, float, float]:
    """Evaluate cubic Hermite spline derivative P'(u) for u in [0, 1]."""
    u2 = u * u
    dh00 = 6.0 * u2 - 6.0 * u
    dh10 = 3.0 * u2 - 4.0 * u + 1.0
    dh01 = -6.0 * u2 + 6.0 * u
    dh11 = 3.0 * u2 - 2.0 * u
    return (
        dh00 * p0[0] + dh10 * t0[0] + dh01 * p1[0] + dh11 * t1[0],
        dh00 * p0[1] + dh10 * t0[1] + dh01 * p1[1] + dh11 * t1[1],
        dh00 * p0[2] + dh10 * t0[2] + dh01 * p1[2] + dh11 * t1[2],
    )


def hermite_segment_arc_length_cm(
    sp0: SplinePointData,
    sp1: SplinePointData,
) -> float:
    """Integrate cubic Hermite arc length between two SplinePointData points (in cm)."""
    p0 = sp0.location
    t0 = sp0.leave_tangent
    p1 = sp1.location
    t1 = sp1.arrive_tangent
    length_cm = 0.0
    for node, weight in zip(_GL8_NODES, _GL8_WEIGHTS):
        dx, dy, dz = evaluate_hermite_derivative(p0, t0, p1, t1, node)
        length_cm += weight * math.sqrt(dx * dx + dy * dy + dz * dz)
    return length_cm


def compute_track_hermite_length_m(spline_data: list[SplinePointData]) -> float:
    """Compute total cubic Hermite arc length of a track spline in meters."""
    if len(spline_data) < 2:
        return 0.0
    total_cm = 0.0
    for i in range(len(spline_data) - 1):
        total_cm += hermite_segment_arc_length_cm(spline_data[i], spline_data[i + 1])
    return total_cm / 100.0


def sample_track_polyline_2d(
    track: RailTrackData,
    length_m: float,
    *,
    max_samples_per_seg: int = 10,
) -> list[Vec2M]:
    """Sample world-space 2D north-up map coordinates along a track's cubic Hermite spline."""
    pts = track.spline_data
    if not pts:
        mx, my = unreal_to_map_2d(track.pos_cm)
        return [Vec2M(x=round(mx, 2), y=round(my, 2))]
    if len(pts) == 1:
        w = local_to_world_unreal(track.pos_cm, track.quat, pts[0].location)
        mx, my = unreal_to_map_2d(w)
        return [Vec2M(x=round(mx, 2), y=round(my, 2))]

    num_segs = len(pts) - 1
    steps = max(2, min(max_samples_per_seg, int(math.ceil(max(length_m, 1.0) / 18.0))))
    coords: list[Vec2M] = []
    for seg_idx in range(num_segs):
        sp0 = pts[seg_idx]
        sp1 = pts[seg_idx + 1]
        start_k = 0 if seg_idx == 0 else 1
        for k in range(start_k, steps + 1):
            u = k / steps
            local_p = evaluate_hermite_point(
                sp0.location, sp0.leave_tangent, sp1.location, sp1.arrive_tangent, u
            )
            world_p = local_to_world_unreal(track.pos_cm, track.quat, local_p)
            mx, my = unreal_to_map_2d(world_p)
            coords.append(Vec2M(x=round(mx, 2), y=round(my, 2)))
    return coords


@dataclass(slots=True)
class StationOrientation:
    """Resolved track entry/exit connection for one train station."""

    station_id: str
    actor_id: str
    identifier_path: str
    name: str
    track_id: str | None
    entry_conn: str | None
    exit_conn: str | None
    direction_ambiguous: bool = False
    alignment_dot: float = 0.0


@dataclass(slots=True)
class RailPathResult:
    """Directed shortest path between two train stations."""

    src_station_id: str
    dst_station_id: str
    distance_m: float
    track_ids: list[str] = field(default_factory=list)
    polyline_2d: list[Vec2M] = field(default_factory=list)
    used_reverse_departure: bool = False


class RailGraph:
    """Directed railroad graph with header-accurate signal constraints and diagnostics."""

    def __init__(
        self,
        *,
        snapshot_id: int,
        save_hash: str,
        tracks: list[RailTrackData],
        connections: list[RailTrackConnectionData],
        signals: list[RailSignalData],
        stations: list[TrainStationData],
        platform_conns: dict[str, PlatformConnectionData],
        trains: list[TrainData] | None = None,
        controlled_connections: set[str] | None = None,
    ) -> None:
        self.snapshot_id = snapshot_id
        self.save_hash = save_hash

        self.tracks: dict[str, RailTrackData] = {t.actor_id: t for t in tracks}
        self.connections: dict[str, RailTrackConnectionData] = {
            c.component_id: c for c in connections
        }
        self.signals: list[RailSignalData] = list(signals)
        self.stations_raw: list[TrainStationData] = list(stations)
        self.platform_conns: dict[str, PlatformConnectionData] = platform_conns
        self._trains_for_audit: list[Any] = list(trains) if trains is not None else []
        self.controlled_connections: set[str] | None = (
            set(controlled_connections) if controlled_connections is not None else None
        )
        self._stations_context: list[Any] | None = None
        self._factories_context: Any | None = None
        self._missing_switch_controls_cache: list[MissingSwitchControlDetail] | None = None
        self._switch_direct_factory_ids: dict[str, set[str]] = {}

        # Track Hermite arc lengths (m), polylines, and connection endpoints
        self.track_lengths_m: dict[str, float] = {}
        self.track_polylines_2d: dict[str, list[Vec2M]] = {}
        # Map TrackConnection -> (opposite_conn_id, track_actor_id, is_forward_spline)
        self._other_end: dict[str, tuple[str, str, bool]] = {}
        self._conn_to_track: dict[str, str] = {}

        for tr in tracks:
            length_m = compute_track_hermite_length_m(tr.spline_data)
            self.track_lengths_m[tr.actor_id] = length_m
            self.track_polylines_2d[tr.actor_id] = sample_track_polyline_2d(tr, length_m)
            if tr.connection_0:
                self._conn_to_track[tr.connection_0] = tr.actor_id
            if tr.connection_1:
                self._conn_to_track[tr.connection_1] = tr.actor_id
            if tr.connection_0 and tr.connection_1:
                self._other_end[tr.connection_0] = (tr.connection_1, tr.actor_id, True)
                self._other_end[tr.connection_1] = (tr.connection_0, tr.actor_id, False)

        # Build true header signal transition constraints (FGBuildableRailroadSignal.h:222-288)
        self.allowed_signal_transitions: set[tuple[str, str]] = set()
        self.blocked_transitions: set[tuple[str, str]] = set()
        self.signals_by_guarded: dict[str, list[RailSignalData]] = {}
        self.signals_by_observed: dict[str, list[RailSignalData]] = {}
        self.signals_by_track: dict[str, list[RailSignalData]] = {}
        self.bidirectional_signal_ids: set[str] = set()
        self.bidirectional_pairs_count: int = 0
        self._build_signal_rules()

        # Resolve station entry/exit orientation from station actor quaternion forward vector
        self.station_orientations: dict[str, StationOrientation] = {}
        self._station_alias: dict[str, str] = {}
        self._resolve_station_orientations()

        # Directed Dijkstra single-source cache:
        # key = (start_state_key) -> (dist_map, prev_map)
        # state = exit_conn_id (having just traversed a track arriving at exit_conn_id)
        self._dijkstra_cache: dict[
            tuple[str, bool],
            tuple[dict[str, float], dict[str, tuple[str, str, bool]], dict[str, bool]],
        ] = {}
        self._corridor_heatmap: dict[str, int] = {}
        self._diagnostics_cache: RailDiagnosticsResponse | None = None

    def _build_signal_rules(self) -> None:
        """Apply FGBuildableRailroadSignal.h guarded -> observed & pairing rules."""
        candidate_blocked: set[tuple[str, str]] = set()
        for sig in self.signals:
            for g in sig.guarded_connections:
                self.signals_by_guarded.setdefault(g, []).append(sig)
                tr_id = self._conn_to_track.get(g)
                if tr_id:
                    self.signals_by_track.setdefault(tr_id, []).append(sig)
            for o in sig.observed_connections:
                self.signals_by_observed.setdefault(o, []).append(sig)
                tr_id = self._conn_to_track.get(o)
                if tr_id:
                    self.signals_by_track.setdefault(tr_id, []).append(sig)

            for g in sig.guarded_connections:
                for o in sig.observed_connections:
                    # Legal forward travel: guarded -> observed
                    self.allowed_signal_transitions.add((g, o))
                    if sig.is_bidirectional:
                        self.allowed_signal_transitions.add((o, g))
                        self.bidirectional_signal_ids.add(sig.actor_id)
                    else:
                        # Reverse travel (observed -> guarded) blocked unless paired
                        candidate_blocked.add((o, g))

        # Opposite-facing paired signals mutually allow both directions
        self.blocked_transitions = candidate_blocked - self.allowed_signal_transitions

        # Count bidirectional signals and reciprocal paired signal pairs
        paired_unordered: set[tuple[str, str]] = set()
        for sig in self.signals:
            if sig.is_bidirectional:
                self.bidirectional_signal_ids.add(sig.actor_id)
            for o in sig.observed_connections:
                for other in self.signals_by_guarded.get(o, []):
                    if other.actor_id == sig.actor_id:
                        continue
                    if any(g in other.observed_connections for g in sig.guarded_connections):
                        pair = (
                            min(sig.actor_id, other.actor_id),
                            max(sig.actor_id, other.actor_id),
                        )
                        paired_unordered.add(pair)
                        self.bidirectional_signal_ids.add(sig.actor_id)
                        self.bidirectional_signal_ids.add(other.actor_id)

        standalone_bidir = sum(
            1
            for s in self.signals
            if s.is_bidirectional
            and not any(s.actor_id in p for p in paired_unordered)
        )
        self.bidirectional_pairs_count = len(paired_unordered) + standalone_bidir

    def _resolve_station_orientations(self) -> None:
        """Compute station entry/exit connections strictly from station quaternion forward vector."""
        for st in self.stations_raw:
            sid = canonical_station_id(st.actor_id)
            tr = self.tracks.get(st.railroad_track) if st.railroad_track else None
            entry_conn: str | None = None
            exit_conn: str | None = None
            ambiguous = False
            dot = 0.0

            fwd = st.forward_unreal
            fwd_norm = math.hypot(fwd[0], fwd[1])

            if tr is not None and len(tr.spline_data) >= 2 and fwd_norm > 1e-6:
                p0 = local_to_world_unreal(tr.pos_cm, tr.quat, tr.spline_data[0].location)
                p1 = local_to_world_unreal(tr.pos_cm, tr.quat, tr.spline_data[-1].location)
                dx = p1[0] - p0[0]
                dy = p1[1] - p0[1]
                tr_norm = math.hypot(dx, dy)
                if tr_norm > 1e-3:
                    dot = (dx * fwd[0] + dy * fwd[1]) / (tr_norm * fwd_norm)
                    if dot > 0.7:
                        entry_conn = tr.connection_0
                        exit_conn = tr.connection_1
                    elif dot < -0.7:
                        entry_conn = tr.connection_1
                        exit_conn = tr.connection_0
                    else:
                        ambiguous = True
                else:
                    ambiguous = True
            else:
                ambiguous = True

            if ambiguous and tr is not None:
                # Fallback via PlatformConnection0 (rear) -> PlatformConnection1 (front)
                pc0 = self.platform_conns.get(st.platform_connection_0 or "")
                pc1 = self.platform_conns.get(st.platform_connection_1 or "")
                entry_conn = (
                    pc0.railroad_track_connection
                    if pc0 and pc0.railroad_track_connection
                    else tr.connection_0
                )
                exit_conn = (
                    pc1.railroad_track_connection
                    if pc1 and pc1.railroad_track_connection
                    else tr.connection_1
                )

            orient = StationOrientation(
                station_id=sid,
                actor_id=st.actor_id,
                identifier_path=st.identifier_path,
                name=st.name,
                track_id=tr.actor_id if tr else None,
                entry_conn=entry_conn,
                exit_conn=exit_conn,
                direction_ambiguous=ambiguous,
                alignment_dot=dot,
            )
            self.station_orientations[sid] = orient
            self._station_alias[sid] = sid
            self._station_alias[st.actor_id] = sid
            if st.identifier_path:
                self._station_alias[st.identifier_path] = sid
                self._station_alias[short_class_name(st.identifier_path)] = sid

    def resolve_station_id(self, station_ref: str) -> str | None:
        """Resolve station_id, actor_id, or FGTrainStationIdentifier path to canonical station_id."""
        return self._station_alias.get(station_ref)

    def get_station_orientation(self, station_ref: str) -> StationOrientation | None:
        sid = self.resolve_station_id(station_ref)
        return self.station_orientations.get(sid) if sid else None

    def is_transition_legal(self, from_conn: str, to_conn: str) -> bool:
        """Return True iff moving from track exit `from_conn` into `to_conn` is legally permitted."""
        conn = self.connections.get(from_conn)
        if conn is None or to_conn not in conn.connected_components:
            return False
        return (from_conn, to_conn) not in self.blocked_transitions

    def _run_dijkstra_from_station(
        self, src_sid: str, allow_reverse_departure: bool
    ) -> tuple[dict[str, float], dict[str, tuple[str, str, bool]], dict[str, bool]]:
        """Run and cache single-source directed Dijkstra from a station."""
        cache_key = (src_sid, allow_reverse_departure)
        cached = self._dijkstra_cache.get(cache_key)
        if cached is not None:
            return cached

        orient = self.station_orientations.get(src_sid)
        dist: dict[str, float] = {}
        # prev[state_exit_conn] = (prev_exit_conn, traversed_track_id, traversed_forward_spline)
        prev: dict[str, tuple[str, str, bool]] = {}
        used_rev: dict[str, bool] = {}

        if orient is None or not orient.exit_conn:
            self._dijkstra_cache[cache_key] = (dist, prev, used_rev)
            return dist, prev, used_rev

        # Priority queue: (distance_m, rev_flag_int, state_exit_conn)
        # Prefer forward departure (0) over reverse departure (1) on ties.
        heap: list[tuple[float, int, str]] = []
        dist[orient.exit_conn] = 0.0
        used_rev[orient.exit_conn] = False
        heapq.heappush(heap, (0.0, 0, orient.exit_conn))

        if allow_reverse_departure and orient.entry_conn and orient.entry_conn != orient.exit_conn:
            dist[orient.entry_conn] = 0.0
            used_rev[orient.entry_conn] = True
            heapq.heappush(heap, (0.0, 1, orient.entry_conn))

        conns = self.connections
        blocked = self.blocked_transitions
        other_end = self._other_end
        lengths = self.track_lengths_m

        while heap:
            d, rev_int, cur_exit = heapq.heappop(heap)
            if d > dist.get(cur_exit, math.inf):
                continue
            cur_conn_obj = conns.get(cur_exit)
            if cur_conn_obj is None:
                continue
            cur_is_rev = bool(rev_int)

            for nb_entry in cur_conn_obj.connected_components:
                if (cur_exit, nb_entry) in blocked:
                    continue
                oe = other_end.get(nb_entry)
                if oe is None:
                    continue
                next_exit, track_id, is_fwd_spline = oe
                nd = d + lengths.get(track_id, 0.0)
                old_d = dist.get(next_exit)
                if old_d is None or nd < old_d - 1e-9 or (
                    abs(nd - old_d) <= 1e-9 and not cur_is_rev and used_rev.get(next_exit, False)
                ):
                    dist[next_exit] = nd
                    prev[next_exit] = (cur_exit, track_id, is_fwd_spline)
                    used_rev[next_exit] = cur_is_rev
                    heapq.heappush(heap, (nd, 1 if cur_is_rev else 0, next_exit))

        result = (dist, prev, used_rev)
        self._dijkstra_cache[cache_key] = result
        return result

    def shortest_path(
        self,
        src_station_id: str,
        dst_station_id: str,
        *,
        allow_reverse_departure: bool = False,
        include_polyline: bool = True,
    ) -> RailPathResult | None:
        """Compute exact directed shortest path between two stations."""
        src_sid = self.resolve_station_id(src_station_id)
        dst_sid = self.resolve_station_id(dst_station_id)
        if src_sid is None or dst_sid is None:
            return None

        src_orient = self.station_orientations[src_sid]
        dst_orient = self.station_orientations[dst_sid]
        if not src_orient.exit_conn or not dst_orient.exit_conn:
            return None

        if src_sid == dst_sid:
            poly: list[Vec2M] = []
            if include_polyline and src_orient.track_id in self.track_polylines_2d:
                pts = self.track_polylines_2d[src_orient.track_id]
                if pts:
                    poly = [pts[-1]]
            return RailPathResult(
                src_station_id=src_sid,
                dst_station_id=dst_sid,
                distance_m=0.0,
                track_ids=[],
                polyline_2d=poly,
                used_reverse_departure=False,
            )

        dist, prev, used_rev = self._run_dijkstra_from_station(src_sid, allow_reverse_departure)
        target_conn = dst_orient.exit_conn
        if target_conn not in dist:
            return None

        # Reconstruct traversed tracks in forward travel order
        steps: list[tuple[str, bool]] = []
        cur = target_conn
        start_set = {src_orient.exit_conn}
        if allow_reverse_departure and src_orient.entry_conn:
            start_set.add(src_orient.entry_conn)

        guard_limit = len(self.tracks) * 2 + 10
        while cur not in start_set and cur in prev and guard_limit > 0:
            guard_limit -= 1
            prev_conn, track_id, is_fwd_spline = prev[cur]
            steps.append((track_id, is_fwd_spline))
            cur = prev_conn
        steps.reverse()

        track_ids = [t_id for t_id, _ in steps]
        polyline: list[Vec2M] = []
        if include_polyline:
            for track_id, is_fwd_spline in steps:
                pts = self.track_polylines_2d.get(track_id, [])
                ordered = pts if is_fwd_spline else list(reversed(pts))
                for pt in ordered:
                    if (
                        not polyline
                        or abs(polyline[-1].x - pt.x) > 0.05
                        or abs(polyline[-1].y - pt.y) > 0.05
                    ):
                        polyline.append(pt)

        return RailPathResult(
            src_station_id=src_sid,
            dst_station_id=dst_sid,
            distance_m=round(dist[target_conn], 2),
            track_ids=track_ids,
            polyline_2d=polyline,
            used_reverse_departure=used_rev.get(target_conn, False),
        )

    def compute_corridor_heatmap(self, trains: Any) -> dict[str, int]:
        """Count how many trains traverse each track actor_id along their directed loops.

        Accepts a `TrainAnalysisResult`, a sequence of `TrainDetail`, or a sequence
        of `TrainData`.
        """
        if hasattr(trains, "trains"):
            train_list = trains.trains
        else:
            train_list = list(trains) if trains is not None else []

        counts: dict[str, int] = {}
        for tr in train_list:
            # Handle both TrainDetail (schemas.py) and TrainData (domain_extract.py)
            is_push_pull = bool(getattr(tr, "is_push_pull", False))
            station_refs: list[str] = []
            if hasattr(tr, "stops") and tr.stops:
                station_refs = [
                    getattr(s, "station_id", "") or getattr(s, "station_identifier_path", "")
                    for s in tr.stops
                ]
            elif hasattr(tr, "timetable") and tr.timetable and tr.timetable.stops:
                station_refs = [s.station_identifier_path for s in tr.timetable.stops]

            if len(station_refs) < 2:
                continue

            visited_tracks_for_train: set[str] = set()
            n = len(station_refs)
            for i in range(n):
                path = self.shortest_path(
                    station_refs[i],
                    station_refs[(i + 1) % n],
                    allow_reverse_departure=is_push_pull,
                    include_polyline=False,
                )
                if path is not None:
                    visited_tracks_for_train.update(path.track_ids)

            for tid in visited_tracks_for_train:
                counts[tid] = counts.get(tid, 0) + 1

        self._corridor_heatmap = counts
        return counts

    def attach_trains_for_audit(self, trains: Iterable[Any]) -> None:
        """Attach trains so signal diagnostics include UNREACHABLE_STOP and missing switch checks."""
        self._trains_for_audit = list(trains)
        self._diagnostics_cache = None
        self._missing_switch_controls_cache = None

    def attach_switch_audit_context(
        self,
        *,
        trains: Any | None = None,
        stations: list[Any] | None = None,
        factories_result: Any | None = None,
    ) -> None:
        """Attach trains, stations, and factories context for missing switch blast-radius checks."""
        if trains is not None:
            self._trains_for_audit = (
                list(trains.trains) if hasattr(trains, "trains") else list(trains)
            )
        if stations is not None:
            self._stations_context = list(stations)
        if factories_result is not None:
            self._factories_context = factories_result
        self._diagnostics_cache = None
        self._missing_switch_controls_cache = None

    def _connection_world_pos_and_out_tangent(
        self, conn_id: str
    ) -> tuple[Vec3M, tuple[float, float]] | None:
        """Return exact spline-endpoint world position (m) and unit 2D outward tangent."""
        tid = self._conn_to_track.get(conn_id)
        tr = self.tracks.get(tid) if tid else None
        if tr is None:
            return None
        is_c0 = tr.connection_0 == conn_id
        if tr.spline_data:
            sp = tr.spline_data[0 if is_c0 else -1]
            w_cm = local_to_world_unreal(tr.pos_cm, tr.quat, sp.location)
            raw_t = sp.leave_tangent if is_c0 else sp.arrive_tangent
            wt = quat_rotate_vec(tr.quat, raw_t)
            if is_c0:
                wt = (-wt[0], -wt[1], -wt[2])
            norm = math.hypot(wt[0], wt[1])
            out_t = (wt[0] / norm, wt[1] / norm) if norm > 1e-6 else (0.0, 0.0)
        else:
            w_cm = tr.pos_cm
            out_t = (0.0, 0.0)
        px, py, pz = unreal_cm_to_m(w_cm)
        return Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)), out_t

    def _collect_branch_polyline_and_stations(
        self,
        branch_conn_id: str,
        parent_conn_id: str,
        parent_track_id: str,
        *,
        max_poly_tracks: int = 3,
        max_station_hops: int = 10,
    ) -> tuple[list[Vec2M], list[str], set[str]]:
        """Build short 2D spline polyline along a branch and collect nearby station names/IDs."""
        polyline: list[Vec2M] = []
        cur_entry = branch_conn_id
        seen_poly_tracks: set[str] = {parent_track_id}
        for step in range(max_poly_tracks):
            oe = self._other_end.get(cur_entry)
            if oe is None:
                break
            far_exit, tid, is_fwd_spline = oe
            if tid in seen_poly_tracks:
                break
            seen_poly_tracks.add(tid)
            pts = self.track_polylines_2d.get(tid, [])
            ordered = pts if is_fwd_spline else list(reversed(pts))
            for pt in ordered:
                if (
                    not polyline
                    or abs(polyline[-1].x - pt.x) > 0.05
                    or abs(polyline[-1].y - pt.y) > 0.05
                ):
                    polyline.append(pt)
            tr = self.tracks.get(tid)
            if tr is not None and tr.is_integrated:
                break
            far_obj = self.connections.get(far_exit)
            if far_obj is None or len(far_obj.connected_components) != 1:
                break
            nxt_entry = far_obj.connected_components[0]
            if nxt_entry == parent_conn_id:
                break
            cur_entry = nxt_entry

        # Map track_id -> StationOrientation for station discovery down this branch
        station_by_track: dict[str, StationOrientation] = {
            orient.track_id: orient
            for orient in self.station_orientations.values()
            if orient.track_id
        }

        def _bfs_stations(*, respect_signals: bool, hop_limit: int) -> tuple[list[str], set[str]]:
            names: list[str] = []
            sids: set[str] = set()
            q: deque[tuple[str, int]] = deque([(branch_conn_id, 0)])
            visited: set[str] = {branch_conn_id, parent_conn_id}
            while q:
                entry_c, depth = q.popleft()
                if depth > hop_limit:
                    continue
                oe = self._other_end.get(entry_c)
                if oe is None:
                    continue
                far_c, tid, _ = oe
                if tid == parent_track_id:
                    continue
                st_orient = station_by_track.get(tid)
                if st_orient is not None and st_orient.station_id not in sids:
                    sids.add(st_orient.station_id)
                    names.append(st_orient.name)
                    continue
                if depth >= hop_limit:
                    continue
                far_obj = self.connections.get(far_c)
                if far_obj is None:
                    continue
                for nb in far_obj.connected_components:
                    if nb in visited:
                        continue
                    if respect_signals and (far_c, nb) in self.blocked_transitions:
                        continue
                    visited.add(nb)
                    q.append((nb, depth + 1))
            return names, sids

        st_names, st_ids = _bfs_stations(respect_signals=True, hop_limit=max_station_hops)
        if not st_names:
            st_names, st_ids = _bfs_stations(respect_signals=False, hop_limit=min(5, max_station_hops))
        return polyline, st_names, st_ids

    @staticmethod
    def _extract_train_audit_records(trains_input: Any) -> list[dict[str, Any]]:
        """Normalize TrainDetail or TrainData objects into uniform dicts for switch pruning."""
        if trains_input is None:
            return []
        if hasattr(trains_input, "trains"):
            items = list(trains_input.trains)
        else:
            items = list(trains_input)

        records: list[dict[str, Any]] = []
        for tr in items:
            tid = getattr(tr, "train_id", None) or short_class_name(getattr(tr, "actor_id", ""))
            tname = str(getattr(tr, "name", tid))
            is_push_pull = bool(getattr(tr, "is_push_pull", False))
            self_driving = bool(
                getattr(tr, "self_driving_enabled", getattr(tr, "is_self_driving_enabled", False))
            )
            cur_stop_idx = 0
            stop_refs: list[str] = []
            if hasattr(tr, "stops") and tr.stops:
                stop_refs = [
                    str(getattr(s, "station_id", "") or getattr(s, "station_identifier_path", ""))
                    for s in tr.stops
                ]
                cur_stop_idx = int(getattr(tr, "current_stop_index", 0) or 0)
            elif hasattr(tr, "timetable") and tr.timetable and tr.timetable.stops:
                stop_refs = [str(s.station_identifier_path) for s in tr.timetable.stops]
                cur_stop_idx = int(getattr(tr.timetable, "current_stop", 0) or 0)

            records.append(
                {
                    "train_id": str(tid),
                    "name": tname,
                    "is_push_pull": is_push_pull,
                    "self_driving": self_driving,
                    "current_stop_index": cur_stop_idx,
                    "stop_refs": stop_refs,
                }
            )
        return records

    def detect_missing_switch_controls(
        self,
        *,
        trains: Any | None = None,
        stations: list[Any] | None = None,
        factories_result: Any | None = None,
    ) -> list[MissingSwitchControlDetail]:
        """Detect diverging Y-splits missing Build_RailroadSwitchControl_C and compute blast radius."""
        if self.controlled_connections is None:
            return []

        use_cache = trains is None and stations is None and factories_result is None
        if use_cache and self._missing_switch_controls_cache is not None:
            return list(self._missing_switch_controls_cache)

        controlled = self.controlled_connections
        audit_trains = self._extract_train_audit_records(
            trains if trains is not None else self._trains_for_audit
        )
        stations_ctx = stations if stations is not None else self._stations_context
        fac_ctx = factories_result if factories_result is not None else self._factories_context

        # Build station -> factory and station direction lookups for starved factory impact
        station_to_factory: dict[str, str] = {}
        station_direction: dict[str, str] = {}
        fac_by_id: dict[str, Any] = {}
        if fac_ctx is not None:
            raw_s2f = getattr(fac_ctx, "station_to_factory", None) or {}
            if isinstance(raw_s2f, dict):
                for sk, fid in raw_s2f.items():
                    rsid = self.resolve_station_id(str(sk)) or short_class_name(str(sk))
                    station_to_factory[rsid] = str(fid)
                    station_to_factory[str(sk)] = str(fid)
            fac_list = (
                getattr(fac_ctx, "all_factories", None)
                or getattr(fac_ctx, "factories", None)
                or getattr(fac_ctx, "summaries", None)
                or []
            )
            for fac in fac_list:
                fid = str(getattr(fac, "factory_id", ""))
                if fid:
                    fac_by_id[fid] = fac
                    for st_ref in list(getattr(fac, "attached_station_ids", None) or []) + list(
                        getattr(fac, "serving_stations", None) or []
                    ):
                        rsid = self.resolve_station_id(str(st_ref)) or short_class_name(str(st_ref))
                        station_to_factory.setdefault(rsid, fid)
        if stations_ctx:
            for st in stations_ctx:
                sid = str(getattr(st, "station_id", ""))
                if not sid:
                    continue
                pfid = getattr(st, "parent_factory_id", None)
                if pfid:
                    station_to_factory[sid] = str(pfid)
                pdir = getattr(st, "physical_direction", None)
                if pdir:
                    station_direction[sid] = str(pdir)

        # Pre-resolve unpruned train leg reachability once (reuses self._dijkstra_cache)
        resolved_train_legs: list[tuple[dict[str, Any], list[tuple[str, str]]]] = []
        for rec in audit_trains:
            srefs = rec["stop_refs"]
            if len(srefs) < 2:
                continue
            sids = [self.resolve_station_id(r) for r in srefs]
            valid_legs: list[tuple[str, str]] = []
            n = len(sids)
            for i in range(n):
                s1 = sids[i]
                s2 = sids[(i + 1) % n]
                if not s1 or not s2 or s1 == s2:
                    continue
                p = self.shortest_path(
                    s1,
                    s2,
                    allow_reverse_departure=rec["is_push_pull"],
                    include_polyline=False,
                )
                if p is not None:
                    valid_legs.append((s1, s2))
            if valid_legs:
                resolved_train_legs.append((rec, valid_legs))

        detected: list[MissingSwitchControlDetail] = []
        direct_fids_map: dict[str, set[str]] = {}

        # Sort deterministically by connection component_id
        for conn_id in sorted(self.connections.keys()):
            conn = self.connections[conn_id]
            if len(conn.connected_components) < 2:
                continue
            if conn_id in controlled:
                continue
            parent_track_id = self._conn_to_track.get(conn_id)
            if not parent_track_id or parent_track_id not in self.tracks:
                continue

            # Exclude joints already controlled on a directly connected stem connection
            if any(nb in controlled for nb in conn.connected_components):
                continue

            geom = self._connection_world_pos_and_out_tangent(conn_id)
            if geom is None:
                continue
            pos_m, out_t = geom

            # Strictly require a facing diverging split in the directed rail graph:
            # 1) Traffic can enter parent_track from opposite(conn_id) (or it is a terminus start),
            # 2) At least 2 distinct branches in mConnectedComponents continue forward (dot > 0.25)
            #    AND are reachable via legal outgoing directed edges (conn_id -> nb) respecting
            #    one-way signals. Trailing-point merges (where signals block outgoing travel from
            #    conn_id into the branches, such as VF's south exit 2146745162.TrackConnection1)
            #    have 0 legal outgoing branches and are cleanly ignored.
            opp_info = self._other_end.get(conn_id)
            if opp_info is not None:
                opp_conn_id = opp_info[0]
                opp_obj = self.connections.get(opp_conn_id)
                if opp_obj is not None and opp_obj.connected_components:
                    can_enter_from_opp = any(
                        (prev_c, opp_conn_id) not in self.blocked_transitions
                        for prev_c in opp_obj.connected_components
                    )
                    if not can_enter_from_opp:
                        continue

            legal_forward_branches = 0
            for nb in conn.connected_components:
                if (conn_id, nb) in self.blocked_transitions:
                    continue
                nb_geom = self._connection_world_pos_and_out_tangent(nb)
                if nb_geom is None:
                    continue
                _, nb_out_t = nb_geom
                if out_t == (0.0, 0.0) or nb_out_t == (0.0, 0.0):
                    legal_forward_branches += 1
                else:
                    dot = -(out_t[0] * nb_out_t[0] + out_t[1] * nb_out_t[1])
                    if dot > 0.25:
                        legal_forward_branches += 1
            if legal_forward_branches < 2:
                continue

            # Detect signals sitting on or referencing this joint (<= 5.5m)
            nearby_sig_ids: list[str] = []
            seen_sigs: set[str] = set()
            for sig in self.signals_by_guarded.get(conn_id, []):
                if sig.actor_id not in seen_sigs:
                    seen_sigs.add(sig.actor_id)
                    nearby_sig_ids.append(sig.actor_id)
            for sig in self.signals_by_observed.get(conn_id, []):
                if sig.actor_id not in seen_sigs:
                    seen_sigs.add(sig.actor_id)
                    nearby_sig_ids.append(sig.actor_id)
            for sig in self.signals:
                if sig.actor_id in seen_sigs:
                    continue
                sx, sy, _sz = unreal_cm_to_m(sig.pos_cm)
                if math.hypot(sx - pos_m.x, sy - pos_m.y) <= 5.5:
                    seen_sigs.add(sig.actor_id)
                    nearby_sig_ids.append(sig.actor_id)
            has_signal_on_joint = bool(nearby_sig_ids)

            # Build branch details (Branch 0 = forced default, Branch 1+ = blocked)
            branches: list[MissingSwitchBranchDetail] = []
            branch_1_plus_sids: set[str] = set()
            for b_idx, nb_conn_id in enumerate(conn.connected_components):
                b_track_id = self._conn_to_track.get(nb_conn_id, "")
                poly, sample_names, b_sids = self._collect_branch_polyline_and_stations(
                    nb_conn_id, conn_id, parent_track_id
                )
                if b_idx >= 1:
                    branch_1_plus_sids.update(b_sids)
                branches.append(
                    MissingSwitchBranchDetail(
                        branch_index=b_idx,
                        track_actor_id=b_track_id,
                        connection_id=nb_conn_id,
                        is_forced_default=(b_idx == 0),
                        is_blocked=(b_idx >= 1),
                        polyline_m=poly,
                        sample_station_names=sample_names,
                    )
                )

            # Prune outgoing diverging edges (conn_id -> branches[1..])
            pruned_edges = {(conn_id, nb) for nb in conn.connected_components[1:]}

            # Temporarily prune Branch 1+ outgoing edges without losing unpruned cache
            cutoff_sid_set: set[str] = set()
            cutoff_station_ids: list[str] = []
            trapped_train_ids: list[str] = []
            trapped_train_names: list[str] = []
            trapped_train_recs: list[dict[str, Any]] = []
            seen_trapped_tids: set[str] = set()

            orig_blocked = self.blocked_transitions
            orig_cache = self._dijkstra_cache
            try:
                self.blocked_transitions = orig_blocked | pruned_edges
                self._dijkstra_cache = {}

                for rec, valid_legs in resolved_train_legs:
                    train_broken = False
                    for s1, s2 in valid_legs:
                        p_after = self.shortest_path(
                            s1,
                            s2,
                            allow_reverse_departure=rec["is_push_pull"],
                            include_polyline=False,
                        )
                        if p_after is None:
                            train_broken = True
                            cut_sid = (
                                s1
                                if (s1 in branch_1_plus_sids and s2 not in branch_1_plus_sids)
                                else s2
                            )
                            if cut_sid not in cutoff_sid_set:
                                cutoff_sid_set.add(cut_sid)
                                cutoff_station_ids.append(cut_sid)

                    if train_broken and rec["self_driving"] and rec["train_id"] not in seen_trapped_tids:
                        seen_trapped_tids.add(rec["train_id"])
                        trapped_train_ids.append(rec["train_id"])
                        trapped_train_names.append(rec["name"])
                        trapped_train_recs.append(rec)

                # Also check unrouted stations down Branch 1+ against an external anchor station
                remaining_b1_sids = [
                    sid for sid in sorted(branch_1_plus_sids) if sid not in cutoff_sid_set
                ]
                if remaining_b1_sids:
                    anchor_sids = [
                        sid
                        for sid in self.station_orientations
                        if sid not in branch_1_plus_sids
                    ][:4]
                    for b1_sid in remaining_b1_sids:
                        was_connected = False
                        still_connected = False
                        for anc in anchor_sids:
                            self.blocked_transitions = orig_blocked
                            self._dijkstra_cache = orig_cache
                            p_in_before = self.shortest_path(anc, b1_sid, include_polyline=False)
                            self.blocked_transitions = orig_blocked | pruned_edges
                            self._dijkstra_cache = {}
                            if p_in_before is not None:
                                was_connected = True
                                if self.shortest_path(anc, b1_sid, include_polyline=False) is not None:
                                    still_connected = True
                                break
                        if was_connected and not still_connected:
                            cutoff_sid_set.add(b1_sid)
                            cutoff_station_ids.append(b1_sid)
            finally:
                self.blocked_transitions = orig_blocked
                self._dijkstra_cache = orig_cache

            # Classification gate (zero false positives on benign merges / bypass splits):
            # Require either a signal directly on the split joint OR at least one cut-off station.
            if not has_signal_on_joint and not cutoff_station_ids:
                continue

            cutoff_station_names = [
                self.station_orientations[sid].name
                if sid in self.station_orientations
                else sid
                for sid in cutoff_station_ids
            ]

            # Highlight self-driving trains whose current_stop_index actively targets a cut-off station
            actively_targeting: list[str] = []
            for rec in trapped_train_recs:
                srefs = rec["stop_refs"]
                cidx = rec["current_stop_index"]
                if srefs and 0 <= cidx < len(srefs):
                    cur_sid = self.resolve_station_id(srefs[cidx])
                    if cur_sid and cur_sid in cutoff_sid_set:
                        actively_targeting.append(rec["name"])

            # Collect downstream starved factories
            starved_factory_ids: list[str] = []
            starved_factory_names: list[str] = []
            seen_fids: set[str] = set()
            direct_fids: set[str] = set()

            def _is_factory_starved(fac_obj: Any, *, allow_warning: bool) -> bool:
                if fac_obj is None or bool(getattr(fac_obj, "is_legacy", False)):
                    return False
                health = str(getattr(fac_obj, "health_status", "healthy"))
                avg_eff = float(getattr(fac_obj, "avg_efficiency", 100.0))
                machines = getattr(fac_obj, "machines", None) or []
                has_starving_m = any(
                    getattr(m, "health_status", "") == "starving" for m in machines
                )
                if has_starving_m or health in ("critical", "degraded") or avg_eff < 50.0:
                    return True
                if allow_warning and health == "warning":
                    return True
                return False

            # 1. Factories directly attached to cut-off stations
            for csid in cutoff_station_ids:
                fid = station_to_factory.get(csid)
                if not fid or fid in seen_fids:
                    continue
                fac_obj = fac_by_id.get(fid)
                if _is_factory_starved(fac_obj, allow_warning=True):
                    seen_fids.add(fid)
                    direct_fids.add(fid)
                    starved_factory_ids.append(fid)
                    starved_factory_names.append(str(getattr(fac_obj, "name", fid)))

            # 2. Factories whose import/mixed stations are served by trapped trains and currently starving
            for rec in trapped_train_recs:
                for sref in rec["stop_refs"]:
                    sid = self.resolve_station_id(sref)
                    if not sid:
                        continue
                    sdir = station_direction.get(sid, "")
                    if sdir and sdir not in ("import", "mixed"):
                        continue
                    fid = station_to_factory.get(sid)
                    if not fid or fid in seen_fids:
                        continue
                    fac_obj = fac_by_id.get(fid)
                    if _is_factory_starved(fac_obj, allow_warning=False):
                        seen_fids.add(fid)
                        starved_factory_ids.append(fid)
                        starved_factory_names.append(str(getattr(fac_obj, "name", fid)))

            region_label = classify_region_label(pos_m.x, pos_m.y)
            severity: AlertSeverity = "critical" if trapped_train_ids else "warning"
            switch_id = f"{short_class_name(parent_track_id)}:{short_class_name(conn_id)}"
            direct_fids_map[switch_id] = direct_fids

            # Plain-English summary (strictly zero em-dashes)
            loc_anchor = (
                starved_factory_names[0]
                if starved_factory_names
                else (
                    cutoff_station_names[0]
                    if cutoff_station_names
                    else (region_label or f"({pos_m.x:.0f}m, {pos_m.y:.0f}m)")
                )
            )
            sig_clause = (
                f" (signal {short_class_name(nearby_sig_ids[0])} sits directly on the fork)"
                if nearby_sig_ids
                else ""
            )
            b0_label = (
                ", ".join(branches[0].sample_station_names[:2])
                if branches and branches[0].sample_station_names
                else short_class_name(branches[0].track_actor_id)
                if branches
                else "Branch 0"
            )
            b1_label = (
                ", ".join(cutoff_station_names[:2])
                if cutoff_station_names
                else (
                    ", ".join(branches[1].sample_station_names[:2])
                    if len(branches) > 1 and branches[1].sample_station_names
                    else "Branch 1+"
                )
            )
            impact_parts: list[str] = []
            if trapped_train_names:
                t_preview = ", ".join(trapped_train_names[:4])
                impact_parts.append(f"{len(trapped_train_names)} trapped train(s) ({t_preview})")
            if starved_factory_names:
                f_preview = ", ".join(starved_factory_names[:4])
                impact_parts.append(f"{len(starved_factory_names)} starved factory(s) ({f_preview})")
            impact_str = (
                f" Impacting {' and '.join(impact_parts)}."
                if impact_parts
                else " No active train timetable currently routes through the blocked branch."
            )
            summary = (
                f"Broken Y-switch near {loc_anchor}: missing Railroad Switch Control{sig_clause}. "
                f"Trains are forced down Branch 0 ({b0_label}), cutting off Branch 1+ ({b1_label})."
                f"{impact_str}"
            )

            detected.append(
                MissingSwitchControlDetail(
                    switch_id=switch_id,
                    connection_id=conn_id,
                    parent_track_id=parent_track_id,
                    pos_m=pos_m,
                    region_label=region_label,
                    severity=severity,
                    nearby_signal_ids=nearby_sig_ids,
                    branches=branches,
                    cutoff_station_ids=cutoff_station_ids,
                    cutoff_station_names=cutoff_station_names,
                    trapped_train_ids=trapped_train_ids,
                    trapped_train_names=trapped_train_names,
                    actively_targeting_train_names=actively_targeting,
                    starved_factory_ids=starved_factory_ids,
                    starved_factory_names=starved_factory_names,
                    summary=summary,
                )
            )

        detected.sort(
            key=lambda sw: (
                0 if sw.severity == "critical" else 1,
                -len(sw.trapped_train_ids),
                -len(sw.starved_factory_ids),
                sw.switch_id,
            )
        )
        self._switch_direct_factory_ids = direct_fids_map
        if use_cache:
            self._missing_switch_controls_cache = list(detected)
        return detected

    def _compute_two_way_tracks(self) -> set[str]:
        """Identify tracks that are reachable in both travel directions or carry bidirectional signals."""
        two_way: set[str] = set()
        for sig in self.signals:
            if sig.actor_id in self.bidirectional_signal_ids:
                for c in (*sig.guarded_connections, *sig.observed_connections):
                    tid = self._conn_to_track.get(c)
                    if tid:
                        two_way.add(tid)

        # Also check tracks where both ends can reach each other via opposite-direction links
        # without being blocked by signals (e.g., dead-end push-pull spurs)
        for st in self.station_orientations.values():
            if not st.entry_conn or not st.exit_conn:
                continue
            exit_c = self.connections.get(st.exit_conn)
            entry_c = self.connections.get(st.entry_conn)
            # Dead-end terminus station: only entry side connected -> spur is two-way
            if (
                (exit_c is None or len(exit_c.connected_components) == 0)
                and entry_c is not None
                and len(entry_c.connected_components) > 0
            ):
                if st.track_id:
                    two_way.add(st.track_id)
                cur = st.entry_conn
                visited_t: set[str] = {st.track_id} if st.track_id else set()
                for _ in range(12):
                    c_obj = self.connections.get(cur)
                    if c_obj is None or len(c_obj.connected_components) != 1:
                        break
                    nb = c_obj.connected_components[0]
                    oe = self._other_end.get(nb)
                    if oe is None or oe[1] in visited_t:
                        break
                    visited_t.add(oe[1])
                    two_way.add(oe[1])
                    cur = oe[0]
        return two_way

    def _signal_heading_deg(self, sig: RailSignalData) -> float:
        """Compute signal facing heading in degrees from guarded->observed or actor quaternion."""
        # Prefer actor forward vector from quaternion
        fwd = quat_rotate_vec(sig.quat, (1.0, 0.0, 0.0))
        if math.hypot(fwd[0], fwd[1]) > 1e-4:
            return round(heading_deg_from_xy(fwd[0], fwd[1]), 1)
        return 0.0

    def get_diagnostics(self, trains: Any | None = None) -> RailDiagnosticsResponse:
        """Run M6 rail signal audit rules and return RailDiagnosticsResponse."""
        if trains is None and self._diagnostics_cache is not None:
            return self._diagnostics_cache

        issues: list[RailSignalIssue] = []
        issue_track_ids: set[str] = set()
        two_way_tracks = self._compute_two_way_tracks()

        # Rule 1: AMBIGUOUS_STATION_DIRECTION
        for st_raw in self.stations_raw:
            sid = canonical_station_id(st_raw.actor_id)
            orient = self.station_orientations.get(sid)
            if orient and orient.direction_ambiguous:
                px, py, pz = unreal_cm_to_m(st_raw.pos_cm)
                issues.append(
                    RailSignalIssue(
                        code="AMBIGUOUS_STATION_DIRECTION",
                        severity="warning",
                        title=f"Ambiguous station direction: {st_raw.name}",
                        detail=(
                            f"Station {st_raw.name} quaternion forward vector did not align "
                            f"cleanly with its integrated track (dot={orient.alignment_dot:.2f})."
                        ),
                        inferred=True,
                        pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
                        actor_id=st_raw.actor_id,
                        station_id=sid,
                    )
                )
                if orient.track_id:
                    issue_track_ids.add(orient.track_id)

        # Helper: check if a connection is a junction (splits or merges >= 2 tracks)
        junction_conns: set[str] = {
            cid for cid, c in self.connections.items() if len(c.connected_components) >= 2
        }

        # Rule 2 & 3: Path signals before complex junctions & block signals after junctions (M6)
        checked_junction_entries: set[str] = set()
        checked_junction_exits: set[str] = set()

        for j_conn_id in junction_conns:
            j_conn = self.connections[j_conn_id]
            j_track_id = self._conn_to_track.get(j_conn_id)
            j_track = self.tracks.get(j_track_id) if j_track_id else None
            if j_track is None or j_track.is_integrated:
                continue

            # Determine if this junction connects to another junction directly (interlocking / Y-crossing)
            # or splits into >=2 branches that merge elsewhere.
            branch_tracks = [self._conn_to_track.get(nb) for nb in j_conn.connected_components]
            valid_branches = [bt for bt in branch_tracks if bt]
            if len(valid_branches) < 2:
                continue

            # Check if a signal guards j_conn_id entering the junction
            guarding_sigs = self.signals_by_guarded.get(j_conn_id, [])
            if j_conn_id not in checked_junction_entries and guarding_sigs:
                checked_junction_entries.add(j_conn_id)
                # If a block signal guards a multi-way diverging switch into another junction block,
                # recommend a Path Signal before the junction.
                leads_to_interlocking = False
                for nb in j_conn.connected_components:
                    oe = self._other_end.get(nb)
                    if oe is not None:
                        far_conn = self.connections.get(oe[0])
                        if far_conn is not None and len(far_conn.connected_components) >= 2:
                            leads_to_interlocking = True
                            break
                if leads_to_interlocking and not any(s.is_path_signal for s in guarding_sigs):
                    sig0 = guarding_sigs[0]
                    px, py, pz = unreal_cm_to_m(sig0.pos_cm)
                    issues.append(
                        RailSignalIssue(
                            code="MISSING_PATH_BEFORE_JUNCTION",
                            severity="info",
                            title="Block signal before interlocking junction",
                            detail=(
                                f"Signal {short_class_name(sig0.actor_id)} guards an entry into "
                                "a multi-switch junction using a Block Signal instead of a Path Signal."
                            ),
                            inferred=True,
                            pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
                            actor_id=sig0.actor_id,
                        )
                    )
                    issue_track_ids.add(j_track.actor_id)

            # If a path signal guards entry into this junction, every outgoing branch exit must
            # have a block signal guarding its exit out of the junction.
            if any(s.is_path_signal for s in guarding_sigs):
                for nb in j_conn.connected_components:
                    oe = self._other_end.get(nb)
                    if oe is None:
                        continue
                    far_exit_conn, branch_tid, _ = oe
                    if far_exit_conn in checked_junction_exits:
                        continue
                    checked_junction_exits.add(far_exit_conn)
                    exit_sigs = self.signals_by_guarded.get(far_exit_conn, [])
                    if not any(not s.is_path_signal for s in exit_sigs):
                        b_track = self.tracks.get(branch_tid)
                        px, py, pz = unreal_cm_to_m(b_track.pos_cm) if b_track else (0.0, 0.0, 0.0)
                        issues.append(
                            RailSignalIssue(
                                code="MISSING_BLOCK_AFTER_JUNCTION",
                                severity="warning",
                                title="Missing block signal after path-signaled junction",
                                detail=(
                                    f"Branch {short_class_name(branch_tid)} leaves a path-signaled "
                                    "junction without a clearing Block Signal."
                                ),
                                inferred=True,
                                pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
                                actor_id=branch_tid,
                            )
                        )
                        issue_track_ids.add(branch_tid)

        # Rule 4: UNPAIRED_TWO_WAY_SIGNAL (only on tracks detected as two-way sections)
        for sig in self.signals:
            if sig.actor_id in self.bidirectional_signal_ids:
                continue
            touched_tracks = {
                self._conn_to_track.get(c)
                for c in (*sig.guarded_connections, *sig.observed_connections)
            }
            if any(tid in two_way_tracks for tid in touched_tracks if tid):
                px, py, pz = unreal_cm_to_m(sig.pos_cm)
                issues.append(
                    RailSignalIssue(
                        code="UNPAIRED_TWO_WAY_SIGNAL",
                        severity="warning",
                        title=f"Unpaired signal on two-way section: {short_class_name(sig.actor_id)}",
                        detail=(
                            "Signal sits on a two-way track section without a paired opposite-facing "
                            "signal, blocking reverse travel."
                        ),
                        inferred=True,
                        pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
                        actor_id=sig.actor_id,
                    )
                )
                for tid in touched_tracks:
                    if tid:
                        issue_track_ids.add(tid)

        # Rule 5: MISSING_STATION_EXIT_SIGNAL
        # Walk up to 2 track segments forward from station exit_conn; if we hit a junction
        # before encountering any signal guarding our direction of travel, flag it.
        for st_raw in self.stations_raw:
            sid = canonical_station_id(st_raw.actor_id)
            orient = self.station_orientations.get(sid)
            if orient is None or not orient.exit_conn:
                continue
            exit_c = self.connections.get(orient.exit_conn)
            if exit_c is None or not exit_c.connected_components:
                # Dead-end terminus (push-pull); no forward exit track
                continue

            found_exit_signal = False
            hit_junction_before_signal = False
            cur_exit = orient.exit_conn
            for _step in range(3):
                if self.signals_by_guarded.get(cur_exit):
                    found_exit_signal = True
                    break
                c_obj = self.connections.get(cur_exit)
                if c_obj is None or not c_obj.connected_components:
                    break
                if len(c_obj.connected_components) >= 2:
                    hit_junction_before_signal = True
                    break
                nb = c_obj.connected_components[0]
                if (cur_exit, nb) in self.allowed_signal_transitions:
                    found_exit_signal = True
                    break
                oe = self._other_end.get(nb)
                if oe is None:
                    break
                cur_exit = oe[0]

            if hit_junction_before_signal and not found_exit_signal:
                px, py, pz = unreal_cm_to_m(st_raw.pos_cm)
                issues.append(
                    RailSignalIssue(
                        code="MISSING_STATION_EXIT_SIGNAL",
                        severity="warning",
                        title=f"Missing exit signal after station: {st_raw.name}",
                        detail=(
                            f"Station {st_raw.name} merges into a rail junction before any "
                            "outgoing block or path signal."
                        ),
                        inferred=True,
                        pos_m=Vec3M(x=round(px, 2), y=round(py, 2), z=round(pz, 2)),
                        actor_id=st_raw.actor_id,
                        station_id=sid,
                    )
                )
                if orient.track_id:
                    issue_track_ids.add(orient.track_id)

        # Rule 6: UNREACHABLE_STOP across all known trains
        audit_trains = trains if trains is not None else self._trains_for_audit
        if hasattr(audit_trains, "trains"):
            audit_trains = audit_trains.trains
        for tr in audit_trains or []:
            is_push_pull = bool(getattr(tr, "is_push_pull", False))
            tr_id = getattr(tr, "train_id", None) or short_class_name(getattr(tr, "actor_id", ""))
            tr_name = getattr(tr, "name", tr_id)
            stop_refs: list[str] = []
            if hasattr(tr, "stops") and tr.stops:
                stop_refs = [
                    getattr(s, "station_id", "") or getattr(s, "station_identifier_path", "")
                    for s in tr.stops
                ]
            elif hasattr(tr, "timetable") and tr.timetable and tr.timetable.stops:
                stop_refs = [s.station_identifier_path for s in tr.timetable.stops]

            n = len(stop_refs)
            if n < 2:
                continue
            for i in range(n):
                src_ref = stop_refs[i]
                dst_ref = stop_refs[(i + 1) % n]
                path = self.shortest_path(
                    src_ref,
                    dst_ref,
                    allow_reverse_departure=is_push_pull,
                    include_polyline=False,
                )
                if path is None:
                    src_o = self.get_station_orientation(src_ref)
                    dst_o = self.get_station_orientation(dst_ref)
                    src_name = src_o.name if src_o else src_ref
                    dst_name = dst_o.name if dst_o else dst_ref
                    issues.append(
                        RailSignalIssue(
                            code="UNREACHABLE_STOP",
                            severity="critical",
                            title=f"Unreachable stop on {tr_name}: {src_name} -> {dst_name}",
                            detail=(
                                f"Train {tr_name} has no legal directed rail path from stop {i} "
                                f"({src_name}) to stop {(i + 1) % n} ({dst_name})."
                            ),
                            inferred=False,
                            station_id=dst_o.station_id if dst_o else None,
                            train_id=tr_id,
                        )
                    )

        # Rule 7: MISSING_RAILROAD_SWITCH_CONTROL (static Y-split detector + graph pruning)
        missing_switches = self.detect_missing_switch_controls(
            trains=trains if trains is not None else None,
        )
        for sw in missing_switches:
            issues.append(
                RailSignalIssue(
                    code="MISSING_RAILROAD_SWITCH_CONTROL",
                    severity=sw.severity,
                    title=f"Missing Railroad Switch Control ({sw.switch_id})",
                    detail=sw.summary,
                    inferred=False,
                    pos_m=sw.pos_m,
                    actor_id=sw.parent_track_id,
                    station_id=sw.cutoff_station_ids[0] if sw.cutoff_station_ids else None,
                    train_id=sw.trapped_train_ids[0] if sw.trapped_train_ids else None,
                )
            )
            issue_track_ids.add(sw.parent_track_id)
            for b in sw.branches:
                if b.track_actor_id:
                    issue_track_ids.add(b.track_actor_id)

        # Build segment summaries
        segments: list[RailSegmentSummary] = []
        total_length_m = 0.0
        for tid, tr in self.tracks.items():
            length_m = self.track_lengths_m.get(tid, 0.0)
            total_length_m += length_m
            segments.append(
                RailSegmentSummary(
                    actor_id=tid,
                    length_m=round(length_m, 2),
                    is_bidirectional=(tid in two_way_tracks),
                    signal_count=len(self.signals_by_track.get(tid, [])),
                    traffic_trains=self._corridor_heatmap.get(tid, 0),
                )
            )

        self._issue_track_ids = issue_track_ids
        resp = RailDiagnosticsResponse(
            snapshot_id=self.snapshot_id,
            save_hash=self.save_hash,
            total_tracks=len(self.tracks),
            total_length_m=round(total_length_m, 2),
            block_signals=sum(1 for s in self.signals if not s.is_path_signal),
            path_signals=sum(1 for s in self.signals if s.is_path_signal),
            bidirectional_pairs=self.bidirectional_pairs_count,
            stations_count=len(self.stations_raw),
            issues=issues,
            segments=segments,
            missing_switch_controls=missing_switches,
        )
        if trains is None:
            self._diagnostics_cache = resp
        return resp

    def get_map_tracks(
        self,
        traffic_heatmap: dict[str, int] | None = None,
    ) -> list[dict[str, Any]]:
        """Return map-ready track dicts matching `MapRailTrack` schema."""
        heatmap = traffic_heatmap if traffic_heatmap is not None else self._corridor_heatmap
        issue_tracks = getattr(self, "_issue_track_ids", set())
        result: list[dict[str, Any]] = []
        for tid, tr in self.tracks.items():
            pts = self.track_polylines_2d.get(tid, [])
            result.append(
                {
                    "actor_id": tid,
                    "points": [{"x": p.x, "y": p.y} for p in pts],
                    "length_m": round(self.track_lengths_m.get(tid, 0.0), 2),
                    "traffic_count": int(heatmap.get(tid, 0)),
                    "has_signal_issue": tid in issue_tracks,
                }
            )
        return result

    def get_map_signals(self) -> list[dict[str, Any]]:
        """Return map-ready signal dicts matching `MapRailSignal` schema."""
        result: list[dict[str, Any]] = []
        for sig in self.signals:
            mx, my = unreal_to_map_2d(sig.pos_cm)
            result.append(
                {
                    "actor_id": sig.actor_id,
                    "pos_m": {"x": round(mx, 2), "y": round(my, 2)},
                    "heading_deg": self._signal_heading_deg(sig),
                    "is_path_signal": sig.is_path_signal,
                    "is_bidirectional": sig.actor_id in self.bidirectional_signal_ids,
                    "aspect": "unknown",
                    "inferred": True,
                }
            )
        return result


def build_rail_graph(
    world: SaveWorld,
    *,
    snapshot_id: int = 0,
    save_hash: str | None = None,
    tracks: list[RailTrackData] | None = None,
    connections: list[RailTrackConnectionData] | None = None,
    signals: list[RailSignalData] | None = None,
    stations: list[TrainStationData] | None = None,
    platforms: list[TrainPlatformData] | None = None,
    platform_conns: dict[str, PlatformConnectionData] | None = None,
    trains: list[TrainData] | None = None,
    controlled_connections: set[str] | None = None,
) -> RailGraph:
    """Build an exact directed RailGraph from a SaveWorld."""
    p_conns = (
        platform_conns if platform_conns is not None else extract_platform_connections(world)
    )
    plats = (
        platforms
        if platforms is not None
        else extract_train_platforms(world, include_inventories=False)
    )
    st_list = (
        stations
        if stations is not None
        else extract_train_stations(world, platforms=plats, platform_conns=p_conns)
    )
    tr_list = tracks if tracks is not None else extract_rail_tracks(world)
    conn_list = connections if connections is not None else extract_track_connections(world)
    sig_list = signals if signals is not None else extract_rail_signals(world)
    ctrl_conns = (
        controlled_connections
        if controlled_connections is not None
        else extract_controlled_rail_connections(world)
    )

    return RailGraph(
        snapshot_id=snapshot_id,
        save_hash=save_hash or world.md5_hex,
        tracks=tr_list,
        connections=conn_list,
        signals=sig_list,
        stations=st_list,
        platform_conns=p_conns,
        trains=trains,
        controlled_connections=ctrl_conns,
    )


__all__ = [
    "RailGraph",
    "RailPathResult",
    "StationOrientation",
    "build_rail_graph",
    "canonical_station_id",
    "compute_track_hermite_length_m",
    "evaluate_hermite_derivative",
    "evaluate_hermite_point",
    "hermite_segment_arc_length_cm",
    "sample_track_polyline_2d",
]
