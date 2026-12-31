"""Golden parser tests against real local Satisfactory 1.2.6 saves.

Operates strictly read-only on local fixtures via conftest.py
(data/test-saves/latest.sav and older.sav). Never touches /mnt/unraid or /mnt/c.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from app.parser.domain_extract import (
    extract_belts,
    extract_factory_buildings,
    extract_factory_connections,
    extract_lifts,
    extract_pipe_connections,
    extract_pipe_networks,
    extract_pipes,
    extract_power_circuits,
    extract_power_info,
    extract_rail_signals,
    extract_rail_tracks,
    extract_railroad_subsystem,
    extract_railroad_vehicles,
    extract_resource_nodes,
    extract_timetables,
    extract_track_connections,
    extract_train_platforms,
    extract_train_stations,
    extract_trains,
    local_to_world_three,
    quat_inverse,
    quat_rotate_vec,
    unreal_to_three_pos,
    unreal_to_three_quat,
)
from app.parser.reader import (
    read_save_header_from_file,
    verify_save_hash_md5,
)
from app.parser.save_model import (
    ByteSpanIndex,
    SaveWorld,
    parse_save_in_subprocess,
)


@pytest.fixture(scope="module")
def latest_world(latest_sav_path: Path) -> SaveWorld:
    return SaveWorld.from_file(latest_sav_path, use_cache=False)


# ---------------------------------------------------------------------------
# 1. Header, MD5, Chunks, and Full Body Walk (Golden Counts)
# ---------------------------------------------------------------------------


def test_header_md5_chunks_and_body_golden_counts(
    latest_sav_path: Path, latest_world: SaveWorld
) -> None:
    hdr = latest_world.header
    assert hdr.save_header_version == 14
    assert hdr.save_version == 60
    assert hdr.build_version == 588266
    assert hdr.header_end == 158
    assert hdr.save_data_hash_valid == 1
    assert hdr.save_data_hash_hex == "d3765babe7e7387ff84782f1c35184c9"

    # Header-only fast file reader must match full read
    fast_hdr = read_save_header_from_file(latest_sav_path)
    assert fast_hdr.save_header_version == hdr.save_header_version
    assert fast_hdr.save_version == hdr.save_version
    assert fast_hdr.build_version == hdr.build_version
    assert fast_hdr.save_name == hdr.save_name
    assert fast_hdr.save_data_hash_hex == hdr.save_data_hash_hex
    assert fast_hdr.header_end == hdr.header_end

    # MD5 integrity check
    assert latest_world.md5_hex == "d3765babe7e7387ff84782f1c35184c9"
    assert latest_world.md5_matches is True
    raw = latest_sav_path.read_bytes()
    digest, matches = verify_save_hash_md5(raw, hdr)
    assert digest == "d3765babe7e7387ff84782f1c35184c9"
    assert matches is True

    # Chunks & body size & exact EOF
    assert len(latest_world.chunks) == 1084
    assert len(latest_world.body) == 141_999_348
    assert latest_world.eof_aligned is True
    assert latest_world.index.eof_exact is True
    assert latest_world.index.body_size_offset == 0
    assert latest_world.index.body_size == 141_999_340

    # Validation grids, sublevels (v60 / v52), sublevel objects, persistent objects
    assert len(latest_world.validation_grids) == 7
    assert len(latest_world.sublevels) == 3981
    assert latest_world.sublevels_v60_count == 3946
    assert latest_world.sublevels_v52_count == 35
    assert latest_world.sublevel_object_count == 14900
    assert latest_world.index.persistent_object_count == 112106
    assert len(latest_world.index.objects) == 112106


# ---------------------------------------------------------------------------
# 2. ByteSpanIndex, Compact Cache, Native Blob Skip, Subprocess Wrapper
# ---------------------------------------------------------------------------


def test_byte_span_index_and_cache_roundtrip(
    latest_world: SaveWorld, tmp_path: Path
) -> None:
    idx = latest_world.index
    assert idx.header_end == 158
    assert idx.body_size_offset == 0
    assert idx.persistent_start > 0
    assert idx.persistent_header_len_offset == idx.persistent_start
    assert idx.persistent_data_len_offset > idx.persistent_header_len_offset
    assert idx.persistent_data_end > idx.persistent_data_len_offset

    # Verify per-object payload spans populate cleanly for a timetable
    tt_idxs = latest_world.indices_for_class("FGRailroadTimeTable")
    assert len(tt_idxs) == 34
    span = latest_world.resolve_payload_spans(tt_idxs[0])
    assert span.obj_record_start > idx.persistent_data_len_offset
    assert span.size_offset == span.obj_record_start + 8
    assert span.payload_start == span.size_offset + 4
    assert span.payload_end > span.payload_start
    assert span.props_start is not None
    assert span.props_end is not None
    assert span.trailing_start == span.props_end
    assert span.trailing_end == span.payload_end
    assert span.version_flag_offset == span.payload_end
    assert span.obj_record_end >= span.version_flag_offset + 4

    # Save & reload compact index cache
    cache_file = tmp_path / f"{latest_world.md5_hex}.idx"
    idx.save_cache(cache_file)
    assert cache_file.is_file()
    loaded = ByteSpanIndex.load_cache(cache_file, expected_md5=latest_world.md5_hex)
    assert loaded is not None
    assert loaded.persistent_object_count == idx.persistent_object_count
    assert loaded.persistent_data_len_offset == idx.persistent_data_len_offset
    assert loaded.persistent_data_end == idx.persistent_data_end
    loaded_span = loaded.objects[tt_idxs[0]]
    assert loaded_span.instance_name == span.instance_name
    assert loaded_span.payload_start == span.payload_start
    assert loaded_span.props_start == span.props_start
    assert loaded_span.props_end == span.props_end

    # Wrong MD5 returns None
    assert ByteSpanIndex.load_cache(cache_file, expected_md5="0" * 32) is None


def test_native_blob_classes_skipped_by_default(latest_world: SaveWorld) -> None:
    lw_idxs = latest_world.indices_for_class("FGLightweightBuildableSubsystem")
    assert len(lw_idxs) == 1
    with pytest.raises(ValueError, match="native-blob"):
        latest_world.decode_object(lw_idxs[0])

    cc_idxs = latest_world.indices_for_class("FGConveyorChainActor")
    assert len(cc_idxs) == 6833
    with pytest.raises(ValueError, match="native-blob"):
        latest_world.decode_object(cc_idxs[0])
    assert latest_world.decode_class("FGConveyorChainActor") == []


def test_parse_save_in_subprocess(latest_sav_path: Path, tmp_path: Path) -> None:
    result = parse_save_in_subprocess(
        latest_sav_path, cache_dir=tmp_path, extract_domain=True
    )
    assert result["md5_matches"] is True
    assert result["chunk_count"] == 1084
    assert result["body_bytes"] == 141_999_348
    assert result["eof_exact"] is True
    assert result["persistent_object_count"] == 112106
    assert Path(result["cache_path"]).is_file()
    counts = result["counts"]
    assert counts["stations"] == 78
    assert counts["trains"] == 34
    assert counts["freight_platforms"] == 144
    assert counts["block_signals"] == 439


# ---------------------------------------------------------------------------
# 3. Domain Extractors: Stations, Platforms, Trains, Consists, Timetables
# ---------------------------------------------------------------------------


def test_train_stations_golden(latest_world: SaveWorld) -> None:
    sub = extract_railroad_subsystem(latest_world)
    assert sub is not None
    assert len(sub.train_station_identifiers) == 78
    assert len(sub.trains) == 34

    stations = extract_train_stations(latest_world)
    assert len(stations) == 78
    assert sum(1 for s in stations if s.docking_locomotive) == 7

    # FText metadata preserved (station flags=18, historyType=255)
    for st in stations:
        assert st.station_name_ftext is not None
        assert st.station_name_ftext.flags == 18
        assert st.station_name_ftext.history_type == 255
        assert st.name
        # Forward vector from quaternion must be unit length
        fx, fy, fz = st.forward_unreal
        assert math.isclose(math.sqrt(fx * fx + fy * fy + fz * fz), 1.0, abs_tol=1e-4)

    # Platform chains walked cleanly via FGTrainPlatformConnection
    total_chained_platforms = sum(len(s.platform_chain) for s in stations)
    assert total_chained_platforms > 100


def test_train_platforms_golden(latest_world: SaveWorld) -> None:
    platforms = extract_train_platforms(latest_world, include_inventories=True)
    freight = [p for p in platforms if p.platform_kind == "freight"]
    liquid = [p for p in platforms if p.platform_kind == "liquid"]
    empty = [p for p in platforms if p.platform_kind == "empty"]

    assert len(freight) == 144
    assert len(liquid) == 0
    assert len(empty) == 40

    # Corrected mIsInLoadMode default TRUE: 77 stored False (UNLOAD), 67 omitted (LOAD)
    unload = [p for p in freight if p.is_in_load_mode is False]
    load = [p for p in freight if p.is_in_load_mode is True]
    assert len(unload) == 77
    assert len(load) == 67
    assert all(p.is_in_load_mode_stored is True for p in unload)
    assert all(p.is_in_load_mode_stored is False for p in load)

    assert sum(1 for p in freight if p.is_orientation_reversed) == 95
    assert sum(1 for p in freight if p.has_docked_actor) == 15
    assert sum(1 for p in freight if p.is_load_unloading) == 15
    assert sum(1 for p in freight if p.docked_railroad_vehicle) == 15


def test_trains_timetables_and_consists_golden(latest_world: SaveWorld) -> None:
    timetables = extract_timetables(latest_world)
    assert len(timetables) == 34
    assert sum(1 for tt in timetables.values() if tt.has_explicit_current_stop) == 20
    all_stops = [st for tt in timetables.values() for st in tt.stops]
    assert len(all_stops) == 133
    for st in all_stops:
        assert st.station_identifier_path
        assert st.docking_rule_set.docking_definition == "ETrainDockingDefinition::TDD_LoadUnloadOnce"
        assert isinstance(st.docking_rule_set.dock_for_duration, float)
        assert st.docking_rule_set.dock_for_duration >= 0.0

    vehicles = extract_railroad_vehicles(latest_world, include_inventories=True)
    locos = [v for v in vehicles.values() if v.vehicle_kind == "locomotive"]
    wagons = [v for v in vehicles.values() if v.vehicle_kind == "freight_wagon"]
    assert len(locos) == 49
    assert sum(1 for v in locos if v.is_orientation_reversed) == 1
    assert len(wagons) == 87
    assert sum(1 for v in wagons if v.is_orientation_reversed) == 58

    trains = extract_trains(latest_world, include_inventories=True)
    assert len(trains) == 34
    assert sum(1 for t in trains if t.has_explicit_name) == 33
    for t in trains:
        if t.has_explicit_name:
            assert t.train_name_ftext is not None
            assert t.train_name_ftext.flags == 2
            assert t.train_name_ftext.history_type == 255
    assert sum(1 for t in trains if t.has_rear_loco) == 15
    push_pull = [t for t in trains if t.is_push_pull]
    assert len(push_pull) == 1
    assert push_pull[0].consist == "L-Wr-W-Lr"

    # Every vehicle in the save must appear in exactly one train consist
    chained_locos = sum(t.loco_count for t in trains)
    chained_wagons = sum(t.wagon_count for t in trains)
    assert chained_locos == 49
    assert chained_wagons == 87


# ---------------------------------------------------------------------------
# 4. Rail Tracks, Connections, Signals, Resource Nodes, Fluid Refinery, Power
# ---------------------------------------------------------------------------


def test_rail_tracks_connections_and_signals_golden(latest_world: SaveWorld) -> None:
    tracks = extract_rail_tracks(latest_world)
    assert len(tracks) == 959 + 262
    assert all(len(t.spline_data) >= 2 for t in tracks)

    conns = extract_track_connections(latest_world)
    assert len(conns) == 2443

    signals = extract_rail_signals(latest_world)
    block = [s for s in signals if not s.is_path_signal]
    path = [s for s in signals if s.is_path_signal]
    assert len(block) == 439
    assert len(path) == 0
    assert sum(1 for s in block if s.guarded_connections and s.observed_connections) >= 438


def test_resource_nodes_golden(latest_world: SaveWorld) -> None:
    nodes = extract_resource_nodes(latest_world)
    by_kind = {"node": 0, "geyser": 0, "fracking_core": 0, "fracking_satellite": 0}
    for n in nodes:
        by_kind[n.node_kind] += 1
        assert len(n.pos_cm) == 3
    assert by_kind["node"] == 459
    assert by_kind["geyser"] == 31
    assert by_kind["fracking_core"] == 17
    assert by_kind["fracking_satellite"] == 118
    assert sum(1 for n in nodes if n.node_kind == "node" and n.resources_left is not None) == 390


def test_fluid_refinery_inventory_50_m3_and_factory_extractors(
    latest_world: SaveWorld,
) -> None:
    buildings = extract_factory_buildings(latest_world, include_inventories=True)
    refineries = [b for b in buildings if b.short_class == "Build_OilRefinery_C"]
    assert len(refineries) == 202

    # Verify fluid inventory converts 50000 liters -> 50.0 m3
    fluid_50_hits = [
        item
        for r in refineries
        for item in r.input_inventory
        if item.is_fluid and item.unit == "m3" and math.isclose(item.quantity, 50.0, abs_tol=1e-6)
    ]
    assert len(fluid_50_hits) > 0
    assert all(item.raw_num_items == 50000 for item in fluid_50_hits)

    # Smart splitters, belts, lifts, pipes, connections, power
    smart_splitters = [
        b for b in buildings if b.short_class == "Build_ConveyorAttachmentSplitterSmart_C"
    ]
    assert len(smart_splitters) == 132
    assert sum(1 for s in smart_splitters if s.sort_rules) == 130

    belts = extract_belts(latest_world)
    assert len(belts) > 5000
    assert all(len(b.spline_data) >= 2 for b in belts[:50])

    lifts = extract_lifts(latest_world)
    assert len(lifts) > 1500
    assert any(l.top_transform.translation != (0.0, 0.0, 0.0) for l in lifts[:50])

    pipes = extract_pipes(latest_world)
    assert len(pipes) == 2166 + 186
    assert any(p.fluid_box_m3 is not None and p.fluid_box_m3 > 0.0 for p in pipes[:50])

    pipe_nets = extract_pipe_networks(latest_world)
    assert len(pipe_nets) == 47

    fconns = extract_factory_connections(latest_world)
    assert len(fconns) == 36914

    pconns = extract_pipe_connections(latest_world)
    assert len(pconns) == 8333 + 778

    circuits = extract_power_circuits(latest_world)
    assert len(circuits) == 10
    assert all(len(c.components) > 0 for c in circuits)

    pinfos = extract_power_info(latest_world)
    assert len(pinfos) == 3720
    assert sum(1 for p in pinfos if p.target_consumption > 0.0) > 1000
    assert sum(1 for p in pinfos if p.dynamic_production_capacity > 0.0) > 100


# ---------------------------------------------------------------------------
# 5. Golden Unreal-to-Three.js Coordinate + Quaternion Alignment Test
# ---------------------------------------------------------------------------


def test_unreal_to_threejs_machine_and_belt_endpoint_alignment(
    latest_world: SaveWorld,
) -> None:
    """Golden test: verify pos=(x,z,y)/100 and quat=(-qx,-qz,-qy,qw) on a real
    Constructor and its connected Mk2 belt endpoint in latest.sav.
    """
    machine_span = latest_world.get_span(
        "Persistent_Level:PersistentLevel.Build_ConstructorMk1_C_2147402873"
    )
    belt_span = latest_world.get_span(
        "Persistent_Level:PersistentLevel.Build_ConveyorBeltMk2_C_2147460512"
    )
    assert machine_span is not None and machine_span.pos is not None and machine_span.quat is not None
    assert belt_span is not None and belt_span.pos is not None and belt_span.quat is not None

    # Compute Output0 port position in machine-local Unreal space
    delta_ue = tuple(belt_span.pos[i] - machine_span.pos[i] for i in range(3))
    local_port_ue = quat_rotate_vec(quat_inverse(machine_span.quat), delta_ue)
    # Constructor Output0 sits cleanly at local (0, +300, +100) cm
    assert math.isclose(local_port_ue[0], 0.0, abs_tol=1.0)
    assert math.isclose(local_port_ue[1], 300.0, abs_tol=1.0)
    assert math.isclose(local_port_ue[2], 100.0, abs_tol=1.0)

    # Reconstruct belt p0 in Three.js space via unreal_to_three_pos + unreal_to_three_quat
    belt_p0_three_reconstructed = local_to_world_three(
        machine_span.pos, machine_span.quat, local_port_ue
    )
    belt_p0_three_actual = unreal_to_three_pos(belt_span.pos)
    assert math.dist(belt_p0_three_reconstructed, belt_p0_three_actual) < 1e-4

    # Verify arbitrary 3D roll+pitch+yaw quaternion equivariance
    q_ue = (0.2, -0.3, 0.5, math.sqrt(1.0 - 0.04 - 0.09 - 0.25))
    v_ue = (123.4, -567.8, 91.2)
    v_world_three_direct = unreal_to_three_pos(quat_rotate_vec(q_ue, v_ue))
    v_world_three_rotated = quat_rotate_vec(unreal_to_three_quat(q_ue), unreal_to_three_pos(v_ue))
    assert math.dist(v_world_three_direct, v_world_three_rotated) < 1e-12


# ---------------------------------------------------------------------------
# 6. Dynamic Offset Portability Check on older.sav
# ---------------------------------------------------------------------------


def test_older_sav_parses_cleanly_without_hardcoded_offsets(
    older_sav_path: Path, latest_world: SaveWorld
) -> None:
    older_world = SaveWorld.from_file(older_sav_path, use_cache=False)
    assert older_world.header.save_header_version == 14
    assert older_world.header.save_version == 60
    assert older_world.eof_aligned is True
    assert older_world.index.eof_exact is True
    assert older_world.md5_matches is True
    assert older_world.md5_hex != latest_world.md5_hex
    assert older_world.index.persistent_object_count > 100_000
