# ruff: noqa: E402
"""Per-namespace HTTP route modules for the HUGUR Desktop Loopback Bridge."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType
from typing import Any

sys.dont_write_bytecode = True

from ..router import RouteContext, RouteRegistry

_ROUTE_MODULE_NAMES: tuple[str, ...] = (
    "static",
    "agents",
    "chat",
    "cloud",
    "cowork",
    "diagnostics",
    "mcp",
    "models",
    "presets",
    "projects",
    "rag",
    "system",
    "update",
)

# Domain modules required by each route namespace when loaded on demand.
_ROUTE_DOMAIN_DEPS: dict[str, tuple[str, ...]] = {
    "static": ("system_service", "updater"),
    "agents": (
        "chat_jobs",
        "chat_pipeline",
        "models_service",
        "presets",
        "prompts",
        "system_service",
    ),
    "chat": ("chat_jobs", "chat_pipeline", "models_service", "presets"),
    "cloud": ("models_service", "system_service"),
    "cowork": ("chat_jobs", "models_service", "presets", "system_service"),
    "diagnostics": ("chat_pipeline", "system_service", "updater"),
    "mcp": ("models_service", "presets", "prompts", "system_service"),
    "models": ("events", "models_service", "openai_local", "presets"),
    "presets": ("presets", "prompts"),
    "projects": ("models_service",),
    "rag": ("chat_pipeline", "models_service", "system_service"),
    "system": ("events", "models_service", "openai_local", "system_service"),
    "update": ("updater",),
}

_ROUTE_NAMESPACE_RULES: tuple[dict[str, Any], ...] = (
    {
        "namespace": "agents",
        "exact_paths": ("/api/antigravity/run",),
        "prefixes": (
            "/api/team/",
            "/api/skills",
            "/api/plugins/",
            "/api/agents/",
            "/api/cowork/supervisor/",
        ),
    },
    {
        "namespace": "chat",
        "prefixes": ("/api/chat", "/api/sessions"),
    },
    {
        "namespace": "cloud",
        "prefixes": (
            "/api/audio/",
            "/api/cloud/",
            "/api/finetune/",
            "/api/github/",
            "/api/image/",
            "/api/eval/",
        ),
    },
    {
        "namespace": "cowork",
        "prefixes": ("/api/cowork/",),
    },
    {
        "namespace": "diagnostics",
        "exact_paths": ("/api/system/hardware",),
        "prefixes": (
            "/api/events/",
            "/api/doctor",
            "/api/traces/",
            "/api/logs",
            "/api/diagnostics/",
            "/api/security/",
        ),
    },
    {
        "namespace": "mcp",
        "prefixes": ("/api/mcp_apps/", "/api/mcp/", "/api/openui/"),
    },
    {
        "namespace": "models",
        "prefixes": (
            "/api/models",
            "/api/installed-models",
            "/api/hub/",
            "/api/local-server/",
        ),
    },
    {
        "namespace": "presets",
        "prefixes": ("/api/prompts", "/api/presets"),
    },
    {
        "namespace": "projects",
        "prefixes": ("/api/projects", "/api/context/"),
    },
    {
        "namespace": "rag",
        "prefixes": (
            "/api/graph/",
            "/api/weather",
            "/api/search",
            "/api/rag/",
            "/api/factcheck",
        ),
    },
    {
        "namespace": "system",
        "prefixes": (
            "/api/desktop/",
            "/api/tools/",
            "/api/system/",
            "/api/hardware/",
            "/api/utils/",
            "/api/settings/",
        ),
    },
    {
        "namespace": "update",
        "prefixes": ("/api/update/",),
    },
    {
        "namespace": "static",
        "methods": ("GET",),
        "match_all_non_api": True,
    },
)

_LOADED_ROUTE_MODULES: dict[str, ModuleType] = {}


def _boot_health(self: Any, ctx: RouteContext) -> None:
    self._send_json({"ok": True, "status": "ready"})


def _boot_status(self: Any, ctx: RouteContext) -> None:
    from ..controllers.diagnostics import handle_status

    handle_status(self)


def _load_route_module(namespace: str, registry: RouteRegistry) -> ModuleType:
    mod = _LOADED_ROUTE_MODULES.get(namespace)
    if mod is None:
        bridge_pkg_name = __package__.rsplit(".", 1)[0] if __package__ else ""
        bridge_pkg = sys.modules.get(bridge_pkg_name) if bridge_pkg_name else None
        if bridge_pkg is not None:
            ensure_fn = getattr(bridge_pkg, "ensure_domain_modules", None)
            if callable(ensure_fn):
                deps = _ROUTE_DOMAIN_DEPS.get(namespace, ())
                if deps:
                    ensure_fn(*deps)
        mod = importlib.import_module(f".{namespace}", __name__)
        _LOADED_ROUTE_MODULES[namespace] = mod
        if bridge_pkg is not None:
            bind_fn = getattr(bridge_pkg, "bind_route_module", None)
            if callable(bind_fn):
                bind_fn(namespace, mod)
        mod.register_routes(registry)
    return mod


def _make_namespace_loader(namespace: str) -> Any:
    def _loader(reg: RouteRegistry) -> Any:
        return _load_route_module(namespace, reg)

    return _loader


def build_router() -> RouteRegistry:
    registry = RouteRegistry()
    # Register boot-critical liveness/readiness routes eagerly without importing routes/system.py.
    registry.register("GET", "/api/health", _boot_health, namespace="system")
    registry.register("GET", "/api/status", _boot_status, namespace="system")
    for rule in _ROUTE_NAMESPACE_RULES:
        ns = str(rule["namespace"])
        registry.register_lazy_namespace(
            ns,
            _make_namespace_loader(ns),
            prefixes=rule.get("prefixes", ()),
            exact_paths=rule.get("exact_paths", ()),
            methods=rule.get("methods"),
            match_all_non_api=bool(rule.get("match_all_non_api", False)),
        )
    return registry


BRIDGE_ROUTER: RouteRegistry = build_router()


def __getattr__(name: str) -> Any:
    if name == "ROUTE_MODULES":
        BRIDGE_ROUTER.ensure_all_loaded()
        return tuple(_LOADED_ROUTE_MODULES[n] for n in _ROUTE_MODULE_NAMES)
    if name in _ROUTE_MODULE_NAMES:
        return _load_route_module(name, BRIDGE_ROUTER)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
