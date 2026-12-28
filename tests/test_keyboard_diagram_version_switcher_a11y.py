"""Live Chromium Playwright accessibility regression tests for:

1. KaTeX equation copy controls (WCAG 2.2 SC 2.1.1):
   - Display and inline KaTeX wrappers expose `role="button"`, `tabindex="0"`,
     `data-action="copy-latex"`, and an explicit `aria-label`.
   - Delegated `keydown` handling triggers clipboard copy on `Enter` and
     `Space` (calling `preventDefault()` on `Space` to prevent scrolling),
     while preserving mouse `click` copying and ignoring non-activation or
     modified keys (`a`, `Escape`, `Tab`, `Ctrl+Enter`).
2. Hydrated Mermaid SVG accessible names (WCAG 2.2 SC 1.1.1):
   - Hydrated Mermaid SVGs receive a `<title>` element and `aria-label`
     derived from `accTitle`, `aria-roledescription`, or the diagram keyword
     (falling back to `"Mermaid diagram"`).
   - Existing `<title>` / `aria-label` attributes from `accTitle` are
     preserved without overwriting.
   - Untrusted HTML in `accTitle` is inserted via `textContent` / attributes
     only (XSS negative control).
   - Existing Mermaid zoom and source/diagram view toggles remain functional.
3. Response version switcher focus & live-region status (WCAG 2.2 SC 2.4.3 & 4.1.3):
   - Switching versions via `.btn-version-prev` or `.btn-version-next` restores
     focus to the matching button when enabled, or falls back to the enabled
     sibling button when reaching the first/last version disables the trigger.
   - `#hugur-a11y-live-polite` (`role="status"`, `aria-live="polite"`)
     announces `Showing version <n> of <total>` without moving focus.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves `desktop/ui` static files and mocks `/api/*` endpoints."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                self._send_json({"status": "ok", "ready": True})
                return
            if path == "/api/system/preflight":
                self._send_json({"success": True, "all_ready": True, "checks": []})
                return
            if path == "/api/models":
                self._send_json({"success": True, "models": [], "installed": []})
                return
            if path == "/api/cloud/models":
                self._send_json({"success": True, "models": [], "providers": {}})
                return
            self._send_json({"success": True, "data": {}})
            return
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


class TestKeyboardDiagramVersionSwitcherA11y(unittest.TestCase):
    """Live headless Chromium regression suite for assistant message a11y."""

    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str
    pw: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw, cls.browser = start_playwright_chromium()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}/index.html"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "server", None) is not None:
            cls.server.shutdown()
            cls.server.server_close()
        if getattr(cls, "server_thread", None) is not None:
            cls.server_thread.join(timeout=5)
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )

    def _open_studio_page(self) -> tuple[Any, Any]:
        context = self.browser.new_context(
            viewport={"width": 1280, "height": 840},
            bypass_csp=True,
        )
        page = context.new_page()
        page.goto(self.base_url, wait_until="load", timeout=30000)
        page.wait_for_function(
            "() => typeof window.HugurMarkdownCore !== 'undefined' "
            "&& typeof window.HugurRichRender !== 'undefined' "
            "&& typeof window.HugurA11y !== 'undefined' "
            "&& typeof renderAssistantSessionRecord === 'function'",
            timeout=15000,
        )
        # Dismiss any first-run overlays so interactive controls are unobstructed.
        page.evaluate(
            """() => {
                document.querySelectorAll('[inert]').forEach((el) => { el.inert = false; });
                const startup = document.getElementById('startup-resource-overlay');
                if (startup) startup.classList.add('hidden');
                const ob = document.getElementById('onboarding-modal');
                if (ob) ob.classList.add('hidden');
            }"""
        )
        return context, page

    def test_katex_copy_controls_keyboard_activation_and_aria_label(self) -> None:
        """WCAG 2.2 SC 2.1.1: KaTeX copy controls activate on Enter/Space and expose aria-label."""
        context, page = self._open_studio_page()
        try:
            result = page.evaluate(
                """async () => {
                    const copied = [];
                    const origClipboard = navigator.clipboard;
                    Object.defineProperty(navigator, 'clipboard', {
                        configurable: true,
                        value: {
                            writeText: (txt) => {
                                copied.push(String(txt));
                                return Promise.resolve();
                            },
                        },
                    });

                    const flushMicrotasks = async () => {
                        await Promise.resolve();
                        await Promise.resolve();
                    };

                    const host = document.createElement('div');
                    host.id = 'test-katex-host';
                    host.innerHTML = window.HugurMarkdownCore.formatMarkdown(
                        'Inline equation $E = mc^2$ and display:\\n\\n$$\\\\int_0^1 x^2 \\\\, dx = \\\\frac{1}{3}$$'
                    );
                    document.body.appendChild(host);

                    const inlineEl = host.querySelector('.hugur-math-inline');
                    const displayEl = host.querySelector('.hugur-math-display');
                    if (!inlineEl || !displayEl) {
                        return { missing: true, html: host.innerHTML };
                    }

                    const dispatchKey = (target, key, extra = {}) => {
                        const ev = new KeyboardEvent('keydown', {
                            key,
                            bubbles: true,
                            cancelable: true,
                            ...extra,
                        });
                        target.dispatchEvent(ev);
                        return ev.defaultPrevented;
                    };

                    // 1. Enter on inline math
                    inlineEl.focus();
                    const enterInlinePrevented = dispatchKey(inlineEl, 'Enter');
                    await flushMicrotasks();
                    const afterInlineEnter = [...copied];

                    // 2. Space on display math (must call preventDefault to stop scroll)
                    displayEl.focus();
                    const spaceDisplayPrevented = dispatchKey(displayEl, ' ');
                    await flushMicrotasks();
                    const afterDisplaySpace = [...copied];

                    // 3. Space on inline math (must call preventDefault)
                    inlineEl.focus();
                    const spaceInlinePrevented = dispatchKey(inlineEl, ' ');
                    await flushMicrotasks();
                    const afterInlineSpace = [...copied];

                    // 4. Mouse click still works
                    displayEl.click();
                    await flushMicrotasks();
                    const afterDisplayClick = [...copied];

                    // 5. Negative controls: non-activation keys and modified Enter must NOT copy
                    const countBeforeNeg = copied.length;
                    dispatchKey(inlineEl, 'a');
                    dispatchKey(inlineEl, 'Escape');
                    dispatchKey(inlineEl, 'Tab');
                    dispatchKey(inlineEl, 'Enter', { ctrlKey: true });
                    dispatchKey(displayEl, ' ', { altKey: true });
                    await flushMicrotasks();
                    const countAfterNeg = copied.length;

                    // Negative control: unrelated button-like element without copy-latex
                    const otherEl = document.createElement('span');
                    otherEl.setAttribute('tabindex', '0');
                    otherEl.textContent = 'Not math';
                    host.appendChild(otherEl);
                    otherEl.focus();
                    const otherSpacePrevented = dispatchKey(otherEl, ' ');
                    await flushMicrotasks();
                    const countAfterOther = copied.length;

                    host.remove();
                    if (origClipboard !== undefined) {
                        Object.defineProperty(navigator, 'clipboard', {
                            configurable: true,
                            value: origClipboard,
                        });
                    }

                    return {
                        missing: false,
                        inlineRole: inlineEl.getAttribute('role'),
                        inlineTabindex: inlineEl.getAttribute('tabindex'),
                        inlineAriaLabel: inlineEl.getAttribute('aria-label'),
                        inlineAriaLabel: inlineEl.getAttribute('aria-label'),
                        inlineAriaDescribedBy: inlineEl.getAttribute('aria-describedby'),
                        displayRole: displayEl.getAttribute('role'),
                        displayTabindex: displayEl.getAttribute('tabindex'),
                        displayAriaLabel: displayEl.getAttribute('aria-label'),
                        displayAriaDescribedBy: displayEl.getAttribute('aria-describedby'),
                        enterInlinePrevented,
                        spaceDisplayPrevented,
                        spaceInlinePrevented,
                        otherSpacePrevented,
                        afterInlineEnter,
                        afterDisplaySpace,
                        afterInlineSpace,
                        afterDisplayClick,
                        countBeforeNeg,
                        countAfterNeg,
                        countAfterOther,
                    };
                }"""
            )
            self.assertFalse(result.get("missing"), f"KaTeX failed to render: {result}")
            self.assertEqual(result["inlineRole"], "button")
            self.assertEqual(result["inlineTabindex"], "0")
            self.assertTrue(
                bool((result["inlineAriaLabel"] or "").strip())
                or result["inlineAriaDescribedBy"] == "hugur-math-copy-hint",
                "Inline KaTeX span must expose aria-label or aria-describedby='hugur-math-copy-hint'",
            )
            self.assertEqual(result["displayRole"], "button")
            self.assertEqual(result["displayTabindex"], "0")
            self.assertTrue(
                bool((result["displayAriaLabel"] or "").strip())
                or result["displayAriaDescribedBy"] == "hugur-math-copy-hint",
                "Display KaTeX div must expose aria-label or aria-describedby='hugur-math-copy-hint'",
            )
            self.assertEqual(result["afterInlineEnter"], ["E = mc^2"])
            self.assertTrue(
                result["spaceDisplayPrevented"],
                "Space on display KaTeX control must call preventDefault()",
            )
            self.assertTrue(
                result["spaceInlinePrevented"],
                "Space on inline KaTeX control must call preventDefault()",
            )
            self.assertEqual(len(result["afterDisplaySpace"]), 2)
            self.assertIn("\\int_0^1", result["afterDisplaySpace"][1])
            self.assertEqual(len(result["afterInlineSpace"]), 3)
            self.assertEqual(result["afterInlineSpace"][2], "E = mc^2")
            self.assertEqual(len(result["afterDisplayClick"]), 4)
            # Negative controls
            self.assertEqual(result["countAfterNeg"], result["countBeforeNeg"])
            self.assertFalse(result["otherSpacePrevented"])
            self.assertEqual(result["countAfterOther"], result["countBeforeNeg"])
        finally:
            context.close()

    def test_mermaid_svg_accessible_names_and_preservation(self) -> None:
        """WCAG 2.2 SC 1.1.1: Hydrated Mermaid SVGs gain <title> and aria-label without overwriting accTitle."""
        context, page = self._open_studio_page()
        try:
            result = page.evaluate(
                """async () => {
                    const host = document.createElement('div');
                    host.id = 'test-mermaid-host';
                    host.innerHTML = [
                        window.HugurMarkdownCore.formatMarkdown(
                            '```mermaid\\nflowchart TD\\n  A[Start] --> B[End]\\n```'
                        ),
                        window.HugurMarkdownCore.formatMarkdown(
                            '```mermaid\\nflowchart LR\\n  accTitle: Payment Settlement Flow\\n  A[Order] --> B[Settled]\\n```'
                        ),
                        window.HugurMarkdownCore.formatMarkdown(
                            '```mermaid\\nsequenceDiagram\\n  Alice->>Bob: Hello\\n```'
                        ),
                    ].join('\\n');
                    document.body.appendChild(host);

                    const waitForHydrated = async (container, timeoutMs = 8000) => {
                        const deadline = Date.now() + timeoutMs;
                        while (Date.now() < deadline) {
                            const items = Array.from(container.querySelectorAll('.mermaid-block-wrapper'));
                            if (items.length > 0 && items.every((w) => w.getAttribute('data-mermaid-rendered') === 'true' || w.getAttribute('data-mermaid-rendered') === 'error')) {
                                return;
                            }
                            await new Promise((r) => setTimeout(r, 25));
                        }
                    };

                    window.HugurRichRender.hydrateContainer(host);
                    await waitForHydrated(host);

                    const wrappers = Array.from(host.querySelectorAll('.mermaid-block-wrapper'));
                    const inspectWrapper = (w) => {
                        const svg = w.querySelector('.mermaid-render-target svg');
                        const titleEl = svg ? svg.querySelector('title') : null;
                        return {
                            rendered: w.getAttribute('data-mermaid-rendered'),
                            hasSvg: Boolean(svg),
                            ariaLabel: svg ? svg.getAttribute('aria-label') : null,
                            titleText: titleEl ? (titleEl.textContent || '').trim() : null,
                            titleCount: svg ? svg.querySelectorAll('title').length : 0,
                        };
                    };

                    const flowchartInfo = inspectWrapper(wrappers[0]);
                    const accTitleInfo = inspectWrapper(wrappers[1]);
                    const sequenceInfo = inspectWrapper(wrappers[2]);

                    // Verify zoom and source-view toggles still work on hydrated Mermaid wrapper
                    const zoomInBtn = wrappers[0].querySelector("[data-action='mermaid-zoom-in']");
                    const sourceBtn = wrappers[0].querySelector("[data-action='mermaid-view-source']");
                    const diagramBtn = wrappers[0].querySelector("[data-action='mermaid-view-diagram']");
                    if (zoomInBtn) zoomInBtn.click();
                    const zoomAfterIn = wrappers[0].getAttribute('data-mermaid-zoom');
                    if (sourceBtn) sourceBtn.click();
                    const viewAfterSource = wrappers[0].getAttribute('data-mermaid-view');
                    if (diagramBtn) diagramBtn.click();
                    const viewAfterDiagram = wrappers[0].getAttribute('data-mermaid-view');

                    // Deterministic mock-Mermaid checks for:
                    // (a) pre-existing <title> and aria-label preservation
                    // (b) fallback to "Mermaid diagram"
                    // (c) XSS negative control in accTitle
                    const origMermaid = window.mermaid;
                    window.__mermaidXssFired = false;
                    window.mermaid = {
                        initialize: () => {},
                        render: async (id, src) => {
                            if (src.includes('PRESERVED')) {
                                return {
                                    svg: '<svg aria-label="Custom Preserved Label"><title>Custom Preserved Title</title><rect width="10" height="10"/></svg>',
                                };
                            }
                            if (src.includes('XSS_CASE')) {
                                return { svg: '<svg><rect width="10" height="10"/></svg>' };
                            }
                            return { svg: '<svg><rect width="10" height="10"/></svg>' };
                        },
                    };

                    const mockHost = document.createElement('div');
                    mockHost.innerHTML = [
                        window.HugurMarkdownCore.formatMarkdown('```mermaid\\n%% PRESERVED\\nflowchart TD\\n  A --> B\\n```'),
                        window.HugurMarkdownCore.formatMarkdown('```mermaid\\n12345\\n```'),
                        window.HugurMarkdownCore.formatMarkdown('```mermaid\\n%% XSS_CASE\\naccTitle: <img src=x onerror=window.__mermaidXssFired=true>\\nflowchart TD\\n  A --> B\\n```'),
                    ].join('\\n');
                    document.body.appendChild(mockHost);
                    window.HugurRichRender.hydrateContainer(mockHost);
                    await waitForHydrated(mockHost);
                    const mockWrappers = Array.from(mockHost.querySelectorAll('.mermaid-block-wrapper'));
                    const preservedInfo = inspectWrapper(mockWrappers[0]);
                    const fallbackInfo = inspectWrapper(mockWrappers[1]);
                    const xssSvg = mockWrappers[2].querySelector('.mermaid-render-target svg');
                    const xssInfo = {
                        ...inspectWrapper(mockWrappers[2]),
                        imgCount: xssSvg ? xssSvg.querySelectorAll('img').length : -1,
                        xssFired: Boolean(window.__mermaidXssFired),
                    };

                    window.mermaid = origMermaid;
                    host.remove();
                    mockHost.remove();

                    return {
                        flowchartInfo,
                        accTitleInfo,
                        sequenceInfo,
                        zoomAfterIn,
                        viewAfterSource,
                        viewAfterDiagram,
                        preservedInfo,
                        fallbackInfo,
                        xssInfo,
                    };
                }"""
            )

            self.assertEqual(result["flowchartInfo"]["rendered"], "true")
            self.assertTrue(result["flowchartInfo"]["hasSvg"])
            self.assertEqual(
                result["flowchartInfo"]["ariaLabel"], "Mermaid flowchart diagram"
            )
            self.assertEqual(
                result["flowchartInfo"]["titleText"], "Mermaid flowchart diagram"
            )
            self.assertGreaterEqual(result["flowchartInfo"]["titleCount"], 1)

            self.assertEqual(result["accTitleInfo"]["rendered"], "true")
            self.assertEqual(
                result["accTitleInfo"]["ariaLabel"], "Payment Settlement Flow"
            )
            self.assertEqual(
                result["accTitleInfo"]["titleText"], "Payment Settlement Flow"
            )

            self.assertEqual(result["sequenceInfo"]["rendered"], "true")
            self.assertEqual(
                result["sequenceInfo"]["ariaLabel"], "Mermaid sequence diagram"
            )
            self.assertEqual(
                result["sequenceInfo"]["titleText"], "Mermaid sequence diagram"
            )

            # Zoom and view toggles preserved
            self.assertEqual(result["zoomAfterIn"], "1.1")
            self.assertEqual(result["viewAfterSource"], "source")
            self.assertEqual(result["viewAfterDiagram"], "diagram")

            # Existing <title> and aria-label preserved without overwriting
            self.assertEqual(
                result["preservedInfo"]["ariaLabel"], "Custom Preserved Label"
            )
            self.assertEqual(
                result["preservedInfo"]["titleText"], "Custom Preserved Title"
            )
            self.assertEqual(result["preservedInfo"]["titleCount"], 1)

            # Unknown/numeric diagram falls back to "Mermaid diagram"
            self.assertEqual(result["fallbackInfo"]["ariaLabel"], "Mermaid diagram")
            self.assertEqual(result["fallbackInfo"]["titleText"], "Mermaid diagram")

            # XSS negative control: no <img> injected, no script executed
            self.assertEqual(result["xssInfo"]["imgCount"], 0)
            self.assertFalse(result["xssInfo"]["xssFired"])
        finally:
            context.close()

    def test_version_switcher_focus_restoration_and_live_announcement(self) -> None:
        """WCAG 2.2 SC 2.4.3 & 4.1.3: Version switch restores focus (with sibling fallback) and announces status."""
        context, page = self._open_studio_page()
        try:
            result = page.evaluate(
                """async () => {
                    const messagesList = document.getElementById('messages-list');
                    if (!messagesList) return { error: 'messages-list missing' };

                    const botMsgId = 'test-version-a11y-msg';
                    const existing = document.getElementById(botMsgId);
                    if (existing) existing.remove();

                    const msgEl = document.createElement('div');
                    msgEl.id = botMsgId;
                    msgEl.className = 'msg msg-assistant';
                    msgEl.setAttribute('tabindex', '-1');
                    msgEl.innerHTML = '<div class="msg-header"><span class="msg-time"></span></div><div class="msg-body"></div>';
                    messagesList.appendChild(msgEl);

                    const sessionMsgRef = {
                        id: botMsgId,
                        role: 'assistant',
                        userPrompt: 'Explain Euler identity',
                        activeVersionIndex: 2,
                        versions: [
                            { text: 'Version 1 answer: $e^{i\\\\pi} + 1 = 0$', timestamp: '10:01' },
                            { text: 'Version 2 answer: ```mermaid\\nflowchart LR\\n  A[v2] --> B[OK]\\n```', timestamp: '10:02' },
                            { text: 'Version 3 answer: $$E = mc^2$$', timestamp: '10:03' },
                        ],
                    };
                    syncRecordTopLevelFromVersion(sessionMsgRef, sessionMsgRef.versions[2]);
                    renderAssistantSessionRecord(botMsgId, sessionMsgRef, { preserveScroll: true });

                    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
                    const getFocusClass = () => {
                        const active = document.activeElement;
                        if (!active) return null;
                        if (active.classList.contains('btn-version-prev')) return 'btn-version-prev';
                        if (active.classList.contains('btn-version-next')) return 'btn-version-next';
                        return active.id || active.tagName;
                    };
                    const getPoliteText = () => {
                        const el = document.getElementById('hugur-a11y-live-polite');
                        return el ? (el.textContent || '').trim() : '';
                    };

                    // Step 1: v3 -> v2 (prev stays enabled -> focus stays on prev)
                    const prevBtn1 = document.getElementById(botMsgId).querySelector('.btn-version-prev');
                    prevBtn1.focus();
                    prevBtn1.click();
                    const focusAfter3to2 = getFocusClass();
                    const counterAfter3to2 = document.getElementById(botMsgId).querySelector('.version-counter').textContent.trim();
                    await wait(80);
                    const liveAfter3to2 = getPoliteText();

                    // Wait past default 400ms polite throttle before next click
                    await wait(420);

                    // Step 2: v2 -> v1 (prev becomes disabled -> focus falls back to enabled next)
                    const prevBtn2 = document.getElementById(botMsgId).querySelector('.btn-version-prev');
                    prevBtn2.click();
                    const focusAfter2to1 = getFocusClass();
                    const prevDisabledAtV1 = document.getElementById(botMsgId).querySelector('.btn-version-prev').disabled;
                    const nextDisabledAtV1 = document.getElementById(botMsgId).querySelector('.btn-version-next').disabled;
                    const counterAfter2to1 = document.getElementById(botMsgId).querySelector('.version-counter').textContent.trim();
                    await wait(80);
                    const liveAfter2to1 = getPoliteText();

                    await wait(420);

                    // Step 3: v1 -> v2 (next stays enabled -> focus stays on next)
                    const nextBtn1 = document.getElementById(botMsgId).querySelector('.btn-version-next');
                    nextBtn1.click();
                    const focusAfter1to2 = getFocusClass();
                    await wait(80);
                    const liveAfter1to2 = getPoliteText();

                    await wait(420);

                    // Step 4: v2 -> v3 (next becomes disabled -> focus falls back to enabled prev)
                    const nextBtn2 = document.getElementById(botMsgId).querySelector('.btn-version-next');
                    nextBtn2.click();
                    const focusAfter2to3 = getFocusClass();
                    const nextDisabledAtV3 = document.getElementById(botMsgId).querySelector('.btn-version-next').disabled;
                    await wait(80);
                    const liveAfter2to3 = getPoliteText();

                    const politeRegion = document.getElementById('hugur-a11y-live-polite');
                    const politeRole = politeRegion ? politeRegion.getAttribute('role') : null;
                    const politeAriaLive = politeRegion ? politeRegion.getAttribute('aria-live') : null;

                    return {
                        focusAfter3to2,
                        counterAfter3to2,
                        liveAfter3to2,
                        focusAfter2to1,
                        prevDisabledAtV1,
                        nextDisabledAtV1,
                        counterAfter2to1,
                        liveAfter2to1,
                        focusAfter1to2,
                        liveAfter1to2,
                        focusAfter2to3,
                        nextDisabledAtV3,
                        liveAfter2to3,
                        politeRole,
                        politeAriaLive,
                    };
                }"""
            )
            self.assertNotIn("error", result)
            self.assertEqual(result["politeRole"], "status")
            self.assertEqual(result["politeAriaLive"], "polite")

            self.assertEqual(result["counterAfter3to2"], "2 / 3")
            self.assertEqual(result["focusAfter3to2"], "btn-version-prev")
            self.assertEqual(result["liveAfter3to2"], "Showing version 2 of 3")

            self.assertEqual(result["counterAfter2to1"], "1 / 3")
            self.assertTrue(result["prevDisabledAtV1"])
            self.assertFalse(result["nextDisabledAtV1"])
            self.assertEqual(result["focusAfter2to1"], "btn-version-next")
            self.assertEqual(result["liveAfter2to1"], "Showing version 1 of 3")

            self.assertEqual(result["focusAfter1to2"], "btn-version-next")
            self.assertEqual(result["liveAfter1to2"], "Showing version 2 of 3")

            self.assertTrue(result["nextDisabledAtV3"])
            self.assertEqual(result["focusAfter2to3"], "btn-version-prev")
            self.assertEqual(result["liveAfter2to3"], "Showing version 3 of 3")

            screenshot_path = os.environ.get("HUGUR_A11Y_SCREENSHOT_PATH", "").strip()
            if screenshot_path:
                # Render a combined assistant message with KaTeX + Mermaid + version switcher for visual inspection
                page.evaluate(
                    """async () => {
                        const msg = document.getElementById('test-version-a11y-msg');
                        if (!msg) return;
                        const sessionMsgRef = {
                            id: 'test-version-a11y-msg',
                            role: 'assistant',
                            userPrompt: 'Show equation and diagram',
                            activeVersionIndex: 1,
                            versions: [
                                { text: 'Earlier draft', timestamp: '10:01' },
                                {
                                    text: 'Inline equation $E = mc^2$ and display:\\n\\n$$\\\\int_0^1 x^2 \\\\, dx = \\\\frac{1}{3}$$\\n\\n```mermaid\\nflowchart LR\\n  accTitle: Verification Flow\\n  A[KaTeX Keyboard] --> B[Mermaid Title]\\n  B --> C[Version Focus]\\n```',
                                    timestamp: '10:02',
                                },
                            ],
                        };
                        syncRecordTopLevelFromVersion(sessionMsgRef, sessionMsgRef.versions[1]);
                        renderAssistantSessionRecord('test-version-a11y-msg', sessionMsgRef, { preserveScroll: true });
                        window.HugurRichRender.hydrateContainer(msg);
                        const deadline = Date.now() + 5000;
                        while (Date.now() < deadline) {
                            const w = msg.querySelector('.mermaid-block-wrapper');
                            if (w && w.getAttribute('data-mermaid-rendered') === 'true') break;
                            await new Promise((r) => setTimeout(r, 25));
                        }
                        const prevBtn = msg.querySelector('.btn-version-prev');
                        if (prevBtn) prevBtn.focus();
                    }"""
                )
                page.locator("#test-version-a11y-msg").screenshot(path=screenshot_path)
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
