"""Telemetry provider abstraction, SMB-safe .sav polling watcher, and FRM stub.

Design invariants:
- Zero circular dependency on app.parser: embeds a lightweight standalone
  SaveHeader v14 reader and 49-byte v2 chunk validator.
- Strictly read-only on save_dir: only open(path, "rb") and copies to local
  staging under DATA_DIR before validation.
- SMB-safe polling (no inotify assumption), EIO retry with backoff, newest save
  selection strictly by SaveHeader.SaveDateTime across rotating _0/_1/_2/_continue
  files, MD5(compressed) == SaveDataHash check on untouched saves, chunk + EOF
  alignment check on locally edited saves, save_hash deduplication, and async
  SSE subscriber fan-out.
"""

from __future__ import annotations

import abc
import asyncio
import errno
import hashlib
import logging
import shutil
import struct
import tempfile
import time
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

# Unreal FDateTime ticks: 100-nanosecond intervals since 0001-01-01T00:00:00Z
DOTNET_EPOCH_TICKS = 621_355_968_000_000_000
TICKS_PER_SECOND = 10_000_000

CHUNK_MAGIC = 0x9E2A83C1
CHUNK_V2_TAG = 0x22222222
CHUNK_COMPRESSOR_ZLIB = 3
CHUNK_HEADER_STRUCT = struct.Struct("<IIqBqqqq")
CHUNK_HEADER_SIZE = CHUNK_HEADER_STRUCT.size  # 49 bytes

RETRYABLE_ERRNOS: frozenset[int] = frozenset(
    {
        errno.EIO,
        errno.ESTALE,
        errno.ETIMEDOUT,
        errno.EAGAIN,
        errno.EBUSY,
    }
)


def ticks_to_iso_utc(ticks: int) -> str:
    """Convert Unreal/CLR 100-ns ticks since 0001-01-01 UTC to ISO-8601 string."""
    if ticks <= 0:
        return datetime(1970, 1, 1, tzinfo=timezone.utc).isoformat()
    delta_us = (ticks - DOTNET_EPOCH_TICKS) / 10.0
    dt = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=delta_us)
    return dt.isoformat()


def _read_fstring(buf: bytes | memoryview, offset: int) -> tuple[str, int]:
    if offset + 4 > len(buf):
        raise ValueError("Truncated FString length in SaveHeader.")
    (length,) = struct.unpack_from("<i", buf, offset)
    offset += 4
    if length == 0:
        return "", offset
    if length > 0:
        end = offset + length
        if end > len(buf):
            raise ValueError("Truncated UTF-8/ANSI FString in SaveHeader.")
        raw = bytes(buf[offset : end - 1]) if bytes(buf[end - 1 : end]) == b"\x00" else bytes(buf[offset:end])
        return raw.decode("utf-8", errors="replace"), end
    nbytes = (-length) * 2
    end = offset + nbytes
    if end > len(buf):
        raise ValueError("Truncated UTF-16LE FString in SaveHeader.")
    raw = bytes(buf[offset : end - 2]) if bytes(buf[end - 2 : end]) == b"\x00\x00" else bytes(buf[offset:end])
    return raw.decode("utf-16-le", errors="replace"), end


@dataclass(frozen=True)
class SaveHeaderInfo:
    """Parsed Satisfactory SaveHeader (v14)."""

    save_header_version: int
    save_version: int
    build_version: int
    save_name: str
    map_name: str
    map_options: str
    session_name: str
    play_duration_sec: int
    save_date_time_ticks: int
    save_timestamp_iso: str
    session_visibility: int
    editor_object_version: int
    mod_metadata: str
    is_modded_save: bool
    save_identifier: str
    is_partitioned_world: bool
    hash_is_valid: bool
    save_data_hash: str
    is_creative_mode_enabled: bool
    header_end_offset: int


@dataclass(frozen=True)
class SaveValidationResult:
    """Integrity verification result for a local .sav copy."""

    valid: bool
    header: SaveHeaderInfo | None
    actual_md5: str
    md5_matches_header: bool
    is_edited_save: bool
    chunk_count: int
    decompressed_size: int
    error: str | None = None


