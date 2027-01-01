"""Interactive terminal REPL loop for ``research.shell``."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

from research._pai_pkg import runtime as _pai_runtime
from research._shell_pkg import terminal as _term
from research._shell_pkg.dispatch import execute_subcommand
from research._shell_pkg.model_state import (
    format_models_list,
    switch_active_model,
)
from research._shell_pkg.parser import parse_shell_line
from research._shell_pkg.project_ops import (
    _has_truncation_stub_marker,
    _safe_console_emit,
    _verify_generated_syntax,
    edit_target_file,
    format_project_status,
    get_active_project_dir,
    save_session_output_to_file,
)
from research._shell_pkg.scaffold import (
    analyze_and_fix_bugs,
    create_project_scaffold,
    open_in_browser,
)
from research._shell_pkg.skills import (
    delete_skill,
    find_matching_skills,
    format_skill_detail,
    format_skills_list,
    get_pinned_shell_notice_lines,
    get_shell_banner,
    get_skill,
    save_skill,
)
from research._shell_pkg.terminal import (
    BRIGHT_CYAN,
    CYAN,
    DIM,
    GREEN,
    RED,
    SHELL_HELP,
    YELLOW,
    CaptureStream,
    ThinkingSpinner,
    _session_chat_turns,
    add_to_session_history,
    can_encode_blocks,
    check_and_apply_resize,
    cleanup_pinned_layout,
    clear_session_history,
    colorize,
    format_session_history,
    format_wifi_report,
    get_compact_prompt_header,
    get_current_system_clock_context,
    get_install_root_version,
    get_pinned_header_lines,
    get_resident_model_name,
    get_session_history,
    get_terminal_dimensions,
    restore_windows_console_mode,
    scan_local_wifi,
    set_terminal_title,
    setup_pinned_layout,
    should_enable_color,
    should_pin_header,
)

_diagnostic_log = logging.getLogger(__name__)


def run_interactive_shell(
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
    prompt_str: str = "hugur> ",
    stream=sys.stdout,
) -> int:
    """
    Runs the HUGUR interactive terminal REPL (ADR-014).
    Accepts custom input/output callables and stream for deterministic unit testing.
    """
    if input_fn is None:
        input_fn = input
    if output_fn is None:
        output_fn = print

    # Finding ET: Call enforce_sandbox_boundary() once at shell start (same exit code 5 on failure).
    # "Sandbox execution boundary verified fail-closed." is printed ONLY after it returns.
    _pai_runtime.enforce_sandbox_boundary()

    color_enabled = should_enable_color(stream)
    pinned = should_pin_header(stream)

    if pinned:
        setup_pinned_layout(stream)
        output_fn("Sandbox execution boundary verified fail-closed.")
        for notice_line in get_pinned_shell_notice_lines(color_enabled=color_enabled):
            output_fn(notice_line)
    else:
        output_fn("Sandbox execution boundary verified fail-closed.")
        output_fn(get_shell_banner(color_enabled=color_enabled))

    current_dims = get_terminal_dimensions()
    ver = get_install_root_version()
    model_name = get_resident_model_name()
    set_terminal_title(
        f"HUGUR {ver} | Model: {model_name} | Developed by Hirusha Suhan", stream
    )

    os.environ["PAI_SHELL_ACTIVE"] = "1"
    try:
        while True:
            if pinned:
                current_dims = check_and_apply_resize(current_dims, stream)

            prompt_top = get_compact_prompt_header(color_enabled=color_enabled)
            if os.environ.get("PAI_SIMPLE_PROMPT") == "1":
                styled_prompt = colorize(prompt_str, BRIGHT_CYAN, color_enabled)
            else:
                branch = "└── " if can_encode_blocks(stream) else "`-- "
                styled_prompt = f"{prompt_top}\n{colorize(branch + prompt_str, BRIGHT_CYAN, color_enabled)}"

            try:
                line = input_fn(styled_prompt)
            except EOFError:
                output_fn("\nGoodbye.")
                return 0
            except KeyboardInterrupt:
                output_fn("\nType /exit to quit.")
                continue

            action, argv = parse_shell_line(line)

            if action == "empty":
                continue
            elif action == "exit":
                output_fn("Goodbye.")
                return 0
            elif action == "help":
                output_fn(SHELL_HELP)
                continue
            elif action == "clear":
                _session_chat_turns.clear()
                if pinned:
                    cols, _ = get_terminal_dimensions()
                    color_enabled = should_enable_color(stream)
                    header_lines = get_pinned_header_lines(cols, color_enabled, stream)
                    chat_top = len(header_lines) + 1
                    stream.write(f"\033[{chat_top};1H\033[J")
                    stream.flush()
                else:
                    is_tty = False
                    try:
                        is_tty = bool(stream.isatty())
                    except Exception:
                        is_tty = False
                    if is_tty:
                        stream.write("\033[2J\033[1;1H")
                        stream.flush()
                    output_fn(get_shell_banner(color_enabled=color_enabled))
                continue
            elif action == "history":
                limit = int(argv[0]) if argv else None
                hist_text = format_session_history(limit, color_enabled=color_enabled)
                output_fn(hist_text)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "time":
                d, t, tz = get_current_system_clock_context()
                time_str = f"Current local time: {d} {t} {tz}"
                output_fn(time_str)
                add_to_session_history(line, time_str)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "save":
                target_path = argv[0]
                ok, msg = save_session_output_to_file(target_path)
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "edit":
                target_str = argv[0]
                instructions = argv[1] if len(argv) > 1 else ""
                output_fn(
                    colorize(
                        f"Modifying '{target_str}' with resident model...",
                        CYAN,
                        color_enabled,
                    )
                )
                ok, msg, updated_content = edit_target_file(
                    target_str, instructions, stream=stream
                )
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                if ok:
                    tip = "💡 Tip: Refresh index.html in your browser (or run /open) to see your changes!"
                    _safe_console_emit(output_fn, colorize(tip, DIM, color_enabled))
                add_to_session_history(line, msg)
                if ok and updated_content:
                    _session_chat_turns.append(
                        {
                            "role": "user",
                            "content": f"Edit {target_str}: {instructions}",
                        }
                    )
                    _session_chat_turns.append(
                        {
                            "role": "assistant",
                            "content": f"Updated {target_str}:\n{msg}",
                        }
                    )
                    if len(_session_chat_turns) > 12:
                        del _session_chat_turns[:-12]
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "project_status":
                active_p = get_active_project_dir()
                if active_p:
                    output_fn(
                        format_project_status(active_p, color_enabled=color_enabled)
                    )
                else:
                    output_fn(
                        colorize(
                            "No active project currently set. Create one with /project <folder> or specify an existing folder.",
                            YELLOW,
                            color_enabled,
                        )
                    )
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "model_list":
                output_fn(format_models_list(color_enabled=color_enabled))
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "model_switch":
                target_model = argv[0]
                ok, msg = switch_active_model(target_model, stream=stream)
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "project":
                target_folder = argv[0] if argv else "my_project"
                proj_prompt = argv[1] if len(argv) > 1 else ""
                output_fn(
                    colorize(
                        f"Creating folder/project in '{target_folder}'...",
                        CYAN,
                        color_enabled,
                    )
                )
                ok, msg, created = create_project_scaffold(
                    target_folder, proj_prompt, stream=stream
                )
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                add_to_session_history(line, msg)
                if ok:
                    _session_chat_turns.append(
                        {
                            "role": "user",
                            "content": f"Create project in {target_folder}: {proj_prompt}",
                        }
                    )
                    _session_chat_turns.append({"role": "assistant", "content": msg})
                    if len(_session_chat_turns) > 12:
                        del _session_chat_turns[:-12]
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "fix":
                target = argv[0] if argv else "."
                inst = argv[1] if len(argv) > 1 else ""
                output_fn(
                    colorize(
                        f"Analyzing and fixing bugs in '{target}' with resident model...",
                        CYAN,
                        color_enabled,
                    )
                )
                ok, msg, fixed = analyze_and_fix_bugs(target, inst, stream=stream)
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                add_to_session_history(line, msg)
                if ok and fixed:
                    _session_chat_turns.append(
                        {"role": "user", "content": f"Fix bugs in {target}: {inst}"}
                    )
                    _session_chat_turns.append(
                        {
                            "role": "assistant",
                            "content": f"Fixed bugs in {len(fixed)} file(s):\n{msg}",
                        }
                    )
                    if len(_session_chat_turns) > 12:
                        del _session_chat_turns[:-12]
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "browser_open":
                target = argv[0] if argv else ""
                if not target:
                    active_p = get_active_project_dir()
                    if active_p and (active_p / "index.html").is_file():
                        target = str(active_p / "index.html")
                ok, msg = open_in_browser(target, stream=stream)
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "automate":
                sub_action = argv[0] if argv else "auto"
                auto_prompt = argv[1] if len(argv) > 1 else ""
                try:
                    from research.automation import execute_automation_task

                    ok, msg = execute_automation_task(
                        auto_prompt,
                        sub_action=sub_action,
                        stream=stream,
                        executor=execute_subcommand,
                    )
                except Exception as exc:
                    ok, msg = False, f"Automation error: {exc}"
                if not msg:
                    msg = "Automation finished."
                output_fn(
                    colorize(
                        "Automation complete." if ok else msg,
                        GREEN if ok else RED,
                        color_enabled,
                    )
                )
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "internet_toggle":
                arg = argv[0] if argv else "status"
                try:
                    from research.internet_service import (
                        is_internet_enabled,
                        set_internet_enabled,
                    )

                    if arg in ("on", "1", "enable", "enabled", "yes"):
                        set_internet_enabled(True)
                        msg = "🌐 Internet access ENABLED. Live weather, web searches, and cloud APIs are active."
                        output_fn(colorize(msg, GREEN, color_enabled))
                    elif arg in ("off", "0", "disable", "disabled", "no"):
                        set_internet_enabled(False)
                        msg = "🔒 Internet access DISABLED. Running in strictly offline local mode."
                        output_fn(colorize(msg, YELLOW, color_enabled))
                    else:
                        state_str = "ENABLED" if is_internet_enabled() else "DISABLED"
                        msg = f"Internet Access State: {state_str}\n  Use /internet on to enable or /internet off to disable."
                        output_fn(
                            colorize(
                                msg,
                                GREEN if is_internet_enabled() else YELLOW,
                                color_enabled,
                            )
                        )
                except Exception as exc:
                    msg = f"Internet toggle error: {exc}"
                    output_fn(colorize(msg, RED, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "factcheck":
                sub_cmd = argv[0] if argv else "status"
                rest = argv[1] if len(argv) > 1 else ""
                try:
                    from research.fact_checker import (
                        format_factcheck_report,
                        is_factcheck_enabled,
                        set_factcheck_enabled,
                        verify_text_claims,
                    )

                    if sub_cmd in ("on", "1", "enable", "enabled", "yes"):
                        set_factcheck_enabled(True)
                        msg = "🛡️ Automated fact-checking ENABLED. AI responses will be verified against live web data."
                        output_fn(colorize(msg, GREEN, color_enabled))
                    elif sub_cmd in ("off", "0", "disable", "disabled", "no"):
                        set_factcheck_enabled(False)
                        msg = "🛡️ Automated fact-checking DISABLED."
                        output_fn(colorize(msg, YELLOW, color_enabled))
                    elif sub_cmd == "status" and not rest:
                        state_str = "ENABLED" if is_factcheck_enabled() else "DISABLED"
                        msg = f"Fact-Checking Engine: {state_str}\n  Use /factcheck on|off or /factcheck <statement> to verify a claim."
                        output_fn(
                            colorize(
                                msg,
                                GREEN if is_factcheck_enabled() else YELLOW,
                                color_enabled,
                            )
                        )
                    else:
                        target_text = (sub_cmd + " " + rest).strip()
                        claims = verify_text_claims(target_text)
                        if not claims:
                            msg = "No verifiable factual claims detected in input or internet access is disabled."
                            output_fn(colorize(msg, YELLOW, color_enabled))
                        else:
                            msg = format_factcheck_report(claims)
                            output_fn(
                                colorize(
                                    msg, CYAN if color_enabled else "", color_enabled
                                )
                            )
                except Exception as exc:
                    msg = f"Fact check error: {exc}"
                    output_fn(colorize(msg, RED, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "launch_desktop":
                try:
                    from research.desktop_hook import launch_desktop_app_via_boundary

                    ok_launch, msg_launch = launch_desktop_app_via_boundary()
                    output_fn(
                        colorize(
                            f"🚀 {msg_launch}",
                            GREEN if ok_launch else RED,
                            color_enabled,
                        )
                    )
                except Exception as exc:
                    msg_launch = f"Error launching desktop: {exc}"
                    output_fn(colorize(msg_launch, RED, color_enabled))
                add_to_session_history(line, msg_launch)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "cloud_api":
                sub_cmd = argv[0] if argv else "status"
                rest = argv[1] if len(argv) > 1 else ""
                try:
                    from research.cloud_ai import (
                        format_cloud_status,
                        set_active_cloud_model,
                        set_custom_endpoint,
                        set_provider_key,
                    )

                    if sub_cmd == "status" or not sub_cmd:
                        msg = format_cloud_status()
                        output_fn(
                            colorize(msg, CYAN if color_enabled else "", color_enabled)
                        )
                    elif sub_cmd in ("set", "key", "add"):
                        parts = rest.split(None, 1)
                        if len(parts) < 2:
                            msg = "Error: /api set requires <provider> and <key> (e.g. /api set gemini AIza...)"
                            output_fn(colorize(msg, RED, color_enabled))
                        else:
                            prov, key_val = parts[0].lower(), parts[1].strip()
                            set_provider_key(prov, key_val)
                            msg = f"✅ Saved API key for {prov.title()}. Cloud AI ready for requests."
                            output_fn(colorize(msg, GREEN, color_enabled))
                    elif sub_cmd in ("model", "switch", "use"):
                        if not rest:
                            msg = "Error: /api model requires a model name (e.g. /api model gemini-2.0-flash)"
                            output_fn(colorize(msg, RED, color_enabled))
                        else:
                            set_active_cloud_model(rest.strip())
                            _term._active_model_override = rest.strip()
                            msg = f"✅ Switched active cloud model to '{rest.strip()}'."
                            output_fn(colorize(msg, GREEN, color_enabled))
                    elif sub_cmd in ("endpoint", "url"):
                        if not rest:
                            msg = "Error: /api endpoint requires a base URL (e.g. /api endpoint https://api.together.xyz/v1)"
                            output_fn(colorize(msg, RED, color_enabled))
                        else:
                            set_custom_endpoint(rest.strip())
                            msg = f"✅ Saved custom endpoint URL: {rest.strip()}"
                            output_fn(colorize(msg, GREEN, color_enabled))
                    else:
                        msg = format_cloud_status()
                        output_fn(
                            colorize(msg, CYAN if color_enabled else "", color_enabled)
                        )
                except Exception as exc:
                    msg = f"Cloud API error: {exc}"
                    output_fn(colorize(msg, RED, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "multi_agent":
                agent_prompt = argv[0] if argv else ""
                active_p = get_active_project_dir()
                from research.multi_agent import MultiAgentTeam

                team = MultiAgentTeam(
                    model_name=_term._active_model_override,
                    output_fn=output_fn,
                    color_enabled=color_enabled,
                )
                if agent_prompt.strip().lower() in (
                    "status",
                    "roster",
                    "info",
                    "models",
                    "",
                ):
                    output_fn(team.get_roster_summary())
                else:
                    _safe_console_emit(
                        output_fn,
                        colorize(
                            "🚀 Launching Autonomous Engineering Team (FIPA-ACL Standard)...",
                            CYAN,
                            color_enabled,
                        ),
                    )
                    res = team.run_collaborative_workflow(
                        agent_prompt, active_project_dir=active_p
                    )
                    add_to_session_history(
                        line, f"[Multi-Agent workflow completed for: {agent_prompt}]"
                    )
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "team_config":
                sub = argv[0].lower() if argv else "help"
                rest = " ".join(argv[1:]) if len(argv) > 1 else ""
                from research.multi_agent import MultiAgentTeam

                team = MultiAgentTeam(
                    output_fn=output_fn,
                    color_enabled=color_enabled,
                )
                if sub in ("set", "assign"):
                    msgs = team.registry.parse_and_apply_assignments(rest)
                    for m in msgs:
                        output_fn(
                            colorize(
                                f"  {m}",
                                GREEN if "Assigned" in m else YELLOW,
                                color_enabled,
                            )
                        )
                    output_fn("\n" + team.get_roster_summary())
                elif sub == "reset":
                    msg = team.registry.reset_to_defaults()
                    output_fn(colorize(f"  {msg}", GREEN, color_enabled))
                    output_fn("\n" + team.get_roster_summary())
                elif sub == "models":
                    output_fn(
                        team.registry.format_available_models(
                            color_enabled=color_enabled
                        )
                    )
                else:
                    output_fn(
                        team.registry.format_config_help(color_enabled=color_enabled)
                    )
                    output_fn("\n" + team.get_roster_summary())
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "mcp_hub":
                from research.mcp_client import MCPRegistry

                output_fn(MCPRegistry.format_status(color_enabled=color_enabled))
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "graphql_cmd":
                gql_text = argv[0] if argv else ""
                from research.graphql_agent import GraphQLClient

                ep = os.environ.get(
                    "PAI_GRAPHQL_ENDPOINT", "http://127.0.0.1:4000/graphql"
                )
                client = GraphQLClient(endpoint=ep)
                if "introspect" in gql_text.lower() or "schema" in gql_text.lower():
                    output_fn(
                        colorize("Introspecting GraphQL Schema...", CYAN, color_enabled)
                    )
                    schema_str = client.get_sparse_schema_summary()
                    output_fn(schema_str)
                else:
                    output_fn(
                        colorize(
                            f"Executing GraphQL against {ep}...", CYAN, color_enabled
                        )
                    )
                    res = client.execute(gql_text)
                    output_fn(json.dumps(res, indent=2, ensure_ascii=False))
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "skills_list":
                output_fn(format_skills_list(color_enabled=color_enabled))
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "skill_show":
                skill_name = argv[0] if argv else ""
                skill = get_skill(skill_name)
                if skill:
                    output_fn(format_skill_detail(skill, color_enabled=color_enabled))
                else:
                    output_fn(
                        colorize(
                            f"Error: Skill '{skill_name}' not found. Type /skills to view all available skills.",
                            RED,
                            color_enabled,
                        )
                    )
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "skill_learn":
                skill_name = argv[0] if argv else "custom-skill"
                instructions = argv[1] if len(argv) > 1 else ""
                description = (
                    argv[2]
                    if len(argv) > 2
                    else f"Custom learned skill for {skill_name}"
                )
                ok, msg = save_skill(
                    name=skill_name, description=description, guidance=instructions
                )
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "skill_delete":
                skill_name = argv[0] if argv else ""
                ok, msg = delete_skill(skill_name)
                color = GREEN if ok else RED
                output_fn(colorize(msg, color, color_enabled))
                add_to_session_history(line, msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action in ("ps", "github"):
                if action == "ps":
                    from research import terminal_executor

                    tres = terminal_executor.run_terminal_task(
                        argv[0], shell_kind="powershell", approved=True
                    )
                    report = tres.get("markdown") or tres.get("error") or ""
                    output_fn(report)
                    add_to_session_history(line, report)
                else:
                    from research import github_tools

                    gi = github_tools.detect_github_intent(argv[0]) or {
                        "op": "status",
                        "read_only": True,
                    }
                    op = gi.get("op", "status")
                    if gi.get("read_only"):
                        if op == "ci":
                            gres = github_tools.get_github_ci_report()
                        elif op == "prs":
                            gres = github_tools.get_github_prs_report()
                        else:
                            gres = github_tools.get_git_status_report()
                    else:
                        gres = github_tools.execute_github_mutation(gi)
                    report = (
                        gres.get("markdown")
                        or gres.get("summary")
                        or gres.get("error")
                        or ""
                    )
                    output_fn(report)
                    add_to_session_history(line, report)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "cmd":
                import subprocess

                from research.subprocess_win32 import no_window_kwargs

                cmd_to_run = argv[0]
                try:
                    proc = subprocess.run(
                        cmd_to_run,
                        **no_window_kwargs(
                            {
                                "shell": True,
                                "text": True,
                                "capture_output": True,
                                "timeout": 30,
                            }
                        ),
                        check=False,
                    )
                    cmd_out = proc.stdout
                    if proc.stderr:
                        cmd_out += ("\n" if cmd_out else "") + proc.stderr
                    if not cmd_out:
                        cmd_out = "[Command executed successfully with no output]"
                    output_fn(cmd_out.rstrip())
                    add_to_session_history(line, cmd_out)
                except subprocess.TimeoutExpired:
                    err_msg = "Error: Command timed out after 30 seconds."
                    output_fn(colorize(err_msg, RED, color_enabled))
                    add_to_session_history(line, err_msg)
                except Exception as e:
                    err_msg = f"Error executing command: {e}"
                    output_fn(colorize(err_msg, RED, color_enabled))
                    add_to_session_history(line, err_msg)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "wifi":
                from research import pc_diagnostics

                ifaces = pc_diagnostics.get_connected_wifi_interfaces()
                conn_lines: list[str] = []
                for iface in ifaces:
                    if str(iface.get("state") or "").lower() == "connected":
                        conn_lines.append(
                            f"Connected Wi-Fi: {iface.get('ssid', '?')} ({iface.get('signal', '?')}, "
                            f"{iface.get('band', '?')} Ch {iface.get('channel', '?')}, "
                            f"Rx/Tx {iface.get('rx_mbps', '?')}/{iface.get('tx_mbps', '?')} Mbps)"
                        )
                nets = scan_local_wifi()
                report = format_wifi_report(nets, color_enabled=color_enabled)
                if conn_lines:
                    report = (
                        colorize("\n".join(conn_lines), GREEN, color_enabled)
                        + "\n\n"
                        + report
                    )
                output_fn(report)
                add_to_session_history(line, report)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "diag":
                from research import pc_diagnostics

                dkind = argv[0] if argv else "disk"
                res_map = {
                    "disk": pc_diagnostics.get_disk_storage_report,
                    "battery": pc_diagnostics.get_battery_power_report,
                    "network": pc_diagnostics.get_network_interfaces_report,
                    "processes": pc_diagnostics.get_top_processes_report,
                }
                dres = res_map.get(dkind, pc_diagnostics.get_disk_storage_report)()
                report = dres.get("markdown", "")
                output_fn(report)
                add_to_session_history(line, report)
                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
                continue
            elif action == "unknown_slash":
                msg = f"Unknown command '{argv[0]}'. Type /help for available commands or /exit to quit."
                output_fn(colorize(msg, RED, color_enabled))
                continue
            elif action == "error":
                output_fn(colorize(argv[0], RED, color_enabled))
                continue
            elif action in ("canonical", "chat"):
                cmd_name = argv[0] if argv else ""
                exec_argv = list(argv)
                if cmd_name == "code" and "--out" not in exec_argv:
                    if "--" in exec_argv:
                        dash_idx = exec_argv.index("--")
                        exec_argv = (
                            exec_argv[:dash_idx]
                            + ["--out", "pai_output"]
                            + exec_argv[dash_idx:]
                        )
                    else:
                        exec_argv = exec_argv + ["--out", "pai_output"]

                if _term._active_model_override and "--model" not in exec_argv:
                    if cmd_name in ("chat", "code", "analyze", "docs", "forecast"):
                        if "--" in exec_argv:
                            dash_idx = exec_argv.index("--")
                            exec_argv = (
                                exec_argv[:dash_idx]
                                + ["--model", _term._active_model_override]
                                + exec_argv[dash_idx:]
                            )
                        else:
                            exec_argv = exec_argv + [
                                "--model",
                                _term._active_model_override,
                            ]

                if cmd_name == "chat" and _session_chat_turns:
                    os.environ["PAI_CHAT_HISTORY"] = json.dumps(
                        _session_chat_turns[-6:]
                    )
                else:
                    os.environ.pop("PAI_CHAT_HISTORY", None)

                if cmd_name == "chat":
                    chat_query = argv[-1] if len(argv) > 1 else line
                    matched_skills = find_matching_skills(chat_query)
                    if matched_skills:
                        skill_blocks = []
                        for s in matched_skills:
                            skill_blocks.append(
                                f"- Skill: {s.get('name')}\n  Description: {s.get('description')}\n  Guidance:\n{s.get('guidance')}"
                            )
                        os.environ["PAI_SKILL_HINTS"] = "\n\n".join(skill_blocks)
                        top_s = matched_skills[0]
                        _safe_console_emit(
                            output_fn,
                            colorize(
                                f"💡 Active Skill Applied: {top_s['name']} - {top_s['description']}",
                                CYAN,
                                color_enabled,
                            ),
                        )
                    else:
                        os.environ.pop("PAI_SKILL_HINTS", None)
                else:
                    os.environ.pop("PAI_SKILL_HINTS", None)

                if (
                    cmd_name == "chat"
                    and input_fn is input
                    and getattr(stream, "isatty", lambda: False)()
                    and sys.stdin.isatty()
                ):
                    try:
                        from research.service_manager import OllamaServiceManager

                        sm = OllamaServiceManager.get_instance()
                        if not sm.is_running(timeout=0.5):
                            ok_svc, msg_svc = sm.ensure_service_running()
                            if not ok_svc:
                                output_fn(
                                    colorize(f"Error: {msg_svc}", RED, color_enabled)
                                )
                                os.environ.pop("PAI_CHAT_HISTORY", None)
                                os.environ.pop("PAI_SKILL_HINTS", None)
                                cols, _ = get_terminal_dimensions()
                                sep_char = "─" if can_encode_blocks(stream) else "-"
                                output_fn(
                                    colorize(
                                        sep_char * min(cols, 80), DIM, color_enabled
                                    )
                                )
                                continue
                    except Exception:
                        _diagnostic_log.debug(
                            "Optional operation unavailable in run_interactive_shell"
                        )

                spinner = ThinkingSpinner(stream) if cmd_name == "chat" else None
                capture = CaptureStream(
                    stream, on_first_write=spinner.stop if spinner else None
                )

                class _SpinnerStopStderr:
                    def __init__(self, target, stop_fn):
                        self._target = target
                        self._stop_fn = stop_fn
                        self._stopped = False

                    def write(self, data: str) -> int:
                        if data and not self._stopped and self._stop_fn:
                            self._stopped = True
                            self._stop_fn()
                        return self._target.write(data)

                    def flush(self) -> None:
                        self._target.flush()

                    def __getattr__(self, name):
                        return getattr(self._target, name)

                stderr_proxy = _SpinnerStopStderr(
                    sys.stderr, spinner.stop if spinner else None
                )
                try:
                    if spinner:
                        spinner.start()
                    with (
                        contextlib.redirect_stdout(capture),
                        contextlib.redirect_stderr(stderr_proxy),
                    ):
                        execute_subcommand(exec_argv)
                except KeyboardInterrupt:
                    if spinner:
                        spinner.stop()
                    output_fn("\n[Operation cancelled by user]")
                except Exception as e:
                    if spinner:
                        spinner.stop()
                    output_fn(colorize(f"Error: {e}", RED, color_enabled))
                finally:
                    if spinner:
                        spinner.stop()
                    os.environ.pop("PAI_CHAT_HISTORY", None)
                    os.environ.pop("PAI_SKILL_HINTS", None)

                cmd_out = capture.getvalue()
                add_to_session_history(line, cmd_out)
                if cmd_name == "chat":
                    chat_prompt = argv[-1] if argv else line
                    _session_chat_turns.append({"role": "user", "content": chat_prompt})
                    if cmd_out and cmd_out.strip():
                        _session_chat_turns.append(
                            {"role": "assistant", "content": cmd_out.strip()}
                        )
                    if len(_session_chat_turns) > 12:
                        del _session_chat_turns[:-12]

                    # Grounding & Fact-Checking Engine Hook
                    if cmd_out and cmd_out.strip():
                        try:
                            from research.fact_checker import (
                                format_factcheck_report,
                                is_factcheck_enabled,
                                verify_text_claims,
                            )
                            from research.internet_service import (
                                is_internet_enabled,
                            )

                            if is_internet_enabled() and is_factcheck_enabled():
                                fc_claims = verify_text_claims(cmd_out)
                                if fc_claims:
                                    report_block = format_factcheck_report(fc_claims)
                                    output_fn(
                                        colorize(
                                            report_block,
                                            CYAN if color_enabled else "",
                                            color_enabled,
                                        )
                                    )
                        except Exception:
                            _diagnostic_log.debug(
                                "Optional operation unavailable in run_interactive_shell"
                            )

                    # Auto-save generated code if prompt asked to save it
                    if "```" in cmd_out:
                        lower_line = line.lower()
                        active_p = get_active_project_dir()
                        if (
                            active_p
                            and active_p.is_dir()
                            and any(
                                k in lower_line
                                for k in (
                                    "update",
                                    "save",
                                    "add",
                                    "change",
                                    "wenas",
                                    "hadanna",
                                    "project",
                                    "folder",
                                    "script",
                                    "code",
                                    "drone",
                                    "game",
                                    "fix",
                                    "bug",
                                    "improve",
                                    "make",
                                    "karanna",
                                )
                            )
                        ):
                            block_pattern = re.compile(
                                r"(?:(?:###|####)\s*(?:\d+\.\s*)?(?:File:?\s*)?([a-zA-Z0-9_\-\.]+)[^\n]*\r?\n)?```([a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:\r?\n```|\Z)"
                            )
                            for block_match in block_pattern.finditer(cmd_out):
                                target_fname = block_match.group(1)
                                lang_tag = (block_match.group(2) or "").lower()
                                block_code = block_match.group(3).strip()
                                if not target_fname:
                                    if (
                                        lang_tag in ("javascript", "js")
                                        and (active_p / "script.js").is_file()
                                    ):
                                        target_fname = "script.js"
                                    elif (
                                        lang_tag in ("html", "htm")
                                        and (active_p / "index.html").is_file()
                                    ):
                                        target_fname = "index.html"
                                    elif (
                                        lang_tag == "css"
                                        and (active_p / "style.css").is_file()
                                    ):
                                        target_fname = "style.css"
                                    elif (
                                        lang_tag in ("python", "py")
                                        and (active_p / "main.py").is_file()
                                    ):
                                        target_fname = "main.py"

                                if target_fname and len(block_code) > 20:
                                    target_file = active_p / Path(target_fname).name
                                    try:
                                        existing_t = (
                                            target_file.read_text(
                                                encoding="utf-8", errors="replace"
                                            )
                                            if target_file.is_file()
                                            else ""
                                        )
                                        if existing_t and _has_truncation_stub_marker(
                                            existing_t, block_code
                                        ):
                                            cand = target_file.with_name(
                                                target_file.name + ".candidate"
                                            )
                                            cand.write_text(
                                                block_code, encoding="utf-8"
                                            )
                                            output_fn(
                                                colorize(
                                                    f"[Skipped incomplete auto-sync for {target_file.name}; saved draft to {cand}]",
                                                    YELLOW,
                                                    color_enabled,
                                                )
                                            )
                                            continue
                                        syntax_err = _verify_generated_syntax(
                                            target_file, block_code
                                        )
                                        if syntax_err is not None:
                                            cand = target_file.with_name(
                                                target_file.name + ".candidate"
                                            )
                                            cand.write_text(
                                                block_code, encoding="utf-8"
                                            )
                                            output_fn(
                                                colorize(
                                                    f"[Skipped auto-sync due to {syntax_err}; saved candidate to {cand}]",
                                                    YELLOW,
                                                    color_enabled,
                                                )
                                            )
                                            continue
                                        if existing_t:
                                            bak = target_file.with_suffix(
                                                target_file.suffix + ".bak"
                                            )
                                            bak.write_text(existing_t, encoding="utf-8")
                                        target_file.write_text(
                                            block_code, encoding="utf-8"
                                        )
                                        output_fn(
                                            colorize(
                                                f"[Auto-synced updated code to {target_file}]",
                                                GREEN,
                                                color_enabled,
                                            )
                                        )
                                    except Exception:
                                        _diagnostic_log.debug(
                                            "Optional operation unavailable in run_interactive_shell"
                                        )

                        if any(
                            k in lower_line
                            for k in (
                                "and save it",
                                "save it in",
                                "save it to",
                                "save it on",
                                "save it into",
                                "save this in",
                                "save this to",
                                "save that in",
                                "save that to",
                                "save it on that folder",
                            )
                        ):
                            auto_target = None
                            if any(
                                k in lower_line
                                for k in ("that folder", "this folder", "the folder")
                            ):
                                for h_entry in reversed(get_session_history()):
                                    if (
                                        "[Successfully initialized new project in "
                                        in h_entry[2]
                                    ):
                                        m_p = re.search(
                                            r"\[Successfully initialized new project in ([^\]]+)\]",
                                            h_entry[2],
                                        )
                                        if m_p:
                                            auto_target = m_p.group(1).strip()
                                            break
                                if not auto_target:
                                    auto_target = "Downloads"
                            else:
                                if "downloads" in lower_line:
                                    auto_target = "Downloads"
                                elif "desktop" in lower_line:
                                    auto_target = "Desktop"
                                elif "documents" in lower_line:
                                    auto_target = "Documents"

                            if auto_target:
                                ok_s, msg_s = save_session_output_to_file(auto_target)
                                if ok_s:
                                    output_fn(
                                        colorize(f"[{msg_s}]", GREEN, color_enabled)
                                    )

                cols, _ = get_terminal_dimensions()
                sep_char = "─" if can_encode_blocks(stream) else "-"
                output_fn(colorize(sep_char * min(cols, 80), DIM, color_enabled))
    finally:
        set_terminal_title("", stream)
        os.environ.pop("PAI_SHELL_ACTIVE", None)
        os.environ.pop("PAI_ACTIVE_MODEL", None)
        os.environ.pop("PAI_SKILL_HINTS", None)
        _term._active_model_override = None
        clear_session_history()
        _session_chat_turns.clear()
        if pinned:
            cleanup_pinned_layout(stream)
        else:
            restore_windows_console_mode()
