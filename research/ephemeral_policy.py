"""Central ephemeral session registry and thread/context policy propagation.

Tracks active temporary/ephemeral chat session IDs with TTL expiration and
propagates an ephemeral execution policy across request and background worker
threads via ``contextvars``. Persistence and broadcast sinks consult this
module to fail closed whenever a session is marked ephemeral.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from typing import Literal

ExpireCallback = Callable[[str], None]
WeakExpireCallbackRef = weakref.ref[ExpireCallback] | weakref.WeakMethod[ExpireCallback]
ExpireCallbackEntry = (
    tuple[Literal[True], WeakExpireCallbackRef] | tuple[Literal[False], ExpireCallback]
)

DEFAULT_EPHEMERAL_TTL_SECONDS: float = 7200.0  # 2 hours


def _resolve_default_ttl() -> float:
    raw = os.environ.get("HUGUR_EPHEMERAL_TTL_SECONDS", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_EPHEMERAL_TTL_SECONDS


class EphemeralSessionRegistry:
    """Thread-safe registry of active ephemeral session IDs with TTL expiration."""

    def __init__(self, ttl_seconds: float | None = None) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, float] = {}
        self._ttl_seconds: float = (
            float(ttl_seconds)
            if ttl_seconds is not None and ttl_seconds > 0
            else _resolve_default_ttl()
        )
        self._expire_callbacks: list[ExpireCallbackEntry] = []

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    @ttl_seconds.setter
    def ttl_seconds(self, value: float) -> None:
        val = float(value)
        if val <= 0:
            raise ValueError("ttl_seconds must be positive")
        with self._lock:
            self._ttl_seconds = val

    def on_expire(self, callback: Callable[[str], None], *, weak: bool = True) -> None:
        """Register a callback invoked with ``session_id`` when a session expires."""
        with self._lock:
            if weak:
                try:
                    ref: WeakExpireCallbackRef
                    if hasattr(callback, "__self__") and callback.__self__ is not None:
                        ref = weakref.WeakMethod(callback)
                    else:
                        ref = weakref.ref(callback)
                    self._expire_callbacks.append((True, ref))
                    return
                except TypeError:
                    pass
            self._expire_callbacks.append((False, callback))

    def _notify_expired(self, expired_ids: list[str]) -> None:
        if not expired_ids:
            return
        with self._lock:
            live_callbacks: list[ExpireCallback] = []
            retained: list[ExpireCallbackEntry] = []
            for entry in self._expire_callbacks:
                if entry[0]:
                    weak_ref = entry[1]
                    cb = weak_ref()
                    if cb is None:
                        continue
                    live_callbacks.append(cb)
                    retained.append((True, weak_ref))
                else:
                    strong_cb = entry[1]
                    live_callbacks.append(strong_cb)
                    retained.append((False, strong_cb))
            self._expire_callbacks = retained

        for sid in expired_ids:
            for cb in live_callbacks:
                try:
                    cb(sid)
                except Exception:
                    pass

    def purge_expired(self, now: float | None = None) -> list[str]:
        """Remove sessions whose TTL has elapsed and invoke expiration callbacks."""
        ts_now = time.monotonic() if now is None else float(now)
        expired: list[str] = []
        with self._lock:
            ttl = self._ttl_seconds
            for sid, last_seen in list(self._sessions.items()):
                if (ts_now - last_seen) > ttl:
                    del self._sessions[sid]
                    expired.append(sid)
        if expired:
            self._notify_expired(expired)
        return expired

    def register(self, session_id: str, now: float | None = None) -> bool:
        """Register or refresh an ephemeral session ID."""
        clean = str(session_id or "").strip()
        if not clean:
            return False
        ts_now = time.monotonic() if now is None else float(now)
        self.purge_expired(now=ts_now)
        with self._lock:
            self._sessions[clean] = ts_now
        return True

    def unregister(self, session_id: str) -> bool:
        """Remove an ephemeral session ID from the registry."""
        clean = str(session_id or "").strip()
        if not clean:
            return False
        with self._lock:
            return self._sessions.pop(clean, None) is not None

    def is_registered(self, session_id: str | None, now: float | None = None) -> bool:
        """Return True if ``session_id`` is currently registered and not expired."""
        clean = str(session_id or "").strip()
        if not clean:
            return False
        ts_now = time.monotonic() if now is None else float(now)
        expired: list[str] = []
        found = False
        with self._lock:
            last_seen = self._sessions.get(clean)
            if last_seen is not None:
                if (ts_now - last_seen) > self._ttl_seconds:
                    del self._sessions[clean]
                    expired.append(clean)
                else:
                    found = True
        if expired:
            self._notify_expired(expired)
        return found

    def active_sessions(self, now: float | None = None) -> list[str]:
        """Return a snapshot list of all active non-expired ephemeral session IDs."""
        self.purge_expired(now=now)
        with self._lock:
            return list(self._sessions.keys())

    def clear(self) -> None:
        """Remove all registered ephemeral sessions (primarily for tests)."""
        with self._lock:
            self._sessions.clear()


AnyCallableRef = Callable[..., object]


# Unify singleton state if this module is imported under both
# ``ephemeral_policy`` and ``research.ephemeral_policy``.
_OTHER_MOD = (
    sys.modules.get("research.ephemeral_policy")
    if __name__ == "ephemeral_policy"
    else sys.modules.get("ephemeral_policy")
)

if _OTHER_MOD is not None and hasattr(_OTHER_MOD, "_DEFAULT_REGISTRY"):
    _DEFAULT_REGISTRY: EphemeralSessionRegistry = _OTHER_MOD._DEFAULT_REGISTRY
    _EPHEMERAL_ACTIVE: contextvars.ContextVar[bool] = _OTHER_MOD._EPHEMERAL_ACTIVE
    _EPHEMERAL_SESSION_ID: contextvars.ContextVar[str] = (
        _OTHER_MOD._EPHEMERAL_SESSION_ID
    )
else:
    _DEFAULT_REGISTRY = EphemeralSessionRegistry()
    _EPHEMERAL_ACTIVE = contextvars.ContextVar("hugur_ephemeral_active", default=False)
    _EPHEMERAL_SESSION_ID = contextvars.ContextVar(
        "hugur_ephemeral_session_id", default=""
    )


def get_ephemeral_registry() -> EphemeralSessionRegistry:
    return _DEFAULT_REGISTRY


def register_ephemeral_session(session_id: str, now: float | None = None) -> bool:
    return _DEFAULT_REGISTRY.register(session_id, now=now)


def unregister_ephemeral_session(session_id: str) -> bool:
    return _DEFAULT_REGISTRY.unregister(session_id)


def is_ephemeral_session(session_id: str | None, now: float | None = None) -> bool:
    return _DEFAULT_REGISTRY.is_registered(session_id, now=now)


def purge_expired_ephemeral_sessions(now: float | None = None) -> list[str]:
    return _DEFAULT_REGISTRY.purge_expired(now=now)


def register_expire_callback(
    callback: Callable[[str], None], *, weak: bool = True
) -> None:
    _DEFAULT_REGISTRY.on_expire(callback, weak=weak)


def is_ephemeral_active(session_id: str | None = None) -> bool:
    """Fail-closed check: True if current context or session ID is ephemeral."""
    if _EPHEMERAL_ACTIVE.get():
        return True
    clean = str(session_id or "").strip()
    if clean and _DEFAULT_REGISTRY.is_registered(clean):
        return True
    ctx_sid = _EPHEMERAL_SESSION_ID.get()
    if ctx_sid and _DEFAULT_REGISTRY.is_registered(ctx_sid):
        return True
    return False


@contextlib.contextmanager
def ephemeral_context(ephemeral: bool, session_id: str = "") -> Iterator[bool]:
    """Propagate ephemeral policy across the current execution context.

    Fails closed: if ``session_id`` is already registered as ephemeral in the
    central registry, the context is forced to ephemeral even when
    ``ephemeral=False`` is passed.
    """
    clean_sid = str(session_id or "").strip()
    effective = bool(ephemeral) or (
        bool(clean_sid) and _DEFAULT_REGISTRY.is_registered(clean_sid)
    )
    if effective and clean_sid:
        _DEFAULT_REGISTRY.register(clean_sid)
    tok_active = _EPHEMERAL_ACTIVE.set(effective)
    tok_sid = _EPHEMERAL_SESSION_ID.set(clean_sid)
    try:
        yield effective
    finally:
        _EPHEMERAL_ACTIVE.reset(tok_active)
        _EPHEMERAL_SESSION_ID.reset(tok_sid)
