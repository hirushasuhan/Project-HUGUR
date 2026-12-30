#!/usr/bin/env python3
"""Static cross-layer contract validator for compiled Win32 C# helpers.

Verifies parity between:
1. `research/desktop_control.py` and `desktop/bin/pai_ui_agent.cs`:
   - All 12 UIA/input subcommands dispatched in `Main`.
   - Per-subcommand positional argument counts and CLI flags (with an explicit
     allowlist for intentionally unused C# flags).
   - Expected JSON response envelope keys (`ok`, `error`, `failsafe`) and
     handler `"ok"` output coverage.
   - Exit codes (`0`, `1`, `2`) and absence of unguarded `int.Parse` calls.
2. `desktop/platform_ops.py` and `desktop/bin/pai_folder_picker.cs`:
   - Positional CLI argument parity (`title`, `outPath`, optional `initialPath`).
   - Exit code parity (`0`, `1`, `2`) in `_open_windows_folder_dialog`.
   - `.err` sidecar error file handling when the folder picker writes `outPath + ".err"`.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DESKTOP_CONTROL_PY = REPO_ROOT / "research" / "desktop_control.py"
DEFAULT_UI_AGENT_CS = REPO_ROOT / "desktop" / "bin" / "pai_ui_agent.cs"
DEFAULT_PLATFORM_OPS_PY = REPO_ROOT / "desktop" / "platform_ops.py"
DEFAULT_FOLDER_PICKER_CS = REPO_ROOT / "desktop" / "bin" / "pai_folder_picker.cs"
DEFAULT_HELPER_PROTOCOL_CS = REPO_ROOT / "desktop" / "bin" / "PaiHelperProtocol.cs"

# Documented allowlist of C# CLI flags intentionally retained in pai_ui_agent.cs
# even when not passed by research/desktop_control.py.
ALLOWED_UNUSED_UIA_FLAGS: dict[str, str] = {
    "--max-depth": (
        "Optional UIA tree traversal depth override accepted by CmdState for "
        "manual or diagnostic CLI invocations."
    ),
    "--no-failsafe": (
        "Optional failsafe bypass flag accepted in Main for non-interactive "
        "smoke tests and diagnostic CLI invocations."
    ),
    "--out": (
        "Optional PNG file output path accepted by CmdScreenshot when saving "
        "directly to disk instead of returning base64 JSON."
    ),
}

REQUIRED_UI_AGENT_EXIT_CODES: frozenset[int] = frozenset({0, 1, 2})


@dataclasses.dataclass(frozen=True)
class CSharpUiCommandSpec:
    name: str
    handler: str
    min_positional_args: int
    flags: frozenset[str]
    emits_ok: bool
    delegates_to: frozenset[str]
    exit_codes: frozenset[int]


@dataclasses.dataclass(frozen=True)
class CSharpUiAgentContract:
    commands: dict[str, CSharpUiCommandSpec]
    global_flags: frozenset[str]
    emitted_json_keys: frozenset[str]
    exit_codes: frozenset[int]
    unguarded_int_parse_count: int

    @property
    def all_flags(self) -> frozenset[str]:
        flags: set[str] = set(self.global_flags)
        for spec in self.commands.values():
            flags.update(spec.flags)
        return frozenset(flags)


@dataclasses.dataclass(frozen=True)
class PythonUiAgentCall:
    method_name: str
    line_number: int
    subcommand: str
    positional_count: int
    flags: frozenset[str]


@dataclasses.dataclass(frozen=True)
class PythonUiAgentUsage:
    calls: tuple[PythonUiAgentCall, ...]
    expected_json_keys: frozenset[str]

    @property
    def all_flags(self) -> frozenset[str]:
        flags: set[str] = set()
        for call in self.calls:
            flags.update(call.flags)
        return frozenset(flags)


@dataclasses.dataclass(frozen=True)
class CSharpFolderPickerContract:
    positional_indices: frozenset[int]
    exit_codes: frozenset[int]
    writes_err_sidecar: bool

    @property
    def max_positional_args(self) -> int:
        return (max(self.positional_indices) + 1) if self.positional_indices else 0


@dataclasses.dataclass(frozen=True)
class PythonFolderPickerUsage:
    min_positional_args: int
    max_positional_args: int
    handled_exit_codes: frozenset[int]
    handles_err_sidecar: bool


def _strip_csharp_comments(text: str) -> str:
    """Remove // and /* ... */ comments while preserving C# string literals."""
    token_re = re.compile(
        r'@"(?:""|[^"])*"|"(?:\\.|[^"\\])*"|/\*.*?\*/|//[^\n]*',
        flags=re.DOTALL,
    )

    def _replace(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok.startswith('"') or tok.startswith('@"'):
            return tok
        return ""

    return token_re.sub(_replace, text)


def _find_matching_delimiter(
    text: str, open_idx: int, open_ch: str, close_ch: str
) -> int:
    """Return index of matching closing delimiter or -1 if unmatched."""
    depth = 0
    in_str: str | None = None
    escape = False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if in_str is not None:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'"):
            in_str = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _extract_csharp_method_bodies(cleaned: str) -> dict[str, str]:
    """Extract static int method bodies (Main and Cmd*) from cleaned C# source."""
    bodies: dict[str, str] = {}
    method_re = re.compile(
        r"\b(?:public|private|internal)\s+static\s+int\s+"
        r"(?P<name>Main|Cmd[A-Za-z0-9_]*)\s*\([^)]*\)\s*\{"
    )
    for match in method_re.finditer(cleaned):
        open_brace = match.end() - 1
        close_brace = _find_matching_delimiter(cleaned, open_brace, "{", "}")
        if close_brace == -1:
            continue
        bodies[match.group("name")] = cleaned[open_brace + 1 : close_brace]
    return bodies


def _extract_all_static_csharp_method_bodies(cleaned: str) -> dict[str, str]:
    """Extract all static method bodies from cleaned C# source."""
    bodies: dict[str, str] = {}
    method_re = re.compile(
        r"\b(?:public|private|internal)\s+static\s+[A-Za-z0-9_<>\[\], ?]+\s+"
        r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)\s*\{"
    )
    for match in method_re.finditer(cleaned):
        open_brace = match.end() - 1
        close_brace = _find_matching_delimiter(cleaned, open_brace, "{", "}")
        if close_brace == -1:
            continue
        bodies[match.group("name")] = cleaned[open_brace + 1 : close_brace]
    return bodies


def _extract_json_keys(csharp_snippet: str) -> set[str]:
    """Extract emitted JSON object keys from escaped literals and JsonObjectBuilder calls."""
    keys = set(re.findall(r'\\"([A-Za-z_][A-Za-z0-9_]*)\\"\s*:', csharp_snippet))
    keys.update(
        re.findall(
            r'\.Add(?:String|Int|Long|UInt|Bool|RawJson)\s*\(\s*"([A-Za-z_][A-Za-z0-9_]*)"',
            csharp_snippet,
        )
    )
    return keys


def _extract_cli_flags(csharp_snippet: str) -> set[str]:
    """Extract CLI --flag names parsed via GetArg/GetIntArg or PaiArgParser helpers."""
    flags = set(
        re.findall(
            r'\bGet(?:Int)?Arg\s*\(\s*args\s*,\s*"(--[a-z0-9-]+)"', csharp_snippet
        )
    )
    flags.update(
        re.findall(
            r'\bGet(?:Int)?Flag(?:Value|OrDefault)\s*\(\s*args\s*,\s*"(--[a-z0-9-]+)"',
            csharp_snippet,
        )
    )
    return flags


def extract_ui_agent_cs(
    cs_source: str, protocol_source: str = ""
) -> CSharpUiAgentContract:
    """Extract subcommands, flags, JSON keys, exit codes, and int.Parse usage from pai_ui_agent.cs."""
    cleaned = _strip_csharp_comments(cs_source)
    protocol_cleaned = (
        _strip_csharp_comments(protocol_source) if protocol_source else ""
    )
    methods = _extract_csharp_method_bodies(cleaned)
    protocol_methods = (
        _extract_all_static_csharp_method_bodies(protocol_cleaned)
        if protocol_cleaned
        else {}
    )
    main_body = methods.get("Main", "")

    global_flags = frozenset(
        re.findall(r'args\[[^\]]+\]\s*==\s*"(--[a-z0-9-]+)"', main_body)
        + re.findall(
            r'string\.Equals\s*\(\s*args\[[^\]]+\]\s*,\s*"(--[a-z0-9-]+)"',
            main_body,
        )
    )

    dispatch_re = re.compile(
        r'if\s*\(\s*cmd\s*==\s*"([a-z0-9_]+)"\s*\)\s*(?:\{\s*)?'
        r"return\s+(Cmd[A-Za-z0-9_]+)\s*\(\s*args\s*\)\s*;"
    )
    dispatched: list[tuple[str, str]] = dispatch_re.findall(main_body)

    exit_codes: set[int] = {
        int(code) for code in re.findall(r"\breturn\s+(\d+)\s*;", main_body)
    }

    commands: dict[str, CSharpUiCommandSpec] = {}
    for cmd_name, handler_name in dispatched:
        body = methods.get(handler_name, "")
        expanded_body = body
        for helper_name in re.findall(
            r"\bPaiArgParser\.([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*args\b", body
        ):
            if helper_name in protocol_methods:
                expanded_body += "\n" + protocol_methods[helper_name]

        len_matches = [
            int(n) for n in re.findall(r"\bargs\.Length\s*<\s*(\d+)", expanded_body)
        ]
        min_pos = max((n - 1 for n in len_matches), default=0)
        flags = frozenset(_extract_cli_flags(expanded_body))
        handler_exit_codes = frozenset(
            int(code) for code in re.findall(r"\breturn\s+(\d+)\s*;", body)
        )
        exit_codes.update(handler_exit_codes)
        emits_ok = bool(
            re.search(r'\\"ok\\"\s*:\s*true', body)
            or re.search(r'\.AddBool\s*\(\s*"ok"\s*,\s*true\s*\)', body)
        )
        delegates = frozenset(re.findall(r"\breturn\s+(Cmd[A-Za-z0-9_]+)\s*\(", body))
        commands[cmd_name] = CSharpUiCommandSpec(
            name=cmd_name,
            handler=handler_name,
            min_positional_args=min_pos,
            flags=flags,
            emits_ok=emits_ok,
            delegates_to=delegates,
            exit_codes=handler_exit_codes,
        )

    json_sources = [cleaned]
    for helper_name in set(
        re.findall(r"\bPaiJson\.([A-Za-z_][A-Za-z0-9_]*)\s*\(", cleaned)
    ):
        if helper_name in protocol_methods:
            json_sources.append(protocol_methods[helper_name])
    emitted_json_keys = frozenset(_extract_json_keys("\n".join(json_sources)))
    unguarded_int_parse_count = len(re.findall(r"\bint\.Parse\s*\(", cleaned)) + len(
        re.findall(r"\bint\.Parse\s*\(", protocol_cleaned)
    )

    return CSharpUiAgentContract(
        commands=commands,
        global_flags=global_flags,
        emitted_json_keys=emitted_json_keys,
        exit_codes=frozenset(exit_codes),
        unguarded_int_parse_count=unguarded_int_parse_count,
    )


def _str_const(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _parse_cli_arg_elements(
    elements: list[ast.expr],
) -> tuple[str | None, int, set[str]]:
    """Parse a Python CLI argument list into (subcommand, positional_count, flags)."""
    if not elements:
        return None, 0, set()
    subcommand = _str_const(elements[0])
    if not subcommand:
        return None, 0, set()

    positional_count = 0
    flags: set[str] = set()
    seen_flag = False
    idx = 1
    while idx < len(elements):
        sval = _str_const(elements[idx])
        if sval is not None and sval.startswith("--"):
            flags.add(sval)
            seen_flag = True
            idx += 2  # Skip flag value
            continue
        if not seen_flag:
            positional_count += 1
        idx += 1
    return subcommand, positional_count, flags


def _collect_local_list_elements(
    func_node: ast.FunctionDef, var_name: str
) -> tuple[list[ast.expr], list[ast.expr]]:
    """Collect base elements assigned to `var_name = [...]` and extended elements."""
    base_elements: list[ast.expr] = []
    extra_elements: list[ast.expr] = []

    for node in ast.walk(func_node):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == var_name
                    and isinstance(node.value, ast.List)
                ):
                    base_elements = list(node.value.elts)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == var_name
        ):
            if (
                node.func.attr == "extend"
                and node.args
                and isinstance(node.args[0], ast.List)
            ):
                extra_elements.extend(node.args[0].elts)
            elif node.func.attr == "append" and node.args:
                extra_elements.append(node.args[0])

    return base_elements, extra_elements