@dataclass(frozen=True)
class TelemetryEvent:
    """Event pushed to async SSE subscribers."""

    event_type: Literal[
        "snapshot_ingested",
        "alert_updated",
        "export_verified",
        "watcher_error",
        "heartbeat",
    ]
    timestamp: str
    snapshot_id: int | None = None
    save_hash: str | None = None
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "snapshot_id": self.snapshot_id,
            "save_hash": self.save_hash,
            "message": self.message,
            "data": self.data,
        }


@dataclass(frozen=True)
class SaveCandidate:
    """Validated save discovered by SavWatcherProvider."""

    source_path: Path
    staged_path: Path
    filename: str
    save_hash: str
    header: SaveHeaderInfo
    is_edited_save: bool
    md5_matches_header: bool
    chunk_count: int
    decompressed_size: int


def read_save_header_bytes(data: bytes | memoryview) -> SaveHeaderInfo:
    """Parse a Satisfactory SaveHeader (v13/v14) from raw leading bytes."""
    mv = memoryview(data)
    if len(mv) < 32:
        raise ValueError("Data too short to contain a Satisfactory SaveHeader.")
    off = 0
    hdr_ver, save_ver, build_ver = struct.unpack_from("<iii", mv, off)
    off += 12
    if hdr_ver < 13:
        raise ValueError(f"Unsupported SaveHeaderVersion: {hdr_ver} (expected >= 13).")

    save_name, off = _read_fstring(mv, off)
    map_name, off = _read_fstring(mv, off)
    map_options, off = _read_fstring(mv, off)
    session_name, off = _read_fstring(mv, off)

    if off + 17 > len(mv):
        raise ValueError("Truncated SaveHeader metadata block.")
    play_dur, save_dt_ticks, sess_vis, editor_obj_ver = struct.unpack_from("<iqBi", mv, off)
    off += 17

    mod_meta, off = _read_fstring(mv, off)
    if off + 4 > len(mv):
        raise ValueError("Truncated SaveHeader IsModdedSave.")
    (is_modded,) = struct.unpack_from("<i", mv, off)
    off += 4

    save_identifier, off = _read_fstring(mv, off)
    if off + 4 > len(mv):
        raise ValueError("Truncated SaveHeader IsPartitionedWorld.")
    (is_partitioned,) = struct.unpack_from("<i", mv, off)
    off += 4

    if off + 20 > len(mv):
        raise ValueError("Truncated SaveHeader SaveDataHash.")
    (hash_valid,) = struct.unpack_from("<i", mv, off)
    off += 4
    hash_hex = bytes(mv[off : off + 16]).hex()
    off += 16

    if off + 4 > len(mv):
        raise ValueError("Truncated SaveHeader IsCreativeModeEnabled.")
    (is_creative,) = struct.unpack_from("<i", mv, off)
    off += 4

    return SaveHeaderInfo(
        save_header_version=hdr_ver,
        save_version=save_ver,
        build_version=build_ver,
        save_name=save_name,
        map_name=map_name,
        map_options=map_options,
        session_name=session_name,
        play_duration_sec=play_dur,
        save_date_time_ticks=save_dt_ticks,
        save_timestamp_iso=ticks_to_iso_utc(save_dt_ticks),
        session_visibility=sess_vis,
        editor_object_version=editor_obj_ver,
        mod_metadata=mod_meta,
        is_modded_save=bool(is_modded),
        save_identifier=save_identifier,
        is_partitioned_world=bool(is_partitioned),
        hash_is_valid=bool(hash_valid),
        save_data_hash=hash_hex,
        is_creative_mode_enabled=bool(is_creative),
        header_end_offset=off,
    )


def read_save_header(path: Path) -> SaveHeaderInfo:
    """Read only the SaveHeader from disk using open(path, 'rb')."""
    # Most headers are ~160-512 bytes; grow window if mod metadata is large.
    for read_size in (8192, 65536, 524288):
        with open(path, "rb") as fh:
            prefix = fh.read(read_size)
        try:
            return read_save_header_bytes(prefix)
        except ValueError:
            if len(prefix) < read_size:
                raise
    with open(path, "rb") as fh:
        return read_save_header_bytes(fh.read())


