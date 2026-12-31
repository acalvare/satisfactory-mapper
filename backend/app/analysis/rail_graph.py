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
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.parser.domain_extract import (
    PlatformConnectionData,
    RailSignalData,
    RailTrackConnectionData,
    RailTrackData,
    SplinePointData,
    TrainData,
    TrainPlatformData,
    TrainStationData,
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
        self._trains_for_audit: list[TrainData] = list(trains) if trains is not None else []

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

    def attach_trains_for_audit(self, trains: Iterable[TrainData]) -> None:
        """Attach trains so signal diagnostics include UNREACHABLE_STOP checks."""
        self._trains_for_audit = list(trains)
        self._diagnostics_cache = None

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

    return RailGraph(
        snapshot_id=snapshot_id,
        save_hash=save_hash or world.md5_hex,
        tracks=tr_list,
        connections=conn_list,
        signals=sig_list,
        stations=st_list,
        platform_conns=p_conns,
        trains=trains,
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
