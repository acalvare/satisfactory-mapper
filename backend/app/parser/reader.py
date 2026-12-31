"""Satisfactory 1.2.6 (SaveHeaderVersion 14, SaveVersion 60) binary reader.

Implements:
- Exact SaveHeader v14 reader with SaveDataHash and MD5 verification.
- 49-byte v2 compressed chunk header reader and zlib stream decompressor.
- Full decompressed body walker from byte 0 to exact EOF (bodySize, VersionBlock,
  validation grids, mixed v60/v52 sublevels, persistent level with collectable
  and destroyed actor TMaps, trailing unresolved map).
- UE5.6 FPropertyTypeName recursive tagged property parser.
- FString (positive ASCII/UTF-8, negative UTF-16LE) and FText readers.

All integers are little-endian. Never uses hard-coded file offsets.
"""

from __future__ import annotations

import hashlib
import struct
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Chunk header constants (49-byte v2 format)
CHUNK_MAGIC = 0x9E2A83C1
CHUNK_V2_TAG = 0x22222222
CHUNK_HEADER_FMT = "<IIqBqqqq"
CHUNK_HEADER_SIZE = 49
DEFAULT_MAX_CHUNK_SIZE = 131072
COMPRESSOR_ZLIB = 3

# UE5.6 tagged property flags
PROP_FLAG_ARRAY_INDEX = 0x01
PROP_FLAG_GUID = 0x02
PROP_FLAG_HAS_EXT = 0x04
PROP_FLAG_BOOL_TRUE = 0x10

# .NET DateTime ticks epoch offset (1970-01-01T00:00:00Z in 100ns ticks since 0001-01-01)
_DOTNET_EPOCH_TICKS = 621_355_968_000_000_000

_UNPACK_I32 = struct.Struct("<i").unpack_from
_UNPACK_U32 = struct.Struct("<I").unpack_from
_UNPACK_I64 = struct.Struct("<q").unpack_from
_UNPACK_F32 = struct.Struct("<f").unpack_from
_UNPACK_F64 = struct.Struct("<d").unpack_from
_UNPACK_3H = struct.Struct("<HHH").unpack_from
_UNPACK_ACTOR_XFORM = struct.Struct("<i4f3f3fi").unpack_from
_UNPACK_OBJ_DATA_HDR = struct.Struct("<iii").unpack_from
_UNPACK_CHUNK_HDR = struct.Struct(CHUNK_HEADER_FMT).unpack_from


class SaveFormatError(ValueError):
    """Raised when a .sav file violates the expected SaveVersion 60 binary layout."""


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SaveHeader:
    save_header_version: int
    save_version: int
    build_version: int
    save_name: str
    map_name: str
    map_options: str
    session_name: str
    play_duration_seconds: int
    save_date_time_ticks: int
    session_visibility: int
    editor_object_version: int
    mod_metadata: str
    is_modded_save: int
    save_identifier: str
    is_partitioned_world: int
    save_data_hash_valid: int
    save_data_hash_bytes: bytes
    save_data_hash_hex: str
    is_creative_mode_enabled: int
    header_end: int
    save_name_offset: int
    save_name_end: int

    @property
    def save_datetime_utc(self) -> datetime:
        """Convert .NET ticks to a timezone-aware UTC datetime."""
        seconds = (self.save_date_time_ticks - _DOTNET_EPOCH_TICKS) / 10_000_000.0
        return datetime.fromtimestamp(seconds, tz=timezone.utc)

    @property
    def save_timestamp_iso(self) -> str:
        return self.save_datetime_utc.isoformat()


@dataclass(slots=True)
class ChunkInfo:
    offset: int
    compressed_size: int
    uncompressed_size: int
    max_chunk_size: int
    compressor: int


@dataclass(slots=True)
class DecompressedSave:
    header: SaveHeader
    body: bytes
    chunks: list[ChunkInfo]
    eof_aligned: bool
    md5_hex: str
    md5_matches: bool
    raw_size: int


@dataclass(slots=True)
class VersionBlock:
    zero: int
    ue4_version: int
    ue5_version: int
    licensee_version: int
    engine_major: int
    engine_minor: int
    engine_patch: int
    changelist: int
    branch: str
    custom_versions_count: int
    start_offset: int
    end_offset: int


@dataclass(slots=True)
class ValidationGrid:
    name: str
    cell_size: int
    grid_hash: int
    cell_count: int


@dataclass(slots=True)
class SublevelSummary:
    level_name: str
    object_count: int
    toc_version: int
    version_block_flag: int
    destroyed_count: int