def validate_save_bytes(
    raw: bytes,
    *,
    require_untouched_md5: bool = False,
) -> SaveValidationResult:
    """Validate a Satisfactory 1.2.6 .sav payload.

    Always verifies:
    - SaveHeader v14 parsing
    - Every 49-byte v2 chunk header, zlib decompression, and exact EOF alignment
    - Decompressed i64 bodySize prefix == total_decompressed - 8

    Untouched server saves additionally match MD5(compressed) == SaveDataHash.
    Locally edited saves (where SaveDataHash is intentionally left unmodified)
    pass when require_untouched_md5 is False and are flagged is_edited_save=True.
    """
    try:
        header = read_save_header_bytes(raw)
    except Exception as exc:
        return SaveValidationResult(
            valid=False,
            header=None,
            actual_md5="",
            md5_matches_header=False,
            is_edited_save=False,
            chunk_count=0,
            decompressed_size=0,
            error=f"Invalid SaveHeader: {exc}",
        )

    compressed_payload = memoryview(raw)[header.header_end_offset :]
    if len(compressed_payload) < CHUNK_HEADER_SIZE:
        return SaveValidationResult(
            valid=False,
            header=header,
            actual_md5="",
            md5_matches_header=False,
            is_edited_save=False,
            chunk_count=0,
            decompressed_size=0,
            error="Compressed payload is shorter than a single chunk header.",
        )

    actual_md5 = hashlib.md5(compressed_payload).hexdigest()
    md5_matches = header.hash_is_valid and (actual_md5 == header.save_data_hash)

    if require_untouched_md5 and not md5_matches:
        return SaveValidationResult(
            valid=False,
            header=header,
            actual_md5=actual_md5,
            md5_matches_header=False,
            is_edited_save=True,
            chunk_count=0,
            decompressed_size=0,
            error=(
                f"MD5 mismatch: header SaveDataHash={header.save_data_hash} "
                f"!= actual {actual_md5}"
            ),
        )

    offset = 0
    total_len = len(compressed_payload)
    chunk_count = 0
    decompressed_total = 0
    body_size_prefix: int | None = None

    while offset < total_len:
        if offset + CHUNK_HEADER_SIZE > total_len:
            return SaveValidationResult(
                valid=False,
                header=header,
                actual_md5=actual_md5,
                md5_matches_header=md5_matches,
                is_edited_save=not md5_matches,
                chunk_count=chunk_count,
                decompressed_size=decompressed_total,
                error=f"Truncated chunk header at compressed offset {offset}.",
            )
        (
            magic,
            v2_tag,
            _max_chunk,
            compressor,
            csize,
            usize,
            csize2,
            usize2,
        ) = CHUNK_HEADER_STRUCT.unpack_from(compressed_payload, offset)
        offset += CHUNK_HEADER_SIZE

        if magic != CHUNK_MAGIC or v2_tag != CHUNK_V2_TAG:
            return SaveValidationResult(
                valid=False,
                header=header,
                actual_md5=actual_md5,
                md5_matches_header=md5_matches,
                is_edited_save=not md5_matches,
                chunk_count=chunk_count,
                decompressed_size=decompressed_total,
                error=f"Invalid chunk magic/tag at chunk {chunk_count}: {magic:#x}/{v2_tag:#x}.",
            )
        if compressor != CHUNK_COMPRESSOR_ZLIB:
            return SaveValidationResult(
                valid=False,
                header=header,
                actual_md5=actual_md5,
                md5_matches_header=md5_matches,
                is_edited_save=not md5_matches,
                chunk_count=chunk_count,
                decompressed_size=decompressed_total,
                error=f"Unsupported compressor {compressor} at chunk {chunk_count}.",
            )
        if csize <= 0 or usize <= 0 or csize != csize2 or usize != usize2:
            return SaveValidationResult(
                valid=False,
                header=header,
                actual_md5=actual_md5,
                md5_matches_header=md5_matches,
                is_edited_save=not md5_matches,
                chunk_count=chunk_count,
                decompressed_size=decompressed_total,
                error=f"Corrupt chunk sizes at chunk {chunk_count}.",
            )
        if offset + csize > total_len:
            return SaveValidationResult(
                valid=False,
                header=header,
                actual_md5=actual_md5,
                md5_matches_header=md5_matches,
                is_edited_save=not md5_matches,
                chunk_count=chunk_count,
                decompressed_size=decompressed_total,
                error=f"Truncated zlib stream at chunk {chunk_count}.",
            )
        try:
            uncompressed = zlib.decompress(compressed_payload[offset : offset + csize])
        except zlib.error as exc:
            return SaveValidationResult(
                valid=False,
                header=header,
                actual_md5=actual_md5,
                md5_matches_header=md5_matches,
                is_edited_save=not md5_matches,
                chunk_count=chunk_count,
                decompressed_size=decompressed_total,
                error=f"zlib decompression failed at chunk {chunk_count}: {exc}",
            )
        if len(uncompressed) != usize:
            return SaveValidationResult(
                valid=False,
                header=header,
                actual_md5=actual_md5,
                md5_matches_header=md5_matches,
                is_edited_save=not md5_matches,
                chunk_count=chunk_count,
                decompressed_size=decompressed_total,
                error=(
                    f"Decompressed chunk {chunk_count} size mismatch: "
                    f"got {len(uncompressed)}, expected {usize}."
                ),
            )
        if chunk_count == 0 and len(uncompressed) >= 8:
            (body_size_prefix,) = struct.unpack_from("<q", uncompressed, 0)
        offset += csize
        decompressed_total += usize
        chunk_count += 1

    if offset != total_len or chunk_count == 0:
        return SaveValidationResult(
            valid=False,
            header=header,
            actual_md5=actual_md5,
            md5_matches_header=md5_matches,
            is_edited_save=not md5_matches,
            chunk_count=chunk_count,
            decompressed_size=decompressed_total,
            error="Compressed stream did not terminate cleanly at EOF.",
        )

    if body_size_prefix is not None and body_size_prefix != decompressed_total - 8:
        return SaveValidationResult(
            valid=False,
            header=header,
            actual_md5=actual_md5,
            md5_matches_header=md5_matches,
            is_edited_save=not md5_matches,
            chunk_count=chunk_count,
            decompressed_size=decompressed_total,
            error=(
                f"Decompressed bodySize prefix ({body_size_prefix}) does not match "
                f"total decompressed bytes - 8 ({decompressed_total - 8})."
            ),
        )

    return SaveValidationResult(
        valid=True,
        header=header,
        actual_md5=actual_md5,
        md5_matches_header=md5_matches,
        is_edited_save=not md5_matches,
        chunk_count=chunk_count,
        decompressed_size=decompressed_total,
        error=None,
    )


