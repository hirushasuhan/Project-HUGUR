"""Bridge-backed lifecycle CLI client and subcommands for `hugur`.

Connects strictly over loopback (`127.0.0.1`) to the HUGUR Desktop Bridge using
`X-PAI-Token` authentication, discovered via `~/.pai/bridge_runtime.json` or
explicit `HUGUR_BRIDGE_PORT` / `HUGUR_BRIDGE_TOKEN` environment overrides.

Security invariants:
- Strict loopback-only communication (`127.0.0.1`, Threat T21).
- Never prints `PAI_BRIDGE_TOKEN`, `HUGUR_BRIDGE_TOKEN`, or raw Bearer API keys
  to stdout, stderr, or process argument lists.
- All HTTP requests use bounded timeouts so lifecycle commands never hang.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if __package__:
    from .net_guard import NoRedirect
    from .subprocess_win32 import no_window_kwargs
else:
    from net_guard import NoRedirect  # type: ignore[no-redef]
    from subprocess_win32 import no_window_kwargs  # type: ignore[no-redef]


def _open_loopback(req: urllib.request.Request, *, timeout: float) -> Any:
    """Open a loopback-only HTTP request with system proxies and redirects disabled."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    return opener.open(req, timeout=timeout)


_log = logging.getLogger(__name__)

BRIDGE_HOST = "127.0.0.1"
DEFAULT_BRIDGE_PORT = 8765
DEFAULT_HTTP_TIMEOUT = 10.0
DEFAULT_PULL_TIMEOUT = 300.0
DEFAULT_LOG_POLL_INTERVAL = 0.5

LIFECYCLE_SUBCOMMANDS = frozenset(
    {"server", "load", "unload", "ps", "ls", "get", "log"}
)


class BridgeConfigError(ValueError):
    """Raised when bridge port or discovery configuration is invalid."""


class BridgeUnreachableError(RuntimeError):
    """Raised when the Desktop Bridge cannot be reached on loopback."""

    def __init__(self, message: str, *, port: int | None = None) -> None:
        super().__init__(message)
        self.port = port


class BridgeAPIError(RuntimeError):
    """Raised when the Desktop Bridge returns a non-2xx or unsuccessful response."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.payload = payload or {}


@dataclass(frozen=True)
class BridgeConfig:
    """Resolved loopback connection target for HUGUR Desktop Bridge."""

    port: int
    token: str
    source: str
    pid: int | None = None
    host: str = BRIDGE_HOST

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"


def get_bridge_runtime_path() -> Path:
    """Return the owner-only bridge runtime discovery file path."""
    return Path.home() / ".pai" / "bridge_runtime.json"


def _read_runtime_discovery(runtime_path: Path | None = None) -> dict[str, Any] | None:
    target = runtime_path or get_bridge_runtime_path()
    try:
        if not target.is_file():
            return None
        raw = json.loads(target.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def _parse_valid_port(raw_port: Any, *, label: str) -> int:
    try:
        port = int(str(raw_port).strip())
    except (TypeError, ValueError):
        raise BridgeConfigError(
            f"Invalid {label}: expected integer port 1-65535."
        ) from None
    if not (1 <= port <= 65535):
        raise BridgeConfigError(f"Invalid {label}: port {port} out of range 1-65535.")
    return port


def discover_bridge_config(
    *,
    env: dict[str, str] | None = None,
    runtime_path: Path | None = None,
) -> BridgeConfig:
    """Resolve bridge loopback port and auth token from env overrides or ~/.pai/bridge_runtime.json."""
    environ = env if env is not None else os.environ
    runtime_data = _read_runtime_discovery(runtime_path)

    env_port = (
        environ.get("HUGUR_BRIDGE_PORT") or environ.get("PAI_BRIDGE_PORT") or ""
    ).strip()
    env_token = (
        environ.get("HUGUR_BRIDGE_TOKEN") or environ.get("PAI_BRIDGE_TOKEN") or ""
    ).strip()

    pid: int | None = None
    if runtime_data is not None and runtime_data.get("pid") is not None:
        try:
            pid = int(runtime_data["pid"])
        except (TypeError, ValueError):
            pid = None

    if env_port:
        port = _parse_valid_port(env_port, label="HUGUR_BRIDGE_PORT")
        source = "env"
    elif runtime_data is not None and runtime_data.get("port") is not None:
        port = _parse_valid_port(runtime_data["port"], label="bridge_runtime.json port")
        source = "runtime_file"
    else:
        port = DEFAULT_BRIDGE_PORT
        source = "default"

    if env_token:
        token = env_token
    elif runtime_data is not None and isinstance(runtime_data.get("token"), str):
        token = runtime_data["token"].strip()
    else:
        token = ""

    return BridgeConfig(
        port=port,
        token=token,
        source=source,
        pid=pid,
        host=BRIDGE_HOST,
    )


def redact_secrets(text: str, *, extra_tokens: tuple[str, ...] = ()) -> str:
    """Scrub bridge tokens from diagnostic strings before printing."""
    out = str(text or "")
    candidates = {
        os.environ.get("HUGUR_BRIDGE_TOKEN", "").strip(),
        os.environ.get("PAI_BRIDGE_TOKEN", "").strip(),
        *[t.strip() for t in extra_tokens if t and t.strip()],
    }
    for tok in candidates:
        if len(tok) >= 6 and tok in out:
            out = out.replace(tok, "[REDACTED_TOKEN]")
    return out


def sanitize_server_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Remove raw Bearer API keys from local-server responses while keeping masked display keys."""
    sanitized = dict(payload)
    sanitized.pop("api_key", None)
    return sanitized


