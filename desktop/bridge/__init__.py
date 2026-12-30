"""HUGUR Desktop Loopback API Bridge Package.

Decomposes the HUGUR Studio loopback backend into domain-focused Python modules
with a centralized declarative ``RouteRegistry``, a shared ``BridgeRuntimeState``
container, and explicit static imports across all domain and route modules.

Every package entrypoint enforces ``sys.dont_write_bytecode = True`` so Python
never writes unlisted ``__pycache__`` artifacts into Ed25519-signed release slots.
"""

from __future__ import annotations

import sys
from types import ModuleType
from typing import Any

# Signed release slot invariant: never emit .pyc files under desktop/bridge/.
sys.dont_write_bytecode = True

from . import (  # noqa: E402
    auth,
    chat_jobs,
    chat_pipeline,
    events,
    handler,
    lazy,
    logging_store,
    models_service,
    openai_local,
    presets,
    prompts,
    router,
    routes,
    server,
    state,
    system_service,
    updater,
)
from .state import (  # noqa: E402
    RUNTIME_STATE_ATTR_MAP,
    BridgeRuntimeState,
    runtime_state,
)

# Ordered core domain modules in acyclic dependency order.
DOMAIN_MODULES: tuple[ModuleType, ...] = (
    state,
    logging_store,
    lazy,
    events,
    presets,
    models_service,
    auth,
    prompts,
    chat_jobs,
    system_service,
    chat_pipeline,
    updater,
    openai_local,
    router,
    routes,
    handler,
    server,
)

ALL_BRIDGE_MODULES: tuple[ModuleType, ...] = (
    *DOMAIN_MODULES,
    *routes.ROUTE_MODULES,
)

_MISSING = object()


def resolve_attr(name: str) -> Any:
    """Resolve a bridge symbol from ``BridgeRuntimeState`` or its owning domain module."""
    state_attr = RUNTIME_STATE_ATTR_MAP.get(name)
    if state_attr is not None:
        return getattr(runtime_state, state_attr)
    for mod in DOMAIN_MODULES:
        val = mod.__dict__.get(name, _MISSING)
        if val is not _MISSING:
            return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def snapshot_attr_bindings(name: str) -> list[tuple[ModuleType, Any]]:
    """Capture current per-module bindings of ``name`` across ``ALL_BRIDGE_MODULES``."""
    bindings: list[tuple[ModuleType, Any]] = []
    for mod in ALL_BRIDGE_MODULES:
        if name in mod.__dict__:
            bindings.append((mod, mod.__dict__[name]))
    return bindings


def restore_attr_bindings(name: str, bindings: list[tuple[ModuleType, Any]]) -> None:
    """Restore previously snapshotted bindings of ``name`` across bridge modules."""
    restored_mods = {mod for mod, _ in bindings}
    for mod, orig_val in bindings:
        mod.__dict__[name] = orig_val
    for mod in ALL_BRIDGE_MODULES:
        if mod not in restored_mods:
            mod.__dict__.pop(name, None)
    if name in globals():
        if bindings:
            globals()[name] = bindings[0][1]
        else:
            globals().pop(name, None)


def propagate_attr(name: str, value: Any) -> None:
    """Propagate a patched attribute (e.g. from unit tests) across bridge modules."""
    state_attr = RUNTIME_STATE_ATTR_MAP.get(name)
    if state_attr is not None:
        setattr(runtime_state, state_attr, value)
        return
    if name in globals():
        globals()[name] = value
    for mod in ALL_BRIDGE_MODULES:
        if name in mod.__dict__:
            mod.__dict__[name] = value


def delete_propagated_attr(name: str) -> None:
    """Remove a dynamically added attribute across bridge modules when restored."""
    if name in RUNTIME_STATE_ATTR_MAP:
        return
    globals().pop(name, None)
    for mod in ALL_BRIDGE_MODULES:
        mod.__dict__.pop(name, None)


def __getattr__(name: str) -> Any:
    """Support backward-compatible attribute lookups on ``desktop.bridge``."""
    return resolve_attr(name)


# Explicit public surface re-exports
HOST = lazy.HOST
PAI_BRIDGE_TOKEN = lazy.PAI_BRIDGE_TOKEN
PAIBridgeHandler = handler.PAIBridgeHandler
BRIDGE_ROUTER = routes.BRIDGE_ROUTER
RouteRegistry = router.RouteRegistry
RouteContext = router.RouteContext
RouteSpec = router.RouteSpec
ChatJobManager = chat_jobs.ChatJobManager
PAIUpdateManager = updater.PAIUpdateManager
AssistantPresetStore = presets.AssistantPresetStore
PromptTemplateStore = prompts.PromptTemplateStore
OpenAILocalHandler = openai_local.OpenAILocalHandler
OpenAILocalServer = openai_local.OpenAILocalServer
RuntimeTelemetryBroadcaster = events.RuntimeTelemetryBroadcaster
BridgeEventBus = events.BridgeEventBus
run_bridge_server = server.run_bridge_server

__all__ = [
    "ALL_BRIDGE_MODULES",
    "BRIDGE_ROUTER",
    "DOMAIN_MODULES",
    "HOST",
    "PAI_BRIDGE_TOKEN",
    "AssistantPresetStore",
    "BridgeEventBus",
    "BridgeRuntimeState",
    "ChatJobManager",
    "OpenAILocalHandler",
    "OpenAILocalServer",
    "PAIBridgeHandler",
    "PAIUpdateManager",
    "PromptTemplateStore",
    "RouteContext",
    "RouteRegistry",
    "RouteSpec",
    "RuntimeTelemetryBroadcaster",
    "delete_propagated_attr",
    "propagate_attr",
    "resolve_attr",
    "restore_attr_bindings",
    "run_bridge_server",
    "runtime_state",
    "snapshot_attr_bindings",
]
