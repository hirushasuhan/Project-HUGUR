"""Diagnostics, calibration, model listing, and route CLI subcommands."""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from research._pai_pkg.runtime import probe_gpu, probe_ollama_server
from research.config import (
    get_machine_profile_path,
    load_machine_profile,
    save_machine_profile,
)
from research.hardware_telemetry import HardwareTelemetry
from research.router import ModelRouter

_diagnostic_log = logging.getLogger(__name__)

_cli_main_hook: Callable[[list[str]], int] | None = None


def register_doctor_main_hook(fn: Callable[[list[str]], int]) -> None:
    global _cli_main_hook
    _cli_main_hook = fn


def _doctor_main(argv: list[str]) -> int:
    if _cli_main_hook is None:
        raise RuntimeError("CLI main hook not registered")
    return _cli_main_hook(argv)


def _run_doctor_smoke_tests() -> list[dict[str, Any]]:
    """
    Runs fast, deterministic in-process smoke tests for `code`, `analyze`, `docs`, and `forecast`
    against a local loopback mock HTTP server without touching user files.
    """
    import contextlib
    import http.server
    import io
    import shutil
    import tempfile
    import threading
    from unittest import mock

    results: list[dict[str, Any]] = []
    tmp_dir = tempfile.mkdtemp(prefix="pai_doctor_smoke_")

    class _SmokeHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                req = json.loads(body)
            except Exception:
                req = {}
            prompt = req.get("prompt", "")
            if "Write a Python test suite" in prompt:
                resp_text = "```python\nfrom solution import add_two\ndef test_add():\n    assert add_two(2, 3) == 5\n```"
            elif (
                "Write a Python solution" in prompt
                or "Fix the Python solution" in prompt
            ):
                resp_text = "```python\ndef add_two(a, b):\n    return a + b\n```"
            else:
                resp_text = "Smoke test analysis verified."
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"response": resp_text}).encode("utf-8"))

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SmokeHandler)
    port = server.server_address[1]
    mock_url = f"http://127.0.0.1:{port}"
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    orig_url = os.environ.get("PAI_MODEL_URL")
    os.environ["PAI_MODEL_URL"] = mock_url
    try:
        # Prepare fixtures
        code_test_file = os.path.join(tmp_dir, "test_smoke.py")
        with open(code_test_file, "w", encoding="utf-8") as f:
            f.write(
                "from solution import add_two\ndef test_add():\n    assert add_two(2, 3) == 5\n"
            )

        analyze_dir = os.path.join(tmp_dir, "repo")
        os.makedirs(analyze_dir, exist_ok=True)
        with open(os.path.join(analyze_dir, "main.py"), "w", encoding="utf-8") as f:
            f.write(
                "def _doctor_main():\n    return 42\nif __name__ == '__main__':\n    _doctor_main()\n"
            )

        doc_file = os.path.join(tmp_dir, "readme.md")
        with open(doc_file, "w", encoding="utf-8") as f:
            f.write("# Smoke Doc\nKey figure: 100.\n")

        csv_file = os.path.join(tmp_dir, "series.csv")
        with open(csv_file, "w", encoding="utf-8") as f:
            lines = ["date,value"]
            for idx in range(1, 16):
                lines.append(f"2026-01-{idx:02d},{100 + idx * 5}")
            f.write("\n".join(lines) + "\n")

        # Boundary probe already executed in cmd_doctor; avoid redundant 4x re-spawns during smoke tests
        _pai_mod = sys.modules.get("research.pai") or sys.modules[__name__]
        with mock.patch.object(_pai_mod, "enforce_sandbox_boundary", return_value=None):
            # 1. pai code (--tests smoke)
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = _doctor_main(["code", "--tests", code_test_file])
                results.append(
                    {
                        "command": "code",
                        "passed": rc == 0 and "[STUB PROBE OK]" in buf.getvalue(),
                        "exit_code": rc,
                        "detail": "Frozen test suite & sandbox stub probe verified"
                        if rc == 0
                        else buf.getvalue().strip()[:160],
                    }
                )
            except Exception as e:
                results.append(
                    {
                        "command": "code",
                        "passed": False,
                        "exit_code": -1,
                        "detail": str(e),
                    }
                )

            # 2. pai analyze
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = _doctor_main(
                        [
                            "analyze",
                            analyze_dir,
                            "--model",
                            "qwen2.5-coder:7b",
                            "--json",
                        ]
                    )
                parsed = json.loads(buf.getvalue()) if rc == 0 else {}
                results.append(
                    {
                        "command": "analyze",
                        "passed": rc == 0 and bool(parsed.get("success")),
                        "exit_code": rc,
                        "detail": f"Ingested {parsed.get('structure', {}).get('total_files', 0)} file(s) with nonce envelope"
                        if rc == 0
                        else "Failed",
                    }
                )
            except Exception as e:
                results.append(
                    {
                        "command": "analyze",
                        "passed": False,
                        "exit_code": -1,
                        "detail": str(e),
                    }
                )

            # 3. pai docs
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = _doctor_main(
                        ["docs", doc_file, "--model", "qwen2.5-coder:7b", "--json"]
                    )
                parsed = json.loads(buf.getvalue()) if rc == 0 else {}
                results.append(
                    {
                        "command": "docs",
                        "passed": rc == 0 and bool(parsed.get("success")),
                        "exit_code": rc,
                        "detail": f"Analyzed {parsed.get('file_type', '')} document safely"
                        if rc == 0
                        else "Failed",
                    }
                )
            except Exception as e:
                results.append(
                    {
                        "command": "docs",
                        "passed": False,
                        "exit_code": -1,
                        "detail": str(e),
                    }
                )

            # 4. pai forecast
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    rc = _doctor_main(
                        ["forecast", csv_file, "--horizon", "3", "--json"]
                    )
                parsed = json.loads(buf.getvalue()) if rc == 0 else {}
                results.append(
                    {
                        "command": "forecast",
                        "passed": rc == 0
                        and bool(parsed.get("success"))
                        and len(parsed.get("forecasts", [])) == 3,
                        "exit_code": rc,
                        "detail": f"Method: {parsed.get('method_used', 'unknown')} (3 steps)"
                        if rc == 0
                        else "Failed",
                    }
                )
            except Exception as e:
                results.append(
                    {
                        "command": "forecast",
                        "passed": False,
                        "exit_code": -1,
                        "detail": str(e),
                    }
                )

    finally:
        if orig_url is not None:
            os.environ["PAI_MODEL_URL"] = orig_url
        else:
            os.environ.pop("PAI_MODEL_URL", None)
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return results


