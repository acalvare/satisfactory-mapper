"""Application configuration loaded from environment variables.

Secrets (MAPPER_API_KEY, SERVER_API_TOKEN) are redacted from repr, str,
log records, and diagnostic summaries.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[2]
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
REDACTED = "***REDACTED***"


def _env_str(name: str, default: str | None = None) -> str | None:
    raw = os.environ.get(name)
    if raw is None:
        return default
    stripped = raw.strip()
    return stripped if stripped else default


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env_str(name)
    if raw is None:
        return default
    lowered = raw.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    return default


def _env_path(name: str, default: Path | None = None) -> Path | None:
    raw = _env_str(name)
    if raw is None:
        return default
    return Path(raw)


class Settings(BaseModel):
    """Runtime settings for Satisfactory Mapper."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    save_dir: Path | None = None
    data_dir: Path = Field(default_factory=lambda: REPO_ROOT / "data")
    plan_path: Path | None = None
    poll_interval_sec: int = Field(default=15, ge=1, le=3600)
    mapper_api_key: str | None = None
    server_api_url: str | None = None
    server_api_token: str | None = None
    server_api_token_file: Path | None = None
    server_tls_fingerprint: str | None = None
    bind_host: str = "127.0.0.1"
    bind_port: int = Field(default=8000, ge=1, le=65535)
    server_udp_port: int = Field(default=7777, ge=1, le=65535)
    allow_unauthenticated_local_dev: bool = False

    @property
    def is_loopback_bind(self) -> bool:
        return self.bind_host.strip().lower() in LOOPBACK_HOSTS

    @property
    def requires_api_key(self) -> bool:
        """True when mutating endpoints must enforce MAPPER_API_KEY."""
        if self.mapper_api_key:
            return True
        return not self.allow_unauthenticated_local_dev and not self.is_loopback_bind

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mapper.db"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def custom_docs_path(self) -> Path:
        return self.data_dir / "custom_docs.json"

    def resolve_server_api_token(self) -> str | None:
        """Resolve the Dedicated Server application token from env or secret file."""
        if self.server_api_token:
            return self.server_api_token.strip() or None
        if self.server_api_token_file and self.server_api_token_file.is_file():
            content = self.server_api_token_file.read_text(encoding="utf-8").strip()
            return content or None
        return None

    def secret_values(self) -> list[str]:
        """Return non-empty secret strings for redaction filters."""
        secrets: list[str] = []
        if self.mapper_api_key:
            secrets.append(self.mapper_api_key)
        token = self.resolve_server_api_token()
        if token:
            secrets.append(token)
        return secrets

    def redact_text(self, text: str) -> str:
        """Replace any configured secret values in text with a placeholder."""
        redacted = text
        for secret in self.secret_values():
            if secret:
                redacted = redacted.replace(secret, REDACTED)
        return redacted

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a logging-safe dictionary with secrets redacted."""
        token_present = self.resolve_server_api_token() is not None
        return {
            "save_dir": str(self.save_dir) if self.save_dir else None,
            "data_dir": str(self.data_dir),
            "plan_path": str(self.plan_path) if self.plan_path else None,
            "poll_interval_sec": self.poll_interval_sec,
            "mapper_api_key": REDACTED if self.mapper_api_key else None,
            "server_api_url": self.server_api_url,
            "server_api_token": REDACTED if token_present else None,
            "server_api_token_file": (
                str(self.server_api_token_file) if self.server_api_token_file else None
            ),
            "server_tls_fingerprint": self.server_tls_fingerprint,
            "bind_host": self.bind_host,
            "bind_port": self.bind_port,
            "server_udp_port": self.server_udp_port,
            "allow_unauthenticated_local_dev": self.allow_unauthenticated_local_dev,
        }

    def __repr__(self) -> str:
        safe = self.to_safe_dict()
        parts = ", ".join(f"{k}={v!r}" for k, v in safe.items())
        return f"Settings({parts})"

    def __str__(self) -> str:
        return self.__repr__()


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs configured secret values from log messages."""

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._settings = settings

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._settings.redact_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: self._settings.redact_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    self._settings.redact_text(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


def load_settings() -> Settings:
    """Build a Settings instance from the current process environment."""
    raw_fp = _env_str("SERVER_TLS_FINGERPRINT")
    norm_fp = raw_fp.replace(":", "").lower() if raw_fp else None
    return Settings(
        save_dir=_env_path("SAVE_DIR"),
        data_dir=_env_path("DATA_DIR", REPO_ROOT / "data") or (REPO_ROOT / "data"),
        plan_path=_env_path("PLAN_PATH"),
        poll_interval_sec=_env_int("POLL_INTERVAL_SEC", 15),
        mapper_api_key=_env_str("MAPPER_API_KEY"),
        server_api_url=_env_str("SERVER_API_URL"),
        server_api_token=_env_str("SERVER_API_TOKEN"),
        server_api_token_file=_env_path("SERVER_API_TOKEN_FILE"),
        server_tls_fingerprint=norm_fp,
        bind_host=_env_str("BIND_HOST", "127.0.0.1") or "127.0.0.1",
        bind_port=_env_int("BIND_PORT", 8000),
        server_udp_port=_env_int("SERVER_UDP_PORT", 7777),
        allow_unauthenticated_local_dev=_env_bool("ALLOW_UNAUTHENTICATED_LOCAL_DEV", False),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return load_settings()


def reset_settings_cache() -> None:
    """Clear the cached settings singleton (useful in tests)."""
    get_settings.cache_clear()
