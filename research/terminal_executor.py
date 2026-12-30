"""Tiered PowerShell & CMD Terminal Task Executor for HUGUR AI.

Provides safe Windows / cross-platform terminal automation for CLI & Desktop:
- Fail-closed catastrophic / credential-theft command blocklist (always denied).
- Tier 1 (instant read-only): read-only telemetry (`Get-Process`, `Get-Service`,
  `ipconfig`, `systeminfo`, `git status`, `ollama list`, etc.).
- Tier 2 (HITL-gated general terminal): general PowerShell (`/ps`) & CMD (`/cmd`)
  tasks staged with explicit Approve & Execute confirmation (or executed cleanly
  once approved), returning formatted stdout/stderr, exit code & graphical output.

Error handling convention: assessment functions (`assess_terminal_command`,
`extract_permission_prefix`, `is_session_allowed`) return `Tuple[bool, str]` or
`Tuple[str, str]` (or `bool`); execution functions (`run_terminal_task`,
`start_dev_server_task`, `stop_dev_server`) return `Dict[str, Any]` with a
`'success'` key. Expected failure modes do not raise exceptions.
"""

from __future__ import annotations

import collections
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

if __package__ == "research":
    from research import ingest, net_guard
    from research.subprocess_win32 import no_window_kwargs
else:
    import ingest
    import net_guard
    from subprocess_win32 import no_window_kwargs

_CHAIN_TOKENS = (
    "&&",
    "&",
    "||",
    ";",
    ">",
    "<",
    "`",
    "$(",
    "@(",
    "${",
    "{",
    "}",
    "^",
    "%",
    "!",
    "\n",
    "\r",
    "\0",
)
_FORBIDDEN_SINGLE_CHARS = frozenset({"&", ";", ">", "<", "`", "{", "}", "^", "%", "!"})
_FORBIDDEN_MULTI_TOKENS = ("$(", "@(", "${", "||")
_UNICODE_LINE_SEPS = frozenset({"\u0085", "\u2028", "\u2029"})
_SAFE_CMD_ARGS_RE = re.compile(r"^[A-Za-z0-9 \t_./:=,-]+$")

_BARE_INTERPRETERS = frozenset(
    {
        "python",
        "python3",
        "py",
        "node",
        "powershell",
        "pwsh",
        "cmd",
        "sh",
        "bash",
    }
)
_PYTHON_INTERPRETERS = frozenset({"python", "python3", "py"})
_MULTI_TOKEN_PREFIX_TOOLS = frozenset({"npm", "pnpm", "yarn", "cargo", "git"})
_VALID_PY_MODULE_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$")

_SAFE_PS_PIPE_STAGES = frozenset(
    {
        "select-object",
        "select",
        "sort-object",
        "sort",
        "format-table",
        "ft",
        "format-list",
        "fl",
        "where-object",
        "where",
    }
)
_PS_UNSAFE_STAGE_CHARS = frozenset({"(", ")", "{", "}", "@", "$", '"', "'"})


@dataclass(frozen=True)
class _ParsedCommand:
    ok: bool
    stages: tuple[tuple[str, ...], ...] = ()
    reason: str = ""


def _parse_terminal_command(
    command: str, *, allow_pipes: bool = False
) -> _ParsedCommand:
    """Fail-closed tokenizer for CMD/PowerShell commands used by policy & prefix checks."""
    if not isinstance(command, str):
        return _ParsedCommand(ok=False, reason="Non-string terminal command.")

    for ch in command:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in _UNICODE_LINE_SEPS:
            return _ParsedCommand(
                ok=False, reason="Control or newline characters are not permitted."
            )

    cmd = command.strip()
    if not cmd:
        return _ParsedCommand(ok=False, reason="Empty terminal command.")

    for ch in cmd:
        if ch in _FORBIDDEN_SINGLE_CHARS:
            return _ParsedCommand(
                ok=False, reason=f"Disallowed shell metacharacter '{ch}'."
            )
    for seq in _FORBIDDEN_MULTI_TOKENS:
        if seq in cmd:
            return _ParsedCommand(
                ok=False, reason=f"Disallowed shell operator '{seq}'."
            )

    if not allow_pipes and "|" in cmd:
        return _ParsedCommand(ok=False, reason="Pipe operator '|' is not permitted.")

    stages: list[tuple[str, ...]] = []
    cur_stage: list[str] = []
    cur_tok: list[str] = []
    tok_started = False
    in_quote: str | None = None

    for ch in cmd:
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            else:
                cur_tok.append(ch)
            continue

        if ch in ('"', "'"):
            in_quote = ch
            tok_started = True
        elif ch == "|":
            if tok_started:
                cur_stage.append("".join(cur_tok))
                cur_tok = []
                tok_started = False
            if not cur_stage:
                return _ParsedCommand(ok=False, reason="Empty pipeline stage.")
            stages.append(tuple(cur_stage))
            cur_stage = []
        elif ch == " ":
            if tok_started:
                cur_stage.append("".join(cur_tok))
                cur_tok = []
                tok_started = False
        else:
            cur_tok.append(ch)
            tok_started = True

    if in_quote is not None:
        return _ParsedCommand(ok=False, reason="Unclosed quote in command.")
    if tok_started:
        cur_stage.append("".join(cur_tok))
    if not cur_stage:
        return _ParsedCommand(ok=False, reason="Empty pipeline stage.")
    stages.append(tuple(cur_stage))

    if not allow_pipes and len(stages) > 1:
        return _ParsedCommand(ok=False, reason="Pipelines are not permitted.")

    return _ParsedCommand(ok=True, stages=tuple(stages))


def _is_safe_ps_readonly_stage(stage: tuple[str, ...], *, is_first: bool) -> bool:
    if not stage:
        return False
    cmdlet = stage[0].lower()
    if is_first:
        if cmdlet not in _SAFE_PS_PREFIXES:
            return False
    else:
        if cmdlet not in _SAFE_PS_PIPE_STAGES:
            return False
    for tok in stage:
        if any(ch in _PS_UNSAFE_STAGE_CHARS for ch in tok):
            return False
    if not is_first and cmdlet in ("where-object", "where"):
        for arg in stage[1:]:
            if arg.lower().startswith("-filter"):
                return False
    return True


_SESSION_ALLOW_LOCK = threading.Lock()
_SESSION_ALLOWED_PREFIXES: dict[str, set[str]] = {}

_DEV_SERVER_LOCK = threading.Lock()
_ACTIVE_DEV_SERVERS: dict[str, dict[str, Any]] = {}

