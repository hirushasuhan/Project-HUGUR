"""Model runtime probing, generation, routing helpers, and sandbox boundary enforcement."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from research.hardware_telemetry import HardwareTelemetry
from research.router import ModelRouter
from research.subprocess_win32 import no_window_kwargs

_diagnostic_log = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# Cross-Platform Hardware Diagnostics
# -----------------------------------------------------------------------------
def probe_gpu() -> str:
    """Probes host GPU / iGPU across Windows, Linux, and macOS without blocking."""
    # 1. Check nvidia-smi if installed
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            **no_window_kwargs(
                {
                    "capture_output": True,
                    "text": True,
                    "timeout": 1.5,
                }
            ),
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return "; ".join(
                [line.strip() for line in res.stdout.splitlines() if line.strip()]
            )
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in probe_gpu")

    # 2. Windows: query CIM / WMI
    if sys.platform == "win32":
        try:
            cmd = [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name",
            ]
            res = subprocess.run(
                cmd,
                **no_window_kwargs(
                    {
                        "stdin": subprocess.DEVNULL,
                        "capture_output": True,
                        "text": True,
                        "timeout": 2.5,
                    }
                ),
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                gpus = [
                    line.strip() for line in res.stdout.splitlines() if line.strip()
                ]
                if gpus:
                    return ", ".join(gpus)
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in probe_gpu")

    # 3. Linux: lspci or DRM
    elif sys.platform.startswith("linux"):
        try:
            res = subprocess.run(
                ["lspci"], capture_output=True, text=True, timeout=1.5, check=False
            )
            if res.returncode == 0 and res.stdout.strip():
                gpus = [
                    line.split(":")[-1].strip()
                    for line in res.stdout.splitlines()
                    if any(k in line for k in ("VGA", "3D", "Display"))
                ]
                if gpus:
                    return "; ".join(gpus)
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in probe_gpu")

    # 4. macOS: system_profiler
    elif sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["system_profiler", "SPDisplaysDataType"],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                models = [
                    line.split(":", 1)[1].strip()
                    for line in res.stdout.splitlines()
                    if "Chipset Model:" in line
                ]
                if models:
                    return ", ".join(models)
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in probe_gpu")

    return "Integrated / Standard Display (No discrete GPU probed)"


def probe_ollama_server(base_url: str = "http://127.0.0.1:11434") -> dict[str, Any]:
    """Probes local Ollama model server on loopback."""
    from research.service_manager import (
        fetch_ollama_ps,
        fetch_ollama_tags,
        fetch_ollama_version,
        validate_ollama_loopback_endpoint,
    )

    validate_ollama_loopback_endpoint(base_url)

    out: dict[str, Any] = {
        "reachable": False,
        "endpoint": base_url,
        "version": None,
        "models": [],
        "resident_models": [],
    }

    try:
        # Check version
        data = fetch_ollama_version(base_url, timeout=1.0)
        out["version"] = data.get("version")
        out["reachable"] = True
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in probe_ollama_server")

    try:
        # Check installed models (/api/tags)
        data = fetch_ollama_tags(base_url, timeout=1.0)
        out["reachable"] = True
        for m in data.get("models", []):
            if isinstance(m, dict) and m.get("name"):
                out["models"].append(m["name"])
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in probe_ollama_server")

    if not out["reachable"]:
        return out

    try:
        # Check resident models (/api/ps)
        data = fetch_ollama_ps(base_url, timeout=1.0)
        for m in data.get("models", []):
            size_mb = round(m.get("size", 0) / (1024 * 1024), 1)
            vram_mb = round(m.get("size_vram", 0) / (1024 * 1024), 1)
            out["resident_models"].append(
                {
                    "name": m.get("name"),
                    "size_mb": size_mb,
                    "vram_mb": vram_mb,
                }
            )
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in probe_ollama_server")

    return out


def _truncate_repetitive_loops(text: str) -> str:
    """Defensively truncate degenerate repetition loops from local LLMs.

    Detects repeating sentences or phrases (e.g. 'Mata ada wether eka hoyala denna. '
    repeated 10+ times) and collapses them to 2 repetitions followed by a warning.
    """
    if not text or len(text) < 150:
        return text

    # Pattern 1: identical phrase/sentence of 10-300 chars repeating 3+ times consecutively
    pattern = re.compile(r"((?:[^\n.!?]{10,300}[.!?]?\s*))\1{3,}", re.IGNORECASE)

    def _repl(match: re.Match) -> str:
        unit = match.group(1).strip()
        return (
            f"{unit} {unit}\n\n[HUGUR: repetitive output loop detected and truncated]"
        )

    collapsed = pattern.sub(_repl, text)
    if len(collapsed) < len(text) * 0.7:
        return collapsed

    # Pattern 2: line-level repetition (identical line repeating 3+ times)
    line_pattern = re.compile(r"(([^\n]{8,}\n))\1{3,}", re.IGNORECASE)

    def _line_repl(match: re.Match) -> str:
        line = match.group(1).strip()
        return f"{line}\n{line}\n\n[HUGUR: repetitive output loop detected and truncated]\n"

    collapsed = line_pattern.sub(_line_repl, collapsed)
    return collapsed


def call_model_generate(
    model_name: str,
    prompt: str,
    base_url: str | None = None,
    timeout: float | None = None,
    temperature: float | None = None,
    seed: int | None = None,
) -> str:
    """
    Invokes model generation via local Ollama or 3rd-party Cloud AI (Gemini, OpenAI, Groq, DeepSeek).
    Enforces Threat T21 / loopback binding invariants for local server.
    """
    if timeout is None:
        try:
            timeout = float(os.environ.get("PAI_MODEL_TIMEOUT", "300.0"))
        except Exception:
            timeout = 300.0

    # 1. Check for 3rd-Party Cloud AI model selection
    try:
        from research.cloud_ai import (
            get_active_cloud_provider,
            is_cloud_model,
            query_cloud_ai,
        )

        if is_cloud_model(model_name):
            ok_cloud, reply_cloud = query_cloud_ai(
                prompt, model=model_name, timeout=timeout
            )
            if ok_cloud:
                return _truncate_repetitive_loops(reply_cloud)
            raise RuntimeError(f"Cloud AI generation failed: {reply_cloud}")
    except Exception:
        if "is_cloud_model" in locals() and is_cloud_model(model_name):
            raise

    url = base_url or os.environ.get("PAI_MODEL_URL", "http://127.0.0.1:11434")
    parts = urllib.parse.urlsplit(url)
    hostname = (parts.hostname or "").lower()
    if hostname not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        raise ValueError(f"Model server endpoint must be local loopback, got '{url}'")

    req_payload: dict[str, Any] = {
        "model": model_name,
        "prompt": prompt,
        "stream": False,
        "think": False,
    }
    options: dict[str, Any] = {
        "num_predict": int(os.environ.get("PAI_NUM_PREDICT", "4096")),
        "repeat_penalty": float(os.environ.get("PAI_REPEAT_PENALTY", "1.18")),
        "repeat_last_n": int(os.environ.get("PAI_REPEAT_LAST_N", "64")),
    }
    if temperature is not None:
        options["temperature"] = float(temperature)
    if seed is not None:
        options["seed"] = int(seed)
    if len(prompt) > 6000:
        options["num_ctx"] = int(os.environ.get("PAI_NUM_CTX", "16384"))
    elif len(prompt) > 2000 or "code" in prompt.lower() or "file" in prompt.lower():
        options["num_ctx"] = int(os.environ.get("PAI_NUM_CTX", "8192"))
    if options:
        req_payload["options"] = options

    req_data = json.dumps(req_payload).encode("utf-8")

    req = urllib.request.Request(
        f"{url}/api/generate",
        data=req_data,
        headers={"Content-Type": "application/json"},
    )

    def _execute_req() -> str:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_json = json.loads(resp.read().decode("utf-8"))
            raw = str(resp_json.get("response", ""))
            return _truncate_repetitive_loops(raw)

    try:
        return _execute_req()
    except Exception as e:
        is_http_err = isinstance(e, urllib.error.HTTPError)
        err_str = str(e).lower()
        is_conn_refused = not is_http_err and (
            isinstance(e, ConnectionRefusedError)
            or (
                isinstance(e, urllib.error.URLError)
                and (
                    "refused" in err_str
                    or "10061" in err_str
                    or isinstance(getattr(e, "reason", None), ConnectionRefusedError)
                )
            )
        )
        if is_conn_refused and hostname in ("127.0.0.1", "localhost", "::1", "[::1]"):
            try:
                from research.service_manager import OllamaServiceManager

                sm = OllamaServiceManager.get_instance()
                ok, msg = sm.ensure_service_running()
                if ok:
                    return _execute_req()
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in call_model_generate"
                )

            # Failover to 3rd-Party Cloud AI if configured
            try:
                from research.cloud_ai import (
                    get_active_cloud_provider,
                    query_cloud_ai,
                )

                cloud_prov = get_active_cloud_provider()
                if cloud_prov:
                    ok_c, res_c = query_cloud_ai(prompt, timeout=timeout)
                    if ok_c:
                        return _truncate_repetitive_loops(res_c)
            except Exception:
                _diagnostic_log.debug(
                    "Optional operation unavailable in call_model_generate"
                )

            from research.service_manager import SERVICE_OFFLINE_GUIDANCE

            raise RuntimeError(SERVICE_OFFLINE_GUIDANCE) from e

        raise RuntimeError(
            f"Failed to generate from model '{model_name}' at {url}: {e}"
        ) from e


def _resolve_route_or_exit(
    args: argparse.Namespace,
    task_class: str,
    *,
    prompt_text: str | None = None,
    gemma4_opt_in: bool | None = None,
    warn_singlish: bool = True,
    extra_refusal_fields: dict[str, Any] | None = None,
) -> tuple[str | None, list[str], str, int | None]:
    """
    Resolves a model via explicit --model override or ModelRouter.
    Returns (model_name, route_reason_codes, route_explanation, exit_code).
    On routing refusal, emits ROUTE_REFUSAL JSON/stderr output and returns exit code 5.
    """
    model_name = getattr(args, "model", None)
    if model_name:
        return (
            model_name,
            ["USER_MODEL_OVERRIDE"],
            "Explicit user --model override.",
            None,
        )

    router = ModelRouter(load_system_profile=True)
    snap = HardwareTelemetry().get_system_snapshot()
    route_kwargs: dict[str, Any] = {
        "budget": snap.get("budget"),
        "resident_model": router.get_live_resident_model(),
        "prompt_text": prompt_text,
    }
    if gemma4_opt_in is not None:
        route_kwargs["gemma4_opt_in"] = gemma4_opt_in
    decision = router.route(task_class, **route_kwargs)

    if not decision.selected_model:
        if getattr(args, "json", False):
            payload: dict[str, Any] = {"success": False}
            if extra_refusal_fields:
                payload.update(extra_refusal_fields)
            payload.update(
                {
                    "error": "ROUTE_REFUSAL",
                    "explanation": decision.explanation,
                    "reason_codes": decision.reason_codes,
                }
            )
            print(json.dumps(payload, indent=2))
        else:
            print(
                f"Error: Model route refused: {decision.explanation}", file=sys.stderr
            )
        return None, decision.reason_codes, decision.explanation, 5

    if (
        warn_singlish
        and "SINGLISH_NOT_RECOMMENDED" in decision.reason_codes
        and not getattr(args, "json", False)
    ):
        print(f"Warning: {decision.explanation}", file=sys.stderr)

    return decision.selected_model, decision.reason_codes, decision.explanation, None


def _emit_generator_error(
    args: argparse.Namespace,
    error: Exception,
    *,
    stderr_prefix: str = "Error: Model generation failed",
    extra_json_fields: dict[str, Any] | None = None,
    is_timeout: bool | None = None,
) -> int:
    """
    Emits standardized GENERATOR_ERROR JSON or stderr output and returns exit code 2.
    """
    err_str = str(error)
    if is_timeout is None:
        err_lower = err_str.lower()
        is_timeout = "timeout" in err_lower or "timed out" in err_lower
    if getattr(args, "json", False):
        payload: dict[str, Any] = {"success": False}
        if extra_json_fields and "gate" in extra_json_fields:
            payload["gate"] = extra_json_fields["gate"]
        payload.update(
            {
                "error": "GENERATOR_ERROR",
                "detail": err_str,
                "is_timeout": is_timeout,
            }
        )
        if extra_json_fields:
            for k, v in extra_json_fields.items():
                if k != "gate":
                    payload[k] = v
        print(json.dumps(payload, indent=2))
    else:
        print(f"{stderr_prefix}: {error}", file=sys.stderr)
    return 2


def _generate_or_exit(
    args: argparse.Namespace,
    model_name: str,
    prompt: str,
    *,
    default_temperature: float | None = 0.0,
    default_seed: int | None = 42,
    stderr_prefix: str = "Error: Model generation failed",
    extra_json_fields: dict[str, Any] | None = None,
) -> tuple[str | None, int | None]:
    """
    Invokes call_model_generate and delegates exceptions to _emit_generator_error.
    Returns (response_text, None) on success or (None, 2) on failure.
    """
    temperature = getattr(args, "temperature", default_temperature)
    seed = getattr(args, "seed", default_seed)
    model_timeout = getattr(args, "model_timeout", None)
    try:
        output = call_model_generate(
            model_name=model_name,
            prompt=prompt,
            timeout=model_timeout,
            temperature=temperature,
            seed=seed,
        )
    except Exception as e:
        return None, _emit_generator_error(
            args,
            e,
            stderr_prefix=stderr_prefix,
            extra_json_fields=extra_json_fields,
        )
    return output, None


def enforce_sandbox_boundary(json_mode: bool = False) -> None:
    """
    Enforces that the host sandbox boundary passes the behavioural capability probe.
    If the boundary is compromised or unavailable, fails closed and exits immediately with code 5 (ADR-011 v2.1).
    In text mode, writes the FATAL message to sys.stderr.
    In JSON mode, writes a single structured error object to sys.stdout.
    """
    from research.sandbox import is_sandbox_supported, probe_system_boundary

    if not is_sandbox_supported():
        detail = f"Sandbox boundary is not supported on {sys.platform}."
        if json_mode:
            print(
                json.dumps(
                    {
                        "success": False,
                        "error": "SANDBOX_BOUNDARY_FAILED",
                        "detail": detail,
                        "exit_code": 5,
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"FATAL: Sandbox boundary is not supported on {sys.platform} (Exit 5).",
                file=sys.stderr,
            )
        sys.exit(5)
    ok, msg = probe_system_boundary()
    if not ok:
        detail = f"Sandbox behavioural capability probe failed closed: {msg}"
        if json_mode:
            print(
                json.dumps(
                    {
                        "success": False,
                        "error": "SANDBOX_BOUNDARY_FAILED",
                        "detail": detail,
                        "exit_code": 5,
                    },
                    indent=2,
                )
            )
        else:
            print(
                f"FATAL: Sandbox behavioural capability probe failed closed: {msg} (Exit 5).",
                file=sys.stderr,
            )
        sys.exit(5)


def get_cli_version(version_path: Path | None = None) -> str:
    """Return line 1 of the repository root VERSION file, or 'unknown' if unavailable."""
    target = (
        version_path
        if version_path is not None
        else Path(__file__).resolve().parent.parent.parent / "VERSION"
    )
    try:
        with target.open("r", encoding="utf-8") as fh:
            first_line = fh.readline().lstrip("\ufeff").strip()
    except (OSError, UnicodeDecodeError):
        return "unknown"
    return first_line or "unknown"
