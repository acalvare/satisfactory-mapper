"""Dedicated Server HTTPS API client (pinned TLS + app token) and UDP Lightweight Query.

Follows CommunityResources/DedicatedServerAPIDocs.md:
- HTTPS POST /api/v1 with {"function", "data"} envelope and Authorization: Bearer <app_token>
  generated via server.GenerateAPIToken (never PasswordLogin or PasswordlessLogin).
- SHA-256 TLS certificate fingerprint pinning on first use (TOFU); never global verify=False.
- QueryServerState, EnumerateSessions (used for save-name collision checks before upload),
  DownloadSaveGame, SaveGame, and multipart UploadSaveGame (parts 'data' + 'saveGameFile',
  explicitly hardcoding LoadSaveGame=false).
- UDP Lightweight Query helper (magic 0xF6D5, protocol version 1, default port 7777,
  SaveCollection sub-state id 3).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import ssl
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx

from app.config import REDACTED, Settings

logger = logging.getLogger(__name__)

# UDP Lightweight Query constants (DedicatedServerAPIDocs.md lines 12-105)
UDP_MAGIC = 0xF6D5
UDP_PROTOCOL_VERSION = 1
UDP_MSG_POLL_SERVER_STATE = 0
UDP_MSG_SERVER_STATE_RESPONSE = 1
UDP_PACKET_TERMINATOR = 0x01
UDP_SUBSTATE_SAVE_COLLECTION = 3

SERVER_STATE_NAMES: dict[int, str] = {
    0: "offline",
    1: "idle",
    2: "loading",
    3: "playing",
}


class DedicatedServerAPIError(RuntimeError):
    """Error returned by the Satisfactory Dedicated Server HTTPS API."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        status_code: int | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.status_code = status_code
        self.details = details


class TLSPinningError(DedicatedServerAPIError):
    """Raised when the server's TLS certificate SHA-256 fingerprint does not match the pin."""


class SaveNameCollisionError(DedicatedServerAPIError):
    """Raised when UploadSaveGame target name collides with an existing server save."""


def normalize_fingerprint(fingerprint: str) -> str:
    """Normalize a hex SHA-256 fingerprint to 64 lowercase hex characters."""
    cleaned = fingerprint.strip().replace(":", "").replace(" ", "").lower()
    if len(cleaned) != 64 or not all(c in "0123456789abcdef" for c in cleaned):
        raise ValueError(f"Invalid SHA-256 TLS fingerprint: {fingerprint!r}")
    return cleaned


def compute_cert_sha256(der_bytes: bytes) -> str:
    """Compute lowercase hex SHA-256 fingerprint from a DER-encoded X.509 certificate."""
    if not der_bytes:
        raise TLSPinningError("Peer presented an empty TLS certificate.")
    return hashlib.sha256(der_bytes).hexdigest().lower()


def verify_or_pin_fingerprint(
    der_bytes: bytes,
    pinned_fingerprint: str | None,
    *,
    pin_on_first_use: bool = True,
    on_pin: Callable[[str], None] | None = None,
) -> str:
    """Verify a peer certificate DER payload against a pinned SHA-256 fingerprint.

    On first use (pinned_fingerprint is None and pin_on_first_use is True),
    records and returns the computed SHA-256 fingerprint instead of disabling
    TLS verification. Raises TLSPinningError on mismatch or when unpinned with
    pin_on_first_use=False.
    """
    actual_fp = compute_cert_sha256(der_bytes)
    if pinned_fingerprint is None:
        if not pin_on_first_use:
            raise TLSPinningError(
                f"No pinned TLS fingerprint configured (server presented {actual_fp})."
            )
        if on_pin is not None:
            on_pin(actual_fp)
        return actual_fp

    expected_fp = normalize_fingerprint(pinned_fingerprint)
    if not hmac.compare_digest(actual_fp, expected_fp):
        raise TLSPinningError(
            f"TLS certificate fingerprint mismatch: expected {expected_fp}, got {actual_fp}."
        )
    return actual_fp


def _sanitize_save_name_for_compare(name: str) -> str:
    cleaned = name.strip()
    if cleaned.lower().endswith(".sav"):
        cleaned = cleaned[:-4]
    return re.sub(r"\s+", " ", cleaned).lower()


