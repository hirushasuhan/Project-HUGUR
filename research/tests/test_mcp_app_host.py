"""Tests & T50 Negative Controls for SEP-1865 MCP Apps Host & Studio Routes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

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


if __name__ == "__main__":
    unittest.main()
