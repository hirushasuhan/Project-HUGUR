"""Tiered PowerShell & CMD Terminal Task Executor for HUGUR AI.

Provides safe Windows / cross-platform terminal automation for CLI & Desktop:
- Fail-closed catastrophic / credential-theft command blocklist (always denied).
- Tier 1 (instant read-only): read-only telemetry (`Get-Process`, `Get-Service`,
  `ipconfig`, `systeminfo`, `git status`, `ollama list`, etc.).
- Tier 2 (HITL-gated general terminal): general PowerShell (`/ps`) & CMD (`/cmd`)
  tasks staged with explicit Approve & Execute confirmation (or executed cleanly
  once approved), returning formatted stdout/stderr, exit code & graphical output.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__ == "research":
    from research import ingest
else:
    import ingest

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

# Strictly blocked catastrophic / credential-extraction / remote-cradle patterns
_CATASTROPHIC_PATTERNS = (
    re.compile(r"(?i)\bnetsh\b.*\bkey\s*=\s*clear\b"),
    re.compile(r"(?i)\b(?:format|diskpart|bcdedit)\b"),
    re.compile(r"(?i)\bcipher\s+/w\b"),
    re.compile(r"(?i)\breg\s+(?:save|export)\s+hklm\\(?:sam|security|system)\b"),
    re.compile(r"(?i)(?:iex|invoke-expression)\s*\(.*(?:iwr|invoke-webrequest|curl|wget|net\.webclient)"),
    re.compile(r"(?i)(?:remove-item|rm|del|rmdir|rd)\s+.*?(?:[A-Za-z]:\\(?:\s|$|\*)|-recurse\s+[A-Za-z]:\\Windows)"),
    re.compile(r"(?i)\b(?:mimikatz|procdump|lsass)\b"),
)

_SAFE_PS_PREFIXES = (
    "get-process", "get-service", "get-netadapter", "get-netipaddress",
    "get-netipconfiguration", "get-volume", "get-disk", "get-computerinfo",
    "get-childitem", "test-connection", "test-netconnection", "resolve-dnsname",
    "get-ciminstance", "get-date", "get-location", "get-uptime",
)

_SAFE_CMD_EXACT_PREFIXES = (
    "ipconfig", "systeminfo", "tasklist", "whoami", "hostname", "ver",
    "netstat -ano", "netstat -an", "arp -a", "route print", "getmac",
    "python --version", "pip list", "node -v", "npm -v", "cargo --version",
    "rustc --version", "ollama list", "ollama ps", "git --version",
    "git status", "git branch", "git remote -v", "git log -n",
)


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


def assess_terminal_command(shell_kind: str, command: str) -> Tuple[str, str]:
    """Returns ('blocked'|'readonly'|'confirm_required', reason)."""
    cmd = (command or "").strip()
    if not cmd:
        return "blocked", "Empty terminal command."
    for pat in _CATASTROPHIC_PATTERNS:
        if pat.search(cmd):
            return "blocked", f"Blocked unsafe system or credential-extraction command pattern ({pat.pattern[:48]})."

    low = cmd.lower().strip()
    has_multi_chain = any(tok in cmd for tok in ("&&", ";", ">", "<", "`"))
    if not has_multi_chain:
        if any(low == p or low.startswith(p + " ") for p in _SAFE_CMD_EXACT_PREFIXES):
            return "readonly", "Allowlisted read-only diagnostic command."
        if shell_kind == "powershell" and any(low.startswith(p) for p in _SAFE_PS_PREFIXES):
            # Allow only read-only filtering/formatting pipes cleanly
            if "|" in cmd:
                rhs = cmd.split("|", 1)[1].strip().lower()
                if any(rhs.startswith(f) for f in ("select-object", "sort-object", "where-object", "format-table", "select ", "sort ", "where ", "ft ")):
                    return "readonly", "Read-only PowerShell inspection pipeline."
            else:
                return "readonly", "Read-only PowerShell Get-* cmdlet."
    return "confirm_required", "Mutating or general terminal execution requires user approval."


def run_terminal_task(
    command: str,
    shell_kind: str = "powershell",
    cwd: Optional[str] = None,
    approved: bool = False,
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """Executes PowerShell (`-NoProfile -NonInteractive -Command`) or CMD safely."""
    tier, reason = assess_terminal_command(shell_kind, command)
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

    work_dir = Path(cwd).resolve() if (cwd and Path(cwd).is_dir()) else Path.cwd().resolve()
    if shell_kind == "cmd":
        argv = ["cmd.exe", "/d", "/s", "/c", command] if sys.platform == "win32" else ["sh", "-c", command]
    else:
        argv = (
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command]
            if sys.platform == "win32"
            else ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
        )

    t0 = time.monotonic()
    try:
        kwargs: Dict[str, Any] = {
            "cwd": str(work_dir),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "stdin": subprocess.DEVNULL,
            "timeout": timeout,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = _NO_WINDOW
        proc = subprocess.run(argv, **kwargs)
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


def detect_terminal_intent(prompt: str) -> Optional[Dict[str, str]]:
    """Detects explicit /ps, /powershell, /cmd or clear PowerShell/CMD terminal tasks."""
    raw = (prompt or "").strip()
    if not raw:
        return None
    low = raw.lower()

    if low.startswith(("/ps ", "/ps\n")):
        return {"shell": "powershell", "command": raw[len("/ps"):].strip()}
    if low.startswith(("/powershell ", "/powershell\n")):
        return {"shell": "powershell", "command": raw[len("/powershell"):].strip()}
    if low.startswith(("/cmd ", "/cmd\n")):
        return {"shell": "cmd", "command": raw[len("/cmd"):].strip()}
    if low.startswith(("/terminal ", "/terminal\n")):
        cmd = raw[len("/terminal"):].strip()
        return {"shell": "powershell" if "get-" in cmd.lower() else "cmd", "command": cmd}

    # Natural language: quoted/backticked command with explicit powershell/cmd run intent
    if any(k in low for k in ("powershell", "terminal eke", "terminal eken", "cmd eken", "cmd command")):
        if any(v in low for v in ("run ", "execute", "run karanna", "execute karanna", "ganna", "balanna", "check")):
            m = re.search(r"`([^`]+)`", raw) or re.search(r"[\"']([^\"']+)[\"']", raw)
            if m:
                cmd_txt = m.group(1).strip()
                sh = "powershell" if ("powershell" in low or "get-" in cmd_txt.lower()) else "cmd"
                return {"shell": sh, "command": cmd_txt}
    return None