class _PinnedTLSStream(httpcore.AsyncNetworkStream):
    """Stream wrapper that enforces SHA-256 certificate pinning on TLS handshake."""

    def __init__(
        self,
        inner: httpcore.AsyncNetworkStream,
        get_pin: Callable[[], str | None],
        set_pin: Callable[[str], None],
        pin_on_first_use: bool = True,
    ) -> None:
        self._inner = inner
        self._get_pin = get_pin
        self._set_pin = set_pin
        self._pin_on_first_use = pin_on_first_use

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._inner.read(max_bytes, timeout=timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._inner.write(buffer, timeout=timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        tls_stream = await self._inner.start_tls(
            ssl_context,
            server_hostname=server_hostname,
            timeout=timeout,
        )
        ssl_obj = tls_stream.get_extra_info("ssl_object")
        der_bytes = ssl_obj.getpeercert(binary_form=True) if ssl_obj is not None else None
        try:
            if not der_bytes:
                raise TLSPinningError("Unable to retrieve peer TLS certificate for pinning.")
            verify_or_pin_fingerprint(
                der_bytes,
                self._get_pin(),
                pin_on_first_use=self._pin_on_first_use,
                on_pin=self._set_pin,
            )
        except Exception:
            await tls_stream.aclose()
            raise
        return tls_stream

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _PinnedTLSNetworkBackend(httpcore.AnyIOBackend):
    """AnyIO network backend enforcing SHA-256 fingerprint pinning on TCP+TLS streams."""

    def __init__(
        self,
        get_pin: Callable[[], str | None],
        set_pin: Callable[[str], None],
        pin_on_first_use: bool = True,
    ) -> None:
        super().__init__()
        self._get_pin = get_pin
        self._set_pin = set_pin
        self._pin_on_first_use = pin_on_first_use

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await super().connect_tcp(
            host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        return _PinnedTLSStream(
            stream,
            get_pin=self._get_pin,
            set_pin=self._set_pin,
            pin_on_first_use=self._pin_on_first_use,
        )


def _create_pinned_tls_context() -> ssl.SSLContext:
    """Create a TLS 1.2+ context whose leaf certificate is verified by SHA-256 pin."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # Self-signed server certificates are authenticated strictly via SHA-256
    # fingerprint pinning inside _PinnedTLSStream.start_tls.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class PinnedHTTPSAsyncTransport(httpx.AsyncBaseTransport):
    """httpx AsyncBaseTransport enforcing SHA-256 TLS certificate fingerprint pinning."""

    def __init__(
        self,
        get_pin: Callable[[], str | None],
        set_pin: Callable[[str], None],
        pin_on_first_use: bool = True,
    ) -> None:
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=_create_pinned_tls_context(),
            network_backend=_PinnedTLSNetworkBackend(
                get_pin=get_pin,
                set_pin=set_pin,
                pin_on_first_use=pin_on_first_use,
            ),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        resp = await self._pool.handle_async_request(req)
        return httpx.Response(
            status_code=resp.status,
            headers=resp.headers,
            stream=_CoreAsyncResponseStream(resp.stream),
            extensions=resp.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


class _CoreAsyncResponseStream(httpx.AsyncByteStream):
    def __init__(self, core_stream: Any) -> None:
        self._core_stream = core_stream

    async def __aiter__(self) -> Any:
        async for chunk in self._core_stream:
            yield chunk

    async def aclose(self) -> None:
        await self._core_stream.aclose()


class DedicatedServerClient:
    """Async HTTPS API client for Satisfactory 1.2.6 Dedicated Servers."""

    def __init__(
        self,
        base_url: str,
        api_token: str | None = None,
        *,
        tls_fingerprint: str | None = None,
        pin_on_first_use: bool = True,
        on_pin_fingerprint: Callable[[str], None] | None = None,
        timeout_sec: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parsed = urlparse(base_url.strip())
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            raise ValueError(
                f"Dedicated Server API URL must use https:// (got {base_url!r})."
            )
        self.base_url = base_url.rstrip("/")
        self._api_token = api_token.strip() if api_token else None
        self._pinned_fingerprint = (
            normalize_fingerprint(tls_fingerprint) if tls_fingerprint else None
        )
        self._pin_on_first_use = pin_on_first_use
        self._on_pin_fingerprint = on_pin_fingerprint
        self._timeout_sec = timeout_sec
        self._custom_transport = transport

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        on_pin_fingerprint: Callable[[str], None] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> DedicatedServerClient:
        if not settings.server_api_url:
            raise ValueError("SERVER_API_URL is not configured.")
        return cls(
            base_url=settings.server_api_url,
            api_token=settings.resolve_server_api_token(),
            tls_fingerprint=settings.server_tls_fingerprint,
            on_pin_fingerprint=on_pin_fingerprint,
            transport=transport,
        )

    @property
    def pinned_fingerprint(self) -> str | None:
        return self._pinned_fingerprint

    @property
    def has_token(self) -> bool:
        return bool(self._api_token)

    def _set_pinned_fingerprint(self, fp: str) -> None:
        norm = normalize_fingerprint(fp)
        self._pinned_fingerprint = norm
        if self._on_pin_fingerprint is not None:
            self._on_pin_fingerprint(norm)

    def verify_peer_certificate(self, der_bytes: bytes) -> str:
        """Verify or TOFU-pin a DER-encoded TLS certificate."""
        return verify_or_pin_fingerprint(
            der_bytes,
            self._pinned_fingerprint,
            pin_on_first_use=self._pin_on_first_use,
            on_pin=self._set_pinned_fingerprint,
        )

    def __repr__(self) -> str:
        token_state = REDACTED if self._api_token else None
        return (
            f"DedicatedServerClient(base_url={self.base_url!r}, "
            f"api_token={token_state!r}, "
            f"pinned_fingerprint={self._pinned_fingerprint!r})"
        )

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json, application/octet-stream"}
        if self._api_token:
            headers["Authorization"] = f"Bearer {self._api_token}"
        return headers

    def _build_transport(self) -> httpx.AsyncBaseTransport:
        if self._custom_transport is not None:
            return self._custom_transport
        return PinnedHTTPSAsyncTransport(
            get_pin=lambda: self._pinned_fingerprint,
            set_pin=self._set_pinned_fingerprint,
            pin_on_first_use=self._pin_on_first_use,
        )

    @staticmethod
    def _raise_for_api_error(response: httpx.Response) -> None:
        if 200 <= response.status_code < 300:
            # Some API errors return JSON with errorCode even on 4xx/5xx or 200
            content_type = response.headers.get("content-type", "")
            if "application/json" in content_type and response.content:
                try:
                    payload = response.json()
                except ValueError:
                    return
                if isinstance(payload, dict) and payload.get("errorCode"):
                    raise DedicatedServerAPIError(
                        payload.get("errorMessage") or str(payload["errorCode"]),
                        error_code=str(payload["errorCode"]),
                        status_code=response.status_code,
                        details=payload.get("errorData"),
                    )
            return

        error_code: str | None = None
        error_msg = f"HTTP {response.status_code}"
        details: Any = None
        try:
            payload = response.json()
            if isinstance(payload, dict):
                error_code = payload.get("errorCode")
                error_msg = payload.get("errorMessage") or error_code or error_msg
                details = payload.get("errorData")
        except ValueError:
            if response.text:
                error_msg = f"HTTP {response.status_code}: {response.text[:200]}"
        raise DedicatedServerAPIError(
            error_msg,
            error_code=error_code,
            status_code=response.status_code,
            details=details,
        )

    async def _post_json(
        self,
        function_name: str,
        data: dict[str, Any] | None = None,
    ) -> httpx.Response:
        envelope: dict[str, Any] = {"function": function_name}
        if data is not None:
            envelope["data"] = data

        transport = self._build_transport()
        owns_transport = self._custom_transport is None
        async with httpx.AsyncClient(
            transport=transport,
            timeout=self._timeout_sec,
        ) as client:
            response = await client.post(
                f"{self.base_url}/api/v1",
                headers=self._headers(),
                json=envelope,
            )
        if not owns_transport:
            pass
        self._raise_for_api_error(response)
        return response

    async def query_server_state(self) -> dict[str, Any]:
        """POST /api/v1 QueryServerState."""
        resp = await self._post_json("QueryServerState")
        payload = resp.json()
        if isinstance(payload, dict) and "data" in payload:
            return dict(payload["data"])
        return dict(payload)

    async def enumerate_sessions(self) -> list[dict[str, Any]]:
        """POST /api/v1 EnumerateSessions returning list of session dicts."""
        resp = await self._post_json("EnumerateSessions")
        payload = resp.json()
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        sessions = data.get("sessions", []) if isinstance(data, dict) else []
        return list(sessions)

    async def check_save_name_collision(self, save_name: str) -> bool:
        """Check via EnumerateSessions whether save_name already exists on the server."""
        target = _sanitize_save_name_for_compare(save_name)
        sessions = await self.enumerate_sessions()
        for session in sessions:
            headers = session.get("saveHeaders") or session.get("save_headers") or []
            for hdr in headers:
                existing_name = str(hdr.get("saveName") or hdr.get("save_name") or "")
                if _sanitize_save_name_for_compare(existing_name) == target:
                    return True
        return False

    async def download_save_game(
        self, save_name: str, dest_path: Path | None = None
    ) -> bytes:
        """POST /api/v1 DownloadSaveGame (Admin app token required)."""
        resp = await self._post_json("DownloadSaveGame", {"SaveName": save_name})
        content = resp.content
        if dest_path is not None:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            dest_path.write_bytes(content)
        return content

    async def save_game(self, save_name: str) -> dict[str, Any]:
        """POST /api/v1 SaveGame (writes a new save file on the server)."""
        resp = await self._post_json("SaveGame", {"SaveName": save_name})
        if not resp.content:
            return {"status": "saved", "save_name": save_name}
        try:
            return dict(resp.json())
        except ValueError:
            return {"status": "saved", "save_name": save_name}

    async def upload_save_game(
        self,
        save_name: str,
        save_bytes: bytes,
        *,
        enable_advanced_game_settings: bool = False,
        check_collision: bool = True,
    ) -> dict[str, Any]:
        """POST /api/v1 UploadSaveGame with multipart 'data' + 'saveGameFile'.

        Safety invariants:
        - Checks EnumerateSessions for save-name collisions before uploading.
        - ALWAYS hardcodes LoadSaveGame=False so the live server never loads automatically.
        """
        cleaned_name = save_name.strip()
        if not cleaned_name:
            raise ValueError("save_name cannot be empty.")

        if check_collision:
            has_collision = await self.check_save_name_collision(cleaned_name)
            if has_collision:
                raise SaveNameCollisionError(
                    f"Save name {cleaned_name!r} already exists on the server; "
                    "choose a brand-new save name."
                )

        envelope = {
            "function": "UploadSaveGame",
            "data": {
                "SaveName": cleaned_name,
                "LoadSaveGame": False,
                "EnableAdvancedGameSettings": bool(enable_advanced_game_settings),
            },
        }
        files = {
            "data": (None, json.dumps(envelope), "application/json"),
            "saveGameFile": (
                f"{cleaned_name}.sav",
                save_bytes,
                "application/octet-stream",
            ),
        }

        transport = self._build_transport()
        async with httpx.AsyncClient(
            transport=transport,
            timeout=self._timeout_sec,
        ) as client:
            response = await client.post(
                f"{self.base_url}/api/v1",
                headers=self._headers(),
                files=files,
            )
        self._raise_for_api_error(response)
        if not response.content:
            return {"status": "uploaded", "save_name": cleaned_name, "load_save_game": False}
        try:
            body = response.json()
            return dict(body) if isinstance(body, dict) else {"status": "uploaded"}
        except ValueError:
            return {"status": "uploaded", "save_name": cleaned_name, "load_save_game": False}


# ---------------------------------------------------------------------------
# UDP Lightweight Query API (0xF6D5, port 7777, SaveCollection sub-state 3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LightweightServerState:
    """Parsed response from the Satisfactory UDP Lightweight Query API."""

    cookie: int
    server_state_code: int
    server_state: str
    server_net_cl: int
    server_flags: int
    sub_states: dict[int, int] = field(default_factory=dict)
    server_name: str = ""

    @property
    def save_collection_version(self) -> int | None:
        """Sub-state 3 (SaveCollection) version; increments when server saves change."""
        return self.sub_states.get(UDP_SUBSTATE_SAVE_COLLECTION)


def build_udp_poll_packet(cookie: int | None = None) -> tuple[bytes, int]:
    """Build a PollServerState UDP packet (magic 0xF6D5, protocol v1)."""
    chosen_cookie = secrets.randbits(64) if cookie is None else (cookie & 0xFFFFFFFFFFFFFFFF)
    packet = struct.pack(
        "<HBBQB",
        UDP_MAGIC,
        UDP_MSG_POLL_SERVER_STATE,
        UDP_PROTOCOL_VERSION,
        chosen_cookie,
        UDP_PACKET_TERMINATOR,
    )
    return packet, chosen_cookie


def parse_udp_poll_response(
    data: bytes, *, expected_cookie: int | None = None
) -> LightweightServerState:
    """Parse a ServerStateResponse UDP packet per DedicatedServerAPIDocs.md."""
    if len(data) < 26:
        raise ValueError(f"UDP response too short ({len(data)} bytes).")

    magic, msg_type, proto_ver = struct.unpack_from("<HBB", data, 0)
    if magic != UDP_MAGIC:
        raise ValueError(f"Unexpected UDP magic {magic:#06x} (expected {UDP_MAGIC:#06x}).")
    if msg_type != UDP_MSG_SERVER_STATE_RESPONSE:
        raise ValueError(f"Unexpected UDP message type {msg_type} (expected 1).")
    if proto_ver != UDP_PROTOCOL_VERSION:
        raise ValueError(f"Unsupported UDP protocol version {proto_ver}.")

    off = 4
    cookie, state_code, net_cl, server_flags, num_sub_states = struct.unpack_from(
        "<QBIQB", data, off
    )
    off += 22

    if expected_cookie is not None and cookie != expected_cookie:
        raise ValueError(f"UDP cookie mismatch: expected {expected_cookie}, got {cookie}.")

    sub_states: dict[int, int] = {}
    for _ in range(num_sub_states):
        if off + 3 > len(data):
            raise ValueError("Truncated sub-state entry in UDP response.")
        sub_id, sub_ver = struct.unpack_from("<BH", data, off)
        off += 3
        sub_states[sub_id] = sub_ver

    if off + 2 > len(data):
        raise ValueError("Truncated server name length in UDP response.")
    (name_len,) = struct.unpack_from("<H", data, off)
    off += 2

    if off + name_len + 1 > len(data):
        raise ValueError("Truncated server name or terminator in UDP response.")
    server_name = data[off : off + name_len].decode("utf-8", errors="replace")
    off += name_len

    terminator = data[off]
    if terminator != UDP_PACKET_TERMINATOR:
        raise ValueError(f"Invalid UDP terminator byte {terminator:#04x}.")

    return LightweightServerState(
        cookie=cookie,
        server_state_code=state_code,
        server_state=SERVER_STATE_NAMES.get(state_code, f"unknown_{state_code}"),
        server_net_cl=net_cl,
        server_flags=server_flags,
        sub_states=sub_states,
        server_name=server_name,
    )


class _LightweightUDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, future: asyncio.Future[bytes]) -> None:
        self._future = future

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self._future.done():
            self._future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self._future.done():
            self._future.set_exception(exc)


async def query_lightweight_udp(
    host: str,
    port: int = 7777,
    *,
    timeout_sec: float = 2.0,
    cookie: int | None = None,
) -> LightweightServerState:
    """Send a single UDP Lightweight Query poll and parse the response."""
    packet, sent_cookie = build_udp_poll_packet(cookie=cookie)
    loop = asyncio.get_running_loop()
    future: asyncio.Future[bytes] = loop.create_future()

    transport, _protocol = await loop.create_datagram_endpoint(
        lambda: _LightweightUDPProtocol(future),
        remote_addr=(host, port),
    )
    try:
        transport.sendto(packet)
        raw_resp = await asyncio.wait_for(future, timeout=timeout_sec)
    finally:
        transport.close()

    return parse_udp_poll_response(raw_resp, expected_cookie=sent_cookie)
