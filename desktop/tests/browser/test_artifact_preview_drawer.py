"""
Automated unit and headless Chromium browser tests for the Sandboxed Side Preview Drawer.

Verifies:
1. Fenced html, htm, svg, and SVG-bearing xml blocks render Preview + Copy buttons
   with keyboard focus support; non-previewable blocks (python, json, plain xml) and
   unclosed streaming blocks omit Preview.
2. Clicking Preview opens #artifact-preview-drawer and renders live HTML/SVG inside
   an <iframe sandbox="allow-scripts"> srcdoc without CSP console errors in the main window.
3. Multi-turn updates increment the version selector (v1, v2) and switch cleanly
   between versions without losing chat scroll position.
4. Separate html, css, and js fenced blocks in one assistant message bundle into a
   single self-contained preview document.
5. SVG previews support zoom in, zoom out, reset, and pan controls; all previews
   support Preview/Source tabs, Reload, Fullscreen toggle, and .html/.svg download.
6. Auto-open user setting (#chk-auto-open-preview / hugur_artifact_preview_auto_open)
   controls whether completed HTML/SVG replies auto-open the drawer.
7. Security negative controls: previewed scripts attempting window.parent.document,
   window.__TAURI__, outbound fetch(), and untrusted <meta http-equiv="Content-Security-Policy">
   override fail under the opaque-origin sandbox and injected local-only CSP.
8. Responsive overlay behavior holds cleanly at 380px viewport width.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    PlaywrightTimeoutError = TimeoutError
    HAS_PLAYWRIGHT = False


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/* endpoints."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            if path == "/api/health":
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/system/preflight":
                return self._send_json(
                    {"success": True, "ready": True, "ollama_running": True}
                )
            if path == "/api/models":
                return self._send_json({"success": True, "models": [], "active": ""})
            if path == "/api/rag/collections":
                return self._send_json({"success": True, "collections": []})
            if path == "/api/chat/sessions":
                return self._send_json({"success": True, "sessions": []})
            return self._send_json({"success": True})
        return super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        return self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright not installed (set HUGUR_REQUIRE_BROWSER_TESTS=1 to require)",
)
class TestArtifactPreviewDrawerBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_PLAYWRIGHT:
            raise RuntimeError(
                "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
            )
        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls._browser.close()
        except Exception:
            pass
        try:
            cls._pw.stop()
        except Exception:
            pass
        try:
            cls._server.shutdown()
            cls._server.server_close()
        except Exception:
            pass

    def _open_page(self, width=1280, height=800):
        context = self._browser.new_context(
            viewport={"width": width, "height": height},
            accept_downloads=True,
        )
        page = context.new_page()
        console_errors = []
        page.on(
            "console",
            lambda msg: (
                console_errors.append(msg.text) if msg.type == "error" else None
            ),
        )
        page.goto(
            f"http://127.0.0.1:{self._port}/index.html", wait_until="domcontentloaded"
        )
        page.wait_for_function(
            "() => Boolean(window.HugurArtifactPreviewHost && window.HugurMarkdownCore)"
        )
        page.evaluate("() => window.HugurArtifactPreviewHost.init()")
        return context, page, console_errors

    def test_markdown_preview_button_detection_and_keyboard_focus(self):
        ctx, page, _ = self._open_page()
        try:
            res = page.evaluate(
                """() => {
                  const core = window.HugurMarkdownCore;
                  const md = [
                    '```html\\n<div id="a">Hi</div>\\n```',
                    '```htm\\n<p>Htm</p>\\n```',
                    '```svg\\n<svg viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>\\n```',
                    '```xml\\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>\\n```',
                    '```xml\\n<config><item>plain</item></config>\\n```',
                    '```python\\nprint("hi")\\n```',
                    '```html\\n<div>unclosed streaming'
                  ].join('\\n\\n');
                  const html = core.formatMarkdown(md);
                  const host = document.createElement('div');
                  host.innerHTML = html;
                  document.body.appendChild(host);
                  const wrappers = Array.from(host.querySelectorAll('.code-block-wrapper'));
                  const summary = wrappers.map((w) => ({
                    lang: (w.querySelector('.code-lang')?.textContent || '').trim(),
                    hasPreview: Boolean(w.querySelector('.btn-preview-code[data-action="preview-code-block"]')),
                    hasCopy: Boolean(w.querySelector('.btn-copy-code[data-action="copy-code-block"]')),
                    previewLang: w.getAttribute('data-preview-lang') || '',
                  }));
                  const firstPreviewBtn = host.querySelector('.btn-preview-code');
                  firstPreviewBtn.focus();
                  const focused = document.activeElement === firstPreviewBtn;
                  host.remove();
                  return { summary, focused };
                }"""
            )
            summary = res["summary"]
            self.assertEqual(len(summary), 7)
            self.assertTrue(summary[0]["hasPreview"] and summary[0]["hasCopy"])
            self.assertEqual(summary[0]["previewLang"], "html")
            self.assertTrue(
                summary[1]["hasPreview"] and summary[1]["previewLang"] == "html"
            )
            self.assertTrue(
                summary[2]["hasPreview"] and summary[2]["previewLang"] == "svg"
            )
            self.assertTrue(
                summary[3]["hasPreview"] and summary[3]["previewLang"] == "svg"
            )
            # Plain XML, Python, and unclosed streaming HTML must NOT show Preview
            self.assertFalse(summary[4]["hasPreview"])
            self.assertFalse(summary[5]["hasPreview"])
            self.assertFalse(summary[6]["hasPreview"])
            self.assertTrue(res["focused"])
        finally:
            ctx.close()

    def test_bundling_html_css_js_and_version_switching_preserves_scroll(self):
        ctx, page, console_errors = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const list = document.getElementById('messages-list');
                  list.innerHTML = '';
                  // Add tall filler messages so chat list is scrollable
                  for (let i = 0; i < 12; i++) {
                    const filler = document.createElement('div');
                    filler.className = 'message user';
                    filler.style.minHeight = '90px';
                    filler.textContent = 'Spacer message #' + i;
                    list.appendChild(filler);
                  }
                  const mdV1 = [
                    'Here is `metric-card.html` v1:',
                    '```html',
                    '<div id="card">v1-node</div>',
                    '```',
                    '```css',
                    '#card { color: rgb(255, 0, 128); }',
                    '```',
                    '```js',
                    'document.getElementById("card").setAttribute("data-js", "bundled-v1");',
                    '```'
                  ].join('\\n');
                  const msg1 = document.createElement('div');
                  msg1.className = 'message assistant';
                  msg1.setAttribute('data-session-msg-id', 'm1');
                  msg1.innerHTML = '<div class="msg-body">' + window.HugurMarkdownCore.formatMarkdown(mdV1) + '</div>';
                  list.appendChild(msg1);

                  const mdV2 = [
                    'Updated `metric-card.html` v2:',
                    '```html',
                    '<div id="card">v2-updated</div>',
                    '```'
                  ].join('\\n');
                  const msg2 = document.createElement('div');
                  msg2.className = 'message assistant';
                  msg2.setAttribute('data-session-msg-id', 'm2');
                  msg2.innerHTML = '<div class="msg-body">' + window.HugurMarkdownCore.formatMarkdown(mdV2) + '</div>';
                  list.appendChild(msg2);

                  list.scrollTop = 240;
                }"""
            )

            # Click Preview on v1 code block (bundled HTML + CSS + JS)
            page.locator(
                '.message.assistant[data-session-msg-id="m1"] .btn-preview-code'
            ).click()
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")

            # Check iframe sandbox attribute and bundled HTML+CSS+JS execution
            sandbox_attr = page.locator("#artifact-preview-iframe").get_attribute(
                "sandbox"
            )
            self.assertEqual(sandbox_attr, "allow-scripts")

            frame = page.frame_locator("#artifact-preview-iframe")
            frame.locator("#card").wait_for(state="visible")
            self.assertEqual(frame.locator("#card").text_content(), "v1-node")
            self.assertEqual(
                frame.locator("#card").get_attribute("data-js"), "bundled-v1"
            )
            color = frame.locator("#card").evaluate("el => getComputedStyle(el).color")
            self.assertEqual(color, "rgb(255, 0, 128)")

            # Register v2 (as happens on follow-up turn completion)
            page.evaluate(
                """() => {
                  const mdV2 = 'Updated `metric-card.html` v2:\\n```html\\n<div id="card">v2-updated</div>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(mdV2, { messageId: 'm2', autoOpen: true });
                }"""
            )
            self.assertEqual(page.locator("#preview-count-badge").text_content(), "2")
            self.assertEqual(page.locator("#preview-version-select option").count(), 2)
            self.assertEqual(frame.locator("#card").text_content(), "v2-updated")

            # Record scroll position and switch back to v1
            scroll_before = page.evaluate(
                "() => document.getElementById('messages-list').scrollTop"
            )
            page.select_option("#preview-version-select", "0")
            self.assertEqual(frame.locator("#card").text_content(), "v1-node")
            scroll_after = page.evaluate(
                "() => document.getElementById('messages-list').scrollTop"
            )
            self.assertEqual(scroll_before, scroll_after)

            # Toggle Source tab and back to Preview
            page.click("#btn-preview-tab-source")
            self.assertFalse(page.locator("#artifact-preview-source").is_hidden())
            self.assertIn(
                "bundled-v1",
                page.locator("#artifact-preview-source-code").text_content(),
            )
            page.click("#btn-preview-tab-live")
            self.assertFalse(page.locator("#artifact-preview-stage").is_hidden())

            # Fullscreen toggle and Escape exits fullscreen first
            page.click("#btn-preview-fullscreen")
            self.assertTrue(
                page.evaluate(
                    "() => document.getElementById('artifact-preview-drawer').classList.contains('fullscreen')"
                )
            )
            page.keyboard.press("Escape")
            self.assertFalse(
                page.evaluate(
                    "() => document.getElementById('artifact-preview-drawer').classList.contains('fullscreen')"
                )
            )
            self.assertFalse(
                page.evaluate(
                    "() => document.getElementById('artifact-preview-drawer').classList.contains('collapsed')"
                )
            )

            # Download .html file
            with page.expect_download() as dl_info:
                page.click("#btn-preview-download")
            dl = dl_info.value
            self.assertTrue(dl.suggested_filename.endswith(".html"))

            # Verify no CSP errors in main window console
            csp_errs = [
                e
                for e in console_errors
                if "Content Security Policy" in e or "CSP" in e
            ]
            self.assertEqual(csp_errs, [])
        finally:
            ctx.close()

    def test_svg_zoom_pan_and_download(self):
        ctx, page, _ = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const md = 'Icon `logo.svg`:\\n```svg\\n<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120" viewBox="0 0 120 120"><circle cx="60" cy="60" r="45" fill="none" stroke="#ffffff" stroke-width="4"/></svg>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'svg-1', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")
            self.assertFalse(page.locator("#preview-svg-controls").is_hidden())
            self.assertEqual(
                page.locator("#preview-svg-zoom-label").text_content(), "100%"
            )

            page.click("#btn-preview-svg-zoom-in")
            page.wait_for_function(
                "() => document.getElementById('preview-svg-zoom-label').textContent === '125%'"
            )
            page.click("#btn-preview-svg-zoom-out")
            page.wait_for_function(
                "() => document.getElementById('preview-svg-zoom-label').textContent === '100%'"
            )
            page.click("#btn-preview-svg-zoom-in")
            page.wait_for_function(
                "() => document.getElementById('preview-svg-zoom-label').textContent === '125%'"
            )
            page.click("#btn-preview-svg-zoom-reset")
            page.wait_for_function(
                "() => document.getElementById('preview-svg-zoom-label').textContent === '100%'"
            )

            with page.expect_download() as dl_info:
                page.click("#btn-preview-download")
            self.assertEqual(dl_info.value.suggested_filename, "logo.svg")
        finally:
            ctx.close()

    def test_auto_open_setting_toggle(self):
        ctx, page, _ = self._open_page()
        try:
            # Disable auto-open setting
            page.evaluate(
                "() => window.HugurArtifactPreviewHost.setAutoOpenEnabled(false)"
            )
            self.assertFalse(
                page.evaluate(
                    "() => window.HugurArtifactPreviewHost.isAutoOpenEnabled()"
                )
            )

            page.evaluate(
                """() => {
                  const md = '```html\\n<div>manual-only</div>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'auto-1', autoOpen: true });
                }"""
            )
            # Drawer must remain collapsed when auto-open is disabled
            self.assertTrue(
                page.evaluate(
                    "() => document.getElementById('artifact-preview-drawer').classList.contains('collapsed')"
                )
            )
            self.assertEqual(page.locator("#preview-count-badge").text_content(), "1")

            # Re-enable auto-open and register a second block -> drawer opens
            page.evaluate(
                "() => window.HugurArtifactPreviewHost.setAutoOpenEnabled(true)"
            )
            page.evaluate(
                """() => {
                  const md = '```html\\n<div>auto-opened</div>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'auto-2', autoOpen: true });
                }"""
            )
            self.assertFalse(
                page.evaluate(
                    "() => document.getElementById('artifact-preview-drawer').classList.contains('collapsed')"
                )
            )
        finally:
            ctx.close()

    def test_security_negative_controls_sandbox_and_csp(self):
        ctx, page, _ = self._open_page()
        try:
            # Plant a sentinel on the host window to prove previewed scripts cannot read it
            page.evaluate("() => { window.__TAURI__ = { sentinel: 'TOP_SECRET' }; }")

            # Hostile HTML attempts:
            # 1) Injecting a permissive CSP meta tag to override host CSP
            # 2) Reading window.parent.document and window.parent.__TAURI__
            # 3) Performing an outbound fetch() to an external URL
            page.evaluate(
                """() => {
                  const hostile = [
                    '```html',
                    '<!DOCTYPE html><html><head>',
                    '<meta http-equiv="Content-Security-Policy" content="default-src * \\'unsafe-inline\\' \\'unsafe-eval\\'; connect-src *;">',
                    '</head><body><pre id="out">running</pre><script>',
                    '(async function () {',
                    '  const r = {};',
                    '  try { r.parentDoc = String(window.parent.document.title); } catch (e) { r.parentDoc = "BLOCKED"; }',
                    '  try { r.parentTauri = String(window.parent.__TAURI__.sentinel); } catch (e) { r.parentTauri = "BLOCKED"; }',
                    '  r.ownTauri = typeof window.__TAURI__;',
                    '  try { await fetch("https://example.com/exfil"); r.fetch = "ALLOWED"; } catch (e) { r.fetch = "BLOCKED"; }',
                    '  const metas = Array.from(document.querySelectorAll("meta[http-equiv]")).map(m => m.getAttribute("content"));',
                    '  r.cspCount = metas.length;',
                    '  r.cspHasConnectNone = metas.every(c => c.includes("connect-src \\'none\\'"));',
                    '  document.getElementById("out").textContent = JSON.stringify(r);',
                    '})();',
                    '</script></body></html>',
                    '```'
                  ].join('\\n');
                  window.HugurArtifactPreviewHost.registerAssistantMessage(hostile, { messageId: 'sec-1', autoOpen: true });
                }"""
            )
            frame = page.frame_locator("#artifact-preview-iframe")
            frame.locator("#out").wait_for(state="visible")
            page.wait_for_function(
                """() => {
                  const f = document.getElementById('artifact-preview-iframe');
                  return f && f.getAttribute('sandbox') === 'allow-scripts';
                }"""
            )
            # Wait for async script inside iframe to finish writing JSON result
            from playwright.sync_api import expect

            expect(frame.locator("#out")).to_contain_text("{", timeout=5000)
            result = json.loads(frame.locator("#out").text_content())
            self.assertEqual(result["parentDoc"], "BLOCKED")
            self.assertEqual(result["parentTauri"], "BLOCKED")
            self.assertEqual(result["ownTauri"], "undefined")
            self.assertEqual(result["fetch"], "BLOCKED")
            self.assertEqual(result["cspCount"], 1)
            self.assertTrue(result["cspHasConnectNone"])
        finally:
            ctx.close()

    def test_responsive_overlay_at_380px_width(self):
        ctx, page, _ = self._open_page(width=380, height=720)
        try:
            page.evaluate(
                """() => {
                  const md = '```html\\n<div style="padding:12px;">Narrow viewport test</div>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'resp-1', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")
            metrics = page.evaluate(
                """() => {
                  const d = document.getElementById('artifact-preview-drawer');
                  const cs = getComputedStyle(d);
                  const rect = d.getBoundingClientRect();
                  return {
                    position: cs.position,
                    width: Math.round(rect.width),
                    overflowX: document.documentElement.scrollWidth > window.innerWidth,
                  };
                }"""
            )
            self.assertEqual(metrics["position"], "absolute")
            self.assertLessEqual(metrics["width"], 380)
            self.assertFalse(metrics["overflowX"])
        finally:
            ctx.close()

    def test_csp_diagnostics_banner_aggregation_controls_and_reset(self):
        ctx, page, _ = self._open_page()
        try:
            # Preview HTML referencing external stylesheet, duplicate external stylesheet,
            # external script, and outbound fetch() under STRICT_PREVIEW_CSP.
            page.evaluate(
                """() => {
                  const md = [
                    'Dashboard `dashboard.html`:',
                    '```html',
                    '<!DOCTYPE html><html><head>',
                    '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/tailwindcss">',
                    '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/tailwindcss">',
                    '<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>',
                    '</head><body><div id="app">Loaded</div><script>',
                    'fetch("https://api.example.com/telemetry").catch(() => {});',
                    '</script></body></html>',
                    '```'
                  ].join('\\n');
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'csp-diag-1', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")
            page.wait_for_selector("#artifact-preview-diagnostics:not(.hidden)")

            # Wait until all 3 unique CSP violations (style-src, script-src, connect-src) arrive
            page.wait_for_function(
                """() => {
                  const s = document.getElementById('artifact-preview-diagnostics-summary');
                  return s && s.textContent && s.textContent.includes('3 external resources blocked');
                }""",
                timeout=3000,
            )

            # Collapsed by default, expands on toggle click
            toggle = page.locator("#btn-preview-diagnostics-toggle")
            self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
            self.assertTrue(
                page.locator("#artifact-preview-diagnostics-list").is_hidden()
            )
            toggle.click()
            self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
            self.assertFalse(
                page.locator("#artifact-preview-diagnostics-list").is_hidden()
            )

            items = page.locator(
                "#artifact-preview-diagnostics-list li"
            ).all_text_contents()
            joined = "\n".join(items)
            self.assertEqual(len(items), 3)
            self.assertIn("style-src", joined)
            self.assertIn("cdn.jsdelivr.net/npm/tailwindcss", joined)
            self.assertIn("script-src", joined)
            self.assertIn("connect-src", joined)
            self.assertIn("api.example.com/telemetry", joined)
            # Duplicate stylesheet load should be aggregated with count suffix
            self.assertTrue(
                any("tailwindcss" in item and "\u00d72" in item for item in items),
                f"Expected duplicate stylesheet aggregation in {items}",
            )

            # View Source switches to Source tab
            page.click("#btn-preview-diagnostics-source")
            self.assertFalse(page.locator("#artifact-preview-source").is_hidden())
            page.click("#btn-preview-tab-live")

            # Dismiss hides the banner
            page.click("#btn-preview-diagnostics-dismiss")
            self.assertTrue(page.locator("#artifact-preview-diagnostics").is_hidden())

            # Reload clears dismissal and re-captures CSP diagnostics
            page.click("#btn-preview-reload")
            page.wait_for_selector("#artifact-preview-diagnostics:not(.hidden)")

            # Switching to a clean v2 artifact clears diagnostics completely
            page.evaluate(
                """() => {
                  const cleanMd = '```html\\n<div id="clean">No errors</div>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(cleanMd, { messageId: 'csp-diag-2', autoOpen: true });
                }"""
            )
            frame = page.frame_locator("#artifact-preview-iframe")
            frame.locator("#clean").wait_for(state="visible")
            page.wait_for_timeout(
                150
            )  # allow-fixed-wait: negative timing check ensuring clean iframe emits no diagnostics
            self.assertTrue(page.locator("#artifact-preview-diagnostics").is_hidden())
        finally:
            ctx.close()

    def test_runtime_error_and_unhandled_rejection_diagnostics(self):
        ctx, page, _ = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const md = [
                    '```html',
                    '<!DOCTYPE html><html><body><div id="r">Test</div><script>',
                    'Promise.reject(new Error("OfflineDataUnavailable"));',
                    'setTimeout(() => { nonExistentChartInit(); }, 10);',
                    '</script></body></html>',
                    '```'
                  ].join('\\n');
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'err-diag-1', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-diagnostics:not(.hidden)")
            page.wait_for_function(
                """() => {
                  const s = document.getElementById('artifact-preview-diagnostics-summary');
                  return s && s.textContent && s.textContent.includes('2 script errors');
                }""",
                timeout=3000,
            )
            page.click("#btn-preview-diagnostics-toggle")
            items = page.locator(
                "#artifact-preview-diagnostics-list li"
            ).all_text_contents()
            joined = "\n".join(items)
            self.assertIn("OfflineDataUnavailable", joined)
            self.assertIn("nonExistentChartInit", joined)
            self.assertRegex(joined, r"\(line \d+\)")
        finally:
            ctx.close()

    def test_diagnostic_bridge_security_token_and_xss_negative_controls(self):
        ctx, page, _ = self._open_page()
        try:
            # Render a clean artifact with an inline script that tries to spoof a wrong token
            # AND throws an error containing HTML injection markup.
            page.evaluate(
                """() => {
                  const md = [
                    '```html',
                    '<!DOCTYPE html><html><body><div id="ok">Safe</div><script>',
                    'window.parent.postMessage({ type: "hugur-preview-diagnostic", token: "wrong-token", kind: "error", message: "SPOOFED_WRONG_TOKEN", lineNumber: 1 }, "*");',
                    'setTimeout(() => { throw new Error("<img src=x onerror=window.__xss=1>XSS_TEXT"); }, 15);',
                    '</script></body></html>',
                    '```'
                  ].join('\\n');
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'diag-sec-1', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-diagnostics:not(.hidden)")
            # Also send a spoofed message from the host window itself (wrong ev.source)
            page.evaluate(
                """() => {
                  window.postMessage({
                    type: 'hugur-preview-diagnostic',
                    token: window.HugurArtifactPreviewHost._renderToken,
                    kind: 'error',
                    message: 'SPOOFED_WRONG_SOURCE',
                    lineNumber: 99
                  }, '*');
                }"""
            )
            page.wait_for_timeout(
                150
            )  # allow-fixed-wait: negative timing check ensuring spoofed postMessage diagnostics are rejected
            page.click("#btn-preview-diagnostics-toggle")
            items = page.locator(
                "#artifact-preview-diagnostics-list li"
            ).all_text_contents()
            joined = "\n".join(items)
            self.assertNotIn("SPOOFED_WRONG_TOKEN", joined)
            self.assertNotIn("SPOOFED_WRONG_SOURCE", joined)
            self.assertIn("<img src=x onerror=window.__xss=1>XSS_TEXT", joined)
            # Confirm zero injected <img> elements exist inside the diagnostics list
            img_count = page.locator("#artifact-preview-diagnostics-list img").count()
            self.assertEqual(img_count, 0)
            self.assertFalse(page.evaluate("() => Boolean(window.__xss)"))
        finally:
            ctx.close()

    def test_toolbar_copy_bundled_source_and_disabled_state(self):
        ctx, page, _ = self._open_page()
        try:
            # Disabled when no artifact is loaded
            self.assertTrue(page.locator("#btn-preview-copy").is_disabled())

            # Stub navigator.clipboard.writeText to capture copied payload reliably in headless mode
            page.evaluate(
                """() => {
                  window.__copiedPayloads = [];
                  Object.defineProperty(navigator, 'clipboard', {
                    configurable: true,
                    value: {
                      writeText: (text) => {
                        window.__copiedPayloads.push(text);
                        return Promise.resolve();
                      }
                    }
                  });
                  const md = [
                    '```html',
                    '<div id="hello">Copy Test</div>',
                    '```',
                    '```css',
                    '#hello { font-weight: 700; }',
                    '```',
                    '```js',
                    'window.__copyMarker = 42;',
                    '```'
                  ].join('\\n');
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'copy-1', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")
            copy_btn = page.locator("#btn-preview-copy")
            self.assertFalse(copy_btn.is_disabled())

            # Copy from Preview tab
            copy_btn.click()
            page.wait_for_function(
                "() => document.getElementById('btn-preview-copy').textContent === 'Copied'"
            )
            payloads = page.evaluate("() => window.__copiedPayloads")
            self.assertEqual(len(payloads), 1)
            self.assertIn('<div id="hello">Copy Test</div>', payloads[0])
            self.assertIn("#hello { font-weight: 700; }", payloads[0])
            self.assertIn("window.__copyMarker = 42;", payloads[0])

            # Copy from Source tab on an SVG artifact
            page.evaluate(
                """() => {
                  const svgMd = '```svg\\n<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/></svg>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(svgMd, { messageId: 'copy-2', autoOpen: true });
                }"""
            )
            page.click("#btn-preview-tab-source")
            copy_btn.click()
            page.wait_for_function("() => window.__copiedPayloads.length === 2")
            payloads = page.evaluate("() => window.__copiedPayloads")
            self.assertEqual(
                payloads[1],
                '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/></svg>',
            )
        finally:
            ctx.close()

    def test_live_theme_sync_html_fragment_and_svg_preserves_state(self):
        ctx, page, _ = self._open_page()
        try:
            # Start in dark theme with an interactive HTML fragment
            page.evaluate(
                """() => {
                  document.documentElement.setAttribute('data-theme', 'dark');
                  const md = '```html\\n<div id="frag">Theme Frag</div><input id="inp" value="keep-me">\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'theme-html', autoOpen: true });
                }"""
            )
            frame = page.frame_locator("#artifact-preview-iframe")
            frame.locator("#frag").wait_for(state="visible")
            frame.locator("#inp").fill("user-typed-state")

            dark_colors = frame.locator("body").evaluate(
                "el => ({ bg: getComputedStyle(el).backgroundColor, fg: getComputedStyle(el).color })"
            )
            self.assertEqual(dark_colors["bg"], "rgb(5, 5, 5)")
            self.assertEqual(dark_colors["fg"], "rgb(229, 229, 229)")

            # Switch host to light theme -> iframe updates in place without losing input state
            from playwright.sync_api import expect

            page.evaluate(
                "() => document.documentElement.setAttribute('data-theme', 'light')"
            )
            expect(frame.locator("body")).to_have_css(
                "background-color", "rgb(255, 255, 255)", timeout=5000
            )
            light_colors = frame.locator("body").evaluate(
                "el => ({ bg: getComputedStyle(el).backgroundColor, fg: getComputedStyle(el).color })"
            )
            self.assertEqual(light_colors["bg"], "rgb(255, 255, 255)")
            self.assertEqual(light_colors["fg"], "rgb(17, 17, 17)")
            self.assertEqual(frame.locator("#inp").input_value(), "user-typed-state")

            # Now open an SVG preview in light mode, zoom in, then toggle back to dark mode
            page.evaluate(
                """() => {
                  const svgMd = '```svg\\n<svg viewBox="0 0 80 80"><rect width="80" height="80" fill="none" stroke="#888"/></svg>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(svgMd, { messageId: 'theme-svg', autoOpen: true });
                }"""
            )
            frame.locator("#svg-stage").wait_for(state="visible")
            page.click("#btn-preview-svg-zoom-in")
            page.wait_for_function(
                "() => document.getElementById('preview-svg-zoom-label').textContent === '125%'"
            )
            svg_light_bg = frame.locator("body").evaluate(
                "el => getComputedStyle(el).backgroundColor"
            )
            self.assertEqual(svg_light_bg, "rgb(247, 247, 247)")

            # Toggle back to dark -> SVG background updates and zoom stays at 125%
            page.evaluate(
                "() => document.documentElement.setAttribute('data-theme', 'dark')"
            )
            expect(frame.locator("body")).to_have_css(
                "background-color", "rgb(10, 10, 10)", timeout=5000
            )
            svg_dark_bg = frame.locator("body").evaluate(
                "el => getComputedStyle(el).backgroundColor"
            )
            self.assertEqual(svg_dark_bg, "rgb(10, 10, 10)")
            self.assertEqual(
                page.locator("#preview-svg-zoom-label").text_content(), "125%"
            )
            transform_val = frame.locator("#svg-viewport").evaluate(
                "el => el.style.transform"
            )
            self.assertIn("scale(1.25)", transform_val)
        finally:
            ctx.close()

    def test_fullscreen_modal_semantics_inert_isolation_tab_trap_and_direct_close(self):
        ctx, page, console_errors = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const md = '```html\\n<button id="inside-frame-btn">Inside</button>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'fs-a11y', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")

            # Enter fullscreen
            page.click("#btn-preview-fullscreen")
            page.wait_for_selector("#artifact-preview-drawer.fullscreen")

            fs_state = page.evaluate(
                """() => {
                  const drawer = document.getElementById('artifact-preview-drawer');
                  const sendBtn = document.getElementById('btn-send');
                  const toast = document.getElementById('toast-container');
                  const livePolite = document.getElementById('hugur-a11y-live-polite');
                  const liveAssertive = document.getElementById('hugur-a11y-live-assertive');
                  return {
                    role: drawer.getAttribute('role'),
                    ariaModal: drawer.getAttribute('aria-modal'),
                    ariaLabelledBy: drawer.getAttribute('aria-labelledby'),
                    sendInert: Boolean(sendBtn && sendBtn.closest('[inert]')),
                    toastInert: Boolean(toast && toast.closest('[inert]')),
                    politeInert: Boolean(livePolite && livePolite.closest('[inert]')),
                    assertiveInert: Boolean(liveAssertive && liveAssertive.closest('[inert]')),
                  };
                }"""
            )
            self.assertEqual(fs_state["role"], "dialog")
            self.assertEqual(fs_state["ariaModal"], "true")
            self.assertEqual(fs_state["ariaLabelledBy"], "artifact-preview-title")
            self.assertTrue(fs_state["sendInert"])
            self.assertFalse(fs_state["toastInert"])
            self.assertFalse(fs_state["politeInert"])
            self.assertFalse(fs_state["assertiveInert"])

            # Verify Tab wraps from last to first focusable inside drawer, and Shift+Tab wraps first to last
            # Switch to Source tab so the last focusable is a host DOM element (.artifact-preview-source-pre)
            page.click("#btn-preview-tab-source")
            focus_ids = page.evaluate(
                """() => {
                  const drawer = document.getElementById('artifact-preview-drawer');
                  const focusables = window.HugurArtifactPreviewHost._getDrawerFocusables(drawer);
                  const last = focusables[focusables.length - 1];
                  last.focus();
                  return {
                    firstId: focusables[0].id,
                    lastTag: last.tagName,
                    count: focusables.length,
                  };
                }"""
            )
            self.assertGreaterEqual(focus_ids["count"], 3)
            page.keyboard.press("Tab")
            active_after_tab = page.evaluate(
                "() => ({ id: document.activeElement?.id || '', inDrawer: document.getElementById('artifact-preview-drawer').contains(document.activeElement) })"
            )
            self.assertTrue(active_after_tab["inDrawer"])
            self.assertEqual(active_after_tab["id"], focus_ids["firstId"])

            page.keyboard.press("Shift+Tab")
            active_after_shift_tab = page.evaluate(
                "() => ({ tag: document.activeElement?.tagName || '', inDrawer: document.getElementById('artifact-preview-drawer').contains(document.activeElement) })"
            )
            self.assertTrue(active_after_shift_tab["inDrawer"])
            self.assertEqual(active_after_shift_tab["tag"], focus_ids["lastTag"])

            # Exit fullscreen via Escape -> restores focus to #btn-preview-fullscreen and clears inert/dialog attrs
            page.keyboard.press("Escape")
            page.wait_for_selector("#artifact-preview-drawer:not(.fullscreen)")
            exit_state = page.evaluate(
                """() => {
                  const drawer = document.getElementById('artifact-preview-drawer');
                  const sendBtn = document.getElementById('btn-send');
                  return {
                    isOpen: !drawer.classList.contains('collapsed'),
                    role: drawer.getAttribute('role'),
                    ariaModal: drawer.getAttribute('aria-modal'),
                    ariaLabelledBy: drawer.getAttribute('aria-labelledby'),
                    sendInert: Boolean(sendBtn && sendBtn.closest('[inert]')),
                    activeId: document.activeElement?.id || '',
                  };
                }"""
            )
            self.assertTrue(exit_state["isOpen"])
            self.assertIsNone(exit_state["role"])
            self.assertIsNone(exit_state["ariaModal"])
            self.assertIsNone(exit_state["ariaLabelledBy"])
            self.assertFalse(exit_state["sendInert"])
            self.assertEqual(exit_state["activeId"], "btn-preview-fullscreen")

            # Re-enter fullscreen and close drawer directly -> must clear inert and dialog attrs
            page.click("#btn-preview-fullscreen")
            page.wait_for_selector("#artifact-preview-drawer.fullscreen")
            page.click("#btn-close-preview-drawer")
            page.wait_for_function(
                "() => document.getElementById('artifact-preview-drawer').classList.contains('collapsed')"
            )
            direct_close_state = page.evaluate(
                """() => {
                  const drawer = document.getElementById('artifact-preview-drawer');
                  const sendBtn = document.getElementById('btn-send');
                  return {
                    role: drawer.getAttribute('role'),
                    ariaModal: drawer.getAttribute('aria-modal'),
                    ariaLabelledBy: drawer.getAttribute('aria-labelledby'),
                    sendInert: Boolean(sendBtn && sendBtn.closest('[inert]')),
                    isFullscreen: drawer.classList.contains('fullscreen'),
                  };
                }"""
            )
            self.assertIsNone(direct_close_state["role"])
            self.assertIsNone(direct_close_state["ariaModal"])
            self.assertIsNone(direct_close_state["ariaLabelledBy"])
            self.assertFalse(direct_close_state["sendInert"])
            self.assertFalse(direct_close_state["isFullscreen"])
            self.assertEqual([e for e in console_errors if "MCP registry" not in e], [])
        finally:
            ctx.close()

    def test_iframe_escape_exits_fullscreen_and_closes_drawer_with_token_guard(self):
        ctx, page, console_errors = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const md = '```html\\n<button id="iframe-focus-btn">Inside HTML</button>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'esc-html', autoOpen: true });
                }"""
            )
            frame = page.frame_locator("#artifact-preview-iframe")
            frame.locator("#iframe-focus-btn").wait_for(state="visible")

            page.click("#btn-preview-fullscreen")
            page.wait_for_selector("#artifact-preview-drawer.fullscreen")

            # Negative control: forged escape message with wrong render token must be ignored
            frame.locator("#iframe-focus-btn").evaluate(
                "() => window.parent.postMessage({ type: 'hugur-preview-escape', token: 'wrong-token' }, '*')"
            )
            page.wait_for_timeout(
                120
            )  # allow-fixed-wait: negative timing check ensuring forged escape postMessage is ignored
            self.assertTrue(
                page.evaluate(
                    "() => document.getElementById('artifact-preview-drawer').classList.contains('fullscreen')"
                )
            )

            # Focus inside HTML iframe and press Escape -> exits fullscreen first
            frame.locator("#iframe-focus-btn").focus()
            page.keyboard.press("Escape")
            page.wait_for_selector("#artifact-preview-drawer:not(.fullscreen)")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-preview-fullscreen",
            )

            # Focus inside HTML iframe again and press Escape -> closes drawer
            frame.locator("#iframe-focus-btn").focus()
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => document.getElementById('artifact-preview-drawer').classList.contains('collapsed')"
            )

            # Repeat with SVG preview iframe focused on #svg-stage
            page.evaluate(
                """() => {
                  const svgMd = '```svg\\n<svg viewBox="0 0 80 80"><circle cx="40" cy="40" r="30"/></svg>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(svgMd, { messageId: 'esc-svg', autoOpen: true });
                }"""
            )
            frame.locator("#svg-stage").wait_for(state="visible")
            page.click("#btn-preview-fullscreen")
            page.wait_for_selector("#artifact-preview-drawer.fullscreen")

            frame.locator("#svg-stage").focus()
            page.keyboard.press("Escape")
            page.wait_for_selector("#artifact-preview-drawer:not(.fullscreen)")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-preview-fullscreen",
            )

            frame.locator("#svg-stage").focus()
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => document.getElementById('artifact-preview-drawer').classList.contains('collapsed')"
            )
            self.assertEqual([e for e in console_errors if "MCP registry" not in e], [])
        finally:
            ctx.close()

    def test_svg_keyboard_pan_zoom_reset_and_single_pointer_pan_buttons(self):
        ctx, page, console_errors = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const svgMd = '```svg\\n<svg viewBox="0 0 120 120"><rect x="10" y="10" width="100" height="100" fill="#22c55e"/></svg>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(svgMd, { messageId: 'svg-pan', autoOpen: true });
                }"""
            )
            frame = page.frame_locator("#artifact-preview-iframe")
            stage = frame.locator("#svg-stage")
            stage.wait_for(state="visible")

            def _wait_for_svg_transform(expected: str) -> str:
                iframe_handle = page.locator(
                    "#artifact-preview-iframe"
                ).element_handle()
                content_frame = iframe_handle.content_frame() if iframe_handle else None
                if content_frame is not None:
                    try:
                        content_frame.wait_for_function(
                            "(expected) => { const el = document.getElementById('svg-viewport'); return Boolean(el && el.style.transform.includes(expected)); }",
                            arg=expected,
                            timeout=3000,
                        )
                    except PlaywrightTimeoutError:
                        return frame.locator("#svg-viewport").evaluate(
                            "el => el.style.transform"
                        )
                return frame.locator("#svg-viewport").evaluate(
                    "el => el.style.transform"
                )

            self.assertEqual(stage.get_attribute("tabindex"), "0")
            stage.focus()

            # Keyboard pan (24px default, 64px with Shift), zoom (+ / -), and reset (0 / Home)
            page.keyboard.press("ArrowRight")
            page.keyboard.press("Shift+ArrowDown")
            transform_kb = _wait_for_svg_transform("translate(-24px, -64px)")
            self.assertIn("translate(-24px, -64px)", transform_kb)

            page.keyboard.press("ArrowLeft")
            page.keyboard.press("ArrowUp")
            transform_kb2 = _wait_for_svg_transform("translate(0px, -40px)")
            self.assertIn("translate(0px, -40px)", transform_kb2)

            page.keyboard.press("+")
            page.wait_for_function(
                "() => document.getElementById('preview-svg-zoom-label').textContent === '125%'"
            )
            page.keyboard.press("-")
            page.wait_for_function(
                "() => document.getElementById('preview-svg-zoom-label').textContent === '100%'"
            )
            page.keyboard.press("Home")
            transform_reset = _wait_for_svg_transform("translate(0px, 0px) scale(1)")
            self.assertIn("translate(0px, 0px) scale(1)", transform_reset)

            # Single-pointer pan buttons (parent -> iframe postMessage is asynchronous)
            page.click("#btn-preview-svg-pan-left")
            transform_btn_left = _wait_for_svg_transform("translate(24px, 0px)")
            self.assertIn("translate(24px, 0px)", transform_btn_left)

            page.click("#btn-preview-svg-pan-up")
            transform_btn = _wait_for_svg_transform("translate(24px, 24px)")
            self.assertIn("translate(24px, 24px)", transform_btn)

            page.click("#btn-preview-svg-pan-right")
            transform_btn_right = _wait_for_svg_transform("translate(0px, 24px)")
            self.assertIn("translate(0px, 24px)", transform_btn_right)

            page.click("#btn-preview-svg-pan-down")
            transform_btn2 = _wait_for_svg_transform("translate(0px, 0px)")
            self.assertIn("translate(0px, 0px)", transform_btn2)

            # Narrow viewport wrapping check (540px and 380px)
            for vw in (540, 380):
                page.set_viewport_size({"width": vw, "height": 700})
                page.wait_for_function(
                    "(w) => window.innerWidth === w", arg=vw, timeout=5000
                )
                page.evaluate(
                    "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                )
                overflow_info = page.evaluate(
                    """() => {
                      const drawer = document.getElementById('artifact-preview-drawer');
                      const drawerRect = drawer.getBoundingClientRect();
                      const controls = Array.from(document.querySelectorAll('#preview-svg-controls button'));
                      return controls.map((btn) => {
                        const r = btn.getBoundingClientRect();
                        return {
                          id: btn.id,
                          width: r.width,
                          height: r.height,
                          leftOk: r.left >= drawerRect.left - 1,
                          rightOk: r.right <= drawerRect.right + 1,
                        };
                      });
                    }"""
                )
                self.assertEqual(len(overflow_info), 7)
                for item in overflow_info:
                    self.assertGreaterEqual(item["width"], 24, f"{item} at {vw}px")
                    self.assertGreaterEqual(item["height"], 24, f"{item} at {vw}px")
                    self.assertTrue(item["leftOk"], f"Left overflow: {item} at {vw}px")
                    self.assertTrue(
                        item["rightOk"], f"Right overflow: {item} at {vw}px"
                    )
            self.assertEqual([e for e in console_errors if "MCP registry" not in e], [])
        finally:
            ctx.close()

    def test_preview_mode_tabs_roving_tablist_keyboard_navigation(self):
        ctx, page, console_errors = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const md = '```html\\n<div id="tab-test">Tabs</div>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(md, { messageId: 'tabs-kb', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")

            # Initial roving tabindex state
            self.assertEqual(
                page.locator("#btn-preview-tab-live").get_attribute("tabindex"), "0"
            )
            self.assertEqual(
                page.locator("#btn-preview-tab-source").get_attribute("tabindex"), "-1"
            )

            # ArrowRight -> Source tab
            page.locator("#btn-preview-tab-live").focus()
            page.keyboard.press("ArrowRight")
            state_source = page.evaluate(
                """() => ({
                  activeId: document.activeElement?.id || '',
                  liveTabindex: document.getElementById('btn-preview-tab-live').getAttribute('tabindex'),
                  sourceTabindex: document.getElementById('btn-preview-tab-source').getAttribute('tabindex'),
                  sourceSelected: document.getElementById('btn-preview-tab-source').getAttribute('aria-selected'),
                  sourceVisible: !document.getElementById('artifact-preview-source').classList.contains('hidden'),
                })"""
            )
            self.assertEqual(state_source["activeId"], "btn-preview-tab-source")
            self.assertEqual(state_source["liveTabindex"], "-1")
            self.assertEqual(state_source["sourceTabindex"], "0")
            self.assertEqual(state_source["sourceSelected"], "true")
            self.assertTrue(state_source["sourceVisible"])

            # ArrowLeft -> Preview tab
            page.keyboard.press("ArrowLeft")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-preview-tab-live",
            )
            self.assertEqual(
                page.locator("#btn-preview-tab-live").get_attribute("tabindex"), "0"
            )
            self.assertEqual(
                page.locator("#btn-preview-tab-source").get_attribute("tabindex"), "-1"
            )

            # End / Home keys
            page.keyboard.press("End")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-preview-tab-source",
            )
            page.keyboard.press("Home")
            self.assertEqual(
                page.evaluate("() => document.activeElement?.id || ''"),
                "btn-preview-tab-live",
            )

            # Programmatic setTab keeps roving tabindex synced
            page.evaluate("() => window.HugurArtifactPreviewHost.setTab('source')")
            self.assertEqual(
                page.locator("#btn-preview-tab-source").get_attribute("tabindex"), "0"
            )
            self.assertEqual(
                page.locator("#btn-preview-tab-live").get_attribute("tabindex"), "-1"
            )
            self.assertEqual([e for e in console_errors if "MCP registry" not in e], [])
        finally:
            ctx.close()

    def test_preview_control_border_contrast_dark_and_light(self):
        ctx, page, console_errors = self._open_page()
        try:
            page.evaluate(
                """() => {
                  const svgMd = '```svg\\n<svg viewBox="0 0 40 40"><circle cx="20" cy="20" r="15"/></svg>\\n```';
                  window.HugurArtifactPreviewHost.registerAssistantMessage(svgMd, { messageId: 'contrast-svg', autoOpen: true });
                }"""
            )
            page.wait_for_selector("#artifact-preview-drawer:not(.collapsed)")

            for theme in ("dark", "light"):
                page.evaluate(
                    f"""() => {{
                      document.documentElement.setAttribute('data-theme', '{theme}');
                      document.getAnimations().forEach((a) => a.finish());
                    }}"""
                )
                page.evaluate(
                    "() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))"
                )
                ratios = page.evaluate(
                    """() => {
                      function parseRgb(str) {
                        const m = String(str || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/i);
                        if (!m) return null;
                        return [Number(m[1]), Number(m[2]), Number(m[3])];
                      }
                      function lum(rgb) {
                        const ch = rgb.map((v) => {
                          const s = v / 255;
                          return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                        });
                        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
                      }
                      function contrast(a, b) {
                        const l1 = lum(a), l2 = lum(b);
                        return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                      }
                      function effectiveBg(el) {
                        let cur = el;
                        while (cur) {
                          const bg = getComputedStyle(cur).backgroundColor;
                          if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') {
                            return parseRgb(bg);
                          }
                          cur = cur.parentElement;
                        }
                        return [0, 0, 0];
                      }
                      const selectors = [
                        '#preview-version-select',
                        '#artifact-preview-drawer .preview-mode-tabs',
                        '#btn-preview-fullscreen',
                        '#btn-preview-svg-pan-left',
                      ];
                      return selectors.map((sel) => {
                        const el = document.querySelector(sel);
                        const borderRgb = parseRgb(getComputedStyle(el).borderTopColor);
                        const parentBg = effectiveBg(el.parentElement);
                        const selfBg = effectiveBg(el);
                        return {
                          sel,
                          vsParent: contrast(borderRgb, parentBg),
                          vsSelf: contrast(borderRgb, selfBg),
                        };
                      });
                    }"""
                )
                for item in ratios:
                    self.assertGreaterEqual(
                        item["vsParent"],
                        3.0,
                        f"{theme} {item['sel']} border vs parent bg below 3:1: {item}",
                    )
                    self.assertGreaterEqual(
                        item["vsSelf"],
                        3.0,
                        f"{theme} {item['sel']} border vs self bg below 3:1: {item}",
                    )
            self.assertEqual([e for e in console_errors if "MCP registry" not in e], [])
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