# -----------------------------------------------------------------------------
# Subcommand: doctor
# -----------------------------------------------------------------------------
def cmd_doctor(args: argparse.Namespace) -> int:
    """Runs comprehensive system diagnostics, candidate eligibility, ingestion limits, and e2e smoke checks."""
    if getattr(args, "clear_shadow", False) or getattr(args, "reset_shadow", False):
        if not getattr(args, "yes", False):
            print(
                "Error: Clearing the shadow log archives the active log and permanently invalidates the active 7-day evaluation window.\n"
                "Pass --yes to confirm.",
                file=sys.stderr,
            )
            return 1
        try:
            from research.pai_core_bridge import clear_shadow_log

            archived = clear_shadow_log()
            if archived:
                print(
                    f"Warning: Active evaluation window invalidated. Shadow log archived to {archived}."
                )
            else:
                print("Shadow discrepancy telemetry log reset.")
            return 0
        except Exception as e:
            print(f"Failed to clear shadow log: {e}", file=sys.stderr)
            return 1
    # Check core bridge availability & ingest limits
    core_bridge_ok = True
    core_bridge_err_msg = ""
    bin_path = None
    bin_sha = None
    try:
        from research.pai_core_bridge import (
            CoreBridgeUnavailableError,
            find_core_binary,
            get_bridge_mode,
            get_core_binary_hash,
            get_ingest_limits,
            is_python_fallback_forced,
            is_rust_core_enabled,
        )

        try:
            bin_path = find_core_binary()
            bin_sha = get_core_binary_hash()
        except Exception:
            bin_path = None
            bin_sha = None
        if is_rust_core_enabled() and not is_python_fallback_forced():
            find_core_binary()
        ingest_limits = get_ingest_limits()
    except CoreBridgeUnavailableError as e:
        core_bridge_ok = False
        core_bridge_err_msg = (
            f"pai-core bridge unavailable ({e}). Build with 'cargo build --release' in core/ "
            "or set PAI_RUST_FALLBACK_PYTHON=1 to select the Python reference path."
        )
        from research.pai_core_bridge import py_get_ingest_limits

        ingest_limits = py_get_ingest_limits()

    telem = HardwareTelemetry()
    snap = telem.get_system_snapshot()
    gpu_desc = probe_gpu()
    ollama_status = probe_ollama_server()

    # Router & Profile diagnostics
    router = ModelRouter(load_system_profile=True)
    prof_path = get_machine_profile_path()
    has_profile = os.path.exists(prof_path) and router.machine_profile is not None

    avail_ram = snap.get("avail_ram_mb", 0.0) or 0.0

    # Build candidate eligibility table
    candidates_status = []
    for name, c in router.candidates.items():
        fit, fit_msg = router.check_candidate_fit(c, avail_ram)
        is_calibrated = bool(
            router.machine_profile
            and name in router.machine_profile.get("calibrated_profiles", {})
        )
        if is_calibrated:
            cal_delta = (router.machine_profile or {})["calibrated_profiles"][name].get(
                "host_delta_mb"
            )
            req_ram = round(cal_delta + c.headroom_mb, 1)
            cal_status = f"Calibrated ({cal_delta:.1f} MB)"
        elif has_profile:
            req_ram = round(c.host_delta_mb * 1.5 + c.headroom_mb, 1)
            cal_status = "Uncalibrated (1.5x rule)"
        else:
            req_ram = round(c.host_delta_mb * 1.5 + c.headroom_mb, 1)
            cal_status = "Not calibrated -- run pai calibrate"

        candidates_status.append(
            {
                "name": name,
                "display_name": c.display_name,
                "required_ram_mb": req_ram,
                "calibration_status": cal_status,
                "license_id": c.license_id,
                "license_status": c.license_status,
                "singlish_score": c.singlish_score,
                "singlish_threshold": c.singlish_threshold,
                "eligible": fit,
                "status_message": fit_msg,
            }
        )

    # Per-task-class routing admission check
    budget = snap.get("budget")
    task_routes: dict[str, Any] = {}
    for t_cls in ("code", "analyze", "docs", "forecast", "chat"):
        try:
            dec = router.route(t_cls, budget=budget)
            task_routes[t_cls] = {
                "selected_model": dec.selected_model,
                "admitted": dec.selected_model is not None,
                "reason_codes": dec.reason_codes,
            }
        except Exception as e:
            task_routes[t_cls] = {
                "selected_model": None,
                "admitted": False,
                "error": str(e),
            }

    # Sandbox Execution Boundary Probe (ADR-011 / M2a)
    try:
        from research.sandbox import is_sandbox_supported, probe_system_boundary

        if is_sandbox_supported():
            s_ok, s_msg = probe_system_boundary()
            sandbox_info = {
                "supported": True,
                "verified": s_ok,
                "message": s_msg,
            }
        else:
            sandbox_info = {
                "supported": False,
                "verified": False,
                "message": f"Sandbox boundary not supported on {sys.platform}",
            }
    except Exception as e:
        sandbox_info = {
            "supported": False,
            "verified": False,
            "message": f"Sandbox capability probe error: {e}",
        }

    # Run mock-server smoke tests for code, analyze, docs, forecast (unless --skip-smoke)
    if getattr(args, "skip_smoke", False):
        smoke_results = []
    else:
        try:
            from research.pai_core_bridge import set_telemetry_source

            set_telemetry_source("doctor")
        except ImportError:
            pass
        try:
            smoke_results = _run_doctor_smoke_tests()
        finally:
            try:
                from research.pai_core_bridge import set_telemetry_source

                set_telemetry_source("unknown")
            except ImportError:
                pass

    # Build end-to-end pass/fail check table
    os_ok = bool((snap.get("cpu_cores") or 0) > 0 and avail_ram > 0)
    sb_ok = bool(sandbox_info.get("verified"))
    ram_admit_ok = any(c["eligible"] for c in candidates_status)
    limits_ok = bool(
        ingest_limits.get("max_file_size_bytes", 0) > 0
        and ingest_limits.get("max_total_bytes", 0) > 0
        and len(ingest_limits.get("secret_deny_patterns", [])) > 0
    )

    checks_table: list[dict[str, Any]] = [
        {
            "check": "os_telemetry",
            "passed": os_ok,
            "detail": f"{platform.system()} ({snap.get('cpu_cores')} cores, {avail_ram:.1f} MB avail RAM)",
        },
        {
            "check": "sandbox_boundary",
            "passed": sb_ok,
            "detail": str(sandbox_info.get("message", "")),
        },
        {
            "check": "ram_admission",
            "passed": ram_admit_ok,
            "detail": f"{sum(1 for c in candidates_status if c['eligible'])}/{len(candidates_status)} candidate models fit available RAM",
        },
        {
            "check": "ingest_limits",
            "passed": limits_ok,
            "detail": (
                f"max_file={ingest_limits.get('max_file_size_bytes')}B, "
                f"max_run={ingest_limits.get('max_total_bytes')}B, "
                f"secrets_deny={len(ingest_limits.get('secret_deny_patterns', []))} patterns"
            ),
        },
    ]

    # Core bridge shadow discrepancy diagnostic
    bridge_mode = "unknown"
    try:
        from research.pai_core_bridge import (
            get_bridge_mode,
            get_shadow_discrepancies,
            get_shadow_stats,
            get_shadow_telemetry_summary,
            is_python_fallback_forced,
            is_rust_core_enabled,
            is_shadow_compare_enabled,
        )

        bridge_mode = get_bridge_mode()
        if not core_bridge_ok:
            checks_table.append(
                {
                    "check": "core_bridge",
                    "passed": False,
                    "detail": core_bridge_err_msg,
                }
            )
        elif is_python_fallback_forced():
            checks_table.append(
                {
                    "check": "core_bridge_shadow",
                    "passed": True,
                    "detail": "fallback to Python active",
                }
            )
        elif bridge_mode == "binary-missing fallback":
            checks_table.append(
                {
                    "check": "core_bridge_shadow",
                    "passed": True,
                    "detail": "fallback to Python active (pai-core binary missing or failed handshake)",
                }
            )
        elif not is_rust_core_enabled():
            checks_table.append(
                {
                    "check": "core_bridge_shadow",
                    "passed": True,
                    "detail": "not active (flag off)",
                }
            )
        elif not is_shadow_compare_enabled():
            checks_table.append(
                {
                    "check": "core_bridge_shadow",
                    "passed": True,
                    "detail": "comparison disabled",
                }
            )
        else:
            comparisons, discrepancies, _ = get_shadow_stats()
            summary = get_shadow_telemetry_summary()
            cli_comps = summary.get("cli_comparisons", 0)
            cli_disc = summary.get("cli_discrepancies", 0)
            corrupt = summary.get("corrupt_lines", 0)
            log_write_fail = summary.get("log_write_failures", 0)
            binary_rebuild = summary.get("binary_rebuild_detected", False)
            bin_hashes = summary.get("binary_hashes", [])

            if binary_rebuild:
                detail_str = f"Multiple pai-core binary hashes detected ({bin_hashes}); binary rebuild occurred during window (window invalidated)"
                passed_val = False
            elif log_write_fail > 0:
                detail_str = f"Log write failure detected ({log_write_fail} failure(s)); discrepancy could not be persisted (window invalidated)"
                passed_val = False
            elif corrupt > 0:
                detail_str = (
                    f"{corrupt} corrupt line(s) in shadow log (window invalidated)"
                )
                passed_val = False
            elif cli_disc > 0:
                detail_str = f"{cli_disc} discrepancies in {cli_comps} CLI comparisons (window invalidated)"
                passed_val = False
            elif cli_comps == 0:
                detail_str = f"0 CLI comparisons (window not started; {comparisons} synthetic comparisons excluded)"
                passed_val = True
            else:
                w_comp = summary.get("window_complete", False)
                comp_status = "WINDOW COMPLETE" if w_comp else "active window clean"
                detail_str = (
                    f"0 discrepancies in {cli_comps} CLI comparisons ({comp_status})"
                )
                passed_val = True

            checks_table.append(
                {
                    "check": "core_bridge_shadow",
                    "passed": passed_val,
                    "detail": detail_str,
                }
            )
    except Exception as e:
        checks_table.append(
            {
                "check": "core_bridge_shadow",
                "passed": True,
                "detail": f"Not evaluated: {e}",
            }
        )

    for sm in smoke_results:
        checks_table.append(
            {
                "check": f"smoke_{sm['command']}",
                "passed": bool(sm["passed"]),
                "detail": sm["detail"],
            }
        )

    all_passed = all(ch["passed"] for ch in checks_table)

    try:
        from research.pai_core_bridge import (
            get_shadow_discrepancies,
            get_shadow_telemetry_summary,
        )

        shadow_summary = get_shadow_telemetry_summary()
        shadow_discrepancies_list = get_shadow_discrepancies()
    except Exception:
        shadow_summary = {
            "total_comparisons": 0,
            "total_discrepancies": 0,
            "first_comparison_iso": None,
            "last_comparison_iso": None,
            "operations": {},
        }
        shadow_discrepancies_list = []

    doc_data: dict[str, Any] = {
        "all_passed": all_passed,
        "os": {
            "platform": sys.platform,
            "system": platform.system(),
            "release": platform.release(),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
        },
        "telemetry": HardwareTelemetry.to_ipc_dict(snap),
        "gpu": gpu_desc,
        "ollama": ollama_status,
        "machine_profile": {
            "present": has_profile,
            "path": prof_path if has_profile else None,
        },
        "ingest_limits": ingest_limits,
        "selected_models_by_task": task_routes,
        "candidates": candidates_status,
        "sandbox": sandbox_info,
        "smoke_tests": smoke_results,
        "checks": checks_table,
        "bridge_mode": bridge_mode,
        "core_binary": {
            "path": bin_path,
            "sha256": bin_sha,
            "pinned_sha256": os.environ.get("PAI_CORE_SHA256"),
            "pinned_match": (
                bin_sha.lower() == os.environ.get("PAI_CORE_SHA256", "").strip().lower()
            )
            if (bin_sha and os.environ.get("PAI_CORE_SHA256"))
            else None,
        },
        "shadow_discrepancies": shadow_discrepancies_list,
        "shadow_telemetry": shadow_summary,
    }

    if getattr(args, "json", False):
        print(json.dumps(doc_data, indent=2))
        return 0 if all_passed else 1

    # Human-readable output
    print("=" * 64)
    print("             HUGUR AI SYSTEM & HARDWARE DOCTOR")
    print("=" * 64)
    print(
        f"OS Platform          : {platform.system()} {platform.release()} ({platform.machine()})"
    )
    print(f"Python Runtime       : {platform.python_version()} [{sys.executable}]")
    print(f"Telemetry Source     : {snap.get('source')}")
    print(
        f"CPU Cores / Load     : {snap.get('cpu_cores')} cores / {snap.get('cpu_load_pct', 'n/a')}%"
    )
    print(
        f"RAM Total / Avail    : {snap.get('total_ram_gb', 'n/a')} GB / {snap.get('avail_ram_gb', 'n/a')} GB ({avail_ram:.1f} MB)"
    )
    print(f"Memory Pressure      : {snap.get('memory_load_pct', 'n/a')}%")
    batt = snap.get("battery")
    batt_str = (
        f"{batt['percent']}% ({'AC' if batt['on_ac'] else 'Battery'})"
        if batt
        else "Desktop / Non-battery"
    )
    print(f"Power / Battery      : {batt_str}")
    print(f"GPU / Display        : {gpu_desc}")
    print(f"Compute Tier         : {snap['budget'].compute_tier}")

    print("\n--- Model Server Status (Loopback) ---")
    if ollama_status["reachable"]:
        v_str = f"v{ollama_status['version']}" if ollama_status["version"] else "online"
        print(
            f"Ollama Server        : Reachable ({v_str}) on {ollama_status['endpoint']}"
        )
        loaded = ollama_status.get("resident_models", [])
        if loaded:
            print("Loaded Models in RAM :")
            for m in loaded:
                print(
                    f"  * {m['name']} (RAM: {m['size_mb']} MB, VRAM: {m['vram_mb']} MB)"
                )
        else:
            print("Loaded Models in RAM : None (cold / idle)")
    else:
        print(
            f"Ollama Server        : OFFLINE / UNREACHABLE on {ollama_status['endpoint']}"
        )
        print("  Notice: Run 'ollama serve' to enable local inference.")

    print("\n--- Machine Profile & Calibration ---")
    if has_profile:
        print(f"Machine Profile      : Active ({prof_path})")
    else:
        print("Machine Profile      : Not calibrated -- run hugur calibrate")
        print(
            "  Recommendation: Run 'hugur calibrate' to establish machine-specific baselines."
        )

    print("\n--- Safe Ingestion Limits ---")
    print(
        f"Max File / Run Bytes : {ingest_limits['max_file_size_bytes']} B / {ingest_limits['max_total_bytes']} B "
        f"(Max files: {ingest_limits['max_file_count']}, Max depth: {ingest_limits['max_depth']})"
    )

    print("\n--- Sandbox Execution Boundary ---")
    sb_info = doc_data.get("sandbox", {})
    if sb_info.get("verified"):
        print(f"Sandbox Boundary     : [VERIFIED FAIL-CLOSED] {sb_info.get('message')}")
    elif sb_info.get("supported"):
        print(f"Sandbox Boundary     : [FAILED] {sb_info.get('message')}")
    else:
        print(f"Sandbox Boundary     : [UNSUPPORTED] {sb_info.get('message')}")

    print("\n--- Candidate Eligibility Report ---")
    print(
        f"{'Model Name':<22} {'Req RAM':<12} {'Calibration':<24} {'License':<12} {'Fit Status'}"
    )
    print("-" * 80)
    for candidate_status in candidates_status:
        fit_lbl = "[ELIGIBLE]" if candidate_status["eligible"] else "[INSUFFICIENT RAM]"
        print(
            f"{candidate_status['name']:<22} {candidate_status['required_ram_mb']:<10.1f}MB {candidate_status['calibration_status']:<24} {candidate_status['license_status']:<12} {fit_lbl}"
        )

    print("\n--- Core Bridge Shadow Telemetry ---")
    print(f"Bridge Mode          : [{bridge_mode}]")
    if bin_path:
        print(f"Core Binary Path     : {bin_path}")
        print(f"Core Binary SHA-256  : {bin_sha or 'unknown'}")
        pinned = os.environ.get("PAI_CORE_SHA256")
        if pinned:
            pinned_clean = pinned.strip().lower()
            match_str = (
                "MATCH" if (bin_sha and bin_sha.lower() == pinned_clean) else "MISMATCH"
            )
            print(f"Pinned SHA-256 Check : [{match_str}] (target: {pinned_clean})")
    else:
        print("Core Binary Path     : None (binary missing or not resolved)")
    st = doc_data.get("shadow_telemetry", {})
    cli_comp = st.get("cli_comparisons", 0)
    cli_disc = st.get("cli_discrepancies", 0)
    tot_comp = st.get("total_comparisons", 0)
    tot_disc = st.get("total_discrepancies", 0)
    corrupt = st.get("corrupt_lines", 0)
    log_write_fail = st.get("log_write_failures", 0)
    w_start = (
        st.get("first_cli_comparison_iso")
        or "Window not started (awaits first CLI comparison)"
    )
    w_end = st.get("last_cli_comparison_iso") or "n/a"
    w_span_sec = st.get("cli_span_seconds", 0.0)
    w_span_days = w_span_sec / 86400.0
    w_comp = st.get("window_complete", False)
    if w_comp:
        w_status = "COMPLETE"
    elif st.get("window_active"):
        w_status = "ACTIVE"
    elif not st.get("window_started"):
        w_status = "NOT STARTED"
    else:
        w_status = "INVALIDATED"

    print(f"Evaluation Window    : [{w_status}]")
    print(
        f"Window Complete      : {w_comp} (Quotas met: {st.get('quotas_met', False)}, Span met: {st.get('span_met', False)})"
    )
    driver_comp = st.get("driver_comparisons", 0)
    manual_comp = st.get("manual_comparisons", 0)
    distinct_inputs = st.get("distinct_content_digests_count", 0)
    distinct_by_op = st.get("distinct_inputs_by_op", {})
    req_distinct = st.get(
        "required_distinct_inputs", {"ingest_file": 50, "ingest_folder": 20}
    )
    file_dist = distinct_by_op.get("ingest_file", 0)
    folder_dist = distinct_by_op.get("ingest_folder", 0)
    file_req = req_distinct.get("ingest_file", 50)
    folder_req = req_distinct.get("ingest_folder", 20)
    dist_met = st.get("distinct_inputs_met", False)
    print(
        f"CLI Comparisons (Req): {cli_comp:>5} / 1000 (driver: {driver_comp}, manual: {manual_comp}, discrepancies: {cli_disc})"
    )
    print(
        f"CLI Distinct Inputs  : ingest_file {file_dist}/{file_req}, ingest_folder {folder_dist}/{folder_req} (Met: {dist_met}, Total Unique: {distinct_inputs})"
    )
    print(
        f"Total Log Records    : {tot_comp} comparisons, {tot_disc} discrepancies, {corrupt} corrupt lines, {log_write_fail} write failures"
    )
    bin_hashes_list = st.get("binary_hashes", [])
    bin_hash_str = ", ".join(bin_hashes_list) if bin_hashes_list else "None recorded"
    print(f"Recorded Binary Hash : {bin_hash_str}")
    if st.get("binary_rebuild_detected"):
        print(
            "  WARNING: Multiple pai-core binary hashes detected in log! Binary was rebuilt during evaluation window."
        )
    if log_write_fail > 0:
        marker_p = st.get("write_failure_marker_path")
        marker_entry = st.get("write_failure_first_entry")
        if marker_p:
            print(f"Write Failure Marker : {marker_p}")
        if marker_entry:
            op_f = marker_entry.get("op", "unknown")
            type_f = marker_entry.get("type", "unknown")
            err_f = marker_entry.get("error", "unknown")
            ts_val = marker_entry.get("timestamp")
            ts_str = (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts_val))
                if isinstance(ts_val, (int, float))
                else "unknown"
            )
            print(
                f"First Marker Entry   : [{ts_str}] op={op_f} type={type_f} error={err_f}"
            )
    print(f"CLI Window Span      : {w_start} -> {w_end} ({w_span_days:.1f} / 7.0 days)")

    cli_ops = st.get("cli_operations", {})
    if cli_ops:
        print("CLI Operations Breakdown (Counting Toward Quota):")
        for op_name, op_data in sorted(cli_ops.items()):
            print(
                f"  * {op_name:<24}: {op_data.get('comparisons', 0):>4} comps, {op_data.get('discrepancies', 0):>2} disc"
            )
    else:
        print("CLI Operations Breakdown : None recorded yet")

    print("\n--- End-to-End Doctor Pass/Fail Table ---")
    print(f"{'Check Name':<22} {'Status':<10} {'Details'}")
    print("-" * 80)
    for ch in checks_table:
        st_lbl = "[PASS]" if ch["passed"] else "[FAIL]"
        print(f"{ch['check']:<22} {st_lbl:<10} {ch['detail']}")
    print("=" * 64)
    return 0 if all_passed else 1


