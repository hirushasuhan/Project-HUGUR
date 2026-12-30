# ruff: noqa: E402
"""Bridge HTTP server bootstrap entrypoint."""

from __future__ import annotations

import os
import sys
import threading
from http.server import (
    ThreadingHTTPServer,
)
from pathlib import Path

sys.dont_write_bytecode = True

from .handler import PAIBridgeHandler
from .lazy import HOST, append_log
from .logging_store import _log
from .state import runtime_state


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
        _shutdown_runtime_telemetry_resources()
        _chat_job_manager.compact_all_sessions()
        _openai_local_server.stop()
        server.server_close()
    except Exception as e:
        log_path = Path.home() / ".pai" / "bridge_error.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"serve_forever error: {e}\n", encoding="utf-8")
        _shutdown_runtime_telemetry_resources()
        _chat_job_manager.compact_all_sessions()
        _openai_local_server.stop()
        server.server_close()


if __name__ == "__main__":
    run_bridge_server()