@dataclass(frozen=True, slots=True)
class ObjRef:
    level: str
    path: str


@dataclass(frozen=True, slots=True)
class TypeNode:
    name: str
    inners: tuple[TypeNode, ...] = ()

    def format(self) -> str:
        if not self.inners:
            return self.name
        inner_str = ",".join(child.format() for child in self.inners)
        return f"{self.name}({inner_str})"


@dataclass(slots=True)
class RawProperty:
    name: str
    key: str
    type_node: TypeNode
    size: int
    flags: int
    array_index: int
    value_start: int
    value_end: int
    prop_start: int
    prop_end: int

    @property
    def bool_value(self) -> bool:
        return bool(self.flags & PROP_FLAG_BOOL_TRUE)


@dataclass(slots=True)
class FTextValue:
    flags: int
    history_type: int
    text: str
    has_culture_invariant: int | None = None
    namespace: str | None = None
    key: str | None = None
    raw_bytes: bytes = b""


@dataclass(slots=True)
class ObjectSpan:
    """Exact byte-offset and header record for one persistent-level object."""

    index: int
    obj_type: int
    class_path: str
    root_object: str
    instance_name: str
    object_flags: int
    quat: tuple[float, float, float, float] | None
    pos: tuple[float, float, float] | None
    scale: tuple[float, float, float] | None
    outer_path: str | None
    need_transform: int | None = None
    was_placed_in_level: int | None = None
    object_save_version: int = 0
    should_migrate: int = 0
    obj_record_start: int = 0
    size_offset: int = 0
    payload_start: int = 0
    payload_end: int = 0
    props_start: int | None = None
    props_end: int | None = None
    trailing_start: int | None = None
    trailing_end: int | None = None
    version_flag_offset: int = 0
    version_flag: int = 0
    obj_record_end: int = 0

    @property
    def is_actor(self) -> bool:
        return self.obj_type == 1

    @property
    def payload_size(self) -> int:
        return self.payload_end - self.payload_start

    @property
    def short_class(self) -> str:
        dot = self.class_path.rfind(".")
        return self.class_path[dot + 1 :] if dot >= 0 else self.class_path


@dataclass(slots=True)
class BodyWalkResult:
    body_size_offset: int
    body_size: int
    version_block: VersionBlock
    validation_grids: list[ValidationGrid]
    sublevels: list[SublevelSummary]
    sublevels_v60_count: int
    sublevels_v52_count: int
    sublevel_object_count: int
    persistent_start: int
    persistent_header_len_offset: int
    persistent_header_len: int
    persistent_data_len_offset: int
    persistent_data_len: int
    persistent_data_end: int
    persistent_object_count: int
    persistent_collectables_count: int
    persistent_destroyed_count: int
    unresolved_count: int
    eof_offset: int
    eof_exact: bool
    objects: list[ObjectSpan] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Low-level primitives
# ---------------------------------------------------------------------------


def read_fstring(buf: bytes | memoryview, offset: int) -> tuple[str, int]:
    """Read an Unreal FString at `offset`.

    Positive length = ASCII/UTF-8 byte count including trailing NUL.
    Negative length = UTF-16LE code unit count including trailing NUL.
    Zero length = empty string.
    """
    length = _UNPACK_I32(buf, offset)[0]
    offset += 4
    if length == 0:
        return "", offset
    if length < 0:
        byte_len = -2 * length
        raw = bytes(buf[offset : offset + byte_len])
        offset += byte_len
        return raw.decode("utf-16le", errors="replace").rstrip("\x00"), offset
    raw = bytes(buf[offset : offset + length])
    offset += length
    if raw and raw[-1] == 0:
        raw = raw[:-1]
    return raw.decode("utf-8", errors="replace"), offset


def skip_fstring(buf: bytes | memoryview, offset: int) -> int:
    """Advance past an FString without decoding it."""
    length = _UNPACK_I32(buf, offset)[0]
    offset += 4
    if length == 0:
        return offset
    if length < 0:
        return offset - 2 * length
    return offset + length


def read_obj_ref(buf: bytes | memoryview, offset: int) -> tuple[ObjRef, int]:
    """Read an Unreal ObjectReference (FString level, FString path)."""
    level, offset = read_fstring(buf, offset)
    path, offset = read_fstring(buf, offset)
    return ObjRef(level=level, path=path), offset


