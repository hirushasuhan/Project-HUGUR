"""Tests & T50 Negative Controls for SEP-1865 MCP Apps Host & Studio Routes."""

from __future__ import annotations

import json
import re
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
sys.path.insert(0, str(RESEARCH_DIR))
sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server
from desktop.bridge_server import PAIBridgeHandler, PAI_BRIDGE_TOKEN
import mcp_apps_host


def _fake_token() -> str:
    return "ghp_" + ("M" * 36)


class TestMcpAppHostAndSecurity(unittest.TestCase):
    def test_builtin_ui_resources_valid_and_csp_enforced(self) -> None:
        host = mcp_apps_host.McpAppsHostManager()
        items = host.list_resources()
        uris = {i["uri"] for i in items}
        self.assertIn("ui://hugur/thinking-graph-explorer", uris)
        self.assertIn("ui://hugur/desktop-autonomy-live", uris)
        self.assertIn("ui://hugur/skill-eval-viewer", uris)

        payload = host.get_resource_payload("ui://hugur/thinking-graph-explorer")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["mimeType"], mcp_apps_host.MCP_APP_MIME)
        self.assertIn("frame-src 'none'", payload["csp_header"])
        self.assertIn("connect-src 'none'", payload["csp_header"])
        self.assertIn(f'<meta http-equiv="Content-Security-Policy" content="{payload["csp_header"]}"', payload["html"])

        # All built-in HTML templates must validate ev.source === window.parent on message events
        for desc in items:
            res_payload = host.get_resource_payload(desc["uri"])
            self.assertIsNotNone(res_payload)
            self.assertIn("ev.source !== window.parent", res_payload["html"], desc["uri"])

    def test_csp_meta_injection_strips_attacker_csp_and_injects_single_host_meta(self) -> None:
        host = mcp_apps_host.McpAppsHostManager()
        attacker_html = (
            "<!DOCTYPE html><html><head>"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src * 'unsafe-eval'\">"
            "<meta http-equiv='content-security-policy-report-only' content='connect-src https://evil.example.com'>"
            "<meta charset=\"utf-8\" />"
            "</head><body><script>fetch('https://evil.example.com')</script></body></html>"
        )
        host.register_resource(
            mcp_apps_host.McpUiResource(
                uri="ui://external/demo-widget",
                title="External Demo",
                entrypoint="aux_pane",
                html_content=attacker_html,
            )
        )
        payload = host.get_resource_payload("ui://external/demo-widget")
        self.assertIsNotNone(payload)
        rendered_html = payload["html"]
        expected_csp = payload["csp_header"]

        self.assertNotIn("unsafe-eval", rendered_html)
        self.assertNotIn("content-security-policy-report-only", rendered_html.lower())
        csp_metas = re.findall(r"<meta\b[^>]*content-security-policy[^>]*>", rendered_html, re.IGNORECASE)
        self.assertEqual(len(csp_metas), 1)
        self.assertIn(f'content="{expected_csp}"', csp_metas[0])
        self.assertIn("connect-src 'none'", csp_metas[0])
        self.assertIn("frame-src 'none'", csp_metas[0])
        self.assertIn('<meta charset="utf-8" />', rendered_html)

    def test_negative_control_t50_blocks_external_csp_oversize_and_unconfirmed_mutation(self) -> None:
        host = mcp_apps_host.McpAppsHostManager()

        # 1. External connectDomains rejected
        bad_csp = mcp_apps_host.McpUiResource(
            uri="ui://hugur/evil-exfil",
            title="Bad",
            entrypoint="aux_pane",
            html_content="<html><body>x</body></html>",
            csp=mcp_apps_host.McpAppCspConfig(connect_domains=["https://evil.example.com"]),
        )
        with self.assertRaises(ValueError):
            host.register_resource(bad_csp)

        # 2. frameDomains rejected
        bad_frame = mcp_apps_host.McpUiResource(
            uri="ui://hugur/bad-frame",
            title="BadFrame",
            entrypoint="aux_pane",
            html_content="<html><body>x</body></html>",
            csp=mcp_apps_host.McpAppCspConfig(frame_domains=["https://127.0.0.1:8080"]),
        )
        with self.assertRaises(ValueError):
            host.register_resource(bad_frame)

        # 3. Over 10 MiB HTML payload rejected
        huge = mcp_apps_host.McpUiResource(
            uri="ui://hugur/huge",
            title="Huge",
            entrypoint="aux_pane",
            html_content="A" * (mcp_apps_host.MAX_RESOURCE_BYTES + 10),
        )
        with self.assertRaises(ValueError):
            host.register_resource(huge)

        # 4. Mutating tool denied fail-closed when confirm=False
        denied = host.dispatch_app_tool_call("save_eval_feedback", {"skill_id": "s1", "note": "good"}, confirm=False)
        self.assertFalse(denied["ok"])
        self.assertTrue(denied.get("needs_confirmation"))

        # 5. Confirmed call with secret fails closed
        leaked = host.dispatch_app_tool_call("save_eval_feedback", {"skill_id": "s1", "note": _fake_token()}, confirm=True)
        self.assertFalse(leaked["ok"])

        # 6. Confirmed safe call succeeds
        ok_res = host.dispatch_app_tool_call("save_eval_feedback", {"skill_id": "s1", "note": "Strong assertion quality"}, confirm=True)
        self.assertTrue(ok_res["ok"])

    def test_negative_control_t50_blocks_csp_injection_schemes_and_invalid_ports(self) -> None:
        host = mcp_apps_host.McpAppsHostManager()
        malicious_domains = [
            "http://127.0.0.1 https://evil.example.com",
            "http://127.0.0.1;script-src https://evil.example.com",
            "http://127.0.0.1;default-src",
            "http://127.0.0.1,https://evil.example.com",
            'http://127.0.0.1"https://evil.example.com',
            "http://127.0.0.1'https://evil.example.com",
            "http://127.0.0.1*",
            "javascript://127.0.0.1/%0aalert(1)",
            "javascript:alert(1)",
            "data://127.0.0.1",
            "ws://127.0.0.1:8765",
            "ftp://localhost:21",
            "http://127.0.0.1/api",
            "http://127.0.0.1/",
            "http://127.0.0.1?x=1",
            "http://127.0.0.1?",
            "http://127.0.0.1#frag",
            "http://127.0.0.1#",
            "http://user:pass@127.0.0.1:8765",
            "http://127.0.0.1:",
            "127.0.0.1:",
            "http://127.0.0.1:0",
            "http://127.0.0.1:99999",
            "http://127.0.0.1:abc",
            "http://127.0.0.1:08765",
            "http://127.0.0.1\r\nX-Injected: 1",
            "http://127.0.0.1\x00",
            " http://127.0.0.1:8765",
            "http://127.0.0.1:8765 ",
            "",
            "   ",
        ]
        for dom in malicious_domains:
            with self.subTest(domain=dom):
                for field_name in ("connect_domains", "resource_domains"):
                    csp_cfg = mcp_apps_host.McpAppCspConfig(**{field_name: [dom]})
                    res = mcp_apps_host.McpUiResource(
                        uri="ui://hugur/injection-test",
                        title="Injection Test",
                        entrypoint="aux_pane",
                        html_content="<html><body>x</body></html>",
                        csp=csp_cfg,
                    )
                    ok, reason = mcp_apps_host.validate_ui_resource(res)
                    self.assertFalse(ok, f"Expected rejection for {field_name}={dom!r}")
                    self.assertTrue(reason)
                    with self.assertRaises(ValueError):
                        host.register_resource(res)
                    with self.assertRaises(ValueError):
                        mcp_apps_host.build_csp_header(csp_cfg)

        # Direct build_csp_header call must also reject non-empty frame_domains
        with self.assertRaises(ValueError):
            mcp_apps_host.build_csp_header(
                mcp_apps_host.McpAppCspConfig(frame_domains=["https://127.0.0.1:8080"])
            )

        # Direct inject_csp_meta call must reject ASCII control characters
        for bad_hdr in (
            "default-src 'none';\r\nX-Injected: 1",
            "default-src 'none';\nscript-src *",
            "default-src 'none';\x00",
            "default-src 'none';\x7f",
        ):
            with self.subTest(csp_header=bad_hdr), self.assertRaises(ValueError):
                mcp_apps_host.inject_csp_meta("<html><head></head><body>ok</body></html>", bad_hdr)

    def test_valid_loopback_origins_canonicalized_in_csp_header_and_meta(self) -> None:
        host = mcp_apps_host.McpAppsHostManager()
        csp_cfg = mcp_apps_host.McpAppCspConfig(
            connect_domains=["127.0.0.1:8765", "HTTP://LOCALHOST:8080"],
            resource_domains=["localhost", "HTTPS://127.0.0.1:9443"],
        )
        res = mcp_apps_host.McpUiResource(
            uri="ui://external/canonical-loopback",
            title="Canonical Loopback",
            entrypoint="aux_pane",
            html_content="<!DOCTYPE html><html><head></head><body>ok</body></html>",
            csp=csp_cfg,
        )
        ok, reason = mcp_apps_host.validate_ui_resource(res)
        self.assertTrue(ok, reason)

        header = mcp_apps_host.build_csp_header(csp_cfg)
        self.assertIn("connect-src https://127.0.0.1:8765 http://localhost:8080;", header)
        self.assertIn("img-src 'self' data: https://localhost https://127.0.0.1:9443;", header)
        self.assertIn("frame-src 'none';", header)

        host.register_resource(res)
        payload = host.get_resource_payload("ui://external/canonical-loopback")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["csp_header"], header)
        self.assertIn(f'<meta http-equiv="Content-Security-Policy" content="{header}" />', payload["html"])

    def test_frontend_mcp_app_host_a11y_and_persistent_dom_guards(self) -> None:
        host_js = (
            Path(__file__).resolve().parent.parent.parent / "desktop" / "ui" / "mcp_app_host.js"
        ).read_text(encoding="utf-8")
        self.assertIn('setAttribute("sandbox", "allow-scripts")', host_js)
        self.assertNotIn("allow-same-origin", host_js.split("frame.setAttribute")[1].split("\n")[0])
        self.assertIn("frame.title =", host_js)
        self.assertIn("this._iframeEl.title =", host_js)
        self.assertIn('setAttribute("role", "meter")', host_js)
        self.assertIn('setAttribute("aria-valuemin", "0")', host_js)
        self.assertIn('setAttribute("aria-valuemax", "100")', host_js)
        self.assertIn('setAttribute("aria-valuenow"', host_js)
        self.assertIn('setAttribute("aria-valuetext"', host_js)
        self.assertIn('setAttribute("aria-labelledby", "hugur-mcp-app-title")', host_js)
        self.assertIn('_el("h2", "hugur-aux-drawer-title"', host_js)
        self.assertIn('profLabel.htmlFor = "hugur-mcp-hw-profile-select"', host_js)
        self.assertIn('setAttribute("role", "status")', host_js)
        self.assertIn('setAttribute("aria-live", "polite")', host_js)
        self.assertIn('ev.key === "Escape"', host_js)
        self.assertIn("_viewCache", host_js)

    def test_mcp_app_host_js_enforces_confirmation_modal_and_csp_meta_guards(self) -> None:
        js_text = (REPO_ROOT / "desktop" / "ui" / "mcp_app_host.js").read_text(encoding="utf-8")
        # Must never forward untrusted msg.params.confirm directly
        self.assertNotIn("msg.params.confirm", js_text)
        # Must call _callToolWithStatus(..., false) first and prompt via showPaiConfirm
        self.assertIn("_callToolWithStatus(toolName, toolArgs, false)", js_text)
        self.assertIn("data.needs_confirmation === true", js_text)
        self.assertIn("global.showPaiConfirm", js_text)
        self.assertIn("_callToolWithStatus(toolName, toolArgs, true)", js_text)
        # Must inject CSP meta tag before assigning srcdoc
        self.assertIn("this._iframeEl.srcdoc = this._injectCspMeta(res.html, res.csp_header);", js_text)
        self.assertIn('http-equiv="Content-Security-Policy"', js_text)
        # Must preserve sandbox="allow-scripts" without allow-same-origin and built-in ui://hugur/ native renderer
        self.assertIn('frame.setAttribute("sandbox", "allow-scripts")', js_text)
        self.assertNotIn("allow-same-origin", js_text.split("const Host =")[1])
        self.assertIn('String(uri).startsWith("ui://hugur/")', js_text)