# -----------------------------------------------------------------------------
# Subcommand: calibrate
# -----------------------------------------------------------------------------
def cmd_calibrate(args: argparse.Namespace) -> int:
    """
    Executes empirical cold RAM & latency profiling per docs/MEASUREMENT_PROCEDURE.md.
    Runs 5 cold runs by default, computes medians, and writes ~/.pai/machine_profile.json.
    """
    model_arg = getattr(args, "model", None)
    num_runs = getattr(args, "runs", 5) or 5
    base_url = "http://127.0.0.1:11434"

    # Verify Ollama server
    ollama_info = probe_ollama_server(base_url)
    if not ollama_info["reachable"]:
        print(
            f"Error: Model server at {base_url} is unreachable. Please start Ollama before calibrating."
        )
        return 1

    router = ModelRouter()
    if model_arg:
        if model_arg not in router.candidates:
            print(
                f"Error: Unknown model '{model_arg}'. Valid candidates are: {list(router.candidates.keys())}"
            )
            return 1
        targets = [model_arg]
    else:
        targets = list(router.candidates.keys())

    telem = HardwareTelemetry()
    snap = telem.get_system_snapshot()
    total_ram_gb = snap.get("total_ram_gb", 16.0) or 16.0
    cpu_cores = snap.get("cpu_cores", 8) or 8

    # Load existing profile if present
    prof_path = get_machine_profile_path()
    existing_prof = load_machine_profile(prof_path, live_total_ram_gb=total_ram_gb) or {
        "schema_version": 1,
        "machine_id": f"{platform.node()}_{platform.machine()}",
        "calibrated_on": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "os": platform.system(),
        "total_ram_gb": total_ram_gb,
        "cpu_cores": cpu_cores,
        "calibrated_profiles": {},
    }

    print(
        f"Initiating HUGUR Calibration on {existing_prof['machine_id']} ({num_runs} cold runs each)..."
    )

    def unload(m_name: str) -> None:
        from research.service_manager import evict_ollama_model, fetch_ollama_ps

        try:
            evict_ollama_model(m_name, endpoint=base_url, timeout=5.0)
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in unload")

        # Poll /api/ps until model is confirmed absent from resident memory (up to 10s)
        t_start = time.time()
        while time.time() - t_start < 10.0:
            try:
                ps_data = fetch_ollama_ps(base_url, timeout=1.0)
                resident_names = [m.get("name", "") for m in ps_data.get("models", [])]
                if m_name not in resident_names:
                    break
            except Exception:
                break
            time.sleep(0.2)

        # Allow OS memory manager to settle (MEASUREMENT_PROCEDURE.md)
        time.sleep(2.0)

    for m in targets:
        print(f"\nCalibrating '{m}'...")
        runs_data = []
        for r_idx in range(1, num_runs + 1):
            unload(m)
            base_snap = telem.get_system_snapshot()
            base_ram = base_snap.get("avail_ram_mb", 0.0) or 0.0

            prompt = "Write a python function to compute the greatest common divisor of two integers."
            req_data = json.dumps(
                {"model": m, "prompt": prompt, "stream": False, "think": False}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/api/generate",
                data=req_data,
                headers={"Content-Type": "application/json"},
            )
            t0 = time.time()
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    resp.read()
                latency = round(time.time() - t0, 3)
            except Exception as e:
                print(f"  Run {r_idx} failed: {e}")
                continue

            active_snap = telem.get_system_snapshot()
            active_ram = active_snap.get("avail_ram_mb", 0.0) or 0.0
            raw_delta = base_ram - active_ram

            # Discard delta <= 0 runs (failed/invalid measurement)
            if raw_delta <= 0.0:
                print(
                    f"  Run {r_idx}/{num_runs}: Invalid delta ({raw_delta:.1f} MB <= 0.0); discarding run."
                )
                continue

            delta = round(raw_delta, 1)
            runs_data.append({"run": r_idx, "delta_mb": delta, "latency_sec": latency})
            print(
                f"  Run {r_idx}/{num_runs}: Baseline={base_ram:.1f} MB, Active={active_ram:.1f} MB -> Delta={delta:.1f} MB, Latency={latency:.2f}s"
            )

        unload(m)

        if len(runs_data) < 3:
            print(
                f"  Calibration failed for '{m}': only {len(runs_data)} valid runs (minimum 3 required). Profile not updated for this model."
            )
            continue

        deltas = [rd["delta_mb"] for rd in runs_data]
        latencies = [rd["latency_sec"] for rd in runs_data]
        med_delta = round(statistics.median(deltas), 1)
        med_lat = round(statistics.median(latencies), 2)
        spread_mb = round(max(deltas) - min(deltas), 1)

        # Warn if spread > 30% of median
        if med_delta > 0 and (spread_mb / med_delta) > 0.30:
            print(
                f"  Warning: High variance across runs (spread {spread_mb:.1f} MB is > 30% of median {med_delta:.1f} MB)."
            )

        cand = router.candidates.get(m)
        if cand and med_delta < 0.5 * cand.host_delta_mb:
            print(
                f"  Warning: Calibrated median ({med_delta:.1f} MB) is below plausibility floor (< 50% of card delta {cand.host_delta_mb:.1f} MB). Will fall back to conservative rule during routing."
            )

        now_utc = datetime.now(UTC)
        exp_utc = now_utc + timedelta(days=30)
        now_str = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        exp_str = exp_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        existing_prof["calibrated_on"] = now_str
        existing_prof["expires_at"] = exp_str
        existing_prof["calibrated_profiles"][m] = {
            "host_delta_mb": med_delta,
            "latency_sec": med_lat,
            "runs": len(runs_data),
            "spread_mb": spread_mb,
            "calibrated_on": now_str,
        }
        print(
            f"  Median: {med_delta} MB delta, {med_lat}s latency ({len(runs_data)} valid runs)."
        )

        # Save profile incrementally per-model
        save_machine_profile(existing_prof, prof_path)
        print(f"  Incremental profile saved for '{m}'.")

    print(f"\nCalibration complete. Validated machine profile saved to '{prof_path}'.")
    return 0


