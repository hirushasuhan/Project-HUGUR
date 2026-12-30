"""Playwright browser regression tests for parallel startup hydration, status reuse, and scoped/deferred accessibility.

Verifies:
1. Online launch issues at most one GET /api/status request before app_window_ready
   (regression guard against duplicate /api/status calls in checkServerHealth / setupUpdateSystem).
2. Local IndexedDB chat history hydration starts before waitForBridgeReady resolves
   (confirmed via hugur:startup:chat-history-start and hugur:startup:bridge-ready-end marks).
3. Initial enhanceControlAccessibility scans only visible startup shell containers
   (not a full-document scan before initBridgeConfig), while hidden tab views and closed
   modals receive full WCAG labels and aria-hidden SVG attributes immediately on reveal
   and during idle enhancement after window reveal.
4. Offline bridge launch still hydrates local IndexedDB chat history, marks the bridge
   offline, and reveals recovery controls without extra hangs.
"""

from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"

from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _StartupBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and configurable /api/* mock responses."""

    offline_mode: bool = False
    status_delay_s: float = 0.04

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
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
            if path == "/api/status":
                if self.status_delay_s > 0:
                    time.sleep(self.status_delay_s)
                if self.offline_mode:
                    return self._send_json({"error": "bridge offline"}, status=503)
                return self._send_json(
                    {
                        "bridge_ok": True,
                        "ollama_online": True,
                        "status": "ready",
                        "version": "1.9.0-beta.1",
                        "internet_enabled": False,
                        "factcheck_enabled": False,
                        "memory_enabled": False,
                    }
                )
            if path == "/api/system/preflight":
                if self.offline_mode:
                    return self._send_json({"error": "bridge offline"}, status=503)
                return self._send_json(
                    {
                        "success": True,
                        "ready": True,
                        "all_ready": True,
                        "ollama_running": True,
                        "checks": [],
                    }
                )
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            if path == "/api/models":
                return self._send_json(
                    {"success": True, "models": [], "installed": [], "active": ""}
                )
            if path == "/api/chat/jobs":
                return self._send_json({"success": True, "jobs": []})
            return self._send_json({"success": True, "data": {}})
        super().do_GET()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        return self._send_json({"success": True})


class TestStartupHydrationAndA11y(unittest.TestCase):
    """End-to-end Playwright verification of startup hydration, status reuse, and deferred a11y."""

    server: ThreadingHTTPServer
    server_thread: threading.Thread
    base_url: str
    pw: Any
    browser: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _StartupBridgeHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()
        cls.pw, cls.browser = start_playwright_chromium()

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(cls.pw, cls.browser)
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _StartupBridgeHandler.offline_mode = False
        _StartupBridgeHandler.status_delay_s = 0.04

    def _create_instrumented_page(
        self, *, pause_idle_callbacks: bool = False
    ) -> tuple[Any, Any]:
        context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.add_init_script(
            f"""
            window.__STARTUP_TEST__ = {{
                statusCallsBeforeReady: 0,
                totalStatusCalls: 0,
                appWindowReadyAt: null,
                idleQueue: [],
            }};
            if ({str(pause_idle_callbacks).lower()}) {{
                window.requestIdleCallback = function(cb) {{
                    window.__STARTUP_TEST__.idleQueue.push(cb);
                    return window.__STARTUP_TEST__.idleQueue.length;
                }};
            }}
            const origFetch = window.fetch.bind(window);
            window.fetch = function(input, init) {{
                const url = typeof input === "string" ? input : (input && input.url) || "";
                if (url.includes("/api/status")) {{
                    window.__STARTUP_TEST__.totalStatusCalls += 1;
                    if (window.__STARTUP_TEST__.appWindowReadyAt === null) {{
                        window.__STARTUP_TEST__.statusCallsBeforeReady += 1;
                    }}
                }}
                return origFetch(input, init);
            }};
            window.__TAURI_INTERNALS__ = {{
                invoke: async (cmd) => {{
                    if (cmd === "get_bridge_config") {{
                        return {{ base_url: location.origin, token: "test-token" }};
                    }}
                    if (cmd === "app_window_ready") {{
                        window.__STARTUP_TEST__.appWindowReadyAt = performance.now();
                    }}
                    return null;
                }},
            }};
            let __probesInjected = false;
            const __injectProbes = () => {{
                if (__probesInjected) return;
                const chatView = document.getElementById("view-chat");
                if (!chatView) return;
                __probesInjected = true;
                const addProbe = (containerId, prefix, label) => {{
                    const host = document.getElementById(containerId);
                    if (!host) return;
                    const wrap = document.createElement("div");
                    wrap.innerHTML = `<input id="${{prefix}}-input" type="text" placeholder="${{label}}"><button id="${{prefix}}-btn" type="button" title="${{label}} action"><svg viewBox="0 0 16 16"></svg></button>`;
                    host.appendChild(wrap);
                }};
                addProbe("view-chat", "probe-visible", "Visible probe");
                addProbe("view-settings", "probe-settings", "Settings probe");
                addProbe("pai-dialog-modal", "probe-modal", "Modal probe");
                addProbe("view-projects", "probe-projects", "Projects probe");
            }};
            document.addEventListener("readystatechange", () => {{
                if (document.readyState === "interactive") __injectProbes();
            }}, true);
            document.addEventListener("DOMContentLoaded", __injectProbes, true);
            """
        )
        return context, page

    def test_online_launch_reuses_status_overlaps_hydration_and_scopes_a11y(
        self,
    ) -> None:
        context, page = self._create_instrumented_page(pause_idle_callbacks=True)
        try:
            page.goto(f"{self.base_url}/index.html", wait_until="domcontentloaded")
            page.wait_for_function(
                "() => window.__STARTUP_TEST__.appWindowReadyAt !== null",
                timeout=15000,
            )

            startup = page.evaluate(
                """() => {
                    const marks = {};
                    for (const entry of performance.getEntriesByType("mark")) {
                        marks[entry.name] = entry.startTime;
                    }
                    const visibleRoots = window.getStartupVisibleA11yRoots();
                    const deferredRoots = window.getDeferredA11yRoots();
                    const visibleCount = visibleRoots.reduce((acc, el) => acc + 1 + el.querySelectorAll("*").length, 0);
                    const totalCount = document.querySelectorAll("*").length;
                    return {
                        statusCallsBeforeReady: window.__STARTUP_TEST__.statusCallsBeforeReady,
                        marks,
                        visibleCount,
                        totalCount,
                        deferredRootCount: deferredRoots.length,
                        visibleInputLabel: document.getElementById("probe-visible-input")?.getAttribute("aria-label") || "",
                        visibleBtnLabel: document.getElementById("probe-visible-btn")?.getAttribute("aria-label") || "",
                        visibleSvgHidden: document.querySelector("#probe-visible-btn svg")?.getAttribute("aria-hidden") || "",
                        settingsInputBefore: document.getElementById("probe-settings-input")?.getAttribute("aria-label") || "",
                        modalInputBefore: document.getElementById("probe-modal-input")?.getAttribute("aria-label") || "",
                        projectsInputBefore: document.getElementById("probe-projects-input")?.getAttribute("aria-label") || "",
                        updateChannel: document.getElementById("setting-update-channel")?.value || "",
                        bridgeState: window.BridgeConnectionStore?.state || "",
                    };
                }"""
            )

            # 1. At most one GET /api/status before app_window_ready
            self.assertEqual(
                startup["statusCallsBeforeReady"],
                1,
                f"Expected exactly 1 GET /api/status before app_window_ready, got {startup['statusCallsBeforeReady']}",
            )
            self.assertEqual(startup["bridgeState"], "ready")
            self.assertEqual(startup["updateChannel"], "beta")

            # 2. Chat history hydration starts before waitForBridgeReady resolves
            marks = startup["marks"]
            self.assertIn("hugur:startup:chat-history-start", marks)
            self.assertIn("hugur:startup:bridge-ready-end", marks)
            self.assertLess(
                marks["hugur:startup:chat-history-start"],
                marks["hugur:startup:bridge-ready-end"],
                "ensureChatHistoryReady must start before waitForBridgeReady resolves",
            )

            # 3. Initial accessibility scan covers only visible startup shell (not full document)
            self.assertGreater(startup["visibleCount"], 0)
            self.assertLess(
                startup["visibleCount"],
                startup["totalCount"] // 2,
                "Initial startup a11y roots should be a strict subset of the full DOM",
            )
            self.assertGreater(startup["deferredRootCount"], 0)
            self.assertEqual(startup["visibleInputLabel"], "Visible probe")
            self.assertEqual(startup["visibleBtnLabel"], "Visible probe action")
            self.assertEqual(startup["visibleSvgHidden"], "true")
            # Hidden views and closed modals were NOT scanned synchronously at startup
            self.assertEqual(startup["settingsInputBefore"], "")
            self.assertEqual(startup["modalInputBefore"], "")
            self.assertEqual(startup["projectsInputBefore"], "")

            # 4. Opening a deferred tab immediately enhances its controls BEFORE idle runs
            after_tab = page.evaluate(
                """() => {
                    switchTab("settings");
                    return {
                        settingsInputAfter: document.getElementById("probe-settings-input")?.getAttribute("aria-label") || "",
                        settingsBtnAfter: document.getElementById("probe-settings-btn")?.getAttribute("aria-label") || "",
                        settingsSvgHidden: document.querySelector("#probe-settings-btn svg")?.getAttribute("aria-hidden") || "",
                    };
                }"""
            )
            self.assertEqual(after_tab["settingsInputAfter"], "Settings probe")
            self.assertEqual(after_tab["settingsBtnAfter"], "Settings probe action")
            self.assertEqual(after_tab["settingsSvgHidden"], "true")

            # 5. Opening a deferred modal immediately enhances its controls BEFORE idle runs
            after_modal = page.evaluate(
                """() => {
                    const modal = document.getElementById("pai-dialog-modal");
                    modal.classList.remove("hidden");
                    return new Promise((resolve) => {
                        requestAnimationFrame(() => {
                            resolve({
                                modalInputAfter: document.getElementById("probe-modal-input")?.getAttribute("aria-label") || "",
                                modalBtnAfter: document.getElementById("probe-modal-btn")?.getAttribute("aria-label") || "",
                                modalSvgHidden: document.querySelector("#probe-modal-btn svg")?.getAttribute("aria-hidden") || "",
                            });
                        });
                    });
                }"""
            )
            self.assertEqual(after_modal["modalInputAfter"], "Modal probe")
            self.assertEqual(after_modal["modalBtnAfter"], "Modal probe action")
            self.assertEqual(after_modal["modalSvgHidden"], "true")

            # 6. Flushing idle callbacks finishes enhancing all remaining deferred containers
            after_idle = page.evaluate(
                """() => {
                    let safety = 0;
                    while (window.__STARTUP_TEST__.idleQueue.length > 0 && safety < 50) {
                        const cb = window.__STARTUP_TEST__.idleQueue.shift();
                        cb({ didTimeout: true, timeRemaining: () => 50 });
                        safety += 1;
                    }
                    return {
                        remainingDeferred: window.getDeferredA11yRoots().length,
                        projectsInputAfter: document.getElementById("probe-projects-input")?.getAttribute("aria-label") || "",
                        hasDeferredCompleteMark: performance.getEntriesByName("hugur:startup:a11y-deferred-complete").length > 0,
                    };
                }"""
            )
            self.assertEqual(after_idle["remainingDeferred"], 0)
            self.assertEqual(after_idle["projectsInputAfter"], "Projects probe")
            self.assertTrue(after_idle["hasDeferredCompleteMark"])
        finally:
            context.close()

    def test_offline_bridge_launch_hydrates_local_history_and_shows_recovery(
        self,
    ) -> None:
        _StartupBridgeHandler.offline_mode = True
        _StartupBridgeHandler.status_delay_s = 0.0
        context, page = self._create_instrumented_page(pause_idle_callbacks=False)
        try:
            page.goto(f"{self.base_url}/index.html", wait_until="domcontentloaded")
            page.wait_for_function(
                "() => window.__STARTUP_TEST__.appWindowReadyAt !== null",
                timeout=15000,
            )
            state = page.evaluate(
                """() => {
                    const reconnectBtn = document.getElementById("btn-bridge-reconnect");
                    const marks = performance.getEntriesByType("mark").map((m) => m.name);
                    return {
                        bridgeState: window.BridgeConnectionStore?.state || "",
                        reconnectHidden: reconnectBtn ? reconnectBtn.classList.contains("hidden") : true,
                        hasChatHistoryEnd: marks.includes("hugur:startup:chat-history-end"),
                        chatSessionsLoaded: Array.isArray(window.chatSessions) && window.chatSessions.length > 0,
                    };
                }"""
            )
            self.assertEqual(state["bridgeState"], "offline")
            self.assertFalse(
                state["reconnectHidden"],
                "Reconnect recovery control must be visible when bridge is offline",
            )
            self.assertTrue(
                state["hasChatHistoryEnd"],
                "Local IndexedDB chat history must still finish hydrating offline",
            )
            self.assertTrue(
                state["chatSessionsLoaded"],
                "At least one local chat session should be hydrated offline",
            )
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
