"""Lazy SaveWorld, ByteSpanIndex, compact index cache, and subprocess parse wrapper.

Designed for low memory overhead on 142 MB+ Satisfactory 1.2.6 saves:
- Walks the full body to build a compact ByteSpanIndex of all persistent objects.
- Never eagerly decodes FGLightweightBuildableSubsystem or FGConveyorChainActor
  native blobs.
- Decodes object payloads lazily on demand and populates exact props/trailing
  byte spans needed by Wave 2's streaming surgical patcher.
- Persists/reloads compact ByteSpanIndex cache files under data/cache/.
- Provides `parse_save_in_subprocess` so FastAPI's async loop never stalls.
"""

from __future__ import annotations

import collections
import concurrent.futures
import json
import multiprocessing
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from .reader import (
    BodyWalkResult,
    ChunkInfo,
    DecompressedSave,
    ObjRef,
    ObjectSpan,
    RawProperty,
    SaveHeader,
    SublevelSummary,
    ValidationGrid,
    VersionBlock,
    decode_object_payload,
    read_sav_bytes,
    read_sav_file,
    walk_body,
)

INDEX_CACHE_VERSION = 1

SKIP_EAGER_SHORT_CLASSES: frozenset[str] = frozenset(
    {
        "FGLightweightBuildableSubsystem",
        "FGConveyorChainActor",
        "FGConveyorChainActor_RepSizeMedium",
        "FGConveyorChainActor_RepSizeLarge",
        "FGConveyorChainActor_RepSizeHuge",
    }
)


def is_skipped_native_blob_class(class_path: str) -> bool:
    """Return True for native-blob classes that should not be eagerly decoded in v1."""
    dot = class_path.rfind(".")
    short = class_path[dot + 1 :] if dot >= 0 else class_path
    return short in SKIP_EAGER_SHORT_CLASSES or short.startswith("FGConveyorChainActor")


@dataclass(slots=True)
class DecodedObject:
    """Lazily decoded tagged properties and trailing bytes for one persistent object."""

    span: ObjectSpan
    parent_ref: ObjRef | None
    components: list[ObjRef]
    serialization_control: int
    property_list: list[RawProperty]
    properties: dict[str, RawProperty]
    trailing_bytes: memoryview

    @property
    def instance_name(self) -> str:
        return self.span.instance_name

    @property
    def class_path(self) -> str:
        return self.span.class_path

    @property
    def short_class(self) -> str:
        return self.span.short_class


