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

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

# Imported bridge modules live inside signed release slots. Bytecode caches
# would create unlisted files there and make later release verification fail.
sys.dont_write_bytecode = True


def _load_bridge_package() -> Any:
    """Resolve the bridge package for canonical repo imports and release-slot loads."""
    if __package__ == "desktop":
        from desktop import bridge as pkg

        return pkg

    bridge_dir = Path(__file__).resolve().parent / "bridge"
    bridge_init = bridge_dir / "__init__.py"
    if bridge_init.is_file():
        pkg_name = f"{__name__}__bridge"
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            str(bridge_init),
            submodule_search_locations=[str(bridge_dir)],
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not create package spec for {bridge_init}")
        pkg_module = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = pkg_module
        try:
            spec.loader.exec_module(pkg_module)
        except BaseException:
            prefix = f"{pkg_name}."
            for key in [
                k for k in sys.modules if k == pkg_name or k.startswith(prefix)
            ]:
                sys.modules.pop(key, None)
            raise
        return pkg_module

    try:
        from desktop import bridge as pkg

        return pkg
    except ImportError:
        import bridge as pkg  # type: ignore[no-redef]

        return pkg


# Support loading both as ``desktop.bridge_server`` (repo layout) and as a
# top-level script ``bridge_server.py`` inside an Ed25519-signed release slot.
_bridge_pkg = _load_bridge_package()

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
HOST = _bridge_pkg.HOST
PORT = _bridge_pkg.PORT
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


_LIVE_COUNTER_MODULES = {
    "_ACTIVE_CHAT_SSE_CLIENTS": "chat_pipeline",
    "_ACTIVE_RUNTIME_SSE_CLIENTS": "events",
}


class _BridgeFacadeModule(types.ModuleType):
    """Module subclass that forwards attribute patches into ``desktop.bridge``."""

    def __getattribute__(self, name: str) -> Any:
        mod_name = _LIVE_COUNTER_MODULES.get(name)
        if mod_name is not None:
            target = getattr(_bridge_pkg, mod_name, None)
            if target is not None and name in target.__dict__:
                return target.__dict__[name]
        return super().__getattribute__(name)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name == "__file__":
            _bridge_pkg.propagate_attr("_BRIDGE_SERVER_FILE", value)
        elif not name.startswith("__"):
            _bridge_pkg.propagate_attr(name, value)

    def __delattr__(self, name: str) -> None:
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
