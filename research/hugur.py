#!/usr/bin/env python3
"""
HUGUR AI - Unified Command Line Interface

Entrypoint for `hugur` CLI commands, forwarding cleanly to `pai.py`
while preserving full module & test compatibility.
"""

if __package__:
    from . import pai
else:
    import pai  # type: ignore[no-redef]


def main(argv=None) -> int:
    return pai.main(argv, prog="hugur")


if __name__ == "__main__":
    raise SystemExit(main())
