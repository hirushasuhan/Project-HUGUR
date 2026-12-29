"""Automated static and live Chromium accessibility tests for inline multi-model compare cards.

Verifies:
1. Narrow-viewport (320px) reflow for 3-model `.compare-columns-grid.is-multi-scroll`
   cards has zero horizontal overflow and wraps header/action buttons without clipping
   (WCAG 2.2 SC 1.4.10 / C31 / C32), while desktop (>= 1280px) preserves multi-column
   horizontal layout.
2. `.compare-columns-scroll` exposes `a11y-scroll-region`, `tabindex="0"`, `role="region"`,
   and `aria-label="Model comparison columns"` so keyboard users can focus and scroll it
   (WCAG 2.2 SC 2.1.1 / G202 & SC 2.4.7).
3. `_applyCompareColumnUiState` preserves Stop button DOM node identity and keyboard focus
   across streaming `phase`/`token` updates and transfers focus to the first enabled button
   (such as `.compare-btn-retry`) when transitioning from active to settled states
   (WCAG 2.2 SC 2.4.3 / G59).
4. Compare columns, action buttons, tab pills, and view toggle expose programmatic names
   and pressed states (`aria-labelledby`, model-qualified `aria-label` starting with the
   visible label, and `aria-pressed`) across both 3-model and 2-model cards
   (WCAG 2.2 SC 4.1.2 / ARIA14 / ARIA16 / G108 & SC 2.5.3).
"""

from __future__ import annotations

import json
import re
import sys
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)

UI_DIR = REPO_ROOT / "desktop" / "ui"
APP_JS = UI_DIR / "app.js"
COMPONENTS_CSS = UI_DIR / "styles" / "components.css"
VIEWS_CSS = UI_DIR / "styles" / "views.css"


class _MockCompareBridgeHandler(SimpleHTTPRequestHandler):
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
            pass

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
            if path == "/api/history":
                self._send_json({"success": True, "conversations": []})
                return
            if path == "/api/settings":
                self._send_json({"success": True, "settings": {}})
                return
            if path == "/api/runtime/telemetry/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            self._send_json({"success": True})
            return
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


class TestCompareCardsA11yStatic(unittest.TestCase):
    """Static CSS specificity and JS contract checks for compare cards."""

    def test_mobile_media_query_overrides_multi_scroll_and_wraps_actions(self) -> None:
        css = COMPONENTS_CSS.read_text(encoding="utf-8")
        marker = "@media (max-width: 900px)"
        idx = css.rfind(marker)
        self.assertNotEqual(
            idx, -1, "Expected @media (max-width: 900px) block in components.css"
        )
        media_block = css[idx:]

        self.assertIn(".compare-columns-grid.is-multi-scroll", media_block)
        self.assertIn("grid-auto-flow: row;", media_block)
        self.assertIn("grid-template-columns: 1fr;", media_block)
        self.assertIn("grid-auto-columns: auto;", media_block)
        self.assertIn(".compare-col-header", media_block)
        self.assertIn(".compare-col-actions", media_block)
        self.assertIn("flex-wrap: wrap;", media_block)

    def test_a11y_scroll_region_focus_style_and_js_attributes_exist(self) -> None:
        views_css = "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted((UI_DIR / "styles" / "views").glob("*.css"))
        )
        self.assertIn(".a11y-scroll-region:focus-visible", views_css)

        js = read_all_ui_modules_source()
        self.assertIn("compare-columns-scroll a11y-scroll-region", js)
        self.assertIn('scrollWrap.setAttribute("role", "region")', js)
        self.assertIn(
            'scrollWrap.setAttribute("aria-label", "Model comparison columns")', js
        )
        self.assertIn("actionsEl.dataset.compareActionsMode", js)
        self.assertIn('colEl.setAttribute("aria-labelledby", modelHeadingId)', js)
        self.assertIsNotNone(
            re.search(
                r'setAttribute\("aria-pressed",\s*isSelected\s*\?\s*"true"\s*:\s*"false"\)',
                js,
            )
        )