def extract_desktop_control_py(
    py_source: str, file_name: str = "desktop_control.py"
) -> PythonUiAgentUsage:
    """Extract `_run_helper` invocations and expected JSON keys from research/desktop_control.py."""
    tree = ast.parse(py_source, filename=file_name)
    calls: list[PythonUiAgentCall] = []
    expected_json_keys: set[str] = set()

    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue

        if node.name == "_run_helper":
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "get"
                    and isinstance(sub.func.value, ast.Name)
                    and sub.func.value.id == "data"
                    and sub.args
                ):
                    key = _str_const(sub.args[0])
                    if key:
                        expected_json_keys.add(key)
            continue

        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == "_run_helper"
                and sub.args
            ):
                first_arg = sub.args[0]
                if isinstance(first_arg, ast.List):
                    subcmd, pos_count, flags = _parse_cli_arg_elements(
                        list(first_arg.elts)
                    )
                elif isinstance(first_arg, ast.Name):
                    base_elts, extra_elts = _collect_local_list_elements(
                        node, first_arg.id
                    )
                    subcmd, pos_count, flags = _parse_cli_arg_elements(base_elts)
                    # Extra elements appended/extended conditionally (e.g. --hwnd)
                    _, _, extra_flags = _parse_cli_arg_elements(
                        [ast.Constant(value=subcmd or "")] + extra_elts
                    )
                    flags.update(extra_flags)
                else:
                    subcmd, pos_count, flags = None, 0, set()

                if subcmd:
                    calls.append(
                        PythonUiAgentCall(
                            method_name=node.name,
                            line_number=sub.lineno,
                            subcommand=subcmd,
                            positional_count=pos_count,
                            flags=frozenset(flags),
                        )
                    )

    return PythonUiAgentUsage(
        calls=tuple(calls),
        expected_json_keys=frozenset(expected_json_keys),
    )


