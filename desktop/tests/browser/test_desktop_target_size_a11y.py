"""Automated WCAG 2.2 SC 2.5.8 target-size & axe-core regression tests for HUGUR Desktop UI.

Verifies:
1. Static token & utility contracts:
   - ``--target-min-size: 24px`` is defined in ``desktop/ui/styles/tokens.css`` inside ``@layer tokens``.
   - ``.interactive-target-min`` and the base control minimum rule are defined in
     ``desktop/ui/styles/components.css`` inside ``@layer components``.
   - ``tools/axe/package.json`` and ``tools/axe/package-lock.json`` pin ``axe-core`` to an exact version.
2. Live Chromium bounding-box and axe-core ``target-size`` (``wcag258``) checks at ``1440x900``
   and ``1024x768`` in both ``dark`` and ``light`` themes:
   - All 21 tracked control classes render at ``>= 24x24`` CSS pixels.
   - ``.chat-history-row-buttons`` accommodates four 24px row buttons without clipping.
   - Toggle switches (``.hub-switch``, ``.dev-switch-btn``, ``.sd-switch``) reach 24px height
     with vertically centered knob alignment in both unchecked and checked states.
   - Zero axe-core ``target-size`` violations across all 8 desktop tabs, modals, popovers, and drawers.
   - Zero non-exempt visible interactive controls under 24x24 CSS pixels across all 8 tabs.
3. Negative control: injecting an undersized (14x14px) button adjacent to another control is
   caught by both the bounding-box gate and axe-core ``target-size``.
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
STYLES_DIR = UI_DIR / "styles"
TOKENS_CSS = STYLES_DIR / "tokens.css"
COMPONENTS_CSS = STYLES_DIR / "components.css"
AXE_DIR = REPO_ROOT / "tools" / "axe"
AXE_JS = AXE_DIR / "node_modules" / "axe-core" / "axe.min.js"

REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

MIN_TARGET_PX = 24.0
# Sub-pixel rounding tolerance for Chromium getBoundingClientRect()
SUBPIXEL_TOLERANCE = 0.05

DESKTOP_TABS: tuple[str, ...] = (
    "chat",
    "cowork",
    "projects",
    "skills",
    "models",
    "cloud",
    "developer",
    "settings",
)

VIEWPORTS: tuple[tuple[int, int], ...] = (
    (1440, 900),
    (1024, 768),
)

THEMES: tuple[str, ...] = ("dark", "light")

TRACKED_CONTROL_CLASSES: tuple[str, ...] = (
    "status-reconnect-btn",
    "btn-session-action",
    "current-chat-title",
    "rt-vram-gauge-btn",
    "vram-drawer-close",
    "vram-engine-unload-btn",
    "mem-pop-eject-btn",
    "command-palette-input",
    "command-palette-footer-link",
    "btn-params-reset",
    "btn-params-close",
    "log-filter-btn",
    "log-toolbar-btn",
    "rag-col-action-btn",
    "rag-file-delete",
    "hub-switch",
    "dev-switch-btn",
    "composer-context-summary-btn",
    "composer-context-toggle",
    "sd-close-btn",
    "sd-switch",
)

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and mocks /api/* endpoints for browser tests."""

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
                    {"success": True, "all_ready": True, "checks": []}
                )
            if path == "/api/models":
                return self._send_json({"success": True, "models": [], "installed": []})
            if path == "/api/cloud/models":
                return self._send_json({"success": True, "models": [], "providers": {}})
            return self._send_json({"success": True, "data": {}})
        return super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            self.rfile.read(length)
        return self._send_json({"success": True})


