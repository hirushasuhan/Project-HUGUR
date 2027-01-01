"""Workspace target resolution, file editing, syntax verification, and intent parsing for ``research.shell``."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from research._shell_pkg.dispatch import execute_subcommand
from research._shell_pkg.terminal import (
    CYAN,
    DIM,
    CaptureStream,
    ThinkingSpinner,
    _active_model_override,
    colorize,
    get_session_history,
)

_diagnostic_log = logging.getLogger(__name__)


def resolve_target_dir(target_str: str) -> Path:
    """
    Resolves a target directory path, expanding ~ and special folders (Downloads, Desktop, Documents).
    """
    clean = target_str.strip().strip('"').strip("'").strip("`")
    if not clean:
        return Path.cwd() / "my_project"

    user_home = Path.home()
    c_lower = clean.lower()
    for prefix, folder in [
        ("downloads\\", user_home / "Downloads"),
        ("downloads/", user_home / "Downloads"),
        ("desktop\\", user_home / "Desktop"),
        ("desktop/", user_home / "Desktop"),
        ("documents\\", user_home / "Documents"),
        ("documents/", user_home / "Documents"),
    ]:
        if c_lower.startswith(prefix):
            remainder = clean[len(prefix) :]
            return (folder / remainder).resolve()

    if c_lower == "downloads":
        return user_home / "Downloads"
    if c_lower == "desktop":
        return user_home / "Desktop"
    if c_lower == "documents":
        return user_home / "Documents"

    return Path(clean).expanduser().resolve()


def save_session_output_to_file(target_path_str: str) -> tuple[bool, str]:
    """
    Saves the last command output or chat response from in-memory session history to target_path.
    Extracts fenced code if present (e.g. ```lang ... ```); otherwise saves full response.
    Supports directory targets (e.g. 'Downloads', 'Desktop', folders) with intelligent auto-naming.
    Creates parent directories if necessary.
    """
    history = get_session_history()
    if not history:
        return False, "No previous output in session history to save."

    # Search backwards for the most recent entry with code blocks or substantial text
    target_entry = None
    for entry in reversed(history):
        out = entry[2]
        if out.startswith("Saved ") and "bytes to" in out:
            continue
        if out.startswith("[Successfully initialized new project"):
            continue
        if "```" in out or len(out.strip()) > 80:
            target_entry = entry
            break
    if not target_entry:
        target_entry = history[-1]

    last_query = target_entry[1]
    last_output = target_entry[2]
    if not last_output or not last_output.strip():
        return False, "Previous command produced no output to save."

    import re

    code_matches = list(
        re.finditer(r"```(\w+)?\r?\n(.*?)\r?\n```", last_output, re.DOTALL)
    )
    code_lang = ""
    target_clean = target_path_str.strip().strip('"').strip("'").strip("`")
    t_lower = target_clean.lower()

    if code_matches:
        chosen = code_matches[0]
        if t_lower.endswith((".html", ".htm")) or "html" in t_lower or "web" in t_lower:
            for m in code_matches:
                if (
                    (m.group(1) or "").lower() in ("html", "htm")
                    or "<html" in m.group(2).lower()
                    or "<!doctype" in m.group(2).lower()
                ):
                    chosen = m
                    break
        elif t_lower.endswith(".py") or "python" in t_lower:
            for m in code_matches:
                if (m.group(1) or "").lower() in ("python", "py"):
                    chosen = m
                    break
        code_lang = (chosen.group(1) or "").lower()
        content = chosen.group(2)
    else:
        # Check if output has unclosed code fence (e.g. truncated generation)
        unclosed = re.search(r"```(\w+)?\r?\n(.*)", last_output, re.DOTALL)
        if unclosed and len(unclosed.group(2).strip()) > 30:
            code_lang = (unclosed.group(1) or "").lower()
            content = unclosed.group(2).strip()
        else:
            content = last_output.strip()

    # Determine destination file path
    if t_lower.endswith(
        (".html", ".htm", ".py", ".js", ".css", ".txt", ".json", ".md", ".rs", ".csv")
    ):
        p = Path(target_clean)
        parent_dir = (
            resolve_target_dir(str(p.parent)) if str(p.parent) != "." else Path.cwd()
        )
        final_p = parent_dir / p.name
    else:
        base_dir = resolve_target_dir(target_clean)
        c_lower = content.lower()
        if (
            "<html" in c_lower
            or "<!doctype" in c_lower
            or "three.js" in c_lower
            or code_lang in ("html", "htm")
        ):
            default_name = (
                "game.html"
                if (
                    "game" in last_query.lower()
                    or "canvas" in c_lower
                    or "game" in c_lower
                )
                else "index.html"
            )
        elif "def " in content or "import " in content or code_lang in ("python", "py"):
            default_name = (
                "app.py"
                if (
                    "app" in last_query.lower()
                    or "script" in last_query.lower()
                    or "solve" in c_lower
                )
                else "main.py"
            )
        elif (
            "function " in content
            or "const " in content
            or code_lang in ("javascript", "js")
        ):
            default_name = "script.js"
        elif code_lang == "json" or (content.startswith("{") and content.endswith("}")):
            default_name = "data.json"
        elif code_lang in ("rust", "rs"):
            default_name = "main.rs"
        else:
            default_name = "output.txt"
        final_p = base_dir / default_name

    try:
        final_p.parent.mkdir(parents=True, exist_ok=True)
        final_p.write_text(content, encoding="utf-8")
        byte_count = len(content.encode("utf-8"))
        set_active_project_dir(final_p.parent)
        return True, f"Saved {byte_count:,} bytes to {final_p}"
    except Exception as e:
        return False, f"Failed to save file: {e}"


_session_active_project: Path | None = None


def get_active_project_dir() -> Path | None:
    """Returns the currently active project directory in this session, if set and exists."""
    global _session_active_project
    if _session_active_project and _session_active_project.is_dir():
        return _session_active_project

    env_proj = os.environ.get("PAI_ACTIVE_PROJECT")
    if env_proj:
        p = Path(env_proj).expanduser().resolve()
        if p.is_dir():
            _session_active_project = p
            return p

    # Check session history for recently created project
    for h_entry in reversed(get_session_history()):
        if "[Successfully initialized new project in " in h_entry[2]:
            m = re.search(
                r"\[Successfully initialized new project in ([^\]]+)\]", h_entry[2]
            )
            if m:
                cand = Path(m.group(1).strip()).resolve()
                if cand.is_dir():
                    _session_active_project = cand
                    return cand

    # Check recent project directory in Downloads
    user_downloads = Path.home() / "Downloads"
    if user_downloads.is_dir():
        recent_candidates = []
        try:
            for sub in user_downloads.iterdir():
                if sub.is_dir() and any(
                    (sub / f).is_file() for f in ("index.html", "script.js", "main.py")
                ):
                    recent_candidates.append(sub)
            if recent_candidates:
                recent_candidates.sort(key=lambda d: d.stat().st_mtime, reverse=True)
                _session_active_project = recent_candidates[0]
                return recent_candidates[0]
        except Exception:
            _diagnostic_log.debug(
                "Optional operation unavailable in get_active_project_dir"
            )

    return None


def set_active_project_dir(path: str | Path) -> Path | None:
    """Sets the active project directory for this session."""
    global _session_active_project
    try:
        p = Path(path).expanduser().resolve()
        if p.is_file():
            p = p.parent
        if p.is_dir():
            _session_active_project = p
            os.environ["PAI_ACTIVE_PROJECT"] = str(p)
            return p
    except Exception:
        _diagnostic_log.debug(
            "Optional operation unavailable in set_active_project_dir"
        )
    return None


def _safe_console_emit(emit_fn, text: str) -> None:
    """Calls emit_fn(text) and falls back to ASCII-safe tags if stream encoding rejects Unicode."""
    try:
        emit_fn(text)
    except UnicodeEncodeError:
        sanitized = (
            text.replace("⚠️", "[WARN]")
            .replace("⚠", "[WARN]")
            .replace("📁", "[DIR]")
            .replace("💡", "[TIP]")
            .replace("🚀", "[*]")
            .replace("🔌", "[MCP]")
            .replace("•", "*")
        )
        emit_fn(sanitized.encode("ascii", errors="replace").decode("ascii"))


def format_project_status(active_p: Path, color_enabled: bool = False) -> str:
    """Formats a concise status view of the active project and its key files."""
    header = colorize(f"📁 Active Project: {active_p}", CYAN, color_enabled)
    lines = [header]
    try:
        files = [
            f for f in active_p.iterdir() if f.is_file() and not f.name.endswith(".bak")
        ]
        if files:
            lines.append("Files in project:")
            for f in sorted(files, key=lambda x: x.name):
                sz = f.stat().st_size
                sz_str = f"{sz} B" if sz < 1024 else f"{sz / 1024:.1f} KB"
                lines.append(f"  - {f.name} ({sz_str})")
        else:
            lines.append("  (No files in this project folder yet)")
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in format_project_status")
    tip = colorize(
        "💡 Any modification instructions (e.g. 'make drone faster', 'add sound') will directly update files here.",
        DIM,
        color_enabled,
    )
    lines.append(tip)
    return "\n".join(lines)


def resolve_target_file(target_str: str) -> Path | None:
    """
    Resolves a target file path from string.
    Supports absolute paths, relative paths, special directories (Downloads, Desktop, Documents),
    and bare filenames by searching active project, cwd, Downloads, Desktop, Documents.
    Returns Path if file exists, None otherwise.
    """
    clean = target_str.strip().strip('"').strip("'")
    if not clean:
        return None

    # 0. Check active project directory first!
    active_proj = get_active_project_dir()
    if active_proj and active_proj.is_dir():
        cand = (active_proj / clean).resolve()
        if cand.is_file():
            return cand
        for ext in (".js", ".html", ".css", ".py", ".json", ".md", ".txt"):
            cand_ext = (active_proj / f"{clean}{ext}").resolve()
            if cand_ext.is_file():
                return cand_ext

    try:
        p = Path(clean).expanduser()
        if p.is_file():
            return p.resolve()
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in resolve_target_file")

    user_home = Path.home()
    c_lower = clean.lower()
    for prefix, folder in [
        ("downloads\\", user_home / "Downloads"),
        ("downloads/", user_home / "Downloads"),
        ("desktop\\", user_home / "Desktop"),
        ("desktop/", user_home / "Desktop"),
        ("documents\\", user_home / "Documents"),
        ("documents/", user_home / "Documents"),
    ]:
        if c_lower.startswith(prefix):
            sub = clean[len(prefix) :]
            candidate = folder / sub
            if candidate.is_file():
                return candidate.resolve()

    if "\\" not in clean and "/" not in clean:
        for loc in [
            Path.cwd(),
            user_home / "Downloads",
            user_home / "Desktop",
            user_home / "Documents",
        ]:
            try:
                candidate = loc / clean
                if candidate.is_file():
                    return candidate.resolve()
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in resolve_target_file"
                )

    return None


_TRUNCATION_PLACEHOLDER_PATTERNS = (
    "... rest of",
    "... remaining",
    "... existing code",
    "... existing implementation",
    "rest of the code remains",
    "remaining code unchanged",
    "truncated for brevity",
    "// ...",
    "/* ...",
    "# ... rest",
    "# ... existing",
    "<!-- ... existing",
)


def _collect_sibling_project_context(
    project_dir: Path | None,
    exclude_names: set | None = None,
    max_chars: int = 3500,
) -> str:
    """Gather concise context snippets from key sibling project files."""
    if not project_dir or not project_dir.is_dir():
        return ""
    excludes = {n.lower() for n in (exclude_names or set())}
    priority_names = (
        "index.html",
        "style.css",
        "script.js",
        "main.py",
        "app.py",
        "package.json",
    )
    candidates: list[Path] = []
    seen = set()
    for name in priority_names:
        p = project_dir / name
        if p.is_file() and p.name.lower() not in excludes:
            candidates.append(p)
            seen.add(p.resolve())
    exts = {".html", ".htm", ".css", ".js", ".py", ".ts", ".json"}
    try:
        for p in sorted(project_dir.iterdir()):
            if (
                p.is_file()
                and p.suffix.lower() in exts
                and p.name.lower() not in excludes
            ):
                rp = p.resolve()
                if rp not in seen:
                    candidates.append(p)
                    seen.add(rp)
    except Exception:
        _diagnostic_log.debug(
            "Optional operation unavailable in _collect_sibling_project_context"
        )

    chunks: list[str] = []
    remaining = max_chars
    lang_map = {
        "html": "html",
        "htm": "html",
        "css": "css",
        "js": "javascript",
        "py": "python",
        "ts": "typescript",
        "json": "json",
    }
    for p in candidates:
        if remaining <= 200:
            break
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            _diagnostic_log.debug(
                "Optional operation unavailable in _collect_sibling_project_context"
            )
            continue
        if not text.strip():
            continue
        budget = min(1400, remaining)
        snippet = text[:budget]
        if len(text) > budget:
            snippet += "\n..."
        lang = lang_map.get(p.suffix.lstrip(".").lower(), "text")
        chunks.append(
            f"\nProject sibling file '{p.name}':\n```{lang}\n{snippet}\n```\n"
        )
        remaining -= len(chunks[-1])
    return "".join(chunks)


def _has_truncation_stub_marker(original: str, candidate: str) -> bool:
    """Detect lazy placeholder stubs or severe truncation relative to a substantial original file."""
    cand_stripped = (candidate or "").strip()
    if not cand_stripped:
        return True
    orig_stripped = (original or "").strip()
    cand_lower = cand_stripped.lower()
    orig_lower = orig_stripped.lower()
    for pat in _TRUNCATION_PLACEHOLDER_PATTERNS:
        if pat in cand_lower and pat not in orig_lower:
            return True

    orig_lines = orig_stripped.splitlines()
    cand_lines = cand_stripped.splitlines()
    if len(orig_lines) >= 30 and len(orig_stripped) >= 800:
        if len(cand_stripped) < len(orig_stripped) * 0.25 and len(cand_lines) < 10:
            return True
    return False


def _verify_generated_syntax(file_path: Path, content: str) -> str | None:
    """Validate basic syntax of generated code for .py, .json, .js, and .html files."""
    suffix = file_path.suffix.lower()
    if suffix == ".py":
        import ast

        try:
            ast.parse(content)
        except SyntaxError as exc:
            return f"Python SyntaxError at line {exc.lineno}: {exc.msg}"
        return None

    if suffix == ".json":
        try:
            json.loads(content)
        except Exception as exc:
            return f"JSON parse error: {exc}"
        return None

    if suffix in (".js", ".mjs"):
        node_bin = shutil.which("node")
        if node_bin:
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    suffix=".js",
                    encoding="utf-8",
                    delete=False,
                ) as tf:
                    tf.write(content)
                    tmp_path = Path(tf.name)
                from research.subprocess_win32 import no_window_kwargs as _nw_kw

                proc = subprocess.run(
                    [node_bin, "--check", str(tmp_path)],
                    **_nw_kw(
                        {
                            "capture_output": True,
                            "text": True,
                            "encoding": "utf-8",
                            "errors": "replace",
                            "timeout": 8,
                        }
                    ),
                    check=False,
                )
                if proc.returncode != 0:
                    err = (
                        proc.stderr or proc.stdout or "JavaScript syntax error"
                    ).strip()
                    return err.splitlines()[0][:240]
                return None
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in _verify_generated_syntax"
                )
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except Exception:
                        _diagnostic_log.debug(
                            "Optional operation unavailable in _verify_generated_syntax"
                        )

        # Lightweight fallback delimiter balance check ignoring quotes & comments
        pairs = {"(": ")", "{": "}", "[": "]"}
        closing = {")": "(", "}": "{", "]": "["}
        stack: list[str] = []
        i = 0
        n = len(content)
        in_str: str | None = None
        in_line_comment = False
        in_block_comment = False
        escaped = False
        while i < n:
            ch = content[i]
            nxt = content[i + 1] if i + 1 < n else ""
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                i += 1
                continue
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_str is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_str:
                    in_str = None
                i += 1
                continue
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if ch in ("'", '"', "`"):
                in_str = ch
                i += 1
                continue
            if ch in pairs:
                stack.append(ch)
            elif ch in closing:
                if not stack or stack[-1] != closing[ch]:
                    return f"Unbalanced delimiter '{ch}' in JavaScript"
                stack.pop()
            i += 1
        if stack:
            return f"Unclosed delimiter '{stack[-1]}' in JavaScript"
        return None

    if suffix in (".html", ".htm"):
        lower_c = content.lower()
        if lower_c.count("<script") > lower_c.count("</script>"):
            return "Unclosed <script> tag in HTML"
        return None

    return None


def _is_ollama_offline_text(text: str) -> bool:
    lower = (text or "").lower()
    return (
        "not running on 127.0.0.1" in lower
        or "local ai service (ollama) is not running" in lower
        or "connection refused" in lower
        or "failed to connect to ollama" in lower
    )


def _preflight_ollama_interactive(stream: Any) -> tuple[bool, str]:
    """Ensure local Ollama service is reachable before launching background spinners."""
    if not (getattr(stream, "isatty", lambda: False)() and sys.stdin.isatty()):
        return True, ""
    try:
        from research.service_manager import OllamaServiceManager

        sm = OllamaServiceManager.get_instance()
        if not sm.is_running(timeout=0.5):
            return sm.ensure_service_running()
    except Exception:
        _diagnostic_log.debug(
            "Optional operation unavailable in _preflight_ollama_interactive"
        )
    return True, ""


def _repair_code_syntax(
    fpath: Path,
    broken_code: str,
    syntax_err: str,
    exec_fn: Callable[[list[str]], int],
    stream: Any,
) -> str | None:
    """Attempt one targeted self-repair pass when generated code fails syntax validation."""
    suffix = fpath.suffix.lstrip(".").lower() or "text"
    repair_prompt = (
        f"The code generated for '{fpath.name}' has a syntax error:\n{syntax_err}\n\n"
        f"Fix ONLY the syntax error while preserving all logic and return ONLY the complete valid file "
        f"inside a single ```{suffix} ... ``` code block:\n"
        f"```{suffix}\n{broken_code}\n```"
    )
    cap = CaptureStream(stream)
    cap_err = io.StringIO()
    cmd = ["chat"]
    if _active_model_override:
        cmd += ["--model", _active_model_override]
    cmd += ["--", repair_prompt]
    prev_failover = os.environ.get("PAI_DISABLE_CHAT_FAILOVER")
    os.environ["PAI_DISABLE_CHAT_FAILOVER"] = "1"
    try:
        with contextlib.redirect_stdout(cap), contextlib.redirect_stderr(cap_err):
            rc = exec_fn(cmd)
        if rc != 0:
            return None
        out = cap.getvalue()
        m = re.search(r"```(?:[a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:\r?\n```|\Z)", out)
        candidate = m.group(1).strip() if m else out.strip()
        if candidate and _verify_generated_syntax(fpath, candidate) is None:
            return candidate
    except Exception:
        return None
    finally:
        if prev_failover is None:
            os.environ.pop("PAI_DISABLE_CHAT_FAILOVER", None)
        else:
            os.environ["PAI_DISABLE_CHAT_FAILOVER"] = prev_failover
    return None


def edit_target_file(
    target_str: str,
    instructions: str,
    stream=sys.stdout,
    executor: Callable[[list[str]], int] | None = None,
) -> tuple[bool, str, str | None]:
    """
    Reads an existing local file, applies user modification instructions using the resident model,
    creates a .bak backup file, and saves the updated content back to disk.
    Returns (success, message, updated_content).
    """
    resolved_path = resolve_target_file(target_str)
    if not resolved_path:
        return (
            False,
            f"Error: File not found: '{target_str}'. Please check the file name or path.",
            None,
        )

    try:
        original_content = resolved_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            original_content = resolved_path.read_text(encoding="cp1252")
        except Exception as e:
            return False, f"Error reading file '{resolved_path}': {e}", None
    except Exception as e:
        return False, f"Error reading file '{resolved_path}': {e}", None

    if not original_content.strip():
        return False, f"Error: Target file '{resolved_path}' is empty.", None

    suffix = resolved_path.suffix.lstrip(".").lower()
    lang_map = {
        "html": "html",
        "htm": "html",
        "py": "python",
        "js": "javascript",
        "jsx": "javascript",
        "ts": "typescript",
        "tsx": "typescript",
        "rs": "rust",
        "json": "json",
        "css": "css",
        "md": "markdown",
        "txt": "text",
    }
    lang = lang_map.get(suffix, suffix or "text")

    active_parent = resolved_path.parent
    other_context = _collect_sibling_project_context(
        active_parent, exclude_names={resolved_path.name}
    )

    edit_prompt = (
        f"You are an expert programmer and game developer modifying the project in '{active_parent.name}'.\n"
        f"Below is the complete content of the file '{resolved_path.name}':\n"
        f"```{lang}\n{original_content}\n```\n"
        f"{other_context}\n"
        f"User Modification Request:\n{instructions}\n\n"
        f"Apply all requested changes carefully.\n"
        f"Output the complete runnable updated code in a markdown code block.\n"
        f"If multiple files need updating (e.g. index.html and script.js), prefix each with a header:\n"
        f"### File: filename.ext\n```{lang}\n...complete file...\n```\n"
        f"Do not omit code, do not use comments like '// rest unchanged', and provide complete runnable code."
    )

    exec_fn: Callable[[list[str]], int]
    if executor is None:
        exec_fn = execute_subcommand
    else:
        exec_fn = executor

    if (
        executor is None
        and getattr(stream, "isatty", lambda: False)()
        and sys.stdin.isatty()
    ):
        try:
            from research.service_manager import OllamaServiceManager

            sm = OllamaServiceManager.get_instance()
            if not sm.is_running(timeout=0.5):
                ok_svc, msg_svc = sm.ensure_service_running()
                if not ok_svc:
                    return False, f"Error: {msg_svc}", None
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in edit_target_file")

    candidate_models: list[str | None] = [_active_model_override]
    for fb in ("qwen3.5:4b", "qwen2.5-coder:1.5b", "llama3.2:3b", "llama3.2:1b"):
        if fb not in candidate_models:
            candidate_models.append(fb)

    model_out = ""
    last_err = ""
    spinner = ThinkingSpinner(stream)
    prev_disable_failover = os.environ.get("PAI_DISABLE_CHAT_FAILOVER")
    os.environ["PAI_DISABLE_CHAT_FAILOVER"] = "1"
    try:
        spinner.start()
        for idx, m_cand in enumerate(candidate_models):
            chat_cmd = ["chat"]
            if m_cand:
                chat_cmd += ["--model", m_cand]
                if "gemma" in m_cand.lower():
                    chat_cmd.append("--gemma4-opt-in")
            chat_cmd += ["--model-timeout", "300.0", "--", edit_prompt]
            capture = CaptureStream(stream, on_first_write=spinner.stop)
            cap_err = io.StringIO()
            try:
                with (
                    contextlib.redirect_stdout(capture),
                    contextlib.redirect_stderr(cap_err),
                ):
                    ret = exec_fn(chat_cmd)
                rc = ret if isinstance(ret, int) else 0
                cand_out = capture.getvalue().strip()
                err_txt = cap_err.getvalue().strip()
                if rc == 0 and cand_out and len(cand_out) >= 10 and "```" in cand_out:
                    model_out = cand_out
                    break
                if err_txt:
                    last_err = err_txt
                    low_err = err_txt.lower()
                    if any(
                        t in low_err
                        for t in (
                            "is not running",
                            "connection refused",
                            "10061",
                            "hugur setup",
                            "pai setup",
                            "start ollama",
                        )
                    ):
                        spinner.stop()
                        return False, err_txt, None
            except Exception as e:
                last_err = str(e)
                low_err = last_err.lower()
                if any(
                    t in low_err
                    for t in (
                        "is not running",
                        "connection refused",
                        "10061",
                        "hugur setup",
                        "pai setup",
                        "start ollama",
                    )
                ):
                    spinner.stop()
                    return False, f"Error: {e}", None

            if not model_out and idx < len(candidate_models) - 1:
                next_m = candidate_models[idx + 1]
                if m_cand and next_m:
                    warn_line = f"\n⚠️ Model '{m_cand}' timed out or was unresponsive. Auto-switching to fallback model '{next_m}'...\n"
                    _safe_console_emit(stream.write, warn_line)
                    stream.flush()
    except KeyboardInterrupt:
        return False, "Operation cancelled by user.", None
    except Exception as e:
        return False, f"Error generating file update: {e}", None
    finally:
        spinner.stop()
        if prev_disable_failover is None:
            os.environ.pop("PAI_DISABLE_CHAT_FAILOVER", None)
        else:
            os.environ["PAI_DISABLE_CHAT_FAILOVER"] = prev_disable_failover

    if not model_out or not model_out.strip():
        return False, (last_err or "Error: Model returned empty response."), None

    import re

    # Robust extraction pattern supporting closed and unclosed blocks, and file headers
    block_pattern = re.compile(
        r"(?:(?:###|####)\s*(?:\d+\.\s*)?(?:File:?\s*)?([a-zA-Z0-9_\-\.]+)[^\n]*\r?\n)?```([a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:\r?\n```|\Z)"
    )
    extracted_blocks = list(block_pattern.finditer(model_out))

    updated_files = []
    candidate_warnings = []
    primary_updated_content = None
    exec_for_repair = executor if executor is not None else execute_subcommand

    if extracted_blocks:
        for m in extracted_blocks:
            fname = m.group(1)
            lang_tag = (m.group(2) or "").lower()
            body = m.group(3).strip()
            if not fname:
                if (
                    lang_tag in ("javascript", "js")
                    and (active_parent / "script.js").is_file()
                ):
                    fname = "script.js"
                elif (
                    lang_tag in ("html", "htm")
                    and (active_parent / "index.html").is_file()
                ):
                    fname = "index.html"
                elif lang_tag == "css" and (active_parent / "style.css").is_file():
                    fname = "style.css"
                elif (
                    lang_tag in ("python", "py")
                    and (active_parent / "main.py").is_file()
                ):
                    fname = "main.py"
                else:
                    fname = resolved_path.name

            if len(body) > 15:
                dest = active_parent / fname
                try:
                    existing_text = (
                        dest.read_text(encoding="utf-8", errors="replace")
                        if dest.is_file()
                        else ""
                    )
                    if existing_text and _has_truncation_stub_marker(
                        existing_text, body
                    ):
                        cand_path = dest.with_name(dest.name + ".candidate")
                        cand_path.write_text(body, encoding="utf-8")
                        candidate_warnings.append(
                            f"[Skipped overwriting {dest.name}: model returned an incomplete stub/snippet; saved draft to {cand_path}]"
                        )
                        continue
                    syntax_err = _verify_generated_syntax(dest, body)
                    if syntax_err is not None:
                        repaired = _repair_code_syntax(
                            dest, body, syntax_err, exec_for_repair, stream
                        )
                        if repaired is not None and not (
                            existing_text
                            and _has_truncation_stub_marker(existing_text, repaired)
                        ):
                            body = repaired
                        else:
                            cand_path = dest.with_name(dest.name + ".candidate")
                            cand_path.write_text(body, encoding="utf-8")
                            candidate_warnings.append(
                                f"[Skipped overwriting {dest.name} due to {syntax_err}; saved candidate to {cand_path}]"
                            )
                            continue

                    if dest.is_file():
                        bak = dest.with_suffix(dest.suffix + ".bak")
                        bak.write_text(existing_text, encoding="utf-8")
                    dest.write_text(body, encoding="utf-8")
                    updated_files.append(dest)
                    if dest == resolved_path or primary_updated_content is None:
                        primary_updated_content = body
                except Exception:
                    _diagnostic_log.debug(
                        "Optional operation unavailable in edit_target_file"
                    )

    if not updated_files and candidate_warnings:
        return False, "\n".join(candidate_warnings), None

    if not updated_files:
        updated_content = model_out.strip()
        if _has_truncation_stub_marker(original_content, updated_content):
            cand_path = resolved_path.with_name(resolved_path.name + ".candidate")
            try:
                cand_path.write_text(updated_content, encoding="utf-8")
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in edit_target_file"
                )
            return (
                False,
                f"Model output looked incomplete/truncated; original file preserved and draft saved to {cand_path}.",
                None,
            )
        syntax_err = _verify_generated_syntax(resolved_path, updated_content)
        if syntax_err is not None:
            repaired = _repair_code_syntax(
                resolved_path, updated_content, syntax_err, exec_for_repair, stream
            )
            if repaired is not None and not _has_truncation_stub_marker(
                original_content, repaired
            ):
                updated_content = repaired
            else:
                cand_path = resolved_path.with_name(resolved_path.name + ".candidate")
                try:
                    cand_path.write_text(updated_content, encoding="utf-8")
                except Exception:
                    _diagnostic_log.debug(
                        "Optional operation unavailable in edit_target_file"
                    )
                return (
                    False,
                    f"Generated edit failed validation ({syntax_err}); original file preserved and draft saved to {cand_path}.",
                    None,
                )

        bak_path = resolved_path.with_suffix(resolved_path.suffix + ".bak")
        try:
            bak_path.write_text(original_content, encoding="utf-8")
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in edit_target_file")
        try:
            resolved_path.write_text(updated_content, encoding="utf-8")
            updated_files.append(resolved_path)
            primary_updated_content = updated_content
        except Exception as e:
            return False, f"Error writing updated file '{resolved_path}': {e}", None

    set_active_project_dir(resolved_path.parent)

    msg_lines = []
    for uf in updated_files:
        msg_lines.append(f"[Successfully updated {uf}]")
    msg_lines.extend(candidate_warnings)
    bak_note = (
        f"[Backup saved to {resolved_path.with_suffix(resolved_path.suffix + '.bak')}]"
    )
    msg_lines.append(bak_note)

    return True, "\n".join(msg_lines), primary_updated_content


def parse_natural_folder_intent(line: str) -> tuple[str, str] | None:
    """
    Detects natural language intent to create a folder or project.
    Returns (target_dir_str, original_prompt) or None.
    Handles English, Sinhala/Singlish, and directory references (Downloads, Desktop, Documents).
    """
    stripped = line.strip()
    lower = stripped.lower()

    # Informational questions should route to chat, not create folders
    if any(
        q in lower
        for q in (
            "how to",
            "how do",
            "kohomada",
            "what is",
            "mokakda",
            "explain",
            "pahasili",
            "why",
        )
    ):
        return None

    folder_triggers = (
        "create folder",
        "make folder",
        "new folder",
        "add folder",
        "folder ekak",
        "folder hada",
        "hadanna folder",
        "folder hadanna",
        "create project",
        "new project",
        "start project",
        "aluth project",
        "project ekak",
    )
    is_trigger = any(t in lower for t in folder_triggers) or lower.startswith(
        ("mkdir ", "folder ", "project ")
    )
    if not is_trigger:
        return None

    # 1. Determine base directory
    user_home = Path.home()
    if "downloads" in lower:
        base = user_home / "Downloads"
    elif "desktop" in lower:
        base = user_home / "Desktop"
    elif "documents" in lower:
        base = user_home / "Documents"
    else:
        base = Path.cwd()

    # 2. Extract folder name
    cand_name = None
    # Check for quotes first
    quote_match = re.search(r'["\']([^"\']+)["\']', stripped)
    if quote_match and any(k in lower for k in ("folder", "project", "mkdir")):
        val = quote_match.group(1).strip()
        if "\\" in val or "/" in val:
            cand_name = val.split("\\")[-1].split("/")[-1]
        else:
            cand_name = val

    if not cand_name:
        # Patterns in English & Sinhala:
        # 1. name it as / name it ad / named as / called
        m = re.search(
            r"(?:name\s+it\s+(?:as|ad|a|to)?\s*|named\s+(?:as|ad|a|to)?\s*|called\s+(?:as|ad|a|to)?\s*)\s*([a-zA-Z0-9_\-\s]+?)(?:\s+(?:and|with|for|to|&|then|hadala|create|make|aluth)\b|$)",
            stripped,
            re.I,
        )
        if m:
            cand_name = m.group(1).strip()

    if not cand_name:
        # 2. <name> kiyala / <name> namata
        m = re.search(
            r"([a-zA-Z0-9_\-]+(?:\s+[a-zA-Z0-9_\-]+)?)\s+(?:kiyala|namata|kiyana\s+namata)",
            stripped,
            re.I,
        )
        if m:
            extracted = m.group(1).strip()
            cleaned = re.sub(
                r"\b(folder|project|ekak|hadala|hadanna|aluth|in|downloads|desktop|documents)\b",
                "",
                extracted,
                flags=re.I,
            ).strip()
            if cleaned:
                cand_name = cleaned

    if not cand_name:
        # 3. create folder <name> in downloads OR create folder <name>
        m = re.search(
            r"(?:create\s+folder|make\s+folder|new\s+folder|create\s+project|new\s+project)\s+(?:in\s+\w+\s+)?(?:called\s+|named\s+)?([a-zA-Z0-9_\-\s]+?)(?:\s+(?:and|with|for|to|&|then|hadala|create|make|aluth)\b|$)",
            stripped,
            re.I,
        )
        if m:
            raw = m.group(1).strip()
            cleaned = re.sub(
                r"\b(in\s+downloads|in\s+desktop|in\s+documents|downloads|desktop|documents)\b",
                "",
                raw,
                flags=re.I,
            ).strip()
            cleaned = re.sub(
                r"\b(name\s+it\s+(?:as|ad|a|to)?|name\s+it|as|called|named)\b",
                "",
                cleaned,
                flags=re.I,
            ).strip()
            if cleaned:
                cand_name = cleaned

    if not cand_name:
        # 4. Check if the last token is an explicit name
        tokens = stripped.split()
        stopwords = {
            "ekak",
            "hadala",
            "hadanna",
            "patan",
            "ganna",
            "aluth",
            "new",
            "in",
            "as",
            "a",
            "an",
            "the",
            "project",
            "folder",
            "karanna",
            "danna",
            "methana",
            "downloads",
            "desktop",
            "documents",
            "eke",
            "wala",
            "namata",
            "kiyala",
        }
        for t in reversed(tokens):
            clean_t = t.strip(".,;:?!\"'")
            if clean_t and clean_t.lower() not in stopwords:
                cand_name = clean_t
                break

    if not cand_name:
        cand_name = "my_project"

    cand_name = re.sub(r"^(?:a|an|the)\s+", "", cand_name, flags=re.I).strip()
    cand_name = re.sub(
        r"\s+(?:and|with|for|to|&|then|hadala|create|make|aluth|save)\b.*$",
        "",
        cand_name,
        flags=re.I,
    ).strip()
    target_path = base / cand_name
    return str(target_path), stripped


def parse_natural_save_intent(line: str) -> str | None:
    """
    Detects natural language intent to save output or code from chat to a file or folder.
    Returns target path string (e.g. 'Downloads/dron simulator', 'Downloads', 'app.py') or None.
    Handles English, Sinhala/Singlish, backticks, quotes, and special directories.
    """
    stripped = line.strip()
    lower = stripped.lower()

    # Informational questions route to chat
    if any(
        q in lower
        for q in (
            "how to",
            "how do",
            "kohomada",
            "what is",
            "mokakda",
            "explain",
            "why",
        )
    ):
        return None

    # Guard: Prompts asking to create, make, build, write, code, or generate
    # are CREATION prompts (project scaffold or chat generation), NEVER save-last-response commands!
    creation_prefixes = (
        "create ",
        "make ",
        "new ",
        "start ",
        "build ",
        "generate ",
        "write ",
        "code ",
        "aluth ",
        "hadanna ",
        "hadala ",
        "patan ",
    )
    if lower.startswith(creation_prefixes) or any(
        k in lower
        for k in (
            "create folder",
            "make folder",
            "new folder",
            "create project",
            "new project",
        )
    ):
        return None

    save_triggers = (
        "save it",
        "save this",
        "save that",
        "save code",
        "save file",
        "save game",
        "save project",
        "save to",
        "save in",
        "save into",
        "save karanna",
        "save karapan",
        "save karala",
        "save danna",
        "save wenna",
    )
    is_save = (
        any(t in lower for t in save_triggers)
        or lower.startswith(("save ", "save:"))
        or lower in ("save", "save it", "save this", "save that")
    )
    if (
        not is_save
        and any(k in lower for k in ("save", "save."))
        and any(
            k in lower
            for k in ("karanna", "karapan", "danna", "eke", "ekata", "folder")
        )
    ):
        is_save = True

    if not is_save:
        return None

    target = None

    # 1. Backticks: `path/to/folder`
    bt_match = re.search(r"`([^`]+)`", stripped)
    if bt_match:
        target = bt_match.group(1).strip()

    # 2. Quotes: 'path/to/folder' or "path/to/folder"
    if not target:
        q_match = re.search(r'["\']([^"\']+)["\']', stripped)
        if q_match:
            target = q_match.group(1).strip()

    # 3. 'in <name> folder in downloads' or 'to <name> folder in downloads'
    if not target:
        m = re.search(
            r"(?:in|to|into)\s+([a-zA-Z0-9_\-\s]+?)\s+folder\s+in\s+downloads",
            stripped,
            re.I,
        )
        if m:
            folder_name = m.group(1).strip()
            target = f"Downloads/{folder_name}"

    # 4. 'in/to/into downloads\<name>' or 'downloads/<name>' (handling spaces and folder names)
    if not target:
        m = re.search(
            r"(?:in|to|into)\s+((?:downloads|desktop|documents)[\\\/][a-zA-Z0-9_\-\s\.]+?)(?:\s+folder|\.|$)",
            stripped,
            re.I,
        )
        if m:
            target = m.group(1).strip()

    # 5. 'save it as <file> in <dir>'
    if not target:
        m = re.search(
            r"save\s+(?:it\s+)?as\s+([a-zA-Z0-9_\-\.]+)\s+in\s+([a-zA-Z0-9_\-\\\/\s]+)",
            stripped,
            re.I,
        )
        if m:
            fname = m.group(1).strip()
            dname = m.group(2).strip().rstrip(".")
            target = f"{dname}/{fname}"

    # 6. Sinhala patterns: 'downloads eke <name> folder eke save karanna' or '<name> folder ekata save'
    if not target:
        m = re.search(
            r"(?:downloads\s+eke\s+)?([a-zA-Z0-9_\-]+(?:\s+[a-zA-Z0-9_\-]+)?)\s+(?:folder\s+eke|folder\s+ekata|ekata|eke)\s+save",
            stripped,
            re.I,
        )
        if m:
            extracted = m.group(1).strip()
            cleaned = re.sub(
                r"\b(downloads|eke|folder|ekata|karanna|danna)\b",
                "",
                extracted,
                flags=re.I,
            ).strip()
            if cleaned:
                target = f"Downloads/{cleaned}" if "downloads" in lower else cleaned

    # 7. Sinhala: 'save karanna downloads eke <name> folder ekata'
    if not target and any(
        k in lower for k in ("save karanna", "save karapan", "save danna")
    ):
        m = re.search(
            r"save\s+(?:karanna|karapan|danna)\s+(?:downloads\s+eke\s+)?([a-zA-Z0-9_\-]+(?:\s+[a-zA-Z0-9_\-]+)?)\s*(?:folder\s+ekata|folder\s+eke|ekata|eke)?",
            stripped,
            re.I,
        )
        if m:
            extracted = m.group(1).strip()
            cleaned = re.sub(
                r"\b(downloads|eke|folder|ekata|karanna|karapan|danna|aluth)\b",
                "",
                extracted,
                flags=re.I,
            ).strip()
            if cleaned:
                target = f"Downloads/{cleaned}" if "downloads" in lower else cleaned

    # 8. 'in <dir> folder' or 'to <dir> folder'
    if not target:
        m = re.search(r"(?:in|to|into)\s+([a-zA-Z0-9_\-\s]+?)\s+folder", stripped, re.I)
        if m:
            cand = m.group(1).strip()
            cleaned = re.sub(
                r"\b(the|a|an|this|that|my)\b", "", cand, flags=re.I
            ).strip()
            if cleaned and cleaned.lower() not in (
                "it",
                "this",
                "that",
                "code",
                "game",
            ):
                target = f"Downloads/{cleaned}" if "downloads" in lower else cleaned

    # 9. 'save <path>' (direct path argument)
    if not target and lower.startswith("save "):
        cand = stripped[5:].strip()
        cleaned = re.sub(
            r"\b(it|this|that|the|a|an|file|code|game|folder|now|karanna|karapan)\b",
            "",
            cand,
            flags=re.I,
        ).strip()
        if cleaned:
            target = cleaned

    # Default to Downloads if no specific folder was given
    if not target or target.lower() in (
        "it",
        "this",
        "that",
        "file",
        "code",
        "game",
        "now",
        "folder",
    ):
        if "downloads" in lower:
            target = "Downloads"
        elif "desktop" in lower:
            target = "Desktop"
        elif "documents" in lower:
            target = "Documents"
        else:
            target = "Downloads"

    # Clean trailing punctuation and keywords
    target = re.sub(r"[\.\,\;\:\?\!]+$", "", target).strip()
    target = re.sub(r"\s+folder$", "", target, flags=re.I).strip()
    return target