_DEV_SERVER_RE = re.compile(
    r"(?i)^(?:npm\s+run\s+(?:dev|start|serve|preview)|pnpm\s+(?:run\s+)?(?:dev|start)|yarn\s+(?:dev|start)|"
    r"npx\s+(?:vite|next|astro|remix)|vite\b|next\s+dev\b|uvicorn\b|python\s+-m\s+http\.server\b|flask\s+run\b)"
)

_DEV_URL_RE = re.compile(
    r"https?://(?:127\.0\.0\.1|localhost|0\.0\.0\.0):\d{2,5}(?:/[^\s\"'<>]*)?",
    re.IGNORECASE,
)
_PORT_HINT_RE = re.compile(
    r"(?i)(?:listening\s+(?:on\s+)?(?:port\s+)?|localhost:|127\.0\.0\.1:|0\.0\.0\.0:|port\s*[:=]\s*)(\d{2,5})\b"
)


def _normalize_dev_url(raw_url: str) -> str:
    u = (raw_url or "").strip().rstrip(".,;)")
    u = re.sub(r"^(https?://)0\.0\.0\.0:", r"\g<1>127.0.0.1:", u, flags=re.IGNORECASE)
    return u


def _probe_tcp_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    if port < 1024 or port > 65535:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _detect_descendant_listening_url(
    root_pid: int,
    raw_out: str,
    work_dir: Path,
    probe_timeout: float = 2.0,
) -> str:
    """Detect local URL from server stdout, listening descendant TCP sockets, or open dev port hints."""
    m_url = _DEV_URL_RE.search(raw_out or "")
    if m_url:
        return _normalize_dev_url(m_url.group(0))

    for pm in _PORT_HINT_RE.finditer(raw_out or ""):
        try:
            p_num = int(pm.group(1))
            if _probe_tcp_open(p_num):
                return f"http://127.0.0.1:{p_num}"
        except Exception:
            _log.debug("descendant port hint check failed", exc_info=True)

    if sys.platform == "win32" and root_pid > 0 and probe_timeout > 0.0:
        try:
            ps_cmd = (
                f"$root = {int(root_pid)}; "
                "$all = Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CreationDate; "
                "$rootProc = $all | Where-Object { [int]$_.ProcessId -eq $root } | Select-Object -First 1; "
                "if ($null -ne $rootProc -and $null -ne $rootProc.CreationDate) { "
                "$created = @{}; $created[$root] = $rootProc.CreationDate; "
                "$changed = $true; "
                "while ($changed) { $changed = $false; foreach ($p in $all) { "
                "$ppid = [int]$p.ParentProcessId; $pidVal = [int]$p.ProcessId; "
                "if ($created.ContainsKey($ppid) -and -not $created.ContainsKey($pidVal) "
                "-and $null -ne $p.CreationDate -and $p.CreationDate -ge $created[$ppid]) { "
                "$created[$pidVal] = $p.CreationDate; $changed = $true } } }; "
                "Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
                "Where-Object { $created.ContainsKey([int]$_.OwningProcess) -and "
                "($_.LocalAddress -in @('127.0.0.1','0.0.0.0','::1','::')) } | "
                "Select-Object -ExpandProperty LocalPort }"
            )
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                **no_window_kwargs(
                    {
                        "capture_output": True,
                        "text": True,
                        "timeout": probe_timeout,
                        "check": False,
                    }
                ),
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                for tok in proc.stdout.split():
                    if tok.strip().isdigit():
                        p_num = int(tok.strip())
                        if 1024 <= p_num <= 65535 and _probe_tcp_open(p_num):
                            return f"http://127.0.0.1:{p_num}"
        except Exception:
            _log.debug("descendant port detection failed", exc_info=True)

    return ""


_LOOPBACK_PREVIEW_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_PREVIEW_REDIRECTS = 3


class _LoopbackRedirectBlocked(ValueError):
    """Raised when a loopback preview target or redirect leaves the loopback allowlist."""


def _preview_origin(parsed: urllib.parse.SplitResult) -> tuple[str, str, int]:
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise _LoopbackRedirectBlocked("Invalid port in preview URL.") from exc
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, int(port))


def _validate_loopback_preview_url(
    raw_url: str,
    *,
    expected_origin: tuple[str, str, int] | None = None,
    extra_blocked_ports: Iterable[int] | None = None,
) -> str:
    """Validate that a preview URL uses http:// on a strictly allowlisted loopback host and non-forbidden port."""
    candidate = str(raw_url or "").strip()
    if not candidate:
        raise _LoopbackRedirectBlocked("Empty preview URL.")
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme.lower() != "http":
        raise _LoopbackRedirectBlocked(
            "Web preview inspection is restricted strictly to loopback dev servers."
        )
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_PREVIEW_HOSTS:
        raise _LoopbackRedirectBlocked(
            f"Web preview inspection is restricted strictly to loopback dev servers (blocked '{host or 'unknown'}')."
        )
    origin = _preview_origin(parsed)
    forbidden_port, port_reason = net_guard.is_forbidden_loopback_port(
        origin[2], extra_blocked_ports=extra_blocked_ports
    )
    if forbidden_port:
        raise _LoopbackRedirectBlocked(port_reason)
    if expected_origin is not None and origin != expected_origin:
        raise _LoopbackRedirectBlocked(
            "Web preview redirect across origin or port boundaries is blocked."
        )
    net_guard.validate_url(candidate, allow_loopback=True)
    return candidate


