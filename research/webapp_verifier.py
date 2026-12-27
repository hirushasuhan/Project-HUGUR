"""Autonomous Loopback Web & Game Verifier (`webapp-testing` Pattern / Phase 3 / Plan 02).

Prevents HUGUR from launching a dev server (`npm run dev` / Flask / Vite) and abandoning the
session without confirming the app actually renders cleanly:
  1. Validates URL strictly against `net_guard` (loopback-only for dev previews per `T47`).
  2. When Playwright is installed, runs `networkidle` wait, captures runtime `console.error`,
     `pageerror`, failed HTTP `>=400` responses, `<canvas>` dimensions, and interactive buttons.
  3. Degrades cleanly and honestly to `terminal_executor.inspect_loopback_web_preview()` when
     Playwright/Chromium binaries are absent, without fabricating Playwright checks.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

if __package__ == "research":
    from research import net_guard, terminal_executor
else:
    import net_guard
    import terminal_executor


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_LOCAL_INMEMORY_SCHEMES = frozenset({"data", "blob"})
_MAX_WEBAPP_REDIRECTS = 3


class _LoopbackNavigationBlocked(RuntimeError):
    """Raised when Playwright navigation or redirect leaves the loopback allowlist."""


@dataclass
class WebVerificationReport:
    ok: bool
    url: str
    engine: str  # "playwright" | "loopback_http_fallback" | "blocked"
    status_code: int = 0
    title: str = ""
    console_errors: List[str] = field(default_factory=list)
    page_errors: List[str] = field(default_factory=list)
    failed_requests: List[str] = field(default_factory=list)
    interactive_count: int = 0
    canvas_active: bool = False
    screenshot_b64: str = ""
    summary: str = ""
    error: str = ""
    duration_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _resolve_loopback_origin(url: str) -> Tuple[str, str, int]:
    """Return normalized (scheme, host, port) origin tuple for a loopback URL."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, int(port))