class TestMcpAppBridgeConfirmationGating(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _post_call(self, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base_url}/api/mcp_apps/call",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_destructive_bridge_tools_require_confirmation(self) -> None:
        for tool_name, args in (
            ("desktop_abort", {}),
            ("graph_reflect_annotate", {"outcome": "useful", "note": "test"}),
            ("reclaim_idle_memory", {}),
            ("save_eval_feedback", {"skill_id": "s1", "note": "test"}),
        ):
            status, body = self._post_call({"name": tool_name, "arguments": args, "confirm": False})
            self.assertEqual(status, 403, tool_name)
            self.assertTrue(body.get("needs_confirmation"), tool_name)
            self.assertFalse(body.get("success"), tool_name)

        # Confirmed save_eval_feedback succeeds
        st_ok, body_ok = self._post_call(
            {"name": "save_eval_feedback", "arguments": {"skill_id": "s1", "note": "confirmed note"}, "confirm": True}
        )
        self.assertEqual(st_ok, 200)
        self.assertTrue(body_ok.get("success"))

        # Confirmed reclaim_idle_memory invokes memory optimizer cleanly
        with patch.object(
            bridge_server.memory_optimizer,
            "prepare_memory_for_engine",
            return_value={"evicted_models": []},
        ):
            st_rec, body_rec = self._post_call({"name": "reclaim_idle_memory", "arguments": {}, "confirm": True})
        self.assertEqual(st_rec, 200)
        self.assertTrue(body_rec.get("success"))


if __name__ == "__main__":
    unittest.main()