class _LoopbackOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validates every HTTP 3xx redirect target against the same-origin loopback preview allowlist."""

    max_redirections = _MAX_PREVIEW_REDIRECTS
    max_repeats = _MAX_PREVIEW_REDIRECTS + 1

    def __init__(
        self,
        max_hops: int = _MAX_PREVIEW_REDIRECTS,
        expected_origin: tuple[str, str, int] | None = None,
        extra_blocked_ports: Iterable[int] | None = None,
    ) -> None:
        self._max_hops = max(0, int(max_hops))
        self._hops = 0
        self._expected_origin = expected_origin
        self._extra_blocked_ports = (
            tuple(extra_blocked_ports) if extra_blocked_ports is not None else None
        )

    def http_error_302(self, req, fp, code, msg, headers):
        raw_loc = headers.get("location") or headers.get("uri")
        if raw_loc is not None:
            self._hops += 1
            if self._hops > self._max_hops:
                if fp is not None:
                    fp.close()
                raise _LoopbackRedirectBlocked(
                    f"Preview redirect limit exceeded (max {self._max_hops} hops)."
                )
            resolved_url = urllib.parse.urljoin(req.full_url, str(raw_loc).strip())
            try:
                _validate_loopback_preview_url(
                    resolved_url,
                    expected_origin=self._expected_origin,
                    extra_blocked_ports=self._extra_blocked_ports,
                )
            except Exception:
                if fp is not None:
                    fp.close()
                raise
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_url = urllib.parse.urljoin(req.full_url, str(newurl or "").strip())
        _validate_loopback_preview_url(
            resolved_url,
            expected_origin=self._expected_origin,
            extra_blocked_ports=self._extra_blocked_ports,
        )
        return super().redirect_request(req, fp, code, msg, headers, resolved_url)


def inspect_loopback_web_preview(
    url: str,
    timeout: float = 2.5,
    *,
    extra_blocked_ports: Iterable[int] | None = None,
) -> dict[str, Any]:
    """Fetch a loopback URL safely to verify HTTP status, page title, and script/canvas presence."""
    clean_url = _normalize_dev_url(url)
    if not clean_url:
        return {"ok": False, "error": "No URL to inspect."}
    blocked_ports = (
        tuple(extra_blocked_ports) if extra_blocked_ports is not None else None
    )
    try:
        _validate_loopback_preview_url(clean_url, extra_blocked_ports=blocked_ports)
        expected_origin = _preview_origin(urllib.parse.urlsplit(clean_url))
        req = urllib.request.Request(
            clean_url, headers={"User-Agent": "HUGUR-WebPreview/1.0"}
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _LoopbackOnlyRedirectHandler(
                expected_origin=expected_origin,
                extra_blocked_ports=blocked_ports,
            ),
        )
        with opener.open(req, timeout=timeout) as resp:
            final_url = str(getattr(resp, "geturl", lambda: clean_url)() or clean_url)
            _validate_loopback_preview_url(
                final_url,
                expected_origin=expected_origin,
                extra_blocked_ports=blocked_ports,
            )
            status = int(getattr(resp, "status", 200) or 200)
            raw_html = resp.read(32768).decode("utf-8", errors="replace")
        m_title = re.search(r"<title[^>]*>([\s\S]*?)</title>", raw_html, re.IGNORECASE)
        title = (
            re.sub(r"\s+", " ", m_title.group(1)).strip() if m_title else "(no title)"
        )
        has_canvas = bool(re.search(r"<canvas\b", raw_html, re.IGNORECASE))
        has_script = bool(re.search(r"<script\b", raw_html, re.IGNORECASE))
        return {
            "ok": 200 <= status < 300,
            "url": clean_url,
            "status_code": status,
            "title": title[:120],
            "has_canvas": has_canvas,
            "has_script": has_script,
            "bytes_read": len(raw_html),
        }
    except (_LoopbackRedirectBlocked, net_guard.UrlRejected) as exc:
        return {"ok": False, "url": clean_url, "error": str(exc), "blocked": True}
    except Exception as exc:
        return {"ok": False, "url": clean_url, "error": str(exc)}


# Strictly blocked catastrophic / credential-extraction / remote-cradle patterns
_CATASTROPHIC_PATTERNS = (
    re.compile(r"(?i)\bnetsh\b.*\bkey\s*=\s*clear\b"),
    re.compile(r"(?i)\b(?:format(?!-(?:table|list)\b)|diskpart|bcdedit)\b"),
    re.compile(r"(?i)\bcipher\s+/w\b"),
    re.compile(r"(?i)\breg\s+(?:save|export)\s+hklm\\(?:sam|security|system)\b"),
    re.compile(
        r"(?i)(?:iex|invoke-expression)\s*\(.*(?:iwr|invoke-webrequest|curl|wget|net\.webclient)"
    ),
    re.compile(
        r"(?i)(?:remove-item|rm|del|rmdir|rd)\s+.*?(?:[A-Za-z]:\\(?:\s|$|\*)|-recurse\s+[A-Za-z]:\\Windows)"
    ),
    re.compile(r"(?i)\b(?:mimikatz|procdump|lsass)\b"),
)

_SAFE_PS_PREFIXES = (
    "get-process",
    "get-service",
    "get-netadapter",
    "get-netipaddress",
    "get-netipconfiguration",
    "get-volume",
    "get-disk",
    "get-computerinfo",
    "get-ciminstance",
    "get-date",
    "get-location",
    "get-uptime",
)

_SAFE_CMD_EXACT_PREFIXES = (
    "ipconfig",
    "systeminfo",
    "tasklist",
    "whoami",
    "hostname",
    "ver",
    "netstat -ano",
    "netstat -an",
    "arp -a",
    "route print",
    "getmac",
    "python --version",
    "pip list",
    "node -v",
    "npm -v",
    "cargo --version",
    "rustc --version",
    "ollama list",
    "ollama ps",
    "git --version",
)

_GIT_STATUS_SAFE_SHORT_FLAGS = frozenset({"s", "b", "v", "z"})
_GIT_STATUS_SAFE_LONG_FLAGS = frozenset(
    {
        "--short",
        "--long",
        "--porcelain",
        "--porcelain=v1",
        "--porcelain=v2",
        "--porcelain=1",
        "--porcelain=2",
        "--branch",
        "--no-branch",
        "--show-stash",
        "--ahead-behind",
        "--no-ahead-behind",
        "--renames",
        "--no-renames",
        "--ignored",
        "--ignored=traditional",
        "--ignored=no",
        "--ignored=matching",
        "--untracked-files",
        "--untracked-files=no",
        "--untracked-files=normal",
        "--untracked-files=all",
        "--verbose",
        "--column",
        "--no-column",
    }
)
_GIT_STATUS_UNTRACKED_SHORT_FLAGS = frozenset({"-u", "-uno", "-unormal", "-uall"})

_GIT_BRANCH_SAFE_SHORT_FLAGS = frozenset({"a", "r", "v", "i"})
_GIT_BRANCH_SAFE_LONG_FLAGS = frozenset(
    {
        "--list",
        "--all",
        "--remotes",
        "--verbose",
        "--show-current",
        "--merged",
        "--no-merged",
        "--abbrev",
        "--no-abbrev",
        "--color",
        "--no-color",
        "--color=never",
        "--color=always",
        "--color=auto",
        "--ignore-case",
    }
)
_GIT_ABBREV_FLAG_RE = re.compile(r"^--abbrev=\d+$")

_GIT_LOG_SAFE_FLAGS = frozenset(
    {
        "--oneline",
        "--stat",
        "--shortstat",
        "--numstat",
        "--name-only",
        "--name-status",
        "--graph",
        "--decorate",
        "--no-decorate",
        "--decorate=short",
        "--decorate=full",
        "--decorate=auto",
        "--decorate=no",
        "--abbrev-commit",
        "--no-abbrev-commit",
        "--all",
        "--merges",
        "--no-merges",
        "--first-parent",
        "--reverse",
        "--no-patch",
        "-s",
        "--color=never",
        "--color=always",
        "--color=auto",
        "--no-color",
        "--date=short",
        "--date=iso",
        "--date=iso-strict",
        "--date=relative",
        "--date=local",
        "--date=unix",
        "--date=raw",
        "--pretty=oneline",
        "--pretty=short",
        "--pretty=medium",
        "--pretty=full",
        "--pretty=fuller",
        "--pretty=reference",
        "--format=oneline",
        "--format=short",
        "--format=medium",
        "--format=full",
        "--format=fuller",
        "--format=reference",
    }
)

_PYTHON_INTERPRETER_RE = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|py)$")
_PYTHONW_INTERPRETER_RE = re.compile(r"^(?:pythonw(?:\d+(?:\.\d+)*)?|pyw)$")
_SAFE_PYTHON_MODULES = frozenset({"pytest", "unittest"})
_DISALLOWED_SESSION_INTERPRETERS_AND_SHELLS = frozenset(
    {
        "python",
        "python3",
        "py",
        "node",
        "nodejs",
        "deno",
        "bun",
        "bash",
        "sh",
        "zsh",
        "dash",
        "ksh",
        "csh",
        "tcsh",
        "fish",
        "cmd",
        "powershell",
        "pwsh",
        "wsl",
        "perl",
        "ruby",
        "php",
        "lua",
        "wscript",
        "cscript",
        "mshta",
    }
)


def _is_valid_short_flag_cluster(token: str, allowed_chars: frozenset[str]) -> bool:
    """Validates a single-dash short flag or combined cluster (e.g. '-av') against allowed flag chars."""
    if not token.startswith("-") or token.startswith("--") or len(token) < 2:
        return False
    return all(ch in allowed_chars for ch in token[1:])


def _is_safe_git_readonly_command(cmd: str) -> bool:
    """Validates read-only git diagnostics against per-subcommand flag allowlists."""
    if not cmd or not _SAFE_CMD_ARGS_RE.fullmatch(cmd):
        return False
    parts = cmd.split()
    if len(parts) < 2:
        return False
    exe = parts[0].lower()
    if exe not in ("git", "git.exe"):
        return False
    sub = parts[1].lower()
    args = parts[2:]

    if sub == "status":
        for tok in args:
            if (
                tok in _GIT_STATUS_SAFE_LONG_FLAGS
                or tok in _GIT_STATUS_UNTRACKED_SHORT_FLAGS
            ):
                continue
            if _is_valid_short_flag_cluster(tok, _GIT_STATUS_SAFE_SHORT_FLAGS):
                continue
            return False
        return True

    if sub == "branch":
        has_list_flag = "--list" in args
        for tok in args:
            if tok in _GIT_BRANCH_SAFE_LONG_FLAGS or _GIT_ABBREV_FLAG_RE.fullmatch(tok):
                continue
            if _is_valid_short_flag_cluster(tok, _GIT_BRANCH_SAFE_SHORT_FLAGS):
                continue
            if has_list_flag and not tok.startswith("-"):
                continue
            return False
        return True

    if sub == "remote":
        return len(args) == 1 and args[0] in ("-v", "--verbose")

    if sub == "log":
        if not args:
            return False
        if args[0] == "-n":
            if len(args) < 2 or not args[1].isdigit() or int(args[1]) <= 0:
                return False
            rest = args[2:]
        elif (
            args[0].startswith("-n") and args[0][2:].isdigit() and int(args[0][2:]) > 0
        ):
            rest = args[1:]
        else:
            return False
        return all(tok in _GIT_LOG_SAFE_FLAGS for tok in rest)

    return False


def _sanitize_output(text: str, max_chars: int = 6000) -> str:
    clean = ingest.defang_envelope_markers(str(text or "")).strip()
    if ingest.scan_secret_content(clean) is not None:
        clean = re.sub(
            r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"]?[A-Za-z0-9_\-\.]{8,}['\"]?",
            r"\1=<REDACTED>",
            clean,
        )
    if len(clean) > max_chars:
        clean = clean[:max_chars] + "\n... [output truncated]"
    return clean


def _norm_cwd_key(cwd: str | None) -> str:
    if not cwd:
        return "_global_"
    try:
        return str(Path(cwd).resolve()).replace("\\", "/").lower()
    except Exception:
        return str(cwd).replace("\\", "/").lower()


_ALLOWLISTED_STANDALONE_RUNNERS = frozenset(
    {
        "pytest",
        "vitest",
        "jest",
        "ruff",
        "mypy",
        "eslint",
        "tsc",
        "uvicorn",
        "vite",
    }
)
_ALLOWLISTED_JS_SUBCOMMANDS = frozenset(
    {
        "run",
        "test",
        "start",
        "dev",
        "build",
        "lint",
        "typecheck",
        "check",
        "preview",
        "serve",
        "ci",
        "install",
        "add",
        "update",
        "audit",
        "outdated",
        "list",
        "ls",
        "info",
        "view",
        "version",
    }
)
_ALLOWLISTED_CARGO_SUBCOMMANDS = frozenset(
    {
        "build",
        "check",
        "test",
        "clippy",
        "fmt",
        "doc",
        "bench",
        "run",
        "clean",
        "metadata",
        "tree",
        "update",
        "fetch",
        "verify-project",
    }
)
_ALLOWLISTED_SAFE_GIT_SUBCOMMANDS = frozenset(
    {
        "status",
        "diff",
        "log",
        "branch",
        "show",
        "rev-parse",
        "ls-files",
        "remote",
        "tag",
        "blame",
        "shortlog",
        "describe",
        "grep",
        "fetch",
        "add",
        "commit",
        "switch",
        "stash",
    }
)
_ALLOWLISTED_PYTHON_MODULES = frozenset(
    {
        "unittest",
        "pytest",
        "venv",
    }
)
_SAFE_SCRIPT_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9:._-]*$")


def _normalize_executable_name(token: str) -> str:
    """Normalizes an executable token by stripping quotes, path prefixes, and trailing .exe."""
    cleaned = (token or "").strip().strip("\"'")
    if not cleaned:
        return ""
    base = re.split(r"[/\\]", cleaned)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".com", ".ps1"):
        if base.endswith(ext):
            base = base[: -len(ext)].rstrip(".")
            break
    return base


def extract_permission_prefix(command: str) -> str:
    """Extracts a narrow non-chained prefix (e.g. 'npm run dev', 'pytest') from a positive allowlist."""
    parsed = _parse_terminal_command(command, allow_pipes=False)
    if not parsed.ok or len(parsed.stages) != 1:
        return ""
    parts = parsed.stages[0]
    if not parts:
        return ""
    head = _normalize_executable_name(parts[0])
    if not head:
        return ""
    if head in _ALLOWLISTED_STANDALONE_RUNNERS:
        return head
    if head in ("npm", "pnpm", "yarn") and len(parts) >= 2:
        sub = parts[1].lower()
        if sub == "run":
            if len(parts) >= 3:
                script = parts[2].lower()
                if _SAFE_SCRIPT_TOKEN_RE.fullmatch(script):
                    return f"{head} run {script}"
            return ""
        if sub in _ALLOWLISTED_JS_SUBCOMMANDS:
            return f"{head} {sub}"
        return ""
    if head == "cargo" and len(parts) >= 2:
        sub = parts[1].lower()
        if sub in _ALLOWLISTED_CARGO_SUBCOMMANDS:
            return f"cargo {sub}"
        return ""
    if head == "git" and len(parts) >= 2:
        sub = parts[1].lower()
        if sub in _ALLOWLISTED_SAFE_GIT_SUBCOMMANDS:
            return f"git {sub}"
        return ""
    if head in ("python", "python3", "py") and len(parts) >= 3 and parts[1] == "-m":
        mod = parts[2].lower()
        if mod in _ALLOWLISTED_PYTHON_MODULES:
            return f"{head} -m {mod}"
        return ""
    return ""


def allow_prefix_for_session(
    cwd: str | None,
    command: str,
    shell_kind: str = "powershell",
) -> str | None:
    """Registers a validated command prefix for the active workspace session (never bypasses blocked list)."""
    tier, _ = assess_terminal_command(shell_kind, command, cwd=cwd)
    if tier == "blocked":
        return None
    pref = extract_permission_prefix(command)
    if not pref:
        return None
    key = _norm_cwd_key(cwd)
    # Atomic under _SESSION_ALLOW_LOCK: single dict setdefault+add inside the lock.
    with _SESSION_ALLOW_LOCK:
        _SESSION_ALLOWED_PREFIXES.setdefault(key, set()).add(pref)
    return pref


def is_session_allowed(shell_kind: str, command: str, cwd: str | None = None) -> bool:
    """Checks if a safe, non-chained command matches a user-approved prefix for the workspace."""
    _ = shell_kind
    pref = extract_permission_prefix(command)
    if not pref:
        return False
    key = _norm_cwd_key(cwd)
    with _SESSION_ALLOW_LOCK:
        # Copy to an immutable frozenset snapshot inside the lock to prevent TOCTOU races.
        snapshot: frozenset[str] = frozenset(_SESSION_ALLOWED_PREFIXES.get(key) or ())
    return pref in snapshot


def clear_session_allowlist(cwd: str | None = None) -> None:
    # Atomic under _SESSION_ALLOW_LOCK: entire clear/pop executes within the lock.
    with _SESSION_ALLOW_LOCK:
        if cwd is None:
            _SESSION_ALLOWED_PREFIXES.clear()
        else:
            _SESSION_ALLOWED_PREFIXES.pop(_norm_cwd_key(cwd), None)


def is_dev_server_command(command: str) -> bool:
    parsed = _parse_terminal_command(command, allow_pipes=False)
    if not parsed.ok or len(parsed.stages) != 1:
        return False
    canonical = " ".join(parsed.stages[0])
    return bool(_DEV_SERVER_RE.search(canonical))


def assess_terminal_command(
    shell_kind: str, command: str, cwd: str | None = None
) -> tuple[str, str]:
    """Returns ('blocked'|'readonly'|'session_allowed'|'confirm_required', reason)."""
    raw_cmd = command if isinstance(command, str) else ""
    cmd = raw_cmd.strip()
    if not cmd:
        return "blocked", "Empty terminal command."
    for pat in _CATASTROPHIC_PATTERNS:
        if pat.search(raw_cmd):
            return (
                "blocked",
                f"Blocked unsafe system or credential-extraction command pattern ({pat.pattern[:48]}).",
            )

    is_ps = (shell_kind or "").lower() == "powershell"
    parsed = _parse_terminal_command(raw_cmd, allow_pipes=is_ps)
    if not parsed.ok:
        return "confirm_required", f"Command requires user approval ({parsed.reason})"

    has_quotes = ('"' in raw_cmd) or ("'" in raw_cmd)
    if len(parsed.stages) == 1:
        stage0 = parsed.stages[0]
        canonical = " ".join(stage0).lower()
        has_grouping = any(ch in tok for tok in stage0 for ch in ("(", ")"))
        if (
            not has_grouping
            and not has_quotes
            and any(
                canonical == p
                or (
                    canonical.startswith(p + " ")
                    and bool(_SAFE_CMD_ARGS_RE.fullmatch(canonical[len(p) :]))
                )
                for p in _SAFE_CMD_EXACT_PREFIXES
            )
        ):
            return "readonly", "Allowlisted read-only diagnostic command."
        if _is_safe_git_readonly_command(raw_cmd):
            return "readonly", "Allowlisted read-only git diagnostic command."
        if (
            is_ps
            and not has_quotes
            and _is_safe_ps_readonly_stage(stage0, is_first=True)
        ):
            return "readonly", "Read-only PowerShell Get-* cmdlet."
        if is_session_allowed(shell_kind, raw_cmd, cwd=cwd):
            return "session_allowed", "Approved for this workspace session."
    elif (
        is_ps
        and not has_quotes
        and _is_safe_ps_readonly_stage(parsed.stages[0], is_first=True)
    ):
        if all(
            _is_safe_ps_readonly_stage(st, is_first=False) for st in parsed.stages[1:]
        ):
            return "readonly", "Read-only PowerShell inspection pipeline."

    return (
        "confirm_required",
        "Mutating or general terminal execution requires user approval.",
    )


def start_dev_server_task(
    command: str,
    shell_kind: str = "powershell",
    cwd: str | None = None,
    approved: bool = False,
    startup_wait: float = 3.5,
) -> dict[str, Any]:
    """Starts a long-running dev server (npm run dev, vite, uvicorn) cleanly in background with startup capture."""
    tier, reason = assess_terminal_command(shell_kind, command, cwd=cwd)
    if tier == "blocked":
        return {"success": False, "kind": "terminal", "blocked": True, "error": reason}
    if tier not in ("readonly", "session_allowed") and not approved:
        return {
            "success": False,
            "kind": "terminal_dev_server",
            "command": command,
            "shell": shell_kind,
            "needs_confirmation": True,
            "reason": reason,
        }

    work_dir = (
        Path(cwd).resolve() if (cwd and Path(cwd).is_dir()) else Path.cwd().resolve()
    )
    if shell_kind == "cmd":
        argv = (
            ["cmd.exe", "/d", "/s", "/c", command]
            if sys.platform == "win32"
            else ["sh", "-c", command]
        )
    else:
        argv = (
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                command,
            ]
            if sys.platform == "win32"
            else ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
        )

    try:
        kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if sys.platform != "win32":
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **no_window_kwargs(kwargs))

        lines: collections.deque[str] = collections.deque(maxlen=200)
        server_lock = threading.Lock()
        url_state: dict[str, str] = {"url": ""}
        url_evt = threading.Event()
        done_evt = threading.Event()
        wake_evt = threading.Event()

        def _reader() -> None:
            try:
                if proc.stdout:
                    for raw_ln in proc.stdout:
                        line = raw_ln.rstrip("\r\n")
                        captured_now = False
                        with server_lock:
                            lines.append(line)
                            need_url = not url_state["url"]
                        if need_url:
                            m_url = _DEV_URL_RE.search(line)
                            if m_url:
                                candidate = _normalize_dev_url(m_url.group(0))
                                if candidate:
                                    with server_lock:
                                        if not url_state["url"]:
                                            url_state["url"] = candidate
                                            captured_now = True
                        if captured_now:
                            url_evt.set()
                            wake_evt.set()
            except Exception:
                _log.debug("dev server stdout reader error", exc_info=True)
            finally:
                if proc.stdout:
                    try:
                        proc.stdout.close()
                    except Exception:
                        _log.debug("dev server stdout close error", exc_info=True)
                done_evt.set()
                wake_evt.set()

        t = threading.Thread(target=_reader, daemon=True)
        t.start()

        def _probe_with_budget(raw_snapshot: str, *, allow_pid_probe: bool) -> str:
            rem = max(0.0, deadline - time.monotonic())
            if allow_pid_probe and rem >= 0.2:
                return _detect_descendant_listening_url(
                    proc.pid, raw_snapshot, work_dir, probe_timeout=min(2.0, rem)
                )
            return _detect_descendant_listening_url(
                0, raw_snapshot, work_dir, probe_timeout=0.0
            )

        def _reap_if_exiting() -> int | None:
            rc_now = proc.poll()
            if rc_now is not None:
                return rc_now
            try:
                return proc.wait(timeout=0.5)
            except Exception:
                _log.debug("dev server still running after stdout EOF", exc_info=True)
                return proc.poll()

        wait_budget = max(1.2, min(startup_wait, 4.5))
        start_ts = time.monotonic()
        deadline = start_ts + wait_budget
        pid_probe_after = start_ts + min(1.5, wait_budget * 0.6)
        pid_probe_attempted = False
        detected_url = ""
        while True:
            with server_lock:
                detected_url = url_state["url"]
                snapshot = list(lines)
            if detected_url:
                break
            if done_evt.is_set():
                exited_rc = _reap_if_exiting()
                detected_url = _probe_with_budget(
                    "\n".join(snapshot), allow_pid_probe=(exited_rc is None)
                )
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            wake_evt.wait(timeout=min(0.45, remaining))
            with server_lock:
                detected_url = url_state["url"]
                snapshot = list(lines)
            if detected_url:
                break
            if done_evt.is_set():
                exited_rc = _reap_if_exiting()
                detected_url = _probe_with_budget(
                    "\n".join(snapshot), allow_pid_probe=(exited_rc is None)
                )
                break
            now_ts = time.monotonic()
            should_pid_probe = (
                not pid_probe_attempted
                and proc.poll() is None
                and now_ts >= pid_probe_after
                and (deadline - now_ts) >= 0.5
            )
            if should_pid_probe:
                pid_probe_attempted = True
            detected_url = _probe_with_budget(
                "\n".join(snapshot), allow_pid_probe=should_pid_probe
            )
            if detected_url:
                break

        with server_lock:
            if url_state["url"]:
                detected_url = url_state["url"]
            elif detected_url:
                url_state["url"] = detected_url
            snapshot = list(lines)

        full_out = "\n".join(snapshot)
        raw_out = "\n".join(snapshot[-25:])
        rc = proc.poll()
        if rc is None and done_evt.is_set():
            rc = _reap_if_exiting()
        if not detected_url and rc is None and not pid_probe_attempted:
            detected_url = _probe_with_budget(full_out, allow_pid_probe=True)
            if detected_url:
                with server_lock:
                    if url_state["url"]:
                        detected_url = url_state["url"]
                    else:
                        url_state["url"] = detected_url

        clean_out = _sanitize_output(raw_out, max_chars=2500)
        preview_info = (
            inspect_loopback_web_preview(detected_url) if detected_url else {}
        )

        if rc is not None and rc != 0:
            t.join(timeout=0.5)
            return {
                "success": False,
                "kind": "terminal",
                "shell": shell_kind,
                "command": command,
                "cwd": str(work_dir),
                "exit_code": rc,
                "stdout": clean_out,
                "error": f"Dev server exited immediately with code {rc}.",
                "markdown": f"### Dev Server Failed (`exit {rc}`)\n\n```text\n{clean_out or 'No output'}\n```",
            }

        server_id = f"srv_{uuid.uuid4().hex[:8]}"
        with _DEV_SERVER_LOCK:
            # Prune exited servers & keep max 4 live handles
            dead = [
                k
                for k, v in _ACTIVE_DEV_SERVERS.items()
                if v["proc"].poll() is not None
            ]
            for dk in dead:
                _ACTIVE_DEV_SERVERS.pop(dk, None)
            _ACTIVE_DEV_SERVERS[server_id] = {
                "server_id": server_id,
                "pid": proc.pid,
                "proc": proc,
                "command": command,
                "cwd": str(work_dir),
                "url": detected_url,
                "url_state": url_state,
                "lock": server_lock,
                "lines": lines,
                "reader_thread": t,
                "started_at": time.time(),
            }

        url_note = (
            f"\n- **Local URL**: [{detected_url}]({detected_url})"
            if detected_url
            else "\n- **Port Check**: Listening port is initializing; click **Check Link / Refresh** or **Open Preview**."
        )
        preview_note = (
            f"\n- **Live Page Check**: HTTP {preview_info.get('status_code')} · Title `{preview_info.get('title')}`"
            if preview_info.get("ok")
            else ""
        )
        return {
            "success": True,
            "kind": "terminal_dev_server",
            "server_id": server_id,
            "pid": proc.pid,
            "url": detected_url,
            "preview": preview_info,
            "command": command,
            "shell": shell_kind,
            "cwd": str(work_dir),
            "stdout": clean_out,
            "summary": f"Dev server running (PID {proc.pid})"
            + (f" at {detected_url}" if detected_url else ""),
            "markdown": (
                f"### Dev Server Running (`{command}`)\n\n"
                f"- **PID**: `{proc.pid}` | **Workspace**: `{work_dir}`{url_note}{preview_note}\n\n"
                f"```text\n{clean_out or 'Server started in background.'}\n```"
            ),
        }
    except Exception as exc:
        return {"success": False, "kind": "terminal", "error": str(exc)}


def get_dev_server_status(server_id: str) -> dict[str, Any]:
    """Re-probe stdout and descendant listening ports of an active background dev server."""
    with _DEV_SERVER_LOCK:
        rec = _ACTIVE_DEV_SERVERS.get(server_id)
    if not rec:
        return {"success": False, "error": f"Dev server '{server_id}' not found."}
    proc = rec["proc"]
    running = proc.poll() is None
    server_lock = rec.get("lock")
    url_state = rec.get("url_state")
    if server_lock is not None:
        with server_lock:
            snapshot = list(rec.get("lines") or ())
            captured_url = (
                (url_state.get("url") or "") if isinstance(url_state, dict) else ""
            )
    else:
        snapshot = list(rec.get("lines") or ())
        captured_url = (
            (url_state.get("url") or "") if isinstance(url_state, dict) else ""
        )

    full_out = "\n".join(snapshot)
    raw_out = "\n".join(snapshot[-25:])
    url = captured_url or rec.get("url") or ""
    if running and not url:
        url = _detect_descendant_listening_url(rec["pid"], full_out, Path(rec["cwd"]))
    if url:
        if server_lock is not None and isinstance(url_state, dict):
            with server_lock:
                if url_state.get("url"):
                    url = url_state["url"]
                else:
                    url_state["url"] = url
        with _DEV_SERVER_LOCK:
            if server_id in _ACTIVE_DEV_SERVERS:
                _ACTIVE_DEV_SERVERS[server_id]["url"] = url
    preview = inspect_loopback_web_preview(url) if (running and url) else {}
    return {
        "success": True,
        "server_id": server_id,
        "pid": rec["pid"],
        "running": running,
        "url": url,
        "preview": preview,
        "stdout": _sanitize_output(raw_out, max_chars=2500),
    }


def stop_dev_server(server_id: str) -> dict[str, Any]:
    with _DEV_SERVER_LOCK:
        rec = _ACTIVE_DEV_SERVERS.pop(server_id, None)
    if not rec:
        return {
            "success": False,
            "error": f"Dev server '{server_id}' not found or already stopped.",
        }
    proc = rec["proc"]
    try:
        if proc.poll() is None:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    **no_window_kwargs(
                        {"capture_output": True, "timeout": 6.0, "check": False}
                    ),
                    check=False,
                )
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    _log.debug(
                        "dev server wait after taskkill timed out", exc_info=True
                    )
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:
                    _log.debug(
                        "dev server killpg SIGTERM failed; falling back to proc.terminate()",
                        exc_info=True,
                    )
                    proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    _log.debug(
                        "dev server did not exit after SIGTERM; escalating to SIGKILL",
                        exc_info=True,
                    )
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        _log.debug(
                            "dev server killpg SIGKILL failed; falling back to proc.kill()",
                            exc_info=True,
                        )
                        proc.kill()
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        _log.debug(
                            "dev server wait after SIGKILL timed out", exc_info=True
                        )
        reader_thread = rec.get("reader_thread")
        if isinstance(reader_thread, threading.Thread) and reader_thread.is_alive():
            reader_thread.join(timeout=2.0)
        return {
            "success": True,
            "server_id": server_id,
            "summary": f"Stopped dev server `{rec['command']}`.",
        }
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def list_dev_servers() -> list[dict[str, Any]]:
    with _DEV_SERVER_LOCK:
        dead = [
            k for k, v in _ACTIVE_DEV_SERVERS.items() if v["proc"].poll() is not None
        ]
        for dk in dead:
            _ACTIVE_DEV_SERVERS.pop(dk, None)
        records = list(_ACTIVE_DEV_SERVERS.values())
    result: list[dict[str, Any]] = []
    for v in records:
        server_lock = v.get("lock")
        url_state = v.get("url_state")
        if server_lock is not None and isinstance(url_state, dict):
            with server_lock:
                url = url_state.get("url") or v.get("url") or ""
        else:
            url = v.get("url") or ""
        result.append(
            {
                "server_id": v["server_id"],
                "pid": v["pid"],
                "command": v["command"],
                "cwd": v["cwd"],
                "url": url,
            }
        )
    return result


def run_terminal_task(
    command: str,
    shell_kind: str = "powershell",
    cwd: str | None = None,
    approved: bool = False,
    timeout: float = 25.0,
) -> dict[str, Any]:
    """Executes PowerShell (`-NoProfile -NonInteractive -Command`) or CMD safely."""
    tier, reason = assess_terminal_command(shell_kind, command, cwd=cwd)
    if tier == "blocked":
        return {
            "success": False,
            "kind": "terminal",
            "shell": shell_kind,
            "command": command,
            "blocked": True,
            "error": reason,
            "markdown": f"### Terminal Policy Block\n\n- **Reason**: {reason}",
        }
    if tier == "confirm_required" and not approved:
        return {
            "success": False,
            "kind": "terminal",
            "shell": shell_kind,
            "command": command,
            "needs_confirmation": True,
            "reason": reason,
        }
    if is_dev_server_command(command):
        return start_dev_server_task(
            command=command,
            shell_kind=shell_kind,
            cwd=cwd,
            approved=True,
        )

    work_dir = (
        Path(cwd).resolve() if (cwd and Path(cwd).is_dir()) else Path.cwd().resolve()
    )
    if shell_kind == "cmd":
        argv = (
            ["cmd.exe", "/d", "/s", "/c", command]
            if sys.platform == "win32"
            else ["sh", "-c", command]
        )
    else:
        argv = (
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                command,
            ]
            if sys.platform == "win32"
            else ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
        )

    t0 = time.monotonic()
    try:
        kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "stdin": subprocess.DEVNULL,
            "timeout": timeout,
        }
        proc = subprocess.run(argv, **no_window_kwargs(kwargs), check=False)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        stdout = _sanitize_output(proc.stdout)
        stderr = _sanitize_output(proc.stderr)
        ok = proc.returncode == 0
        out_block = stdout or stderr or "(Command exited with no output)"
        return {
            "success": ok,
            "kind": "terminal",
            "shell": shell_kind,
            "command": command,
            "cwd": str(work_dir),
            "exit_code": proc.returncode,
            "duration_ms": elapsed_ms,
            "stdout": stdout,
            "stderr": stderr,
            "summary": f"{shell_kind.upper()} finished with exit code {proc.returncode} in {elapsed_ms}ms.",
            "markdown": f"### {shell_kind.upper()} Terminal Output (`exit {proc.returncode}`, {elapsed_ms}ms)\n\n```text\n{out_block}\n```",
        }
    except subprocess.TimeoutExpired:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "success": False,
            "kind": "terminal",
            "shell": shell_kind,
            "command": command,
            "cwd": str(work_dir),
            "exit_code": -1,
            "duration_ms": elapsed_ms,
            "error": f"Command timed out after {int(timeout)}s.",
            "markdown": f"### {shell_kind.upper()} Timeout\n\nCommand timed out after `{int(timeout)}s`.",
        }
    except Exception as exc:
        return {
            "success": False,
            "kind": "terminal",
            "shell": shell_kind,
            "command": command,
            "cwd": str(work_dir),
            "exit_code": -1,
            "error": str(exc),
            "markdown": f"### {shell_kind.upper()} Execution Error\n\n`{exc}`",
        }


def detect_terminal_intent(prompt: str) -> dict[str, str] | None:
    """Detects explicit /ps, /powershell, /cmd or clear PowerShell/CMD terminal tasks."""
    raw = (prompt or "").strip()
    if not raw:
        return None
    low = raw.lower()

    if low.startswith(("/ps ", "/ps\n")):
        return {"shell": "powershell", "command": raw[len("/ps") :].strip()}
    if low.startswith(("/powershell ", "/powershell\n")):
        return {"shell": "powershell", "command": raw[len("/powershell") :].strip()}
    if low.startswith(("/cmd ", "/cmd\n")):
        return {"shell": "cmd", "command": raw[len("/cmd") :].strip()}
    if low.startswith(("/terminal ", "/terminal\n")):
        cmd = raw[len("/terminal") :].strip()
        return {
            "shell": "powershell" if "get-" in cmd.lower() else "cmd",
            "command": cmd,
        }

    # Natural language: quoted/backticked command OR direct CLI tool run intent (English + Singlish)
    if re.search(
        r"^(?:how\s+to|how\s+do|what\s+is|explain|write\s+(?:a\s+)?(?:python|js|code|script))",
        low,
    ):
        return None
    if any(
        k in low
        for k in (
            "powershell",
            "terminal eke",
            "terminal eken",
            "cmd eken",
            "cmd command",
        )
    ):
        if any(
            v in low
            for v in (
                "run ",
                "execute",
                "run karanna",
                "execute karanna",
                "ganna",
                "balanna",
                "check",
                "start",
            )
        ):
            m = re.search(r"`([^`]+)`", raw) or re.search(r"[\"']([^\"']+)[\"']", raw)
            if m:
                cmd_txt = m.group(1).strip()
                sh = (
                    "powershell"
                    if ("powershell" in low or "get-" in cmd_txt.lower())
                    else "cmd"
                )
                return {"shell": sh, "command": cmd_txt}

    # Explicit project test/dev CLI runs like "npm run dev run karanna", "run pytest", "start npm run dev"
    cli_m = re.search(
        r"\b(npm\s+run\s+[a-zA-Z0-9_\-]+(?:\s+--[^\n`\"']*)?|npm\s+test|pnpm\s+(?:run\s+)?[a-zA-Z0-9_\-]+|yarn\s+(?:dev|test|build)|pytest\b[^\n`\"']*|python\s+-m\s+(?:unittest|pytest|http\.server)[^\n`\"']*|cargo\s+(?:test|build|check)\b[^\n`\"']*)",
        raw,
        re.IGNORECASE,
    )
    if cli_m and re.search(
        r"\b(?:run|execute|start|test|karanna|karamu|ganna|balanna)\b", low
    ):
        return {"shell": "powershell", "command": cli_m.group(1).strip()}
    return None


def extract_proposed_terminal_command(
    reply_text: str, has_project: bool = False
) -> tuple[str, dict[str, str] | None]:
    """Parses and strips <propose_terminal> tags (or explicit workspace run directives) safely."""
    clean = str(reply_text or "")
    tag_re = re.compile(
        r"<propose_terminal(?:\s+shell=[\"']?(powershell|cmd)[\"']?)?\s*>([\s\S]*?)</propose_terminal>",
        re.IGNORECASE,
    )
    m = tag_re.search(clean)
    proposed: dict[str, str] | None = None
    if m:
        sh = (m.group(1) or "powershell").lower()
        cmd = re.sub(r"[\r\n]+", " ", m.group(2) or "").strip()
        clean = tag_re.sub("", clean).strip()
        if cmd:
            tier, _ = assess_terminal_command(sh, cmd)
            if tier != "blocked":
                proposed = {"shell": sh, "command": cmd, "tier": tier}
        return clean, proposed

    if has_project and not proposed:
        # Look for an explicit workspace verification/dev server instruction referencing safe standard runners
        m_cli = re.search(
            r"(?:run|start|execute|launch)\s+`((?:npm\s+(?:run\s+(?:dev|build|test|start)|test)|pnpm\s+(?:dev|test|build)|yarn\s+(?:dev|test|build)|pytest[^\n`]*|python\s+-m\s+(?:unittest|pytest|http\.server)[^\n`]*|cargo\s+(?:test|build|check)[^\n`]*|uvicorn\s+[^\n`]*))`",
            clean,
            re.IGNORECASE,
        )
        if m_cli:
            cmd = m_cli.group(1).strip()
            tier, _ = assess_terminal_command("powershell", cmd)
            if tier != "blocked":
                proposed = {"shell": "powershell", "command": cmd, "tier": tier}
    return clean, proposed