def _is_loopback_port_open(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((BRIDGE_HOST, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def start_local_bridge_headless(
    *,
    timeout_sec: float = 10.0,
    runtime_path: Path | None = None,
) -> BridgeConfig:
    """Launch the local HUGUR Desktop Bridge headlessly on loopback and wait for readiness."""
    target_runtime = runtime_path or get_bridge_runtime_path()
    child_env = dict(os.environ)
    child_env["PAI_WATCH_PARENT"] = "0"

    repo_root = Path(__file__).resolve().parent.parent
    existing_pp = child_env.get("PYTHONPATH", "")
    if str(repo_root) not in existing_pp.split(os.pathsep):
        child_env["PYTHONPATH"] = (
            f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else str(repo_root)
        )

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": child_env,
        "start_new_session": os.name != "nt",
    }
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "desktop.bridge_server", "--port", "0"],
            **no_window_kwargs(popen_kwargs),
        )
    except OSError as exc:
        raise BridgeUnreachableError(
            f"Failed to launch headless Desktop Bridge: {exc}"
        ) from exc

    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise BridgeUnreachableError(
                f"Headless Desktop Bridge exited early with code {proc.returncode}."
            )
        runtime_data = _read_runtime_discovery(target_runtime)
        if (
            runtime_data is not None
            and runtime_data.get("pid") == proc.pid
            and runtime_data.get("port") is not None
        ):
            try:
                port = _parse_valid_port(
                    runtime_data["port"], label="bridge_runtime.json port"
                )
            except BridgeConfigError:
                time.sleep(0.1)
                continue
            if _is_loopback_port_open(port, timeout=0.25):
                token = str(runtime_data.get("token") or "").strip()
                return BridgeConfig(
                    port=port,
                    token=token,
                    source="runtime_file",
                    pid=proc.pid,
                    host=BRIDGE_HOST,
                )
        time.sleep(0.1)

    try:
        proc.terminate()
    except OSError:
        pass
    raise BridgeUnreachableError(
        f"Timed out after {timeout_sec:.1f}s waiting for headless Desktop Bridge to become ready."
    )


def format_unreachable_message(port: int | None, prog: str = "hugur") -> str:
    """Return an actionable recovery message when the Desktop Bridge is not running."""
    target = f"http://{BRIDGE_HOST}:{port}" if port else f"http://{BRIDGE_HOST}"
    return (
        f"Error: HUGUR Desktop Bridge is unreachable at {target}.\n"
        f"Start HUGUR Studio, run 'python -m desktop.bridge_server', "
        f"or re-run with '--start-bridge' (e.g. '{prog} server status --start-bridge') "
        f"to launch the local bridge headlessly on loopback."
    )


