#!/usr/bin/env python3
"""Send fixed-schema HUGUR operational file metadata to Stitch Loop.

The tool never reads log, trace, session, quota, or evaluation content.
Only file presence, byte size, modification time, and directory file counts
cross the Stitch boundary. Running it without --dry-run sends this metadata.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PAI_HOME = Path.home() / ".pai"
DEFAULT_STATE_FILE = PAI_HOME / "stitch_sync_state.json"

STREAMS = ("logs", "shadow", "traces", "quota", "evals")
FILES = {
    "logs": (
        ("bridge_server", PAI_HOME / "bridge_server.log"),
        ("bridge_server_test", REPO_ROOT / "bridge_server_test.log"),
        ("install", REPO_ROOT / "install.log"),
        ("setup", REPO_ROOT / "setup.log"),
    ),
    "shadow": (("shadow_discrepancies", PAI_HOME / "shadow_discrepancies.jsonl"),),
    "quota": (("quota_ledger", PAI_HOME / "quota_ledger.json"),),
    "evals": (("sandbox_results", REPO_ROOT / "research" / "sandbox_results.json"),),
}


def file_metadata(path: Path, label: str) -> dict[str, Any]:
    """Return only fixed fields; never include the path or file contents."""
    stat = path.stat()
    return {
        "name": label,
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(
            stat.st_mtime, tz=timezone.utc
        ).isoformat(),
    }


def collect_stream(stream: str) -> dict[str, Any]:
    if stream == "traces":
        return {
            label: {
                "file_count": sum(
                    1 for path in (PAI_HOME / label).iterdir() if path.is_file()
                )
                if (PAI_HOME / label).is_dir()
                else 0
            }
            for label in ("traces", "sessions")
        }
    return {
        "files": [
            file_metadata(path, label)
            for label, path in FILES[stream]
            if path.is_file()
        ]
    }


def build_context_payload(
    stream: str, *, expire_hours: int | None = None, environment: str = "local"
) -> dict[str, Any]:
    if stream not in (*STREAMS, "all"):
        raise ValueError(f"Unknown stream: {stream}")
    now = datetime.now(timezone.utc)
    data = (
        {"streams": {name: collect_stream(name) for name in STREAMS}}
        if stream == "all"
        else collect_stream(stream)
    )
    payload: dict[str, Any] = {
        "dataSource": f"hugur-ai-{stream}",
        "description": "HUGUR AI operational metadata only; no local file content",
        "schema": "json: {generated_at: string, files?: object[], streams?: object}",
        "annotations": {
            "project": "hugur-ai",
            "stream": stream,
            "environment": environment,
        },
        "data": {"generated_at": now.isoformat(), **data},
    }
    if expire_hours is not None:
        payload["expireTime"] = (now + timedelta(hours=expire_hours)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    return payload


def resolve_stitch_command() -> list[str]:
    stitch_cmd = shutil.which("stitch.cmd")
    if stitch_cmd:
        cmd_dir = Path(stitch_cmd).resolve().parent
        stitch_js = (
            cmd_dir / "node_modules" / "@google" / "stitch" / "dist" / "stitch.js"
        )
        node_bin = (
            str(cmd_dir / "node.exe")
            if (cmd_dir / "node.exe").is_file()
            else shutil.which("node")
        )
        if stitch_js.is_file() and node_bin:
            return [node_bin, str(stitch_js)]
        return [stitch_cmd]
    stitch_bin = shutil.which("stitch")
    if stitch_bin:
        return [stitch_bin]
    raise FileNotFoundError("Could not find 'stitch' or 'stitch.cmd' on PATH.")


def run_stitch(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*resolve_stitch_command(), *args],
        cwd=str(REPO_ROOT),
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def load_state(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return (
        {
            key: value
            for key, value in data.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        if isinstance(data, dict)
        else {}
    )


def sync_stream(
    stream: str,
    *,
    mode: str,
    context_id: str | None,
    dry_run: bool,
    expire_hours: int | None,
    environment: str,
    state_file: Path,
) -> int:
    payload = build_context_payload(
        stream, expire_hours=expire_hours, environment=environment
    )
    state = load_state(state_file)
    target_id = context_id or (state.get(stream) if mode == "rolling" else None)
    if mode == "edit" and not target_id:
        print("Error: --context-id is required with --mode edit.", file=sys.stderr)
        return 2
    cmd = (
        ["edit", "context", target_id, "--json", json.dumps(payload)]
        if target_id
        else ["create", "context", "--json", json.dumps(payload)]
    )
    if dry_run:
        cmd.append("--dry-run")
    try:
        proc = run_stitch(cmd)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        print(f"Stitch command failed: {exc}", file=sys.stderr)
        return 1
    if proc.stdout:
        print(proc.stdout.strip())
    if proc.stderr:
        print(proc.stderr.strip(), file=sys.stderr)
    if proc.returncode == 0 and not dry_run and mode == "rolling" and not target_id:
        try:
            result = json.loads(proc.stdout)
            new_id = result.get("id") or result.get("context", {}).get("id")
            if isinstance(new_id, str) and new_id:
                state[stream] = new_id
                state_file.parent.mkdir(parents=True, exist_ok=True)
                state_file.write_text(
                    json.dumps(state, indent=2) + "\n", encoding="utf-8"
                )
        except (AttributeError, json.JSONDecodeError):
            pass
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", choices=("all", *STREAMS), default="all")
    parser.add_argument("--per-stream", action="store_true")
    parser.add_argument(
        "--mode", choices=("create", "edit", "rolling"), default="create"
    )
    parser.add_argument("--context-id")
    parser.add_argument("--expire-hours", type=int)
    parser.add_argument("--environment", default="local")
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE_FILE)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.expire_hours is not None and args.expire_hours <= 0:
        parser.error("--expire-hours must be positive")
    streams = STREAMS if args.per_stream and args.stream == "all" else (args.stream,)
    result = 0
    for stream in streams:
        code = sync_stream(
            stream,
            mode=args.mode,
            context_id=args.context_id,
            dry_run=args.dry_run,
            expire_hours=args.expire_hours,
            environment=args.environment,
            state_file=args.state_file,
        )
        if code:
            result = code
    return result


if __name__ == "__main__":
    raise SystemExit(main())