class TestDesktopTargetSizeStatic(unittest.TestCase):
    """Static verification of target-size CSS tokens, utilities, and axe-core pinning."""

    def test_target_min_size_token_defined_in_tokens_layer(self) -> None:
        css = TOKENS_CSS.read_text(encoding="utf-8")
        self.assertIn("@layer tokens", css)
        self.assertRegex(
            css,
            r"--target-min-size\s*:\s*24px\s*;",
            "desktop/ui/styles/tokens.css must define --target-min-size: 24px;",
        )

    def test_interactive_target_min_utility_defined_in_components_layer(self) -> None:
        from tests._ui_modules import read_all_components_css_source

        css = read_all_components_css_source()
        self.assertIn("@layer components", css)
        self.assertIn(".interactive-target-min", css)
        self.assertRegex(
            css,
            r"min-width\s*:\s*var\(--target-min-size\)\s*;",
            "components.css must apply min-width: var(--target-min-size);",
        )
        self.assertRegex(
            css,
            r"min-height\s*:\s*var\(--target-min-size\)\s*;",
            "components.css must apply min-height: var(--target-min-size);",
        )

    def test_axe_core_toolchain_is_exact_pinned_and_locked(self) -> None:
        pkg_path = AXE_DIR / "package.json"
        lock_path = AXE_DIR / "package-lock.json"
        self.assertTrue(pkg_path.is_file(), "Missing tools/axe/package.json")
        self.assertTrue(lock_path.is_file(), "Missing tools/axe/package-lock.json")

        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        version = pkg.get("devDependencies", {}).get("axe-core", "")
        self.assertRegex(
            version,
            r"^\d+\.\d+\.\d+$",
            f"axe-core must be pinned to an exact semver without ^/~, got {version!r}",
        )

        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        locked_entry = lock.get("packages", {}).get("node_modules/axe-core", {})
        self.assertEqual(
            locked_entry.get("version"),
            version,
            "tools/axe/package-lock.json axe-core version must match package.json",
        )


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "playwright is required for live browser target-size checks",
)
class TestDesktopTargetSizeBrowser(unittest.TestCase):
    """Live Chromium WCAG 2.2 SC 2.5.8 target-size and axe-core regression suite."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 is set, but playwright is not installed."
            )
        if not AXE_JS.is_file():
            raise AssertionError(
                f"Locked axe-core bundle not found at {AXE_JS}; run `npm ci --prefix tools/axe`."
            )

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-gpu"],
        )
        cls.context = cls.browser.new_context(
            viewport={"width": 1440, "height": 900},
            bypass_csp=True,
        )
        cls.page = cls.context.new_page()
        cls.page.add_init_script(
            f"window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{cls.port}';"
        )
        cls.page.goto(
            f"http://127.0.0.1:{cls.port}/index.html",
            wait_until="load",
            timeout=30000,
        )
        cls.page.evaluate(
            """() => {
                for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                    const el = document.getElementById(id);
                    if (el) {
                        el.classList.add('hidden');
                        el.style.display = 'none';
                    }
                }
                for (const el of document.querySelectorAll('[inert]')) {
                    if (!el.closest('.collapsed') && !el.classList.contains('collapsed')) {
                        el.removeAttribute('inert');
                    }
                }
                window.__HUGUR_API_BASE__ = window.location.origin;
            }"""
        )
        cls.page.add_script_tag(path=str(AXE_JS))
        cls.page.wait_for_function(
            "() => typeof window.axe === 'object'", timeout=10000
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.context.close()
            cls.browser.close()
        finally:
            cls.pw.stop()
            cls.server.shutdown()
            cls.server.server_close()

    def _set_viewport_and_theme(self, width: int, height: int, theme: str) -> None:
        self.page.set_viewport_size({"width": width, "height": height})
        self.page.evaluate(
            """(theme) => {
                document.documentElement.setAttribute('data-theme', theme);
            }""",
            theme,
        )

    def _switch_tab(self, tab_name: str) -> None:
        self.page.evaluate(
            """(tab) => {
                const btn = document.querySelector(`.nav-item[data-tab="${tab}"]`);
                if (btn) btn.click();
            }""",
            tab_name,
        )

    def _close_all_overlays(self) -> None:
        self.page.evaluate(
            """() => {
                const closeHidden = [
                    'vram-inspector-drawer',
                    'custom-model-menu',
                    'command-palette-modal',
                    'developer-log-drawer',
                ];
                for (const id of closeHidden) {
                    const el = document.getElementById(id);
                    if (el) {
                        el.classList.add('hidden');
                        el.style.display = '';
                        if (id === 'custom-model-menu') el.hidden = true;
                    }
                }
                const closeCollapsed = [
                    'chat-params-inspector',
                    'documents-drawer',
                    'security-verification-drawer',
                ];
                for (const id of closeCollapsed) {
                    const el = document.getElementById(id);
                    if (el) {
                        el.classList.add('collapsed');
                        el.setAttribute('aria-hidden', 'true');
                    }
                }
            }"""
        )

    def _run_axe_target_size(self) -> list[dict]:
        return self.page.evaluate(
            """async () => {
                const results = await window.axe.run(document, {
                    runOnly: { type: 'rule', values: ['target-size'] },
                });
                return (results.violations || []).map((v) => ({
                    id: v.id,
                    impact: v.impact,
                    nodes: (v.nodes || []).map((n) => ({
                        target: n.target,
                        html: (n.html || '').slice(0, 180),
                        failureSummary: n.failureSummary || '',
                    })),
                }));
            }"""
        )

    def _find_undersized_visible_controls(self) -> list[dict]:
        """Find visible, non-exempt interactive controls smaller than 24x24 CSS px."""
        return self.page.evaluate(
            """(minPx) => {
                const selector = [
                    'button',
                    '[role="button"]',
                    '[role="switch"]',
                    'select',
                    'summary',
                    'input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]):not([type="range"]):not([type="color"])',
                ].join(', ');
                const failures = [];
                for (const el of document.querySelectorAll(selector)) {
                    if (el.classList.contains('target-size-exempt')) continue;
                    if (el.closest('.hidden, [hidden], .collapsed, [aria-hidden="true"]')) continue;
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width === 0 || rect.height === 0) continue;
                    if (rect.width < minPx - 0.05 || rect.height < minPx - 0.05) {
                        failures.push({
                            tag: el.tagName.toLowerCase(),
                            id: el.id || '',
                            className: typeof el.className === 'string' ? el.className : '',
                            width: Number(rect.width.toFixed(2)),
                            height: Number(rect.height.toFixed(2)),
                        });
                    }
                }
                return failures;
            }""",
            MIN_TARGET_PX,
        )

    def _populate_and_measure_all_21_classes(self) -> dict[str, dict]:
        """Reveal each of the 11 surfaces and measure all 21 tracked control classes."""
        measurements: dict[str, dict] = {}

        def measure(cls_name: str, selector: str | None = None) -> None:
            sel = selector or f".{cls_name}"
            rect = self.page.evaluate(
                """(s) => {
                    const el = document.querySelector(s);
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    return {
                        width: Number(r.width.toFixed(2)),
                        height: Number(r.height.toFixed(2)),
                    };
                }""",
                sel,
            )
            self.assertIsNotNone(
                rect, f"Could not find element for .{cls_name} ({sel})"
            )
            measurements[cls_name] = rect

        self._close_all_overlays()
        self._switch_tab("chat")

        # 1. Sidebar footer reconnect button (.status-reconnect-btn)
        self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-bridge-reconnect');
                if (btn) btn.classList.remove('hidden');
            }"""
        )
        measure("status-reconnect-btn", "#btn-bridge-reconnect")

        # 2. Chat history session action buttons (.btn-session-action)
        self.page.evaluate(
            """() => {
                const list = document.getElementById('chat-history-list');
                if (!list) return;
                if (!document.getElementById('test-ts-chat-row')) {
                    const row = document.createElement('div');
                    row.className = 'chat-history-item active menu-open';
                    row.id = 'test-ts-chat-row';
                    row.innerHTML = `
                        <span class="chat-history-title">Target Size Audit Session</span>
                        <div class="chat-history-item-actions">
                            <div class="chat-history-row-buttons">
                                <button type="button" class="btn-session-action btn-pin-session" aria-label="Pin conversation">P</button>
                                <button type="button" class="btn-session-action btn-rename-session" aria-label="Rename conversation">R</button>
                                <button type="button" class="btn-session-action btn-export-session" aria-label="Export conversation">E</button>
                                <button type="button" class="btn-session-action btn-more-session" aria-label="More actions">M</button>
                            </div>
                            <button type="button" class="btn-delete-session" aria-label="Delete conversation">&times;</button>
                        </div>
                    `;
                    list.prepend(row);
                }
            }"""
        )
        measure("btn-session-action", "#test-ts-chat-row .btn-session-action")

        # 3. Current chat title (.current-chat-title)
        measure("current-chat-title", "#current-chat-title")

        # 4. Composer context bar (.composer-context-summary-btn, .composer-context-toggle)
        self.page.evaluate(
            """() => {
                const bar = document.getElementById('composer-context-bar');
                if (bar) bar.classList.remove('hidden');
            }"""
        )
        measure("composer-context-summary-btn")
        measure("composer-context-toggle")

        # 5. Runtime VRAM gauge button (.rt-vram-gauge-btn) + VRAM drawer (.vram-drawer-close, .vram-engine-unload-btn)
        # Inject and measure atomically so background runtime pollers cannot clear #vram-drawer-engines-list
        measure("rt-vram-gauge-btn", "#rt-vram-gauge-btn")
        vram_rects = self.page.evaluate(
            """() => {
                const drawer = document.getElementById('vram-inspector-drawer');
                if (drawer) drawer.classList.remove('hidden');
                const list = document.getElementById('vram-drawer-engines-list');
                if (list && !list.querySelector('.vram-engine-unload-btn')) {
                    list.innerHTML = `
                        <div class="vram-engine-card">
                            <div class="vram-engine-info">
                                <div class="vram-engine-name">ollama</div>
                                <div class="vram-engine-meta">llama3.2:3b</div>
                            </div>
                            <button type="button" class="vram-engine-unload-btn">Unload</button>
                        </div>
                    `;
                }
                const readRect = (el) => {
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    return {
                        width: Number(r.width.toFixed(2)),
                        height: Number(r.height.toFixed(2)),
                    };
                };
                return {
                    close: readRect(document.querySelector('#btn-vram-inspector-close')),
                    unload: readRect(
                        list ? list.querySelector('.vram-engine-unload-btn') : null
                    ),
                };
            }"""
        )
        self.assertIsNotNone(
            vram_rects.get("close"),
            "Could not find element for .vram-drawer-close (#btn-vram-inspector-close)",
        )
        self.assertIsNotNone(
            vram_rects.get("unload"),
            "Could not find element for .vram-engine-unload-btn (.vram-engine-unload-btn)",
        )
        measurements["vram-drawer-close"] = vram_rects["close"]
        measurements["vram-engine-unload-btn"] = vram_rects["unload"]
        self._close_all_overlays()

        # 6. Memory popover (.mem-pop-eject-btn) — inject and measure atomically so background pollers cannot clear it
        mem_rect = self.page.evaluate(
            """() => {
                const pop = document.getElementById('custom-model-menu');
                if (pop) {
                    pop.classList.remove('hidden');
                    pop.hidden = false;
                }
                const list = document.getElementById('mem-pop-engines-list');
                if (!list) return null;
                if (!list.querySelector('.mem-pop-eject-btn')) {
                    list.innerHTML = `
                        <div class="mem-pop-engine-row">
                            <span class="mem-pop-engine-meta">llama3.2</span>
                            <button type="button" class="mem-pop-eject-btn">Eject</button>
                        </div>
                    `;
                }
                const el = list.querySelector('.mem-pop-eject-btn');
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return {
                    width: Number(r.width.toFixed(2)),
                    height: Number(r.height.toFixed(2)),
                };
            }"""
        )
        self.assertIsNotNone(mem_rect, "Could not find element for .mem-pop-eject-btn")
        measurements["mem-pop-eject-btn"] = mem_rect
        self._close_all_overlays()

        # 7. Command palette (.command-palette-input, .command-palette-footer-link)
        self.page.evaluate(
            """() => {
                const modal = document.getElementById('command-palette-modal');
                if (modal) {
                    modal.classList.remove('hidden');
                    modal.style.display = 'flex';
                }
            }"""
        )
        measure("command-palette-input", "#command-palette-input")
        measure("command-palette-footer-link", "#btn-palette-open-shortcuts")
        self._close_all_overlays()

        # 8. Params inspector (.btn-params-reset, .btn-params-close)
        self.page.evaluate(
            """() => {
                const inspector = document.getElementById('chat-params-inspector');
                if (inspector) {
                    inspector.classList.remove('collapsed');
                    inspector.setAttribute('aria-hidden', 'false');
                }
            }"""
        )
        measure("btn-params-reset")
        measure("btn-params-close", "#btn-close-params-inspector")
        self._close_all_overlays()

        # 9. Log drawer (.log-filter-btn, .log-toolbar-btn)
        self.page.evaluate(
            """() => {
                const drawer = document.getElementById('developer-log-drawer');
                if (drawer) drawer.classList.remove('hidden');
            }"""
        )
        measure("log-filter-btn")
        measure("log-toolbar-btn")
        self._close_all_overlays()

        # 10. RAG documents drawer (.rag-col-action-btn, .rag-file-delete)
        self.page.evaluate(
            """() => {
                const drawer = document.getElementById('documents-drawer');
                if (drawer) {
                    drawer.classList.remove('collapsed');
                    drawer.removeAttribute('inert');
                    drawer.setAttribute('aria-hidden', 'false');
                }
                const list = document.getElementById('rag-collections-list');
                if (list && !list.querySelector('.rag-col-action-btn')) {
                    list.innerHTML = `
                        <div class="rag-collection-card">
                            <div class="rag-collection-files">
                                <div class="rag-file-item">
                                    <span class="rag-file-name">spec.md</span>
                                    <button type="button" class="rag-file-delete" aria-label="Remove file">&times;</button>
                                </div>
                            </div>
                            <div class="rag-collection-actions">
                                <button type="button" class="rag-col-action-btn">Add File</button>
                                <button type="button" class="rag-col-action-btn danger">Delete</button>
                            </div>
                        </div>
                    `;
                }
            }"""
        )
        measure("rag-col-action-btn")
        measure("rag-file-delete")
        self._close_all_overlays()

        # 11. Security drawer (.sd-close-btn, .sd-switch)
        self.page.evaluate(
            """() => {
                const drawer = document.getElementById('security-verification-drawer');
                if (drawer) {
                    drawer.classList.remove('collapsed');
                    drawer.setAttribute('aria-hidden', 'false');
                }
                const body = document.getElementById('sd-mcp-matrix-body');
                if (body && !body.querySelector('.sd-switch')) {
                    body.innerHTML = `
                        <tr>
                            <td>filesystem</td>
                            <td class="sd-col-center">
                                <button type="button" class="sd-switch" role="switch" aria-checked="false" aria-label="Enable filesystem">
                                    <span class="sd-switch-knob"></span>
                                </button>
                            </td>
                            <td class="sd-col-center">
                                <button type="button" class="sd-switch" role="switch" aria-checked="true" aria-label="Read-only filesystem">
                                    <span class="sd-switch-knob"></span>
                                </button>
                            </td>
                            <td class="sd-col-center">
                                <button type="button" class="sd-switch" role="switch" aria-checked="false" aria-label="Lockdown filesystem">
                                    <span class="sd-switch-knob"></span>
                                </button>
                            </td>
                        </tr>
                    `;
                }
            }"""
        )
        measure("sd-close-btn", "#btn-close-security-drawer")
        measure("sd-switch")
        self._close_all_overlays()

        # 12. Models tab (.hub-switch)
        self._switch_tab("models")
        measure("hub-switch", "#hub-fits-hardware-toggle")

        # 13. Developer tab (.dev-switch-btn)
        self._switch_tab("developer")
        measure("dev-switch-btn", "#dev-auth-toggle")

        self._switch_tab("chat")
        return measurements

    def test_all_21_tracked_classes_meet_24px_at_both_viewports_and_themes(
        self,
    ) -> None:
        for theme in THEMES:
            for width, height in VIEWPORTS:
                with self.subTest(theme=theme, viewport=f"{width}x{height}"):
                    self._set_viewport_and_theme(width, height, theme)
                    measurements = self._populate_and_measure_all_21_classes()
                    self.assertEqual(
                        set(measurements.keys()),
                        set(TRACKED_CONTROL_CLASSES),
                        "Every tracked control class must be measured",
                    )
                    failures = []
                    for cls_name, rect in measurements.items():
                        if (
                            rect["width"] < MIN_TARGET_PX - SUBPIXEL_TOLERANCE
                            or rect["height"] < MIN_TARGET_PX - SUBPIXEL_TOLERANCE
                        ):
                            failures.append(
                                f".{cls_name}: {rect['width']}x{rect['height']}px"
                            )
                    self.assertEqual(
                        failures,
                        [],
                        f"Sub-24px tracked controls at {width}x{height} ({theme}): {failures}",
                    )

    def test_chat_history_row_buttons_do_not_clip_four_24px_buttons(self) -> None:
        self._set_viewport_and_theme(1024, 768, "dark")
        self._populate_and_measure_all_21_classes()
        result = self.page.evaluate(
            """() => {
                const container = document.querySelector('#test-ts-chat-row .chat-history-row-buttons');
                const buttons = Array.from(container.querySelectorAll('.btn-session-action'));
                const cRect = container.getBoundingClientRect();
                return {
                    count: buttons.length,
                    containerWidth: Number(cRect.width.toFixed(2)),
                    scrollWidth: container.scrollWidth,
                    clipped: buttons.filter((b) => {
                        const r = b.getBoundingClientRect();
                        return r.right > cRect.right + 0.5 || r.width < 23.95 || r.height < 23.95;
                    }).length,
                };
            }"""
        )
        self.assertEqual(result["count"], 4)
        self.assertEqual(
            result["clipped"],
            0,
            f"Four 24px row buttons clipped inside .chat-history-row-buttons: {result}",
        )

    def test_toggle_switches_have_centered_knob_alignment_in_both_states(self) -> None:
        self._set_viewport_and_theme(1440, 900, "dark")
        self._populate_and_measure_all_21_classes()

        switch_specs = [
            ("models", None, "#hub-fits-hardware-toggle", ".hub-switch-knob"),
            ("developer", None, "#dev-auth-toggle", ".dev-switch-thumb"),
            ("chat", "security-verification-drawer", ".sd-switch", ".sd-switch-knob"),
        ]

        for tab, drawer_id, switch_sel, knob_sel in switch_specs:
            with self.subTest(switch=switch_sel):
                self._close_all_overlays()
                self._switch_tab(tab)
                if drawer_id:
                    self.page.evaluate(
                        """(id) => {
                            const d = document.getElementById(id);
                            if (d) {
                                d.classList.remove('collapsed');
                                d.setAttribute('aria-hidden', 'false');
                            }
                        }""",
                        drawer_id,
                    )

                positions = {}
                for checked in ("false", "true"):
                    metrics = self.page.evaluate(
                        """([swSel, knSel, state]) => {
                            const sw = document.querySelector(swSel);
                            sw.setAttribute('aria-checked', state);
                            // Disable transitions temporarily so getBoundingClientRect reflects final state
                            const kn = sw.querySelector(knSel);
                            const prevTrans = kn.style.transition;
                            kn.style.transition = 'none';
                            void kn.offsetWidth;
                            const sRect = sw.getBoundingClientRect();
                            const kRect = kn.getBoundingClientRect();
                            kn.style.transition = prevTrans;
                            const sCenterY = sRect.top + sRect.height / 2;
                            const kCenterY = kRect.top + kRect.height / 2;
                            return {
                                switchWidth: Number(sRect.width.toFixed(2)),
                                switchHeight: Number(sRect.height.toFixed(2)),
                                knobCenterX: Number((kRect.left + kRect.width / 2).toFixed(2)),
                                verticalOffset: Number(Math.abs(sCenterY - kCenterY).toFixed(2)),
                                insideBounds: (
                                    kRect.left >= sRect.left - 0.5 &&
                                    kRect.right <= sRect.right + 0.5 &&
                                    kRect.top >= sRect.top - 0.5 &&
                                    kRect.bottom <= sRect.bottom + 0.5
                                ),
                            };
                        }""",
                        [switch_sel, knob_sel, checked],
                    )
                    self.assertGreaterEqual(
                        metrics["switchHeight"],
                        MIN_TARGET_PX - SUBPIXEL_TOLERANCE,
                        f"{switch_sel} height < 24px in aria-checked={checked}: {metrics}",
                    )
                    self.assertGreaterEqual(
                        metrics["switchWidth"],
                        MIN_TARGET_PX - SUBPIXEL_TOLERANCE,
                        f"{switch_sel} width < 24px in aria-checked={checked}: {metrics}",
                    )
                    self.assertLessEqual(
                        metrics["verticalOffset"],
                        1.0,
                        f"{switch_sel} knob not vertically centered in aria-checked={checked}: {metrics}",
                    )
                    self.assertTrue(
                        metrics["insideBounds"],
                        f"{switch_sel} knob overflows switch track in aria-checked={checked}: {metrics}",
                    )
                    positions[checked] = metrics["knobCenterX"]

                self.assertGreater(
                    positions["true"],
                    positions["false"],
                    f"{switch_sel} knob must move right when checked: {positions}",
                )

    def test_zero_axe_target_size_violations_and_bounding_boxes_across_all_8_tabs(
        self,
    ) -> None:
        for theme in THEMES:
            for width, height in VIEWPORTS:
                self._set_viewport_and_theme(width, height, theme)
                self._close_all_overlays()
                for tab in DESKTOP_TABS:
                    with self.subTest(
                        theme=theme, viewport=f"{width}x{height}", tab=tab
                    ):
                        self._switch_tab(tab)
                        violations = self._run_axe_target_size()
                        self.assertEqual(
                            violations,
                            [],
                            f"axe-core target-size violations on tab={tab} ({width}x{height}, {theme}): "
                            f"{json.dumps(violations, indent=2)}",
                        )
                        undersized = self._find_undersized_visible_controls()
                        self.assertEqual(
                            undersized,
                            [],
                            f"Visible controls < 24x24px on tab={tab} ({width}x{height}, {theme}): "
                            f"{json.dumps(undersized, indent=2)}",
                        )

    def test_zero_axe_target_size_violations_in_open_drawers_and_modals(self) -> None:
        self._set_viewport_and_theme(1440, 900, "dark")
        self._populate_and_measure_all_21_classes()

        surfaces = [
            (
                "vram-drawer",
                "() => document.getElementById('vram-inspector-drawer').classList.remove('hidden')",
            ),
            (
                "memory-popover",
                "() => { const p = document.getElementById('custom-model-menu'); p.classList.remove('hidden'); p.hidden = false; }",
            ),
            (
                "command-palette",
                "() => { const m = document.getElementById('command-palette-modal'); m.classList.remove('hidden'); m.style.display = 'flex'; }",
            ),
            (
                "params-inspector",
                "() => { const p = document.getElementById('chat-params-inspector'); p.classList.remove('collapsed'); p.setAttribute('aria-hidden', 'false'); }",
            ),
            (
                "log-drawer",
                "() => document.getElementById('developer-log-drawer').classList.remove('hidden')",
            ),
            (
                "rag-drawer",
                "() => { const d = document.getElementById('documents-drawer'); d.classList.remove('collapsed'); d.removeAttribute('inert'); d.setAttribute('aria-hidden', 'false'); }",
            ),
            (
                "security-drawer",
                "() => { const d = document.getElementById('security-verification-drawer'); d.classList.remove('collapsed'); d.setAttribute('aria-hidden', 'false'); }",
            ),
        ]

        for name, open_js in surfaces:
            with self.subTest(surface=name):
                self._close_all_overlays()
                self._switch_tab("chat")
                self.page.evaluate(open_js)
                violations = self._run_axe_target_size()
                self.assertEqual(
                    violations,
                    [],
                    f"axe-core target-size violations in {name}: {json.dumps(violations, indent=2)}",
                )
        self._close_all_overlays()

    def test_negative_control_detects_undersized_adjacent_button(self) -> None:
        """Negative control: injecting a 14x14px control must fail both bounding-box and axe-core."""
        self._set_viewport_and_theme(1440, 900, "dark")
        self._close_all_overlays()
        self._switch_tab("chat")

        try:
            self.page.evaluate(
                """() => {
                    const host = document.createElement('div');
                    host.id = 'target-size-neg-control';
                    host.style.cssText = 'position:fixed;top:60px;left:60px;z-index:20000;display:flex;gap:2px;';
                    host.innerHTML = `
                        <button type="button" id="neg-tiny-a" style="min-width:14px;min-height:14px;width:14px;height:14px;padding:0;font-size:10px;">A</button>
                        <button type="button" id="neg-tiny-b" style="min-width:14px;min-height:14px;width:14px;height:14px;padding:0;font-size:10px;">B</button>
                    `;
                    document.body.appendChild(host);
                }"""
            )
            undersized = self._find_undersized_visible_controls()
            undersized_ids = {item["id"] for item in undersized}
            self.assertIn(
                "neg-tiny-a",
                undersized_ids,
                "Bounding-box gate must detect injected 14x14px button",
            )

            violations = self._run_axe_target_size()
            self.assertTrue(
                any(v["id"] == "target-size" for v in violations),
                f"axe-core target-size rule must fail on adjacent 14x14px buttons, got {violations}",
            )
        finally:
            self.page.evaluate(
                "() => document.getElementById('target-size-neg-control')?.remove()"
            )


if __name__ == "__main__":
    unittest.main()
