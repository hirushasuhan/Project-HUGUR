"""HUGUR Desktop Loopback API Bridge Package.

Decomposes the HUGUR Studio loopback backend into domain-focused Python modules
with a centralized declarative ``RouteRegistry`` and per-namespace route modules.

Every package entrypoint enforces ``sys.dont_write_bytecode = True`` so Python
never writes unlisted ``__pycache__`` artifacts into Ed25519-signed release slots.
"""

from __future__ import annotations

import sys
from types import ModuleType
from typing import Any, Dict, Tuple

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
    system_service,
    updater,
)

# Ordered core domain modules (later modules override nothing; each owns distinct symbols).
DOMAIN_MODULES: Tuple[ModuleType, ...] = (
    logging_store,
    lazy,
    auth,
    models_service,
    presets,
    prompts,
    system_service,
    events,
    chat_jobs,
    chat_pipeline,
    updater,
    openai_local,
    router,
    routes,
    handler,
    server,
)

ALL_BRIDGE_MODULES: Tuple[ModuleType, ...] = (
    *DOMAIN_MODULES,
    *routes.ROUTE_MODULES,
)

_SKIP_EXPORT_NAMES = frozenset(
    {
        "__builtins__",
        "__cached__",
        "__doc__",
        "__file__",
        "__loader__",
        "__name__",
        "__package__",
        "__path__",
        "__spec__",
        "register_routes",
        "ROUTE_MODULES",
    }
)


def _bind_shared_symbols() -> Dict[str, Any]:
    """Collect domain exports and bind cross-module references across bridge modules."""
    shared: Dict[str, Any] = {}
    for mod in DOMAIN_MODULES:
        for name, val in vars(mod).items():
            if name in _SKIP_EXPORT_NAMES:
                continue
            if name not in shared:
                shared[name] = val

    # Populate missing cross-domain globals in every bridge and route module so
    # domain functions resolve sibling helpers without circular top-level imports.
    for mod in ALL_BRIDGE_MODULES:
        mod_dict = mod.__dict__
        for name, val in shared.items():
            if name not in mod_dict:
                mod_dict[name] = val

    return shared


_EXPORTED_SYMBOLS: Dict[str, Any] = _bind_shared_symbols()

# Export collected symbols onto the desktop.bridge package namespace as well.
for _sym_name, _sym_val in _EXPORTED_SYMBOLS.items():
    if _sym_name not in globals():
        globals()[_sym_name] = _sym_val


def propagate_attr(name: str, value: Any) -> None:
    """Propagate a patched attribute (e.g. from unit tests) across all bridge modules."""
    _EXPORTED_SYMBOLS[name] = value
    globals()[name] = value
    for mod in ALL_BRIDGE_MODULES:
        if name in mod.__dict__:
            mod.__dict__[name] = value


def delete_propagated_attr(name: str) -> None:
    """Remove a dynamically added attribute across bridge modules when restored."""
    _EXPORTED_SYMBOLS.pop(name, None)
    globals().pop(name, None)
    for mod in ALL_BRIDGE_MODULES:
        mod.__dict__.pop(name, None)


# Explicit public surface re-exports
HOST = lazy.HOST
PORT = lazy.PORT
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