def validate_save_file(
    path: Path, *, require_untouched_md5: bool = False
) -> SaveValidationResult:
    """Validate a local .sav file via read-only open(path, 'rb')."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return validate_save_bytes(raw, require_untouched_md5=require_untouched_md5)


class TelemetryProvider(abc.ABC):
    """Abstract telemetry ingestion provider (polling .sav watcher or future FRM)."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[TelemetryEvent]] = set()
        self._running = False

    @property
    @abc.abstractmethod
    def provider_name(self) -> str:
        """Short identifier for the provider implementation."""

    @property
    def is_running(self) -> bool:
        return self._running

    def subscribe(self, maxsize: int = 64) -> asyncio.Queue[TelemetryEvent]:
        """Register an async SSE subscriber queue."""
        q: asyncio.Queue[TelemetryEvent] = asyncio.Queue(maxsize=maxsize)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, queue: asyncio.Queue[TelemetryEvent]) -> None:
        """Unregister an async SSE subscriber queue."""
        self._subscribers.discard(queue)

    async def notify(self, event: TelemetryEvent) -> None:
        """Broadcast an event to all active async subscribers without blocking."""
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    @abc.abstractmethod
    async def start(self) -> None:
        """Start background telemetry polling/streaming."""

    @abc.abstractmethod
    async def stop(self) -> None:
        """Stop background telemetry cleanly."""

    @abc.abstractmethod
    async def poll_once(self) -> Any:
        """Execute a single telemetry poll cycle."""


