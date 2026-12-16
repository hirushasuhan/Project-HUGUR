"""Tests & T50 Negative Controls for SEP-1865 MCP Apps Host & Studio Routes."""

from __future__ import annotations

import html as html_lib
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
    """Collects active (non-comment, non-raw-text) <meta> tags and whether each is inside <head>."""

    CDATA_CONTENT_ELEMENTS = (
        "script",
        "style",
        "title",
        "textarea",
        "noscript",
        "xmp",
        "iframe",
        "noembed",
        "noframes",
    )
    _INERT_CONTAINER_ELEMENTS = frozenset({"template", "svg", "math"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_head = False
        self._inert_depth = 0
        self.csp_metas: list[tuple[bool, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._visit(tag, attrs, is_self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._visit(tag, attrs, is_self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in self._INERT_CONTAINER_ELEMENTS and self._inert_depth > 0:
            self._inert_depth -= 1
            return
        if self._inert_depth == 0 and low == "head":
            self._in_head = False

    def _visit(self, tag: str, attrs: list[tuple[str, str | None]], *, is_self_closing: bool) -> None:
        low = tag.lower()
        if low in self._INERT_CONTAINER_ELEMENTS:
            if not is_self_closing:
                self._inert_depth += 1
            return
        if self._inert_depth > 0:
            return
        if low == "head" and not is_self_closing:
            self._in_head = True
            return
        if low != "meta":
            return
        attr_map = {(k or "").strip().lower(): html_lib.unescape(v or "") for k, v in attrs}
        equiv = attr_map.get("http-equiv", "").strip().lower()
        if "content-security-policy" in equiv:
            self.csp_metas.append((self._in_head, equiv, attr_map.get("content", "")))


def _collect_active_csp_metas(rendered_html: str) -> list[tuple[bool, str, str]]:
    collector = _ActiveCspMetaCollector()
    collector.feed(rendered_html)
    collector.close()
    return collector.csp_metas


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

        # Direct inject_csp_meta call falls back to DEFAULT_CSP_HEADER on ASCII control characters
        for bad_hdr in (
            "default-src 'none';\r\nX-Injected: 1",
            "default-src 'none';\nscript-src *",
            "default-src 'none';\x00",
            "default-src 'none';\x7f",
        ):
            with self.subTest(csp_header=bad_hdr):
                rendered = mcp_apps_host.inject_csp_meta("<html><head></head><body>ok</body></html>", bad_hdr)
                self.assertIn(mcp_apps_host.DEFAULT_CSP_HEADER, rendered)
                self.assertNotIn("X-Injected", rendered)
                self.assertNotIn("script-src *", rendered)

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
        # Must use DOMParser with tokenizer fallback (not regex <head> matching)
        self.assertIn("DOMParser", js_text)
        self.assertIn("_injectCspMetaTokenizer", js_text)

    def test_negative_control_t50_inject_csp_meta_resists_comments_raw_text_and_unclosed_comments(self) -> None:
        host_policy = mcp_apps_host.build_csp_header(mcp_apps_host.McpAppCspConfig())
        cases = [
            (
                "leading comment fake head",
                "<!-- <head> --><html><head></head><body>hi</body></html>",
                True,
            ),
            (
                "multiple leading comments",
                "<!-- <head> --><!-- <html> --><!-- <meta http-equiv=\"Content-Security-Policy\" content=\"default-src *\"> -->"
                "<!DOCTYPE html><html><head><title>App</title></head><body>hi</body></html>",
                True,
            ),
            (
                "script block fake head",
                '<html><script>var x = "<head>";</script><head></head><body>hi</body></html>',
                True,
            ),
            (
                "style block fake head",
                '<html><style>/* <head> */ body::after { content: "<head>"; }</style><head></head><body>hi</body></html>',
                True,
            ),
            (
                "title rcdata fake head inside head",
                "<html><head><title><head></title></head><body>hi</body></html>",
                True,
            ),
            (
                "title rcdata fake head before real head",
                "<html><title><head></title><head></head><body>hi</body></html>",
                True,
            ),
            (
                "attribute value fake head",
                '<html><div data-x="<head>"></div><head></head><body>hi</body></html>',
                True,
            ),
            (
                "noscript block fake head",
                "<html><noscript><head></noscript><head></head><body>hi</body></html>",
                True,
            ),
            (
                "template inert container fake head",
                "<html><template><head></template><head></head><body>hi</body></html>",
                True,
            ),
            (
                "svg foreign container fake head",
                "<html><svg><head></head></svg><head></head><body>hi</body></html>",
                True,
            ),
            (
                "crlf multiline comment and attacker csp meta",
                "<!-- <head>\r\n-->\r\n<!DOCTYPE html>\r\n<html>\r\n<head>\r\n"
                '<meta http-equiv="Content-Security-Policy" content="default-src *">\r\n'
                "</head>\r\n<body>ok</body>\r\n</html>",
                True,
            ),
            (
                "unclosed comment with fake head only",
                "<!-- <head> <body>hi</body>",
                False,
            ),
            (
                "unclosed comment after html tag",
                "<html><!-- <head> unclosed",
                True,
            ),
            (
                "entity-encoded attacker csp meta",
                '<!DOCTYPE html><html><head><meta http-equiv="&#67;ontent-Security-Policy" content="default-src *"><meta charset="utf-8" /></head><body>ok</body></html>',
                True,
            ),
            (
                "doctype only without html or head",
                "<!DOCTYPE html><div>hello</div>",
                True,
            ),
            (
                "bare fragment without doctype html or head",
                "<div>hello</div>",
                False,
            ),
        ]

        for label, raw_html, expect_in_head in cases:
            with self.subTest(case=label):
                rendered = mcp_apps_host.inject_csp_meta(raw_html, host_policy)
                active_metas = _collect_active_csp_metas(rendered)
                self.assertEqual(len(active_metas), 1, f"Expected 1 active CSP meta for {label}:\n{rendered}")
                in_head, equiv, content = active_metas[0]
                self.assertEqual(equiv, "content-security-policy")
                self.assertEqual(content, host_policy)
                if expect_in_head:
                    self.assertTrue(in_head, f"Expected CSP meta inside real <head> for {label}:\n{rendered}")

        # Control characters or empty csp_header must fall back to strict DEFAULT_CSP_HEADER
        for bad_policy in ("", "   ", "default-src 'none'\r\nscript-src *", "default-src 'none'\x00"):
            with self.subTest(bad_policy=bad_policy):
                rendered = mcp_apps_host.inject_csp_meta("<html><head></head><body>hi</body></html>", bad_policy)
                active_metas = _collect_active_csp_metas(rendered)
                self.assertEqual(len(active_metas), 1)
                self.assertTrue(active_metas[0][0])
                self.assertEqual(active_metas[0][2], mcp_apps_host.DEFAULT_CSP_HEADER)

    def test_negative_control_t50_blocks_malformed_and_injected_csp_domains(self) -> None:
        malformed_domains = [
            "http://127.0.0.1/ https://evil.example.com",
            "http://127.0.0.1 https://evil.example.com",
            "http://127.0.0.1/; script-src 'unsafe-inline'",
            "http://127.0.0.1/; frame-src https://evil.example.com",
            "http://127.0.0.1; connect-src *",
            "http://127.0.0.1\r\nscript-src *",
            "http://127.0.0.1\nX-Injected: 1",
            "http://127.0.0.1\t",
            " http://127.0.0.1",
            "http://127.0.0.1\x00",
            "http://127.0.0.1,https://evil.example.com",
            "http://127.0.0.1'unsafe-inline'",
            'http://127.0.0.1"unsafe-inline"',
            "http://127.0.0.1\\@evil.example.com",
            "http://*.localhost",
            "http://user:pass@127.0.0.1:8765",
            "http://127.0.0.1/",
            "http://127.0.0.1:8765/api",
            "http://127.0.0.1:8765?x=1",
            "http://127.0.0.1:8765#frag",
            "ftp://127.0.0.1:8765",
            "javascript:127.0.0.1",
            "http://127.0.0.1:0",
            "http://127.0.0.1:65536",
            "http://127.0.0.1:abc",
            "http://127.0.0.1:",
            "https://evil.example.com",
            "https://127.0.0.1.evil.example.com",
            "",
            "   ",
        ]

        for bad_dom in malformed_domains:
            with self.subTest(domain=bad_dom):
                res_conn = mcp_apps_host.McpUiResource(
                    uri="ui://external/bad-conn",
                    title="BadConn",
                    entrypoint="aux_pane",
                    html_content="<html><body>x</body></html>",
                    csp=mcp_apps_host.McpAppCspConfig(connect_domains=[bad_dom]),
                )
                ok, reason = mcp_apps_host.validate_ui_resource(res_conn)
                self.assertFalse(ok, f"Expected validate_ui_resource to reject connect_domain {bad_dom!r}")
                self.assertTrue(reason)

                res_img = mcp_apps_host.McpUiResource(
                    uri="ui://external/bad-img",
                    title="BadImg",
                    entrypoint="aux_pane",
                    html_content="<html><body>x</body></html>",
                    csp=mcp_apps_host.McpAppCspConfig(resource_domains=[bad_dom]),
                )
                ok_img, reason_img = mcp_apps_host.validate_ui_resource(res_img)
                self.assertFalse(ok_img, f"Expected validate_ui_resource to reject resource_domain {bad_dom!r}")
                self.assertTrue(reason_img)

                with self.assertRaises(ValueError):
                    mcp_apps_host.build_csp_header(mcp_apps_host.McpAppCspConfig(connect_domains=[bad_dom]))
                with self.assertRaises(ValueError):
                    mcp_apps_host.build_csp_header(mcp_apps_host.McpAppCspConfig(resource_domains=[bad_dom]))

        # Direct build_csp_header call with frame_domains must also fail closed
        with self.assertRaises(ValueError):
            mcp_apps_host.build_csp_header(mcp_apps_host.McpAppCspConfig(frame_domains=["http://127.0.0.1:8765"]))

    def test_canonical_loopback_csp_origins_accepted_and_normalized(self) -> None:
        valid_cases = [
            ("http://127.0.0.1", "http://127.0.0.1"),
            ("https://127.0.0.1:8765", "https://127.0.0.1:8765"),
            ("HTTP://LOCALHOST:8080", "http://localhost:8080"),
            ("ws://127.0.0.1:9000", "ws://127.0.0.1:9000"),
            ("wss://localhost:65535", "wss://localhost:65535"),
            ("127.0.0.1", "https://127.0.0.1"),
            ("localhost:1", "https://localhost:1"),
        ]
        for raw, expected in valid_cases:
            with self.subTest(raw=raw):
                self.assertEqual(mcp_apps_host.normalize_loopback_csp_origin(raw), expected)

        csp = mcp_apps_host.McpAppCspConfig(
            connect_domains=["HTTP://127.0.0.1:8765", "ws://localhost:9000"],
            resource_domains=["localhost:8765"],
        )
        res = mcp_apps_host.McpUiResource(
            uri="ui://external/good-loopback",
            title="Good",
            entrypoint="aux_pane",
            html_content="<html><head></head><body>ok</body></html>",
            csp=csp,
        )
        ok, err = mcp_apps_host.validate_ui_resource(res)
        self.assertTrue(ok, err)
        header = mcp_apps_host.build_csp_header(csp)
        self.assertIn("connect-src http://127.0.0.1:8765 ws://localhost:9000;", header)
        self.assertIn("img-src 'self' data: https://localhost:8765;", header)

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
            _in_head, equiv, content = metas[0]
            self.assertEqual(content, policy)
            self.assertEqual(equiv.lower(), "content-security-policy")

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
            _in_head, _equiv, content = metas[0]
            self.assertEqual(content, policy)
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
