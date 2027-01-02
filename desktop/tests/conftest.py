"""Pytest configuration for desktop/tests/.

Keeps Playwright browser tests under ``desktop/tests/browser/`` gated out of
default local ``pytest`` runs unless ``HUGUR_REQUIRE_BROWSER_TESTS=1`` is set
or a path under ``desktop/tests/browser`` is explicitly targeted on the CLI.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

_BROWSER_DIR = (Path(__file__).resolve().parent / "browser").resolve()


def _explicitly_targets_browser(config: Any) -> bool:
    for arg in getattr(config, "args", ()):
        raw = str(arg)
        if raw.startswith("-"):
            continue
        path_part = raw.split("::", 1)[0]
        if not path_part:
            continue
        try:
            candidate = Path(path_part).resolve()
        except OSError:
            continue
        if candidate == _BROWSER_DIR or _BROWSER_DIR in candidate.parents:
            return True
    return False


def pytest_ignore_collect(collection_path: Path, config: Any) -> bool | None:
    """Ignore desktop/tests/browser/ during default local pytest runs."""
    try:
        resolved = collection_path.resolve()
    except OSError:
        return None
    if resolved != _BROWSER_DIR and _BROWSER_DIR not in resolved.parents:
        return None
    if os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1":
        return None
    if _explicitly_targets_browser(config):
        return None
    return True