class FrmTelemetryProvider(TelemetryProvider):
    """Stub adapter for future Ficsit Remote Monitoring (1 to 5 s live telemetry)."""

    def __init__(self, endpoint_url: str | None = None, poll_interval_sec: float = 2.0) -> None:
        super().__init__()
        self.endpoint_url = endpoint_url
        self.poll_interval_sec = poll_interval_sec
        self.available = False

    @property
    def provider_name(self) -> str:
        return "frm_stub"

    async def start(self) -> None:
        self._running = False
        raise NotImplementedError(
            "FrmTelemetryProvider is a v1 stub; use SavWatcherProvider for zero-mod saves."
        )

    async def stop(self) -> None:
        self._running = False

    async def poll_once(self) -> None:
        raise NotImplementedError(
            "FrmTelemetryProvider is a v1 stub; live FRM polling is not enabled yet."
        )


def _retry_smb_io(
    fn: Callable[[], Any],
    *,
    max_retries: int = 3,
    retry_delay_sec: float = 0.25,
) -> Any:
    """Retry transient SMB/CIFS I/O errors (EIO, ESTALE, ETIMEDOUT)."""
    attempt = 0
    while True:
        try:
            return fn()
        except OSError as exc:
            attempt += 1
            if exc.errno not in RETRYABLE_ERRNOS or attempt > max_retries:
                raise
            time.sleep(retry_delay_sec * attempt)


