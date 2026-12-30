"""
Personal Agentic AI (PAI) - Managed Local Ollama Service Lifecycle.
Part of ADR-014 (Commit 1: Managed Ollama Start).

Invariants Enforced:
1. Pinned executable location: Only %LOCALAPPDATA%\\Programs\\Ollama\\ollama.exe is checked.
   PATH lookup is strictly prohibited (test_hostile_path_hijack_rejected).
2. Authenticode verification: Exact target binary is verified via WinVerifyTrust before execution.
3. Loopback-only binding: Only 127.0.0.1:11434 is contacted; external hosts rejected.
4. User consent & persistence: Mode in ~/.pai/config.json with values ("ask", "always", "never").
   Default is "ask" (D17 provisional default). When "ask" is set in non-interactive environment,
   refuses to start fail-closed.
5. Process lifecycle management: Spawns 'ollama.exe serve' with CREATE_NO_WINDOW; tracks child PID.
   Terminates ONLY the specific child PID started by PAI; pre-existing external servers are never touched.
6. Plain language errors: Low-level socket errors ([WinError 10061]) are replaced with informative guidance.
"""

from __future__ import annotations

import atexit
import concurrent.futures
import ipaddress
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from research.subprocess_win32 import no_window_kwargs as _no_window_kwargs
except ImportError:
    from subprocess_win32 import no_window_kwargs as _no_window_kwargs

logger = logging.getLogger("pai.service_manager")

OLLAMA_LOOPBACK_ENDPOINT = "http://127.0.0.1:11434"
OLLAMA_MAX_RESPONSE_BYTES = 1024 * 1024  # 1 MiB response read cap
_OWNERSHIP_CACHE_TTL_SEC = 15.0
DEFAULT_CONSENT_MODE = "ask"
ALLOWED_CONSENT_MODES = ("ask", "always", "never")

SERVICE_OFFLINE_GUIDANCE = (
    "Local AI service (Ollama) is not running on 127.0.0.1:11434. "
    "Run 'hugur setup' or start Ollama from the Start Menu."
)


OLLAMA_NETWORK_VARS = {
    "OLLAMA_HOST",
    "OLLAMA_ORIGINS",
}


def get_service_environment() -> dict[str, str]:
    """
    Constructs a sanitized environment for the child Ollama daemon (Findings DS & EB).
    Forces OLLAMA_HOST to 127.0.0.1:11434 (loopback-only).
    Strips network/exposure variables (OLLAMA_HOST, OLLAMA_ORIGINS) to prevent public server exposure.
    CRITICALLY: Preserves operational and performance configuration variables such as
    OLLAMA_MODELS, OLLAMA_KEEP_ALIVE, OLLAMA_MAX_LOADED_MODELS, OLLAMA_FLASH_ATTENTION,
    and OLLAMA_NUM_PARALLEL (Finding EB).
    """
    clean_env = os.environ.copy()
    for var in OLLAMA_NETWORK_VARS:
        clean_env.pop(var, None)
    clean_env["OLLAMA_HOST"] = "127.0.0.1:11434"
    # Enable near-lossless q8_0 KV cache quantization & flash attention when unset (Plan 03)
    clean_env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
    clean_env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
    return clean_env


_LINUX_OLLAMA_CANDIDATES: tuple[str, ...] = (
    "/usr/local/bin/ollama",
    "/usr/bin/ollama",
    "/opt/ollama/bin/ollama",
)

_LINUX_TRUSTED_BIN_ROOTS: tuple[str, ...] = (
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/opt/ollama",
    "/usr/lib",
    "/usr/libexec",
)


if __package__:
    from . import linux_binary_resolver
else:
    import linux_binary_resolver  # type: ignore[no-redef]


def _get_linux_systemctl_path() -> Path | None:
    return linux_binary_resolver.resolve_trusted_linux_binary_candidates(
        ("/usr/bin/systemctl", "/bin/systemctl"),
        allowed_roots=_LINUX_TRUSTED_BIN_ROOTS,
    )


def is_systemd_available() -> bool:
    """Returns True on Linux hosts booted with systemd (degrades cleanly on Alpine/Void/containers/WSL)."""
    if not sys.platform.startswith("linux"):
        return False
    return (
        Path("/run/systemd/system").is_dir() and _get_linux_systemctl_path() is not None
    )


