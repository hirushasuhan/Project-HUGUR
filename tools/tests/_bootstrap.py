"""Makes repository root and tools/ importable for direct tools/tests/ script invocation."""

from __future__ import annotations

import sys
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _TOOLS_DIR.parent
_RESEARCH_DIR = _REPO_ROOT / "research"

for _candidate in (str(_REPO_ROOT), str(_TOOLS_DIR), str(_RESEARCH_DIR)):
    if _candidate not in sys.path:
        sys.path.insert(0, _candidate)
