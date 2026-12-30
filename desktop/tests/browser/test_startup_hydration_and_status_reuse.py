"""Browser regression tests for startup hydration parallelization, /api/status reuse, and scoped accessibility enhancement."""

import json
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tools.playwright_test_helper import (
    start_playwright_chromium,
    stop_playwright_chromium,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"


class _StartupMockServer:
    def __init__(
        self, *, status_online=True, status_delay_s=0.03, inject_deferred_probes=False
    ):
        self.status_online = status_online
        self.status_delay_s = status_delay_s
        self.inject_deferred_probes = inject_deferred_probes
        self.window_ready = False
        self.status_requests_before_ready = 0
        self.status_requests_total = 0
        self.chat_jobs_requests = 0
        self._lock = threading.Lock()
        self._server = None
        self._thread = None
        self.port = 0

    def start(self):
        parent = self

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(UI_DIR), **kwargs)

            def log_message(self, format, *args):
                pass

            def _send_json(self, payload, status=200):
                raw = json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except BrokenPipeError:
                    pass

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/index.html" and parent.inject_deferred_probes:
                    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
                    settings_probe = (
                        '<button id="test-deferred-settings-btn" type="button" '
                        'title="Deferred Settings Action">'
                        '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="4"></circle></svg>'
                        "</button>"
                    )
                    modal_probe = (
                        '<button id="test-deferred-modal-btn" type="button" '
                        'title="Deferred Modal Action">'
                        '<svg viewBox="0 0 16 16"><rect width="8" height="8"></rect></svg>'
                        "</button>"
                    )
                    html = html.replace(
                        '<section id="view-settings" class="tab-view">',
                        f'<section id="view-settings" class="tab-view">{settings_probe}',
                        1,
                    )
                    marker = 'id="preflight-status-items"'
                    idx = html.find(marker)
                    if idx != -1:
                        gt = html.find(">", idx)
                        html = html[: gt + 1] + modal_probe + html[gt + 1 :]
                    raw = html.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if path == "/api/status":
                    if parent.status_delay_s:
                        time.sleep(parent.status_delay_s)
                    with parent._lock:
                        parent.status_requests_total += 1
                        if not parent.window_ready:
                            parent.status_requests_before_ready += 1
                        online = parent.status_online
                    if not online:
                        return self._send_json({"error": "Bridge offline"}, status=503)
                    return self._send_json(
                        {
                            "status": "ready",
                            "bridge_ok": True,
                            "ollama_online": True,
                            "engine_status": "ready",
                            "version": "1.9.0-test",
                            "internet_enabled": False,
                            "factcheck_enabled": False,
                            "memory_enabled": True,
                        }
                    )
                if path.startswith("/api/"):
                    with parent._lock:
                        online = parent.status_online
                    if not online:
                        return self._send_json({"error": "Bridge offline"}, status=503)
                if path == "/api/chat/jobs":
                    with parent._lock:
                        parent.chat_jobs_requests += 1
                    return self._send_json({"success": True, "jobs": []})
                if path.startswith("/api/"):
                    return self._send_json(
                        {
                            "success": True,
                            "all_ready": True,
                            "checks": [],
                            "models": [],
                            "providers": [],
                            "projects": [],
                            "servers": [],
                        }
                    )
                return super().do_GET()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