class SavWatcherProvider(TelemetryProvider):
    """SMB-safe polling watcher for Satisfactory .sav directories.

    Never writes to save_dir. Selects the newest save strictly by SaveHeader
    SaveDateTime across rotating autosave slots (_0/_1/_2/_continue), copies
    to local staging with EIO retry, validates MD5/chunks/EOF, deduplicates by
    save_hash, and notifies async SSE subscribers.
    """

    def __init__(
        self,
        save_dir: Path | str,
        staging_dir: Path | str,
        *,
        poll_interval_sec: float = 15.0,
        require_untouched_md5: bool = False,
        max_io_retries: int = 3,
        retry_delay_sec: float = 0.25,
        known_hashes: set[str] | None = None,
        on_new_save: Callable[[SaveCandidate], Awaitable[int | None] | int | None] | None = None,
    ) -> None:
        super().__init__()
        self.save_dir = Path(save_dir)
        self.staging_dir = Path(staging_dir)
        self.poll_interval_sec = max(0.1, float(poll_interval_sec))
        self.require_untouched_md5 = require_untouched_md5
        self.max_io_retries = max_io_retries
        self.retry_delay_sec = retry_delay_sec
        self._known_hashes: set[str] = set(known_hashes or set())
        self._last_save_hash: str | None = None
        self._on_new_save = on_new_save
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    @property
    def provider_name(self) -> str:
        return "sav_watcher"

    @property
    def last_save_hash(self) -> str | None:
        return self._last_save_hash

    @property
    def known_hashes(self) -> frozenset[str]:
        return frozenset(self._known_hashes)

    def mark_hash_seen(self, save_hash: str) -> None:
        self._known_hashes.add(save_hash)
        self._last_save_hash = save_hash

    def _discover_newest_save_sync(self) -> tuple[Path, SaveHeaderInfo] | None:
        """Scan save_dir read-only and pick the .sav with highest SaveDateTime."""
        if not self.save_dir.is_dir():
            return None

        def _list_sav_files() -> list[Path]:
            return sorted(
                p for p in self.save_dir.iterdir() if p.is_file() and p.suffix.lower() == ".sav"
            )

        candidates = _retry_smb_io(
            _list_sav_files,
            max_retries=self.max_io_retries,
            retry_delay_sec=self.retry_delay_sec,
        )
        if not candidates:
            return None

        best: tuple[Path, SaveHeaderInfo] | None = None
        for sav_path in candidates:
            try:
                header = _retry_smb_io(
                    lambda p=sav_path: read_save_header(p),
                    max_retries=self.max_io_retries,
                    retry_delay_sec=self.retry_delay_sec,
                )
            except Exception as exc:
                logger.warning("Skipping unreadable save candidate %s: %s", sav_path.name, exc)
                continue

            if best is None:
                best = (sav_path, header)
            else:
                best_key = (
                    best[1].save_date_time_ticks,
                    best[1].play_duration_sec,
                    best[0].name,
                )
                cur_key = (
                    header.save_date_time_ticks,
                    header.play_duration_sec,
                    sav_path.name,
                )
                if cur_key > best_key:
                    best = (sav_path, header)
        return best

    def _copy_and_validate_sync(self, src_path: Path) -> SaveCandidate | None:
        """Copy src_path read-only to local staging_dir and validate integrity."""
        self.staging_dir.mkdir(parents=True, exist_ok=True)

        def _copy_to_temp() -> Path:
            fd, tmp_name = tempfile.mkstemp(
                prefix="stage_", suffix=".sav", dir=str(self.staging_dir)
            )
            tmp_path = Path(tmp_name)
            try:
                with open(src_path, "rb") as src_fh, open(fd, "wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=1024 * 1024)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            return tmp_path

        staged_tmp = _retry_smb_io(
            _copy_to_temp,
            max_retries=self.max_io_retries,
            retry_delay_sec=self.retry_delay_sec,
        )

        validation = validate_save_file(
            staged_tmp,
            require_untouched_md5=self.require_untouched_md5,
        )
        if not validation.valid or validation.header is None:
            staged_tmp.unlink(missing_ok=True)
            raise ValueError(
                f"Save validation failed for {src_path.name}: {validation.error}"
            )

        save_hash = validation.actual_md5
        final_path = self.staging_dir / f"{save_hash}.sav"
        if final_path.exists():
            staged_tmp.unlink(missing_ok=True)
        else:
            staged_tmp.replace(final_path)

        return SaveCandidate(
            source_path=src_path,
            staged_path=final_path,
            filename=src_path.name,
            save_hash=save_hash,
            header=validation.header,
            is_edited_save=validation.is_edited_save,
            md5_matches_header=validation.md5_matches_header,
            chunk_count=validation.chunk_count,
            decompressed_size=validation.decompressed_size,
        )

    async def poll_once(self) -> SaveCandidate | None:
        """Poll save_dir once, returning SaveCandidate only when a new valid save appears."""
        try:
            newest = await asyncio.to_thread(self._discover_newest_save_sync)
            if newest is None:
                return None

            src_path, header = newest
            # Fast-path dedup for untouched server saves whose SaveDataHash is already known
            if header.hash_is_valid and header.save_data_hash in self._known_hashes:
                return None

            candidate = await asyncio.to_thread(self._copy_and_validate_sync, src_path)
            if candidate is None:
                return None

            if candidate.save_hash in self._known_hashes:
                return None

            self._known_hashes.add(candidate.save_hash)
            self._last_save_hash = candidate.save_hash

            snapshot_id: int | None = None
            if self._on_new_save is not None:
                maybe_res = self._on_new_save(candidate)
                if asyncio.iscoroutine(maybe_res) or isinstance(maybe_res, Awaitable):
                    snapshot_id = await maybe_res
                else:
                    snapshot_id = maybe_res

            await self.notify(
                TelemetryEvent(
                    event_type="snapshot_ingested",
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    snapshot_id=snapshot_id,
                    save_hash=candidate.save_hash,
                    message=f"Ingested {candidate.filename}",
                    data={
                        "filename": candidate.filename,
                        "save_name": candidate.header.save_name,
                        "save_timestamp": candidate.header.save_timestamp_iso,
                        "is_edited_save": candidate.is_edited_save,
                        "staged_path": str(candidate.staged_path),
                    },
                )
            )
            return candidate
        except Exception as exc:
            logger.warning("SavWatcherProvider poll failed: %s", exc)
            await self.notify(
                TelemetryEvent(
                    event_type="watcher_error",
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    message=str(exc),
                )
            )
            return None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.poll_interval_sec
                )
            except asyncio.TimeoutError:
                continue

    async def start(self) -> None:
        if self._running:
            return
        self._stop_event.clear()
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="sav-watcher-poll")

    async def stop(self) -> None:
        if not self._running:
            return
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._running = False