class ByteSpanIndex:
    """Exact byte-offset index for a SaveVersion 60 save and its persistent objects."""

    __slots__ = (
        "md5_hex",
        "header_end",
        "body_size_offset",
        "body_size",
        "persistent_start",
        "persistent_header_len_offset",
        "persistent_header_len",
        "persistent_data_len_offset",
        "persistent_data_len",
        "persistent_data_end",
        "persistent_object_count",
        "eof_offset",
        "eof_exact",
        "objects",
        "by_instance_name",
        "by_class",
        "by_short_class",
    )

    def __init__(
        self,
        *,
        md5_hex: str,
        header_end: int,
        body_size_offset: int,
        body_size: int,
        persistent_start: int,
        persistent_header_len_offset: int,
        persistent_header_len: int,
        persistent_data_len_offset: int,
        persistent_data_len: int,
        persistent_data_end: int,
        persistent_object_count: int,
        eof_offset: int,
        eof_exact: bool,
        objects: list[ObjectSpan],
    ) -> None:
        self.md5_hex = md5_hex
        self.header_end = header_end
        self.body_size_offset = body_size_offset
        self.body_size = body_size
        self.persistent_start = persistent_start
        self.persistent_header_len_offset = persistent_header_len_offset
        self.persistent_header_len = persistent_header_len
        self.persistent_data_len_offset = persistent_data_len_offset
        self.persistent_data_len = persistent_data_len
        self.persistent_data_end = persistent_data_end
        self.persistent_object_count = persistent_object_count
        self.eof_offset = eof_offset
        self.eof_exact = eof_exact
        self.objects = objects

        by_instance_name: dict[str, int] = {}
        by_class: dict[str, list[int]] = collections.defaultdict(list)
        by_short_class: dict[str, list[int]] = collections.defaultdict(list)
        for obj in objects:
            by_instance_name[obj.instance_name] = obj.index
            by_class[obj.class_path].append(obj.index)
            by_short_class[obj.short_class].append(obj.index)
        self.by_instance_name = by_instance_name
        self.by_class = dict(by_class)
        self.by_short_class = dict(by_short_class)

    @classmethod
    def from_walk(cls, header_end: int, md5_hex: str, walk: BodyWalkResult) -> ByteSpanIndex:
        return cls(
            md5_hex=md5_hex,
            header_end=header_end,
            body_size_offset=walk.body_size_offset,
            body_size=walk.body_size,
            persistent_start=walk.persistent_start,
            persistent_header_len_offset=walk.persistent_header_len_offset,
            persistent_header_len=walk.persistent_header_len,
            persistent_data_len_offset=walk.persistent_data_len_offset,
            persistent_data_len=walk.persistent_data_len,
            persistent_data_end=walk.persistent_data_end,
            persistent_object_count=walk.persistent_object_count,
            eof_offset=walk.eof_offset,
            eof_exact=walk.eof_exact,
            objects=walk.objects,
        )

    def get(self, instance_name: str) -> ObjectSpan | None:
        idx = self.by_instance_name.get(instance_name)
        return self.objects[idx] if idx is not None else None

    def indices_for_class(self, class_path_or_short: str) -> list[int]:
        if class_path_or_short in self.by_class:
            return self.by_class[class_path_or_short]
        return self.by_short_class.get(class_path_or_short, [])

    def save_cache(self, cache_path: str | Path) -> Path:
        """Persist a compact zlib-compressed JSON ByteSpanIndex cache file."""
        path = Path(cache_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        # Intern repeated strings (class_path, root_object) to keep the cache tiny.
        str_table: list[str] = []
        str_to_id: dict[str, int] = {}

        def intern(value: str) -> int:
            sid = str_to_id.get(value)
            if sid is None:
                sid = len(str_table)
                str_table.append(value)
                str_to_id[value] = sid
            return sid

        rows: list[list[Any]] = []
        for o in self.objects:
            rows.append(
                [
                    o.index,
                    o.obj_type,
                    intern(o.class_path),
                    intern(o.root_object),
                    o.instance_name,
                    o.object_flags,
                    list(o.quat) if o.quat is not None else None,
                    list(o.pos) if o.pos is not None else None,
                    list(o.scale) if o.scale is not None else None,
                    o.outer_path,
                    o.need_transform,
                    o.was_placed_in_level,
                    o.object_save_version,
                    o.should_migrate,
                    o.obj_record_start,
                    o.size_offset,
                    o.payload_start,
                    o.payload_end,
                    o.props_start,
                    o.props_end,
                    o.trailing_start,
                    o.trailing_end,
                    o.version_flag_offset,
                    o.version_flag,
                    o.obj_record_end,
                ]
            )

        payload = {
            "v": INDEX_CACHE_VERSION,
            "md5": self.md5_hex,
            "header_end": self.header_end,
            "body_size_offset": self.body_size_offset,
            "body_size": self.body_size,
            "persistent_start": self.persistent_start,
            "persistent_header_len_offset": self.persistent_header_len_offset,
            "persistent_header_len": self.persistent_header_len,
            "persistent_data_len_offset": self.persistent_data_len_offset,
            "persistent_data_len": self.persistent_data_len,
            "persistent_data_end": self.persistent_data_end,
            "persistent_object_count": self.persistent_object_count,
            "eof_offset": self.eof_offset,
            "eof_exact": self.eof_exact,
            "strings": str_table,
            "objects": rows,
        }
        compressed = zlib.compress(
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            level=3,
        )
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_bytes(compressed)
        tmp_path.replace(path)
        return path

    @classmethod
    def load_cache(
        cls, cache_path: str | Path, *, expected_md5: str | None = None
    ) -> ByteSpanIndex | None:
        """Load a cached ByteSpanIndex if present, valid, and matching expected_md5."""
        path = Path(cache_path)
        if not path.is_file():
            return None
        try:
            raw = zlib.decompress(path.read_bytes())
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            return None

        if payload.get("v") != INDEX_CACHE_VERSION:
            return None
        if expected_md5 is not None and payload.get("md5") != expected_md5:
            return None

        strings: list[str] = payload["strings"]
        objects: list[ObjectSpan] = []
        objects_append = objects.append
        for r in payload["objects"]:
            objects_append(
                ObjectSpan(
                    index=r[0],
                    obj_type=r[1],
                    class_path=strings[r[2]],
                    root_object=strings[r[3]],
                    instance_name=r[4],
                    object_flags=r[5],
                    quat=tuple(r[6]) if r[6] is not None else None,
                    pos=tuple(r[7]) if r[7] is not None else None,
                    scale=tuple(r[8]) if r[8] is not None else None,
                    outer_path=r[9],
                    need_transform=r[10],
                    was_placed_in_level=r[11],
                    object_save_version=r[12],
                    should_migrate=r[13],
                    obj_record_start=r[14],
                    size_offset=r[15],
                    payload_start=r[16],
                    payload_end=r[17],
                    props_start=r[18],
                    props_end=r[19],
                    trailing_start=r[20],
                    trailing_end=r[21],
                    version_flag_offset=r[22],
                    version_flag=r[23],
                    obj_record_end=r[24],
                )
            )

        return cls(
            md5_hex=payload["md5"],
            header_end=payload["header_end"],
            body_size_offset=payload["body_size_offset"],
            body_size=payload["body_size"],
            persistent_start=payload["persistent_start"],
            persistent_header_len_offset=payload["persistent_header_len_offset"],
            persistent_header_len=payload["persistent_header_len"],
            persistent_data_len_offset=payload["persistent_data_len_offset"],
            persistent_data_len=payload["persistent_data_len"],
            persistent_data_end=payload["persistent_data_end"],
            persistent_object_count=payload["persistent_object_count"],
            eof_offset=payload["eof_offset"],
            eof_exact=payload["eof_exact"],
            objects=objects,
        )


class SaveWorld:
    """Lazy, memory-efficient view of a decompressed SaveVersion 60 save."""

    def __init__(
        self,
        *,
        path: Path | None,
        decompressed: DecompressedSave,
        walk: BodyWalkResult | None,
        index: ByteSpanIndex,
    ) -> None:
        self.path = path
        self.header: SaveHeader = decompressed.header
        self.body: bytes = decompressed.body
        self._body_mv: memoryview = memoryview(self.body)
        self.chunks: list[ChunkInfo] = decompressed.chunks
        self.eof_aligned: bool = decompressed.eof_aligned
        self.md5_hex: str = decompressed.md5_hex
        self.md5_matches: bool = decompressed.md5_matches
        self.raw_size: int = decompressed.raw_size

        self.version_block: VersionBlock | None = walk.version_block if walk else None
        self.validation_grids: list[ValidationGrid] = walk.validation_grids if walk else []
        self.sublevels: list[SublevelSummary] = walk.sublevels if walk else []
        self.sublevels_v60_count: int = walk.sublevels_v60_count if walk else 0
        self.sublevels_v52_count: int = walk.sublevels_v52_count if walk else 0
        self.sublevel_object_count: int = walk.sublevel_object_count if walk else 0
        self.persistent_collectables_count: int = (
            walk.persistent_collectables_count if walk else 0
        )
        self.persistent_destroyed_count: int = walk.persistent_destroyed_count if walk else 0
        self.unresolved_count: int = walk.unresolved_count if walk else 0

        self.index: ByteSpanIndex = index
        self._decoded_cache: dict[int, DecodedObject] = {}

    @classmethod
    def from_bytes(
        cls,
        raw: bytes,
        *,
        path: Path | None = None,
        cache_dir: str | Path | None = None,
        use_cache: bool = True,
    ) -> SaveWorld:
        decompressed = read_sav_bytes(raw)
        cache_file: Path | None = None
        if cache_dir is not None:
            cache_file = Path(cache_dir) / f"{decompressed.md5_hex}.idx"

        if use_cache and cache_file is not None:
            cached = ByteSpanIndex.load_cache(cache_file, expected_md5=decompressed.md5_hex)
            if cached is not None and cached.body_size == len(decompressed.body) - 8:
                return cls(path=path, decompressed=decompressed, walk=None, index=cached)

        walk = walk_body(decompressed.body)
        index = ByteSpanIndex.from_walk(
            header_end=decompressed.header.header_end,
            md5_hex=decompressed.md5_hex,
            walk=walk,
        )
        if cache_file is not None:
            index.save_cache(cache_file)

        return cls(path=path, decompressed=decompressed, walk=walk, index=index)

    @classmethod
    def from_file(
        cls,
        path: str | Path,
        *,
        cache_dir: str | Path | None = None,
        use_cache: bool = True,
    ) -> SaveWorld:
        file_path = Path(path)
        with open(file_path, "rb") as fh:
            raw = fh.read()
        return cls.from_bytes(raw, path=file_path, cache_dir=cache_dir, use_cache=use_cache)

    def get_span(self, instance_name: str, *, resolve_payload: bool = False) -> ObjectSpan | None:
        span = self.index.get(instance_name)
        if span is not None and resolve_payload and span.props_start is None:
            self.resolve_payload_spans(span.index)
        return span

    def get_span_by_index(self, idx: int, *, resolve_payload: bool = False) -> ObjectSpan:
        span = self.index.objects[idx]
        if resolve_payload and span.props_start is None:
            self.resolve_payload_spans(idx)
        return span

    def indices_for_class(self, class_path_or_short: str) -> list[int]:
        return self.index.indices_for_class(class_path_or_short)

    def indices_matching_class(self, predicate: Callable[[str], bool]) -> list[int]:
        result: list[int] = []
        for cls_path, idxs in self.index.by_class.items():
            if predicate(cls_path):
                result.extend(idxs)
        return result

    def iter_class(self, class_path_or_short: str) -> Iterator[ObjectSpan]:
        objs = self.index.objects
        for idx in self.indices_for_class(class_path_or_short):
            yield objs[idx]

    def resolve_payload_spans(self, idx_or_name: int | str) -> ObjectSpan:
        """Ensure props_start, props_end, trailing_start, trailing_end are populated."""
        decoded = self.decode_object(idx_or_name, allow_skipped=True)
        return decoded.span

    def decode_object(
        self,
        idx_or_name: int | str,
        *,
        allow_skipped: bool = False,
        cache: bool = True,
    ) -> DecodedObject:
        """Lazily decode a single persistent object by index or instance_name."""
        if isinstance(idx_or_name, str):
            idx = self.index.by_instance_name[idx_or_name]
        else:
            idx = idx_or_name

        cached = self._decoded_cache.get(idx)
        if cached is not None:
            return cached

        span = self.index.objects[idx]
        if not allow_skipped and is_skipped_native_blob_class(span.class_path):
            raise ValueError(
                f"Refusing to eagerly decode native-blob class {span.class_path!r} "
                f"(pass allow_skipped=True to override)"
            )

        parent_ref, components, ser_ctrl, prop_list, prop_dict = decode_object_payload(
            self._body_mv, span
        )
        trailing_start = span.trailing_start if span.trailing_start is not None else span.payload_end
        trailing_end = span.trailing_end if span.trailing_end is not None else span.payload_end
        decoded = DecodedObject(
            span=span,
            parent_ref=parent_ref,
            components=components,
            serialization_control=ser_ctrl,
            property_list=prop_list,
            properties=prop_dict,
            trailing_bytes=self._body_mv[trailing_start:trailing_end],
        )
        if cache:
            self._decoded_cache[idx] = decoded
        return decoded

    def decode_class(
        self,
        class_path_or_short: str,
        *,
        allow_skipped: bool = False,
        cache: bool = False,
    ) -> list[DecodedObject]:
        """Lazily decode all objects of a specific class path or short class name."""
        results: list[DecodedObject] = []
        for idx in self.indices_for_class(class_path_or_short):
            span = self.index.objects[idx]
            if not allow_skipped and is_skipped_native_blob_class(span.class_path):
                continue
            results.append(self.decode_object(idx, allow_skipped=allow_skipped, cache=cache))
        return results

    def clear_decoded_cache(self) -> None:
        """Release cached DecodedObject wrappers while keeping the ByteSpanIndex."""
        self._decoded_cache.clear()


# ---------------------------------------------------------------------------
# Subprocess parsing wrapper
# ---------------------------------------------------------------------------


def _parse_worker(
    path_str: str,
    cache_dir_str: str | None,
    extract_domain: bool,
) -> dict[str, Any]:
    """Top-level picklable worker executed in a subprocess."""
    world = SaveWorld.from_file(
        path_str,
        cache_dir=cache_dir_str,
        use_cache=False,
    )
    summary: dict[str, Any] = {
        "path": path_str,
        "header": {
            "save_header_version": world.header.save_header_version,
            "save_version": world.header.save_version,
            "build_version": world.header.build_version,
            "save_name": world.header.save_name,
            "map_name": world.header.map_name,
            "session_name": world.header.session_name,
            "play_duration_seconds": world.header.play_duration_seconds,
            "save_date_time_ticks": world.header.save_date_time_ticks,
            "save_timestamp_iso": world.header.save_timestamp_iso,
            "save_data_hash_hex": world.header.save_data_hash_hex,
            "header_end": world.header.header_end,
        },
        "md5_hex": world.md5_hex,
        "md5_matches": world.md5_matches,
        "chunk_count": len(world.chunks),
        "body_bytes": len(world.body),
        "eof_aligned": world.eof_aligned,
        "eof_exact": world.index.eof_exact,
        "validation_grids_count": len(world.validation_grids),
        "sublevels_count": len(world.sublevels),
        "sublevels_v60_count": world.sublevels_v60_count,
        "sublevels_v52_count": world.sublevels_v52_count,
        "sublevel_object_count": world.sublevel_object_count,
        "persistent_object_count": world.index.persistent_object_count,
        "cache_path": (
            str(Path(cache_dir_str) / f"{world.md5_hex}.idx") if cache_dir_str else None
        ),
    }
    if extract_domain:
        from .domain_extract import extract_world_summary_counts

        summary["counts"] = extract_world_summary_counts(world)
    return summary


def parse_save_in_subprocess(
    path: str | Path,
    *,
    cache_dir: str | Path | None = None,
    extract_domain: bool = True,
    timeout_sec: float | None = 120.0,
) -> dict[str, Any]:
    """Parse a `.sav` file inside an isolated worker subprocess.

    Populates the compact ByteSpanIndex cache under `cache_dir` (if provided)
    and returns a picklable summary dictionary so FastAPI's event loop is never
    blocked by CPU-heavy decompression or body walking.
    """
    ctx = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=ctx) as pool:
        future = pool.submit(
            _parse_worker,
            str(Path(path)),
            str(Path(cache_dir)) if cache_dir is not None else None,
            extract_domain,
        )
        return future.result(timeout=timeout_sec)


__all__ = [
    "ByteSpanIndex",
    "DecodedObject",
    "INDEX_CACHE_VERSION",
    "SKIP_EAGER_SHORT_CLASSES",
    "SaveWorld",
    "is_skipped_native_blob_class",
    "parse_save_in_subprocess",
]
