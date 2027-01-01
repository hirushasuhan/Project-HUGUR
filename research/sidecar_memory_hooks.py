"""Leaf runtime hook for pre-inference memory preparation.

Decouples ``research/local_sidecars.py`` from ``research/memory_optimizer.py``
so the local-model stack forms a strict DAG without circular imports.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

MemoryPrepareHook = Callable[..., Any]

_memory_prepare_hook: MemoryPrepareHook | None = None


def register_memory_prepare_hook(hook: MemoryPrepareHook | None) -> None:
    """Register or clear the pre-inference memory preparation callback."""
    global _memory_prepare_hook
    _memory_prepare_hook = hook


def get_memory_prepare_hook() -> MemoryPrepareHook | None:
    """Return the currently registered memory preparation callback, if any."""
    return _memory_prepare_hook


def prepare_memory_for_engine_hook(
    engine: str,
    *,
    sidecar_mgr: Any = None,
    target_model: str | None = None,
) -> Any:
    """Invoke the registered memory optimizer hook if present."""
    hook = _memory_prepare_hook
    if hook is None:
        return None
    if target_model is not None:
        return hook(engine, sidecar_mgr=sidecar_mgr, target_model=target_model)
    return hook(engine, sidecar_mgr=sidecar_mgr)
