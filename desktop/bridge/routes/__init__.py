# ruff: noqa: E402
"""Per-namespace HTTP route modules for the HUGUR Desktop Loopback Bridge."""

from __future__ import annotations

import importlib
import sys
import threading
from types import ModuleType
from typing import Any

sys.dont_write_bytecode = True

from ..router import RouteContext, RouteRegistry

_ROUTE_MODULE_SPECS: tuple[tuple[str, tuple[str, ...], tuple[str, ...], bool], ...] = (
    # (module_name, exact_paths, prefixes, non_api_fallback)
    ("static", (), (), True),
    (
        "agents",
        ("/api/cowork/supervisor/status", "/api/cowork/supervisor/stop"),
        (
            "/api/team",
            "/api/skills",
            "/api/plugins",
            "/api/agents",
            "/api/antigravity",
        ),
        False,
    ),
    ("chat", (), ("/api/chat", "/api/sessions"), False),
    (
        "cloud",
        (),
        (
            "/api/audio",
            "/api/cloud",
            "/api/image",
            "/api/finetune",
            "/api/eval",
            "/api/github",
        ),
        False,
    ),
    ("cowork", (), ("/api/cowork",), False),
    (
        "diagnostics",
        ("/api/system/hardware",),
        (
            "/api/events",
            "/api/doctor",
            "/api/traces",
            "/api/logs",
            "/api/diagnostics",
            "/api/security",
        ),
        False,
    ),
    ("mcp", (), ("/api/mcp", "/api/mcp_apps", "/api/openui"), False),
    (
        "models",
        (),
        ("/api/models", "/api/installed-models", "/api/hub", "/api/local-server"),
        False,
    ),
    ("presets", (), ("/api/presets", "/api/prompts"), False),
    ("projects", (), ("/api/projects", "/api/context"), False),
    (
        "rag",
        (),
        ("/api/graph", "/api/weather", "/api/search", "/api/rag", "/api/factcheck"),
        False,
    ),
    (
        "system",
        (),
        (
            "/api/desktop",
            "/api/tools",
            "/api/system",
            "/api/hardware",
            "/api/utils",
            "/api/settings",
        ),
        False,
    ),
    ("update", (), ("/api/update",), False),
)

_LOADED_ROUTE_MODULES: dict[str, ModuleType] = {}
_ROUTE_LOAD_LOCK = threading.RLock()


def _boot_health_route(self: Any, ctx: RouteContext) -> None:
    self._send_json({"ok": True, "status": "ready"})


def _boot_status_route(self: Any, ctx: RouteContext) -> None:
    self._handle_status()


def _load_route_module(mod_name: str) -> ModuleType:
    mod = _LOADED_ROUTE_MODULES.get(mod_name)
    if mod is not None:
        return mod
    with _ROUTE_LOAD_LOCK:
        mod = _LOADED_ROUTE_MODULES.get(mod_name)
        if mod is not None:
            return mod
        mod = importlib.import_module(f".{mod_name}", __name__)
        _LOADED_ROUTE_MODULES[mod_name] = mod
        parent_pkg = (
            sys.modules.get(__package__.rsplit(".", 1)[0]) if __package__ else None
        )
        if parent_pkg is not None:
            register_fn = getattr(parent_pkg, "register_loaded_route_module", None)
            if callable(register_fn):
                register_fn(mod)
        return mod


def _make_namespace_loader(mod_name: str):
    def _loader(registry: RouteRegistry) -> None:
        mod = _load_route_module(mod_name)
        mod.register_routes(registry)

    return _loader


def build_router() -> RouteRegistry:
    registry = RouteRegistry()
    # Register boot-critical liveness/readiness routes directly so cold startup
    # and /api/health never parse non-boot route modules.
    registry.register("GET", "/api/health", _boot_health_route, namespace="system")
    registry.register("GET", "/api/status", _boot_status_route, namespace="system")
    for mod_name, exact_paths, prefixes, is_fallback in _ROUTE_MODULE_SPECS:
        registry.register_lazy_namespace(
            mod_name,
            _make_namespace_loader(mod_name),
            prefixes=prefixes,
            exact_paths=exact_paths,
            fallback=is_fallback,
        )
    return registry


BRIDGE_ROUTER: RouteRegistry = build_router()


def __getattr__(name: str) -> Any:
    if name == "ROUTE_MODULES":
        return tuple(_load_route_module(spec[0]) for spec in _ROUTE_MODULE_SPECS)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
