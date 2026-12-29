# ruff: noqa: E402
"""Per-namespace HTTP route modules for the HUGUR Desktop Loopback Bridge."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from ..router import RouteRegistry
from . import agents as _routes_agents
from . import chat as _routes_chat
from . import cloud as _routes_cloud
from . import cowork as _routes_cowork
from . import diagnostics as _routes_diagnostics
from . import mcp as _routes_mcp
from . import models as _routes_models
from . import presets as _routes_presets
from . import projects as _routes_projects
from . import rag as _routes_rag
from . import static as _routes_static
from . import system as _routes_system
from . import update as _routes_update

ROUTE_MODULES = (
    _routes_static,
    _routes_agents,
    _routes_chat,
    _routes_cloud,
    _routes_cowork,
    _routes_diagnostics,
    _routes_mcp,
    _routes_models,
    _routes_presets,
    _routes_projects,
    _routes_rag,
    _routes_system,
    _routes_update,
)


def build_router() -> RouteRegistry:
    registry = RouteRegistry()
    for mod in ROUTE_MODULES:
        mod.register_routes(registry)
    return registry


BRIDGE_ROUTER: RouteRegistry = build_router()