def read_ftext(buf: bytes | memoryview, start: int, end: int) -> FTextValue:
    """Read an Unreal FText preserving flags and historyType.

    Handles:
    - history_type == 255 (-1, ETextHistoryType::None):
      i32 flags, u8 history_type(255), i32 has_culture_invariant, [FString if != 0]
    - history_type == 0 (ETextHistoryType::Base):
      i32 flags, u8 history_type(0), FString namespace, FString key, FString source
    - Other history types: preserves raw_bytes and flags/history_type cleanly.
    """
    raw_bytes = bytes(buf[start:end])
    if end - start < 5:
        return FTextValue(flags=0, history_type=255, text="", raw_bytes=raw_bytes)
    flags = _UNPACK_I32(buf, start)[0]
    history_type = buf[start + 4]
    pos = start + 5

    if history_type == 255:
        if pos + 4 <= end:
            has_inv = _UNPACK_I32(buf, pos)[0]
            pos += 4
            text = ""
            if has_inv and pos + 4 <= end:
                text, pos = read_fstring(buf, pos)
            return FTextValue(
                flags=flags,
                history_type=history_type,
                text=text,
                has_culture_invariant=has_inv,
                raw_bytes=raw_bytes,
            )
        return FTextValue(flags=flags, history_type=history_type, text="", raw_bytes=raw_bytes)

    if history_type == 0:
        ns, pos = read_fstring(buf, pos)
        key, pos = read_fstring(buf, pos)
        source, pos = read_fstring(buf, pos)
        return FTextValue(
            flags=flags,
            history_type=history_type,
            text=source,
            namespace=ns,
            key=key,
            raw_bytes=raw_bytes,
        )

    # Fallback for rare history types (e.g. StringTableEntry, ArgumentFormat)
    text = ""
    if pos + 4 <= end:
        try:
            text, _ = read_fstring(buf, pos)
        except Exception:
            text = ""
    return FTextValue(flags=flags, history_type=history_type, text=text, raw_bytes=raw_bytes)


def read_type_node(buf: bytes | memoryview, offset: int) -> tuple[TypeNode, int]:
    """Read a recursive UE5.6 FPropertyTypeName node."""
    name, offset = read_fstring(buf, offset)
    count = _UNPACK_I32(buf, offset)[0]
    offset += 4
    if count == 0:
        return TypeNode(name=name, inners=()), offset
    inners: list[TypeNode] = []
    for _ in range(count):
        child, offset = read_type_node(buf, offset)
        inners.append(child)
    return TypeNode(name=name, inners=tuple(inners)), offset


def parse_properties_list(
    buf: bytes | memoryview, start: int, end: int
) -> tuple[list[RawProperty], int]:
    """Parse UE5.6 tagged properties from `start` until FString 'None' or `end`.

    Returns (properties_list, end_offset_after_none_terminator).
    Handles tag flags:
      0x01: i32 arrayIndex
      0x02: u8[16] property GUID
      0x04: u8 ext (if ext & 0x02: +1 extra byte)
      0x10: BoolProperty value (when size == 0)
    """
    props: list[RawProperty] = []
    pos = start
    while pos < end:
        prop_start = pos
        name, pos = read_fstring(buf, pos)
        if name == "None" or name == "":
            break
        type_node, pos = read_type_node(buf, pos)
        size = _UNPACK_I32(buf, pos)[0]
        pos += 4
        flags = buf[pos]
        pos += 1
        array_index = 0
        if flags & PROP_FLAG_ARRAY_INDEX:
            array_index = _UNPACK_I32(buf, pos)[0]
            pos += 4
        if flags & PROP_FLAG_GUID:
            pos += 16
        if flags & PROP_FLAG_HAS_EXT:
            ext = buf[pos]
            pos += 1
            if ext & 0x02:
                pos += 1
        value_start = pos
        value_end = pos + size
        if value_end > end:
            raise SaveFormatError(
                f"Property {name!r} at {prop_start} overflows container end "
                f"({value_end} > {end})"
            )
        pos = value_end
        key = name if array_index == 0 else f"{name}[{array_index}]"
        props.append(
            RawProperty(
                name=name,
                key=key,
                type_node=type_node,
                size=size,
                flags=flags,
                array_index=array_index,
                value_start=value_start,
                value_end=value_end,
                prop_start=prop_start,
                prop_end=value_end,
            )
        )
    return props, pos


def parse_properties(
    buf: bytes | memoryview, start: int, end: int
) -> tuple[dict[str, RawProperty], int]:
    """Parse UE5.6 tagged properties into a dict keyed by property key."""
    prop_list, pos = parse_properties_list(buf, start, end)
    return {p.key: p for p in prop_list}, pos


# ---------------------------------------------------------------------------
# Save header & compressed chunks
# ---------------------------------------------------------------------------


