#!/usr/bin/env python3
"""Static cross-layer IPC contract validator for the Tauri 2.0 desktop shell.

Verifies parity between:
1. Rust `#[tauri::command]` definitions and `tauri::generate_handler![...]`
   registrations in `desktop/src-tauri/src/main.rs` (including snake_case to
   Tauri camelCase wire-key mapping).
2. Frontend `invokeTauri(...)` call sites in `desktop/ui/app.js` and
   `desktop/ui/splash.js`.
3. Emitted Rust events (`hugur://window-hidden`, `hugur://window-shown`,
   `hugur-startup-progress`) and their JSON payload keys against frontend
   event listeners and payload property accesses.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_TAURI_SRC_DIR = REPO_ROOT / "desktop" / "src-tauri" / "src"
DEFAULT_MAIN_RS = DEFAULT_TAURI_SRC_DIR / "main.rs"
DEFAULT_UI_DIR = REPO_ROOT / "desktop" / "ui"
DEFAULT_APP_JS = DEFAULT_UI_DIR / "app.js"
DEFAULT_SPLASH_JS = DEFAULT_UI_DIR / "splash.js"

EXCLUDED_UI_SUBDIRS: tuple[tuple[str, ...], ...] = (
    ("assets", "vendor"),
    ("assets", "openui"),
)


def _is_excluded_ui_js(path: Path, ui_dir: Path) -> bool:
    try:
        rel_parts = path.relative_to(ui_dir).parts
    except ValueError:
        return False
    return any(rel_parts[: len(prefix)] == prefix for prefix in EXCLUDED_UI_SUBDIRS)


def _resolve_rust_sources(
    main_rs_path: Path | None,
) -> tuple[list[Path], str, str | None]:
    """Resolve Rust source path(s) to scan.

    - If `main_rs_path` is None, scans all `.rs` files under `DEFAULT_TAURI_SRC_DIR`.
    - If `main_rs_path` is a directory, scans all `.rs` files recursively under it.
    - If `main_rs_path` is a file, scans only that file (backward-compatible single-file mode).
    """
    target = DEFAULT_TAURI_SRC_DIR if main_rs_path is None else main_rs_path
    if target.is_dir():
        paths = sorted(target.rglob("*.rs"))
        if not paths:
            return [], str(target), f"No Rust source files found under: {target}"
        return paths, str(target), None
    if target.is_file():
        return [target], target.name, None
    return [], str(target), f"Missing Rust Tauri entrypoint: {target}"


def _default_js_paths(
    app_js: Path = DEFAULT_APP_JS,
    splash_js: Path = DEFAULT_SPLASH_JS,
) -> tuple[Path, ...]:
    ui_dir = app_js.parent
    discovered: list[Path] = []
    seen: set[Path] = set()
    if ui_dir.is_dir():
        for js_file in sorted(ui_dir.rglob("*.js")):
            if _is_excluded_ui_js(js_file, ui_dir):
                continue
            if js_file not in seen:
                seen.add(js_file)
                discovered.append(js_file)
    for explicit in (app_js, splash_js):
        if explicit not in seen:
            seen.add(explicit)
            discovered.append(explicit)
    return tuple(discovered)


def _resolve_display_root(js_paths: tuple[Path, ...]) -> Path:
    resolved_default = DEFAULT_UI_DIR.resolve()
    resolved_paths = [p.resolve() for p in js_paths]
    if resolved_paths and all(
        p == resolved_default or resolved_default in p.parents for p in resolved_paths
    ):
        return resolved_default
    if resolved_paths:
        try:
            return Path(os.path.commonpath([str(p.parent) for p in resolved_paths]))
        except ValueError:
            pass
    return resolved_default


def _format_js_display_name(js_path: Path, ui_root: Path) -> str:
    try:
        return js_path.resolve().relative_to(ui_root).as_posix()
    except ValueError:
        return js_path.name


# Tauri-injected command parameters that are supplied by the runtime rather than
# serialized over the JS -> Rust IPC wire.
TAURI_INJECTED_TYPE_MARKERS: tuple[str, ...] = (
    "tauri::State",
    "tauri::Window",
    "tauri::WebviewWindow",
    "tauri::AppHandle",
    "tauri::Webview",
    "tauri::ipc::Channel",
    "State<",
    "Window",
    "WebviewWindow",
    "AppHandle",
)

# Documented allowlist of registered Tauri commands intentionally retained as
# public IPC surface even when not called directly by the stock UI scripts.
ALLOWED_UNUSED_COMMANDS: dict[str, str] = {
    "get_engine_status": (
        "Retained as a public diagnostic IPC command "
        "(verified by research/tests/test_dead_helper_cleanup.py::"
        "test_retained_public_tauri_command_get_engine_status_registered)."
    ),
}

# Expected structured JSON return payload keys for Tauri commands that return
# structured objects over IPC.
EXPECTED_COMMAND_RETURN_KEYS: dict[str, frozenset[str]] = {
    "get_bridge_config": frozenset({"port", "token"}),
    "get_engine_status": frozenset({"status", "version", "framework", "loopback"}),
}


@dataclasses.dataclass(frozen=True)
class RustCommandParam:
    rust_name: str
    wire_name: str
    rust_type: str
    optional: bool


@dataclasses.dataclass(frozen=True)
class RustCommandSpec:
    name: str
    params: tuple[RustCommandParam, ...]

    @property
    def all_wire_keys(self) -> frozenset[str]:
        return frozenset(p.wire_name for p in self.params)

    @property
    def required_wire_keys(self) -> frozenset[str]:
        return frozenset(p.wire_name for p in self.params if not p.optional)


@dataclasses.dataclass(frozen=True)
class JsInvokeCall:
    file_name: str
    line_number: int
    command: str
    arg_keys: tuple[str, ...] | None  # None when called with no args object
    has_dynamic_args: bool = False


@dataclasses.dataclass(frozen=True)
class JsEventListener:
    file_name: str
    line_number: int
    event_name: str
    payload_keys: frozenset[str]


def snake_to_camel(name: str) -> str:
    """Convert a Rust snake_case parameter name to Tauri's camelCase wire key."""
    parts = [p for p in name.split("_") if p]
    if not parts:
        return name
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def _strip_rust_comments(text: str) -> str:
    """Remove // line comments and /* ... */ block comments while preserving string literals."""
    token_re = re.compile(
        r'"(?:\\.|[^"\\])*"|/\*.*?\*/|//[^\n]*',
        flags=re.DOTALL,
    )

    def _replace(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok.startswith('"'):
            return tok
        return ""

    return token_re.sub(_replace, text)


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split a string on `sep` while ignoring nested (), [], {}, <>, and strings."""
    parts: list[str] = []
    buf: list[str] = []
    depth_paren = 0
    depth_bracket = 0
    depth_brace = 0
    depth_angle = 0
    in_str: str | None = None
    escape = False

    for ch in text:
        if in_str is not None:
            buf.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == in_str:
                in_str = None
            continue

        if ch in ('"', "'", "`"):
            in_str = ch
            buf.append(ch)
        elif ch == "(":
            depth_paren += 1
            buf.append(ch)
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
            buf.append(ch)
        elif ch == "[":
            depth_bracket += 1
            buf.append(ch)
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
            buf.append(ch)
        elif ch == "{":
            depth_brace += 1
            buf.append(ch)
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
            buf.append(ch)
        elif ch == "<":
            depth_angle += 1
            buf.append(ch)
        elif ch == ">":
            depth_angle = max(0, depth_angle - 1)
            buf.append(ch)
        elif (
            ch == sep
            and depth_paren == 0
            and depth_bracket == 0
            and depth_brace == 0
            and depth_angle == 0
        ):
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
        else:
            buf.append(ch)

    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _is_tauri_injected_type(rust_type: str) -> bool:
    compact = re.sub(r"\s+", "", rust_type)
    for marker in TAURI_INJECTED_TYPE_MARKERS:
        if marker in compact:
            return True
    return False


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
        if ch in ('"', "'", "`"):
            in_str = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def extract_rust_commands(
    rust_source: str,
) -> tuple[dict[str, RustCommandSpec], list[str]]:
    """Extract `#[tauri::command]` specs and `tauri::generate_handler![]` entries."""
    cleaned = _strip_rust_comments(rust_source)
    commands: dict[str, RustCommandSpec] = {}

    cmd_re = re.compile(
        r"#\[tauri::command(?:\((?P<attr>[^)]*)\))?\]\s*"
        r"(?:pub(?:\([^)]*\))?\s+)?"
        r"(?:async\s+)?fn\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(",
        re.MULTILINE,
    )

    for match in cmd_re.finditer(cleaned):
        name = match.group("name")
        attr = match.group("attr") or ""
        rename_snake = (
            'rename_all = "snake_case"' in attr or 'rename_all="snake_case"' in attr
        )
        open_paren = match.end() - 1
        close_paren = _find_matching_delimiter(cleaned, open_paren, "(", ")")
        if close_paren == -1:
            continue
        params_raw = cleaned[open_paren + 1 : close_paren]
        params: list[RustCommandParam] = []
        for raw_param in _split_top_level(params_raw, ","):
            if ":" not in raw_param:
                continue
            p_name, p_type = raw_param.split(":", 1)
            p_name = re.sub(r"^mut\s+", "", p_name.strip())
            p_type = p_type.strip()
            if _is_tauri_injected_type(p_type):
                continue
            wire_name = p_name if rename_snake else snake_to_camel(p_name)
            is_opt = p_type.startswith("Option<") or p_type.startswith(
                "std::option::Option<"
            )
            params.append(
                RustCommandParam(
                    rust_name=p_name,
                    wire_name=wire_name,
                    rust_type=p_type,
                    optional=is_opt,
                )
            )
        commands[name] = RustCommandSpec(name=name, params=tuple(params))

    registered: list[str] = []
    handler_match = re.search(
        r"tauri::generate_handler!\s*\[(.*?)\]",
        cleaned,
        flags=re.DOTALL,
    )
    if handler_match:
        for entry in _split_top_level(handler_match.group(1), ","):
            # Strip module path prefix if any (e.g. commands::foo -> foo)
            entry_clean = entry.strip().split("::")[-1]
            if entry_clean:
                registered.append(entry_clean)

    return commands, registered


def _extract_rust_struct_fields(cleaned_source: str) -> dict[str, frozenset[str]]:
    """Extract serialized field names for Rust `struct Name { ... }` declarations."""
    structs: dict[str, frozenset[str]] = {}
    struct_re = re.compile(
        r"(?P<attrs>(?:#\[[^\]]*\]\s*)*)"
        r"(?:pub(?:\([^)]*\))?\s+)?"
        r"struct\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\{",
        re.MULTILINE,
    )
    for m in struct_re.finditer(cleaned_source):
        struct_name = m.group("name")
        attrs = m.group("attrs") or ""
        rename_camel = (
            'rename_all = "camelCase"' in attrs or 'rename_all="camelCase"' in attrs
        )
        open_brace = m.end() - 1
        close_brace = _find_matching_delimiter(cleaned_source, open_brace, "{", "}")
        if close_brace == -1:
            continue
        body = cleaned_source[open_brace + 1 : close_brace]
        fields: set[str] = set()
        for raw_field in _split_top_level(body, ","):
            field_text = raw_field.strip()
            if not field_text or ":" not in field_text:
                continue
            rename_m = re.search(r'#\[serde\([^)]*rename\s*=\s*"([^"]+)"', field_text)
            # Strip leading attributes on the field
            cleaned_field = re.sub(r"#\[[^\]]*\]\s*", "", field_text).strip()
            if ":" not in cleaned_field:
                continue
            left = cleaned_field.split(":", 1)[0].strip()
            left = re.sub(r"^pub(?:\([^)]*\))?\s+", "", left).strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", left):
                continue
            if rename_m:
                fields.add(rename_m.group(1))
            elif rename_camel:
                fields.add(snake_to_camel(left))
            else:
                fields.add(left)
        structs[struct_name] = frozenset(fields)
    return structs


def _extract_fn_body(cleaned_source: str, fn_name: str) -> str | None:
    """Return the `{ ... }` body string for a named Rust function."""
    fn_re = re.compile(
        rf"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+{re.escape(fn_name)}\b[^{{]*\{{",
        re.MULTILINE,
    )
    m = fn_re.search(cleaned_source)
    if not m:
        return None
    open_brace = m.end() - 1
    close_brace = _find_matching_delimiter(cleaned_source, open_brace, "{", "}")
    if close_brace == -1:
        return None
    return cleaned_source[open_brace + 1 : close_brace]


def _extract_json_macro_keys(rust_body: str) -> frozenset[str] | None:
    """Extract top-level keys from `serde_json::json!({ ... })` inside a Rust body."""
    m = re.search(r"serde_json::json!\s*\(\s*\{", rust_body)
    if not m:
        return None
    open_brace = m.end() - 1
    close_brace = _find_matching_delimiter(rust_body, open_brace, "{", "}")
    if close_brace == -1:
        return None
    inner = rust_body[open_brace + 1 : close_brace]
    keys: set[str] = set()
    for field in _split_top_level(inner, ","):
        key_m = re.match(r'^"([^"]+)"\s*:', field.strip())
        if key_m:
            keys.add(key_m.group(1))
    return frozenset(keys)


def extract_rust_command_return_keys(
    rust_source: str,
) -> dict[str, frozenset[str]]:
    """Extract structured JSON return keys for `#[tauri::command]` handlers.

    Supports both:
    - Commands returning a `#[derive(Serialize)]` struct (including `Result<T, E>`).
    - Commands returning `serde_json::Value` via `serde_json::json!({ ... })`
      directly or through a delegated `*_core(...)` helper function.
    """
    cleaned = _strip_rust_comments(rust_source)
    structs = _extract_rust_struct_fields(cleaned)
    result: dict[str, frozenset[str]] = {}

    cmd_re = re.compile(
        r"#\[tauri::command(?:\([^)]*\))?\]\s*"
        r"(?:pub(?:\([^)]*\))?\s+)?"
        r"(?:async\s+)?fn\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*\(",
        re.MULTILINE,
    )
    for m in cmd_re.finditer(cleaned):
        name = m.group("name")
        open_paren = m.end() - 1
        close_paren = _find_matching_delimiter(cleaned, open_paren, "(", ")")
        if close_paren == -1:
            continue
        open_brace = cleaned.find("{", close_paren)
        if open_brace == -1:
            continue
        close_brace = _find_matching_delimiter(cleaned, open_brace, "{", "}")
        if close_brace == -1:
            continue

        sig_tail = cleaned[close_paren + 1 : open_brace].strip()
        body = cleaned[open_brace + 1 : close_brace]

        ret_m = re.search(r"->\s*(.+)$", sig_tail, flags=re.DOTALL)
        if not ret_m:
            continue
        ret_type = re.sub(r"\s+", "", ret_m.group(1))
        # Unwrap Result<Inner, Err>
        res_m = re.match(r"^(?:std::result::)?Result<(.+)>$", ret_type)
        inner_type = _split_top_level(res_m.group(1), ",")[0] if res_m else ret_type
        short_type = inner_type.split("::")[-1]

        if short_type in structs:
            result[name] = structs[short_type]
            continue

        if short_type == "Value":
            keys = _extract_json_macro_keys(body)
            if keys is None:
                # Follow thin wrapper delegation to `<name>_core(...)` or another local helper
                deleg_m = re.search(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", body)
                if deleg_m:
                    helper_body = _extract_fn_body(cleaned, deleg_m.group(1))
                    if helper_body is not None:
                        keys = _extract_json_macro_keys(helper_body)
            if keys is not None:
                result[name] = keys

    return result


def extract_rust_events(rust_source: str) -> dict[str, set[str]]:
    """Extract emitted Tauri event names and their JSON payload keys from Rust."""
    cleaned = _strip_rust_comments(rust_source)

    # Resolve string constants (e.g. `const EVENT_WINDOW_HIDDEN: &str = "hugur://window-hidden";`)
    str_consts: dict[str, str] = {}
    for m in re.finditer(
        r'const\s+([A-Z0-9_]+)\s*:\s*&str\s*=\s*"([^"]+)"\s*;',
        cleaned,
    ):
        str_consts[m.group(1)] = m.group(2)

    events: dict[str, set[str]] = {}
    emit_re = re.compile(r"\.emit(?:_to)?\s*\(")
    for m in emit_re.finditer(cleaned):
        open_idx = m.end() - 1
        close_idx = _find_matching_delimiter(cleaned, open_idx, "(", ")")
        if close_idx == -1:
            continue
        args = _split_top_level(cleaned[open_idx + 1 : close_idx], ",")
        if not args:
            continue
        # emit(event, payload) vs emit_to(target, event, payload)
        is_emit_to = cleaned[m.start() : m.end()].startswith(".emit_to")
        event_arg_idx = 1 if is_emit_to else 0
        payload_arg_idx = event_arg_idx + 1
        if len(args) <= event_arg_idx:
            continue

        raw_event = args[event_arg_idx].strip()
        if raw_event.startswith('"') and raw_event.endswith('"'):
            event_name = raw_event[1:-1]
        elif raw_event in str_consts:
            event_name = str_consts[raw_event]
        else:
            continue

        keys = events.setdefault(event_name, set())
        if len(args) > payload_arg_idx:
            payload_expr = args[payload_arg_idx]
            json_match = re.search(
                r"serde_json::json!\s*\(\s*\{(.*)\}\s*\)",
                payload_expr,
                flags=re.DOTALL,
            )
            if json_match:
                for field in _split_top_level(json_match.group(1), ","):
                    key_m = re.match(r'^"([^"]+)"\s*:', field.strip())
                    if key_m:
                        keys.add(key_m.group(1))

    return events


def _extract_js_object_keys(obj_literal: str) -> tuple[list[str], bool]:
    """Extract top-level keys from a JS object literal `{ key: val, ... }`."""
    inner = obj_literal.strip()
    if not (inner.startswith("{") and inner.endswith("}")):
        return [], True
    body = inner[1:-1].strip()
    if not body:
        return [], False

    keys: list[str] = []
    for raw_entry in _split_top_level(body, ","):
        entry = raw_entry.strip()
        if not entry:
            continue
        if entry.startswith("..."):
            return keys, True
        if ":" in entry:
            raw_key = entry.split(":", 1)[0].strip()
            if (raw_key.startswith('"') and raw_key.endswith('"')) or (
                raw_key.startswith("'") and raw_key.endswith("'")
            ):
                keys.append(raw_key[1:-1])
            elif re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", raw_key):
                keys.append(raw_key)
            else:
                return keys, True
        elif re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", entry):
            # ES6 shorthand property `{ dark }`
            keys.append(entry)
        else:
            return keys, True
    return keys, False


def extract_js_invocations(js_source: str, file_name: str) -> list[JsInvokeCall]:
    """Extract all `invokeTauri("cmd", ...)` call sites from a JS file."""
    calls: list[JsInvokeCall] = []
    call_re = re.compile(r"(?<!function\s)\binvokeTauri\s*\(")
    for m in call_re.finditer(js_source):
        # Ignore the function declaration `function invokeTauri(...)`
        prefix_start = max(0, m.start() - 20)
        prefix = js_source[prefix_start : m.start()]
        if re.search(r"\bfunction\s+$", prefix):
            continue

        open_idx = m.end() - 1
        close_idx = _find_matching_delimiter(js_source, open_idx, "(", ")")
        if close_idx == -1:
            continue

        line_no = js_source.count("\n", 0, m.start()) + 1
        args = _split_top_level(js_source[open_idx + 1 : close_idx], ",")
        if not args:
            continue
        first_arg = args[0].strip()
        cmd_match = re.match(r'^["\']([^"\']+)["\']$', first_arg)
        if not cmd_match:
            continue
        cmd_name = cmd_match.group(1)

        if len(args) == 1:
            calls.append(
                JsInvokeCall(
                    file_name=file_name,
                    line_number=line_no,
                    command=cmd_name,
                    arg_keys=None,
                )
            )
        else:
            keys, is_dynamic = _extract_js_object_keys(args[1])
            calls.append(
                JsInvokeCall(
                    file_name=file_name,
                    line_number=line_no,
                    command=cmd_name,
                    arg_keys=tuple(keys),
                    has_dynamic_args=is_dynamic,
                )
            )
    return calls


def extract_js_listeners(js_source: str, file_name: str) -> list[JsEventListener]:
    """Extract Tauri event listeners and accessed payload keys from a JS file."""
    listeners: list[JsEventListener] = []
    listen_re = re.compile(
        r"(?:window\.__TAURI__\??\.event\??\.listen\??\.|"
        r"\blistenFn)\s*\(\s*[\"']([^\"']+)[\"']"
    )
    for m in listen_re.finditer(js_source):
        event_name = m.group(1)
        line_no = js_source.count("\n", 0, m.start()) + 1
        open_idx = js_source.find("(", m.start())
        close_idx = _find_matching_delimiter(js_source, open_idx, "(", ")")
        payload_keys: set[str] = set()
        if close_idx != -1:
            call_body = js_source[open_idx + 1 : close_idx]
            # Capture `payload.foo`, `ev.payload.foo`, `ev?.payload?.foo`
            for km in re.finditer(
                r"\bpayload\??\.([A-Za-z_$][A-Za-z0-9_$]*)", call_body
            ):
                payload_keys.add(km.group(1))
        listeners.append(
            JsEventListener(
                file_name=file_name,
                line_number=line_no,
                event_name=event_name,
                payload_keys=frozenset(payload_keys),
            )
        )
    return listeners


def validate_tauri_ipc(
    main_rs_path: Path | None = None,
    js_paths: tuple[Path, ...] | None = None,
    allowed_unused_commands: dict[str, str] | None = None,
    expected_return_keys: dict[str, frozenset[str]] | None = None,
) -> tuple[list[str], dict[str, int]]:
    """Validate Rust <-> JS Tauri IPC command and event contracts.

    Returns (errors, summary_stats).
    """
    errors: list[str] = []
    if js_paths is None:
        js_paths = _default_js_paths()
    unused_allowlist = (
        ALLOWED_UNUSED_COMMANDS
        if allowed_unused_commands is None
        else allowed_unused_commands
    )
    return_key_contracts = (
        EXPECTED_COMMAND_RETURN_KEYS
        if expected_return_keys is None
        else expected_return_keys
    )

    rust_paths, rust_label, resolve_err = _resolve_rust_sources(main_rs_path)
    if resolve_err is not None:
        return [resolve_err], {}

    rust_source = "\n\n".join(p.read_text(encoding="utf-8") for p in rust_paths)
    rust_commands, registered_handlers = extract_rust_commands(rust_source)
    rust_events = extract_rust_events(rust_source)
    rust_return_keys = extract_rust_command_return_keys(rust_source)

    if not rust_commands:
        errors.append(f"No #[tauri::command] handlers extracted from {rust_label}")
    if not registered_handlers:
        errors.append(
            f"No tauri::generate_handler![] entries extracted from {rust_label}"
        )

    registered_set = set(registered_handlers)
    if len(registered_set) != len(registered_handlers):
        errors.append("Duplicate command found in tauri::generate_handler![]")

    for reg in registered_handlers:
        if reg not in rust_commands:
            errors.append(
                f"tauri::generate_handler![] registers '{reg}' without a matching #[tauri::command] definition"
            )

    for cmd_name in sorted(rust_commands):
        if cmd_name not in registered_set:
            errors.append(
                f"#[tauri::command] '{cmd_name}' is defined in {rust_label} "
                "but missing from tauri::generate_handler![]"
            )

    all_invocations: list[JsInvokeCall] = []
    all_listeners: list[JsEventListener] = []
    display_root = _resolve_display_root(js_paths)

    for js_path in js_paths:
        if not js_path.is_file():
            errors.append(f"Missing frontend JS file: {js_path}")
            continue
        js_text = js_path.read_text(encoding="utf-8")
        display_name = _format_js_display_name(js_path, display_root)
        all_invocations.extend(extract_js_invocations(js_text, display_name))
        all_listeners.extend(extract_js_listeners(js_text, display_name))

    called_commands: set[str] = set()
    for call in all_invocations:
        if call.command not in registered_set:
            errors.append(
                f"{call.file_name}:{call.line_number} invokes unknown Tauri command '{call.command}'"
            )
            continue

        called_commands.add(call.command)
        spec = rust_commands.get(call.command)
        if spec is None:
            continue

        if call.arg_keys is None:
            if spec.required_wire_keys:
                missing = ", ".join(sorted(spec.required_wire_keys))
                errors.append(
                    f"{call.file_name}:{call.line_number} invokes '{call.command}' "
                    f"without required argument(s): {missing}"
                )
        else:
            provided = set(call.arg_keys)
            unknown = provided - spec.all_wire_keys
            if unknown:
                expected = ", ".join(sorted(spec.all_wire_keys)) or "<none>"
                errors.append(
                    f"{call.file_name}:{call.line_number} invokes '{call.command}' "
                    f"with unknown argument key(s) {', '.join(sorted(unknown))} "
                    f"(expected: {expected})"
                )
            if not call.has_dynamic_args:
                missing_req = spec.required_wire_keys - provided
                if missing_req:
                    errors.append(
                        f"{call.file_name}:{call.line_number} invokes '{call.command}' "
                        f"missing required argument key(s): {', '.join(sorted(missing_req))}"
                    )

    for cmd_name in sorted(registered_set):
        if cmd_name not in called_commands and cmd_name not in unused_allowlist:
            errors.append(
                f"Registered Tauri command '{cmd_name}' is never invoked by desktop/ui/ "
                "and is not in ALLOWED_UNUSED_COMMANDS"
            )

    for allowlisted in sorted(unused_allowlist):
        if allowlisted not in registered_set:
            errors.append(
                f"ALLOWED_UNUSED_COMMANDS entry '{allowlisted}' is not registered in tauri::generate_handler![]"
            )

    # Structured Rust return payload contract validation
    verified_return_contracts = 0
    for cmd_name, expected_keys in sorted(return_key_contracts.items()):
        if cmd_name not in rust_commands:
            continue
        actual_keys = rust_return_keys.get(cmd_name)
        if actual_keys is None:
            errors.append(
                f"Could not extract structured return payload keys for "
                f"#[tauri::command] '{cmd_name}' (expected: {', '.join(sorted(expected_keys))})"
            )
            continue
        missing_ret = expected_keys - actual_keys
        extra_ret = actual_keys - expected_keys
        if missing_ret:
            errors.append(
                f"#[tauri::command] '{cmd_name}' return payload missing required key(s): "
                f"{', '.join(sorted(missing_ret))}"
            )
        if extra_ret:
            errors.append(
                f"#[tauri::command] '{cmd_name}' return payload contains unexpected key(s): "
                f"{', '.join(sorted(extra_ret))}"
            )
        if not missing_ret and not extra_ret:
            verified_return_contracts += 1

    # Event parity validation
    listened_events: dict[str, list[JsEventListener]] = {}
    for listener in all_listeners:
        listened_events.setdefault(listener.event_name, []).append(listener)

    for event_name, payload_keys in sorted(rust_events.items()):
        if event_name not in listened_events:
            errors.append(
                f"Rust emits Tauri event '{event_name}' with no matching listener in desktop/ui/"
            )
            continue
        for listener in listened_events[event_name]:
            unknown_payload_keys = listener.payload_keys - payload_keys
            if unknown_payload_keys:
                errors.append(
                    f"{listener.file_name}:{listener.line_number} reads unknown payload key(s) "
                    f"{', '.join(sorted(unknown_payload_keys))} for event '{event_name}' "
                    f"(Rust emits: {', '.join(sorted(payload_keys)) or '<none>'})"
                )

    for event_name, listeners_for_event in sorted(listened_events.items()):
        if event_name not in rust_events:
            locs = ", ".join(
                f"{item.file_name}:{item.line_number}" for item in listeners_for_event
            )
            errors.append(
                f"Frontend listens for unverified Tauri event '{event_name}' ({locs}) "
                "which is not emitted by desktop/src-tauri/src/main.rs"
            )

    stats = {
        "rust_commands": len(registered_set),
        "frontend_invocations": len(all_invocations),
        "rust_events": len(rust_events),
        "frontend_listeners": len(all_listeners),
        "allowlisted_unused": len(
            [
                c
                for c in unused_allowlist
                if c in registered_set and c not in called_commands
            ]
        ),
        "verified_return_contracts": verified_return_contracts,
    }
    return errors, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate static Tauri Rust <-> JS IPC command and event parity."
    )
    parser.add_argument(
        "--main-rs",
        type=Path,
        default=None,
        help="Optional single Rust file or directory to scan (defaults to all .rs files under desktop/src-tauri/src/).",
    )
    parser.add_argument("--app-js", type=Path, default=DEFAULT_APP_JS)
    parser.add_argument("--splash-js", type=Path, default=DEFAULT_SPLASH_JS)
    args = parser.parse_args(argv)

    errors, stats = validate_tauri_ipc(
        main_rs_path=args.main_rs,
        js_paths=_default_js_paths(args.app_js, args.splash_js),
    )

    if errors:
        for err in errors:
            print(f"::error::{err}", file=sys.stderr)
        print(
            f"Tauri IPC contract validation FAILED with {len(errors)} error(s).",
            file=sys.stderr,
        )
        return 1

    print(
        "Tauri IPC contract validation passed "
        f"({stats['rust_commands']} command(s), "
        f"{stats['frontend_invocations']} call site(s), "
        f"{stats['rust_events']} event(s), "
        f"{stats['frontend_listeners']} listener(s), "
        f"{stats['allowlisted_unused']} allowlisted unused command(s))."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
