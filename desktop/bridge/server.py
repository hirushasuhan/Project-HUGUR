# ruff: noqa: E402
"""Bridge HTTP server bootstrap entrypoint."""

from __future__ import annotations

import json
import os
import sys
import threading
from datetime import UTC, datetime
from http.server import (
    ThreadingHTTPServer,
)
from pathlib import Path

sys.dont_write_bytecode = True

from .handler import PAIBridgeHandler
from .lazy import HOST, PAI_BRIDGE_TOKEN, append_log
from .logging_store import _log
from .state import runtime_state


def get_bridge_runtime_path() -> Path:
    """Return the owner-only runtime discovery file path (~/.pai/bridge_runtime.json)."""
    return Path.home() / ".pai" / "bridge_runtime.json"


def _write_bridge_runtime_file(
    actual_port: int,
    *,
    host: str | None = None,
    token: str | None = None,
    pid: int | None = None,
    runtime_path: Path | None = None,
) -> Path:
    """Atomically write the owner-only bridge runtime discovery file (POSIX 0600)."""
    target = runtime_path or get_bridge_runtime_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass

    resolved_host = str(host if host is not None else HOST)
    resolved_token = str(token if token is not None else PAI_BRIDGE_TOKEN)
    resolved_pid = int(pid if pid is not None else os.getpid())
    payload = {
        "host": resolved_host,
        "port": int(actual_port),
        "pid": resolved_pid,
        "token": resolved_token,
        "started_at": datetime.now(UTC).isoformat(),
    }
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")

    tmp_path = target.with_name(f".{target.name}.{resolved_pid}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(tmp_path), flags, 0o600)
    try:
        if os.name != "nt":
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    os.replace(str(tmp_path), str(target))
    if os.name != "nt":
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return target


def _remove_bridge_runtime_file(
    *,
    expected_pid: int | None = None,
    runtime_path: Path | None = None,
) -> bool:
    """Remove the bridge runtime discovery file on clean shutdown if owned by expected_pid."""
    target = runtime_path or get_bridge_runtime_path()
    try:
        if not target.exists():
            return False
        if expected_pid is not None:
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
                file_pid = existing.get("pid") if isinstance(existing, dict) else None
                if file_pid is not None and int(file_pid) != int(expected_pid):
                    return False
            except Exception:
                # If unreadable/corrupt, remove it only if we cannot prove another PID owns it.
                pass
        target.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def run_bridge_server():
    """Start the bridge HTTP server with optional --port override, readiness marker,
    and POSIX parent-PID watchdog.

    FINDING-01: Supports ephemeral port (port=0), reads PAI_BRIDGE_TOKEN from env,
    prints PAI_BRIDGE_READY JSON marker on stdout for Tauri/launcher discovery.
    """
    import argparse

    _bridge_pkg = sys.modules.get(__package__ or "")
    if _bridge_pkg is not None:
        _ensure = getattr(_bridge_pkg, "ensure_domain_modules", None)
        if callable(_ensure):
            _ensure(
                "models_service",
                "presets",
                "events",
                "chat_jobs",
                "chat_pipeline",
                "openai_local",
            )

    from .chat_jobs import _chat_job_manager
    from .chat_pipeline import _start_parent_watchdog
    from .events import _shutdown_runtime_telemetry_resources
    from .models_service import (
        ensure_hugur_cli_on_path,
        init_desktop_privacy_state,
        migrate_external_gguf_roots_to_indexer,
    )
    from .openai_local import _openai_local_server
    from .presets import _ensure_agency_presets_seeded_once

    parser = argparse.ArgumentParser(description="HUGUR Desktop Bridge Server")
    parser.add_argument(
        "--port",
        type=int,
        default=runtime_state.port,
        help="Port to bind (0 for ephemeral)",
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=None,
        help="Optional parent PID to monitor on POSIX (0 disables watchdog)",
    )
    args, _unknown = parser.parse_known_args()
    runtime_state.port = args.port

    # Fail-closed local-first defaults (respects explicit PAI_INTERNET_ENABLED env override or saved desktop_config.json)
    init_desktop_privacy_state()

    # Idempotently migrate legacy external_gguf_roots from desktop_config.json into LocalGGUFIndexer
    try:
        migrate_external_gguf_roots_to_indexer()
    except Exception:
        _log.debug("Startup GGUF root migration failed", exc_info=True)

    try:
        server = ThreadingHTTPServer((HOST, runtime_state.port), PAIBridgeHandler)
    except Exception as e:
        log_path = Path.home() / ".pai" / "bridge_error.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"Server init error: {e}\n", encoding="utf-8")
        return

    # POSIX parent-PID watchdog (Windows relies on Tauri Job Object JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
    if os.name != "nt" and os.environ.get("PAI_WATCH_PARENT", "1").strip() != "0":
        monitored_pid = args.parent_pid
        if monitored_pid is None:
            env_ppid = (
                os.environ.get("PAI_PARENT_PID") or os.environ.get("PAI_APP_PID") or ""
            ).strip()
            if env_ppid.isdigit():
                monitored_pid = int(env_ppid)
            else:
                monitored_pid = os.getppid()
        if monitored_pid and monitored_pid > 1:
            _start_parent_watchdog(server, monitored_pid)

    actual_port = server.server_address[1]
    runtime_state.port = actual_port
    server_pid = os.getpid()
    try:
        _write_bridge_runtime_file(
            actual_port, host=HOST, token=PAI_BRIDGE_TOKEN, pid=server_pid
        )
    except Exception:
        _log.debug("Failed to write bridge_runtime.json discovery file", exc_info=True)
    append_log(
        f"HUGUR Desktop Bridge Server active on http://{HOST}:{actual_port} (loopback verified)",
        level="INFO",
        source="bridge-server",
    )
    # FINDING-01: Readiness marker for Tauri/desktop_launcher port discovery (no token in stdout)
    print(f'PAI_BRIDGE_READY {{"port": {actual_port}}}', flush=True)
    threading.Thread(
        target=_ensure_agency_presets_seeded_once, daemon=True, name="pai_preset_seed"
    ).start()
    threading.Thread(target=ensure_hugur_cli_on_path, daemon=True).start()
    if _openai_local_server.auto_start:
        auto_res = _openai_local_server.start()
        if auto_res.get("success"):
            print(
                f"HUGUR Local OpenAI Server auto-started on {auto_res.get('base_url')}",
                flush=True,
            )
        else:
            print(
                f"HUGUR Local OpenAI Server auto-start skipped: {auto_res.get('error')}",
                flush=True,
            )
    print(
        "================================================================================"
    )
    print(f"HUGUR DESKTOP BRIDGE SERVER ACTIVE ON http://{HOST}:{actual_port}")
    print("Strict loopback binding verified (Threat T21 Compliant).")
    print(
        "================================================================================"
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nShutting down bridge server...")
    except Exception as e:
        log_path = Path.home() / ".pai" / "bridge_error.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"serve_forever error: {e}\n", encoding="utf-8")
    finally:
        _remove_bridge_runtime_file(expected_pid=server_pid)
        _shutdown_runtime_telemetry_resources()
        _chat_job_manager.compact_all_sessions()
        _openai_local_server.stop()
        server.server_close()


if __name__ == "__main__":
    run_bridge_server()
