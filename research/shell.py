"""Personal Agentic AI (PAI) - Interactive Terminal Shell (REPL) facade.

Delegates implementation to cohesive internal submodules under ``research._shell_pkg``
while preserving full public and internal symbol compatibility on ``research.shell``.
"""

from __future__ import annotations

from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._shell_pkg import (
    dispatch as _sh_dispatch,
)
from research._shell_pkg import (
    model_state as _sh_model_state,
)
from research._shell_pkg import (
    parser as _sh_parser,
)
from research._shell_pkg import (
    project_ops as _sh_project_ops,
)
from research._shell_pkg import (
    repl as _sh_repl,
)
from research._shell_pkg import (
    scaffold as _sh_scaffold,
)
from research._shell_pkg import (
    skills as _sh_skills,
)
from research._shell_pkg import (
    terminal as _sh_terminal,
)
from research._shell_pkg.dispatch import execute_subcommand as execute_subcommand
from research._shell_pkg.model_state import (
    format_models_list as format_models_list,
)
from research._shell_pkg.model_state import (
    get_available_models as get_available_models,
)
from research._shell_pkg.model_state import (
    probe_ollama_server as probe_ollama_server,
)
from research._shell_pkg.model_state import (
    resolve_model_name as resolve_model_name,
)
from research._shell_pkg.model_state import (
    switch_active_model as switch_active_model,
)
from research._shell_pkg.parser import parse_shell_line as parse_shell_line
from research._shell_pkg.project_ops import (
    _TRUNCATION_PLACEHOLDER_PATTERNS as _TRUNCATION_PLACEHOLDER_PATTERNS,
)
from research._shell_pkg.project_ops import (
    _collect_sibling_project_context as _collect_sibling_project_context,
)
from research._shell_pkg.project_ops import (
    _has_truncation_stub_marker as _has_truncation_stub_marker,
)
from research._shell_pkg.project_ops import (
    _is_ollama_offline_text as _is_ollama_offline_text,
)
from research._shell_pkg.project_ops import (
    _preflight_ollama_interactive as _preflight_ollama_interactive,
)
from research._shell_pkg.project_ops import (
    _repair_code_syntax as _repair_code_syntax,
)
from research._shell_pkg.project_ops import (
    _safe_console_emit as _safe_console_emit,
)
from research._shell_pkg.project_ops import (
    _session_active_project as _session_active_project,
)
from research._shell_pkg.project_ops import (
    _verify_generated_syntax as _verify_generated_syntax,
)
from research._shell_pkg.project_ops import (
    edit_target_file as edit_target_file,
)
from research._shell_pkg.project_ops import (
    format_project_status as format_project_status,
)
from research._shell_pkg.project_ops import (
    get_active_project_dir as get_active_project_dir,
)
from research._shell_pkg.project_ops import (
    parse_natural_folder_intent as parse_natural_folder_intent,
)
from research._shell_pkg.project_ops import (
    parse_natural_save_intent as parse_natural_save_intent,
)
from research._shell_pkg.project_ops import (
    resolve_target_dir as resolve_target_dir,
)
from research._shell_pkg.project_ops import (
    resolve_target_file as resolve_target_file,
)
from research._shell_pkg.project_ops import (
    save_session_output_to_file as save_session_output_to_file,
)
from research._shell_pkg.project_ops import (
    set_active_project_dir as set_active_project_dir,
)
from research._shell_pkg.repl import run_interactive_shell as run_interactive_shell
from research._shell_pkg.scaffold import (
    analyze_and_fix_bugs as analyze_and_fix_bugs,
)
from research._shell_pkg.scaffold import (
    create_project_scaffold as create_project_scaffold,
)
from research._shell_pkg.scaffold import (
    open_in_browser as open_in_browser,
)
from research._shell_pkg.skills import (
    STARTER_SKILLS as STARTER_SKILLS,
)
from research._shell_pkg.skills import (
    delete_skill as delete_skill,
)
from research._shell_pkg.skills import (
    ensure_starter_skills as ensure_starter_skills,
)
from research._shell_pkg.skills import (
    find_matching_skills as find_matching_skills,
)
from research._shell_pkg.skills import (
    format_skill_detail as format_skill_detail,
)
from research._shell_pkg.skills import (
    format_skills_list as format_skills_list,
)
from research._shell_pkg.skills import (
    get_pinned_shell_notice_lines as get_pinned_shell_notice_lines,
)
from research._shell_pkg.skills import (
    get_shell_banner as get_shell_banner,
)
from research._shell_pkg.skills import (
    get_skill as get_skill,
)
from research._shell_pkg.skills import (
    get_skills_dir as get_skills_dir,
)
from research._shell_pkg.skills import (
    list_skills as list_skills,
)
from research._shell_pkg.skills import (
    save_skill as save_skill,
)
from research._shell_pkg.terminal import (
    ASCII_FRAMES as ASCII_FRAMES,
)
from research._shell_pkg.terminal import (
    BLUE as BLUE,
)
from research._shell_pkg.terminal import (
    BOLD as BOLD,
)
from research._shell_pkg.terminal import (
    BRAILLE_FRAMES as BRAILLE_FRAMES,
)
from research._shell_pkg.terminal import (
    BRIGHT_BLUE as BRIGHT_BLUE,
)
from research._shell_pkg.terminal import (
    BRIGHT_CYAN as BRIGHT_CYAN,
)
from research._shell_pkg.terminal import (
    BRIGHT_MAGENTA as BRIGHT_MAGENTA,
)
from research._shell_pkg.terminal import (
    CANONICAL_SLASH_COMMANDS as CANONICAL_SLASH_COMMANDS,
)
from research._shell_pkg.terminal import (
    CYAN as CYAN,
)
from research._shell_pkg.terminal import (
    DEVELOPER_CREDIT as DEVELOPER_CREDIT,
)
from research._shell_pkg.terminal import (
    DIM as DIM,
)
from research._shell_pkg.terminal import (
    GREEN as GREEN,
)
from research._shell_pkg.terminal import (
    HUGUR_ASCII_FALLBACK_LOGO as HUGUR_ASCII_FALLBACK_LOGO,
)
from research._shell_pkg.terminal import (
    HUGUR_ASCII_LOGO as HUGUR_ASCII_LOGO,
)
from research._shell_pkg.terminal import (
    HUGUR_BANNER_UNICODE_LOGO as HUGUR_BANNER_UNICODE_LOGO,
)
from research._shell_pkg.terminal import (
    HUGUR_UNICODE_BLOCK_LOGO as HUGUR_UNICODE_BLOCK_LOGO,
)
from research._shell_pkg.terminal import (
    MAGENTA as MAGENTA,
)
from research._shell_pkg.terminal import (
    MAX_HISTORY_BYTES as MAX_HISTORY_BYTES,
)
from research._shell_pkg.terminal import (
    MAX_HISTORY_ITEMS as MAX_HISTORY_ITEMS,
)
from research._shell_pkg.terminal import (
    RED as RED,
)
from research._shell_pkg.terminal import (
    RESET as RESET,
)
from research._shell_pkg.terminal import (
    SHELL_BANNER as SHELL_BANNER,
)
from research._shell_pkg.terminal import (
    SHELL_HELP as SHELL_HELP,
)
from research._shell_pkg.terminal import (
    YELLOW as YELLOW,
)
from research._shell_pkg.terminal import (
    CaptureStream as CaptureStream,
)
from research._shell_pkg.terminal import (
    ThinkingSpinner as ThinkingSpinner,
)
from research._shell_pkg.terminal import (
    _active_model_override as _active_model_override,
)
from research._shell_pkg.terminal import (
    _atexit_registered as _atexit_registered,
)
from research._shell_pkg.terminal import (
    _entry_encoded_bytes as _entry_encoded_bytes,
)
from research._shell_pkg.terminal import (
    _original_console_mode as _original_console_mode,
)
from research._shell_pkg.terminal import (
    _pinned_active as _pinned_active,
)
from research._shell_pkg.terminal import (
    _session_chat_turns as _session_chat_turns,
)
from research._shell_pkg.terminal import (
    _session_history as _session_history,
)
from research._shell_pkg.terminal import (
    add_to_session_history as add_to_session_history,
)
from research._shell_pkg.terminal import (
    can_encode_blocks as can_encode_blocks,
)
from research._shell_pkg.terminal import (
    check_and_apply_resize as check_and_apply_resize,
)
from research._shell_pkg.terminal import (
    cleanup_pinned_layout as cleanup_pinned_layout,
)
from research._shell_pkg.terminal import (
    clear_session_history as clear_session_history,
)
from research._shell_pkg.terminal import (
    colorize as colorize,
)
from research._shell_pkg.terminal import (
    enable_windows_vt as enable_windows_vt,
)
from research._shell_pkg.terminal import (
    format_session_history as format_session_history,
)
from research._shell_pkg.terminal import (
    format_wifi_report as format_wifi_report,
)
from research._shell_pkg.terminal import (
    get_compact_prompt_header as get_compact_prompt_header,
)
from research._shell_pkg.terminal import (
    get_current_system_clock_context as get_current_system_clock_context,
)
from research._shell_pkg.terminal import (
    get_install_root_version as get_install_root_version,
)
from research._shell_pkg.terminal import (
    get_pinned_header_lines as get_pinned_header_lines,
)
from research._shell_pkg.terminal import (
    get_resident_model_name as get_resident_model_name,
)
from research._shell_pkg.terminal import (
    get_session_history as get_session_history,
)
from research._shell_pkg.terminal import (
    get_shell_info_line as get_shell_info_line,
)
from research._shell_pkg.terminal import (
    get_shell_logo_lines as get_shell_logo_lines,
)
from research._shell_pkg.terminal import (
    get_shell_separator_line as get_shell_separator_line,
)
from research._shell_pkg.terminal import (
    get_terminal_dimensions as get_terminal_dimensions,
)
from research._shell_pkg.terminal import (
    is_interactive_terminal as is_interactive_terminal,
)
from research._shell_pkg.terminal import (
    restore_windows_console_mode as restore_windows_console_mode,
)
from research._shell_pkg.terminal import (
    scan_local_wifi as scan_local_wifi,
)
from research._shell_pkg.terminal import (
    set_terminal_title as set_terminal_title,
)
from research._shell_pkg.terminal import (
    setup_pinned_layout as setup_pinned_layout,
)
from research._shell_pkg.terminal import (
    should_enable_color as should_enable_color,
)
from research._shell_pkg.terminal import (
    should_pin_header as should_pin_header,
)
from research._shell_pkg.terminal import (
    tokenize_windows_line as tokenize_windows_line,
)
from research._shell_pkg.terminal import (
    tokenize_windows_line_with_spans as tokenize_windows_line_with_spans,
)

_enable_facade_sync(
    __name__,
    (
        _sh_terminal,
        _sh_model_state,
        _sh_dispatch,
        _sh_project_ops,
        _sh_scaffold,
        _sh_skills,
        _sh_parser,
        _sh_repl,
    ),
)
