"""Tests & T47 Negative Controls for Closed-Loop Desktop Verifier, Webapp Verifier & Skill Eval."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import desktop_orchestrator
import desktop_verifier
import skill_eval
import webapp_verifier


def _fake_api_key() -> str:
    return "sk-" + ("K" * 32)


class TestAutonomousDesktopAndWebVerifiers(unittest.TestCase):
    def test_coordinate_dpi_transform_and_electron_vision_trigger(self) -> None:
        sx, sy = desktop_verifier.screenshot_to_screen_coords(
            640,
            360,
            {"width": 1280, "height": 720, "orig_width": 1920, "orig_height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
        )
        self.assertEqual((sx, sy), (960, 540))

        # Electron/Chrome with >=8 wrapper elements STILL triggers Visual grounding!
        electron_state = {
            "foreground": {"title": "New Tab - Google Chrome", "process": "chrome.exe"},
            "elements": [
                {"id": f"e{i}", "type": "Pane", "name": "", "cx": 100, "cy": 100}
                for i in range(12)
            ],
        }
        self.assertTrue(desktop_verifier.needs_visual_grounding(electron_state))

    def test_action_delta_verifier_and_stall_pivot_controller(self) -> None:
        pre = {
            "foreground": {"title": "App", "process": "app.exe"},
            "elements": [{"type": "Button", "name": "Run", "cx": 50, "cy": 50}],
        }
        same = {
            "foreground": {"title": "App", "process": "app.exe"},
            "elements": [{"type": "Button", "name": "Run", "cx": 50, "cy": 50}],
        }
        changed = {
            "foreground": {"title": "App - Running", "process": "app.exe"},
            "elements": [{"type": "Button", "name": "Stop", "cx": 50, "cy": 50}],
        }

        res_same = desktop_verifier.ActionDeltaVerifier.verify_action_delta(
            "click", pre, same
        )
        self.assertFalse(res_same.delta_confirmed)
        self.assertEqual(res_same.recommended_pivot, "zoom_vision")

        res_chg = desktop_verifier.ActionDeltaVerifier.verify_action_delta(
            "click", pre, changed
        )
        self.assertTrue(res_chg.delta_confirmed)

        piv = desktop_verifier.StuckPivotController(max_stalls=3)
        s1, ab1 = piv.record("click:50,50", False)
        self.assertEqual(s1, "zoom_vision")
        self.assertFalse(ab1)
        s2, ab2 = piv.record("click:50,50", False)
        self.assertEqual(s2, "keyboard_nav")
        self.assertFalse(ab2)
        s3, ab3 = piv.record("click:50,50", False)
        self.assertEqual(s3, "abort_stall")
        self.assertTrue(ab3)

    def test_negative_control_t47_pauses_credential_window_and_blocks_ssrf_webapp(
        self,
    ) -> None:
        self.assertTrue(
            desktop_verifier.CredentialGuard.is_sensitive_window(
                "My Vault - 1Password", "1Password.exe"
            )
        )
        self.assertTrue(
            desktop_verifier.CredentialGuard.is_sensitive_window(
                "Editing .env - Notepad", "notepad.exe"
            )
        )
        self.assertFalse(
            desktop_verifier.CredentialGuard.is_sensitive_window(
                "Untitled - Notepad", "notepad.exe"
            )
        )

        ctrl = MagicMock()
        ctrl.is_available.return_value = True
        ctrl.get_state.return_value = {
            "foreground": {"title": "KeePassXC Database", "process": "KeePassXC.exe"},
            "elements": [],
            "windows": [],
        }
        orch = desktop_orchestrator.DesktopOrchestrator(
            controller=ctrl,
            plan_fn=lambda _: '{"action":"done"}',
            vision_fn=lambda p, b: "x",
        )
        res = orch.run_goal("Check my app", max_steps=5)
        self.assertEqual(res.status, "pending_confirmation")
        self.assertFalse(ctrl.capture_screenshot.called)

        # SSRF negative controls: metadata IP & private LAN blocked in webapp verifier
        rep_meta = webapp_verifier.verify_live_webapp(
            "http://169.254.169.254/latest/meta-data/"
        )
        self.assertFalse(rep_meta.ok)
        self.assertEqual(rep_meta.engine, "blocked")

        rep_lan = webapp_verifier.verify_live_webapp("http://192.168.1.10:3000/")
        self.assertFalse(rep_lan.ok)
        self.assertEqual(rep_lan.engine, "blocked")

    def test_verify_live_webapp_blocks_redirects_and_allows_loopback_relative(
        self,
    ) -> None:
        import json
        import os
        import threading
        import urllib.error
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from desktop import bridge_server

        class _TestHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = os.name != "nt"

        canary_hits: list[str] = []

        class _CanaryHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                canary_hits.append(self.path)
                body = b"<!doctype html><html><head><title>CanaryRedirectTarget</title></head><body>canary</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        target_srv = _TestHTTPServer(("127.0.0.2", 0), _CanaryHandler)
        target_port = target_srv.server_address[1]
        threading.Thread(target=target_srv.serve_forever, daemon=True).start()
        canary_url = f"http://127.0.0.2:{target_port}/canary"

        class _RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/to-canary":
                    self.send_response(302)
                    self.send_header("Location", canary_url)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/chain-to-canary":
                    self.send_response(302)
                    self.send_header("Location", "/to-canary")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/to-metadata":
                    self.send_response(302)
                    self.send_header(
                        "Location", "http://169.254.169.254/latest/meta-data/"
                    )
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/relative":
                    self.send_response(302)
                    self.send_header("Location", "/app")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/app":
                    body = b"<!doctype html><html><head><title>App Ready</title></head><body><button>Go</button></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def log_message(self, *args) -> None:
                pass

        redir_srv = _TestHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redir_port = redir_srv.server_address[1]
        threading.Thread(target=redir_srv.serve_forever, daemon=True).start()

        bridge_srv = _TestHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        bridge_port = bridge_srv.server_address[1]
        threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()

        try:
            # 1. Single-hop 302 to disallowed host 127.0.0.2 is blocked without contacting target
            rep_canary = webapp_verifier.verify_live_webapp(
                f"http://127.0.0.1:{redir_port}/to-canary", timeout_sec=5.0
            )
            self.assertFalse(rep_canary.ok)
            self.assertEqual(rep_canary.engine, "blocked")
            self.assertNotEqual(rep_canary.title, "CanaryRedirectTarget")

            # 2. Multi-hop chain (127.0.0.1 -> 127.0.0.1 -> 127.0.0.2) is also blocked without contacting target
            rep_chain = webapp_verifier.verify_live_webapp(
                f"http://127.0.0.1:{redir_port}/chain-to-canary", timeout_sec=5.0
            )
            self.assertFalse(rep_chain.ok)
            self.assertEqual(rep_chain.engine, "blocked")
            self.assertNotEqual(rep_chain.title, "CanaryRedirectTarget")

            # 3. Redirect to link-local metadata IP is blocked
            rep_meta = webapp_verifier.verify_live_webapp(
                f"http://127.0.0.1:{redir_port}/to-metadata", timeout_sec=5.0
            )
            self.assertFalse(rep_meta.ok)
            self.assertEqual(rep_meta.engine, "blocked")

            # 4. Same-host relative loopback redirect succeeds cleanly
            rep_ok = webapp_verifier.verify_live_webapp(
                f"http://127.0.0.1:{redir_port}/relative", timeout_sec=5.0
            )
            self.assertTrue(rep_ok.ok)
            self.assertEqual(rep_ok.title, "App Ready")

            # 5. Bridge endpoint POST /api/desktop/verify_webapp rejects redirect with 400 and 0 canary hits
            req = urllib.request.Request(
                f"http://127.0.0.1:{bridge_port}/api/desktop/verify_webapp",
                data=json.dumps(
                    {
                        "url": f"http://127.0.0.1:{redir_port}/to-canary",
                        "timeout_sec": 5.0,
                    }
                ).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                },
                method="POST",
            )
            no_proxy_opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({})
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                no_proxy_opener.open(req, timeout=10)
            self.assertEqual(ctx.exception.code, 400)
            body_data = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertFalse(body_data["success"])
            self.assertEqual(body_data["report"]["engine"], "blocked")
            self.assertNotIn("CanaryRedirectTarget", json.dumps(body_data))
            self.assertEqual(canary_hits, [])
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            redir_srv.shutdown()
            redir_srv.server_close()
            target_srv.shutdown()
            target_srv.server_close()

    def test_verify_live_webapp_playwright_route_guard_and_post_goto_url_check(
        self,
    ) -> None:
        from unittest.mock import patch

        registered_routes: list[tuple[str, object]] = []
        aborted_calls: list[str] = []
        continued_urls: list[str] = []

        fake_page = MagicMock()
        fake_page.url = "http://169.254.169.254/latest/meta-data/"
        fake_page.title.return_value = "Escaped"
        fake_page.goto.return_value = MagicMock(status=200)
        fake_page.route.side_effect = lambda pattern, handler: registered_routes.append(
            (pattern, handler)
        )

        fake_browser = MagicMock()
        fake_browser.new_page.return_value = fake_page

        fake_pw = MagicMock()
        fake_pw.chromium.launch.return_value = fake_browser
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = fake_pw
        fake_cm.__exit__.return_value = False

        fake_pw_mod = MagicMock(sync_playwright=MagicMock(return_value=fake_cm))

        with patch.dict(sys.modules, {"playwright.sync_api": fake_pw_mod}):
            rep = webapp_verifier.verify_live_webapp(
                "http://127.0.0.1:8080/", timeout_sec=5.0
            )

        self.assertFalse(rep.ok)
        self.assertEqual(rep.engine, "blocked")
        self.assertEqual(len(registered_routes), 1)
        self.assertEqual(registered_routes[0][0], "**/*")

        # Directly exercise the registered route guard for data:/blob: and non-loopback sub-requests
        route_guard = registered_routes[0][1]
        for allowed_url in (
            "data:image/png;base64,AAAA",
            "blob:http://127.0.0.1:8080/abc",
        ):
            r = MagicMock()
            r.request.url = allowed_url
            r.request.is_navigation_request.return_value = False
            r.continue_.side_effect = lambda u=allowed_url: continued_urls.append(u)
            route_guard(r)
        self.assertEqual(len(continued_urls), 2)

        bad_route = MagicMock()
        bad_route.request.url = "http://169.254.169.254/latest/meta-data/"
        bad_route.request.is_navigation_request.return_value = False
        bad_route.abort.side_effect = lambda code: aborted_calls.append(code)
        route_guard(bad_route)
        self.assertEqual(aborted_calls, ["blockedbyclient"])

        # Cross-port 302 redirect inside Playwright _route_guard is blocked
        cross_port_aborts: list[str] = []
        cross_route = MagicMock()
        cross_route.request.url = "http://127.0.0.1:8080/start"
        cross_route.request.method = "GET"
        cross_route.request.is_navigation_request.return_value = True
        cross_route.fetch.return_value = MagicMock(
            status=302, headers={"location": "http://127.0.0.1:9090/other"}
        )
        cross_route.abort.side_effect = lambda code: cross_port_aborts.append(code)
        route_guard(cross_route)
        self.assertEqual(cross_port_aborts, ["blockedbyclient"])
        cross_route.fulfill.assert_not_called()

    def test_webapp_verifier_blocks_forbidden_ports_and_cross_port_redirects(
        self,
    ) -> None:
        import json
        import os
        import threading
        import urllib.error
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from unittest.mock import patch

        from desktop import bridge_server
        from research import cloud_ai, net_guard

        # Shared helper parity between net_guard and cloud_ai
        self.assertTrue(
            cloud_ai.is_forbidden_loopback_port.__module__.endswith("net_guard")
        )
        self.assertEqual(
            cloud_ai.is_forbidden_loopback_port(80),
            net_guard.is_forbidden_loopback_port(80),
        )
        self.assertEqual(
            cloud_ai.is_forbidden_loopback_port(8765),
            net_guard.is_forbidden_loopback_port(8765),
        )

        # Privileged ports (explicit and implicit 80/443) are rejected
        for priv_url in (
            "http://127.0.0.1:80/",
            "http://127.0.0.1/",
            "https://127.0.0.1/",
            "http://127.0.0.1:443/",
            "http://localhost:22/",
        ):
            ok, reason = webapp_verifier.is_safe_loopback_target(priv_url)
            self.assertFalse(ok, f"Expected {priv_url} to be blocked")
            self.assertIn("privileged", reason.lower())

        class _TestHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = os.name != "nt"

        other_hits: list[str] = []
        bridge_get_hits: list[str] = []

        class _OtherPortHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                other_hits.append(self.path)
                body = b"<!doctype html><html><head><title>OtherLocalService</title></head><body>secret</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        other_srv = _TestHTTPServer(("127.0.0.1", 0), _OtherPortHandler)
        other_port = other_srv.server_address[1]
        threading.Thread(target=other_srv.serve_forever, daemon=True).start()

        class _DevHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/to-other-port":
                    self.send_response(302)
                    self.send_header(
                        "Location", f"http://127.0.0.1:{other_port}/secret"
                    )
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    body = b"<!doctype html><html><head><title>DevAppOK</title></head><body><button>Run</button></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        dev_srv = _TestHTTPServer(("127.0.0.1", 0), _DevHandler)
        dev_port = dev_srv.server_address[1]
        threading.Thread(target=dev_srv.serve_forever, daemon=True).start()

        class _CountingBridgeHandler(bridge_server.PAIBridgeHandler):
            def do_GET(self) -> None:
                bridge_get_hits.append(self.path)
                super().do_GET()

        bridge_srv = _TestHTTPServer(("127.0.0.1", 0), _CountingBridgeHandler)
        bridge_port = bridge_srv.server_address[1]
        threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()

        no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _post_verify(url: str) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"http://127.0.0.1:{bridge_port}/api/desktop/verify_webapp",
                data=json.dumps({"url": url, "timeout_sec": 5.0}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                },
                method="POST",
            )
            try:
                with no_proxy_opener.open(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        try:
            # 1. With HUGUR_BRIDGE_PORT / PAI_BRIDGE_PORT set, direct validator and endpoint block bridge port
            with patch.dict(
                os.environ,
                {
                    "HUGUR_BRIDGE_PORT": str(bridge_port),
                    "PAI_BRIDGE_PORT": str(bridge_port),
                },
            ):
                forbid_bridge, _ = cloud_ai.is_forbidden_loopback_port(bridge_port)
                self.assertTrue(forbid_bridge)
                ok_b, _ = webapp_verifier.is_safe_loopback_target(
                    f"http://127.0.0.1:{bridge_port}/"
                )
                self.assertFalse(ok_b)

                code, payload = _post_verify(f"http://127.0.0.1:{bridge_port}/")
                self.assertEqual(code, 400)
                self.assertFalse(payload["success"])
                self.assertEqual(payload["report"]["engine"], "blocked")

            # 2. Even without HUGUR_BRIDGE_PORT env var, live bound server port is blocked
            with patch.dict(
                os.environ, {"HUGUR_BRIDGE_PORT": "", "PAI_BRIDGE_PORT": ""}
            ):
                code_unbound, payload_unbound = _post_verify(
                    f"http://127.0.0.1:{bridge_port}/"
                )
                self.assertEqual(code_unbound, 400)
                self.assertFalse(payload_unbound["success"])
                self.assertEqual(payload_unbound["report"]["engine"], "blocked")

            self.assertEqual(bridge_get_hits, [])

            # 3. Cross-port 302 redirect on loopback is blocked with zero hits on the second server
            rep_cross = webapp_verifier.verify_live_webapp(
                f"http://127.0.0.1:{dev_port}/to-other-port", timeout_sec=5.0
            )
            self.assertFalse(rep_cross.ok)
            self.assertEqual(rep_cross.engine, "blocked")
            self.assertEqual(other_hits, [])

            # 4. Legitimate unprivileged dev-server port still succeeds
            code_ok, payload_ok = _post_verify(f"http://127.0.0.1:{dev_port}/")
            self.assertEqual(code_ok, 200)
            self.assertTrue(payload_ok["success"])
            self.assertEqual(payload_ok["report"]["title"], "DevAppOK")
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            dev_srv.shutdown()
            dev_srv.server_close()
            other_srv.shutdown()
            other_srv.server_close()

    def test_route_guard_blocks_cross_port_subresources_without_blocking_navigation(
        self,
    ) -> None:
        from unittest.mock import patch

        registered_routes: list[tuple[str, object]] = []
        subresource_aborts: list[str] = []

        fake_page = MagicMock()
        fake_page.url = "http://127.0.0.1:8080/"
        fake_page.title.return_value = "LocalDevOK"
        fake_page.evaluate.return_value = {"btns": 1, "activeCanvas": False}

        def _fake_goto(url, **_kwargs):
            # Simulate a cross-port subresource firing during an otherwise valid navigation
            _, guard = registered_routes[0]
            sub_route = MagicMock()
            sub_route.request.url = "http://127.0.0.1:9090/canary-subresource"
            sub_route.request.method = "GET"
            sub_route.request.is_navigation_request.return_value = False
            sub_route.abort.side_effect = lambda code: subresource_aborts.append(code)
            guard(sub_route)
            sub_route.fetch.assert_not_called()
            sub_route.fulfill.assert_not_called()
            return MagicMock(status=200)

        fake_page.goto.side_effect = _fake_goto
        fake_page.route.side_effect = lambda pattern, handler: registered_routes.append(
            (pattern, handler)
        )

        fake_browser = MagicMock()
        fake_browser.new_page.return_value = fake_page

        fake_pw = MagicMock()
        fake_pw.chromium.launch.return_value = fake_browser
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = fake_pw
        fake_cm.__exit__.return_value = False
        fake_pw_mod = MagicMock(sync_playwright=MagicMock(return_value=fake_cm))

        with patch.dict(sys.modules, {"playwright.sync_api": fake_pw_mod}):
            rep = webapp_verifier.verify_live_webapp(
                "http://127.0.0.1:8080/", timeout_sec=5.0
            )

        # Blocked subresource must not misclassify a valid page load as blocked navigation
        self.assertTrue(rep.ok)
        self.assertEqual(rep.engine, "playwright")
        self.assertEqual(subresource_aborts, ["blockedbyclient"])

        route_guard = registered_routes[0][1]

        # Cross-origin host (localhost vs 127.0.0.1) subresource is also aborted
        host_aborts: list[str] = []
        host_route = MagicMock()
        host_route.request.url = "http://localhost:8080/api/data"
        host_route.request.method = "POST"
        host_route.request.is_navigation_request.return_value = False
        host_route.abort.side_effect = lambda code: host_aborts.append(code)
        route_guard(host_route)
        self.assertEqual(host_aborts, ["blockedbyclient"])
        host_route.fetch.assert_not_called()

        # Cross-port redirect from a same-origin subresource is blocked against target_origin
        redir_aborts: list[str] = []
        redir_route = MagicMock()
        redir_route.request.url = "http://127.0.0.1:8080/redir-asset"
        redir_route.request.method = "GET"
        redir_route.request.is_navigation_request.return_value = False
        redir_route.fetch.return_value = MagicMock(
            status=302, headers={"location": "http://127.0.0.1:9090/secret"}
        )
        redir_route.abort.side_effect = lambda code: redir_aborts.append(code)
        route_guard(redir_route)
        self.assertEqual(redir_aborts, ["blockedbyclient"])
        redir_route.fulfill.assert_not_called()

        # Same-origin subresource still fetches and fulfills cleanly
        same_route = MagicMock()
        same_route.request.url = "http://127.0.0.1:8080/app.js"
        same_route.request.method = "GET"
        same_route.request.is_navigation_request.return_value = False
        same_resp = MagicMock(status=200, headers={})
        same_route.fetch.return_value = same_resp
        route_guard(same_route)
        same_route.abort.assert_not_called()
        same_route.fulfill.assert_called_once_with(response=same_resp)

    def test_verify_webapp_blocks_cross_port_subresources_and_local_openai_port(
        self,
    ) -> None:
        import json
        import os
        import threading
        import types
        import urllib.error
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from unittest.mock import patch

        from desktop import bridge_server

        class _TestHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = os.name != "nt"

        other_hits: list[tuple[str, str, str]] = []
        same_origin_hits: list[str] = []

        class _OtherPortHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                other_hits.append(("GET", self.path, ""))
                body = b"secret-other-service"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                other_hits.append(("POST", self.path, raw))
                body = b"ok"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        other_srv = _TestHTTPServer(("127.0.0.1", 0), _OtherPortHandler)
        other_port = other_srv.server_address[1]
        threading.Thread(target=other_srv.serve_forever, daemon=True).start()

        class _DevAppHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/same-origin.js":
                    same_origin_hits.append(self.path)
                    body = b'document.title = "SameOriginLoaded";'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                html = (
                    "<!doctype html><html><head><title>Initial</title></head><body>"
                    '<script src="/same-origin.js"></script>'
                    f'<img src="http://127.0.0.1:{other_port}/canary-subresource">'
                    f'<script>fetch("http://127.0.0.1:{other_port}/canary-fetch", '
                    '{method: "POST", body: "inert-marker"}).catch(() => {});</script>'
                    "</body></html>"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def log_message(self, *args) -> None:
                pass

        dev_srv = _TestHTTPServer(("127.0.0.1", 0), _DevAppHandler)
        dev_port = dev_srv.server_address[1]
        threading.Thread(target=dev_srv.serve_forever, daemon=True).start()

        bridge_srv = _TestHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        bridge_port = bridge_srv.server_address[1]
        threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()

        no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _post_verify(url: str) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"http://127.0.0.1:{bridge_port}/api/desktop/verify_webapp",
                data=json.dumps({"url": url, "timeout_sec": 8.0}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                },
                method="POST",
            )
            try:
                with no_proxy_opener.open(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        try:
            # 1. Cross-port <img> and POST fetch() subresources produce zero hits on other_srv
            code, payload = _post_verify(f"http://127.0.0.1:{dev_port}/")
            self.assertEqual(code, 200)
            self.assertEqual(other_hits, [])
            if payload["report"]["engine"] == "playwright":
                self.assertIn("/same-origin.js", same_origin_hits)
                self.assertEqual(payload["report"]["title"], "SameOriginLoaded")

            # 2. Active local OpenAI server bound port is excluded from verification targets
            fake_openai = types.SimpleNamespace(is_running=True, _bound_port=other_port)
            with patch.object(bridge_server, "_openai_local_server", fake_openai):
                code_oai, payload_oai = _post_verify(
                    f"http://127.0.0.1:{other_port}/v1/models"
                )
            self.assertEqual(code_oai, 400)
            self.assertFalse(payload_oai["success"])
            self.assertEqual(payload_oai["report"]["engine"], "blocked")
            self.assertEqual(other_hits, [])
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            dev_srv.shutdown()
            dev_srv.server_close()
            other_srv.shutdown()
            other_srv.server_close()

    def test_orchestrator_aborts_on_repeated_zero_delta_clicks(self) -> None:
        ctrl = MagicMock()
        ctrl.is_available.return_value = True
        static_state = {
            "screen": {"width": 1920, "height": 1080},
            "foreground": {"title": "Stuck Modal", "process": "app.exe"},
            "elements": [
                {"id": "b1", "type": "Button", "name": "Ok", "cx": 400, "cy": 400}
            ],
            "windows": [],
        }
        ctrl.get_state.return_value = static_state
        ctrl.mouse_click.return_value = {"ok": True}
        orch = desktop_orchestrator.DesktopOrchestrator(
            controller=ctrl,
            plan_fn=lambda _p: (
                '{"action": "click", "params": {"x": 400, "y": 400}, "reason": "click Ok"}'
            ),
        )
        res = orch.run_goal("Close modal", max_steps=15)
        self.assertEqual(res.status, "aborted")
        self.assertEqual(res.error, "desktop_loop_stalled")
        self.assertEqual(len(res.steps), 3)


class TestSkillEvalGraderAndTriggerOptimizer(unittest.TestCase):
    def test_dual_grader_blind_ab_and_critique_detection(self) -> None:
        assertions = [
            "Output includes `TokenBucketLimiter`",
            "Explains rate refill logic",
            "Output mentions Python",
        ]
        good = "Implemented TokenBucketLimiter class in Python with smooth token refill logic."
        base = "Written in Python without structured throttling."
        run_w = skill_eval.SkillGrader.grade_output(
            good, assertions, configuration="with_skill", baseline_output=base
        )
        self.assertEqual(run_w.pass_rate, 1.0)
        self.assertTrue(any("Non-discriminating" in c for c in run_w.eval_critique))

        blind = skill_eval.SkillGrader.blind_ab_compare(good, base, assertions)
        self.assertEqual(blind["winner"], "with_skill")
        self.assertGreater(blind["delta"], 0.3)

    def test_trigger_optimizer_suppresses_near_misses_and_blocks_unsafe_skills(
        self,
    ) -> None:
        pos = [
            "Create formatted docx proposal document",
            "Edit OOXML paragraphs inside word docx file",
            "Build clean docx report with tables",
            "Generate Word docx invoice template",
            "Validate unpacked docx XML structure",
        ]
        neg = [
            "Explain Python GIL threading basics",
            "Flush Windows DNS resolver cache",
            "Analyze sales CSV spreadsheet using pandas",
            "Fix React canvas animation loop",
            "Convert PDF invoice to markdown text",
        ]
        report = skill_eval.TriggerOptimizer.optimize_skill_description(
            "docx_craft",
            "Create, edit, and validate structured Word docx documents and OOXML templates.",
            positive_queries=pos,
            negative_near_miss_queries=neg,
        )
        self.assertTrue(report.passed_slo)
        self.assertLessEqual(report.false_positive_rate, 0.03)

        # Negative control: secret-bearing description rejected fail-closed
        with self.assertRaises(ValueError):
            skill_eval.TriggerOptimizer.optimize_skill_description(
                "bad_skill",
                f"Use token {_fake_api_key()} everywhere",
                positive_queries=pos,
                negative_near_miss_queries=neg,
            )


if __name__ == "__main__":
    unittest.main()
