"""Shared guarded urllib.request HTTP helpers for research boundary B2.

Centralizes SSRF-validated redirects, cross-origin sensitive header stripping,
no-redirect enforcement, bounded response reads, and guarded urlopen calls
while keeping ``net_guard.py`` focused on pure URL/CIDR conformance parity
with ``core/src/url_policy.rs``.
"""

from __future__ import annotations

import threading
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlsplit

try:
    from net_guard import UrlRejected, validate_url
except ModuleNotFoundError:
    from research.net_guard import UrlRejected, validate_url

SENSITIVE_REDIRECT_HEADERS = frozenset({
    "authorization",
    "cookie",
    "x-goog-api-key",
    "x-api-key",
})


class GuardedRedirect(urllib.request.HTTPRedirectHandler):
    """Validates redirect targets with net_guard, runs optional policy hooks, and strips credentials cross-origin."""

    max_redirections = 3

    def __init__(
        self,
        allow_private: bool = False,
        on_redirect: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.allow_private = bool(allow_private)
        self.on_redirect = on_redirect

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl, allow_private=self.allow_private)
        if self.on_redirect is not None:
            self.on_redirect(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            orig_origin = (urlsplit(req.full_url).scheme.lower(), urlsplit(req.full_url).netloc.lower())
            next_origin = (urlsplit(newurl).scheme.lower(), urlsplit(newurl).netloc.lower())
            if orig_origin != next_origin:
                for hdr_name, _ in list(new_req.header_items()):
                    if hdr_name.lower() in SENSITIVE_REDIRECT_HEADERS:
                        new_req.remove_header(hdr_name)
        return new_req


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Disallows HTTP redirects completely."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise UrlRejected("HTTP redirects are not permitted on this endpoint")


def read_bounded(resp: Any, max_bytes: int) -> Tuple[bytes, bool]:
    """Read up to max_bytes from resp while preserving zero-arg mock compatibility."""
    try:
        raw = resp.read(max_bytes + 1)
    except TypeError:
        raw = resp.read()
    if isinstance(raw, str):
        raw = raw.encode("utf-8", errors="replace")
    elif not isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw)
    truncated = len(raw) > max_bytes
    return bytes(raw[:max_bytes]), truncated


_GUARDED_OPENERS: Dict[Tuple[bool, bool], urllib.request.OpenerDirector] = {}
_GUARDED_OPENERS_LOCK = threading.Lock()


def get_guarded_opener(
    allow_private: bool = False,
    allow_redirects: bool = True,
) -> urllib.request.OpenerDirector:
    """Return a cached OpenerDirector configured with GuardedRedirect or NoRedirect."""
    redirects = bool(allow_redirects)
    key = (redirects, bool(allow_private) if redirects else False)
    opener = _GUARDED_OPENERS.get(key)
    if opener is None:
        with _GUARDED_OPENERS_LOCK:
            opener = _GUARDED_OPENERS.get(key)
            if opener is None:
                handler: urllib.request.HTTPRedirectHandler = (
                    GuardedRedirect(allow_private=key[1])
                    if redirects
                    else NoRedirect()
                )
                opener = urllib.request.build_opener(handler)
                _GUARDED_OPENERS[key] = opener
    return opener


def guarded_urlopen(
    req_or_url: Any,
    timeout: float = 15.0,
    allow_private: bool = False,
    allow_redirects: bool = True,
    redirect_allow_private: Optional[bool] = None,
    on_redirect: Optional[Callable[[str], None]] = None,
) -> Any:
    """Validate URL via net_guard before opening, preserving mocked urllib.request.urlopen."""
    target_url = req_or_url.full_url if isinstance(req_or_url, urllib.request.Request) else str(req_or_url)
    validate_url(target_url, allow_private=allow_private)
    if getattr(urllib.request.urlopen, "__module__", None) != "urllib.request":
        return urllib.request.urlopen(req_or_url, timeout=timeout)
    effective_redirect_allow_private = (
        allow_private if redirect_allow_private is None else redirect_allow_private
    )
    if on_redirect is None or not allow_redirects:
        opener = get_guarded_opener(
            allow_private=effective_redirect_allow_private,
            allow_redirects=allow_redirects,
        )
    else:
        opener = urllib.request.build_opener(
            GuardedRedirect(
                allow_private=effective_redirect_allow_private,
                on_redirect=on_redirect,
            )
        )
    return opener.open(req_or_url, timeout=timeout)