class TestStartupHydrationAndStatusReuse(unittest.TestCase):
    def test_startup_reuses_status_parallelizes_hydration_and_scopes_a11y(self):
        mock = _StartupMockServer(
            status_online=True, status_delay_s=0.04, inject_deferred_probes=True
        ).start()
        pw, browser = start_playwright_chromium()
        context = browser.new_context(viewport={"width": 1400, "height": 900})
        page = context.new_page()
        try:
            # Intercept requestIdleCallback so we can verify hidden views are NOT scanned
            # during synchronous startup and ARE enhanced immediately on reveal.
            page.add_init_script(
                """
                window.__idleCallbacks = [];
                window.requestIdleCallback = (cb) => {
                    window.__idleCallbacks.push(cb);
                    return window.__idleCallbacks.length;
                };
                window.__startupProbe = { windowReadyAt: null };
                window.__TAURI_INTERNALS__ = {
                    invoke: async (cmd, args) => {
                        if (cmd === "get_bridge_config") return { port: Number(location.port), token: "" };
                        if (cmd === "app_window_ready") {
                            window.__startupProbe.windowReadyAt = performance.now();
                            window.__markWindowReady && window.__markWindowReady();
                        }
                        return null;
                    }
                };
                """
            )
            page.expose_function(
                "__markWindowReady",
                lambda: setattr(mock, "window_ready", True),
            )

            page.goto(
                f"http://127.0.0.1:{mock.port}/index.html",
                wait_until="domcontentloaded",
            )
            page.wait_for_function(
                "() => window.__startupProbe.windowReadyAt !== null", timeout=15000
            )

            # 1. Startup must issue exactly one GET /api/status before app_window_ready
            self.assertEqual(
                mock.status_requests_before_ready,
                1,
                f"Expected exactly 1 GET /api/status before app_window_ready, got {mock.status_requests_before_ready}",
            )

            # 2. Performance marks confirm chat history hydration starts before waitForBridgeReady resolves
            marks = page.evaluate(
                """() => Object.fromEntries(
                    performance.getEntriesByType("mark").map((m) => [m.name, m.startTime])
                )"""
            )
            self.assertIn("hugur:startup:chat-history-start", marks)
            self.assertIn("hugur:startup:bridge-ready-end", marks)
            self.assertLess(
                marks["hugur:startup:chat-history-start"],
                marks["hugur:startup:bridge-ready-end"],
                f"Expected chat-history-start before bridge-ready-end, got marks={marks}",
            )

            # 3. Bridge status and version are applied from the single readiness payload
            state = page.evaluate(
                """() => ({
                    bridgeState: window.BridgeConnectionStore && window.BridgeConnectionStore.state,
                    versionBadge: document.getElementById("badge-current-version")?.textContent?.trim() || "",
                    settingsBtnLabelBefore: document.getElementById("test-deferred-settings-btn")?.getAttribute("aria-label"),
                    settingsSvgHiddenBefore: document.querySelector("#test-deferred-settings-btn svg")?.getAttribute("aria-hidden"),
                    modalBtnLabelBefore: document.getElementById("test-deferred-modal-btn")?.getAttribute("aria-label"),
                    modalSvgHiddenBefore: document.querySelector("#test-deferred-modal-btn svg")?.getAttribute("aria-hidden"),
                })"""
            )
            self.assertEqual(state["bridgeState"], "ready")
            self.assertIn("1.9.0-test", state["versionBadge"])
            self.assertIsNone(
                state["settingsBtnLabelBefore"],
                "Hidden #view-settings control must not be scanned during synchronous startup",
            )
            self.assertIsNone(
                state["modalBtnLabelBefore"],
                "Closed #preflight-modal control must not be scanned during synchronous startup",
            )

            # 4. Switching to Settings before idle enhancement finishes immediately enhances #view-settings
            after_tab = page.evaluate(
                """() => {
                    switchTab("settings");
                    return {
                        label: document.getElementById("test-deferred-settings-btn")?.getAttribute("aria-label"),
                        svgHidden: document.querySelector("#test-deferred-settings-btn svg")?.getAttribute("aria-hidden"),
                    };
                }"""
            )
            self.assertEqual(after_tab["label"], "Deferred Settings Action")
            self.assertEqual(after_tab["svgHidden"], "true")

            # 5. Opening #preflight-modal before idle enhancement finishes immediately enhances it
            after_modal = page.evaluate(
                """() => {
                    const modal = document.getElementById("preflight-modal");
                    modal.classList.remove("hidden");
                    return new Promise((resolve) => {
                        setTimeout(() => {
                            resolve({
                                label: document.getElementById("test-deferred-modal-btn")?.getAttribute("aria-label"),
                                svgHidden: document.querySelector("#test-deferred-modal-btn svg")?.getAttribute("aria-hidden"),
                            });
                        }, 30);
                    });
                }"""
            )
            self.assertEqual(after_modal["label"], "Deferred Modal Action")
            self.assertEqual(after_modal["svgHidden"], "true")
        finally:
            context.close()
            stop_playwright_chromium(pw, browser)
            mock.stop()

    def test_offline_bridge_launch_hydrates_indexeddb_and_manual_reconnect_recovers(
        self,
    ):
        mock = _StartupMockServer(status_online=False, status_delay_s=0.0).start()
        pw, browser = start_playwright_chromium()
        context = browser.new_context(viewport={"width": 1400, "height": 900})
        page = context.new_page()
        try:
            page.add_init_script(
                """
                window.__startupProbe = { windowReadyAt: null };
                window.__TAURI_INTERNALS__ = {
                    invoke: async (cmd, args) => {
                        if (cmd === "get_bridge_config") return { port: Number(location.port), token: "" };
                        if (cmd === "app_window_ready") {
                            window.__startupProbe.windowReadyAt = performance.now();
                        }
                        return null;
                    }
                };
                """
            )
            # First visit to seed a local IndexedDB chat session under this origin
            page.goto(
                f"http://127.0.0.1:{mock.port}/index.html",
                wait_until="domcontentloaded",
            )
            page.wait_for_function(
                "() => window.__startupProbe.windowReadyAt !== null", timeout=15000
            )

            offline_state = page.evaluate(
                """() => ({
                    bridgeState: window.BridgeConnectionStore && window.BridgeConnectionStore.state,
                    reconnectVisible: !document.getElementById("btn-bridge-reconnect")?.classList.contains("hidden"),
                    hasSessions: Array.isArray(window.chatSessions) && window.chatSessions.length > 0,
                })"""
            )
            self.assertEqual(offline_state["bridgeState"], "offline")
            self.assertTrue(offline_state["reconnectVisible"])
            self.assertTrue(offline_state["hasSessions"])

            # Flip bridge back online and verify manual reconnect calls /api/status and recovers
            mock.status_online = True
            calls_before_reconnect = mock.status_requests_total
            page.click("#btn-bridge-reconnect")
            page.wait_for_function(
                "() => window.BridgeConnectionStore && window.BridgeConnectionStore.state === 'ready'",
                timeout=10000,
            )
            self.assertGreater(mock.status_requests_total, calls_before_reconnect)
        finally:
            context.close()
            stop_playwright_chromium(pw, browser)
            mock.stop()


if __name__ == "__main__":
    unittest.main()