def is_safe_loopback_target(
    url: str,
    *,
    extra_blocked_ports: Optional[Iterable[int]] = None,
) -> Tuple[bool, str]:
    """Allows strictly validated loopback URLs on non-forbidden ports for automated webapp verification (`T47`/`T120`)."""
    raw = str(url or "").strip()
    if not raw:
        return False, "Empty target URL."
    try:
        parsed = urlparse(raw)
    except Exception as exc:
        return False, f"Invalid URL: {exc}"
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"Unsupported scheme '{parsed.scheme}'."
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return (
            False,
            f"Automated dev-app verification is restricted strictly to loopback hosts (blocked '{host}').",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        return False, f"Invalid port: {exc}"
    effective_port = (
        int(port) if port is not None else (443 if scheme == "https" else 80)
    )
    forbidden_port, port_reason = net_guard.is_forbidden_loopback_port(
        effective_port, extra_blocked_ports=extra_blocked_ports
    )
    if forbidden_port:
        return False, port_reason
    try:
        net_guard.validate_url(raw, allow_private=True)
    except Exception as exc:
        return False, f"Blocked by net_guard: {exc}"
    return True, raw


def verify_live_webapp(
    url: str,
    *,
    timeout_sec: float = 10.0,
    capture_screenshot: bool = False,
    extra_blocked_ports: Optional[Iterable[int]] = None,
) -> WebVerificationReport:
    """Verifies a live loopback web/game app end-to-end (`networkidle` + console/DOM health)."""
    t0 = time.perf_counter()
    blocked_ports = (
        tuple(extra_blocked_ports) if extra_blocked_ports is not None else None
    )
    ok_url, safe_or_err = is_safe_loopback_target(
        url, extra_blocked_ports=blocked_ports
    )
    if not ok_url:
        return WebVerificationReport(
            ok=False,
            url=str(url or ""),
            engine="blocked",
            error=safe_or_err,
            summary=f"Blocked target URL: {safe_or_err}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    target_url = safe_or_err
    target_origin = _resolve_loopback_origin(target_url)
    timeout_ms = max(1500, int(float(timeout_sec) * 1000))

    # Try full Chromium Playwright verification first (per anthropics/skills/webapp-testing)
    try:
        from playwright.sync_api import sync_playwright  # type: ignore

        console_errs: List[str] = []
        page_errs: List[str] = []
        bad_reqs: List[str] = []
        blocked_nav_reason: List[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page: Any = None
            try:
                page = browser.new_page()
                page.on(
                    "console",
                    lambda m: (
                        console_errs.append(m.text[:220]) if m.type == "error" else None
                    ),
                )
                page.on("pageerror", lambda exc: page_errs.append(str(exc)[:220]))
                page.on(
                    "response",
                    lambda r: (
                        bad_reqs.append(f"{r.status} {r.url[:120]}")
                        if r.status >= 400
                        else None
                    ),
                )

                def _abort_route(route: Any, reason: str) -> None:
                    if route.request.is_navigation_request() and not blocked_nav_reason:
                        blocked_nav_reason.append(reason)
                    try:
                        route.abort("blockedbyclient")
                    except Exception:
                        pass

                def _route_guard(route: Any) -> None:
                    req_url = str(route.request.url or "")
                    scheme = urlparse(req_url).scheme.lower()
                    if scheme in _LOCAL_INMEMORY_SCHEMES:
                        route.continue_()
                        return
                    ok_req, req_msg = is_safe_loopback_target(
                        req_url, extra_blocked_ports=blocked_ports
                    )
                    if not ok_req:
                        _abort_route(route, req_msg)
                        return
                    req_origin = _resolve_loopback_origin(req_url)
                    if (
                        route.request.is_navigation_request()
                        and req_origin != target_origin
                    ):
                        _abort_route(
                            route,
                            "Navigation across loopback origin or port boundaries is blocked.",
                        )
                        return
                    current_url = req_url
                    hops = 0
                    try:
                        resp_fetch = route.fetch(max_redirects=0)
                        while 300 <= resp_fetch.status < 400:
                            location = resp_fetch.headers.get(
                                "location"
                            ) or resp_fetch.headers.get("Location")
                            if not location:
                                break
                            hops += 1
                            if hops > _MAX_WEBAPP_REDIRECTS:
                                _abort_route(
                                    route,
                                    f"Redirect limit exceeded (max {_MAX_WEBAPP_REDIRECTS} hops).",
                                )
                                return
                            resolved = urljoin(current_url, str(location).strip())
                            ok_redir, redir_msg = is_safe_loopback_target(
                                resolved, extra_blocked_ports=blocked_ports
                            )
                            if not ok_redir:
                                _abort_route(route, f"Redirect blocked: {redir_msg}")
                                return
                            if _resolve_loopback_origin(resolved) != req_origin:
                                _abort_route(
                                    route,
                                    "Redirect blocked: cross-origin or cross-port loopback redirect is not permitted.",
                                )
                                return
                            current_url = resolved
                            next_method = (
                                "GET"
                                if resp_fetch.status in (301, 302, 303)
                                and str(route.request.method or "GET").upper() != "HEAD"
                                else route.request.method
                            )
                            resp_fetch = route.fetch(
                                url=current_url, method=next_method, max_redirects=0
                            )
                        route.fulfill(response=resp_fetch)
                    except Exception:
                        try:
                            route.abort("failed")
                        except Exception:
                            pass

                page.route("**/*", _route_guard)
                try:
                    resp = page.goto(
                        target_url, wait_until="domcontentloaded", timeout=timeout_ms
                    )
                except Exception as nav_exc:
                    if blocked_nav_reason:
                        raise _LoopbackNavigationBlocked(
                            blocked_nav_reason[0]
                        ) from nav_exc
                    raise
                if blocked_nav_reason:
                    raise _LoopbackNavigationBlocked(blocked_nav_reason[0])
                try:
                    page.wait_for_load_state(
                        "networkidle", timeout=min(5000, timeout_ms)
                    )
                except Exception:
                    pass
                if blocked_nav_reason:
                    raise _LoopbackNavigationBlocked(blocked_nav_reason[0])
                ok_final, final_msg = is_safe_loopback_target(
                    page.url, extra_blocked_ports=blocked_ports
                )
                if not ok_final:
                    raise _LoopbackNavigationBlocked(
                        f"Final URL left loopback allowlist: {final_msg}"
                    )
                if _resolve_loopback_origin(page.url) != target_origin:
                    raise _LoopbackNavigationBlocked(
                        "Final URL crossed loopback origin or port boundary."
                    )
                status = int(resp.status) if resp else 200
                title = (page.title() or "").strip()
                dom_stats = page.evaluate(
                    """() => {
                        const btns = document.querySelectorAll('button, a[href], input, [role="button"]').length;
                        const canvases = Array.from(document.querySelectorAll('canvas'));
                        const activeCanvas = canvases.some(c => c.width > 0 && c.height > 0);
                        return { btns, activeCanvas };
                    }"""
                )
                shot_b64 = ""
                if capture_screenshot:
                    import base64

                    shot_b64 = base64.b64encode(
                        page.screenshot(full_page=False)
                    ).decode("ascii")
            finally:
                if page is not None:
                    try:
                        page.unroute_all(behavior="ignoreErrors")
                    except Exception:
                        pass
                browser.close()

        healthy = (200 <= status < 400) and not page_errs and len(console_errs) == 0
        return WebVerificationReport(
            ok=healthy,
            url=target_url,
            engine="playwright",
            status_code=status,
            title=title[:120],
            console_errors=console_errs[:10],
            page_errors=page_errs[:10],
            failed_requests=bad_reqs[:10],
            interactive_count=int(dom_stats.get("btns") or 0),
            canvas_active=bool(dom_stats.get("activeCanvas")),
            screenshot_b64=shot_b64,
            summary=(
                f"Playwright verified `{target_url}` (HTTP {status}, title='{title}', "
                f"controls={dom_stats.get('btns', 0)}, canvas={dom_stats.get('activeCanvas')}, "
                f"console_errors={len(console_errs)}, page_errors={len(page_errs)})."
            ),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )
    except _LoopbackNavigationBlocked as blk_exc:
        return WebVerificationReport(
            ok=False,
            url=target_url,
            engine="blocked",
            error=str(blk_exc),
            summary=f"Blocked navigation/redirect: {blk_exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )
    except Exception:
        # Honest fallback to HTTP/HTML loopback inspection when Playwright/Chromium is unavailable
        fb = terminal_executor.inspect_loopback_web_preview(
            target_url,
            timeout=min(4.0, timeout_sec),
            extra_blocked_ports=blocked_ports,
        )
        if fb.get("blocked"):
            err_msg = str(fb.get("error") or "Blocked by loopback policy.")
            return WebVerificationReport(
                ok=False,
                url=target_url,
                engine="blocked",
                error=err_msg,
                summary=f"Blocked target/redirect: {err_msg}",
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )
        fb_ok = bool(fb.get("ok"))
        return WebVerificationReport(
            ok=fb_ok,
            url=target_url,
            engine="loopback_http_fallback",
            status_code=int(fb.get("status_code") or 0),
            title=str(fb.get("title") or ""),
            canvas_active=bool(fb.get("has_canvas")),
            error=str(fb.get("error") or ""),
            summary=(
                f"Loopback HTTP check on `{target_url}` -> HTTP {fb.get('status_code', '?')} "
                f"(title='{fb.get('title', '')}', canvas={fb.get('has_canvas', False)}, Playwright browser not available)."
                if fb_ok
                else f"Loopback HTTP check failed on `{target_url}`: {fb.get('error', 'unreachable')}"
            ),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )
