"""Auto-discovery router registry for backend/app/api/routes_*.py modules.

Any module in this package named ``routes_*.py`` exposing a FastAPI ``router``
attribute is automatically included by ``register_routes(app)``.
"""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI


def register_routes(app: FastAPI) -> list[str]:
    """Discover and include every routes_*.py APIRouter in sorted order."""
    registered: list[str] = []
    pkg_dir = Path(__file__).resolve().parent
    module_names = sorted(
        mod.name
        for mod in pkgutil.iter_modules([str(pkg_dir)])
        if mod.name.startswith("routes_")
    )
    for mod_name in module_names:
        module = importlib.import_module(f"{__name__}.{mod_name}")
        router = getattr(module, "router", None)
        if router is not None:
            app.include_router(router)
            registered.append(mod_name)
    return registered
