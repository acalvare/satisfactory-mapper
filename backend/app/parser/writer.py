"""Exact UE5.6 binary serializer and streaming writer for Satisfactory 1.2.6 (SaveVersion 60).

Implements:
- Exact FString (positive ASCII/UTF-8, negative UTF-16LE), FText (preserving
  per-object flags: 2 for trains, 18 for stations, historyType 255), ObjRef,
  and recursive UE5.6 TypeNode serializers.
- Tagged property serializers for BoolProperty (size 0, value in flags & 0x10),
  IntProperty, FloatProperty, TextProperty, EnumProperty, ObjectProperty,
  ArrayProperty(ObjectProperty), StructProperty(TrainDockingRuleSet), and
  ArrayProperty(StructProperty(TimeTableStop)).
- SaveHeader v14 re-serializer that updates SaveName while leaving SaveDataHash
  unmodified (Option A per FGSaveManagerInterface.h:194).
- 49-byte v2 chunk compressor (0x9E2A83C1, 0x22222222, maxChunk=131072,
  compressor=3, zlib level 6, cSize, uSize, cSize, uSize).
- Streaming persistent-data re-serializer that copies all untouched regions
  verbatim, streams persistent ObjectData records in order replacing only
  modified payloads (updating each modified object's i32 size), and updates
  ONLY persistent dataLen (i64) and bodySize (i64 at offset 0). Never modifies
  persistent headersLen.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Iterator, Sequence

from .domain_extract import DockingRuleSetData
from .reader import (
    CHUNK_HEADER_FMT,
    CHUNK_MAGIC,
    CHUNK_V2_TAG,
    COMPRESSOR_ZLIB,
    DEFAULT_MAX_CHUNK_SIZE,
    ObjRef,
    ObjectSpan,
    PROP_FLAG_ARRAY_INDEX,
    PROP_FLAG_BOOL_TRUE,
    PROP_FLAG_GUID,
    PROP_FLAG_HAS_EXT,
    RawProperty,
    SaveHeader,
    TypeNode,
    decode_object_payload,
)
from .save_model import SaveWorld

_PACK_I32 = struct.Struct("<i").pack
_PACK_I64 = struct.Struct("<q").pack
_PACK_F32 = struct.Struct("<f").pack
_PACK_TAG_HDR = struct.Struct("<iB").pack
_PACK_OBJ_DATA_HDR = struct.Struct("<iii").pack
_PACK_CHUNK_HDR = struct.Struct(CHUNK_HEADER_FMT).pack
_PACK_FTEXT_NONE = struct.Struct("<iBi").pack
_PACK_FTEXT_BASE = struct.Struct("<iB").pack

# Canonical UE5.6 TypeNode trees verified on Satisfactory 1.2.6 (SaveVersion 60)
TYPE_BOOL = TypeNode("BoolProperty")
TYPE_INT = TypeNode("IntProperty")
TYPE_FLOAT = TypeNode("FloatProperty")
TYPE_TEXT = TypeNode("TextProperty")
TYPE_OBJECT = TypeNode("ObjectProperty")
TYPE_ARRAY_OBJECT = TypeNode("ArrayProperty", (TypeNode("ObjectProperty"),))
TYPE_ENUM_DOCKING_DEFINITION = TypeNode(
    "EnumProperty",
    (
        TypeNode("ETrainDockingDefinition", (TypeNode("/Script/FactoryGame"),)),
        TypeNode("ByteProperty"),
    ),
)
TYPE_STRUCT_DOCKING_RULE_SET = TypeNode(
    "StructProperty",
    (TypeNode("TrainDockingRuleSet", (TypeNode("/Script/FactoryGame"),)),),
)
TYPE_ARRAY_TIMETABLE_STOPS = TypeNode(
    "ArrayProperty",
    (
        TypeNode(
            "StructProperty",
            (TypeNode("TimeTableStop", (TypeNode("/Script/FactoryGame"),)),),
        ),
    ),
)

# Canonical FText flags verified on latest.sav
TRAIN_NAME_FTEXT_FLAGS = 2
STATION_NAME_FTEXT_FLAGS = 18
FTEXT_HISTORY_NONE = 255
FTEXT_HISTORY_BASE = 0

DOCKING_ENUM_PREFIX = "ETrainDockingDefinition::"
VALID_DOCKING_DEFINITIONS: frozenset[str] = frozenset(
    {
        "ETrainDockingDefinition::TDD_LoadUnloadOnce",
        "ETrainDockingDefinition::TDD_FullyLoadUnload",
    }
)


# ---------------------------------------------------------------------------
# Primitive UE5.6 serializers
# ---------------------------------------------------------------------------


def write_fstring(value: str) -> bytes:
    """Serialize an Unreal FString.

    - Empty string: i32(0)
    - Pure ASCII: positive i32 byte length including trailing NUL + ASCII bytes + NUL
    - Non-ASCII Unicode: negative i32 UTF-16LE code-unit count including NUL + UTF-16LE + NUL
    """
    if not value:
        return _PACK_I32(0)
    if value.isascii():
        raw = value.encode("ascii") + b"\x00"
        return _PACK_I32(len(raw)) + raw
    raw = value.encode("utf-16le") + b"\x00\x00"
    code_units = len(raw) // 2
    return _PACK_I32(-code_units) + raw


def write_none_terminator() -> bytes:
    """Serialize the FString 'None' terminator ending a tagged property list."""
    return write_fstring("None")


def write_obj_ref(ref: ObjRef) -> bytes:
    """Serialize an Unreal ObjectReference (FString level, FString path)."""
    return write_fstring(ref.level) + write_fstring(ref.path)


def write_obj_ref_parts(level: str, path: str) -> bytes:
    """Serialize an Unreal ObjectReference from explicit (level, path) strings."""
    return write_fstring(level) + write_fstring(path)


def write_ftext(
    text: str,
    *,
    flags: int = TRAIN_NAME_FTEXT_FLAGS,
    history_type: int = FTEXT_HISTORY_NONE,
    has_culture_invariant: int = 1,
    namespace: str = "",
    key: str = "",
) -> bytes:
    """Serialize an Unreal FText preserving flags and historyType.

    - history_type == 255 (ETextHistoryType::None):
      i32 flags, u8 255, i32 has_culture_invariant, [FString text if != 0]
    - history_type == 0 (ETextHistoryType::Base):
      i32 flags, u8 0, FString namespace, FString key, FString source
    """
    if history_type == FTEXT_HISTORY_NONE:
        has_inv = 1 if (has_culture_invariant and text != "") or has_culture_invariant else 0
        out = _PACK_FTEXT_NONE(flags, FTEXT_HISTORY_NONE, has_inv)
        if has_inv:
            out += write_fstring(text)
        return out
    if history_type == FTEXT_HISTORY_BASE:
        return (
            _PACK_FTEXT_BASE(flags, FTEXT_HISTORY_BASE)
            + write_fstring(namespace)
            + write_fstring(key)
            + write_fstring(text)
        )
    raise ValueError(f"Unsupported FText history_type for serialization: {history_type}")


def write_type_node(node: TypeNode) -> bytes:
    """Serialize a recursive UE5.6 FPropertyTypeName tree."""
    parts = [write_fstring(node.name), _PACK_I32(len(node.inners))]
    for child in node.inners:
        parts.append(write_type_node(child))
    return b"".join(parts)


# ---------------------------------------------------------------------------
# UE5.6 tagged property serializers
# ---------------------------------------------------------------------------


def write_tagged_property(
    name: str,
    type_node: TypeNode,
    value_bytes: bytes,
    *,
    flags: int = 0,
    array_index: int = 0,
    guid: bytes | None = None,
    ext: bytes | None = None,
) -> bytes:
    """Serialize a single UE5.6 tagged property record."""
    parts = [
        write_fstring(name),
        write_type_node(type_node),
        _PACK_TAG_HDR(len(value_bytes), flags),
    ]
    if flags & PROP_FLAG_ARRAY_INDEX:
        parts.append(_PACK_I32(array_index))
    if flags & PROP_FLAG_GUID:
        if guid is None or len(guid) != 16:
            raise ValueError("PROP_FLAG_GUID requires a 16-byte guid")
        parts.append(guid)
    if flags & PROP_FLAG_HAS_EXT:
        if not ext:
            raise ValueError("PROP_FLAG_HAS_EXT requires extension bytes")
        parts.append(ext)
    if value_bytes:
        parts.append(value_bytes)
    return b"".join(parts)


def write_bool_property(name: str, value: bool) -> bytes:
    """Serialize a UE5.6 BoolProperty (size=0, value stored in flags & 0x10)."""
    flags = PROP_FLAG_BOOL_TRUE if value else 0
    return write_tagged_property(name, TYPE_BOOL, b"", flags=flags)


def write_int_property(name: str, value: int) -> bytes:
    """Serialize a UE5.6 IntProperty (4-byte little-endian signed int)."""
    return write_tagged_property(name, TYPE_INT, _PACK_I32(int(value)))


def write_float_property(name: str, value: float) -> bytes:
    """Serialize a UE5.6 FloatProperty (4-byte little-endian IEEE 754 float32)."""
    return write_tagged_property(name, TYPE_FLOAT, _PACK_F32(float(value)))


def write_text_property(
    name: str,
    text: str,
    *,
    flags: int = TRAIN_NAME_FTEXT_FLAGS,
    history_type: int = FTEXT_HISTORY_NONE,
    has_culture_invariant: int = 1,
    namespace: str = "",
    key: str = "",
) -> bytes:
    """Serialize a UE5.6 TextProperty wrapping an FText payload."""
    ftext_bytes = write_ftext(
        text,
        flags=flags,
        history_type=history_type,
        has_culture_invariant=has_culture_invariant,
        namespace=namespace,
        key=key,
    )
    return write_tagged_property(name, TYPE_TEXT, ftext_bytes)


def write_enum_property(
    name: str,
    enum_value: str,
    *,
    type_node: TypeNode = TYPE_ENUM_DOCKING_DEFINITION,
) -> bytes:
    """Serialize a UE5.6 EnumProperty whose payload is an FString enum value."""
    return write_tagged_property(name, type_node, write_fstring(enum_value))


def write_object_property(name: str, ref: ObjRef) -> bytes:
    """Serialize a UE5.6 ObjectProperty."""
    return write_tagged_property(name, TYPE_OBJECT, write_obj_ref(ref))


def write_object_array_property(name: str, refs: Sequence[ObjRef]) -> bytes:
    """Serialize a UE5.6 ArrayProperty(ObjectProperty)."""
    parts = [_PACK_I32(len(refs))]
    for ref in refs:
        parts.append(write_obj_ref(ref))
    return write_tagged_property(name, TYPE_ARRAY_OBJECT, b"".join(parts))


def write_struct_property(
    name: str,
    struct_type_node: TypeNode,
    inner_props_bytes: bytes,
) -> bytes:
    """Serialize a UE5.6 StructProperty given its serialized inner property bytes."""
    return write_tagged_property(name, struct_type_node, inner_props_bytes)


# ---------------------------------------------------------------------------
# Timetable / DockingRuleSet compound serializers
# ---------------------------------------------------------------------------


def normalize_docking_definition(value: str) -> str:
    """Normalize docking definition enum string to full UE5.6 enum name."""
    cleaned = value.strip()
    if not cleaned.startswith(DOCKING_ENUM_PREFIX):
        cleaned = DOCKING_ENUM_PREFIX + cleaned
    if cleaned not in VALID_DOCKING_DEFINITIONS:
        raise ValueError(
            f"Invalid DockingDefinition {value!r}; expected one of "
            f"{sorted(VALID_DOCKING_DEFINITIONS)}"
        )
    return cleaned


def write_docking_rule_set_bytes(rule: DockingRuleSetData) -> bytes:
    """Serialize all 6 fields of TrainDockingRuleSet(/Script/FactoryGame) + None."""
    docking_def = normalize_docking_definition(rule.docking_definition)
    load_refs = [ObjRef(level="", path=p) for p in rule.load_filter_descriptors]
    unload_refs = [ObjRef(level="", path=p) for p in rule.unload_filter_descriptors]

    parts = [
        write_enum_property(
            "DockingDefinition",
            docking_def,
            type_node=TYPE_ENUM_DOCKING_DEFINITION,
        ),
        write_float_property("DockForDuration", float(rule.dock_for_duration)),
        write_bool_property("IsDurationAndRule", bool(rule.is_duration_and_rule)),
        write_bool_property(
            "IgnoreFullLoadUnloadIfTransferBlockedByFilters",
            bool(rule.ignore_if_blocked_by_filters),
        ),
        write_object_array_property("LoadFilterDescriptors", load_refs),
        write_object_array_property("UnloadFilterDescriptors", unload_refs),
        write_none_terminator(),
    ]
    return b"".join(parts)


def write_timetable_stop_bytes(station_ref: ObjRef, rule: DockingRuleSetData) -> bytes:
    """Serialize one TimeTableStop(/Script/FactoryGame) struct element + None."""
    rule_bytes = write_docking_rule_set_bytes(rule)
    parts = [
        write_object_property("Station", station_ref),
        write_struct_property("DockingRuleSet", TYPE_STRUCT_DOCKING_RULE_SET, rule_bytes),
        write_none_terminator(),
    ]
    return b"".join(parts)


def write_mstops_property(
    stops: Sequence[tuple[ObjRef, DockingRuleSetData]],
) -> bytes:
    """Serialize FGRailroadTimeTable.mStops as ArrayProperty(StructProperty(TimeTableStop))."""
    parts = [_PACK_I32(len(stops))]
    for station_ref, rule in stops:
        parts.append(write_timetable_stop_bytes(station_ref, rule))
    return write_tagged_property("mStops", TYPE_ARRAY_TIMETABLE_STOPS, b"".join(parts))


# ---------------------------------------------------------------------------
# Surgical single-object payload splicer
# ---------------------------------------------------------------------------


def rebuild_object_payload(
    body: bytes | memoryview,
    span: ObjectSpan,
    prop_list: Sequence[RawProperty] | None = None,
    *,
    replace_props: dict[str, bytes] | None = None,
    delete_props: set[str] | None = None,
) -> bytes:
    """Rebuild one persistent object's payload while keeping untouched bytes verbatim.

    Preserves:
    - Actor header (parent ObjRef, component list) + serializationControl byte verbatim.
    - All unmodified tagged properties in their exact original byte representation.
    - Native trailing bytes after the 'None' property terminator verbatim.

    Properties in `delete_props` are omitted; properties in `replace_props` are
    substituted in place if present, or inserted right before 'None' if absent.
    """
    mv = memoryview(body)
    if prop_list is None or span.props_start is None or span.trailing_start is None:
        _, _, _, decoded_props, _ = decode_object_payload(mv, span)
        props = decoded_props
    else:
        props = prop_list

    assert span.props_start is not None
    assert span.trailing_start is not None
    assert span.trailing_end is not None

    replacements = replace_props or {}
    deletions = delete_props or set()

    parts: list[bytes | memoryview] = []
    # Actor prefix (parent + components) + serializationControl byte
    parts.append(mv[span.payload_start : span.props_start])

    written_keys: set[str] = set()
    for prop in props:
        if prop.key in deletions:
            continue
        if prop.key in replacements:
            parts.append(replacements[prop.key])
            written_keys.add(prop.key)
        else:
            parts.append(mv[prop.prop_start : prop.prop_end])

    # Insert new properties not originally present (preserving dict insertion order)
    for key, raw_prop in replacements.items():
        if key not in written_keys and key not in deletions:
            parts.append(raw_prop)

    parts.append(write_none_terminator())
    # Trailing native bytes untouched
    parts.append(mv[span.trailing_start : span.trailing_end])
    return b"".join(parts)


# ---------------------------------------------------------------------------
# SaveHeader v14 re-serializer (Option A: leave SaveDataHash UNMODIFIED)
# ---------------------------------------------------------------------------


def serialize_save_header(
    header: SaveHeader,
    *,
    new_save_name: str | None = None,
) -> bytes:
    """Re-serialize SaveHeader v14, optionally updating SaveName.

    Leaves SaveDataHash (bIsValid + 16-byte digest) strictly UNMODIFIED
    per FGSaveManagerInterface.h:194 (Option A).
    """
    if len(header.save_data_hash_bytes) != 16:
        raise ValueError(
            f"Expected 16-byte SaveDataHash, got {len(header.save_data_hash_bytes)} bytes"
        )
    save_name = new_save_name if new_save_name is not None else header.save_name
    parts = [
        _PACK_I32(header.save_header_version),
        _PACK_I32(header.save_version),
        _PACK_I32(header.build_version),
        write_fstring(save_name),
        write_fstring(header.map_name),
        write_fstring(header.map_options),
        write_fstring(header.session_name),
        _PACK_I32(header.play_duration_seconds),
        _PACK_I64(header.save_date_time_ticks),
        bytes((header.session_visibility & 0xFF,)),
        _PACK_I32(header.editor_object_version),
        write_fstring(header.mod_metadata),
        _PACK_I32(header.is_modded_save),
        write_fstring(header.save_identifier),
        _PACK_I32(header.is_partitioned_world),
        _PACK_I32(header.save_data_hash_valid),
        header.save_data_hash_bytes,
        _PACK_I32(header.is_creative_mode_enabled),
    ]
    return b"".join(parts)


# ---------------------------------------------------------------------------
# 49-byte v2 chunk compressor
# ---------------------------------------------------------------------------


def iter_compressed_chunks(
    body: bytes | memoryview,
    *,
    max_chunk_size: int = DEFAULT_MAX_CHUNK_SIZE,
    zlib_level: int = 6,
) -> Iterator[bytes]:
    """Yield 49-byte v2 chunk headers + zlib-compressed payloads for `body`."""
    if max_chunk_size <= 0:
        raise ValueError(f"max_chunk_size must be positive, got {max_chunk_size}")
    mv = memoryview(body)
    total = len(mv)
    offset = 0
    while offset < total:
        end = min(offset + max_chunk_size, total)
        u_slice = mv[offset:end]
        u_size = end - offset
        c_bytes = zlib.compress(u_slice, level=zlib_level)
        c_size = len(c_bytes)
        header = _PACK_CHUNK_HDR(
            CHUNK_MAGIC,
            CHUNK_V2_TAG,
            max_chunk_size,
            COMPRESSOR_ZLIB,
            c_size,
            u_size,
            c_size,
            u_size,
        )
        yield header
        yield c_bytes
        offset = end


def compress_body_chunks(
    body: bytes | memoryview,
    *,
    max_chunk_size: int = DEFAULT_MAX_CHUNK_SIZE,
    zlib_level: int = 6,
) -> bytes:
    """Compress a full decompressed save body into 49-byte v2 zlib chunks."""
    return b"".join(
        iter_compressed_chunks(body, max_chunk_size=max_chunk_size, zlib_level=zlib_level)
    )


# ---------------------------------------------------------------------------
# Streaming persistent-data re-serializer
# ---------------------------------------------------------------------------


def iter_serialized_body_parts(
    world: SaveWorld,
    modified_payloads: dict[int, bytes] | None = None,
) -> Iterator[bytes | memoryview]:
    """Stream a re-serialized SaveVersion 60 body with surgical persistent object edits.

    Guarantees:
    - Bytes [8 : persistent_data_len_offset] are copied verbatim (persistent headersLen
      is NEVER modified).
    - Persistent ObjectData records are streamed in exact index order; only indices in
      `modified_payloads` have their i32 payload size and payload bytes replaced, while
      their objectSaveVersion, shouldMigrate, versionFlag, and optional VersionBlock
      are preserved untouched.
    - Trailing destroyed actors TMap and unresolved map [persistent_data_end : EOF] are
      copied verbatim.
    - ONLY bodySize (i64 at offset 0) and persistent dataLen (i64 at
      persistent_data_len_offset) are updated.
    """
    mods = modified_payloads or {}
    index = world.index
    mv = memoryview(world.body)
    objects = index.objects
    total_objects = len(objects)

    # Validate indices and compute exact byte delta
    delta = 0
    for idx, new_payload in mods.items():
        if idx < 0 or idx >= total_objects:
            raise IndexError(
                f"Modified object index {idx} out of range [0, {total_objects})"
            )
        delta += len(new_payload) - objects[idx].payload_size

    new_body_size = index.body_size + delta
    new_persistent_data_len = index.persistent_data_len + delta

    # 1. Updated i64 bodySize at offset 0
    yield _PACK_I64(new_body_size)

    # 2. Untouched prefix up to persistent_data_len_offset (VersionBlock, grids,
    #    all sublevels, persistent headersLen, persistent headers, collectables TMap)
    yield mv[8 : index.persistent_data_len_offset]

    # 3. Updated i64 persistent dataLen
    yield _PACK_I64(new_persistent_data_len)

    # 4. Stream persistent ObjectData section (starting at i32 n_persist_data)
    cursor = index.persistent_data_len_offset + 8
    for idx in sorted(mods.keys()):
        span = objects[idx]
        if span.obj_record_start < cursor:
            raise ValueError(
                f"ObjectSpan ordering violated at index {idx}: "
                f"obj_record_start={span.obj_record_start} < cursor={cursor}"
            )
        if span.obj_record_start > cursor:
            yield mv[cursor : span.obj_record_start]
        new_payload = mods[idx]
        yield _PACK_OBJ_DATA_HDR(
            span.object_save_version,
            span.should_migrate,
            len(new_payload),
        )
        yield new_payload
        # Preserve trailing versionFlag (i32) and any per-object VersionBlock
        yield mv[span.version_flag_offset : span.obj_record_end]
        cursor = span.obj_record_end

    # 5. Remaining untouched persistent objects + destroyed actors TMap + unresolved map
    if cursor < len(mv):
        yield mv[cursor:]


def stream_serialize_body(
    world: SaveWorld,
    modified_payloads: dict[int, bytes] | None = None,
) -> bytes:
    """Materialize the streaming persistent-data re-serialized body bytes."""
    parts = list(iter_serialized_body_parts(world, modified_payloads))
    result = b"".join(parts)
    expected_body_size = struct.unpack_from("<q", result, 0)[0]
    if expected_body_size != len(result) - 8:
        raise ValueError(
            f"Serialized bodySize mismatch: header={expected_body_size}, "
            f"actual={len(result) - 8}"
        )
    return result


def write_patched_sav_bytes(
    world: SaveWorld,
    modified_payloads: dict[int, bytes] | None = None,
    *,
    new_save_name: str | None = None,
    max_chunk_size: int = DEFAULT_MAX_CHUNK_SIZE,
    zlib_level: int = 6,
) -> bytes:
    """Produce complete compressed `.sav` bytes (SaveHeader v14 + 49-byte v2 chunks)."""
    header_bytes = serialize_save_header(world.header, new_save_name=new_save_name)
    body_bytes = stream_serialize_body(world, modified_payloads)
    chunk_bytes = compress_body_chunks(
        body_bytes, max_chunk_size=max_chunk_size, zlib_level=zlib_level
    )
    return header_bytes + chunk_bytes


def write_patched_sav_file(
    output_path: str | Path,
    world: SaveWorld,
    modified_payloads: dict[int, bytes] | None = None,
    *,
    new_save_name: str | None = None,
    max_chunk_size: int = DEFAULT_MAX_CHUNK_SIZE,
    zlib_level: int = 6,
) -> int:
    """Write a complete `.sav` file to `output_path` streaming chunks directly to disk."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    header_bytes = serialize_save_header(world.header, new_save_name=new_save_name)
    body_bytes = stream_serialize_body(world, modified_payloads)

    total_written = 0
    with open(out, "wb") as fh:
        fh.write(header_bytes)
        total_written += len(header_bytes)
        for chunk_part in iter_compressed_chunks(
            body_bytes, max_chunk_size=max_chunk_size, zlib_level=zlib_level
        ):
            fh.write(chunk_part)
            total_written += len(chunk_part)
    return total_written


