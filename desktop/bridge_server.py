"""HUGUR Desktop Application Local Loopback API Bridge Server (Compatibility Facade).

Binds strictly to 127.0.0.1:8765 (Threat T21 Compliant).

This module is a thin backward-compatible facade over the modularized
``desktop/bridge/`` package. It preserves:
  - ``sys.dont_write_bytecode = True`` so Ed25519-signed release slots remain free
    of unlisted ``__pycache__`` files.
  - All public and test-imported symbols (``HOST``, ``PORT``, ``PAI_BRIDGE_TOKEN``,
    ``PAIBridgeHandler``, ``ChatJobManager``, ``PAIUpdateManager``,
    ``AssistantPresetStore``, ``PromptTemplateStore``, ``OpenAILocalHandler``,
    ``OpenAILocalServer``, ``run_bridge_server``, etc.).
  - Transparent attribute patch propagation so existing unit tests that monkeypatch
    ``desktop.bridge_server.<symbol>`` continue to work seamlessly.
"""

from __future__ import annotations

import sys
import types
from typing import Any

# Imported bridge modules live inside signed release slots. Bytecode caches
# would create unlisted files there and make later release verification fail.
sys.dont_write_bytecode = True

# Support loading both as ``desktop.bridge_server`` (repo layout) and as a
# top-level script ``bridge_server.py`` inside an Ed25519-signed release slot.
try:
    from desktop import bridge as _bridge_pkg
except ImportError:
    import bridge as _bridge_pkg  # type: ignore[no-redef]

from http.server import ThreadingHTTPServer  # noqa: E402, F401

# Re-export all bridge package symbols into this compatibility facade.
for _name, _value in _bridge_pkg._EXPORTED_SYMBOLS.items():
    if _name not in (
        "__name__",
        "__doc__",
        "__package__",
        "__loader__",
        "__spec__",
        "__file__",
        "__cached__",
        "__builtins__",
    ):
        globals()[_name] = _value

# Explicit re-exports for static analyzers and launcher callers.
BridgeState = _bridge_pkg.BridgeState
bridge_state = _bridge_pkg.bridge_state
_bridge_state = bridge_state
_LEGACY_STATE_ATTR_MAP: dict[str, str] = _bridge_pkg.LEGACY_STATE_ATTR_MAP

# Seed legacy state keys in module __dict__ so dir() and unittest.mock.patch.object
# treat them as local attributes while __getattribute__ always reads live values
# from bridge_state.
for _legacy_name, _field_name in _LEGACY_STATE_ATTR_MAP.items():
    globals()[_legacy_name] = getattr(_bridge_state, _field_name)

HOST = _bridge_pkg.HOST
PAI_BRIDGE_TOKEN = _bridge_pkg.PAI_BRIDGE_TOKEN
PAIBridgeHandler = _bridge_pkg.PAIBridgeHandler
BRIDGE_ROUTER = _bridge_pkg.BRIDGE_ROUTER
RouteRegistry = _bridge_pkg.RouteRegistry
ChatJobManager = _bridge_pkg.ChatJobManager
PAIUpdateManager = _bridge_pkg.PAIUpdateManager
AssistantPresetStore = _bridge_pkg.AssistantPresetStore
PromptTemplateStore = _bridge_pkg.PromptTemplateStore
OpenAILocalHandler = _bridge_pkg.OpenAILocalHandler
OpenAILocalServer = _bridge_pkg.OpenAILocalServer
RuntimeTelemetryBroadcaster = _bridge_pkg.RuntimeTelemetryBroadcaster
BridgeEventBus = _bridge_pkg.BridgeEventBus
run_bridge_server = _bridge_pkg.run_bridge_server


class _BridgeFacadeModule(types.ModuleType):
    """Module subclass that forwards legacy state access and patches into ``desktop.bridge``."""

    def __getattribute__(self, name: str) -> Any:
        field_name = _LEGACY_STATE_ATTR_MAP.get(name)
        if field_name is not None:
            return getattr(_bridge_state, field_name)
        return super().__getattribute__(name)

    def __setattr__(self, name: str, value: Any) -> None:
        field_name = _LEGACY_STATE_ATTR_MAP.get(name)
        if field_name is not None:
            setattr(_bridge_state, field_name, value)
            super().__setattr__(name, value)
            return
        super().__setattr__(name, value)
        if name == "__file__":
            _bridge_pkg.propagate_attr("_BRIDGE_SERVER_FILE", value)
        elif not name.startswith("__"):
            _bridge_pkg.propagate_attr(name, value)

    def __delattr__(self, name: str) -> None:
        field_name = _LEGACY_STATE_ATTR_MAP.get(name)
        if field_name is not None:
            _bridge_state.reset_field(field_name)
            try:
                super().__delattr__(name)
            except AttributeError:
                pass
            return
        super().__delattr__(name)
        if name == "__file__":
            _bridge_pkg.propagate_attr("_BRIDGE_SERVER_FILE", None)
        elif not name.startswith("__"):
            _bridge_pkg.delete_propagated_attr(name)


_self_mod = sys.modules.get(__name__)
if _self_mod is None or _self_mod.__dict__ is not globals():
    _self_mod = None
    import gc

    for _ref in gc.get_referrers(globals()):
        if isinstance(_ref, types.ModuleType) and _ref.__dict__ is globals():
            _self_mod = _ref
            break
if _self_mod is not None and not isinstance(_self_mod, _BridgeFacadeModule):
    _self_mod.__class__ = _BridgeFacadeModule


if __name__ == "__main__":
    run_bridge_server()