def _query_systemd_unit_props(
    unit_name: str, user_scope: bool = False, timeout: float = 2.0
) -> dict[str, str] | None:
    """Queries org.freedesktop.systemd1 unit properties via trusted systemctl."""
    systemctl = _get_linux_systemctl_path()
    if systemctl is None:
        return None
    cmd = [str(systemctl)]
    if user_scope:
        cmd.append("--user")
    cmd.extend(
        [
            "show",
            unit_name,
            "--property=LoadState,ActiveState,SubState,MainPID,FragmentPath",
            "--no-pager",
        ]
    )
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0 and not proc.stdout.strip():
            return None
        props: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            k, sep, v = line.partition("=")
            if sep:
                props[k.strip()] = v.strip()
        return props if props else None
    except Exception:
        return None


def build_systemd_dropin_remediation(models_path: str) -> dict[str, Any]:
    """Builds a structured, copyable systemd drop-in snippet for root-owned ollama.service."""
    clean_path = str(Path(models_path).resolve())
    if any(ord(c) < 32 for c in clean_path) or "\n" in clean_path or "\r" in clean_path:
        raise ValueError("Invalid control character in models_path")
    escaped_path = clean_path.replace("\\", "\\\\").replace('"', '\\"')
    dropin_dir = "/etc/systemd/system/ollama.service.d"
    dropin_path = f"{dropin_dir}/override.conf"
    snippet = (
        "[Service]\n"
        f'Environment="OLLAMA_MODELS={escaped_path}"\n'
        'Environment="OLLAMA_HOST=127.0.0.1:11434"\n'
    )
    commands = [
        f"sudo mkdir -p {dropin_dir}",
        f"sudo tee {dropin_path} <<'EOF'\n{snippet}EOF",
        "sudo systemctl daemon-reload",
        "sudo systemctl restart ollama.service",
    ]
    return {
        "requires_manual_remediation": True,
        "ownership_mode": "systemd-system",
        "unit_name": "ollama.service",
        "dropin_path": dropin_path,
        "dropin_snippet": snippet,
        "commands": commands,
        "summary": (
            "Ollama is managed by a root-owned systemd system unit (ollama.service). "
            "Apply the drop-in override below to update OLLAMA_MODELS without port 11434 conflicts."
        ),
    }


def get_official_ollama_path() -> Path:
    """
    Returns the official Ollama server executable path without consulting PATH (ADR-014).
    - Windows: %LOCALAPPDATA%\\Programs\\Ollama\\ollama.exe
    - Linux: T53-validated pinned paths (/usr/local/bin/ollama, /usr/bin/ollama, /opt/ollama/bin/ollama, ~/.local/bin/ollama)
    """
    if sys.platform.startswith("linux"):
        sys_bin = linux_binary_resolver.resolve_trusted_linux_binary_candidates(
            _LINUX_OLLAMA_CANDIDATES,
            allowed_roots=_LINUX_TRUSTED_BIN_ROOTS,
        )
        if sys_bin is not None:
            return sys_bin
        # Allow user-installed ~/.local/bin/ollama if owned by current user and not world-writable
        user_bin = Path.home() / ".local" / "bin" / "ollama"
        try:
            local_root = str((Path.home() / ".local").resolve())
            expected_uid = os.getuid() if hasattr(os, "getuid") else None
            user_resolved = (
                linux_binary_resolver.resolve_trusted_linux_binary_candidates(
                    (str(user_bin),),
                    allowed_roots=(local_root,),
                    require_root_owner=False,
                    allowed_uid=expected_uid,
                )
            )
            if user_resolved is not None:
                return user_resolved
        except OSError:
            pass
        return Path("/usr/local/bin/ollama")

    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe"


def get_ollama_consent_mode(config_dir: str | Path | None = None) -> str:
    """
    Returns user consent mode from ~/.pai/config.json.
    Allowed values: 'ask', 'always', 'never'. Default: 'ask' (D17 provisional default).
    """
    if __package__:
        from .config import (
            get_user_config_path as _get_user_config_path,
        )
        from .config import (
            load_user_config as _load_user_config,
        )
    else:
        from config import (
            get_user_config_path as _get_user_config_path,
        )
        from config import (
            load_user_config as _load_user_config,
        )

    try:
        cfg_path = _get_user_config_path(str(config_dir) if config_dir else None)
        cfg = _load_user_config(cfg_path)
        mode = cfg.get("ollama_start_consent", DEFAULT_CONSENT_MODE)
        if mode in ALLOWED_CONSENT_MODES:
            return mode
    except Exception:
        pass
    return DEFAULT_CONSENT_MODE