class BridgeClient:
    """Stdlib-only loopback HTTP client for HUGUR Desktop Bridge."""

    def __init__(
        self,
        config: BridgeConfig,
        *,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        if config.host != BRIDGE_HOST:
            raise BridgeConfigError(
                f"Bridge host must strictly be loopback ({BRIDGE_HOST}), got {config.host!r}."
            )
        self.config = config
        self.timeout = float(timeout)

    def _build_url(self, path: str, query: dict[str, Any] | None = None) -> str:
        clean_path = path if path.startswith("/") else f"/{path}"
        url = f"http://{BRIDGE_HOST}:{self.config.port}{clean_path}"
        if query:
            filtered = {k: str(v) for k, v in query.items() if v is not None}
            if filtered:
                url = f"{url}?{urllib.parse.urlencode(filtered)}"
        return url

    def _headers(self, *, json_body: bool = False) -> dict[str, str]:
        hdrs = {
            "Accept": "application/json",
            "Host": f"{BRIDGE_HOST}:{self.config.port}",
        }
        if self.config.token:
            hdrs["X-PAI-Token"] = self.config.token
        if json_body:
            hdrs["Content-Type"] = "application/json"
        return hdrs

    def request_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Perform a loopback JSON HTTP request and return (status_code, payload_dict)."""
        url = self._build_url(path, query=query)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers=self._headers(json_body=body is not None),
            method=method.upper(),
        )
        req_timeout = self.timeout if timeout is None else float(timeout)
        try:
            with _open_loopback(req, timeout=req_timeout) as resp:
                status_code = int(getattr(resp, "status", 200))
                raw_bytes = resp.read()
                if not raw_bytes:
                    return status_code, {"success": True}
                parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    return status_code, parsed
                return status_code, {"success": True, "data": parsed}
        except urllib.error.HTTPError as exc:
            raw_err = b""
            try:
                raw_err = exc.read()
            except (OSError, ValueError) as read_exc:
                _log.debug("Failed reading bridge HTTP error body: %s", read_exc)
            parsed_err: dict[str, Any] = {}
            if raw_err:
                try:
                    decoded = json.loads(raw_err.decode("utf-8", errors="replace"))
                    if isinstance(decoded, dict):
                        parsed_err = decoded
                except ValueError:
                    parsed_err = {
                        "success": False,
                        "error": raw_err.decode("utf-8", errors="replace").strip(),
                    }
            if not parsed_err:
                parsed_err = {
                    "success": False,
                    "error": f"HTTP {exc.code}: {exc.reason}",
                }
            return int(exc.code), parsed_err
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BridgeUnreachableError(
                redact_secrets(
                    f"Could not connect to Desktop Bridge at {self.config.base_url}: {exc}",
                    extra_tokens=(self.config.token,),
                ),
                port=self.config.port,
            ) from exc

    def stream_sse_post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        timeout: float = DEFAULT_PULL_TIMEOUT,
    ) -> Iterator[dict[str, Any]]:
        """POST JSON to an SSE endpoint (e.g. /api/models/pull) and yield parsed event dicts."""
        url = self._build_url(path)
        data = json.dumps(body).encode("utf-8")
        hdrs = self._headers(json_body=True)
        hdrs["Accept"] = "text/event-stream, application/json"
        req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
        try:
            with _open_loopback(req, timeout=float(timeout)) as resp:
                content_type = (resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" not in content_type:
                    raw = resp.read().decode("utf-8", errors="replace").strip()
                    if raw:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            yield parsed
                    return
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if not data_str:
                        continue
                    try:
                        event = json.loads(data_str)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        yield event
        except urllib.error.HTTPError as exc:
            raw_err = b""
            try:
                raw_err = exc.read()
            except (OSError, ValueError) as read_exc:
                _log.debug("Failed reading bridge HTTP error body: %s", read_exc)
            err_msg = f"HTTP {exc.code}: {exc.reason}"
            payload: dict[str, Any] = {}
            if raw_err:
                try:
                    decoded = json.loads(raw_err.decode("utf-8", errors="replace"))
                    if isinstance(decoded, dict):
                        payload = decoded
                        err_msg = str(decoded.get("error") or err_msg)
                except ValueError:
                    err_msg = (
                        raw_err.decode("utf-8", errors="replace").strip() or err_msg
                    )
            raise BridgeAPIError(
                redact_secrets(err_msg, extra_tokens=(self.config.token,)),
                status_code=int(exc.code),
                payload=payload,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BridgeUnreachableError(
                redact_secrets(
                    f"Could not connect to Desktop Bridge at {self.config.base_url}: {exc}",
                    extra_tokens=(self.config.token,),
                ),
                port=self.config.port,
            ) from exc


def _resolve_client(args: argparse.Namespace) -> BridgeClient:
    """Resolve a BridgeClient, optionally launching the bridge headlessly if --start-bridge is set."""
    cfg = discover_bridge_config()
    if getattr(args, "start_bridge", False) and not _is_loopback_port_open(
        cfg.port, timeout=0.25
    ):
        cfg = start_local_bridge_headless()
    return BridgeClient(cfg)


def _print_api_error(
    payload: dict[str, Any],
    *,
    status_code: int,
    as_json: bool,
    token: str = "",
) -> int:
    sanitized = sanitize_server_payload(payload)
    if as_json:
        print(json.dumps(sanitized, indent=2))
    else:
        err = redact_secrets(
            str(
                sanitized.get("error") or f"Bridge request failed (HTTP {status_code})."
            ),
            extra_tokens=(token,),
        )
        print(f"Error: {err}", file=sys.stderr)
        suggested = sanitized.get("suggested_port")
        if sanitized.get("port_conflict") and suggested:
            print(
                f"Hint: Port is in use. Retry with '--port {suggested}'.",
                file=sys.stderr,
            )
    return 1


def _parse_gpu_option(raw_gpu: str, total_layers: int) -> int:
    """Parse --gpu VALUE (off | max | float 0..1 | int layer count) into n_gpu_layers."""
    val = str(raw_gpu).strip().lower()
    if not val:
        raise ValueError("--gpu value cannot be empty.")
    if val == "off":
        return 0
    if val == "max":
        return max(0, int(total_layers))
    try:
        if "." in val:
            frac = float(val)
            if not (0.0 <= frac <= 1.0):
                raise ValueError("--gpu fraction must be between 0.0 and 1.0.")
            return max(0, min(int(total_layers), round(frac * int(total_layers))))
        num = int(val)
        if num < 0:
            raise ValueError("--gpu layer count must be >= 0.")
        if num == 1:
            return max(0, int(total_layers))
        return num
    except ValueError as exc:
        raise ValueError(
            f"Invalid --gpu value '{raw_gpu}'. Use 'off', 'max', a fraction in [0.0, 1.0], or a non-negative layer count."
        ) from exc


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def cmd_server(args: argparse.Namespace) -> int:
    action = getattr(args, "server_action", None)
    as_json = bool(getattr(args, "json", False))
    client = _resolve_client(args)

    if action == "status":
        status_code, payload = client.request_json("GET", "/api/local-server/status")
        if status_code >= 400 or not payload.get("success", True):
            return _print_api_error(
                payload,
                status_code=status_code,
                as_json=as_json,
                token=client.config.token,
            )
        safe = sanitize_server_payload(payload)
        if as_json:
            print(json.dumps(safe, indent=2))
        else:
            state = "RUNNING" if safe.get("running") else "STOPPED"
            print(f"Local Server: {state}")
            print(f"  Base URL : {safe.get('base_url', '')}")
            print(f"  Port     : {safe.get('port', '')}")
            print(
                f"  CORS     : {'enabled' if safe.get('cors_enabled') else 'disabled'}"
            )
            print(
                f"  Auth     : {'required' if safe.get('require_auth') else 'disabled'}"
            )
            if safe.get("api_key_masked"):
                print(f"  API Key  : {safe.get('api_key_masked')}")
            print(f"  Logs     : {safe.get('log_count', 0)}")
        return 0

    if action == "start":
        config_updates: dict[str, Any] = {}
        if getattr(args, "port", None) is not None:
            config_updates["port"] = int(args.port)
        if getattr(args, "cors", False):
            config_updates["cors_enabled"] = True
        if getattr(args, "no_auth", False):
            config_updates["require_auth"] = False

        if config_updates:
            cfg_code, cfg_payload = client.request_json(
                "POST", "/api/local-server/config", body=config_updates
            )
            if cfg_code >= 400 or not cfg_payload.get("success", True):
                return _print_api_error(
                    cfg_payload,
                    status_code=cfg_code,
                    as_json=as_json,
                    token=client.config.token,
                )

        start_body: dict[str, Any] = {}
        if getattr(args, "port", None) is not None:
            start_body["port"] = int(args.port)
        start_code, start_payload = client.request_json(
            "POST", "/api/local-server/start", body=start_body
        )
        if start_code >= 400 or not start_payload.get("success", True):
            return _print_api_error(
                start_payload,
                status_code=start_code,
                as_json=as_json,
                token=client.config.token,
            )
        safe = sanitize_server_payload(start_payload)
        if as_json:
            print(json.dumps(safe, indent=2))
        else:
            print(f"Local server started at {safe.get('base_url', '')}")
            print(
                f"  CORS: {'enabled' if safe.get('cors_enabled') else 'disabled'} | "
                f"Auth: {'required' if safe.get('require_auth') else 'disabled'}"
            )
        return 0

    if action == "stop":
        stop_code, stop_payload = client.request_json(
            "POST", "/api/local-server/stop", body={}
        )
        if stop_code >= 400 or not stop_payload.get("success", True):
            return _print_api_error(
                stop_payload,
                status_code=stop_code,
                as_json=as_json,
                token=client.config.token,
            )
        safe = sanitize_server_payload(stop_payload)
        if as_json:
            print(json.dumps(safe, indent=2))
        else:
            print("Local server stopped.")
        return 0

    print("Error: Specify a server action: start, stop, or status.", file=sys.stderr)
    return 1


def cmd_load(args: argparse.Namespace) -> int:
    model_name = str(getattr(args, "model", "") or "").strip()
    if not model_name:
        print("Error: Model name is required.", file=sys.stderr)
        return 1
    as_json = bool(getattr(args, "json", False))
    estimate_only = bool(getattr(args, "estimate_only", False))
    ctx_len = getattr(args, "context_length", None)
    raw_gpu = getattr(args, "gpu", None)

    if ctx_len is not None and int(ctx_len) <= 0:
        print("Error: --context-length must be a positive integer.", file=sys.stderr)
        return 1

    client = _resolve_client(args)

    # Resolve model architecture/total_layers when --gpu or --estimate-only is requested
    total_layers = 32
    base_cfg_payload: dict[str, Any] = {}
    if raw_gpu is not None or estimate_only:
        lc_code, lc_payload = client.request_json(
            "GET", "/api/models/load_config", query={"model": model_name}
        )
        if lc_code < 400 and lc_payload.get("success", True):
            base_cfg_payload = lc_payload
            eff = lc_payload.get("effective")
            if isinstance(eff, dict) and eff.get("total_layers"):
                try:
                    total_layers = int(eff["total_layers"])
                except (TypeError, ValueError):
                    total_layers = 32
        elif estimate_only and lc_code >= 400:
            return _print_api_error(
                lc_payload,
                status_code=lc_code,
                as_json=as_json,
                token=client.config.token,
            )

    n_gpu_layers: int | None = None
    if raw_gpu is not None:
        try:
            n_gpu_layers = _parse_gpu_option(raw_gpu, total_layers)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if estimate_only:
        pf_code, pf_payload = client.request_json(
            "GET", "/api/models/preflight_fit", query={"model": model_name}
        )
        if pf_code >= 400 or not pf_payload.get("success", True):
            return _print_api_error(
                pf_payload,
                status_code=pf_code,
                as_json=as_json,
                token=client.config.token,
            )

        preview_query: dict[str, Any] = {"model": model_name}
        if ctx_len is not None:
            preview_query["ctx_size"] = int(ctx_len)
        if n_gpu_layers is not None:
            preview_query["n_gpu_layers"] = int(n_gpu_layers)

        if ctx_len is not None or n_gpu_layers is not None or not base_cfg_payload:
            prev_code, prev_payload = client.request_json(
                "GET", "/api/models/load_config", query=preview_query
            )
            if prev_code < 400 and prev_payload.get("success", True):
                base_cfg_payload = prev_payload

        combined = {
            "success": True,
            "model": model_name,
            "estimate_only": True,
            "preflight_fit": pf_payload,
            "load_config": base_cfg_payload,
        }
        if as_json:
            print(json.dumps(combined, indent=2))
        else:
            eff_raw = base_cfg_payload.get("effective")
            eff_cfg: dict[str, Any] = eff_raw if isinstance(eff_raw, dict) else {}
            fit_raw = base_cfg_payload.get("fit")
            fit_cfg: dict[str, Any] = fit_raw if isinstance(fit_raw, dict) else {}
            print(f"Fit estimate for '{model_name}' (not loaded):")
            if "can_run" in pf_payload:
                print(f"  Can Run        : {pf_payload.get('can_run')}")
            if "disk_ok" in pf_payload:
                print(f"  Disk Ready     : {pf_payload.get('disk_ok')}")
            if eff_cfg:
                print(f"  Context Length : {eff_cfg.get('ctx_size', 'n/a')}")
                print(
                    f"  GPU Layers     : {eff_cfg.get('n_gpu_layers', 'n/a')}/{eff_cfg.get('total_layers', total_layers)}"
                )
            if fit_cfg.get("estimated_vram_gb") is not None:
                print(f"  Est. VRAM      : {fit_cfg.get('estimated_vram_gb')} GB")
            if fit_cfg.get("estimated_ram_gb") is not None:
                print(f"  Est. RAM       : {fit_cfg.get('estimated_ram_gb')} GB")
            advisory = pf_payload.get("advisory") or fit_cfg.get("advisory")
            if advisory:
                print(f"  Advisory       : {advisory}")
        return 0

    # Apply per-model load config overrides if requested
    load_cfg_result: dict[str, Any] | None = None
    if ctx_len is not None or n_gpu_layers is not None:
        cfg_overrides: dict[str, Any] = {}
        if ctx_len is not None:
            cfg_overrides["ctx_size"] = int(ctx_len)
        if n_gpu_layers is not None:
            cfg_overrides["n_gpu_layers"] = int(n_gpu_layers)
        post_code, post_payload = client.request_json(
            "POST",
            "/api/models/load_config",
            body={"model": model_name, "config": cfg_overrides},
        )
        if post_code >= 400 or not post_payload.get("success", True):
            return _print_api_error(
                post_payload,
                status_code=post_code,
                as_json=as_json,
                token=client.config.token,
            )
        load_cfg_result = post_payload

    sw_code, sw_payload = client.request_json(
        "POST",
        "/api/models/switch",
        body={"model": model_name, "preload": True},
    )
    if sw_code >= 400 or not sw_payload.get("success", True):
        return _print_api_error(
            sw_payload,
            status_code=sw_code,
            as_json=as_json,
            token=client.config.token,
        )

    if as_json:
        out = dict(sw_payload)
        if load_cfg_result is not None:
            out["load_config"] = load_cfg_result
        print(json.dumps(out, indent=2))
    else:
        status_note = "preloading" if sw_payload.get("preloading") else "active"
        print(f"Model '{sw_payload.get('active_model', model_name)}' ({status_note}).")
    return 0


def cmd_unload(args: argparse.Namespace) -> int:
    eject_all = bool(getattr(args, "all", False))
    model_name = str(getattr(args, "model", "") or "").strip()
    as_json = bool(getattr(args, "json", False))

    if not eject_all and not model_name:
        print(
            "Error: Specify a model name or pass '--all' to unload all resident models.",
            file=sys.stderr,
        )
        return 1
    if eject_all and model_name:
        print(
            "Error: Specify either a model name or '--all', not both.",
            file=sys.stderr,
        )
        return 1

    client = _resolve_client(args)
    if eject_all:
        body: dict[str, Any] = {"eject_all": True, "engine": "all"}
    else:
        low = model_name.lower()
        target_engine = (
            "llama.cpp"
            if ("gguf" in low or low.startswith("ternary-bonsai") or low == "llama.cpp")
            else "ollama"
        )
        body = {"eject_all": False, "engine": target_engine, "model": model_name}

    code, payload = client.request_json("POST", "/api/models/eject", body=body)
    if code >= 400 or not payload.get("success", True):
        return _print_api_error(
            payload, status_code=code, as_json=as_json, token=client.config.token
        )

    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        evicted = payload.get("evicted") or payload.get("evicted_models") or []
        if evicted:
            print(f"Unloaded: {', '.join(str(x) for x in evicted)}")
        else:
            print("No resident models were loaded.")
    return 0


def cmd_ps(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    client = _resolve_client(args)

    m_code, m_payload = client.request_json("GET", "/api/models")
    if m_code >= 400 or not m_payload.get("success", True):
        return _print_api_error(
            m_payload, status_code=m_code, as_json=as_json, token=client.config.token
        )

    # Best-effort memory telemetry from bridge
    mem_payload: dict[str, Any] = {}
    try:
        mem_code, mem_res = client.request_json("GET", "/api/system/memory_status")
        if mem_code < 400 and isinstance(mem_res, dict):
            mem_payload = mem_res
    except BridgeUnreachableError:
        raise
    except Exception:
        mem_payload = {}

    loaded_models: list[dict[str, Any]] = []
    for name in mem_payload.get("ollama_loaded_models") or []:
        loaded_models.append(
            {"name": str(name), "engine": "ollama", "status": "loaded"}
        )
    if mem_payload.get("llama_running"):
        loaded_models.append(
            {
                "name": str(m_payload.get("active_model") or "llama.cpp"),
                "engine": "llama.cpp",
                "status": "loaded",
            }
        )
    if mem_payload.get("sd_running"):
        loaded_models.append({"name": "sd.cpp", "engine": "sd.cpp", "status": "loaded"})
    loading_model = mem_payload.get("loading_model")
    if loading_model and not any(
        item["name"] == str(loading_model) for item in loaded_models
    ):
        loaded_models.append(
            {"name": str(loading_model), "engine": "loading", "status": "loading"}
        )

    # Fallback when bridge reports loaded flag on local_models without memory_status
    if not loaded_models and not mem_payload:
        for item in m_payload.get("local_models") or []:
            if isinstance(item, dict) and item.get("loaded"):
                loaded_models.append(
                    {
                        "name": str(item.get("name", "")),
                        "engine": str(item.get("runtime", "local")),
                        "status": "loaded",
                    }
                )

    result = {
        "success": True,
        "active_model": m_payload.get("active_model"),
        "loaded_models": loaded_models,
        "loading_model": loading_model,
        "memory": {
            "avail_ram_mb": mem_payload.get("avail_ram_mb"),
            "vram_used_mb": mem_payload.get("vram_used_mb"),
            "vram_total_mb": mem_payload.get("vram_total_mb"),
            "active_engines": mem_payload.get("active_engines", []),
        },
    }

    if as_json:
        print(json.dumps(result, indent=2))
    else:
        if not loaded_models:
            print("No models currently loaded in memory.")
        else:
            print(f"{'MODEL':<36} {'ENGINE':<14} {'STATUS':<10}")
            print("-" * 62)
            for item in loaded_models:
                print(f"{item['name']:<36} {item['engine']:<14} {item['status']:<10}")
        vram_used = mem_payload.get("vram_used_mb")
        vram_total = mem_payload.get("vram_total_mb")
        avail_ram = mem_payload.get("avail_ram_mb")
        metrics: list[str] = []
        if vram_used is not None and vram_total is not None:
            metrics.append(f"VRAM: {vram_used:.0f}/{vram_total:.0f} MB")
        if avail_ram is not None:
            metrics.append(f"Avail RAM: {avail_ram:.0f} MB")
        if metrics:
            print(" | ".join(metrics))
    return 0


def cmd_ls(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "json", False))
    client = _resolve_client(args)

    code, payload = client.request_json("GET", "/api/models")
    if code >= 400 or not payload.get("success", True):
        return _print_api_error(
            payload, status_code=code, as_json=as_json, token=client.config.token
        )

    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        active = str(payload.get("active_model") or "")
        local_models = payload.get("local_models") or []
        if not local_models:
            print("No local models installed.")
        else:
            print(f"{'MODEL':<36} {'RUNTIME':<12} {'SIZE':<12} {'VISION':<8}")
            print("-" * 72)
            for item in local_models:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                marker = " *" if active and name == active else ""
                rt = str(item.get("runtime") or "ollama")
                size_str = str(item.get("size_human") or item.get("size") or "-")
                vision = "yes" if item.get("supports_vision") else "no"
                print(f"{(name + marker):<36} {rt:<12} {size_str:<12} {vision:<8}")
    return 0


def cmd_get(args: argparse.Namespace) -> int:
    model_name = str(getattr(args, "model", "") or "").strip()
    if not model_name:
        print("Error: Model name is required.", file=sys.stderr)
        return 1
    as_json = bool(getattr(args, "json", False))
    client = _resolve_client(args)

    had_error = False
    try:
        for event in client.stream_sse_post("/api/models/pull", {"model": model_name}):
            if as_json:
                print(json.dumps(event), flush=True)
            else:
                status = str(event.get("status") or "")
                msg = str(event.get("message") or "")
                pct = event.get("percent")
                if pct is None and event.get("completed") and event.get("total"):
                    try:
                        pct = round(
                            (float(event["completed"]) / float(event["total"])) * 100.0,
                            1,
                        )
                    except (TypeError, ValueError, ZeroDivisionError):
                        pct = None
                err = event.get("error")
                if status == "error" or err:
                    print(
                        f"Error: {redact_secrets(str(err or msg or 'Pull failed'), extra_tokens=(client.config.token,))}",
                        file=sys.stderr,
                        flush=True,
                    )
                elif pct is not None:
                    print(f"[{pct:>5.1f}%] {status or msg}".strip(), flush=True)
                elif msg:
                    print(msg, flush=True)
                elif status:
                    print(status, flush=True)

            if event.get("status") == "error" or bool(event.get("error")):
                had_error = True
    except BridgeAPIError as exc:
        if as_json:
            print(json.dumps(exc.payload or {"success": False, "error": str(exc)}))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 1 if had_error else 0


def cmd_log(args: argparse.Namespace) -> int:
    action = getattr(args, "log_action", None)
    if action != "stream":
        print("Error: Specify a log action: stream.", file=sys.stderr)
        return 1

    status_filter = str(getattr(args, "filter", "all") or "all").strip().lower()
    as_json = bool(getattr(args, "json", False))
    interval = max(
        0.05,
        float(
            getattr(args, "interval", DEFAULT_LOG_POLL_INTERVAL)
            or DEFAULT_LOG_POLL_INTERVAL
        ),
    )
    max_polls_raw = getattr(args, "max_polls", None)
    max_polls = int(max_polls_raw) if max_polls_raw is not None else None

    client = _resolve_client(args)
    cursor: int | None = None
    polls = 0

    try:
        while True:
            query: dict[str, Any] = {
                "status": status_filter,
                "include_headers": "false",
            }
            if cursor is not None:
                query["after_id"] = cursor

            code, payload = client.request_json(
                "GET", "/api/local-server/logs", query=query
            )
            if code >= 400 or not payload.get("success", True):
                return _print_api_error(
                    payload,
                    status_code=code,
                    as_json=as_json,
                    token=client.config.token,
                )

            logs = payload.get("logs") or []
            if isinstance(logs, list) and logs:
                # Bridge returns newest-first; emit chronologically
                for entry in reversed(logs):
                    if not isinstance(entry, dict):
                        continue
                    if as_json:
                        print(json.dumps(entry), flush=True)
                    else:
                        eid = entry.get("id", "-")
                        ts = entry.get("timestamp") or entry.get("time") or ""
                        st = entry.get("status", "")
                        method = entry.get("method", "")
                        path = entry.get("path", "")
                        lat = entry.get("latency_ms")
                        lat_str = f" {lat}ms" if lat is not None else ""
                        model = entry.get("model") or ""
                        model_str = f" model={model}" if model else ""
                        print(
                            f"[{eid}] {ts} {st} {method} {path}{lat_str}{model_str}".strip(),
                            flush=True,
                        )

            latest_id = payload.get("latest_id")
            if latest_id is not None:
                try:
                    parsed_latest = int(latest_id)
                    if payload.get("reset") or cursor is None or parsed_latest > cursor:
                        cursor = parsed_latest
                except (TypeError, ValueError):
                    pass

            polls += 1
            if max_polls is not None and polls >= max_polls:
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


# ---------------------------------------------------------------------------
# Parser registration & dispatch
# ---------------------------------------------------------------------------


def _add_bridge_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--start-bridge",
        action="store_true",
        help="Launch the local Desktop Bridge headlessly on loopback if not running",
    )


def register_lifecycle_subparsers(subparsers: Any) -> None:
    """Register bridge-backed lifecycle subcommands onto the root hugur/pai parser."""
    # server start|stop|status
    p_server = subparsers.add_parser(
        "server", help="Manage the local OpenAI-compatible server via Desktop Bridge"
    )
    p_server_sub = p_server.add_subparsers(dest="server_action", help="Server action")

    p_srv_start = p_server_sub.add_parser(
        "start", help="Start the local OpenAI-compatible server"
    )
    p_srv_start.add_argument(
        "--port", type=int, default=None, help="Loopback port to bind (1024-65535)"
    )
    p_srv_start.add_argument(
        "--cors", action="store_true", help="Enable CORS headers on the local server"
    )
    p_srv_start.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable Bearer API key authentication on the local server",
    )
    p_srv_start.add_argument(
        "--json", action="store_true", help="Output result in JSON format"
    )
    _add_bridge_flags(p_srv_start)

    p_srv_stop = p_server_sub.add_parser(
        "stop", help="Stop the local OpenAI-compatible server"
    )
    p_srv_stop.add_argument(
        "--json", action="store_true", help="Output result in JSON format"
    )
    _add_bridge_flags(p_srv_stop)

    p_srv_status = p_server_sub.add_parser(
        "status", help="Show local OpenAI-compatible server status"
    )
    p_srv_status.add_argument(
        "--json", action="store_true", help="Output status in JSON format"
    )
    _add_bridge_flags(p_srv_status)

    # load
    p_load = subparsers.add_parser(
        "load", help="Load a model into memory or estimate hardware fit"
    )
    p_load.add_argument("model", type=str, help="Model name/tag to load")
    p_load.add_argument(
        "--context-length",
        type=int,
        default=None,
        help="Override context window length (ctx_size)",
    )
    p_load.add_argument(
        "--gpu",
        type=str,
        default=None,
        help="GPU offload setting: 'off', 'max', fraction 0.0-1.0, or layer count",
    )
    p_load.add_argument(
        "--estimate-only",
        action="store_true",
        help="Estimate RAM/VRAM fit without loading the model",
    )
    p_load.add_argument(
        "--json", action="store_true", help="Output result in JSON format"
    )
    _add_bridge_flags(p_load)

    # unload
    p_unload = subparsers.add_parser(
        "unload", help="Unload a resident model or evict all loaded models"
    )
    p_unload.add_argument(
        "model", nargs="?", default="", help="Model name/tag to unload"
    )
    p_unload.add_argument(
        "--all", action="store_true", help="Unload all resident models"
    )
    p_unload.add_argument(
        "--json", action="store_true", help="Output result in JSON format"
    )
    _add_bridge_flags(p_unload)

    # ps
    p_ps = subparsers.add_parser("ps", help="List models currently loaded in memory")
    p_ps.add_argument("--json", action="store_true", help="Output in JSON format")
    _add_bridge_flags(p_ps)

    # ls
    p_ls = subparsers.add_parser(
        "ls", help="List installed models reported by Desktop Bridge"
    )
    p_ls.add_argument("--json", action="store_true", help="Output in JSON format")
    _add_bridge_flags(p_ls)

    # get
    p_get = subparsers.add_parser(
        "get", help="Pull/download a model via Desktop Bridge"
    )
    p_get.add_argument("model", type=str, help="Model name/tag to pull")
    p_get.add_argument(
        "--json", action="store_true", help="Emit NDJSON progress events"
    )
    _add_bridge_flags(p_get)

    # log stream
    p_log = subparsers.add_parser(
        "log", help="Inspect or stream local server request logs"
    )
    p_log_sub = p_log.add_subparsers(dest="log_action", help="Log action")
    p_log_stream = p_log_sub.add_parser(
        "stream", help="Stream live local server request logs"
    )
    p_log_stream.add_argument(
        "--filter",
        choices=["all", "2xx", "err"],
        default="all",
        help="Filter logs by HTTP status class (default: all)",
    )
    p_log_stream.add_argument(
        "--json",
        action="store_true",
        help="Emit newline-delimited JSON (NDJSON) log events",
    )
    p_log_stream.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_LOG_POLL_INTERVAL,
        help="Polling interval in seconds (default: 0.5)",
    )
    _add_bridge_flags(p_log_stream)


def dispatch_lifecycle_command(args: argparse.Namespace, *, prog: str = "hugur") -> int:
    """Dispatch a lifecycle subcommand with uniform bridge error handling."""
    sub = getattr(args, "subcommand", None)
    try:
        if sub == "server":
            return cmd_server(args)
        if sub == "load":
            return cmd_load(args)
        if sub == "unload":
            return cmd_unload(args)
        if sub == "ps":
            return cmd_ps(args)
        if sub == "ls":
            return cmd_ls(args)
        if sub == "get":
            return cmd_get(args)
        if sub == "log":
            return cmd_log(args)
        print(f"Error: Unknown lifecycle command '{sub}'.", file=sys.stderr)
        return 1
    except BridgeConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except BridgeUnreachableError as exc:
        print(format_unreachable_message(exc.port, prog=prog), file=sys.stderr)
        return 1
