#!/usr/bin/env python3
"""
HUGUR AI - Unified Command Line Interface

Entrypoint for `hugur` CLI commands, forwarding cleanly to `pai.py`
while preserving full module & test compatibility.
"""

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    _repo_root = str(Path(__file__).resolve().parent.parent)
    if _repo_root not in sys.path:
        sys.path = [_repo_root, *sys.path]

from research import pai  # noqa: E402


def main(argv=None) -> int:
    return pai.main(argv, prog="hugur")


if __name__ == "__main__":
    raise SystemExit(main())
