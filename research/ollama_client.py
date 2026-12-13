"""Shared loopback-only HTTP helper for local Ollama probes, discovery, and eviction.

Stdlib-only and stateless; all requests bypass system proxies via ProxyHandler({})
(Finding CH) and cap JSON reads at 1 MiB by default.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Optional

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MAX_JSON_BYTES = 1024 * 1024  # 1 MiB
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def validate_loopback_base_url(
    base_url: Optional[str] = None, *, default: str = DEFAULT_OLLAMA_BASE_URL,
    strip_path: bool = False, error_prefix: str = "Ollama endpoint must be local loopback",
) -> str:
    """Normalizes a base URL and rejects non-loopback or non-HTTP(S) endpoints."""
    raw = (base_url if base_url is not None else default).strip()
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in LOOPBACK_HOSTS:
        raise ValueError(f"{error_prefix}, got {base_url!r}")
    return f"{parts.scheme}://{parts.netloc}" if strip_path else raw.rstrip("/")


def resolve_env_loopback_url(
    endpoint: Optional[str] = None, *, env_var: str = "OLLAMA_HOST",
    default: str = DEFAULT_OLLAMA_BASE_URL, on_non_loopback: Optional[Callable[[str], None]] = None,
) -> str:
    """Resolves an optional endpoint or env var, falling back to default if non-loopback."""
    if endpoint is not None:
        return validate_loopback_base_url(endpoint, default=default)
    env_host = os.environ.get(env_var)
    if not env_host:
        return default
    parsed = urllib.parse.urlsplit(env_host if "://" in env_host else f"http://{env_host}")
    host = (parsed.hostname or "").lower()
    if parsed.scheme in ("http", "https") and host in LOOPBACK_HOSTS:
        fmt_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        return f"{parsed.scheme}://{fmt_host}:{parsed.port or 11434}"
    if on_non_loopback is not None:
        on_non_loopback(env_host)
    return default


def build_loopback_opener(*extra_handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    """Builds a direct urllib opener that bypasses system HTTP(S) proxies."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), *extra_handlers)


def read_bounded_json(resp: Any, *, max_bytes: int = DEFAULT_MAX_JSON_BYTES) -> Any:
    """Reads and decodes a JSON response body up to max_bytes (default 1 MiB)."""
    try:
        raw = resp.read(max_bytes + 1)
    except TypeError:
        raw = resp.read()
    if len(raw) > max_bytes:
        raise ValueError(f"Ollama JSON response exceeded {max_bytes} byte limit")
    return json.loads(raw.decode("utf-8", errors="replace"))


def request_json(
    base_url: str, path: str, *, method: str = "GET", payload: Optional[Dict[str, Any]] = None,
    timeout: float = 2.0, headers: Optional[Dict[str, str]] = None, max_bytes: int = DEFAULT_MAX_JSON_BYTES,
    strip_path: bool = False, opener: Optional[urllib.request.OpenerDirector] = None, check_status_200: bool = False,
) -> Any:
    """Executes a loopback-validated, proxy-bypassing Ollama request and returns bounded JSON."""
    clean_base = validate_loopback_base_url(base_url, strip_path=strip_path)
    req_headers = dict(headers or {})
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
        method = "POST" if method == "GET" else method
    req = urllib.request.Request(f"{clean_base}/{path.lstrip('/')}", data=data, headers=req_headers, method=method)
    with (opener or build_loopback_opener()).open(req, timeout=timeout) as resp:
        if check_status_200 and getattr(resp, "status", 200) != 200:
            return None
        return read_bounded_json(resp, max_bytes=max_bytes)


def probe_status(
    base_url: str = DEFAULT_OLLAMA_BASE_URL, path: str = "/api/tags", *,
    timeout: float = 1.0, headers: Optional[Dict[str, str]] = None, strip_path: bool = False,
) -> bool:
    """Performs a status-only loopback probe; returns True only on HTTP 200."""
    clean_base = validate_loopback_base_url(base_url, strip_path=strip_path)
    try:
        req = urllib.request.Request(f"{clean_base}/{path.lstrip('/')}", headers=dict(headers or {}), method="GET")
        with build_loopback_opener().open(req, timeout=timeout) as resp:
            return getattr(resp, "status", None) == 200
    except Exception:
        return False


def get_version(base_url: str = DEFAULT_OLLAMA_BASE_URL, **kwargs: Any) -> Any:
    return request_json(base_url, "/api/version", timeout=kwargs.pop("timeout", 1.0), **kwargs)


def get_tags(base_url: str = DEFAULT_OLLAMA_BASE_URL, **kwargs: Any) -> Any:
    return request_json(base_url, "/api/tags", timeout=kwargs.pop("timeout", 2.0), **kwargs)


def get_ps(base_url: str = DEFAULT_OLLAMA_BASE_URL, **kwargs: Any) -> Any:
    return request_json(base_url, "/api/ps", timeout=kwargs.pop("timeout", 1.0), **kwargs)


def show_model(model_name: str, base_url: str = DEFAULT_OLLAMA_BASE_URL, **kwargs: Any) -> Any:
    return request_json(base_url, "/api/show", method="POST", payload={"name": model_name}, timeout=kwargs.pop("timeout", 5.0), **kwargs)


def evict_model(
    model_name: str, base_url: str = DEFAULT_OLLAMA_BASE_URL, *, timeout: float = 5.0,
    headers: Optional[Dict[str, str]] = None, include_empty_prompt: bool = False,
    wait_until_unloaded: bool = False, poll_timeout: float = 10.0, poll_interval: float = 0.2,
    settle_sec: float = 0.0, opener: Optional[urllib.request.OpenerDirector] = None, raise_on_error: bool = False,
) -> bool:
    """Evicts a resident Ollama model via keep_alive=0 with optional /api/ps polling and settle wait."""
    clean_base = validate_loopback_base_url(base_url)
    payload: Dict[str, Any] = {"model": model_name, "keep_alive": 0}
    if include_empty_prompt:
        payload.update({"prompt": "", "stream": False})
    req = urllib.request.Request(
        f"{clean_base}/api/generate", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **dict(headers or {})}, method="POST",
    )
    active_opener = opener or build_loopback_opener()
    ok = False
    try:
        with active_opener.open(req, timeout=timeout) as resp:
            try:
                resp.read(DEFAULT_MAX_JSON_BYTES)
            except TypeError:
                resp.read()
        ok = True
    except Exception:
        if raise_on_error:
            raise
    if wait_until_unloaded:
        deadline = time.time() + poll_timeout
        while time.time() < deadline:
            try:
                if model_name not in [m.get("name", "") for m in get_ps(clean_base, timeout=1.0, opener=active_opener).get("models", [])]:
                    break
            except Exception:
                break
            time.sleep(poll_interval)
    if settle_sec > 0:
        time.sleep(settle_sec)
    return ok
