"""Subcommand dispatch helper for ``research.shell`` and ``research.multi_agent``."""

from __future__ import annotations

from collections.abc import Callable

from research._pai_pkg.dispatch import dispatch_cli_main
from research._shell_pkg.terminal import CaptureStream as CaptureStream


def execute_subcommand(
    argv: list[str],
    main_fn: Callable[[list[str]], int] | None = None,
) -> int:
    """Dispatches a parsed slash/chat argv list into the canonical PAI CLI main()."""

    fn = main_fn if main_fn is not None else dispatch_cli_main

    try:
        return fn(argv)

    except SystemExit as se:
        code = se.code

        return int(code) if isinstance(code, int) else 1