def extract_folder_picker_cs(
    cs_source: str, protocol_source: str = ""
) -> CSharpFolderPickerContract:
    """Extract positional args, exit codes, and .err sidecar behavior from pai_folder_picker.cs."""
    cleaned = _strip_csharp_comments(cs_source)
    protocol_cleaned = (
        _strip_csharp_comments(protocol_source) if protocol_source else ""
    )
    methods = _extract_csharp_method_bodies(cleaned)
    local_helpers = _extract_all_static_csharp_method_bodies(cleaned)
    protocol_methods = (
        _extract_all_static_csharp_method_bodies(protocol_cleaned)
        if protocol_cleaned
        else {}
    )
    main_body = methods.get("Main", "")

    arg_body = main_body
    for helper_name in re.findall(
        r"\bPaiArgParser\.([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*args\b", main_body
    ):
        if helper_name in protocol_methods:
            arg_body += "\n" + protocol_methods[helper_name]

    sidecar_body = main_body
    for helper_name, helper_body in local_helpers.items():
        if helper_name != "Main" and re.search(
            rf"\b{re.escape(helper_name)}\s*\(", main_body
        ):
            sidecar_body += "\n" + helper_body

    positional_indices = frozenset(
        int(idx) for idx in re.findall(r"\b(?:safeA|a)rgs\[(\d+)\]", arg_body)
    )
    exit_codes = frozenset(
        int(code) for code in re.findall(r"\breturn\s+(\d+)\s*;", main_body)
    )
    writes_err_sidecar = bool(re.search(r'\+\s*"\.err"', sidecar_body))

    return CSharpFolderPickerContract(
        positional_indices=positional_indices,
        exit_codes=exit_codes,
        writes_err_sidecar=writes_err_sidecar,
    )