def set_ollama_consent_mode(mode: str, config_dir: str | Path | None = None) -> None:
    """
    Persists user consent mode to ~/.pai/config.json.
    """
    if mode not in ALLOWED_CONSENT_MODES:
        raise ValueError(
            f"Invalid consent mode: {mode!r}; must be one of {ALLOWED_CONSENT_MODES}"
        )
    if __package__:
        from .config import (
            get_user_config_path as _get_user_config_path,
        )
        from .config import (
            load_user_config as _load_user_config,
        )
        from .config import (
            save_user_config as _save_user_config,
        )
    else:
        from config import (
            get_user_config_path as _get_user_config_path,
        )
        from config import (
            load_user_config as _load_user_config,
        )
        from config import (
            save_user_config as _save_user_config,
        )

    cfg_path = _get_user_config_path(str(config_dir) if config_dir else None)
    cfg = _load_user_config(cfg_path)
    cfg["ollama_start_consent"] = mode
    _save_user_config(cfg, cfg_path)


def validate_ollama_loopback_endpoint(endpoint: str) -> str:
    """Enforces that an Ollama endpoint strictly targets local loopback over HTTP(S)."""
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            f"Ollama service endpoint must use http or https, got {endpoint!r}"
        )
    host = (parsed.hostname or "").lower()
    is_loopback = host in ("127.0.0.1", "localhost", "::1", "[::1]")
    if not is_loopback and host:
        try:
            is_loopback = ipaddress.ip_address(host.strip("[]")).is_loopback
        except ValueError:
            is_loopback = False
    if not is_loopback:
        raise ValueError(
            f"Ollama service endpoint must be local loopback, got {endpoint!r}"
        )
    return endpoint.rstrip("/")


def _read_bounded_response(
    resp: Any, max_bytes: int = OLLAMA_MAX_RESPONSE_BYTES
) -> bytes:
    """Reads at most max_bytes from an HTTP response, raising ValueError if exceeded."""
    try:
        raw = resp.read(max_bytes + 1)
    except TypeError:
        raw = resp.read()
    if len(raw) > max_bytes:
        raise ValueError(f"Ollama response exceeded {max_bytes} byte limit")
    return raw


