#!/usr/bin/env python3
"""Shared stdlib-only Playwright helper for HUGUR Desktop UI browser tests.

Centralizes:
- Dynamic ``HUGUR_REQUIRE_BROWSER_TESTS=1`` fail-closed enforcement.
- Canonical skip reason strings matching ``FULL_SUITE_ALLOWED_SKIPS`` in
  ``tools/ci_gate_runner.py`` when browser tests are optional (e.g., Windows CI
  or local runs without Playwright installed).
- Playwright-managed headless Chromium launch and safe teardown.
"""

from __future__ import annotations

import os
import unittest
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

REQUIRE_BROWSER_TESTS_ENV = "HUGUR_REQUIRE_BROWSER_TESTS"

# Canonical skip reasons allowlisted in tools/ci_gate_runner.py FULL_SUITE_ALLOWED_SKIPS.
PLAYWRIGHT_UNAVAILABLE_SKIP_REASON = "playwright is not installed in this environment"
CHROMIUM_UNAVAILABLE_SKIP_REASON = "Chromium unavailable for Playwright"
BROWSER_TESTS_DESKTOP_CI_SKIP_REASON = (
    "Playwright browser tests run in Desktop CI "
    "(set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail closed)"
)

DEFAULT_CHROMIUM_ARGS: tuple[str, ...] = ("--no-sandbox", "--disable-gpu")


def is_browser_tests_required() -> bool:
    """Return True when HUGUR_REQUIRE_BROWSER_TESTS=1 requires fail-closed browser runs."""
    return os.environ.get(REQUIRE_BROWSER_TESTS_ENV, "").strip() == "1"


def require_sync_playwright(
    *,
    skip_reason: str = PLAYWRIGHT_UNAVAILABLE_SKIP_REASON,
) -> Any:
    """Import and return ``playwright.sync_api.sync_playwright``.

    Fails closed with ``AssertionError`` when ``HUGUR_REQUIRE_BROWSER_TESTS=1``.
    Otherwise raises ``unittest.SkipTest`` with a canonical allowlisted reason.
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        if is_browser_tests_required():
            raise AssertionError(
                f"Playwright is required when {REQUIRE_BROWSER_TESTS_ENV}=1, "
                f"but playwright.sync_api could not be imported: {exc}"
            ) from exc
        raise unittest.SkipTest(skip_reason) from exc
    return sync_playwright


def launch_headless_chromium(
    playwright_instance: Any,
    *,
    args: Sequence[str] | None = None,
    **launch_kwargs: Any,
) -> Any:
    """Launch Playwright-managed headless Chromium with fail-closed error handling."""
    effective_args = list(DEFAULT_CHROMIUM_ARGS if args is None else args)
    kwargs: dict[str, Any] = {"headless": True, "args": effective_args}
    kwargs.update(launch_kwargs)
    try:
        return playwright_instance.chromium.launch(**kwargs)
    except Exception as exc:
        if is_browser_tests_required():
            raise AssertionError(
                f"Playwright Chromium failed to launch when "
                f"{REQUIRE_BROWSER_TESTS_ENV}=1: {exc}"
            ) from exc
        raise unittest.SkipTest(f"{CHROMIUM_UNAVAILABLE_SKIP_REASON}: {exc}") from exc


def start_playwright_chromium(
    *,
    args: Sequence[str] | None = None,
    skip_reason: str = PLAYWRIGHT_UNAVAILABLE_SKIP_REASON,
    **launch_kwargs: Any,
) -> tuple[Any, Any]:
    """Start Playwright and launch Playwright-managed headless Chromium.

    Returns ``(pw, browser)``. Cleans up ``pw`` if Chromium launch fails.
    """
    sync_playwright = require_sync_playwright(skip_reason=skip_reason)
    pw = sync_playwright().start()
    try:
        browser = launch_headless_chromium(pw, args=args, **launch_kwargs)
    except BaseException:
        try:
            pw.stop()
        except Exception:
            pass
        raise
    return pw, browser


def stop_playwright_chromium(pw: Any, browser: Any) -> None:
    """Safely close a Chromium browser and stop its Playwright instance."""
    if browser is not None:
        try:
            browser.close()
        except Exception:
            pass
    if pw is not None:
        try:
            pw.stop()
        except Exception:
            pass


@contextmanager
def managed_playwright_chromium(
    *,
    args: Sequence[str] | None = None,
    skip_reason: str = PLAYWRIGHT_UNAVAILABLE_SKIP_REASON,
    **launch_kwargs: Any,
) -> Iterator[Any]:
    """Context manager yielding a Playwright-managed headless Chromium browser."""
    pw, browser = start_playwright_chromium(
        args=args,
        skip_reason=skip_reason,
        **launch_kwargs,
    )
    try:
        yield browser
    finally:
        stop_playwright_chromium(pw, browser)
