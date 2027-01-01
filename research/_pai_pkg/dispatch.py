"""CLI main dispatcher for ``research.pai`` (acyclic; interactive shell injected by caller)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

from research._pai_pkg.cmd_chat import (
    cmd_chat,
    cmd_cloud,
    cmd_council,
    cmd_cowork,
    cmd_memory,
    cmd_setup,
    cmd_voice,
)
from research._pai_pkg.cmd_code import cmd_analyze, cmd_code
from research._pai_pkg.cmd_docs import cmd_docs, cmd_forecast
from research._pai_pkg.doctor import (
    cmd_calibrate,
    cmd_doctor,
    cmd_models_list,
    cmd_route,
    register_doctor_main_hook,
)
from research._pai_pkg.parser import build_parser
from research._shell_pkg.terminal import is_interactive_terminal
from research.cli_server import (
    LIFECYCLE_SUBCOMMANDS,
    dispatch_lifecycle_command,
)


def dispatch_cli_main(
    argv: list[str] | None = None,
    prog: str | None = None,
    interactive_shell_fn: Callable[[], int] | None = None,
    is_interactive_fn: Callable[[], bool] | None = None,
) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0].lower() in ("desktop", "studio", "gui", "ui"):
        from research.desktop_hook import launch_desktop_app_via_boundary

        ok, msg = launch_desktop_app_via_boundary()
        print(msg)
        return 0 if ok else 1

    parser = build_parser(prog=prog)
    args = parser.parse_args(argv)
    if args.subcommand == "skills":
        return args.skills_handler(args)

    if not args.subcommand:
        # ADR-014: Interactive shell REPL when connected to terminal
        check_tty = (
            is_interactive_fn
            if is_interactive_fn is not None
            else is_interactive_terminal
        )
        if interactive_shell_fn is not None and check_tty():
            return interactive_shell_fn()
        parser.print_help()
        return 0

    orig_source = "unknown"
    try:
        from research.pai_core_bridge import get_telemetry_source, set_telemetry_source

        orig_source = get_telemetry_source()
    except ImportError:
        pass

    is_cli_cmd = args.subcommand in (
        "code",
        "analyze",
        "docs",
        "forecast",
        "chat",
        "route",
        "models",
        "calibrate",
    )
    should_tag_cli = is_cli_cmd and orig_source == "unknown"
    if should_tag_cli:
        try:
            from research.pai_core_bridge import set_telemetry_source

            set_telemetry_source("cli")
        except ImportError:
            pass

    from research.pai_core_bridge import (
        BridgeProtocolError,
        CoreBridgeUnavailableError,
    )

    try:
        if args.subcommand in ("generate",):
            cli_prog = prog or os.environ.get("HUGUR_CLI_PROG") or "hugur"
            print(
                f"Notice: Direct command execution '{args.subcommand}' is not yet enabled."
            )
            print(
                f"        Use '{cli_prog} route {args.subcommand}' to evaluate adaptive routing decisions."
            )
            return 0

        if args.subcommand == "code":
            return cmd_code(args)
        elif args.subcommand == "analyze":
            return cmd_analyze(args)
        elif args.subcommand == "docs":
            return cmd_docs(args)
        elif args.subcommand == "forecast":
            return cmd_forecast(args)
        elif args.subcommand == "chat":
            return cmd_chat(args)

        if args.subcommand == "doctor":
            return cmd_doctor(args)
        elif args.subcommand == "clear-shadow":
            if not getattr(args, "yes", False):
                print(
                    "Error: Clearing the shadow log archives the active log and permanently invalidates the active 7-day evaluation window.\n"
                    "Pass --yes to confirm.",
                    file=sys.stderr,
                )
                return 1
            from research.pai_core_bridge import clear_shadow_log

            archived = clear_shadow_log()
            if archived:
                print(
                    f"Warning: Active evaluation window invalidated. Shadow log archived to {archived}."
                )
            else:
                print("Shadow discrepancy telemetry log reset.")
            return 0
        elif args.subcommand == "calibrate":
            return cmd_calibrate(args)
        elif args.subcommand == "models":
            if getattr(args, "models_action", None) == "list" or not getattr(
                args, "models_action", None
            ):
                return cmd_models_list(args)
            parser.print_help()
            return 1
        elif args.subcommand in LIFECYCLE_SUBCOMMANDS:
            cli_prog = prog or os.environ.get("HUGUR_CLI_PROG") or "hugur"
            return dispatch_lifecycle_command(args, prog=cli_prog)
        elif args.subcommand == "route":
            return cmd_route(args)
        elif args.subcommand == "setup":
            return cmd_setup(args)
        elif args.subcommand == "memory":
            return cmd_memory(args)
        elif args.subcommand == "voice":
            return cmd_voice(args)
        elif args.subcommand == "cowork":
            return cmd_cowork(args)
        elif args.subcommand == "council":
            return cmd_council(args)
        elif args.subcommand == "cloud":
            return cmd_cloud(args)
        else:
            parser.print_help()
            return 1
    except BridgeProtocolError as e:
        msg = f"Error: pai-core bridge protocol error: {e}"
        print(msg, file=sys.stderr)
        return 2
    except CoreBridgeUnavailableError:
        msg = (
            "Error: pai-core binary not found. Build with 'cargo build --release' in core/ "
            "or set PAI_RUST_FALLBACK_PYTHON=1 to select the Python reference path."
        )
        print(msg, file=sys.stderr)
        return 2
    finally:
        if should_tag_cli:
            try:
                from research.pai_core_bridge import set_telemetry_source

                set_telemetry_source(orig_source)
            except ImportError:
                pass


register_doctor_main_hook(dispatch_cli_main)
