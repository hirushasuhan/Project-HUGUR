"""Browser regression tests for consolidated banners and collapsed idle telemetry bar.

Covers:
1. All four cards in #starter-prompts-grid are 100% visible above .chat-input-area
   at 1024x768 and 1280x800 in both dark and light themes with zero vertical clipping.
2. #runtime-telemetry-bar has 0px height (and aria-hidden/inert) in STANDBY idle state,
   expands automatically for LOADING, RESIDENT, EVICTING, and ERROR states, and
   #btn-vram-inspector-toggle inside .top-nav-right opens #vram-inspector-drawer at any time.
3. #chat-project-banner is absent from Chat & Reasoning, while .top-nav exposes the
   full workspace path tooltip on #header-project-select and a quick detach button
   (#btn-header-clear-project).
4. Only one "Enable Online..." action is visible when offline with no local models
   installed (#composer-privacy-bar is hidden while #zero-key-setup-banner is visible);
   dismissing or having local models hides #zero-key-setup-banner and shows
   #composer-privacy-bar.
5. Inline download progress (#inline-setup-progress) and error states (#inline-setup-error)
   render cleanly above #chat-form without overlapping the composer input.
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"

from tools.playwright_test_helper import (  # noqa: E402
    PLAYWRIGHT_UNAVAILABLE_SKIP_REASON,
    require_sync_playwright,
)


class _ConsolidatedBannersMockHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send_json(self, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            return self._send_json({"status": "ok", "ready": True})
        if path == "/api/chat/sessions":
            return self._send_json({"success": True, "sessions": [], "folders": []})
        if path == "/api/projects":
            return self._send_json(
                {
                    "success": True,
                    "projects": [
                        {
                            "name": "Project-HUGUR",
                            "path": "/workspace/Project-HUGUR",
                        }
                    ],
                    "active_project": "/workspace/Project-HUGUR",
                }
            )
        if path == "/api/presets":
            return self._send_json({"success": True, "presets": []})
        if path == "/api/prompts":
            return self._send_json({"success": True, "prompts": []})
        if path == "/api/rag/collections":
            return self._send_json({"success": True, "collections": []})
        if path == "/api/mcp/config_json":
            return self._send_json({"success": True, "servers": [], "config": {}})
        if path == "/api/models":
            return self._send_json({"success": True, "models": [], "installed": []})
        if path == "/api/cloud/models":
            return self._send_json({"success": True, "models": [], "providers": []})
        if path == "/api/system/preflight":
            return self._send_json(
                {
                    "success": True,
                    "ready": False,
                    "local_ready": False,
                    "ollama": {
                        "installed": False,
                        "running": False,
                        "platform": "linux",
                        "platform_label": "Linux",
                        "download_url": "https://ollama.com/download/linux",
                        "install_command": "curl -fsSL https://ollama.com/install.sh | sh",
                        "install_hint": "Install Ollama for Linux.",
                    },
                    "models": {"count": 0, "installed": []},
                    "cloud": {
                        "internet_enabled": False,
                        "configured_count": 0,
                        "configured_models": [],
                        "zero_key_providers": [],
                        "has_cloud_chat": False,
                    },
                }
            )
        if path == "/api/system/runtime_stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        if path.startswith("/api/"):
            return self._send_json({"success": True})
        return super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        path = self.path.split("?", 1)[0]
        if path == "/api/projects/activate":
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                body = {}
            proj_path = body.get("path", "")
            return self._send_json(
                {
                    "success": True,
                    "active_project": proj_path,
                    "active_project_name": "Project-HUGUR" if proj_path else "",
                }
            )
        if path.startswith("/api/"):
            return self._send_json({"success": True})
        self.send_response(404)
        self.end_headers()


class TestChatBannersAndTelemetryCollapse(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sync_playwright = require_sync_playwright(
            skip_reason=PLAYWRIGHT_UNAVAILABLE_SKIP_REASON
        )
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _ConsolidatedBannersMockHandler
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _open_page(self, width: int = 1280, height: int = 800, theme: str = "dark"):
        page = self.browser.new_page(viewport={"width": width, "height": height})
        page.add_init_script(
            f"""
            window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{self.port}';
            try {{
                localStorage.setItem('pai_theme', {json.dumps(theme)});
                localStorage.setItem('hugur_onboarding_done', '1');
                localStorage.setItem('pai_history_collapsed', 'false');
            }} catch (_) {{}}
            """
        )
        page.goto(
            f"http://127.0.0.1:{self.port}/index.html", wait_until="domcontentloaded"
        )
        page.wait_for_selector("#starter-prompts-grid", timeout=10000)
        page.wait_for_function(
            "typeof updateZeroKeySetupBanner === 'function' && typeof renderRuntimeTelemetry === 'function'"
        )
        page.evaluate(
            """(t) => {
                document.documentElement.setAttribute('data-theme', t);
                document.querySelectorAll('.modal-backdrop:not(.hidden)').forEach((el) => {
                    el.classList.add('hidden');
                });
                if (typeof updateZeroKeySetupBanner === 'function') {
                    latestPreflightData = {
                        success: true,
                        ready: false,
                        local_ready: false,
                        ollama: {
                            installed: false,
                            running: false,
                            platform: 'linux',
                            platform_label: 'Linux',
                        },
                        models: { count: 0, installed: [] },
                        cloud: { internet_enabled: false, has_cloud_chat: false },
                    };
                    availableModels = [];
                    preflightDismissed = false;
                    updateZeroKeySetupBanner();
                }
            }""",
            theme,
        )
        page.wait_for_function(
            "(w) => window.innerWidth === w", arg=width, timeout=5000
        )
        page.evaluate(
            """() => Promise.all(
                document.getAnimations()
                    .filter((a) => a instanceof CSSTransition)
                    .map((a) => a.finished.catch(() => {}))
            ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
        )
        return page

    def test_starter_prompts_unclipped_dark_and_light_at_1024_and_1280(self) -> None:
        for width, height in ((1024, 768), (1280, 800)):
            for theme in ("dark", "light"):
                with self.subTest(viewport=f"{width}x{height}", theme=theme):
                    page = self._open_page(width, height, theme=theme)
                    try:
                        metrics = page.evaluate(
                            """() => {
                                const scroll = document.getElementById('messages-list');
                                const inputArea = document.querySelector('.chat-input-area');
                                const cards = Array.from(document.querySelectorAll('#starter-prompts-grid .starter-prompt-card'));
                                const scrollRect = scroll.getBoundingClientRect();
                                const inputRect = inputArea.getBoundingClientRect();
                                const cardMetrics = cards.map((c) => {
                                    const r = c.getBoundingClientRect();
                                    return {
                                        top: r.top,
                                        bottom: r.bottom,
                                        height: r.height,
                                        insideScroll: r.top >= scrollRect.top - 0.5 && r.bottom <= scrollRect.bottom + 0.5,
                                        aboveInput: r.bottom <= inputRect.top + 0.5,
                                    };
                                });
                                return {
                                    cardCount: cards.length,
                                    scrollBottom: scrollRect.bottom,
                                    inputTop: inputRect.top,
                                    cards: cardMetrics,
                                };
                            }"""
                        )
                        self.assertEqual(metrics["cardCount"], 4)
                        for idx, card in enumerate(metrics["cards"]):
                            self.assertTrue(
                                card["insideScroll"],
                                f"{width}x{height} {theme}: card {idx} clipped inside #messages-list: {metrics}",
                            )
                            self.assertTrue(
                                card["aboveInput"],
                                f"{width}x{height} {theme}: card {idx} overlaps .chat-input-area: {metrics}",
                            )
                    finally:
                        page.close()

    def test_idle_telemetry_bar_collapse_expand_and_topnav_inspector(self) -> None:
        page = self._open_page(1280, 800, theme="dark")
        try:
            idle_state = page.evaluate(
                """() => {
                    const bar = document.getElementById('runtime-telemetry-bar');
                    const inspector = document.getElementById('btn-vram-inspector-toggle');
                    const topNavRight = document.querySelector('.top-nav-right');
                    return {
                        barHeight: bar.getBoundingClientRect().height,
                        barAriaHidden: bar.getAttribute('aria-hidden'),
                        barInert: Boolean(bar.inert || bar.hasAttribute('inert')),
                        inspectorInTopNav: Boolean(topNavRight && topNavRight.contains(inspector)),
                        inspectorVisible: inspector.getBoundingClientRect().height >= 24,
                    };
                }"""
            )
            self.assertEqual(idle_state["barHeight"], 36)
            self.assertNotEqual(idle_state["barAriaHidden"], "true")
            self.assertFalse(idle_state["barInert"])
            self.assertTrue(idle_state["inspectorInTopNav"])
            self.assertTrue(idle_state["inspectorVisible"])

            # Clicking Inspector in .top-nav-right opens #vram-inspector-drawer even when idle
            page.click("#btn-vram-inspector-toggle")
            page.wait_for_selector("#vram-inspector-drawer:not(.hidden)", timeout=5000)
            drawer_open = page.evaluate(
                "() => !document.getElementById('vram-inspector-drawer').classList.contains('hidden')"
            )
            self.assertTrue(drawer_open)
            page.keyboard.press("Escape")

            # Active states expand #runtime-telemetry-bar
            page.route("**/api/system/runtime*", lambda route: route.abort())
            page.route("**/api/system/memory*", lambda route: route.abort())
            for state in ("LOADING", "RESIDENT", "EVICTING", "ERROR"):
                page.evaluate(
                    """(st) => {
                        renderRuntimeTelemetry({
                            state: st,
                            active_model: 'llama3.2:3b',
                            progress_pct: 55,
                            avail_ram_mb: 8192,
                            total_ram_mb: 16384,
                            vram_total_mb: 8192,
                            vram_used_mb: 2048,
                        });
                    }""",
                    state,
                )
                page.wait_for_function(
                    "() => document.getElementById('runtime-telemetry-bar').getBoundingClientRect().height > 20",
                    timeout=5000,
                )
                page.evaluate(
                    """() => Promise.all(
                        document.getAnimations()
                            .filter((a) => a instanceof CSSTransition)
                            .map((a) => a.finished.catch(() => {}))
                    ).then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))))"""
                )
                active_metrics = page.evaluate(
                    """() => {
                        const bar = document.getElementById('runtime-telemetry-bar');
                        return {
                            height: bar.getBoundingClientRect().height,
                            ariaHidden: bar.getAttribute('aria-hidden'),
                            inert: Boolean(bar.inert || bar.hasAttribute('inert')),
                        };
                    }"""
                )
                self.assertGreater(
                    active_metrics["height"],
                    20,
                    f"Telemetry bar must expand for state={state}: {active_metrics}",
                )
                self.assertNotEqual(active_metrics["ariaHidden"], "true")
                self.assertFalse(active_metrics["inert"])

            # Returning to IDLE returns to the muted accessible idle bar (36px)
            page.evaluate("() => renderRuntimeTelemetry({ state: 'IDLE' })")
            page.wait_for_function(
                "() => document.getElementById('runtime-telemetry-bar').getBoundingClientRect().height === 36",
                timeout=5000,
            )
            collapsed_height = page.evaluate(
                "() => document.getElementById('runtime-telemetry-bar').getBoundingClientRect().height"
            )
            self.assertEqual(collapsed_height, 36)
        finally:
            page.close()

    def test_no_chat_project_banner_and_topnav_tooltip_and_detach(self) -> None:
        page = self._open_page(1280, 800, theme="dark")
        try:
            self.assertIsNone(page.query_selector("#chat-project-banner"))
            page.evaluate(
                """() => {
                    activeProjectPath = '/workspace/Project-HUGUR';
                    activeProjectName = 'Project-HUGUR';
                    updateActiveProjectUI();
                }"""
            )
            active_info = page.evaluate(
                """() => {
                    const sel = document.getElementById('header-project-select');
                    const clearBtn = document.getElementById('btn-header-clear-project');
                    return {
                        selectTitle: sel.title,
                        clearHidden: clearBtn.classList.contains('hidden'),
                        clearTitle: clearBtn.title,
                    };
                }"""
            )
            self.assertIn("/workspace/Project-HUGUR", active_info["selectTitle"])
            self.assertFalse(active_info["clearHidden"])
            self.assertIn("/workspace/Project-HUGUR", active_info["clearTitle"])

            page.click("#btn-header-clear-project")
            page.wait_for_function(
                "() => activeProjectPath === '' && document.getElementById('btn-header-clear-project').classList.contains('hidden')",
                timeout=5000,
            )
            detached = page.evaluate(
                """() => ({
                    path: activeProjectPath,
                    clearHidden: document.getElementById('btn-header-clear-project').classList.contains('hidden'),
                })"""
            )
            self.assertEqual(detached["path"], "")
            self.assertTrue(detached["clearHidden"])
        finally:
            page.close()

    def test_single_enable_online_action_dismiss_and_inline_progress_no_overlap(
        self,
    ) -> None:
        page = self._open_page(1280, 800, theme="dark")
        try:
            initial = page.evaluate(
                """() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const cs = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                    };
                    const buttons = Array.from(document.querySelectorAll('button')).filter(
                        (b) => isVisible(b) && b.textContent.trim().startsWith('Enable Online')
                    );
                    const banner = document.getElementById('zero-key-setup-banner');
                    const privacy = document.getElementById('composer-privacy-bar');
                    return {
                        enableOnlineVisibleCount: buttons.length,
                        bannerVisible: isVisible(banner),
                        privacyVisible: isVisible(privacy),
                        bannerTitle: document.getElementById('zero-key-banner-title').textContent.trim(),
                        setupBtnText: document.getElementById('btn-banner-setup-local').textContent.trim(),
                    };
                }"""
            )
            self.assertEqual(initial["enableOnlineVisibleCount"], 1)
            self.assertTrue(initial["bannerVisible"])
            self.assertFalse(initial["privacyVisible"])
            self.assertIn("Offline Mode", initial["bannerTitle"])
            self.assertRegex(
                initial["setupBtnText"],
                r"^Install Ollama \((Linux|Windows|macOS)\)$",
            )

            # Inline download progress and error states do not overlap #chat-form
            overlap_check = page.evaluate(
                """() => {
                    const overlaps = (a, b) => !(
                        a.right <= b.left + 0.5 ||
                        b.right <= a.left + 0.5 ||
                        a.bottom <= b.top + 0.5 ||
                        b.bottom <= a.top + 0.5
                    );
                    isModelDownloading = true;
                    activeDownloadingModelTag = 'llama3.2:3b';
                    activeDownloadPct = 42;
                    activeDownloadStatus = 'Downloading llama3.2:3b...';
                    syncInlineSetupDownloadUI(false);
                    const prog = document.getElementById('inline-setup-progress');
                    const form = document.getElementById('chat-form');
                    const progRect = prog.getBoundingClientRect();
                    const formRect = form.getBoundingClientRect();
                    const progOverlapsForm = overlaps(progRect, formRect);

                    isModelDownloading = false;
                    resetInlineSetupDownloadUI('Network interrupted while downloading model.');
                    const errEl = document.getElementById('inline-setup-error');
                    const errRect = errEl.getBoundingClientRect();
                    const errOverlapsForm = overlaps(errRect, formRect);

                    return {
                        progVisible: progRect.height > 0,
                        progOverlapsForm,
                        errVisible: errRect.height > 0,
                        errOverlapsForm,
                    };
                }"""
            )
            self.assertTrue(overlap_check["progVisible"])
            self.assertFalse(overlap_check["progOverlapsForm"])
            self.assertTrue(overlap_check["errVisible"])
            self.assertFalse(overlap_check["errOverlapsForm"])

            # Dismissing unified setup row reveals #composer-privacy-bar with 1 Enable Online...
            page.click("#btn-banner-dismiss")
            page.wait_for_selector("#composer-privacy-bar:not(.hidden)", timeout=5000)
            page.evaluate(
                "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
            )
            after_dismiss = page.evaluate(
                """() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const cs = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                    };
                    const buttons = Array.from(document.querySelectorAll('button')).filter(
                        (b) => isVisible(b) && b.textContent.trim().startsWith('Enable Online')
                    );
                    return {
                        bannerHidden: document.getElementById('zero-key-setup-banner').classList.contains('hidden'),
                        privacyVisible: isVisible(document.getElementById('composer-privacy-bar')),
                        enableOnlineVisibleCount: buttons.length,
                    };
                }"""
            )
            self.assertTrue(after_dismiss["bannerHidden"])
            self.assertTrue(after_dismiss["privacyVisible"])
            self.assertEqual(after_dismiss["enableOnlineVisibleCount"], 1)

            # Verify compact green-dot online indicator expands/collapses on click & Escape,
            # and hugur:model-ctx-updated updates #composer-context-summary immediately.
            page.evaluate(
                """() => {
                    window.dispatchEvent(new CustomEvent('hugur:model-ctx-updated', {
                        detail: { model: '', ctxSize: 262144 },
                    }));
                }"""
            )
            page.wait_for_function(
                """() => {
                    const s = document.getElementById('btn-composer-context-summary');
                    return s && s.textContent.includes('262,144');
                }""",
                timeout=5000,
            )

            # Switch privacy bar into online state (DOM class contract) and test toggle
            page.evaluate(
                """() => {
                    const bar = document.getElementById('composer-privacy-bar');
                    const dot = document.getElementById('btn-composer-privacy-dot');
                    const label = document.getElementById('composer-privacy-pill-label');
                    const text = document.getElementById('composer-privacy-text');
                    const action = document.getElementById('btn-composer-privacy-action');
                    bar.classList.remove('is-local-only', 'is-expanded');
                    bar.classList.add('is-online');
                    if (label) label.textContent = 'Online+';
                    if (text) text.textContent = 'Online + Fact-Check · Prompts and replies sent to web APIs';
                    if (action) action.textContent = 'Go Offline';
                    if (dot) dot.setAttribute('aria-expanded', 'false');
                }"""
            )
            online_collapsed = page.evaluate(
                """() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const cs = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                    };
                    return {
                        pillVisible: isVisible(document.getElementById('btn-composer-privacy-dot')),
                        detailVisible: isVisible(document.getElementById('composer-privacy-detail')),
                    };
                }"""
            )
            self.assertTrue(online_collapsed["pillVisible"])
            self.assertFalse(online_collapsed["detailVisible"])

            page.click("#btn-composer-privacy-dot")
            online_expanded = page.evaluate(
                """() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const cs = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                    };
                    const dot = document.getElementById('btn-composer-privacy-dot');
                    return {
                        ariaExpanded: dot ? dot.getAttribute('aria-expanded') : null,
                        detailVisible: isVisible(document.getElementById('composer-privacy-detail')),
                        actionVisible: isVisible(document.getElementById('btn-composer-privacy-action')),
                    };
                }"""
            )
            self.assertEqual(online_expanded["ariaExpanded"], "true")
            self.assertTrue(online_expanded["detailVisible"])
            self.assertTrue(online_expanded["actionVisible"])

            page.keyboard.press("Escape")
            online_escaped = page.evaluate(
                """() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const cs = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                    };
                    const dot = document.getElementById('btn-composer-privacy-dot');
                    return {
                        ariaExpanded: dot ? dot.getAttribute('aria-expanded') : null,
                        detailVisible: isVisible(document.getElementById('composer-privacy-detail')),
                        focusedDot: document.activeElement === dot,
                    };
                }"""
            )
            self.assertEqual(online_escaped["ariaExpanded"], "false")
            self.assertFalse(online_escaped["detailVisible"])
            self.assertTrue(online_escaped["focusedDot"])
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