def read_save_header(raw: bytes | memoryview) -> SaveHeader:
    """Parse the uncompressed SaveHeader (v14) from the start of a .sav buffer."""
    pos = 0
    header_version = _UNPACK_I32(raw, pos)[0]
    pos += 4
    save_version = _UNPACK_I32(raw, pos)[0]
    pos += 4
    build_version = _UNPACK_I32(raw, pos)[0]
    pos += 4

    save_name_offset = pos
    save_name, pos = read_fstring(raw, pos)
    save_name_end = pos

    map_name, pos = read_fstring(raw, pos)
    map_options, pos = read_fstring(raw, pos)
    session_name, pos = read_fstring(raw, pos)

    play_duration = _UNPACK_I32(raw, pos)[0]
    pos += 4
    save_ticks = _UNPACK_I64(raw, pos)[0]
    pos += 8

    session_visibility = raw[pos]
    pos += 1

    editor_object_version = _UNPACK_I32(raw, pos)[0]
    pos += 4
    mod_metadata, pos = read_fstring(raw, pos)
    is_modded_save = _UNPACK_I32(raw, pos)[0]
    pos += 4
    save_identifier, pos = read_fstring(raw, pos)
    is_partitioned_world = _UNPACK_I32(raw, pos)[0]
    pos += 4

    # FMD5Hash SaveDataHash = { i32 bIsValid, u8[16] digest }
    hash_valid = _UNPACK_I32(raw, pos)[0]
    pos += 4
    hash_bytes = bytes(raw[pos : pos + 16])
    pos += 16
    hash_hex = hash_bytes.hex()

    is_creative_mode = _UNPACK_I32(raw, pos)[0]
    pos += 4

    return SaveHeader(
        save_header_version=header_version,
        save_version=save_version,
        build_version=build_version,
        save_name=save_name,
        map_name=map_name,
        map_options=map_options,
        session_name=session_name,
        play_duration_seconds=play_duration,
        save_date_time_ticks=save_ticks,
        session_visibility=session_visibility,
        editor_object_version=editor_object_version,
        mod_metadata=mod_metadata,
        is_modded_save=is_modded_save,
        save_identifier=save_identifier,
        is_partitioned_world=is_partitioned_world,
        save_data_hash_valid=hash_valid,
        save_data_hash_bytes=hash_bytes,
        save_data_hash_hex=hash_hex,
        is_creative_mode_enabled=is_creative_mode,
        header_end=pos,
        save_name_offset=save_name_offset,
        save_name_end=save_name_end,
    )


def read_save_header_from_file(path: str | Path, max_header_bytes: int = 65536) -> SaveHeader:
    """Fast header-only read from disk without decompressing chunk payloads."""
    with open(path, "rb") as fh:
        head = fh.read(max_header_bytes)
    return read_save_header(head)


def verify_save_hash_md5(
    raw: bytes | memoryview, header: SaveHeader | None = None
) -> tuple[str, bool]:
    """Compute MD5 of all compressed bytes after `header_end` and compare to SaveDataHash."""
    hdr = header if header is not None else read_save_header(raw)
    digest = hashlib.md5(raw[hdr.header_end :]).hexdigest()
    matches = bool(hdr.save_data_hash_valid) and (digest == hdr.save_data_hash_hex)
    return digest, matches


def decompress_chunks(
    raw: bytes | memoryview, header_end: int
) -> tuple[bytes, list[ChunkInfo], bool]:
    """Decompress all 49-byte v2 zlib chunks from `header_end` to EOF."""
    total_len = len(raw)
    pos = header_end
    parts: list[bytes] = []
    chunks: list[ChunkInfo] = []

    while pos < total_len:
        if pos + CHUNK_HEADER_SIZE > total_len:
            raise SaveFormatError(
                f"Truncated chunk header at offset {pos} (remaining {total_len - pos} bytes)"
            )
        tag, tag2, max_chunk, compressor, c_size, u_size, c_size2, u_size2 = _UNPACK_CHUNK_HDR(
            raw, pos
        )
        if tag != CHUNK_MAGIC or tag2 != CHUNK_V2_TAG:
            raise SaveFormatError(
                f"Invalid chunk header magic at offset {pos}: "
                f"tag={tag:#x}, tag2={tag2:#x}"
            )
        if compressor != COMPRESSOR_ZLIB:
            raise SaveFormatError(
                f"Unsupported chunk compressor {compressor} at offset {pos} (expected zlib=3)"
            )
        if c_size != c_size2 or u_size != u_size2 or c_size < 0 or u_size < 0:
            raise SaveFormatError(
                f"Mismatched chunk sizes at offset {pos}: "
                f"({c_size}, {u_size}) vs ({c_size2}, {u_size2})"
            )
        chunk_offset = pos
        pos += CHUNK_HEADER_SIZE
        if pos + c_size > total_len:
            raise SaveFormatError(
                f"Truncated chunk payload at offset {chunk_offset}: "
                f"need {c_size} bytes, only {total_len - pos} remain"
            )
        decompressed = zlib.decompress(raw[pos : pos + c_size])
        if len(decompressed) != u_size:
            raise SaveFormatError(
                f"Decompressed chunk length mismatch at offset {chunk_offset}: "
                f"got {len(decompressed)}, expected {u_size}"
            )
        parts.append(decompressed)
        chunks.append(
            ChunkInfo(
                offset=chunk_offset,
                compressed_size=c_size,
                uncompressed_size=u_size,
                max_chunk_size=max_chunk,
                compressor=compressor,
            )
        )
        pos += c_size

    eof_aligned = pos == total_len
    return b"".join(parts), chunks, eof_aligned


