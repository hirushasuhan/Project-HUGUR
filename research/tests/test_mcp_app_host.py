"""Tests & T50 Negative Controls for SEP-1865 MCP Apps Host & Studio Routes."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import re
import shutil
import subprocess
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


class _ActiveCspMetaCollector(HTMLParser):
    """Collects active <meta http-equiv='Content-Security-Policy*'> tags outside comments/raw-text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.csp_metas: list[dict[str, str]] = []

    def _inspect_meta(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        attr_map = {(k or "").strip().lower(): (v or "") for k, v in attrs}
        equiv = attr_map.get("http-equiv", "").strip().lower()
        if "content-security-policy" in equiv:
            self.csp_metas.append(attr_map)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._inspect_meta(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._inspect_meta(tag, attrs)


def _collect_active_csp_metas(html_doc: str) -> list[dict[str, str]]:
    parser = _ActiveCspMetaCollector()
    parser.feed(html_doc)
    parser.close()
    return parser.csp_metas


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
        # Must inject CSP meta tag before assigning srcdoc via DOMParser with comment-stripping fallback
        self.assertIn("this._iframeEl.srcdoc = this._injectCspMeta(res.html, res.csp_header);", js_text)
        self.assertIn("new global.DOMParser()", js_text)
        self.assertIn('parseFromString(htmlStr, "text/html")', js_text)
        self.assertIn('http-equiv="Content-Security-Policy"', js_text)
        # Must preserve sandbox="allow-scripts" without allow-same-origin and built-in ui://hugur/ native renderer
        self.assertIn('frame.setAttribute("sandbox", "allow-scripts")', js_text)
        self.assertNotIn("allow-same-origin", js_text.split("const Host =")[1])
        self.assertIn('String(uri).startsWith("ui://hugur/")', js_text)

    def test_csp_origin_canonicalization_rejects_injection_and_malformed_origins(self) -> None:
        host = mcp_apps_host.McpAppsHostManager()
        malicious_origins = (
            "https://127.0.0.1/ https://canary.invalid",
            "https://127.0.0.1/; frame-src https://canary.invalid",
            "http://localhost:8765;script-src 'unsafe-eval'",
            "http://127.0.0.1:8765,https://canary.invalid",
            "http://127.0.0.1:8765'unsafe-inline'",
            'http://127.0.0.1:8765"unsafe-inline"',
            "http://user:pass@127.0.0.1:8765",
            "https://127.0.0.1/",
            "https://127.0.0.1/api/v1",
            "https://localhost?foo=bar",
            "https://localhost#frag",
            "http://127.0.0.1:0",
            "http://127.0.0.1:65536",
            "http://127.0.0.1:",
            "ws://127.0.0.1:8765",
            "127.0.0.1:8765",
            " https://127.0.0.1",
            "https://127.0.0.1\n",
            "",
        )
        for bad in malicious_origins:
            res_conn = mcp_apps_host.McpUiResource(
                uri="ui://external/bad-conn",
                title="T",
                entrypoint="aux_pane",
                html_content="<html><head></head><body>ok</body></html>",
                csp=mcp_apps_host.McpAppCspConfig(connect_domains=[bad]),
            )
            with self.assertRaises(ValueError, msg=f"connect_domains should reject {bad!r}"):
                host.register_resource(res_conn)

            res_img = mcp_apps_host.McpUiResource(
                uri="ui://external/bad-res",
                title="T",
                entrypoint="aux_pane",
                html_content="<html><head></head><body>ok</body></html>",
                csp=mcp_apps_host.McpAppCspConfig(resource_domains=[bad]),
            )
            with self.assertRaises(ValueError, msg=f"resource_domains should reject {bad!r}"):
                host.register_resource(res_img)

            with self.assertRaises(ValueError, msg=f"build_csp_header should reject {bad!r}"):
                mcp_apps_host.build_csp_header(mcp_apps_host.McpAppCspConfig(connect_domains=[bad]))

        # Valid loopback origins canonicalize to lowercase scheme://host[:port]
        valid_res = mcp_apps_host.McpUiResource(
            uri="ui://external/valid-loopback",
            title="Valid Loopback",
            entrypoint="aux_pane",
            html_content="<html><head></head><body>ok</body></html>",
            csp=mcp_apps_host.McpAppCspConfig(
                connect_domains=["http://127.0.0.1:8765", "HTTPS://LOCALHOST:3000"],
                resource_domains=["https://127.0.0.1", "HTTP://LOCALHOST"],
            ),
        )
        host.register_resource(valid_res)
        payload = host.get_resource_payload("ui://external/valid-loopback")
        self.assertIsNotNone(payload)
        self.assertIn("connect-src http://127.0.0.1:8765 https://localhost:3000;", payload["csp_header"])
        self.assertIn("img-src 'self' data: https://127.0.0.1 http://localhost;", payload["csp_header"])
        self.assertIn("frame-src 'none';", payload["csp_header"])

    def test_inject_csp_meta_ignores_comments_raw_text_and_handles_fragments(self) -> None:
        policy = "default-src 'none'; connect-src 'none'; frame-src 'none';"
        cases = (
            "<!-- <head> --><html><head><title>x</title></head><body>ok</body></html>",
            "<!-- <head><meta http-equiv='Content-Security-Policy' content='default-src *'> -->"
            "<html><head><meta http-equiv='&#67;ontent-Security-Policy' content='default-src *'></head><body>ok</body></html>",
            '<script>const fake = "<head></head>";</script><html><head><title>x</title></head><body>ok</body></html>',
            "<div>fragment without head or html</div>",
            "<!DOCTYPE html><!-- <head> --><body>no head tag</body>",
        )
        for raw_html in cases:
            out = mcp_apps_host.inject_csp_meta(raw_html, policy)
            metas = _collect_active_csp_metas(out)
            self.assertEqual(len(metas), 1, f"Expected 1 active CSP meta for payload: {raw_html!r}\nGot:\n{out}")
            self.assertEqual(metas[0].get("content"), policy)
            self.assertEqual(metas[0].get("http-equiv", "").lower(), "content-security-policy")

    def test_js_inject_csp_meta_handles_comment_head_payload(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            return
        js_path = (REPO_ROOT / "desktop" / "ui" / "mcp_app_host.js").resolve()
        script = r"""
const fs = require("fs");
const vm = require("vm");
const code = fs.readFileSync(process.argv[1], "utf8");
const policy = "default-src 'none'; connect-src 'none'; frame-src 'none';";
const commentPayload = "<!-- <head> --><html><head><meta http-equiv='Content-Security-Policy' content='default-src *'><title>x</title></head><body>ok</body></html>";

// 1. Test comment-stripping fallback when DOMParser is unavailable
const fallbackWindow = {};
vm.runInNewContext(code, { window: fallbackWindow, document: {} });
const fallbackOut = fallbackWindow.HugurMcpAppHost._injectCspMeta(commentPayload, policy);
const fragmentOut = fallbackWindow.HugurMcpAppHost._injectCspMeta("<div>fragment</div>", policy);

// 2. Test DOMParser branch with a minimal DOMParser stub
class FakeEl {
  constructor(tag, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.attrs = Object.assign({}, attrs);
    this.children = [];
    this.parent = null;
  }
  get firstChild() { return this.children[0] || null; }
  getAttribute(k) { return this.attrs[k.toLowerCase()] ?? null; }
  setAttribute(k, v) { this.attrs[k.toLowerCase()] = String(v); }
  insertBefore(child, ref) {
    child.parent = this;
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx >= 0) this.children.splice(idx, 0, child);
    else this.children.push(child);
    return child;
  }
  remove() {
    if (!this.parent) return;
    const idx = this.parent.children.indexOf(this);
    if (idx >= 0) this.parent.children.splice(idx, 1);
  }
  get outerHTML() {
    const tag = this.tagName.toLowerCase();
    const attrs = Object.entries(this.attrs)
      .map(([k, v]) => ` ${k}="${String(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;")}"`)
      .join("");
    if (tag === "meta") return `<${tag}${attrs}>`;
    return `<${tag}${attrs}>${this.children.map((c) => c.outerHTML).join("")}</${tag}>`;
  }
}
class FakeDOMParser {
  parseFromString(_html, _mime) {
    const htmlEl = new FakeEl("html");
    const headEl = new FakeEl("head");
    const attackerMeta = new FakeEl("meta", { "http-equiv": "Content-Security-Policy", content: "default-src *" });
    const titleEl = new FakeEl("title");
    const bodyEl = new FakeEl("body");
    headEl.insertBefore(attackerMeta, null);
    headEl.insertBefore(titleEl, null);
    htmlEl.insertBefore(headEl, null);
    htmlEl.insertBefore(bodyEl, null);
    return {
      doctype: { name: "html" },
      documentElement: htmlEl,
      head: headEl,
      createElement: (tag) => new FakeEl(tag),
      querySelectorAll: (sel) => (sel === "meta[http-equiv]" ? [attackerMeta] : []),
    };
  }
}
const domWindow = { DOMParser: FakeDOMParser };
vm.runInNewContext(code, { window: domWindow, document: {} });
const domOut = domWindow.HugurMcpAppHost._injectCspMeta(commentPayload, policy);

process.stdout.write(JSON.stringify({ fallbackOut, fragmentOut, domOut }));
"""
        proc = subprocess.run(
            [node_bin, "-e", script, str(js_path)],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        outputs = json.loads(proc.stdout)
        policy = "default-src 'none'; connect-src 'none'; frame-src 'none';"
        for key in ("fallbackOut", "fragmentOut", "domOut"):
            metas = _collect_active_csp_metas(outputs[key])
            self.assertEqual(len(metas), 1, f"{key} should contain exactly 1 active CSP meta: {outputs[key]!r}")
            self.assertEqual(metas[0].get("content"), policy)
            self.assertNotIn("default-src *", outputs[key])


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
