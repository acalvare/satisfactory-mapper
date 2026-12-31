"""FastAPI authentication guard for mutating endpoints.

Enforces MAPPER_API_KEY (via Authorization: Bearer <key> or X-API-Key: <key>)
whenever MAPPER_API_KEY is configured OR BIND_HOST is non-loopback.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable

from fastapi import Header, HTTPException, status

from app.config import Settings, get_settings


def _extract_presented_key(
    authorization: str | None,
    x_api_key: str | None,
) -> str | None:
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if authorization:
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    return None


def verify_api_key_for_settings(
    settings: Settings,
    authorization: str | None = None,
    x_api_key: str | None = None,
) -> None:
    """Validate API key headers according to Settings policy."""
    if not settings.requires_api_key:
        return

    expected = settings.mapper_api_key
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "MAPPER_API_KEY must be configured when BIND_HOST is non-loopback "
                f"({settings.bind_host})."
            ),
        )

    presented = _extract_presented_key(authorization, x_api_key)
    if not presented or not hmac.compare_digest(presented, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def make_api_key_dependency(
    settings_getter: Callable[[], Settings] = get_settings,
) -> Callable[..., None]:
    """Create a FastAPI dependency using a custom Settings provider."""

    def _dependency(
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> None:
        verify_api_key_for_settings(
            settings_getter(),
            authorization=authorization,
            x_api_key=x_api_key,
        )

    return _dependency


require_api_key = make_api_key_dependency(get_settings)
