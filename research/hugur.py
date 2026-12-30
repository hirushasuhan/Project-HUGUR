#!/usr/bin/env python3
"""
HUGUR AI - Unified Command Line Interface

Entrypoint for `hugur` CLI commands, forwarding cleanly to `pai.py`
while preserving full module & test compatibility.
"""

from . import pai


def main(argv=None) -> int:
    return pai.main(argv, prog="hugur")


if __name__ == "__main__":
    raise SystemExit(main())
