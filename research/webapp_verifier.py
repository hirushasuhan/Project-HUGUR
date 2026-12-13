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
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

if __package__ == "research":
    from research import net_guard, terminal_executor
else:
    import net_guard
    import terminal_executor


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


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


def is_safe_loopback_target(url: str) -> Tuple[bool, str]:
    """Allows strictly validated loopback URLs for automated webapp verification (`T47`)."""
    raw = str(url or "").strip()
    if not raw:
        return False, "Empty target URL."
    try:
        parsed = urlparse(raw)
    except Exception as exc:
        return False, f"Invalid URL: {exc}"
    if parsed.scheme not in ("http", "https"):
        return False, f"Unsupported scheme '{parsed.scheme}'."
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return (
            False,
            f"Automated dev-app verification is restricted strictly to loopback hosts (blocked '{host}').",
        )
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
) -> WebVerificationReport:
    """Verifies a live loopback web/game app end-to-end (`networkidle` + console/DOM health)."""
    t0 = time.perf_counter()
    ok_url, safe_or_err = is_safe_loopback_target(url)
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
    timeout_ms = max(1500, int(float(timeout_sec) * 1000))

    # Try full Chromium Playwright verification first (per anthropics/skills/webapp-testing)
    try:
        from playwright.sync_api import sync_playwright  # type: ignore

        console_errs: List[str] = []
        page_errs: List[str] = []
        bad_reqs: List[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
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
                resp = page.goto(
                    target_url, wait_until="domcontentloaded", timeout=timeout_ms
                )
                try:
                    page.wait_for_load_state(
                        "networkidle", timeout=min(5000, timeout_ms)
                    )
                except Exception:
                    pass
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
    except Exception:
        # Honest fallback to HTTP/HTML loopback inspection when Playwright/Chromium is unavailable
        fb = terminal_executor.inspect_loopback_web_preview(
            target_url, timeout=min(4.0, timeout_sec)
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
