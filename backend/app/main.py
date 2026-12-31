"""FastAPI entrypoint for Satisfactory Mapper.

Auto-registers all ``app/api/routes_*.py`` modules so workers can own individual
route files without editing ``main.py``.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import register_routes


def create_app() -> FastAPI:
    app = FastAPI(
        title="Satisfactory Mapper API",
        version="0.1.0",
        description=(
            "Zero-mod Satisfactory 1.2.6 save observability, spatial workbench, "
            "3D factory deep-dive, rail optimizer, and surgical .sav patcher."
        ),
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