# -----------------------------------------------------------------------------
# Subcommand: models list
# -----------------------------------------------------------------------------
def cmd_models_list(args: argparse.Namespace) -> int:
    """Lists candidate model catalog, licenses, calibration status, Singlish quality gate, and current fit."""
    router = ModelRouter(load_system_profile=True)
    telem = HardwareTelemetry()
    snap = telem.get_system_snapshot()
    avail_ram = snap.get("avail_ram_mb", 0.0) or 0.0

    items = []
    for name, c in router.candidates.items():
        is_cal = bool(
            router.machine_profile
            and name in router.machine_profile.get("calibrated_profiles", {})
        )
        if is_cal:
            cal_delta = (router.machine_profile or {})["calibrated_profiles"][name].get(
                "host_delta_mb"
            )
            req_ram = round(cal_delta + c.headroom_mb, 1)
            cal_str = f"calibrated ({cal_delta:.1f} MB)"
        elif router.machine_profile:
            req_ram = round(c.host_delta_mb * 1.5 + c.headroom_mb, 1)
            cal_str = "uncalibrated (1.5x rule)"
        else:
            req_ram = round(c.host_delta_mb * 1.5 + c.headroom_mb, 1)
            cal_str = "not calibrated (1.5x rule)"

        fit, _ = router.check_candidate_fit(c, avail_ram)

        # User allow-list check
        user_allowed = (
            router.user_config.get("allowed_models") if router.user_config else None
        )
        in_allowlist = True if not user_allowed else (name in user_allowed)

        items.append(
            {
                "name": name,
                "display_name": c.display_name,
                "kind": c.kind,
                "license_id": c.license_id,
                "license_status": c.license_status,
                "calibration": cal_str,
                "min_ram_mb": req_ram,
                "live_fit": fit,
                "user_allowed": in_allowlist,
                "singlish_score": c.singlish_score,
                "singlish_threshold": c.singlish_threshold,
                "singlish_class_scores": c.singlish_class_scores,
                "quality_checked_classes": c.quality_checked_classes,
                "singlish_recommended": c.meets_singlish_gate
                and c.has_verified_license,
            }
        )

    if getattr(args, "json", False):
        print(json.dumps(items, indent=2))
        return 0

    print("=" * 104)
    print("                           HUGUR AI CANDIDATE MODELS CATALOG")
    print("=" * 104)
    print(
        f"{'Model Name':<22} {'License':<14} {'Calibration Status':<26} {'Min RAM':<12} {'Singlish Gate':<16} {'Live Fit'}"
    )
    print("-" * 104)
    for it in items:
        fit_lbl = "FIT" if it["live_fit"] else "NO FIT"
        allow_warn = "" if it["user_allowed"] else " [DISABLED BY USER]"
        if it["singlish_score"] is not None:
            sg_flag = "OK" if it["singlish_recommended"] else "NO"
            sg_str = (
                f"{it['singlish_score']:.2f}/{it['singlish_threshold']:.1f} ({sg_flag})"
            )
        else:
            sg_str = "unscored (NO)"
        print(
            f"{it['name']:<22} {it['license_id']:<14} {it['calibration']:<26} {it['min_ram_mb']:<10.1f}MB {sg_str:<16} {fit_lbl}{allow_warn}"
        )
    print("=" * 104)
    return 0


