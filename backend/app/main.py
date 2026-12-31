"""FastAPI entrypoint for Satisfactory Mapper.

Starts the SMB polling SavWatcherProvider (when SAVE_DIR exists) via FastAPI
lifespan, auto-discovers all `app/api/routes_*.py` modules, and serves the
compiled frontend/dist SPA in production.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api import register_routes
from app.config import SecretRedactingFilter, get_settings
from app.runtime import get_runtime


class SelectiveGZipMiddleware:
    """Apply GZip compression while bypassing Server-Sent Events streams.

    Starlette's GZipMiddleware buffers streaming chunks for compression, which
    would stall `/api/events`. Bypassing `/api/events` keeps SSE instant while
    compressing large JSON API payloads and static SPA bundles over the wire.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        minimum_size: int = 1024,
        compresslevel: int = 6,
        excluded_prefixes: tuple[str, ...] = ("/api/events",),
    ) -> None:
        self.app = app
        self.excluded_prefixes = excluded_prefixes
        self.gzip_middleware = GZipMiddleware(
            app,
            minimum_size=minimum_size,
            compresslevel=compresslevel,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            path = scope.get("path", "")
            if any(path.startswith(prefix) for prefix in self.excluded_prefixes):
                await self.app(scope, receive, send)
                return
        await self.gzip_middleware(scope, receive, send)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    root_logger = logging.getLogger()
    redactor = SecretRedactingFilter(settings)
    root_logger.addFilter(redactor)

    runtime = get_runtime()
    await runtime.startup()
    try:
        yield
    finally:
        await runtime.shutdown()
        root_logger.removeFilter(redactor)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Satisfactory Mapper API",
        version="0.1.0",
        description=(
            "Zero-mod Satisfactory 1.2.6 save observability, spatial workbench, "
            "3D factory deep-dive, rail optimizer, and surgical .sav patcher."
        ),
        lifespan=_lifespan,
    )

    app.add_middleware(
        SelectiveGZipMiddleware,
        minimum_size=1024,
        excluded_prefixes=("/api/events",),
    )

    cors_origins = os.getenv(
        "MAPPER_CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in cors_origins if o.strip()],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_routes(app)

    # Serve compiled SPA when deployed in production / Docker
    dist_dir = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if dist_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="spa")

    return app


app = create_app()
