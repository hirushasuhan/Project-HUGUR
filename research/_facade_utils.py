"""Stdlib helper to propagate monkeypatches from a top-level facade module to its internal submodules.

Allows ``unittest.mock.patch("research.<facade>.<symbol>", ...)`` and
``patch.object(<facade>, "<symbol>", ...)`` to continue intercepting calls
inside decomposed ``research._<facade>_pkg.*`` submodules without creating
reverse import dependencies.
"""

from __future__ import annotations

import sys
import types
from typing import Any


def enable_facade_patch_propagation(
    module_name: str,
    submodules: tuple[types.ModuleType, ...],
    live_attrs: dict[str, types.ModuleType] | None = None,
) -> None:
    """Upgrade a facade module's class so attribute writes propagate to its submodules.

    When ``live_attrs`` is provided, attribute reads on the facade for those names
    delegate directly to the owning submodule so mutations inside the submodule
    are always reflected when accessed through the facade.
    """
    mod = sys.modules.get(module_name)
    if mod is None:
        return

    # Snapshot which submodules originally define/bind each attribute name so
    # propagating a patch only touches submodules that actually reference it.
    target_subs = tuple(submodules)
    live_map: dict[str, types.ModuleType] = dict(live_attrs) if live_attrs else {}

    class _SyncingFacadeModule(types.ModuleType):
        def __getattribute__(self, name: str) -> Any:
            owner = live_map.get(name)
            if owner is not None:
                return getattr(owner, name)
            return super().__getattribute__(name)

        def __setattr__(self, name: str, value: Any) -> None:
            super().__setattr__(name, value)
            if name.startswith("__") and name.endswith("__"):
                return
            owner = live_map.get(name)
            if owner is not None:
                setattr(owner, name, value)
            for sub in target_subs:
                if sub is not owner and name in sub.__dict__:
                    setattr(sub, name, value)

        def __delattr__(self, name: str) -> None:
            super().__delattr__(name)
            if name.startswith("__") and name.endswith("__"):
                return
            owner = live_map.get(name)
            if owner is not None and name in owner.__dict__:
                delattr(owner, name)
            for sub in target_subs:
                if sub is not owner and name in sub.__dict__:
                    delattr(sub, name)

    mod.__class__ = _SyncingFacadeModule
