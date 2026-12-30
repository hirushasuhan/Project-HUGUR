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
) -> None:
    """Upgrade a facade module's class so attribute writes propagate to its submodules."""
    mod = sys.modules.get(module_name)
    if mod is None:
        return

    # Snapshot which submodules originally define/bind each attribute name so
    # propagating a patch only touches submodules that actually reference it.
    target_subs = tuple(submodules)

    class _SyncingFacadeModule(types.ModuleType):
        def __setattr__(self, name: str, value: Any) -> None:
            super().__setattr__(name, value)
            if name.startswith("__") and name.endswith("__"):
                return
            for sub in target_subs:
                if name in sub.__dict__:
                    setattr(sub, name, value)

        def __delattr__(self, name: str) -> None:
            super().__delattr__(name)
            if name.startswith("__") and name.endswith("__"):
                return
            for sub in target_subs:
                if name in sub.__dict__:
                    delattr(sub, name)

    mod.__class__ = _SyncingFacadeModule