class TestCompareCardsA11yBrowser(unittest.TestCase):
    """Live Chromium Playwright tests for compare card reflow, focus, and ARIA."""

    server: ThreadingHTTPServer
    port: int
    thread: threading.Thread
    pw: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw, cls.browser = start_playwright_chromium()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockCompareBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "server", None) is not None:
            cls.server.shutdown()
            cls.server.server_close()
        stop_playwright_chromium(
            getattr(cls, "pw", None), getattr(cls, "browser", None)
        )

    def _open_page(self, width: int = 1280, height: int = 800):
        context = self.browser.new_context(
            viewport={"width": width, "height": height},
            bypass_csp=True,
        )
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{self.port}/index.html", wait_until="load")
        page.wait_for_function(
            "typeof createCompareTurnCardElement === 'function'", timeout=15000
        )
        # Dismiss any first-run overlays and ensure messages list is visible for layout checks.
        page.evaluate(
            """() => {
              document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
              const welcome = document.getElementById('welcome-screen');
              if (welcome) welcome.style.display = 'none';
              const list = document.getElementById('messages-list');
              if (list) {
                list.style.display = 'flex';
                list.innerHTML = '';
              }
            }"""
        )
        return context, page

    def test_320px_reflow_and_1280px_desktop_scroll_region(self) -> None:
        context, page = self._open_page(width=320, height=640)
        try:
            metrics_320 = page.evaluate(
                """() => {
                  const list = document.getElementById('messages-list');
                  const card = createCompareTurnCardElement({
                    cardId: 'cmp-card-reflow-320',
                    compareGroupId: 'cmp_reflow_320',
                    userTurnId: 'u-1',
                    topicId: 't-1',
                    sessionId: 's-1',
                    prompt: 'Compare three models',
                    selectedTurnId: 'a-1',
                    columns: [
                      { model: 'qwen3.5:4b-instruct', turnId: 'a-1', status: 'completed', text: 'First model answer text.' },
                      { model: 'llama3.2:3b-instruct', turnId: 'a-2', status: 'completed', text: 'Second model answer text.' },
                      { model: 'gemma3:4b-instruct', turnId: 'a-3', status: 'completed', text: 'Third model answer text.' },
                    ],
                  });
                  list.appendChild(card);

                  const scrollWrap = card.querySelector('.compare-columns-scroll');
                  const grid = card.querySelector('.compare-columns-grid');
                  const gridStyle = getComputedStyle(grid);
                  const cols = Array.from(card.querySelectorAll('.compare-column'));
                  const colRects = cols.map((c) => {
                    const r = c.getBoundingClientRect();
                    const header = c.querySelector('.compare-col-header');
                    const actions = c.querySelector('.compare-col-actions');
                    const btns = Array.from(c.querySelectorAll('.compare-col-btn')).map((b) => {
                      const br = b.getBoundingClientRect();
                      return { text: b.textContent, left: br.left, right: br.right, width: br.width };
                    });
                    return {
                      left: r.left,
                      right: r.right,
                      top: r.top,
                      bottom: r.bottom,
                      headerWrap: getComputedStyle(header).flexWrap,
                      headerOverflow: header.scrollWidth - header.clientWidth,
                      actionsWrap: getComputedStyle(actions).flexWrap,
                      actionsOverflow: actions.scrollWidth - actions.clientWidth,
                      btns,
                    };
                  });
                  return {
                    isMultiScroll: grid.classList.contains('is-multi-scroll'),
                    gridAutoFlow: gridStyle.gridAutoFlow,
                    scrollWidth: scrollWrap.scrollWidth,
                    clientWidth: scrollWrap.clientWidth,
                    colRects,
                  };
                }"""
            )

            self.assertTrue(metrics_320["isMultiScroll"])
            self.assertEqual(metrics_320["gridAutoFlow"], "row")
            self.assertLessEqual(
                metrics_320["scrollWidth"],
                metrics_320["clientWidth"] + 1,
                f"Expected no horizontal scroll overflow at 320px: {metrics_320}",
            )
            self.assertEqual(len(metrics_320["colRects"]), 3)
            for idx, col in enumerate(metrics_320["colRects"]):
                self.assertEqual(col["headerWrap"], "wrap")
                self.assertEqual(col["actionsWrap"], "wrap")
                self.assertLessEqual(
                    col["headerOverflow"], 1, f"Column {idx} header overflowed"
                )
                self.assertLessEqual(
                    col["actionsOverflow"], 1, f"Column {idx} actions overflowed"
                )
                for btn in col["btns"]:
                    self.assertGreater(btn["width"], 0)
                    self.assertLessEqual(
                        btn["right"],
                        col["right"] + 1,
                        f"Button {btn} clipped past column right {col['right']}",
                    )
                    self.assertLessEqual(
                        btn["right"],
                        321,
                        f"Button {btn} clipped past 320px viewport",
                    )
            # Columns should stack vertically at 320px
            self.assertGreaterEqual(
                metrics_320["colRects"][1]["top"],
                metrics_320["colRects"][0]["bottom"] - 1,
            )

            # Negative control: desktop 1280x800 preserves multi-column horizontal scroll layout
            page.set_viewport_size({"width": 1280, "height": 800})
            metrics_1280 = page.evaluate(
                """() => {
                  const card = document.getElementById('cmp-card-reflow-320');
                  const scrollWrap = card.querySelector('.compare-columns-scroll');
                  const grid = card.querySelector('.compare-columns-grid');
                  scrollWrap.focus();
                  return {
                    gridAutoFlow: getComputedStyle(grid).gridAutoFlow,
                    hasA11yClass: scrollWrap.classList.contains('a11y-scroll-region'),
                    tabIndex: scrollWrap.tabIndex,
                    role: scrollWrap.getAttribute('role'),
                    ariaLabel: scrollWrap.getAttribute('aria-label'),
                    focused: document.activeElement === scrollWrap,
                  };
                }"""
            )
            self.assertEqual(metrics_1280["gridAutoFlow"], "column")
            self.assertTrue(metrics_1280["hasA11yClass"])
            self.assertEqual(metrics_1280["tabIndex"], 0)
            self.assertEqual(metrics_1280["role"], "region")
            self.assertEqual(metrics_1280["ariaLabel"], "Model comparison columns")
            self.assertTrue(metrics_1280["focused"])
        finally:
            context.close()

    def test_streaming_preserves_stop_button_node_and_focus_transitions(self) -> None:
        context, page = self._open_page(width=1280, height=800)
        try:
            result = page.evaluate(
                """() => {
                  const list = document.getElementById('messages-list');
                  const card = createCompareTurnCardElement({
                    cardId: 'cmp-card-focus-stream',
                    compareGroupId: 'cmp_focus_stream',
                    userTurnId: 'u-focus',
                    topicId: 't-focus',
                    sessionId: 's-focus',
                    prompt: 'Stream test',
                    columns: [
                      { model: 'qwen3.5:4b', taskId: 'task-0', status: 'queued', phase: 'Queued (VRAM)' },
                      { model: 'llama3.2:3b', taskId: 'task-1', status: 'running', phase: 'Generating...' },
                    ],
                  });
                  list.appendChild(card);

                  const col0 = card._compareState.columns[0];
                  const col0El = card.querySelector('.compare-column[data-col-index="0"]');
                  const stopBtnInitial = col0El.querySelector('.compare-btn-stop');
                  stopBtnInitial.focus();

                  // Tick 1: phase transition queued -> running
                  col0.status = 'running';
                  col0.phase = 'Generating...';
                  _applyCompareColumnUiState(card, 0);
                  const sameNodeAfterPhase = col0El.querySelector('.compare-btn-stop') === stopBtnInitial;
                  const focusKeptAfterPhase = document.activeElement === stopBtnInitial;

                  // Tick 2 & 3: multiple streaming tokens
                  col0.text = 'Hello';
                  _applyCompareColumnUiState(card, 0);
                  col0.text += ' world';
                  _applyCompareColumnUiState(card, 0);
                  const sameNodeAfterTokens = col0El.querySelector('.compare-btn-stop') === stopBtnInitial;
                  const focusKeptAfterTokens = document.activeElement === stopBtnInitial;

                  // Transition active -> aborted (Continue button is disabled; Retry must receive focus)
                  col0.status = 'aborted';
                  _applyCompareColumnUiState(card, 0);
                  const activeAfterAbortClass = document.activeElement ? document.activeElement.className : '';
                  const activeAfterAbortInCol0 = col0El.contains(document.activeElement);
                  const activeAfterAbortDisabled = Boolean(document.activeElement && document.activeElement.disabled);
                  const activeAfterAbortTag = document.activeElement ? document.activeElement.tagName : '';

                  // Transition settled -> active (e.g. user retries while Retry has focus)
                  col0.status = 'running';
                  col0.text = '';
                  _applyCompareColumnUiState(card, 0);
                  const activeAfterRetryClass = document.activeElement ? document.activeElement.className : '';
                  const activeAfterRetryInCol0 = col0El.contains(document.activeElement);

                  // Transition active -> completed
                  col0.status = 'completed';
                  col0.turnId = 'turn-0';
                  col0.text = 'Final completed answer';
                  _applyCompareColumnUiState(card, 0);
                  const activeAfterDoneClass = document.activeElement ? document.activeElement.className : '';
                  const activeAfterDoneInCol0 = col0El.contains(document.activeElement);
                  const activeAfterDoneTag = document.activeElement ? document.activeElement.tagName : '';

                  return {
                    sameNodeAfterPhase,
                    focusKeptAfterPhase,
                    sameNodeAfterTokens,
                    focusKeptAfterTokens,
                    activeAfterAbortClass,
                    activeAfterAbortInCol0,
                    activeAfterAbortDisabled,
                    activeAfterAbortTag,
                    activeAfterRetryClass,
                    activeAfterRetryInCol0,
                    activeAfterDoneClass,
                    activeAfterDoneInCol0,
                    activeAfterDoneTag,
                  };
                }"""
            )

            self.assertTrue(result["sameNodeAfterPhase"])
            self.assertTrue(result["focusKeptAfterPhase"])
            self.assertTrue(result["sameNodeAfterTokens"])
            self.assertTrue(result["focusKeptAfterTokens"])

            self.assertIn("compare-btn-retry", result["activeAfterAbortClass"])
            self.assertTrue(result["activeAfterAbortInCol0"])
            self.assertFalse(result["activeAfterAbortDisabled"])
            self.assertNotEqual(result["activeAfterAbortTag"], "BODY")

            self.assertIn("compare-btn-stop", result["activeAfterRetryClass"])
            self.assertTrue(result["activeAfterRetryInCol0"])

            self.assertIn("compare-btn-retry", result["activeAfterDoneClass"])
            self.assertTrue(result["activeAfterDoneInCol0"])
            self.assertNotEqual(result["activeAfterDoneTag"], "BODY")
        finally:
            context.close()

    def test_programmatic_names_aria_labelledby_and_pressed_states(self) -> None:
        context, page = self._open_page(width=1280, height=800)
        try:
            result = page.evaluate(
                """() => {
                  const list = document.getElementById('messages-list');
                  const xssModel = 'qwen3.5:4b<img src=x onerror=window.__xss=1>';
                  const card3 = createCompareTurnCardElement({
                    cardId: 'cmp-card-aria-3',
                    compareGroupId: 'cmp_aria_3',
                    userTurnId: 'u-aria-3',
                    topicId: 't-aria-3',
                    sessionId: 's-aria-3',
                    prompt: 'ARIA test 3 models',
                    selectedTurnId: 'a-0',
                    columns: [
                      { model: xssModel, turnId: 'a-0', status: 'completed', text: 'Answer 0' },
                      { model: 'llama3.2:3b', turnId: 'a-1', status: 'completed', text: 'Answer 1' },
                      { model: 'gemma3:4b', taskId: 'task-2', status: 'running', phase: 'Generating...' },
                    ],
                  });
                  list.appendChild(card3);

                  const cols = Array.from(card3.querySelectorAll('.compare-column'));
                  const colChecks = cols.map((colEl) => {
                    const labelledBy = colEl.getAttribute('aria-labelledby');
                    const modelEl = labelledBy ? document.getElementById(labelledBy) : null;
                    return {
                      labelledBy,
                      hasModelEl: Boolean(modelEl),
                      modelText: modelEl ? modelEl.textContent : '',
                      injectedImgCount: modelEl ? modelEl.querySelectorAll('img').length : -1,
                    };
                  });

                  const retry0 = cols[0].querySelector('.compare-btn-retry');
                  const copy0 = cols[0].querySelector('.compare-btn-copy');
                  const cont0 = cols[0].querySelector('.compare-btn-continue');
                  const cont1 = cols[1].querySelector('.compare-btn-continue');
                  const stop2 = cols[2].querySelector('.compare-btn-stop');

                  const initialContPressed = [
                    cont0.getAttribute('aria-pressed'),
                    cont1.getAttribute('aria-pressed'),
                  ];

                  // Simulate selecting column 1 as winner
                  card3._compareState.selectedTurnId = 'a-1';
                  card3._compareState.columns.forEach((_, idx) => _applyCompareColumnUiState(card3, idx));
                  const afterSelectContPressed = [
                    cont0.getAttribute('aria-pressed'),
                    cont1.getAttribute('aria-pressed'),
                  ];

                  // Check tab pills and viewToggleBtn aria-pressed
                  const pills = Array.from(card3.querySelectorAll('.compare-tab-pill'));
                  const initialPillPressed = pills.map((p) => p.getAttribute('aria-pressed'));
                  pills[1].click();
                  const afterPillClickPressed = pills.map((p) => p.getAttribute('aria-pressed'));

                  const toggleBtn = card3.querySelector('.compare-view-toggle-btn');
                  const toggleInitial = toggleBtn.getAttribute('aria-pressed');
                  toggleBtn.click();
                  const toggleAfterOn = toggleBtn.getAttribute('aria-pressed');
                  toggleBtn.click();
                  const toggleAfterOff = toggleBtn.getAttribute('aria-pressed');

                  // Edge case: 2-model card where toolbar is hidden
                  const card2 = createCompareTurnCardElement({
                    cardId: 'cmp-card-aria-2',
                    compareGroupId: 'cmp_aria_2',
                    userTurnId: 'u-aria-2',
                    topicId: 't-aria-2',
                    sessionId: 's-aria-2',
                    prompt: 'ARIA test 2 models',
                    selectedTurnId: 'b-0',
                    columns: [
                      { model: 'qwen3.5:4b', turnId: 'b-0', status: 'completed', text: 'Two A' },
                      { model: 'llama3.2:3b', turnId: 'b-1', status: 'completed', text: 'Two B' },
                    ],
                  });
                  list.appendChild(card2);
                  const toolbar2Display = card2.querySelector('.compare-toolbar').style.display;
                  const card2Cols = Array.from(card2.querySelectorAll('.compare-column'));
                  const card2Labels = card2Cols.map((c) => {
                    const id = c.getAttribute('aria-labelledby');
                    const m = id ? document.getElementById(id) : null;
                    return { id, text: m ? m.textContent : '' };
                  });
                  const card2Pressed = card2Cols.map((c) =>
                    c.querySelector('.compare-btn-continue').getAttribute('aria-pressed')
                  );

                  return {
                    xssTriggered: Boolean(window.__xss),
                    colChecks,
                    labels: {
                      retry0: { visible: retry0.textContent, aria: retry0.getAttribute('aria-label') },
                      copy0: { visible: copy0.textContent, aria: copy0.getAttribute('aria-label') },
                      cont0: { visible: cont0.textContent, aria: cont0.getAttribute('aria-label') },
                      stop2: { visible: stop2.textContent, aria: stop2.getAttribute('aria-label') },
                    },
                    initialContPressed,
                    afterSelectContPressed,
                    initialPillPressed,
                    afterPillClickPressed,
                    toggleInitial,
                    toggleAfterOn,
                    toggleAfterOff,
                    toolbar2Display,
                    card2Labels,
                    card2Pressed,
                  };
                }"""
            )

            self.assertFalse(result["xssTriggered"])
            ids = [c["labelledBy"] for c in result["colChecks"]]
            self.assertEqual(
                len(set(ids)),
                3,
                "Each column must have a unique aria-labelledby target id",
            )
            for c in result["colChecks"]:
                self.assertTrue(c["hasModelEl"])
                self.assertEqual(c["injectedImgCount"], 0)
            self.assertEqual(result["colChecks"][1]["modelText"], "llama3.2:3b")
            self.assertEqual(result["colChecks"][2]["modelText"], "gemma3:4b")

            # Visible label must appear at the start of each accessible name (WCAG 2.5.3 / ARIA14)
            for key, info in result["labels"].items():
                self.assertTrue(
                    info["aria"].startswith(info["visible"]),
                    f"{key} aria-label {info['aria']!r} must start with visible label {info['visible']!r}",
                )
            self.assertIn("gemma3:4b", result["labels"]["stop2"]["aria"])
            self.assertIn("qwen3.5:4b", result["labels"]["retry0"]["aria"])
            self.assertIn("qwen3.5:4b", result["labels"]["copy0"]["aria"])
            self.assertIn("qwen3.5:4b", result["labels"]["cont0"]["aria"])

            self.assertEqual(result["initialContPressed"], ["true", "false"])
            self.assertEqual(result["afterSelectContPressed"], ["false", "true"])
            self.assertEqual(result["initialPillPressed"], ["true", "false", "false"])
            self.assertEqual(
                result["afterPillClickPressed"], ["false", "true", "false"]
            )
            self.assertEqual(result["toggleInitial"], "false")
            self.assertEqual(result["toggleAfterOn"], "true")
            self.assertEqual(result["toggleAfterOff"], "false")

            self.assertEqual(result["toolbar2Display"], "none")
            self.assertEqual(
                [x["text"] for x in result["card2Labels"]],
                ["qwen3.5:4b", "llama3.2:3b"],
            )
            self.assertEqual(result["card2Pressed"], ["true", "false"])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