def extract_platform_ops_py(
    py_source: str, file_name: str = "platform_ops.py"
) -> PythonFolderPickerUsage:
    """Extract Win32 folder picker invocation contract from desktop/platform_ops.py."""
    tree = ast.parse(py_source, filename=file_name)
    min_pos = 0
    max_pos = 0
    handled_codes: set[int] = set()
    handles_err_sidecar = False

    target_func: ast.FunctionDef | None = None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.FunctionDef)
            and node.name == "_open_windows_folder_dialog"
        ):
            target_func = node
            break

    if target_func is None:
        return PythonFolderPickerUsage(
            min_positional_args=0,
            max_positional_args=0,
            handled_exit_codes=frozenset(),
            handles_err_sidecar=False,
        )

    # Locate the primary Win32 picker `if picker_exe ...:` block
    picker_block: ast.If | None = None
    for node in ast.walk(target_func):
        if isinstance(node, ast.If):
            names = {n.id for n in ast.walk(node.test) if isinstance(n, ast.Name)}
            if "picker_exe" in names:
                picker_block = node
                break

    scan_root: ast.AST = picker_block if picker_block is not None else target_func

    extra_appends = 0
    for node in ast.walk(scan_root):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "cmd"
                    and isinstance(node.value, ast.List)
                    and node.value.elts
                    and isinstance(node.value.elts[0], ast.Name)
                    and node.value.elts[0].id == "picker_exe"
                ):
                    min_pos = len(node.value.elts) - 1
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "cmd"
            and node.func.attr == "append"
        ):
            extra_appends += 1
        elif isinstance(node, ast.Compare):
            if (
                isinstance(node.left, ast.Attribute)
                and isinstance(node.left.value, ast.Name)
                and node.left.value.id == "proc"
                and node.left.attr == "returncode"
                and len(node.ops) == 1
                and isinstance(node.ops[0], ast.Eq)
                and len(node.comparators) == 1
                and isinstance(node.comparators[0], ast.Constant)
                and isinstance(node.comparators[0].value, int)
            ):
                handled_codes.add(node.comparators[0].value)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value == ".err" or node.value.endswith(".err"):
                handles_err_sidecar = True

    max_pos = min_pos + extra_appends
    return PythonFolderPickerUsage(
        min_positional_args=min_pos,
        max_positional_args=max_pos,
        handled_exit_codes=frozenset(handled_codes),
        handles_err_sidecar=handles_err_sidecar,
    )