def ollama_loopback_request(
    endpoint: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 1.5,
    headers: dict[str, str] | None = None,
    max_bytes: int = OLLAMA_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """
    Sends a loopback-only JSON HTTP request to Ollama, bypassing system proxies
    via ProxyHandler({}) (Finding CH) and capping response reads at max_bytes (1 MiB default).
    """
    base = validate_ollama_loopback_endpoint(endpoint)
    url = f"{base}/{path.lstrip('/')}"
    req_headers: dict[str, str] = {"User-Agent": "PAI-ServiceManager/1.0"}
    if headers:
        req_headers.update(headers)

    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        status = getattr(resp, "status", None)
        if isinstance(status, int) and status != 200:
            raise urllib.error.HTTPError(
                url, status, f"Unexpected HTTP status {status}", None, None
            )
        raw = _read_bounded_response(resp, max_bytes=max_bytes)

    if not raw:
        return {}
    parsed = json.loads(raw.decode("utf-8", errors="replace"))
    return parsed if isinstance(parsed, dict) else {}


def probe_ollama_endpoint(
    endpoint: str = OLLAMA_LOOPBACK_ENDPOINT,
    *,
    path: str = "/api/tags",
    timeout: float = 1.0,
    headers: dict[str, str] | None = None,
    max_bytes: int = OLLAMA_MAX_RESPONSE_BYTES,
) -> bool:
    """
    Probes a loopback Ollama endpoint directly (bypassing system proxies).
    Returns True if reachable and HTTP 200, False otherwise.
    """
    base = validate_ollama_loopback_endpoint(endpoint)
    url = f"{base}/{path.lstrip('/')}"
    req_headers: dict[str, str] = {"User-Agent": "PAI-ServiceManager/1.0"}
    if headers:
        req_headers.update(headers)
    try:
        req = urllib.request.Request(url, headers=req_headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return getattr(resp, "status", None) == 200
    except Exception:
        return False


def fetch_ollama_version(
    endpoint: str = OLLAMA_LOOPBACK_ENDPOINT,
    *,
    timeout: float = 1.0,
    headers: dict[str, str] | None = None,
    max_bytes: int = OLLAMA_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """Queries loopback Ollama GET /api/version with proxy bypass and bounded read."""
    return ollama_loopback_request(
        endpoint,
        "/api/version",
        method="GET",
        timeout=timeout,
        headers=headers,
        max_bytes=max_bytes,
    )


def fetch_ollama_tags(
    endpoint: str = OLLAMA_LOOPBACK_ENDPOINT,
    *,
    timeout: float = 1.5,
    headers: dict[str, str] | None = None,
    max_bytes: int = OLLAMA_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """Queries loopback Ollama GET /api/tags with proxy bypass and bounded read."""
    return ollama_loopback_request(
        endpoint,
        "/api/tags",
        method="GET",
        timeout=timeout,
        headers=headers,
        max_bytes=max_bytes,
    )


def fetch_ollama_ps(
    endpoint: str = OLLAMA_LOOPBACK_ENDPOINT,
    *,
    timeout: float = 1.0,
    headers: dict[str, str] | None = None,
    max_bytes: int = OLLAMA_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """Queries loopback Ollama GET /api/ps with proxy bypass and bounded read."""
    return ollama_loopback_request(
        endpoint,
        "/api/ps",
        method="GET",
        timeout=timeout,
        headers=headers,
        max_bytes=max_bytes,
    )


def evict_ollama_model(
    model_name: str,
    endpoint: str = OLLAMA_LOOPBACK_ENDPOINT,
    *,
    timeout: float = 5.0,
    headers: dict[str, str] | None = None,
    max_bytes: int = OLLAMA_MAX_RESPONSE_BYTES,
) -> bool:
    """
    Evicts a resident model from Ollama memory via POST /api/generate with keep_alive=0,
    bypassing system proxies and capping response reads at max_bytes.
    """
    ollama_loopback_request(
        endpoint,
        "/api/generate",
        method="POST",
        payload={"model": model_name, "keep_alive": 0, "prompt": "", "stream": False},
        timeout=timeout,
        headers=headers,
        max_bytes=max_bytes,
    )
    return True


class OllamaServiceManager:
    """
    Manages local Ollama background service lifecycle per ADR-014.
    Tracks child PID so that ONLY instances spawned by PAI are terminated on exit.
    """

    _global_instance: OllamaServiceManager | None = None

    def __init__(
        self,
        endpoint: str = OLLAMA_LOOPBACK_ENDPOINT,
        config_dir: str | Path | None = None,
        executable_path: str | Path | None = None,
        verify_authenticode: bool | None = None,
    ) -> None:
        self.endpoint = self._validate_loopback_endpoint(endpoint)
        self.config_dir = config_dir
        self.executable_path = Path(executable_path) if executable_path else None
        self.verify_authenticode = (
            (sys.platform == "win32")
            if verify_authenticode is None
            else bool(verify_authenticode)
        )
        self.child_process: subprocess.Popen | None = None
        self.child_pid: int | None = None
        self._atexit_registered = False
        self._ownership_cache_lock = threading.Lock()
        self._ownership_cache: dict[str, Any] | None = None
        self._ownership_cache_ts: float = 0.0
        self._ownership_cache_generation: int = 0

    @classmethod
    def get_instance(cls, **kwargs) -> OllamaServiceManager:
        if cls._global_instance is None:
            cls._global_instance = cls(**kwargs)
        return cls._global_instance

    @staticmethod
    def _validate_loopback_endpoint(endpoint: str) -> str:
        """Enforces that the service endpoint strictly binds to local loopback (ADR-014)."""
        return validate_ollama_loopback_endpoint(endpoint)

    def is_running(self, timeout: float = 1.0) -> bool:
        """
        Probes local Ollama daemon over loopback via /api/tags or /api/version.
        Returns True if reachable and HTTP 200, False otherwise.
        """
        return probe_ollama_endpoint(self.endpoint, path="/api/tags", timeout=timeout)

    def get_target_executable(self) -> Path | None:
        """
        Resolves the target Ollama executable path.
        CRITICAL: Never consults PATH (prevents PATH hijacking per ADR-014).
        """
        if self.executable_path is not None:
            return self.executable_path if self.executable_path.is_file() else None

        official = get_official_ollama_path()
        if official.is_file():
            return official
        return None

    def prompt_user_consent(self) -> bool:
        """
        Evaluates user consent mode ('ask', 'always', 'never').
        If 'ask', prompts in interactive terminal and allows persisting choice.
        If non-interactive and mode is 'ask', returns False fail-closed.
        """
        mode = get_ollama_consent_mode(self.config_dir)
        if mode == "always":
            return True
        if mode == "never":
            return False

        # Mode is 'ask'
        is_interactive = sys.stdin.isatty() and sys.stdout.isatty()
        if not is_interactive:
            return False

        try:
            prompt_text = (
                "\nLocal AI service (Ollama) is not running on 127.0.0.1:11434.\n"
                "Start local Ollama service now? [y/N/always/never] (y: start now, asks each time; always/never are remembered): "
            )
            ans = input(prompt_text).strip().lower()
            if ans == "always":
                set_ollama_consent_mode("always", self.config_dir)
                return True
            elif ans == "never":
                set_ollama_consent_mode("never", self.config_dir)
                return False
            elif ans in ("y", "yes"):
                return True
            else:
                return False
        except (EOFError, KeyboardInterrupt):
            return False

    def invalidate_ownership_cache(self) -> None:
        """Clears cached ownership probe results so lifecycle mutations observe fresh state."""
        with self._ownership_cache_lock:
            self._ownership_cache = None
            self._ownership_cache_ts = 0.0
            self._ownership_cache_generation += 1

    def inspect_linux_ollama_service(self) -> dict[str, Any]:
        """Inspects Linux Ollama ownership across systemd (user & system units) and HUGUR child PID."""
        systemd_ok = is_systemd_available()

        if self.child_pid is not None and (
            self.child_process is None or self.child_process.poll() is None
        ):
            running = self.is_running(timeout=0.8)
            return {
                "mode": "hugur-managed",
                "unit_name": None,
                "unit_scope": None,
                "active_state": "active" if running else "inactive",
                "systemd_available": systemd_ok,
                "pid": self.child_pid,
            }

        user_props: dict[str, str] | None = None
        sys_props: dict[str, str] | None = None
        if systemd_ok:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=3, thread_name_prefix="hugur-ollama-probe"
            ) as pool:
                fut_running = pool.submit(self.is_running, 0.8)
                fut_user = pool.submit(
                    _query_systemd_unit_props, "ollama.service", True
                )
                fut_sys = pool.submit(
                    _query_systemd_unit_props, "ollama.service", False
                )
                try:
                    running = bool(fut_running.result())
                except Exception:
                    running = False
                try:
                    user_props = fut_user.result()
                except Exception:
                    user_props = None
                try:
                    sys_props = fut_sys.result()
                except Exception:
                    sys_props = None
        else:
            running = self.is_running(timeout=0.8)

        if systemd_ok:
            if user_props and user_props.get("LoadState") == "loaded":
                u_state = user_props.get("ActiveState", "inactive")
                u_pid_raw = user_props.get("MainPID", "0")
                u_pid = (
                    int(u_pid_raw)
                    if u_pid_raw.isdigit() and int(u_pid_raw) > 0
                    else None
                )
                if u_state in ("active", "activating", "reloading") or not running:
                    return {
                        "mode": "systemd-user",
                        "unit_name": "ollama.service",
                        "unit_scope": "user",
                        "active_state": u_state,
                        "systemd_available": True,
                        "pid": u_pid,
                    }

            if sys_props and sys_props.get("LoadState") == "loaded":
                s_state = sys_props.get("ActiveState", "inactive")
                s_pid_raw = sys_props.get("MainPID", "0")
                s_pid = (
                    int(s_pid_raw)
                    if s_pid_raw.isdigit() and int(s_pid_raw) > 0
                    else None
                )
                if s_state in ("active", "activating", "reloading"):
                    return {
                        "mode": "systemd-system",
                        "unit_name": "ollama.service",
                        "unit_scope": "system",
                        "active_state": s_state,
                        "systemd_available": True,
                        "pid": s_pid,
                    }

        if running:
            return {
                "mode": "external-process",
                "unit_name": None,
                "unit_scope": None,
                "active_state": "active",
                "systemd_available": systemd_ok,
                "pid": None,
            }

        return {
            "mode": "stopped",
            "unit_name": None,
            "unit_scope": None,
            "active_state": "inactive",
            "systemd_available": systemd_ok,
            "pid": None,
        }

    def get_ownership_info(self, force_refresh: bool = False) -> dict[str, Any]:
        """Cross-platform Ollama service ownership summary for /api/system/capabilities."""
        now = time.monotonic()
        with self._ownership_cache_lock:
            if (
                not force_refresh
                and self._ownership_cache is not None
                and (now - self._ownership_cache_ts) < _OWNERSHIP_CACHE_TTL_SEC
            ):
                return dict(self._ownership_cache)
            gen = self._ownership_cache_generation

        if sys.platform.startswith("linux"):
            info = self.inspect_linux_ollama_service()
        else:
            running = self.is_running(timeout=0.5)
            if self.child_pid is not None and (
                self.child_process is None or self.child_process.poll() is None
            ):
                mode = "hugur-managed"
            elif running:
                mode = "external-process"
            else:
                mode = "stopped"
            info = {
                "mode": mode,
                "unit_name": None,
                "unit_scope": None,
                "active_state": "active" if running else "inactive",
                "systemd_available": False,
                "pid": self.child_pid,
            }

        with self._ownership_cache_lock:
            if self._ownership_cache_generation == gen:
                self._ownership_cache = dict(info)
                self._ownership_cache_ts = time.monotonic()
        return dict(info)

    def _update_systemd_user_models_path(
        self, resolved_models: str, readiness_timeout: float = 10.0
    ) -> bool:
        """Writes a systemd --user drop-in for ollama.service and restarts the user unit."""
        systemctl = _get_linux_systemctl_path()
        if systemctl is None:
            return False
        if (
            any(ord(c) < 32 for c in resolved_models)
            or "\n" in resolved_models
            or "\r" in resolved_models
        ):
            return False

        dropin_dir = Path.home() / ".config" / "systemd" / "user" / "ollama.service.d"
        dropin_dir.mkdir(parents=True, exist_ok=True)
        escaped = resolved_models.replace("\\", "\\\\").replace('"', '\\"')
        dropin_file = dropin_dir / "hugur-override.conf"
        dropin_file.write_text(
            "[Service]\n"
            f'Environment="OLLAMA_MODELS={escaped}"\n'
            'Environment="OLLAMA_HOST=127.0.0.1:11434"\n',
            encoding="utf-8",
        )
        try:
            subprocess.run(
                [str(systemctl), "--user", "daemon-reload"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5.0,
                check=True,
            )
            subprocess.run(
                [str(systemctl), "--user", "restart", "ollama.service"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10.0,
                check=True,
            )
        except Exception as exc:
            logger.warning(
                "Failed to reload/restart systemd --user ollama.service: %s", exc
            )
            self.invalidate_ownership_cache()
            return False

        self.invalidate_ownership_cache()
        deadline = time.monotonic() + readiness_timeout
        while time.monotonic() < deadline:
            if self.is_running(timeout=0.5):
                return True
            time.sleep(0.25)
        return False

    def switch_model_storage(
        self, models_path: str, readiness_timeout: float = 10.0
    ) -> dict[str, Any]:
        """Switches OLLAMA_MODELS cleanly across HUGUR-managed daemons and Linux systemd units."""
        self.invalidate_ownership_cache()
        try:
            resolved = str(Path(models_path).resolve())
            os.environ["OLLAMA_MODELS"] = resolved

            if sys.platform.startswith("linux"):
                ownership = self.inspect_linux_ollama_service()
                mode = ownership["mode"]

                if mode == "systemd-system":
                    return {
                        "ok": False,
                        "mode": "systemd-system",
                        "requires_remediation": True,
                        "remediation": build_systemd_dropin_remediation(resolved),
                    }

                if mode == "systemd-user":
                    ok = self._update_systemd_user_models_path(
                        resolved, readiness_timeout=readiness_timeout
                    )
                    return {
                        "ok": ok,
                        "mode": "systemd-user",
                        "requires_remediation": False,
                        "remediation": None,
                    }

                if mode == "hugur-managed":
                    self.stop_service()
                    time.sleep(0.3)
                    ok = self.start_service(readiness_timeout=readiness_timeout)
                    return {
                        "ok": ok,
                        "mode": "hugur-managed",
                        "requires_remediation": False,
                        "remediation": None,
                    }

                if mode == "external-process":
                    return {
                        "ok": False,
                        "mode": "external-process",
                        "requires_remediation": True,
                        "remediation": {
                            "requires_manual_remediation": True,
                            "ownership_mode": "external-process",
                            "summary": (
                                "An externally started Ollama daemon is currently listening on 127.0.0.1:11434. "
                                "Restart it with OLLAMA_MODELS set to the new directory to avoid port conflicts."
                            ),
                            "commands": [
                                f'OLLAMA_MODELS="{resolved}" OLLAMA_HOST="127.0.0.1:11434" ollama serve',
                            ],
                        },
                    }

                # mode == "stopped"
                ok = self.start_service(readiness_timeout=readiness_timeout)
                return {
                    "ok": ok,
                    "mode": "hugur-managed" if ok else "stopped",
                    "requires_remediation": False,
                    "remediation": None,
                }

            # Non-Linux fallback (Windows / macOS)
            if self.child_pid is not None:
                self.stop_service()
            ok = self.start_service(readiness_timeout=readiness_timeout)
            return {
                "ok": ok,
                "mode": "hugur-managed" if ok else "stopped",
                "requires_remediation": False,
                "remediation": None,
            }
        finally:
            self.invalidate_ownership_cache()

    def start_service(self, readiness_timeout: float = 10.0) -> bool:
        """
        Starts local Ollama daemon ('ollama serve') after verifying binary trust.
        On Linux with a loaded systemd --user ollama.service unit, delegates to systemctl --user start.
        Tracks child process and PID. Waits until loopback endpoint is ready.
        """
        self.invalidate_ownership_cache()
        try:
            # Step 1: If already running, preserve any live HUGUR-owned child handle;
            # only clear handles when no live HUGUR-owned child exists (external service).
            if self.is_running(timeout=1.0):
                if self.child_process is None or self.child_process.poll() is not None:
                    self.child_process = None
                    self.child_pid = None
                return True

            # Step 1b: On Linux, check systemd user unit before spawning a competing daemon
            if (
                sys.platform.startswith("linux")
                and self.executable_path is None
                and is_systemd_available()
            ):
                ownership = self.inspect_linux_ollama_service()
                if ownership["mode"] == "systemd-user":
                    systemctl = _get_linux_systemctl_path()
                    if systemctl is not None:
                        try:
                            subprocess.run(
                                [str(systemctl), "--user", "start", "ollama.service"],
                                stdin=subprocess.DEVNULL,
                                capture_output=True,
                                text=True,
                                timeout=10.0,
                            )
                            deadline = time.monotonic() + readiness_timeout
                            while time.monotonic() < deadline:
                                if self.is_running(timeout=0.5):
                                    return True
                                time.sleep(0.25)
                        except Exception as exc:
                            logger.warning(
                                "systemctl --user start ollama.service failed: %s", exc
                            )

            # Step 2: Locate executable without searching PATH
            target_exe = self.get_target_executable()
            if not target_exe or not target_exe.is_file():
                logger.warning(
                    "Ollama executable not found at official path (%s)", target_exe
                )
                return False

            # Step 3: Authenticode verification on Windows PE binaries
            if self.verify_authenticode and (
                sys.platform == "win32" or target_exe.suffix.lower() == ".exe"
            ):
                if __package__:
                    from .pai_setup import (
                        verify_authenticode_publisher as _verify_authenticode_publisher,
                    )
                else:
                    from pai_setup import (
                        verify_authenticode_publisher as _verify_authenticode_publisher,
                    )

                _verify_authenticode_publisher(target_exe)

            # Step 4: Launch 'ollama serve' as child process (own POSIX process group on Linux)
            cmd = [str(target_exe), "serve"]
            popen_kwargs: dict[str, Any] = {
                "env": get_service_environment(),
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True

            try:
                proc = subprocess.Popen(cmd, **_no_window_kwargs(popen_kwargs))
                self.child_process = proc
                self.child_pid = proc.pid

                # Register lifecycle cleanup handlers
                if not self._atexit_registered:
                    atexit.register(self.stop_service)
                    self._atexit_registered = True
            except Exception as e:
                logger.error("Failed to spawn Ollama daemon: %s", e)
                self.child_process = None
                self.child_pid = None
                return False

            # Step 5: Wait for loopback readiness
            start_time = time.monotonic()
            while time.monotonic() - start_time < readiness_timeout:
                if self.is_running(timeout=0.5):
                    return True
                if proc.poll() is not None:
                    # Process exited prematurely
                    logger.error(
                        "Ollama process %d exited prematurely with code %s",
                        proc.pid,
                        proc.returncode,
                    )
                    self.child_process = None
                    self.child_pid = None
                    return False
                time.sleep(0.25)

            # Timed out waiting for readiness
            logger.error(
                "Timed out waiting for Ollama service readiness (%ss)",
                readiness_timeout,
            )
            self.stop_service()
            return False
        finally:
            self.invalidate_ownership_cache()

    def stop_service(self) -> None:
        """
        Terminates the whole process tree started by PAI (matching child_pid).
        Never touches pre-existing external services (Finding DT / ADR-014).
        Uses taskkill /F /T /PID on Windows and POSIX process-group killpg on Linux.
        """
        proc = self.child_process
        pid = self.child_pid
        target_pid = pid if pid is not None else (proc.pid if proc else None)

        if target_pid is not None and sys.platform == "win32":
            try:
                sys_root = os.environ.get("SystemRoot", r"C:\Windows")
                taskkill = Path(sys_root) / "System32" / "taskkill.exe"
                if taskkill.is_file():
                    subprocess.run(
                        [str(taskkill), "/F", "/T", "/PID", str(target_pid)],
                        **_no_window_kwargs(
                            {
                                "stdout": subprocess.DEVNULL,
                                "stderr": subprocess.DEVNULL,
                                "timeout": 5.0,
                            }
                        ),
                    )
            except Exception as e:
                logger.warning("taskkill failed for PID %s: %s", target_pid, e)
        elif target_pid is not None and sys.platform != "win32":
            # POSIX: send SIGTERM then SIGKILL to the managed process group (start_new_session=True)
            def _signal_group(sig: int) -> None:
                try:
                    os.killpg(target_pid, sig)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    try:
                        os.kill(target_pid, sig)
                    except ProcessLookupError:
                        pass

            _signal_group(signal.SIGTERM)
            exited = False
            if proc is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=3.0)
                    exited = True
                except subprocess.TimeoutExpired:
                    exited = False
                except Exception:
                    exited = True
            else:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    try:
                        os.kill(target_pid, 0)
                    except ProcessLookupError:
                        exited = True
                        break
                    except PermissionError:
                        break
                    time.sleep(0.1)

            if not exited:
                _signal_group(getattr(signal, "SIGKILL", signal.SIGTERM))
                if proc is not None:
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass

        if proc is not None and sys.platform == "win32":
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                if target_pid is not None and os.name == "posix":
                    try:
                        os.killpg(target_pid, signal.SIGKILL)
                    except Exception:
                        pass
                try:
                    proc.kill()
                except Exception:
                    pass

        self.child_process = None
        self.child_pid = None
        self.invalidate_ownership_cache()

    def ensure_service_running(self) -> tuple[bool, str]:
        """
        High-level lifecycle check for callers (e.g. pai chat or shell).
        If offline, evaluates consent and starts if approved.
        Returns (success: bool, status_message: str).
        """
        if self.is_running(timeout=1.0):
            return True, "Ollama service is running"

        target_exe = self.get_target_executable()
        if not target_exe:
            return False, SERVICE_OFFLINE_GUIDANCE

        consent = self.prompt_user_consent()
        if not consent:
            return False, SERVICE_OFFLINE_GUIDANCE

        try:
            started = self.start_service()
            if started:
                return True, "Ollama service started successfully"
            return False, SERVICE_OFFLINE_GUIDANCE
        except Exception as e:
            logger.error("Failed to start Ollama service: %s", e)
            return False, f"Failed to start Ollama service: {e}"