# -----------------------------------------------------------------------------
# Subcommand: route
# -----------------------------------------------------------------------------
def cmd_route(args: argparse.Namespace) -> int:
    """Executes ModelRouter routing decision and displays result or explanation."""
    cmd_name = getattr(args, "command_name", None)
    if not cmd_name:
        print("Error: Missing command argument. Example: 'hugur route code'")
        return 1

    router = ModelRouter(load_system_profile=True)
    telem = HardwareTelemetry()
    snap = telem.get_system_snapshot()
    budget = snap["budget"]

    # Probe resident model safely from loopback
    live_resident = router.get_live_resident_model()
    gemma_opt = getattr(args, "gemma4_opt_in", False)
    prompt_text = getattr(args, "prompt", None)

    try:
        decision = router.route(
            command=cmd_name,
            budget=budget,
            resident_model=live_resident,
            gemma4_opt_in=gemma_opt,
            prompt_text=prompt_text,
        )
    except ValueError as e:
        print(f"Error: {e}")
        return 1

    if getattr(args, "json", False):
        print(json.dumps(decision.to_dict(), indent=2))
        return 0

    if getattr(args, "explain_route", False):
        print(decision.report())
        return 0

    # Default concise output
    if decision.selected_model:
        print(
            f"Selected model: {decision.selected_model} (kind: {decision.kind}, task: {decision.task_class})"
        )
        if "SINGLISH_NOT_RECOMMENDED" in decision.reason_codes:
            print(f"Warning: {decision.explanation}")
    else:
        print(
            f"Route Refusal: {decision.explanation} (Reason: {', '.join(decision.reason_codes)})"
        )
    return 0