def validate_csharp_helpers(
    desktop_control_py: Path = DEFAULT_DESKTOP_CONTROL_PY,
    ui_agent_cs: Path = DEFAULT_UI_AGENT_CS,
    platform_ops_py: Path = DEFAULT_PLATFORM_OPS_PY,
    folder_picker_cs: Path = DEFAULT_FOLDER_PICKER_CS,
    allowed_unused_uia_flags: dict[str, str] | None = None,
    protocol_cs: Path | None = None,
) -> tuple[list[str], dict[str, int]]:
    """Validate Python <-> C# helper contracts across UIA agent and folder picker.

    Returns (errors, summary_stats).
    """
    errors: list[str] = []
    unused_flag_allowlist = (
        ALLOWED_UNUSED_UIA_FLAGS
        if allowed_unused_uia_flags is None
        else allowed_unused_uia_flags
    )

    required_files = [
        ("desktop_control.py", desktop_control_py),
        ("pai_ui_agent.cs", ui_agent_cs),
        ("platform_ops.py", platform_ops_py),
        ("pai_folder_picker.cs", folder_picker_cs),
    ]
    missing = False
    for label, path in required_files:
        if not path.is_file():
            errors.append(f"Missing required file ({label}): {path}")
            missing = True
    if missing:
        return errors, {}

    resolved_protocol_cs = (
        protocol_cs
        if protocol_cs is not None
        else ui_agent_cs.parent / DEFAULT_HELPER_PROTOCOL_CS.name
    )
    protocol_source = (
        resolved_protocol_cs.read_text(encoding="utf-8")
        if resolved_protocol_cs.is_file()
        else ""
    )

    cs_ui = extract_ui_agent_cs(
        ui_agent_cs.read_text(encoding="utf-8"), protocol_source=protocol_source
    )
    py_ui = extract_desktop_control_py(
        desktop_control_py.read_text(encoding="utf-8"), desktop_control_py.name
    )
    cs_fp = extract_folder_picker_cs(
        folder_picker_cs.read_text(encoding="utf-8"), protocol_source=protocol_source
    )
    py_fp = extract_platform_ops_py(
        platform_ops_py.read_text(encoding="utf-8"), platform_ops_py.name
    )

    # 1. UIA Agent subcommand, positional arg, and flag parity
    if not cs_ui.commands:
        errors.append(f"No UIA subcommands extracted from {ui_agent_cs}")
    if not py_ui.calls:
        errors.append(
            f"No _run_helper UIA invocations extracted from {desktop_control_py}"
        )

    called_subcommands: set[str] = set()
    handler_to_spec = {spec.handler: spec for spec in cs_ui.commands.values()}

    for call in py_ui.calls:
        if call.subcommand not in cs_ui.commands:
            errors.append(
                f"{desktop_control_py.name}:{call.line_number} ({call.method_name}) "
                f"invokes unknown UIA subcommand '{call.subcommand}'"
            )
            continue

        called_subcommands.add(call.subcommand)
        spec = cs_ui.commands[call.subcommand]

        if call.positional_count != spec.min_positional_args:
            errors.append(
                f"{desktop_control_py.name}:{call.line_number} ({call.method_name}) "
                f"passes {call.positional_count} positional arg(s) to '{call.subcommand}', "
                f"but {spec.handler} expects {spec.min_positional_args}"
            )

        accepted_flags = spec.flags | cs_ui.global_flags
        unknown_flags = call.flags - accepted_flags
        if unknown_flags:
            errors.append(
                f"{desktop_control_py.name}:{call.line_number} ({call.method_name}) "
                f"passes unsupported flag(s) {', '.join(sorted(unknown_flags))} "
                f"to '{call.subcommand}' (accepted: "
                f"{', '.join(sorted(accepted_flags)) or '<none>'})"
            )

    for cmd_name in sorted(cs_ui.commands):
        if cmd_name not in called_subcommands:
            errors.append(
                f"UIA subcommand '{cmd_name}' is dispatched in {ui_agent_cs.name} "
                f"but never invoked by {desktop_control_py.name}"
            )

    # Global C# flag coverage + allowlist hygiene
    used_flags = py_ui.all_flags
    for flag in sorted(cs_ui.all_flags):
        if flag not in used_flags and flag not in unused_flag_allowlist:
            errors.append(
                f"CLI flag '{flag}' is parsed in {ui_agent_cs.name} but never passed "
                f"by {desktop_control_py.name} and is not in ALLOWED_UNUSED_UIA_FLAGS"
            )

    for allowlisted in sorted(unused_flag_allowlist):
        if allowlisted not in cs_ui.all_flags:
            errors.append(
                f"ALLOWED_UNUSED_UIA_FLAGS entry '{allowlisted}' is not parsed in "
                f"{ui_agent_cs.name}"
            )

    # 2. UIA Agent JSON envelope keys & handler ok emission
    if not py_ui.expected_json_keys:
        errors.append(
            f"No expected JSON keys extracted from _run_helper in {desktop_control_py.name}"
        )
    missing_json_keys = py_ui.expected_json_keys - cs_ui.emitted_json_keys
    if missing_json_keys:
        errors.append(
            f"{desktop_control_py.name}:_run_helper expects JSON key(s) "
            f"{', '.join(sorted(missing_json_keys))} not emitted by {ui_agent_cs.name}"
        )

    for cmd_name, spec in sorted(cs_ui.commands.items()):
        delegates_emit_ok = any(
            handler_to_spec[h].emits_ok
            for h in spec.delegates_to
            if h in handler_to_spec
        )
        if not spec.emits_ok and not delegates_emit_ok:
            errors.append(
                f"{ui_agent_cs.name}:{spec.handler} (subcommand '{cmd_name}') "
                "does not emit '\"ok\":true' or delegate to a handler that does"
            )

    # 3. UIA Agent exit codes & guarded integer parsing
    missing_ui_codes = REQUIRED_UI_AGENT_EXIT_CODES - cs_ui.exit_codes
    if missing_ui_codes:
        errors.append(
            f"{ui_agent_cs.name} is missing expected exit code(s): "
            f"{', '.join(str(c) for c in sorted(missing_ui_codes))}"
        )

    if cs_ui.unguarded_int_parse_count > 0:
        errors.append(
            f"{ui_agent_cs.name} contains {cs_ui.unguarded_int_parse_count} "
            "unguarded int.Parse(...) call(s); use int.TryParse with PrintError and return 1"
        )

    # 4. Folder Picker positional arg, exit code, and .err sidecar parity
    if cs_fp.max_positional_args == 0:
        errors.append(f"No positional args extracted from {folder_picker_cs.name}")
    elif py_fp.max_positional_args != cs_fp.max_positional_args:
        errors.append(
            f"{platform_ops_py.name}:_open_windows_folder_dialog passes up to "
            f"{py_fp.max_positional_args} positional arg(s), but "
            f"{folder_picker_cs.name} reads {cs_fp.max_positional_args}"
        )
    elif py_fp.min_positional_args < 2:
        errors.append(
            f"{platform_ops_py.name}:_open_windows_folder_dialog must pass at least "
            f"2 positional args (title, out_txt), found {py_fp.min_positional_args}"
        )

    if not cs_fp.exit_codes:
        errors.append(f"No exit codes extracted from {folder_picker_cs.name}")
    else:
        unhandled_fp_codes = cs_fp.exit_codes - py_fp.handled_exit_codes
        if unhandled_fp_codes:
            errors.append(
                f"{folder_picker_cs.name} returns exit code(s) "
                f"{', '.join(str(c) for c in sorted(unhandled_fp_codes))} not handled "
                f"by {platform_ops_py.name}:_open_windows_folder_dialog"
            )
        extra_fp_codes = py_fp.handled_exit_codes - cs_fp.exit_codes
        if extra_fp_codes:
            errors.append(
                f"{platform_ops_py.name}:_open_windows_folder_dialog handles exit code(s) "
                f"{', '.join(str(c) for c in sorted(extra_fp_codes))} not returned "
                f"by {folder_picker_cs.name}"
            )

    if cs_fp.writes_err_sidecar and not py_fp.handles_err_sidecar:
        errors.append(
            f"{folder_picker_cs.name} writes an outPath + '.err' sidecar file, "
            f"but {platform_ops_py.name}:_open_windows_folder_dialog does not handle '.err'"
        )

    stats = {
        "uia_subcommands": len(cs_ui.commands),
        "uia_python_calls": len(py_ui.calls),
        "uia_flags_used": len(used_flags),
        "uia_flags_allowlisted": len(
            [
                f
                for f in unused_flag_allowlist
                if f in cs_ui.all_flags and f not in used_flags
            ]
        ),
        "uia_json_keys_checked": len(py_ui.expected_json_keys),
        "folder_picker_args": cs_fp.max_positional_args,
        "folder_picker_exit_codes": len(cs_fp.exit_codes),
    }
    return errors, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate static Python <-> C# helper contracts for pai_ui_agent and pai_folder_picker."
    )
    parser.add_argument(
        "--desktop-control-py", type=Path, default=DEFAULT_DESKTOP_CONTROL_PY
    )
    parser.add_argument("--ui-agent-cs", type=Path, default=DEFAULT_UI_AGENT_CS)
    parser.add_argument("--platform-ops-py", type=Path, default=DEFAULT_PLATFORM_OPS_PY)
    parser.add_argument(
        "--folder-picker-cs", type=Path, default=DEFAULT_FOLDER_PICKER_CS
    )
    args = parser.parse_args(argv)

    errors, stats = validate_csharp_helpers(
        desktop_control_py=args.desktop_control_py,
        ui_agent_cs=args.ui_agent_cs,
        platform_ops_py=args.platform_ops_py,
        folder_picker_cs=args.folder_picker_cs,
    )

    if errors:
        for err in errors:
            print(f"::error::{err}", file=sys.stderr)
        print(
            f"C# helper contract validation FAILED with {len(errors)} error(s).",
            file=sys.stderr,
        )
        return 1

    print(
        "C# helper contract validation passed "
        f"({stats['uia_subcommands']} UIA subcommand(s), "
        f"{stats['uia_python_calls']} Python call site(s), "
        f"{stats['uia_flags_used']} used flag(s), "
        f"{stats['uia_flags_allowlisted']} allowlisted unused flag(s), "
        f"{stats['uia_json_keys_checked']} JSON envelope key(s), "
        f"{stats['folder_picker_args']} folder picker arg(s), "
        f"{stats['folder_picker_exit_codes']} folder picker exit code(s))."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
