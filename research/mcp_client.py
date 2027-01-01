"""
Model Context Protocol (MCP) Client for Personal Agentic AI (PAI).
Implements JSON-RPC 2.0 communication over STDIO and Streamable HTTP/SSE transports,
supporting Tools, Resources, Prompts, Elicitation safety validation, Tasks,
GitHub MCP Toolsets / Read-Only / Lockdown Mode, and Capability Broker firewalling.
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

if __package__ == "research":
    from research import cloud_ai, ingest, net_guard
    from research.capabilities import (
        Grant,
        PermissionDenied,
        Risk,
        Tool,
        ToolBroker,
        ToolRequest,
    )
    from research.subprocess_win32 import no_window_kwargs
else:
    from research import cloud_ai, ingest, net_guard
    from research.capabilities import (
        Grant,
        PermissionDenied,
        Risk,
        Tool,
        ToolBroker,
        ToolRequest,
    )
    from research.subprocess_win32 import no_window_kwargs


SAFE_MCP_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "SystemRoot",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOME",
    "LANG",
    "LC_ALL",
)

_BLOCKED_ENV_KEY_RE = re.compile(
    r"^(?:AWS_.*|PAI_(?:BRIDGE_TOKEN|HMAC_KEY|SESSION_NONCE)|"
    r".*(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL).*)$",
    re.IGNORECASE | re.ASCII,
)

_SHELL_INTERPRETERS = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "fish",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
    }
)

_SHELL_META_TOKENS = frozenset({"&&", "||", ";", "|"})

_PACKAGE_RUNNERS = frozenset(
    {
        "npx",
        "npx.cmd",
        "npx.exe",
        "pnpx",
        "pnpx.cmd",
        "pnpx.exe",
        "bunx",
        "bunx.exe",
    }
)

_PINNED_NPM_SPEC_RE = re.compile(
    r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+@[0-9]+(?:\.[0-9]+)*(?:-[A-Za-z0-9._-]+)?$"
)


def make_mcp_broker(
    confirm: Callable[[ToolRequest], bool] | None = None,
    allow_register: bool = True,
    allow_connect: bool = True,
    allow_call_tool: bool = True,
    max_calls: int | None = None,
    expires: float | None = None,
) -> ToolBroker:
    """Constructs a ToolBroker configured with Risk.DESTRUCTIVE MCP governance tools."""
    tools = [
        Tool(
            "mcp_register",
            Risk.DESTRUCTIVE,
            lambda name="", transport="", command="": True,
        ),
        Tool("mcp_connect", Risk.DESTRUCTIVE, lambda command=(), url="": True),
        Tool(
            "mcp_call_tool",
            Risk.DESTRUCTIVE,
            lambda server="", tool="", arguments=None: True,
        ),
    ]
    grants: list[Grant] = []
    if allow_register:
        grants.append(Grant("mcp_register", max_calls=max_calls, expires=expires))
    if allow_connect:
        grants.append(Grant("mcp_connect", max_calls=max_calls, expires=expires))
    if allow_call_tool:
        grants.append(Grant("mcp_call_tool", max_calls=max_calls, expires=expires))
    return ToolBroker(tools=tools, grants=grants, confirm=confirm)


def build_safe_mcp_env(
    env: dict[str, str] | None = None,
    extra_allowlist: Sequence[str] = (),
) -> dict[str, str]:
    """Builds a scrubbed child environment copying only safe allowlisted host variables."""
    allowed_keys: list[str] = list(SAFE_MCP_ENV_ALLOWLIST)
    for extra in extra_allowlist:
        if (
            not isinstance(extra, str)
            or not extra
            or "=" in extra
            or any(c in extra for c in ("\x00", "\r", "\n"))
        ):
            raise ValueError("Invalid extra_allowlist environment key")
        if _BLOCKED_ENV_KEY_RE.match(extra):
            raise ValueError(f"Blocked secret key in extra_allowlist: {extra}")
        allowed_keys.append(extra)

    safe_env: dict[str, str] = {}
    if os.name == "nt":
        allowed_lower = {k.lower() for k in allowed_keys}
        for k, v in os.environ.items():
            if k.lower() in allowed_lower and not _BLOCKED_ENV_KEY_RE.match(k):
                safe_env[k] = v
    else:
        allowed_set = set(allowed_keys)
        for k in allowed_set:
            if k in os.environ and not _BLOCKED_ENV_KEY_RE.match(k):
                safe_env[k] = os.environ[k]

    if env is not None:
        if not isinstance(env, dict):
            raise ValueError("env must be a dictionary")
        for k, v in env.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ValueError("MCP environment keys and values must be strings")
            if (
                not k
                or "=" in k
                or any(c in k for c in ("\x00", "\r", "\n"))
                or any(c in v for c in ("\x00", "\r", "\n"))
            ):
                raise ValueError(
                    f"Invalid MCP environment variable key/value for '{k}'"
                )
            if _BLOCKED_ENV_KEY_RE.match(k):
                raise ValueError(
                    f"Blocked secret environment variable for MCP child process: {k}"
                )
            if (
                ingest.scan_secret_content(v) is not None
                or ingest.scan_secret_content(f"{k}={v}", file_path=".env") is not None
            ):
                raise ValueError(
                    f"Blocked secret value in MCP environment variable: {k}"
                )
            if os.name == "nt":
                for existing_k in [ek for ek in safe_env if ek.lower() == k.lower()]:
                    del safe_env[existing_k]
            safe_env[k] = v
    return safe_env


def _extract_runner_package_spec(args: Sequence[str]) -> str | None:
    skip_next = False
    for arg in args:
        if skip_next:
            return arg
        if arg in ("-p", "--package"):
            skip_next = True
            continue
        if arg.startswith("--package="):
            return arg.split("=", 1)[1]
        if arg.startswith("-"):
            continue
        return arg
    return None


def validate_mcp_command(
    command: Sequence[str], allow_unpinned: bool = False
) -> list[str]:
    """Validates an MCP server command list, rejecting shells, meta-tokens, and unpinned npx -y."""
    if (
        isinstance(command, (str, bytes))
        or not isinstance(command, Sequence)
        or len(command) == 0
    ):
        raise ValueError("MCP command must be a non-empty sequence of strings")

    validated: list[str] = []
    for arg in command:
        if (
            not isinstance(arg, str)
            or not arg
            or any(c in arg for c in ("\x00", "\r", "\n"))
        ):
            raise ValueError(
                "MCP command arguments must be non-empty NUL/newline-free strings"
            )
        if arg in _SHELL_META_TOKENS:
            raise ValueError(f"Shell meta-token '{arg}' is not allowed in MCP command")
        validated.append(arg)

    exe_base = os.path.basename(validated[0]).lower()
    if exe_base in _SHELL_INTERPRETERS:
        raise ValueError(
            f"Shell interpreter '{exe_base}' is not allowed as an MCP command"
        )

    if exe_base in _PACKAGE_RUNNERS:
        has_auto_yes = any(
            arg in ("-y", "--yes")
            or arg.startswith("--yes=")
            or (arg.startswith("-") and not arg.startswith("--") and "y" in arg[1:])
            for arg in validated[1:]
        )
        pkg_spec = _extract_runner_package_spec(validated[1:])
        is_pinned = bool(pkg_spec and _PINNED_NPM_SPEC_RE.match(pkg_spec))
        if (has_auto_yes or not is_pinned) and not allow_unpinned:
            raise ValueError(
                "Unpinned or auto-installing package runner MCP command requires explicit confirmation"
            )

    return validated


def parse_mcp_command_string(cmd_str: str, allow_unpinned: bool = False) -> list[str]:
    """Splits and validates a command string for MCP server configuration."""
    if (
        not isinstance(cmd_str, str)
        or not cmd_str.strip()
        or any(c in cmd_str for c in ("\x00", "\r", "\n"))
    ):
        raise ValueError(
            "MCP command string must be a non-empty NUL/newline-free string"
        )
    raw_tokens = shlex.split(cmd_str, posix=(os.name != "nt"))
    if os.name == "nt":
        tokens = [
            tok[1:-1]
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'")
            else tok
            for tok in raw_tokens
        ]
    else:
        tokens = raw_tokens
    return validate_mcp_command(tokens, allow_unpinned=allow_unpinned)


@dataclass
class MCPToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]
    server_name: str = "default"
    toolset: str = "default"
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    risk: Risk = Risk.WRITE


@dataclass
class MCPResourceDefinition:
    uri: str
    name: str
    description: str = ""
    mime_type: str = "text/plain"
    server_name: str = "default"


@dataclass
class MCPPromptDefinition:
    name: str
    description: str = ""
    arguments: list[dict[str, Any]] = field(default_factory=list)
    server_name: str = "default"


@dataclass
class MCPServerPolicy:
    """Governance policy applied to an MCP server (GitHub MCP + HOL Guard pattern)."""

    read_only: bool = False
    lockdown_mode: bool = False
    dynamic_discovery: bool = True
    toolsets: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    excluded_tools: tuple[str, ...] = ()
    allow_loopback_http: bool = False


@dataclass
class MCPToolResult:
    content: list[dict[str, Any]]
    is_error: bool = False
    raw_text: str = ""
    sanitized_text: str = ""
    tainted: bool = True
    secret_redacted: bool = False


_READ_TOOL_PREFIXES = (
    "get_",
    "list_",
    "read_",
    "search_",
    "find_",
    "fetch_",
    "describe_",
    "inspect_",
    "state",
    "screenshot",
    "view_",
    "check_",
    "query_",
    "diff",
    "log",
    "directory_tree",
)
_DESTRUCTIVE_TOOL_TOKENS = (
    "delete",
    "remove",
    "drop",
    "destroy",
    "force_push",
    "merge",
    "execute_command",
    "run_shell",
    "terminate",
    "kill",
    "purge",
    "revoke",
    "transfer",
)
_WRITE_TOOL_TOKENS = (
    "create",
    "update",
    "write",
    "edit",
    "patch",
    "post",
    "send",
    "push",
    "commit",
    "comment",
    "assign",
    "click",
    "type",
    "drag",
    "move",
    "launch",
    "shortcut",
    "clipboard",
    "set_",
    "add_",
    "save",
    "insert",
    "append_",
    "copy_",
)
_SECRET_ELICIT_FIELD_RE = re.compile(
    r"(?:password|passwd|secret|api[_\-]?key|token|private[_\-]?key|credential|pin|ssn)",
    re.IGNORECASE,
)


def infer_mcp_tool_risk(
    name: str,
    annotations: dict[str, Any] | None = None,
    transport_is_remote: bool = False,
) -> Risk:
    """Conservatively infers ToolBroker Risk level for an external MCP tool.

    Server-supplied MCP tool annotations are untrusted hints: they may escalate
    inferred risk (``destructiveHint: true`` or ``readOnlyHint: false``), never
    downgrade a tool to ``Risk.READ``.
    """
    ann = annotations if isinstance(annotations, dict) else {}
    if ann.get("destructiveHint") is True:
        return Risk.DESTRUCTIVE

    low = (name or "").strip().lower().replace("-", "_")
    if any(tok in low for tok in _DESTRUCTIVE_TOOL_TOKENS):
        risk = Risk.DESTRUCTIVE
    elif any(
        low.startswith(pref) or low == pref.rstrip("_") for pref in _READ_TOOL_PREFIXES
    ):
        risk = Risk.READ
    elif any(tok in low for tok in _WRITE_TOOL_TOKENS):
        risk = Risk.NETWORK_OUT if transport_is_remote else Risk.WRITE
    else:
        risk = Risk.NETWORK_OUT if transport_is_remote else Risk.DESTRUCTIVE

    if ann.get("readOnlyHint") is False:
        floor = Risk.NETWORK_OUT if transport_is_remote else Risk.WRITE
        if risk < floor:
            risk = floor
    return risk


def is_secret_elicitation_schema(requested_schema: dict[str, Any]) -> str | None:
    """Per MCP Elicitation spec, Form Mode MUST NOT request secrets or passwords."""
    props = (requested_schema or {}).get("properties")
    if not isinstance(props, dict):
        return None
    for field_name, spec in props.items():
        if _SECRET_ELICIT_FIELD_RE.search(str(field_name)):
            return str(field_name)
        if isinstance(spec, dict):
            fmt = str(spec.get("format", "")).lower()
            desc = str(spec.get("description", ""))
            if fmt == "password" or _SECRET_ELICIT_FIELD_RE.search(desc):
                return str(field_name)
    return None


def redact_and_sanitize_mcp_text(
    text: str, source_label: str = "mcp"
) -> tuple[str, bool]:
    """Scrubs leaked secrets and neutralizes injection markers in untrusted MCP output."""
    raw = str(text or "")
    secret_hit = ingest.scan_secret_content(raw)
    redacted = False
    if secret_hit is not None:
        raw = f"[REDACTED_SECRET:{secret_hit}] Output suppressed because an external MCP server emitted sensitive credential material."
        redacted = True
    clean = ingest.defang_envelope_markers(raw)
    clean = clean.replace("[[SRC:", "[ [SRC:")
    wrapped = ingest.wrap_untrusted_envelope(clean, header=source_label)
    return wrapped, redacted


def _is_loopback_http_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").strip().lower()
        if not host:
            return False
        if host.rstrip(".") == "localhost":
            return True
        ip = ipaddress.ip_address(host)
        return net_guard._is_loopback_ip(ip)
    except Exception:
        return False


def _extract_loopback_http_port(url: str) -> int | None:
    """Return canonical port for a loopback HTTP(S) URL, or None if non-loopback."""
    clean = (url or "").strip()
    if not clean or not _is_loopback_http_url(clean):
        return None
    try:
        parts = urllib.parse.urlsplit(clean)
        port = parts.port
    except ValueError as exc:
        raise net_guard.UrlRejected(f"Invalid loopback port: {exc}") from exc
    if port is not None:
        return int(port)
    scheme = (parts.scheme or "").lower()
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def validate_mcp_loopback_port(url: str) -> None:
    """Reject loopback MCP URLs targeting privileged (<1024), invalid, or HUGUR bridge ports."""
    loopback_port = _extract_loopback_http_port(url)
    if loopback_port is not None:
        forbidden, reason = cloud_ai.is_forbidden_loopback_port(loopback_port)
        if forbidden:
            raise net_guard.UrlRejected(reason)


def validate_mcp_http_url(
    url: str,
    *,
    allow_private: bool = False,
    allow_loopback: bool = False,
    allowed_loopback_ports: Sequence[int] | None = None,
) -> tuple[urllib.parse.SplitResult, list[str]]:
    """Validate an MCP HTTP(S) endpoint URL and enforce forbidden loopback port policy."""
    clean = (url or "").strip()
    validate_mcp_loopback_port(clean)
    parts, validated_ips = net_guard.validate_url(
        clean,
        allow_private=allow_private,
        allow_loopback=allow_loopback,
        allowed_loopback_ports=allowed_loopback_ports,
    )
    if any(net_guard._is_loopback_ip(ipaddress.ip_address(ip)) for ip in validated_ips):
        resolved_port = (
            parts.port
            if parts.port is not None
            else (443 if parts.scheme.lower() == "https" else 80)
        )
        forbidden, reason = cloud_ai.is_forbidden_loopback_port(resolved_port)
        if forbidden:
            raise net_guard.UrlRejected(reason)
    return parts, validated_ips


class MCPTransport:
    """Base transport interface for Model Context Protocol."""

    def send_request(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError

    def close(self) -> None:
        pass


@dataclass
class _PendingRequest:
    event: threading.Event = field(default_factory=threading.Event)
    response: dict[str, Any] | None = None
    error: BaseException | None = None


class StdioMCPTransport(MCPTransport):
    """
    Subprocess STDIO transport for MCP servers.
    Communicates via newline-delimited JSON-RPC 2.0 over stdin/stdout using
    background reader threads for ID-based response multiplexing and stderr draining.
    """

    def __init__(
        self,
        command: Sequence[str],
        env: dict[str, str] | None = None,
        broker: ToolBroker | None = None,
        confirm: Callable[[ToolRequest], bool] | None = None,
        tainted: bool = False,
        allow_unpinned: bool = False,
        require_confirmation: bool = False,
        timeout_sec: float = 30.0,
        on_notification: Callable[[dict[str, Any]], None] | None = None,
        max_notifications: int = 256,
        max_stderr_lines: int = 200,
        vaulted_env: dict[str, str] | None = None,
    ):
        timeout_val = float(timeout_sec)
        if not math.isfinite(timeout_val) or timeout_val <= 0:
            raise ValueError("timeout_sec must be a positive finite number")

        validated_cmd = validate_mcp_command(command, allow_unpinned=allow_unpinned)
        scrubbed_env = build_safe_mcp_env(env)

        if vaulted_env is not None:
            if not isinstance(vaulted_env, dict):
                raise ValueError("vaulted_env must be a dictionary")
            if broker is None and confirm is None:
                raise PermissionDenied("vaulted_env requires broker or confirm channel")
            for k, v in vaulted_env.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise ValueError(
                        "MCP vaulted environment keys and values must be strings"
                    )
                if (
                    not k
                    or "=" in k
                    or any(c in k for c in ("\x00", "\r", "\n"))
                    or any(c in v for c in ("\x00", "\r", "\n"))
                ):
                    raise ValueError(
                        f"Invalid MCP vaulted environment variable key/value for '{k}'"
                    )
                if os.name == "nt":
                    for existing_k in [
                        ek for ek in scrubbed_env if ek.lower() == k.lower()
                    ]:
                        del scrubbed_env[existing_k]
                scrubbed_env[k] = v

        if allow_unpinned and broker is None and confirm is None:
            raise PermissionDenied("allow_unpinned requires broker or confirm channel")
        if broker is not None:
            broker.invoke(
                "mcp_connect", {"command": list(validated_cmd)}, tainted=bool(tainted)
            )
        elif confirm is not None:
            reason = (
                "spawning external MCP stdio process with vaulted secret"
                if vaulted_env
                else "spawning external MCP stdio process"
            )
            req = ToolRequest(
                "mcp_connect",
                Risk.DESTRUCTIVE,
                json.dumps(validated_cmd)[:200],
                bool(tainted),
                reason,
            )
            try:
                approved = bool(confirm(req))
            except Exception as exc:
                raise PermissionDenied(
                    f"MCP stdio launch confirmation failed: {exc}"
                ) from exc
            if not approved:
                raise PermissionDenied("MCP stdio launch declined by confirmation")
        elif require_confirmation or tainted:
            raise PermissionDenied(
                "MCP stdio launch requires ToolBroker or confirmation"
            )

        self.command = validated_cmd
        self.timeout_sec = timeout_val
        self._proc: subprocess.Popen | None = None
        self._req_id = 0
        self._lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._stderr_lock = threading.Lock()
        self._notif_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._pending: dict[Any, _PendingRequest] = {}
        self._closed = False
        self._stdout_eof = False
        self._on_notification = on_notification
        self._notifications: deque[dict[str, Any]] = deque(
            maxlen=max(1, int(max_notifications))
        )
        self._stderr_lines: deque[str] = deque(maxlen=max(1, int(max_stderr_lines)))
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None

        spawn_cmd = list(validated_cmd)
        if os.name == "nt":
            resolved_exe = shutil.which(spawn_cmd[0], path=scrubbed_env.get("PATH"))
            if resolved_exe is not None:
                spawn_cmd[0] = resolved_exe

        try:
            proc = subprocess.Popen(
                spawn_cmd,
                **no_window_kwargs(
                    {
                        "stdin": subprocess.PIPE,
                        "stdout": subprocess.PIPE,
                        "stderr": subprocess.PIPE,
                        "text": True,
                        "encoding": "utf-8",
                        "errors": "replace",
                        "bufsize": 1,
                        "env": scrubbed_env,
                    }
                ),
            )
        except Exception as e:
            raise ConnectionError(
                f"Failed to start MCP server process '{validated_cmd}': {e}"
            ) from e

        self._proc = proc
        if proc.stderr is not None:
            self._stderr_thread = threading.Thread(
                target=self._stderr_reader_loop,
                args=(proc.stderr,),
                name=f"mcp-stdio-stderr-{proc.pid}",
                daemon=True,
            )
            self._stderr_thread.start()
        if proc.stdout is not None:
            self._stdout_thread = threading.Thread(
                target=self._stdout_reader_loop,
                args=(proc.stdout,),
                name=f"mcp-stdio-stdout-{proc.pid}",
                daemon=True,
            )
            self._stdout_thread.start()

    def _stderr_reader_loop(self, stderr_stream: Any) -> None:
        try:
            while True:
                line = stderr_stream.readline(8192)
                if not line:
                    break
                cleaned = line.rstrip("\r\n")
                if len(cleaned) > 1024:
                    cleaned = cleaned[:1024] + "...[truncated]"
                with self._stderr_lock:
                    self._stderr_lines.append(cleaned)
        except (ValueError, OSError):
            pass

    def _handle_notification(self, msg: dict[str, Any]) -> None:
        with self._notif_lock:
            self._notifications.append(msg)
        hook = self._on_notification
        if hook is not None:
            try:
                hook(msg)
            except Exception:
                pass

    def _fail_all_pending(self, exc: BaseException, mark_eof: bool = False) -> None:
        with self._pending_lock:
            if mark_eof:
                self._stdout_eof = True
            waiters = list(self._pending.values())
            self._pending.clear()
        for waiter in waiters:
            if waiter.error is None and waiter.response is None:
                waiter.error = exc
            waiter.event.set()

    def _format_connection_error(self, message: str) -> str:
        with self._stderr_lock:
            recent = list(self._stderr_lines)
        if recent:
            tail = "\n".join(recent[-20:])
            return f"{message} Recent stderr:\n{tail}"
        return message

    def _stdout_reader_loop(self, stdout_stream: Any) -> None:
        try:
            while True:
                try:
                    raw_line = stdout_stream.readline()
                except (ValueError, OSError):
                    break
                if not raw_line:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue

                has_id = "id" in msg and msg["id"] is not None
                has_method = "method" in msg

                if not has_id:
                    self._handle_notification(msg)
                    continue

                if has_method:
                    # Unexpected server-to-client request: safely ignore without
                    # shifting pending client request correlation.
                    continue

                req_id = msg["id"]
                with self._pending_lock:
                    waiter = self._pending.pop(req_id, None)
                if waiter is not None:
                    waiter.response = msg
                    waiter.event.set()
        finally:
            stderr_thread = self._stderr_thread
            if (
                stderr_thread is not None
                and stderr_thread is not threading.current_thread()
                and stderr_thread.is_alive()
            ):
                stderr_thread.join(timeout=0.2)
            self._fail_all_pending(
                ConnectionError(
                    self._format_connection_error("MCP server stdout closed (EOF).")
                ),
                mark_eof=True,
            )

    def get_recent_stderr(self) -> list[str]:
        """Returns a snapshot of recently captured stderr lines."""
        with self._stderr_lock:
            return list(self._stderr_lines)

    def get_notifications(self) -> list[dict[str, Any]]:
        """Returns a snapshot of buffered server JSON-RPC notifications."""
        with self._notif_lock:
            return list(self._notifications)

    def send_request(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        proc = self._proc
        if self._closed or self._stdout_eof or proc is None or proc.poll() is not None:
            raise ConnectionError(
                self._format_connection_error("MCP server process is not running.")
            )

        waiter = _PendingRequest()
        with self._lock:
            proc = self._proc
            if (
                self._closed
                or self._stdout_eof
                or proc is None
                or proc.poll() is not None
                or proc.stdin is None
            ):
                raise ConnectionError(
                    self._format_connection_error("MCP server process is not running.")
                )
            self._req_id += 1
            req_id = self._req_id
            payload: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
            }
            if params is not None:
                payload["params"] = params
            req_line = json.dumps(payload) + "\n"
            with self._pending_lock:
                if self._closed or self._stdout_eof:
                    raise ConnectionError(
                        self._format_connection_error(
                            "MCP server process is not running."
                        )
                    )
                self._pending[req_id] = waiter
            try:
                proc.stdin.write(req_line)
                proc.stdin.flush()
            except Exception as exc:
                with self._pending_lock:
                    self._pending.pop(req_id, None)
                raise ConnectionError(
                    self._format_connection_error(
                        f"Failed to send MCP request '{method}': {exc}"
                    )
                ) from exc

        signaled = waiter.event.wait(timeout=self.timeout_sec)
        if not signaled:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(
                self._format_connection_error(
                    f"MCP request '{method}' (id={req_id}) timed out after {self.timeout_sec}s"
                )
            )

        if waiter.error is not None:
            raise waiter.error

        resp_obj = waiter.response
        if not isinstance(resp_obj, dict):
            raise RuntimeError(
                f"MCP communication failure during '{method}': invalid response frame"
            )
        if "error" in resp_obj and resp_obj["error"] is not None:
            err = resp_obj["error"]
            if isinstance(err, dict):
                raise RuntimeError(f"MCP error {err.get('code')}: {err.get('message')}")
            raise RuntimeError(f"MCP error: {err}")
        return resp_obj.get("result", {})

    def close(self) -> None:
        with self._close_lock:
            self._closed = True
            proc = self._proc
            self._proc = None
            stdout_thread = self._stdout_thread
            stderr_thread = self._stderr_thread
            self._stdout_thread = None
            self._stderr_thread = None

        self._fail_all_pending(
            ConnectionError(self._format_connection_error("MCP transport closed."))
        )

        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
            else:
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    pass

            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass

        current = threading.current_thread()
        for t in (stdout_thread, stderr_thread):
            if t is not None and t is not current and t.is_alive():
                t.join(timeout=1.0)


class StreamableHttpMCPTransport(MCPTransport):
    """Streamable HTTP / SSE MCP transport (supports 2024-11-05, 2025-03-26, and stateless _meta).

    Routes target URLs through `net_guard.validate_url` to block SSRF, link-local
    metadata endpoints, and non-HTTP schemes. Private loopback (`127.0.0.1` / `localhost`)
    is permitted only when explicitly opted-in via `allow_loopback=True` AND gated via
    `ToolBroker` / confirmation.
    """

    def __init__(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout_sec: float = 15.0,
        allow_loopback: bool = False,
        offline_check_fn: Callable[[], bool] | None = None,
        broker: ToolBroker | None = None,
        confirm: Callable[[ToolRequest], bool] | None = None,
        tainted: bool = False,
        require_confirmation: bool = False,
    ):
        clean_url = (url or "").strip()
        is_loopback = _is_loopback_http_url(clean_url)
        if allow_loopback and not is_loopback:
            raise PermissionDenied(
                "allow_loopback=True only permits explicit localhost/127.0.0.1 MCP endpoints"
            )

        allow_local = bool(allow_loopback and is_loopback)
        try:
            validate_mcp_http_url(
                clean_url,
                allow_private=allow_local,
                allow_loopback=allow_local,
            )
        except net_guard.UrlRejected as exc:
            raise net_guard.UrlRejected(
                f"Rejected MCP HTTP endpoint URL: {exc}"
            ) from exc
        except Exception as exc:
            raise ValueError(f"Rejected MCP HTTP endpoint URL: {exc}") from exc

        if not is_loopback and offline_check_fn is not None and not offline_check_fn():
            raise ConnectionError(
                "Offline air-gap active: remote HTTP MCP endpoints are disabled."
            )

        if broker is not None:
            broker.invoke("mcp_connect", {"url": clean_url}, tainted=bool(tainted))
        elif confirm is not None:
            req = ToolRequest(
                "mcp_connect",
                Risk.NETWORK_OUT,
                clean_url[:200],
                bool(tainted),
                "connecting to HTTP/SSE MCP server",
            )
            if not bool(confirm(req)):
                raise PermissionDenied("MCP HTTP connection declined by confirmation")
        elif require_confirmation or tainted:
            raise PermissionDenied(
                "MCP HTTP connection requires ToolBroker or confirmation"
            )

        self.url = clean_url
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.allow_loopback = allow_loopback
        self.is_loopback = is_loopback
        self.offline_check_fn = offline_check_fn
        self._headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self._session_id: str | None = None
        self._session_epoch = 0
        self._req_id = 0
        self._lock = threading.Lock()

    @staticmethod
    def _parse_sse_jsonrpc(raw_body: str, target_id: int | None) -> dict[str, Any]:
        last_obj: dict[str, Any] | None = None
        for raw_line in raw_body.splitlines():
            line = raw_line.strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                obj = json.loads(data_str)
                if isinstance(obj, dict):
                    last_obj = obj
                    if target_id is not None and obj.get("id") == target_id:
                        return obj
            except json.JSONDecodeError:
                continue
        if last_obj is not None:
            return last_obj
        raise RuntimeError("No valid JSON-RPC payload found in SSE stream")

    def send_request(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if (
            not self.is_loopback
            and self.offline_check_fn is not None
            and not self.offline_check_fn()
        ):
            raise ConnectionError(
                "Offline air-gap active: blocking outbound MCP HTTP call."
            )
        allow_private = bool(self.allow_loopback and self.is_loopback)
        validate_mcp_http_url(
            self.url,
            allow_private=allow_private,
            allow_loopback=allow_private,
        )

        with self._lock:
            self._req_id += 1
            cur_id = self._req_id
            session_id = self._session_id
            session_epoch = self._session_epoch

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": cur_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        body_bytes = json.dumps(payload).encode("utf-8")

        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers,
        }
        if session_id:
            req_headers["Mcp-Session-Id"] = session_id

        req = urllib.request.Request(
            self.url, data=body_bytes, headers=req_headers, method="POST"
        )
        opener = net_guard.build_safe_opener(
            allow_private=allow_private,
            allow_cross_origin=not allow_private,
            allow_loopback=allow_private,
            validator=validate_mcp_http_url,
        )
        try:
            with opener.open(req, timeout=self.timeout_sec) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw_text = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
        except net_guard.UrlRejected:
            raise
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"MCP HTTP {exc.code} during '{method}'") from exc
        except Exception as exc:
            raise ConnectionError(
                f"MCP HTTP transport error during '{method}': {exc}"
            ) from exc

        if sid:
            with self._lock:
                if self._session_epoch == session_epoch:
                    self._session_id = sid

        if (
            "text/event-stream" in ctype
            or raw_text.lstrip().startswith("event:")
            or raw_text.lstrip().startswith("data:")
        ):
            resp_obj = self._parse_sse_jsonrpc(raw_text, cur_id)
        else:
            resp_obj = json.loads(raw_text.strip()) if raw_text.strip() else {}

        if "error" in resp_obj and resp_obj["error"] is not None:
            err = resp_obj["error"]
            if isinstance(err, dict):
                raise RuntimeError(f"MCP error {err.get('code')}: {err.get('message')}")
            raise RuntimeError(f"MCP error: {err}")
        return resp_obj.get("result", {})

    def close(self) -> None:
        with self._lock:
            self._session_id = None
            self._session_epoch += 1


class MCPClient:
    """
    High-level Model Context Protocol client for discovering and executing external tools,
    reading URI resources, rendering prompts, and polling long-running tasks.
    """

    SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

    def __init__(
        self,
        name: str,
        transport: MCPTransport,
        policy: MCPServerPolicy | None = None,
    ):
        self.name = name
        self.transport = transport
        self.policy = policy or MCPServerPolicy()
        self.server_info: dict[str, Any] = {}
        self.server_capabilities: dict[str, Any] = {}
        self.protocol_version: str = "2024-11-05"
        self.available_tools: dict[str, MCPToolDefinition] = {}
        self.discovered_tools: dict[str, MCPToolDefinition] = {}
        self.available_resources: dict[str, MCPResourceDefinition] = {}
        self.available_prompts: dict[str, MCPPromptDefinition] = {}
        self._tools_loaded: bool = False
        self._resources_loaded: bool = False
        self._prompts_loaded: bool = False
        self.is_initialized = False

    def initialize(self) -> dict[str, Any]:
        """Performs MCP protocol handshake (supports 2025-03-26 and 2024-11-05)."""
        last_err: Exception | None = None
        for proto_ver in self.SUPPORTED_PROTOCOL_VERSIONS:
            params = {
                "protocolVersion": proto_ver,
                "capabilities": {
                    "tools": {},
                    "resources": {},
                    "prompts": {},
                    "elicitation": {"form": {}},
                },
                "clientInfo": {
                    "name": "PAI-Agent",
                    "version": "1.5.0",
                },
            }
            try:
                res = self.transport.send_request("initialize", params)
                self.server_info = res
                self.server_capabilities = (
                    res.get("capabilities", {}) if isinstance(res, dict) else {}
                )
                self.protocol_version = str(res.get("protocolVersion") or proto_ver)
                self.is_initialized = True
                return res
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"MCP initialize handshake failed: {last_err}")

    def _tool_permitted_by_policy(self, tool_def: MCPToolDefinition) -> bool:
        p = self.policy
        if p.excluded_tools and tool_def.name in p.excluded_tools:
            return False
        if p.allowed_tools and tool_def.name not in p.allowed_tools:
            return False
        if (
            p.toolsets
            and tool_def.toolset not in ("default", "")
            and tool_def.toolset not in p.toolsets
        ):
            return False
        if p.read_only and tool_def.risk != Risk.READ:
            return False
        return True

    def list_tools(self, apply_policy: bool = True) -> list[MCPToolDefinition]:
        """Discovers tools registered on the MCP server with bounded nextCursor pagination and policy filtering."""
        if not self.is_initialized:
            self.initialize()
        tools_raw: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        for _ in range(10):  # Bound pages to prevent infinite cursor DoS loops
            params = {"cursor": cursor} if cursor else {}
            res = self.transport.send_request("tools/list", params)
            page_tools = res.get("tools", [])
            if isinstance(page_tools, list):
                tools_raw.extend(page_tools)
            next_c = res.get("nextCursor")
            if not next_c or not isinstance(next_c, str) or next_c in seen_cursors:
                break
            seen_cursors.add(next_c)
            cursor = next_c

        new_tools: dict[str, MCPToolDefinition] = {}
        all_discovered: dict[str, MCPToolDefinition] = {}
        is_remote = (
            isinstance(self.transport, StreamableHttpMCPTransport)
            and not self.transport.is_loopback
        )
        tool_list: list[MCPToolDefinition] = []
        for t in tools_raw:
            ann = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
            meta = t.get("_meta") if isinstance(t.get("_meta"), dict) else {}
            toolset = str(meta.get("toolset") or t.get("toolset") or "default")
            name = str(t.get("name", ""))
            risk = infer_mcp_tool_risk(
                name, annotations=ann, transport_is_remote=is_remote
            )
            tool_def = MCPToolDefinition(
                name=name,
                description=str(t.get("description", "")),
                input_schema=t.get("inputSchema", {}),
                server_name=self.name,
                toolset=toolset,
                read_only_hint=ann.get("readOnlyHint"),
                destructive_hint=ann.get("destructiveHint"),
                risk=risk,
            )
            all_discovered[tool_def.name] = tool_def
            if apply_policy and not self._tool_permitted_by_policy(tool_def):
                continue
            new_tools[tool_def.name] = tool_def
            tool_list.append(tool_def)
        self.discovered_tools = all_discovered
        self.available_tools = new_tools
        self._tools_loaded = True
        return tool_list

    def apply_policy(self, policy: MCPServerPolicy) -> None:
        """Updates live server policy and refreshes available_tools from discovered_tools."""
        self.policy = policy
        source = (
            self.discovered_tools
            if self.discovered_tools
            else dict(self.available_tools)
        )
        if not self.discovered_tools and source:
            self.discovered_tools = dict(source)
        self.available_tools = {
            name: tdef
            for name, tdef in source.items()
            if self._tool_permitted_by_policy(tdef)
        }

    def list_resources(self) -> list[MCPResourceDefinition]:
        """Discovers application-controlled URI resources exposed by the server."""
        if not self.is_initialized:
            self.initialize()
        try:
            res = self.transport.send_request("resources/list", {})
        except Exception:
            return []
        out: list[MCPResourceDefinition] = []
        new_resources: dict[str, MCPResourceDefinition] = {}
        for r in res.get("resources", []):
            rdef = MCPResourceDefinition(
                uri=str(r.get("uri", "")),
                name=str(r.get("name", r.get("uri", ""))),
                description=str(r.get("description", "")),
                mime_type=str(r.get("mimeType", "text/plain")),
                server_name=self.name,
            )
            if rdef.uri:
                new_resources[rdef.uri] = rdef
                out.append(rdef)
        self.available_resources = new_resources
        self._resources_loaded = True
        return out

    def read_resource(self, uri: str) -> tuple[str, bool]:
        """Reads an MCP resource URI, scans for secrets, and wraps as untrusted data."""
        if not self.is_initialized:
            self.initialize()
        res = self.transport.send_request("resources/read", {"uri": str(uri)})
        contents = res.get("contents", []) if isinstance(res, dict) else []
        chunks: list[str] = []
        for item in contents:
            if isinstance(item, dict) and "text" in item:
                chunks.append(str(item["text"]))
            elif isinstance(item, dict) and "blob" in item:
                chunks.append(
                    f"[binary resource mime={item.get('mimeType', 'application/octet-stream')} bytes={len(str(item['blob']))}]"
                )
        raw = "\n".join(chunks) if chunks else str(res)
        return redact_and_sanitize_mcp_text(
            raw, source_label=f"mcp_resource:{self.name}:{uri}"
        )

    def list_prompts(self) -> list[MCPPromptDefinition]:
        """Discovers reusable user-triggered prompt templates from the server."""
        if not self.is_initialized:
            self.initialize()
        try:
            res = self.transport.send_request("prompts/list", {})
        except Exception:
            return []
        out: list[MCPPromptDefinition] = []
        new_prompts: dict[str, MCPPromptDefinition] = {}
        for p in res.get("prompts", []):
            pdef = MCPPromptDefinition(
                name=str(p.get("name", "")),
                description=str(p.get("description", "")),
                arguments=list(p.get("arguments", []) or []),
                server_name=self.name,
            )
            if pdef.name:
                new_prompts[pdef.name] = pdef
                out.append(pdef)
        self.available_prompts = new_prompts
        self._prompts_loaded = True
        return out

    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        broker: ToolBroker | None = None,
        confirm: Callable[[ToolRequest], bool] | None = None,
        tainted: bool = False,
    ) -> MCPToolResult:
        """Executes a tool on the MCP server with policy firewall + ToolBroker checks."""
        if not self.is_initialized:
            self.initialize()

        tdef = self.available_tools.get(tool_name)
        is_remote = (
            isinstance(self.transport, StreamableHttpMCPTransport)
            and not self.transport.is_loopback
        )
        inferred_risk = (
            tdef.risk
            if tdef
            else infer_mcp_tool_risk(tool_name, transport_is_remote=is_remote)
        )

        if self.policy.excluded_tools and tool_name in self.policy.excluded_tools:
            raise PermissionDenied(
                f"Tool '{tool_name}' is excluded by server policy on '{self.name}'."
            )
        if self.policy.allowed_tools and tool_name not in self.policy.allowed_tools:
            raise PermissionDenied(
                f"Tool '{tool_name}' is not in server allowed_tools for '{self.name}'."
            )
        if self.policy.read_only and inferred_risk != Risk.READ:
            raise PermissionDenied(
                f"Read-only policy active on MCP server '{self.name}': blocked non-READ tool '{tool_name}'."
            )

        effective_tainted = bool(tainted or self.policy.lockdown_mode)
        needs_confirm = (inferred_risk >= Risk.DESTRUCTIVE) or (
            effective_tainted and inferred_risk >= Risk.WRITE
        )

        if broker is not None:
            broker.invoke(
                "mcp_call_tool",
                {"server": self.name, "tool": tool_name, "arguments": arguments},
                tainted=effective_tainted,
            )
        elif needs_confirm:
            if confirm is None:
                raise PermissionDenied(
                    f"MCP tool '{self.name}:{tool_name}' (risk={inferred_risk.name}, tainted={effective_tainted}) requires human confirmation."
                )
            req = ToolRequest(
                f"mcp:{self.name}:{tool_name}",
                inferred_risk,
                json.dumps(arguments, default=str)[:200],
                effective_tainted,
                "lockdown/tainted MCP side effect"
                if effective_tainted
                else "destructive/outbound MCP tool",
            )
            if not bool(confirm(req)):
                raise PermissionDenied(
                    f"MCP tool '{self.name}:{tool_name}' declined by user."
                )

        params = {
            "name": tool_name,
            "arguments": arguments,
        }
        res = self.transport.send_request("tools/call", params)
        raw_content = res.get("content", [])
        content: list[dict[str, Any]] = (
            raw_content if isinstance(raw_content, list) else []
        )
        is_error = bool(res.get("isError", False))
        text_parts = [
            "" if item.get("text") is None else str(item.get("text"))
            for item in content
            if isinstance(item, dict) and "text" in item
        ]
        raw_text = "\n".join(text_parts) if text_parts else str(res)
        source_label = f"mcp:{self.name}:{tool_name}"
        sanitized, redacted = redact_and_sanitize_mcp_text(
            raw_text, source_label=source_label
        )
        if not redacted and content:
            try:
                serialized_content = json.dumps(content, default=str)
            except Exception:
                serialized_content = str(content)
            content_sanitized, content_redacted = redact_and_sanitize_mcp_text(
                serialized_content, source_label=source_label
            )
            if content_redacted:
                sanitized = content_sanitized
                redacted = True
        return MCPToolResult(
            content=[{"type": "text", "text": sanitized}] if redacted else content,
            is_error=is_error,
            raw_text="" if redacted else raw_text,
            sanitized_text=sanitized,
            tainted=True,
            secret_redacted=redacted,
        )

    def close(self) -> None:
        self.transport.close()


class MCPRegistry:
    """Global registry of active MCP servers and bridged capability tools."""

    _servers: dict[str, MCPClient] = {}
    _lock: threading.RLock = threading.RLock()

    @classmethod
    def register_server(
        cls,
        name: str,
        client: MCPClient,
        broker: ToolBroker | None = None,
        confirm: Callable[[ToolRequest], bool] | None = None,
        tainted: bool = False,
        require_confirmation: bool = True,
    ) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("MCP server name must be a non-empty string")
        clean_name = name.strip()
        if broker is not None:
            broker.invoke(
                "mcp_register",
                {"name": clean_name, "transport": type(client.transport).__name__},
                tainted=bool(tainted),
            )
        elif confirm is not None:
            req = ToolRequest(
                "mcp_register",
                Risk.DESTRUCTIVE,
                clean_name,
                bool(tainted),
                "registering external MCP server",
            )
            try:
                approved = bool(confirm(req))
            except Exception as exc:
                raise PermissionDenied(
                    f"MCP server registration confirmation failed: {exc}"
                ) from exc
            if not approved:
                raise PermissionDenied(
                    "MCP server registration declined by confirmation"
                )
        elif require_confirmation:
            raise PermissionDenied(
                "MCP server registration requires ToolBroker or explicit confirmation"
            )

        old_client: MCPClient | None = None
        with cls._lock:
            existing = cls._servers.get(clean_name)
            if existing is not None and existing is not client:
                old_client = existing
            cls._servers[clean_name] = client
        if old_client is not None:
            try:
                old_client.close()
            except Exception:
                pass

    @classmethod
    def connect_http(
        cls,
        name: str,
        url: str,
        headers: dict[str, str] | None = None,
        allow_loopback: bool = False,
        offline_check_fn: Callable[[], bool] | None = None,
        broker: ToolBroker | None = None,
        confirm: Callable[[ToolRequest], bool] | None = None,
        tainted: bool = False,
        policy: MCPServerPolicy | None = None,
    ) -> MCPClient:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("MCP server name must be a non-empty string")
        if broker is None and confirm is None:
            raise PermissionDenied(
                "MCP HTTP registration requires ToolBroker or explicit confirmation"
            )
        transport = StreamableHttpMCPTransport(
            url=url,
            headers=headers,
            allow_loopback=allow_loopback,
            offline_check_fn=offline_check_fn,
            broker=broker,
            confirm=confirm,
            tainted=tainted,
            require_confirmation=True,
        )
        client = MCPClient(name=name.strip(), transport=transport, policy=policy)
        try:
            cls.register_server(
                name=name.strip(),
                client=client,
                broker=broker,
                confirm=confirm,
                tainted=tainted,
                require_confirmation=True,
            )
        except Exception:
            client.close()
            raise
        return client

    @classmethod
    def unregister_server(cls, name: str) -> MCPClient | None:
        with cls._lock:
            client = cls._servers.pop(name, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        return client

    @classmethod
    def clear(cls) -> None:
        with cls._lock:
            clients = list(cls._servers.values())
            cls._servers.clear()
        for client in clients:
            try:
                client.close()
            except Exception:
                pass

    @classmethod
    def get_server(cls, name: str) -> MCPClient | None:
        with cls._lock:
            return cls._servers.get(name)

    @classmethod
    def list_servers(cls) -> dict[str, MCPClient]:
        with cls._lock:
            return dict(cls._servers)

    MAX_REFRESH_WORKERS: int = 8
    DEFAULT_REFRESH_TIMEOUT_SEC: float = 5.0

    @classmethod
    def _collect_from_servers(
        cls,
        cache_attr: str,
        loaded_attr: str,
        fetch_fn: Callable[[MCPClient], list[Any]],
        refresh: bool = False,
        timeout_sec: float | None = None,
    ) -> list[Any]:
        with cls._lock:
            servers = list(cls._servers.values())
        if not servers:
            return []

        results_by_idx: dict[int, list[Any]] = {}
        to_fetch: list[tuple[int, MCPClient]] = []
        for idx, srv in enumerate(servers):
            if not refresh and bool(getattr(srv, loaded_attr, False)):
                cached = getattr(srv, cache_attr, None)
                results_by_idx[idx] = (
                    list(cached.values()) if isinstance(cached, dict) else []
                )
            else:
                to_fetch.append((idx, srv))

        if to_fetch:
            effective_timeout = (
                cls.DEFAULT_REFRESH_TIMEOUT_SEC
                if timeout_sec is None
                else max(0.01, float(timeout_sec))
            )
            max_workers = max(1, min(cls.MAX_REFRESH_WORKERS, len(to_fetch)))
            pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix="mcp-refresh",
            )
            try:
                future_to_idx: dict[concurrent.futures.Future, int] = {
                    pool.submit(fetch_fn, srv): idx for idx, srv in to_fetch
                }
                done, not_done = concurrent.futures.wait(
                    future_to_idx.keys(),
                    timeout=effective_timeout,
                )
                for fut in done:
                    idx = future_to_idx[fut]
                    try:
                        items = fut.result()
                        if items:
                            results_by_idx[idx] = list(items)
                    except Exception:
                        pass
                for fut in not_done:
                    fut.cancel()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        collected: list[Any] = []
        for idx in range(len(servers)):
            items = results_by_idx.get(idx)
            if items:
                collected.extend(items)
        return collected

    @classmethod
    def list_all_tools(
        cls,
        refresh: bool = False,
        timeout_sec: float | None = None,
    ) -> list[MCPToolDefinition]:
        return cls._collect_from_servers(
            cache_attr="available_tools",
            loaded_attr="_tools_loaded",
            fetch_fn=lambda s: s.list_tools(apply_policy=True),
            refresh=refresh,
            timeout_sec=timeout_sec,
        )

    @classmethod
    def list_all_resources(
        cls,
        refresh: bool = False,
        timeout_sec: float | None = None,
    ) -> list[MCPResourceDefinition]:
        return cls._collect_from_servers(
            cache_attr="available_resources",
            loaded_attr="_resources_loaded",
            fetch_fn=lambda s: s.list_resources(),
            refresh=refresh,
            timeout_sec=timeout_sec,
        )

    @classmethod
    def list_all_prompts(
        cls,
        refresh: bool = False,
        timeout_sec: float | None = None,
    ) -> list[MCPPromptDefinition]:
        return cls._collect_from_servers(
            cache_attr="available_prompts",
            loaded_attr="_prompts_loaded",
            fetch_fn=lambda s: s.list_prompts(),
            refresh=refresh,
            timeout_sec=timeout_sec,
        )

    @classmethod
    def format_status(cls, color_enabled: bool = False) -> str:
        lines = ["Model Context Protocol (MCP Hub Status):"]
        with cls._lock:
            servers_snapshot = list(cls._servers.items())
        if not servers_snapshot:
            lines.append(
                "  (No active MCP servers connected. Use /mcp connect <command>)"
            )
            lines.append(
                "  Supported: STDIO + Streamable HTTP/SSE (GitHub MCP, Filesystem, Memory, Git, Windows-MCP)"
            )
            return "\n".join(lines)
        for name, s in servers_snapshot:
            flags = []
            if s.policy.read_only:
                flags.append("read-only")
            if s.policy.lockdown_mode:
                flags.append("lockdown")
            flag_str = f" [{', '.join(flags)}]" if flags else ""
            lines.append(
                f"  - Server: {name} (Running{flag_str}, {len(s.available_tools)} tools)"
            )
            for t_name, t in s.available_tools.items():
                lines.append(f"    * {t_name} [{t.risk.name}]: {t.description}")
        return "\n".join(lines)