__all__ = [
    "DOCKING_ENUM_PREFIX",
    "FTEXT_HISTORY_BASE",
    "FTEXT_HISTORY_NONE",
    "STATION_NAME_FTEXT_FLAGS",
    "TRAIN_NAME_FTEXT_FLAGS",
    "TYPE_ARRAY_OBJECT",
    "TYPE_ARRAY_TIMETABLE_STOPS",
    "TYPE_BOOL",
    "TYPE_ENUM_DOCKING_DEFINITION",
    "TYPE_FLOAT",
    "TYPE_INT",
    "TYPE_OBJECT",
    "TYPE_STRUCT_DOCKING_RULE_SET",
    "TYPE_TEXT",
    "VALID_DOCKING_DEFINITIONS",
    "compress_body_chunks",
    "iter_compressed_chunks",
    "iter_serialized_body_parts",
    "normalize_docking_definition",
    "rebuild_object_payload",
    "serialize_save_header",
    "stream_serialize_body",
    "write_bool_property",
    "write_docking_rule_set_bytes",
    "write_enum_property",
    "write_float_property",
    "write_fstring",
    "write_ftext",
    "write_int_property",
    "write_mstops_property",
    "write_none_terminator",
    "write_obj_ref",
    "write_obj_ref_parts",
    "write_object_array_property",
    "write_object_property",
    "write_patched_sav_bytes",
    "write_patched_sav_file",
    "write_struct_property",
    "write_tagged_property",
    "write_text_property",
    "write_timetable_stop_bytes",
    "write_type_node",
]