def read_sav_bytes(raw: bytes) -> DecompressedSave:
    """Parse header, compute MD5, and decompress all chunks from raw `.sav` bytes."""
    header = read_save_header(raw)
    md5_hex, md5_matches = verify_save_hash_md5(raw, header)
    body, chunks, eof_aligned = decompress_chunks(raw, header.header_end)
    return DecompressedSave(
        header=header,
        body=body,
        chunks=chunks,
        eof_aligned=eof_aligned,
        md5_hex=md5_hex,
        md5_matches=md5_matches,
        raw_size=len(raw),
    )


def read_sav_file(path: str | Path) -> DecompressedSave:
    """Read a `.sav` file strictly read-only (`open(path, 'rb')`) and decompress it."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return read_sav_bytes(raw)


# ---------------------------------------------------------------------------
# Decompressed body walker (SaveVersion 60, byte 0 to exact EOF)
# ---------------------------------------------------------------------------


def read_version_block(buf: bytes | memoryview, offset: int) -> tuple[VersionBlock, int]:
    """Read a UE5.6 package/engine/custom-version block."""
    start = offset
    zero = _UNPACK_I32(buf, offset)[0]
    ue4 = _UNPACK_I32(buf, offset + 4)[0]
    ue5 = _UNPACK_I32(buf, offset + 8)[0]
    licensee = _UNPACK_I32(buf, offset + 12)[0]
    offset += 16
    major, minor, patch = _UNPACK_3H(buf, offset)
    offset += 6
    changelist = _UNPACK_U32(buf, offset)[0]
    offset += 4
    branch, offset = read_fstring(buf, offset)
    n_custom = _UNPACK_I32(buf, offset)[0]
    offset += 4
    offset += n_custom * 20  # 16-byte GUID + i32 version per custom version
    return (
        VersionBlock(
            zero=zero,
            ue4_version=ue4,
            ue5_version=ue5,
            licensee_version=licensee,
            engine_major=major,
            engine_minor=minor,
            engine_patch=patch,
            changelist=changelist,
            branch=branch,
            custom_versions_count=n_custom,
            start_offset=start,
            end_offset=offset,
        ),
        offset,
    )


def _skip_version_block(buf: bytes | memoryview, offset: int) -> int:
    """Fast-skip a VersionBlock without allocating a dataclass."""
    offset += 26  # 4 * i32 + 3 * u16 + u32
    offset = skip_fstring(buf, offset)
    n_custom = _UNPACK_I32(buf, offset)[0]
    offset += 4 + n_custom * 20
    return offset


def walk_body(body: bytes) -> BodyWalkResult:
    """Walk a SaveVersion 60 decompressed body from byte 0 to exact EOF.

    Indexes every persistent-level ObjectHeader + ObjectData byte span without
    eagerly decoding object properties.
    """
    mv = memoryview(body)
    total_len = len(body)
    if total_len < 8:
        raise SaveFormatError(f"Body too short: {total_len} bytes")

    body_size_offset = 0
    body_size = _UNPACK_I64(mv, 0)[0]
    if body_size != total_len - 8:
        raise SaveFormatError(
            f"Body size prefix mismatch: header={body_size}, actual={total_len - 8}"
        )
    pos = 8

    # Top-level VersionBlock
    version_block, pos = read_version_block(mv, pos)

    # Validation grids
    n_grids = _UNPACK_I32(mv, pos)[0]
    pos += 4
    grids: list[ValidationGrid] = []
    for _ in range(n_grids):
        gname, pos = read_fstring(mv, pos)
        cell_size = _UNPACK_I32(mv, pos)[0]
        grid_hash = _UNPACK_U32(mv, pos + 4)[0]
        n_cells = _UNPACK_I32(mv, pos + 8)[0]
        pos += 12
        for _ in range(n_cells):
            pos = skip_fstring(mv, pos)
            pos += 4  # u32 cell hash
        grids.append(
            ValidationGrid(
                name=gname,
                cell_size=cell_size,
                grid_hash=grid_hash,
                cell_count=n_cells,
            )
        )

    # Sublevels (mixed v60 and v52 trailers)
    n_sublevels = _UNPACK_I32(mv, pos)[0]
    pos += 4
    sublevels: list[SublevelSummary] = []
    sublevels_v60 = 0
    sublevels_v52 = 0
    sublevel_object_count = 0

    for idx in range(n_sublevels):
        level_name, pos = read_fstring(mv, pos)

        # Sublevel headers block
        hdr_len = _UNPACK_I64(mv, pos)[0]
        pos += 8
        hdr_start = pos
        n_obj = _UNPACK_I32(mv, pos)[0]
        pos += 4
        for _ in range(n_obj):
            obj_type = _UNPACK_I32(mv, pos)[0]
            pos += 4
            pos = skip_fstring(mv, pos)  # classPath
            pos = skip_fstring(mv, pos)  # rootObject
            pos = skip_fstring(mv, pos)  # instanceName
            pos += 4  # u32 objectFlags
            if obj_type == 1:
                pos += 48  # needTransform(4) + quat(16) + pos(12) + scale(12) + placed(4)
            else:
                pos = skip_fstring(mv, pos)  # outerPath
        if hdr_start + hdr_len - pos > 0:
            n_collect = _UNPACK_I32(mv, pos)[0]
            pos += 4
            for _ in range(n_collect):
                pos = skip_fstring(mv, pos)
                pos = skip_fstring(mv, pos)
        if pos != hdr_start + hdr_len:
            raise SaveFormatError(
                f"Sublevel {idx} ({level_name!r}) header misaligned: "
                f"pos={pos}, expected={hdr_start + hdr_len}"
            )

        # Sublevel data block
        data_len = _UNPACK_I64(mv, pos)[0]
        pos += 8
        data_start = pos
        n_obj_data = _UNPACK_I32(mv, pos)[0]
        pos += 4
        if n_obj_data != n_obj:
            raise SaveFormatError(
                f"Sublevel {idx} ({level_name!r}) object count mismatch: "
                f"headers={n_obj}, data={n_obj_data}"
            )
        for _ in range(n_obj_data):
            # objectSaveVersion(4), shouldMigrate(4), payloadSize(4)
            payload_sz = _UNPACK_I32(mv, pos + 8)[0]
            pos += 12 + payload_sz
            vflag = _UNPACK_I32(mv, pos)[0]
            pos += 4
            if vflag:
                pos = _skip_version_block(mv, pos)
        if pos != data_start + data_len:
            raise SaveFormatError(
                f"Sublevel {idx} ({level_name!r}) data misaligned: "
                f"pos={pos}, expected={data_start + data_len}"
            )

        # Sublevel trailer (toc version + destroyed ObjRefs + versionFlag)
        toc_version = _UNPACK_I32(mv, pos)[0]
        n_destroyed = _UNPACK_I32(mv, pos + 4)[0]
        pos += 8
        for _ in range(n_destroyed):
            pos = skip_fstring(mv, pos)
            pos = skip_fstring(mv, pos)
        level_vflag = _UNPACK_I32(mv, pos)[0]
        pos += 4
        if level_vflag:
            pos = _skip_version_block(mv, pos)

        if toc_version == 60:
            sublevels_v60 += 1
        elif toc_version == 52:
            sublevels_v52 += 1
        sublevel_object_count += n_obj
        sublevels.append(
            SublevelSummary(
                level_name=level_name,
                object_count=n_obj,
                toc_version=toc_version,
                version_block_flag=level_vflag,
                destroyed_count=n_destroyed,
            )
        )

    # Persistent level (no levelName prefix)
    persistent_start = pos
    persistent_header_len_offset = pos
    persistent_header_len = _UNPACK_I64(mv, pos)[0]
    pos += 8
    p_hdr_start = pos
    n_persist = _UNPACK_I32(mv, pos)[0]
    pos += 4

    objects: list[ObjectSpan] = []
    objects_append = objects.append
    for idx in range(n_persist):
        obj_type = _UNPACK_I32(mv, pos)[0]
        pos += 4
        class_path, pos = read_fstring(mv, pos)
        root_object, pos = read_fstring(mv, pos)
        instance_name, pos = read_fstring(mv, pos)
        object_flags = _UNPACK_U32(mv, pos)[0]
        pos += 4
        if obj_type == 1:
            (
                need_xform,
                qx,
                qy,
                qz,
                qw,
                px,
                py,
                pz,
                sx,
                sy,
                sz,
                placed,
            ) = _UNPACK_ACTOR_XFORM(mv, pos)
            pos += 48
            objects_append(
                ObjectSpan(
                    index=idx,
                    obj_type=obj_type,
                    class_path=class_path,
                    root_object=root_object,
                    instance_name=instance_name,
                    object_flags=object_flags,
                    quat=(qx, qy, qz, qw),
                    pos=(px, py, pz),
                    scale=(sx, sy, sz),
                    outer_path=None,
                    need_transform=need_xform,
                    was_placed_in_level=placed,
                )
            )
        else:
            outer_path, pos = read_fstring(mv, pos)
            objects_append(
                ObjectSpan(
                    index=idx,
                    obj_type=obj_type,
                    class_path=class_path,
                    root_object=root_object,
                    instance_name=instance_name,
                    object_flags=object_flags,
                    quat=None,
                    pos=None,
                    scale=None,
                    outer_path=outer_path,
                )
            )

    # Persistent level collectables TMap<FString, TArray<ObjRef>>
    n_collect_map = _UNPACK_I32(mv, pos)[0]
    pos += 4
    collectables_total = 0
    for _ in range(n_collect_map):
        pos = skip_fstring(mv, pos)
        c = _UNPACK_I32(mv, pos)[0]
        pos += 4
        collectables_total += c
        for _ in range(c):
            pos = skip_fstring(mv, pos)
            pos = skip_fstring(mv, pos)

    if pos != p_hdr_start + persistent_header_len:
        raise SaveFormatError(
            f"Persistent level header misaligned: pos={pos}, "
            f"expected={p_hdr_start + persistent_header_len}"
        )

    # Persistent level data section
    persistent_data_len_offset = pos
    persistent_data_len = _UNPACK_I64(mv, pos)[0]
    pos += 8
    p_data_start = pos
    n_persist_data = _UNPACK_I32(mv, pos)[0]
    pos += 4
    if n_persist_data != n_persist:
        raise SaveFormatError(
            f"Persistent level object count mismatch: headers={n_persist}, data={n_persist_data}"
        )

    for idx in range(n_persist_data):
        obj = objects[idx]
        rec_start = pos
        obj_save_ver, should_mig, payload_sz = _UNPACK_OBJ_DATA_HDR(mv, pos)
        size_off = pos + 8
        payload_start = pos + 12
        payload_end = payload_start + payload_sz
        pos = payload_end
        vflag_off = pos
        vflag = _UNPACK_I32(mv, pos)[0]
        pos += 4
        if vflag:
            pos = _skip_version_block(mv, pos)
        obj.object_save_version = obj_save_ver
        obj.should_migrate = should_mig
        obj.obj_record_start = rec_start
        obj.size_offset = size_off
        obj.payload_start = payload_start
        obj.payload_end = payload_end
        obj.version_flag_offset = vflag_off
        obj.version_flag = vflag
        obj.obj_record_end = pos

    persistent_data_end = pos
    if pos != p_data_start + persistent_data_len:
        raise SaveFormatError(
            f"Persistent level data misaligned: pos={pos}, "
            f"expected={p_data_start + persistent_data_len}"
        )

    # Persistent level destroyed actors TMap<FString, TArray<ObjRef>>
    n_destroyed_map = _UNPACK_I32(mv, pos)[0]
    pos += 4
    destroyed_total = 0
    for _ in range(n_destroyed_map):
        pos = skip_fstring(mv, pos)
        c = _UNPACK_I32(mv, pos)[0]
        pos += 4
        destroyed_total += c
        for _ in range(c):
            pos = skip_fstring(mv, pos)
            pos = skip_fstring(mv, pos)

    # Trailing unresolved map
    n_unresolved = _UNPACK_I32(mv, pos)[0]
    pos += 4
    for _ in range(n_unresolved):
        pos = skip_fstring(mv, pos)
        pos = skip_fstring(mv, pos)

    eof_exact = pos == total_len
    if not eof_exact:
        raise SaveFormatError(
            f"Body walk did not end at exact EOF: pos={pos}, body_len={total_len}"
        )

    return BodyWalkResult(
        body_size_offset=body_size_offset,
        body_size=body_size,
        version_block=version_block,
        validation_grids=grids,
        sublevels=sublevels,
        sublevels_v60_count=sublevels_v60,
        sublevels_v52_count=sublevels_v52,
        sublevel_object_count=sublevel_object_count,
        persistent_start=persistent_start,
        persistent_header_len_offset=persistent_header_len_offset,
        persistent_header_len=persistent_header_len,
        persistent_data_len_offset=persistent_data_len_offset,
        persistent_data_len=persistent_data_len,
        persistent_data_end=persistent_data_end,
        persistent_object_count=n_persist,
        persistent_collectables_count=collectables_total,
        persistent_destroyed_count=destroyed_total,
        unresolved_count=n_unresolved,
        eof_offset=pos,
        eof_exact=eof_exact,
        objects=objects,
    )


def decode_object_payload(
    body: bytes | memoryview, span: ObjectSpan
) -> tuple[ObjRef | None, list[ObjRef], int, list[RawProperty], dict[str, RawProperty]]:
    """Decode one object's payload and populate its props/trailing byte spans.

    Mutates `span.props_start`, `span.props_end`, `span.trailing_start`, and
    `span.trailing_end` in place so downstream patchers have exact byte ranges.
    """
    pos = span.payload_start
    end = span.payload_end
    parent_ref: ObjRef | None = None
    components: list[ObjRef] = []

    if span.obj_type == 1:
        parent_ref, pos = read_obj_ref(body, pos)
        n_comp = _UNPACK_I32(body, pos)[0]
        pos += 4
        for _ in range(n_comp):
            cref, pos = read_obj_ref(body, pos)
            components.append(cref)

    serialization_control = body[pos]
    pos += 1
    props_start = pos

    prop_list, props_end = parse_properties_list(body, props_start, end)
    prop_dict = {p.key: p for p in prop_list}

    span.props_start = props_start
    span.props_end = props_end
    span.trailing_start = props_end
    span.trailing_end = end

    return parent_ref, components, serialization_control, prop_list, prop_dict


def unpack_i32(buf: bytes | memoryview, offset: int) -> int:
    return _UNPACK_I32(buf, offset)[0]


def unpack_u32(buf: bytes | memoryview, offset: int) -> int:
    return _UNPACK_U32(buf, offset)[0]


def unpack_i64(buf: bytes | memoryview, offset: int) -> int:
    return _UNPACK_I64(buf, offset)[0]


def unpack_f32(buf: bytes | memoryview, offset: int) -> float:
    return _UNPACK_F32(buf, offset)[0]


def unpack_f64(buf: bytes | memoryview, offset: int) -> float:
    return _UNPACK_F64(buf, offset)[0]


def unpack_vec3_f64(buf: bytes | memoryview, offset: int) -> tuple[float, float, float]:
    return struct.unpack_from("<3d", buf, offset)


def unpack_quat_f64(buf: bytes | memoryview, offset: int) -> tuple[float, float, float, float]:
    return struct.unpack_from("<4d", buf, offset)


__all__ = [
    "BodyWalkResult",
    "CHUNK_HEADER_FMT",
    "CHUNK_HEADER_SIZE",
    "CHUNK_MAGIC",
    "CHUNK_V2_TAG",
    "COMPRESSOR_ZLIB",
    "ChunkInfo",
    "DEFAULT_MAX_CHUNK_SIZE",
    "DecompressedSave",
    "FTextValue",
    "ObjRef",
    "ObjectSpan",
    "PROP_FLAG_ARRAY_INDEX",
    "PROP_FLAG_BOOL_TRUE",
    "PROP_FLAG_GUID",
    "PROP_FLAG_HAS_EXT",
    "RawProperty",
    "SaveFormatError",
    "SaveHeader",
    "SublevelSummary",
    "TypeNode",
    "ValidationGrid",
    "VersionBlock",
    "decode_object_payload",
    "decompress_chunks",
    "parse_properties",
    "parse_properties_list",
    "read_fstring",
    "read_ftext",
    "read_obj_ref",
    "read_sav_bytes",
    "read_sav_file",
    "read_save_header",
    "read_save_header_from_file",
    "read_type_node",
    "read_version_block",
    "skip_fstring",
    "unpack_f32",
    "unpack_f64",
    "unpack_i32",
    "unpack_i64",
    "unpack_quat_f64",
    "unpack_u32",
    "unpack_vec3_f64",
    "verify_save_hash_md5",
    "walk_body",
]
