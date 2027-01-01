"""Personal Agentic AI (PAI) - Unified Command Line Interface facade.

Delegates implementation to cohesive internal submodules under ``research._pai_pkg``
while preserving full public and internal symbol compatibility on ``research.pai``.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    _repo_root = str(Path(__file__).resolve().parent.parent)
    if _repo_root not in sys.path:
        sys.path = [_repo_root, *sys.path]
    from research.pai import main as _direct_main  # noqa: PLW0406

    sys.exit(_direct_main())

# ruff: noqa: E402
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._pai_pkg import (
    cmd_chat as _pai_cmd_chat,
)
from research._pai_pkg import (
    cmd_code as _pai_cmd_code,
)
from research._pai_pkg import (
    cmd_docs as _pai_cmd_docs,
)
from research._pai_pkg import (
    dispatch as _pai_dispatch,
)
from research._pai_pkg import (
    doctor as _pai_doctor,
)
from research._pai_pkg import (
    parser as _pai_parser,
)
from research._pai_pkg import (
    runtime as _pai_runtime,
)
from research._pai_pkg.cmd_chat import (
    CYAN as CYAN,
)
from research._pai_pkg.cmd_chat import (
    FILLER_PREFIX_PATTERNS as FILLER_PREFIX_PATTERNS,
)
from research._pai_pkg.cmd_chat import (
    FILLER_SUFFIX_PATTERNS as FILLER_SUFFIX_PATTERNS,
)
from research._pai_pkg.cmd_chat import (
    LLM_PARAM_KEYWORDS as LLM_PARAM_KEYWORDS,
)
from research._pai_pkg.cmd_chat import (
    PLAIN_DATETIME_TEMPLATES as PLAIN_DATETIME_TEMPLATES,
)
from research._pai_pkg.cmd_chat import (
    TEMPERATURE_PATTERNS as TEMPERATURE_PATTERNS,
)
from research._pai_pkg.cmd_chat import (
    TIME_SENSITIVE_NOTICE as TIME_SENSITIVE_NOTICE,
)
from research._pai_pkg.cmd_chat import (
    TIME_SENSITIVE_PATTERNS as TIME_SENSITIVE_PATTERNS,
)
from research._pai_pkg.cmd_chat import (
    YELLOW as YELLOW,
)
from research._pai_pkg.cmd_chat import (
    cmd_chat as cmd_chat,
)
from research._pai_pkg.cmd_chat import (
    cmd_cloud as cmd_cloud,
)
from research._pai_pkg.cmd_chat import (
    cmd_council as cmd_council,
)
from research._pai_pkg.cmd_chat import (
    cmd_cowork as cmd_cowork,
)
from research._pai_pkg.cmd_chat import (
    cmd_memory as cmd_memory,
)
from research._pai_pkg.cmd_chat import (
    cmd_setup as cmd_setup,
)
from research._pai_pkg.cmd_chat import (
    cmd_voice as cmd_voice,
)
from research._pai_pkg.cmd_chat import (
    colorize as colorize,
)
from research._pai_pkg.cmd_chat import (
    get_current_system_clock_context as get_current_system_clock_context,
)
from research._pai_pkg.cmd_chat import (
    is_plain_datetime_query as is_plain_datetime_query,
)
from research._pai_pkg.cmd_chat import (
    is_plain_wifi_query as is_plain_wifi_query,
)
from research._pai_pkg.cmd_chat import (
    is_time_sensitive_prompt as is_time_sensitive_prompt,
)
from research._pai_pkg.cmd_chat import (
    should_enable_color as should_enable_color,
)
from research._pai_pkg.cmd_code import (
    _GATE_PASSED_MEANING as _GATE_PASSED_MEANING,
)
from research._pai_pkg.cmd_code import (
    cmd_analyze as cmd_analyze,
)
from research._pai_pkg.cmd_code import (
    cmd_code as cmd_code,
)
from research._pai_pkg.cmd_code import (
    extract_python_code as extract_python_code,
)
from research._pai_pkg.cmd_docs import (
    MODEL_EXPLANATION_LABEL as MODEL_EXPLANATION_LABEL,
)
from research._pai_pkg.cmd_docs import (
    cmd_docs as cmd_docs,
)
from research._pai_pkg.cmd_docs import (
    cmd_forecast as cmd_forecast,
)
from research._pai_pkg.cmd_docs import (
    compute_csv_column_profiles as compute_csv_column_profiles,
)
from research._pai_pkg.cmd_docs import (
    format_column_profiles_summary as format_column_profiles_summary,
)
from research._pai_pkg.cmd_docs import (
    is_formula_like_cell as is_formula_like_cell,
)
from research._pai_pkg.cmd_docs import (
    is_plain_number as is_plain_number,
)
from research._pai_pkg.cmd_docs import (
    verify_forecast_explanation_numbers as verify_forecast_explanation_numbers,
)
from research._pai_pkg.dispatch import dispatch_cli_main
from research._pai_pkg.doctor import (
    _cli_main_hook as _cli_main_hook,
)
from research._pai_pkg.doctor import (
    _doctor_main as _doctor_main,
)
from research._pai_pkg.doctor import (
    _run_doctor_smoke_tests as _run_doctor_smoke_tests,
)
from research._pai_pkg.doctor import (
    cmd_calibrate as cmd_calibrate,
)
from research._pai_pkg.doctor import (
    cmd_doctor as cmd_doctor,
)
from research._pai_pkg.doctor import (
    cmd_models_list as cmd_models_list,
)
from research._pai_pkg.doctor import (
    cmd_route as cmd_route,
)
from research._pai_pkg.doctor import (
    register_doctor_main_hook as register_doctor_main_hook,
)
from research._pai_pkg.parser import build_parser as build_parser
from research._pai_pkg.runtime import (
    _emit_generator_error as _emit_generator_error,
)
from research._pai_pkg.runtime import (
    _generate_or_exit as _generate_or_exit,
)
from research._pai_pkg.runtime import (
    _resolve_route_or_exit as _resolve_route_or_exit,
)
from research._pai_pkg.runtime import (
    _truncate_repetitive_loops as _truncate_repetitive_loops,
)
from research._pai_pkg.runtime import (
    call_model_generate as call_model_generate,
)
from research._pai_pkg.runtime import (
    enforce_sandbox_boundary as enforce_sandbox_boundary,
)
from research._pai_pkg.runtime import (
    get_cli_version as get_cli_version,
)
from research._pai_pkg.runtime import (
    no_window_kwargs as no_window_kwargs,
)
from research._pai_pkg.runtime import (
    probe_gpu as probe_gpu,
)
from research._pai_pkg.runtime import (
    probe_ollama_server as probe_ollama_server,
)
from research.cli_server import (
    LIFECYCLE_SUBCOMMANDS as LIFECYCLE_SUBCOMMANDS,
)
from research.cli_server import (
    dispatch_lifecycle_command as dispatch_lifecycle_command,
)
from research.cli_server import (
    register_lifecycle_subparsers as register_lifecycle_subparsers,
)
from research.config import (
    get_machine_profile_path as get_machine_profile_path,
)
from research.config import (
    load_machine_profile as load_machine_profile,
)
from research.config import (
    save_machine_profile as save_machine_profile,
)
from research.hardware_telemetry import HardwareTelemetry as HardwareTelemetry
from research.router import ModelRouter as ModelRouter


def main(argv: list[str] | None = None, prog: str | None = None) -> int:
    """CLI entrypoint; launches interactive shell when invoked without a subcommand in a TTY."""
    from research.shell import is_interactive_terminal, run_interactive_shell

    return dispatch_cli_main(
        argv=argv,
        prog=prog,
        interactive_shell_fn=run_interactive_shell,
        is_interactive_fn=is_interactive_terminal,
    )


_enable_facade_sync(
    __name__,
    (
        _pai_runtime,
        _pai_doctor,
        _pai_parser,
        _pai_cmd_code,
        _pai_cmd_docs,
        _pai_cmd_chat,
        _pai_dispatch,
    ),
)

if __name__ == "__main__":
    sys.exit(main())
