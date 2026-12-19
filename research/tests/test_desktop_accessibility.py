"""Regression tests for HUGUR Studio desktop UI accessibility fixes."""

from __future__ import annotations

import re
import shutil
import subprocess
import textwrap
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"


# Matches inline CSS `color: #hex` or `color: var(..., #hex)` while ignoring
# `background-color:` / `border-color:` properties.
_INLINE_HEX_TEXT_COLOR_RE = re.compile(
    r"(?<![a-zA-Z0-9_-])color\s*:\s*(?:#[0-9a-fA-F]{3,8}\b|var\([^)]*#[0-9a-fA-F]{3,8}\b[^)]*\))"
)


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    value = hex_color.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        raise ValueError(f"Unsupported hex color format: {hex_color}")
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def _relative_luminance(hex_color: str) -> float:
    def _channel(c: int) -> float:
        srgb = c / 255.0
        return srgb / 12.92 if srgb <= 0.04045 else ((srgb + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb(hex_color)
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _strip_fixed_dark_overlay(html_text: str) -> str:
    """Exclude #startup-resource-overlay, which pairs light text with a fixed #070b14 backdrop."""
    return re.sub(
        r'<div\s+id="startup-resource-overlay"[^>]*>.*?</div>\s*</div>',
        "",
        html_text,
        count=1,
        flags=re.S,
    )


class _AccessibilityHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.labels_by_for: dict[str, list[dict[str, str]]] = {}
        self.elements_by_id: dict[str, tuple[str, dict[str, str]]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        el_id = attr_map.get("id", "")
        if el_id:
            self.ids.append(el_id)
            self.elements_by_id[el_id] = (tag, attr_map)
        if tag == "label":
            target = attr_map.get("for", "")
            if target:
                self.labels_by_for.setdefault(target, []).append(attr_map)


class TestDesktopAccessibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        cls.style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
        cls.app_js = (UI_DIR / "app.js").read_text(encoding="utf-8")
        cls.mcp_host_js = (UI_DIR / "mcp_app_host.js").read_text(encoding="utf-8")
        cls.parsed = _AccessibilityHTMLParser()
        cls.parsed.feed(cls.index_html)

    def test_no_duplicate_ids_in_index_html(self) -> None:
        duplicates = {k: v for k, v in Counter(self.parsed.ids).items() if v > 1}
        self.assertEqual(
            duplicates,
            {},
            f"Duplicate IDs found in desktop/ui/index.html: {duplicates}",
        )

    def test_critical_selects_have_static_programmatic_names(self) -> None:
        select_ids = [
            "header-model-select",
            "header-project-select",
            "agency-division-filter",
            "ft-recipe-select",
            "setting-hw-profile",
        ]
        for select_id in select_ids:
            self.assertIn(
                select_id,
                self.parsed.elements_by_id,
                f"Missing <select id='{select_id}'>",
            )
            tag, attrs = self.parsed.elements_by_id[select_id]
            self.assertEqual(tag, "select")
            has_label_for = bool(self.parsed.labels_by_for.get(select_id))
            has_aria_label = bool(attrs.get("aria-label", "").strip())
            has_aria_labelledby = bool(attrs.get("aria-labelledby", "").strip())
            self.assertTrue(
                has_label_for or has_aria_label or has_aria_labelledby,
                f"Select #{select_id} must have a static programmatic name",
            )

    def test_api_key_visibility_toggles_are_distinct_and_bound(self) -> None:
        self.assertIn("btn-toggle-key-visibility", self.parsed.elements_by_id)
        self.assertIn("btn-toggle-modal-key-visibility", self.parsed.elements_by_id)
        self.assertIn(
            'document.getElementById("btn-toggle-modal-key-visibility")', self.app_js
        )

    def test_mcp_app_host_hardware_profile_select_is_associated_with_label(
        self,
    ) -> None:
        self.assertIn('id: "hugur-mcp-hw-profile-select"', self.mcp_host_js)
        self.assertIn("labelEl.htmlFor = id;", self.mcp_host_js)
        self.assertIn("selectEl.id = id;", self.mcp_host_js)

    def test_runtime_enhancer_targets_real_containers_and_excludes_streaming_list(
        self,
    ) -> None:
        html_ids = set(self.parsed.ids)

        # Verify all CONTROL_ACCESSIBLE_LABELS keys exist in index.html
        label_map_match = re.search(
            r"const CONTROL_ACCESSIBLE_LABELS = Object\.freeze\(\{(.*?)\}\);",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(
            label_map_match,
            "CONTROL_ACCESSIBLE_LABELS must be defined in desktop/ui/app.js",
        )
        mapped_ids = re.findall(r'"([^"]+)"\s*:', label_map_match.group(1))
        missing_mapped = [cid for cid in mapped_ids if cid not in html_ids]
        self.assertEqual(
            missing_mapped,
            [],
            f"Mapped control IDs missing from index.html: {missing_mapped}",
        )

        # Verify all observed container IDs exist in index.html and exclude #messages-list
        containers_match = re.search(
            r"const containerIds = \[(.*?)\];",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(
            containers_match,
            "containerIds list must be defined in initAccessibilityEnhancer",
        )
        container_ids = re.findall(r'"([^"]+)"', containers_match.group(1))
        self.assertTrue(container_ids, "containerIds must not be empty")
        missing_containers = [cid for cid in container_ids if cid not in html_ids]
        self.assertEqual(
            missing_containers,
            [],
            f"Observed container IDs missing from index.html: {missing_containers}",
        )
        self.assertNotIn("messages-list", container_ids)
        self.assertIn('"messages-list"', self.app_js)

    def test_chat_options_popover_and_deduplicated_header(self) -> None:
        # Duplicate strategy bar and engine badge must remain removed
        self.assertNotIn("virtual-models-bar", self.parsed.elements_by_id)
        self.assertNotIn("chat-active-engine-badge", self.parsed.elements_by_id)

        # Popover trigger and dialog attributes
        self.assertIn("btn-chat-options", self.parsed.elements_by_id)
        trigger_tag, trigger_attrs = self.parsed.elements_by_id["btn-chat-options"]
        self.assertEqual(trigger_tag, "button")
        self.assertEqual(trigger_attrs.get("aria-haspopup"), "dialog")
        self.assertEqual(trigger_attrs.get("aria-expanded"), "false")
        self.assertEqual(trigger_attrs.get("aria-controls"), "chat-options-popover")

        self.assertIn("chat-options-popover", self.parsed.elements_by_id)
        popover_tag, popover_attrs = self.parsed.elements_by_id["chat-options-popover"]
        self.assertEqual(popover_tag, "div")
        self.assertEqual(popover_attrs.get("role"), "dialog")
        self.assertTrue(popover_attrs.get("aria-label", "").strip())

        # Active chips container and badge exist
        self.assertIn("chat-active-mode-chips", self.parsed.elements_by_id)
        self.assertIn("chat-options-badge", self.parsed.elements_by_id)

        # All 9 secondary controls live inside #chat-options-popover while #btn-pc-abort stays outside
        popover_match = re.search(
            r'<div id="chat-options-popover"[^>]*>.*?(?=</div>\s*</div>\s*</div>\s*</div>)',
            self.index_html,
            re.S,
        )
        self.assertIsNotNone(
            popover_match, "Could not locate #chat-options-popover markup"
        )
        popover_html = popover_match.group(0)
        for control_id in (
            "toggle-internet",
            "toggle-factcheck",
            "chk-show-citations",
            "chk-deep-think-mode",
            "chk-chat-council-mode",
            "toggle-team-mode",
            "chk-pc-control-mode",
            "select-openui-mode",
            "btn-distill-chat-session",
        ):
            self.assertIn(
                f'id="{control_id}"',
                popover_html,
                f"Expected #{control_id} inside #chat-options-popover",
            )
        self.assertIn("btn-pc-abort", self.parsed.elements_by_id)
        self.assertNotIn('id="btn-pc-abort"', popover_html)

        # Fail-closed Local-Only defaults preserved on internet and fact-check toggles
        _, internet_attrs = self.parsed.elements_by_id["toggle-internet"]
        _, factcheck_attrs = self.parsed.elements_by_id["toggle-factcheck"]
        self.assertNotIn("checked", internet_attrs)
        self.assertNotIn("checked", factcheck_attrs)

        # app.js wires popover lifecycle, safe chip rendering, and slash-command sync
        for snippet in (
            "setupChatOptionsPopover()",
            "function closeChatOptionsPopover(",
            "function syncChatOptionsUI()",
            "closeChatOptionsPopover();",
        ):
            self.assertIn(snippet, self.app_js)

    def test_skip_link_and_landmark_shell_markup(self) -> None:
        style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
        splash_html = (UI_DIR / "splash.html").read_text(encoding="utf-8")

        # Skip link must be the first element inside <body> targeting #main-content
        body_match = re.search(
            r"<body[^>]*>\s*(<a\b[^>]*>.*?</a>)", self.index_html, re.S
        )
        self.assertIsNotNone(body_match, "Skip link must be the first child of <body>")
        assert body_match is not None
        self.assertIn('href="#main-content"', body_match.group(1))
        self.assertIn('class="skip-link"', body_match.group(1))
        self.assertIn(".skip-link:focus", style_css)

        # Exactly one <main> landmark wrapping views-wrapper, not wrapping <header class="top-nav">
        main_tags = re.findall(r"<main\b[^>]*>", self.index_html)
        self.assertEqual(
            len(main_tags), 1, f"Expected 1 <main> landmark, got: {main_tags}"
        )
        self.assertIn('id="main-content"', main_tags[0])
        self.assertIn('tabindex="-1"', main_tags[0])
        self.assertIn('<div class="main-content">', self.index_html)

        # Labeled complementary and navigation landmarks
        for elem_id, expected_tag, expected_label in (
            ("app-sidebar", "aside", "Workspace sidebar"),
            ("chat-history-sidebar", "aside", "Chat history"),
        ):
            self.assertIn(elem_id, self.parsed.elements_by_id)
            tag, attrs = self.parsed.elements_by_id[elem_id]
            self.assertEqual(tag, expected_tag)
            self.assertEqual(attrs.get("aria-label"), expected_label)
        self.assertIn(
            '<nav class="nav-menu" aria-label="Primary navigation">', self.index_html
        )

        # Splash screen must expose a <main> landmark and <h1> title
        self.assertIn('<main class="splash-shell"', splash_html)
        self.assertIn('<h1 class="splash-title">HUGUR Studio</h1>', splash_html)

    def test_all_views_have_h1_headings_and_matching_styles(self) -> None:
        style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
        self.assertIn(".panel-header h1,", style_css)
        self.assertIn(".dev-header-title h1,", style_css)

        expected_views = [
            "view-chat",
            "view-projects",
            "view-skills",
            "view-models",
            "view-cloud",
            "view-tools",
            "view-settings",
            "view-developer",
            "view-cowork",
        ]
        for view_id in expected_views:
            pattern = rf'<section id="{re.escape(view_id)}" class="tab-view[^"]*">(.*?)</section>'
            match = re.search(pattern, self.index_html, re.S)
            self.assertIsNotNone(match, f"Missing view section #{view_id}")
            assert match is not None
            self.assertRegex(
                match.group(1),
                re.compile(r"<h1\b[^>]*>.*?</h1>", re.S),
                f"View #{view_id} must contain an <h1> heading",
            )

    def test_aria_tablists_nav_current_and_strategy_toggle_group(self) -> None:
        # Primary nav initial aria-current="page" and syncAriaCurrent wiring
        self.assertRegex(
            self.index_html,
            r'<button[^>]*class="nav-item active"[^>]*data-tab="chat"[^>]*aria-current="page"',
        )
        self.assertIn("AriaTabController.syncAriaCurrent(", self.app_js)

        # AriaTabController exposes syncAriaPressed helper (duplicate #virtual-models-bar removed)
        self.assertIn("function syncAriaPressed(", self.app_js)

        # All four AriaTabController-managed subtab groups have static ARIA tab/tabpanel markup
        tab_groups = [
            (
                "hm-tab-output",
                "hm-pane-output",
                [
                    "hm-tab-heatmap",
                    "hm-tab-patterns",
                    "hm-tab-grammar",
                    "hm-tab-plagiarism",
                ],
            ),
            (
                "office-ctrl-tab-tickets",
                "office-ctrl-pane-tickets",
                ["office-ctrl-tab-routines", "office-ctrl-tab-para"],
            ),
            (
                "cowork-tab-sessions",
                "cowork-subview-sessions",
                ["cowork-tab-team", "cowork-tab-deliverables", "cowork-tab-memory"],
            ),
            (
                "deliv-tab-plan",
                "team-deliverable-view",
                [
                    "deliv-tab-explore",
                    "deliv-tab-specialist",
                    "deliv-tab-code",
                    "deliv-tab-qa",
                    "deliv-tab-debug",
                ],
            ),
        ]
        for active_tab_id, panel_id, inactive_tab_ids in tab_groups:
            self.assertIn(active_tab_id, self.parsed.elements_by_id)
            _, active_attrs = self.parsed.elements_by_id[active_tab_id]
            self.assertEqual(active_attrs.get("role"), "tab")
            self.assertEqual(active_attrs.get("aria-selected"), "true")
            self.assertEqual(active_attrs.get("tabindex"), "0")
            self.assertEqual(active_attrs.get("aria-controls"), panel_id)

            self.assertIn(panel_id, self.parsed.elements_by_id)
            _, panel_attrs = self.parsed.elements_by_id[panel_id]
            self.assertEqual(panel_attrs.get("role"), "tabpanel")
            self.assertEqual(panel_attrs.get("aria-labelledby"), active_tab_id)

            for inactive_id in inactive_tab_ids:
                self.assertIn(inactive_id, self.parsed.elements_by_id)
                _, inactive_attrs = self.parsed.elements_by_id[inactive_id]
                self.assertEqual(inactive_attrs.get("role"), "tab")
                self.assertEqual(inactive_attrs.get("aria-selected"), "false")
                self.assertEqual(inactive_attrs.get("tabindex"), "-1")

        # Verify AriaTabController keyboard bindings and scoped delivTabBtns selector
        for token in (
            "const AriaTabController = (() => {",
            'e.key === "ArrowRight"',
            'e.key === "ArrowLeft"',
            'e.key === "Home"',
            'e.key === "End"',
            'document.querySelectorAll(".deliverables-tab-bar .deliv-tab-btn")',
        ):
            self.assertIn(token, self.app_js)

    def _run_aria_controller_node_test(self, scenario_js: str) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in this environment")

        harness = textwrap.dedent(
            """\
            const assert = require("assert");
            const fs = require("fs");
            const vm = require("vm");

            const appJs = fs.readFileSync(process.argv[1], "utf8");
            const match = appJs.match(/const AriaTabController = \\(\\(\\) => \\{[\\s\\S]*?\\n\\}\\)\\(\\);/);
            assert.ok(match, "AriaTabController IIFE not found in desktop/ui/app.js");

            class MockClassList {
              constructor(initial = []) {
                this._set = new Set(initial);
              }
              add(...cls) {
                cls.forEach((c) => this._set.add(c));
              }
              remove(...cls) {
                cls.forEach((c) => this._set.delete(c));
              }
              contains(c) {
                return this._set.has(c);
              }
              toggle(c, force) {
                if (force === undefined) {
                  if (this._set.has(c)) {
                    this._set.delete(c);
                    return false;
                  }
                  this._set.add(c);
                  return true;
                }
                if (force) {
                  this._set.add(c);
                  return true;
                }
                this._set.delete(c);
                return false;
              }
            }

            const docState = { activeElement: null };
            const elementsById = new Map();
            const containersBySelector = new Map();

            class MockElement {
              constructor(tagName, { id = "", classes = [], attrs = {} } = {}) {
                this.tagName = tagName.toUpperCase();
                this.id = id;
                this.classList = new MockClassList(classes);
                this._attrs = { ...attrs };
                if (id) {
                  this._attrs.id = id;
                  elementsById.set(id, this);
                }
                this._listeners = new Map();
                this._children = [];
                this._focusCount = 0;
              }
              appendChild(child) {
                this._children.push(child);
                return child;
              }
              getAttribute(name) {
                return Object.prototype.hasOwnProperty.call(this._attrs, name)
                  ? String(this._attrs[name])
                  : null;
              }
              setAttribute(name, value) {
                this._attrs[name] = String(value);
                if (name === "id") {
                  this.id = String(value);
                  elementsById.set(this.id, this);
                }
              }
              hasAttribute(name) {
                return Object.prototype.hasOwnProperty.call(this._attrs, name);
              }
              removeAttribute(name) {
                delete this._attrs[name];
              }
              addEventListener(type, fn) {
                if (!this._listeners.has(type)) this._listeners.set(type, []);
                this._listeners.get(type).push(fn);
              }
              dispatchEvent(event) {
                const listeners = this._listeners.get(event.type) || [];
                listeners.forEach((fn) => fn(event));
                return !event.defaultPrevented;
              }
              click() {
                this.dispatchEvent({
                  type: "click",
                  defaultPrevented: false,
                  preventDefault() {
                    this.defaultPrevented = true;
                  },
                });
              }
              focus() {
                docState.activeElement = this;
                this._focusCount += 1;
              }
              querySelectorAll(selector) {
                return this._children.filter((child) => {
                  if (selector.startsWith(".")) {
                    return child.classList.contains(selector.slice(1));
                  }
                  const attrMatch = selector.match(/^\\[([^=\\]]+)\\]$/);
                  if (attrMatch) {
                    return child.hasAttribute(attrMatch[1]);
                  }
                  return child.tagName === selector.toUpperCase();
                });
              }
            }

            const mockDocument = {
              get activeElement() {
                return docState.activeElement;
              },
              set activeElement(el) {
                docState.activeElement = el;
              },
              getElementById(id) {
                return elementsById.get(id) || null;
              },
              querySelector(selector) {
                return containersBySelector.get(selector) || null;
              },
            };

            function dispatchKey(container, key) {
              const evt = {
                type: "keydown",
                key,
                defaultPrevented: false,
                preventDefault() {
                  this.defaultPrevented = true;
                },
              };
              container.dispatchEvent(evt);
              return evt;
            }

            const ctx = {
              Element: MockElement,
              document: mockDocument,
              console,
            };
            vm.runInNewContext(`${match[0]}\\nthis.AriaTabController = AriaTabController;`, ctx);
            const { AriaTabController } = ctx;
            """
        )
        script = harness + "\n" + textwrap.dedent(scenario_js)
        proc = subprocess.run(
            [node_bin, "-e", script, str(UI_DIR / "app.js")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node behavioral test failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_aria_tab_controller_keyboard_navigation_and_panel_state_behavior(
        self,
    ) -> None:
        self._run_aria_controller_node_test(
            """\
            // 1. Multi-panel tablist (modeled on #office-ctrl-tabs)
            const officeContainer = new MockElement("div", { id: "office-ctrl-tabs" });
            containersBySelector.set("#office-ctrl-tabs", officeContainer);

            const tTickets = new MockElement("button", {
              id: "office-ctrl-tab-tickets",
              classes: ["deliv-tab-btn", "active"],
              attrs: { "data-ctrl-tab": "tickets" },
            });
            const tRoutines = new MockElement("button", {
              id: "office-ctrl-tab-routines",
              classes: ["deliv-tab-btn"],
              attrs: { "data-ctrl-tab": "routines" },
            });
            const tPara = new MockElement("button", {
              id: "office-ctrl-tab-para",
              classes: ["deliv-tab-btn"],
              attrs: { "data-ctrl-tab": "para" },
            });
            [tTickets, tRoutines, tPara].forEach((t) => officeContainer.appendChild(t));

            const pTickets = new MockElement("div", { id: "office-ctrl-pane-tickets" });
            const pRoutines = new MockElement("div", { id: "office-ctrl-pane-routines", classes: ["hidden"] });
            const pPara = new MockElement("div", { id: "office-ctrl-pane-para", classes: ["hidden"] });

            const officeSelections = [];
            const officeCtrl = AriaTabController.createTablist({
              container: "#office-ctrl-tabs",
              tabSelector: "[data-ctrl-tab]",
              idPrefix: "office-ctrl-tab",
              label: "Office control plane views",
              getKey: (btn) => btn.getAttribute("data-ctrl-tab"),
              getPanel: (key) => mockDocument.getElementById(`office-ctrl-pane-${key}`),
              onSelect: (key) => officeSelections.push(key),
            });

            // Verify initial ARIA + panel state
            assert.strictEqual(officeContainer.getAttribute("role"), "tablist");
            assert.strictEqual(officeContainer.getAttribute("aria-label"), "Office control plane views");
            assert.strictEqual(officeCtrl.getActiveKey(), "tickets");
            assert.strictEqual(tTickets.getAttribute("aria-selected"), "true");
            assert.strictEqual(tTickets.getAttribute("tabindex"), "0");
            assert.strictEqual(tRoutines.getAttribute("aria-selected"), "false");
            assert.strictEqual(tRoutines.getAttribute("tabindex"), "-1");
            assert.strictEqual(pTickets.classList.contains("hidden"), false);
            assert.strictEqual(pRoutines.classList.contains("hidden"), true);
            assert.strictEqual(pPara.classList.contains("hidden"), true);
            assert.strictEqual(pTickets.getAttribute("aria-labelledby"), "office-ctrl-tab-tickets");
            assert.strictEqual(pRoutines.getAttribute("aria-labelledby"), "office-ctrl-tab-routines");

            // Focus first tab and navigate with ArrowRight -> End -> ArrowRight (wrap) -> ArrowLeft (wrap) -> Home
            tTickets.focus();

            let evt = dispatchKey(officeContainer, "ArrowRight");
            assert.strictEqual(evt.defaultPrevented, true);
            assert.strictEqual(mockDocument.activeElement, tRoutines);
            assert.strictEqual(officeCtrl.getActiveKey(), "routines");
            assert.strictEqual(tRoutines.getAttribute("aria-selected"), "true");
            assert.strictEqual(tRoutines.getAttribute("tabindex"), "0");
            assert.strictEqual(tTickets.getAttribute("aria-selected"), "false");
            assert.strictEqual(tTickets.getAttribute("tabindex"), "-1");
            assert.strictEqual(pTickets.classList.contains("hidden"), true);
            assert.strictEqual(pRoutines.classList.contains("hidden"), false);
            assert.strictEqual(pPara.classList.contains("hidden"), true);

            evt = dispatchKey(officeContainer, "End");
            assert.strictEqual(evt.defaultPrevented, true);
            assert.strictEqual(mockDocument.activeElement, tPara);
            assert.strictEqual(officeCtrl.getActiveKey(), "para");
            assert.strictEqual(pPara.classList.contains("hidden"), false);
            assert.strictEqual(pRoutines.classList.contains("hidden"), true);

            // Wrap forward from last tab to first
            evt = dispatchKey(officeContainer, "ArrowRight");
            assert.strictEqual(evt.defaultPrevented, true);
            assert.strictEqual(mockDocument.activeElement, tTickets);
            assert.strictEqual(officeCtrl.getActiveKey(), "tickets");
            assert.strictEqual(pTickets.classList.contains("hidden"), false);
            assert.strictEqual(pPara.classList.contains("hidden"), true);

            // Wrap backward from first tab to last
            evt = dispatchKey(officeContainer, "ArrowLeft");
            assert.strictEqual(evt.defaultPrevented, true);
            assert.strictEqual(mockDocument.activeElement, tPara);
            assert.strictEqual(officeCtrl.getActiveKey(), "para");
            assert.strictEqual(pPara.classList.contains("hidden"), false);
            assert.strictEqual(pTickets.classList.contains("hidden"), true);

            // Home jumps directly back to first tab
            evt = dispatchKey(officeContainer, "Home");
            assert.strictEqual(evt.defaultPrevented, true);
            assert.strictEqual(mockDocument.activeElement, tTickets);
            assert.strictEqual(officeCtrl.getActiveKey(), "tickets");
            assert.strictEqual(pTickets.classList.contains("hidden"), false);
            assert.strictEqual(pPara.classList.contains("hidden"), true);

            assert.deepStrictEqual(officeSelections, ["routines", "para", "tickets", "para", "tickets"]);

            // Negative control: unrelated keys inside tablist must not preventDefault or change selection
            const tabEvt = dispatchKey(officeContainer, "Tab");
            assert.strictEqual(tabEvt.defaultPrevented, false);
            assert.strictEqual(officeCtrl.getActiveKey(), "tickets");
            assert.strictEqual(mockDocument.activeElement, tTickets);

            // Negative control: keydown while focus is outside the tablist must not hijack focus or switch tabs
            const unrelatedInput = new MockElement("input", { id: "panel-text-input" });
            unrelatedInput.focus();
            const outsideEvt = dispatchKey(officeContainer, "ArrowRight");
            assert.strictEqual(outsideEvt.defaultPrevented, false);
            assert.strictEqual(mockDocument.activeElement, unrelatedInput);
            assert.strictEqual(officeCtrl.getActiveKey(), "tickets");
            assert.strictEqual(pTickets.classList.contains("hidden"), false);

            // 2. Shared-panel tablist (modeled on .deliverables-tab-bar -> #team-deliverable-view)
            const delivContainer = new MockElement("div", { classes: ["deliverables-tab-bar"] });
            containersBySelector.set(".deliverables-tab-bar", delivContainer);
            const dPlan = new MockElement("button", {
              id: "deliv-tab-plan",
              classes: ["deliv-tab-btn", "active"],
              attrs: { "data-tab": "plan" },
            });
            const dCode = new MockElement("button", {
              id: "deliv-tab-code",
              classes: ["deliv-tab-btn"],
              attrs: { "data-tab": "code" },
            });
            const dQa = new MockElement("button", {
              id: "deliv-tab-qa",
              classes: ["deliv-tab-btn"],
              attrs: { "data-tab": "qa" },
            });
            [dPlan, dCode, dQa].forEach((t) => delivContainer.appendChild(t));
            const sharedPanel = new MockElement("div", { id: "team-deliverable-view" });

            const delivSelections = [];
            const delivCtrl = AriaTabController.createTablist({
              container: ".deliverables-tab-bar",
              tabSelector: ".deliv-tab-btn",
              idPrefix: "deliv-tab",
              label: "Sprint deliverables",
              getKey: (btn) => btn.getAttribute("data-tab"),
              sharedPanel,
              onSelect: (key) => delivSelections.push(key),
            });

            assert.strictEqual(sharedPanel.getAttribute("role"), "tabpanel");
            assert.strictEqual(sharedPanel.getAttribute("aria-labelledby"), "deliv-tab-plan");
            dPlan.focus();
            dispatchKey(delivContainer, "End");
            assert.strictEqual(mockDocument.activeElement, dQa);
            assert.strictEqual(delivCtrl.getActiveKey(), "qa");
            assert.strictEqual(sharedPanel.getAttribute("aria-labelledby"), "deliv-tab-qa");
            assert.strictEqual(sharedPanel.classList.contains("hidden"), false);
            // Sibling tablist (#office-ctrl-tabs) remains completely unaffected
            assert.strictEqual(officeCtrl.getActiveKey(), "tickets");
            assert.deepStrictEqual(delivSelections, ["qa"]);
            """
        )

    def test_aria_tab_controller_focus_restoration_and_programmatic_sync_behavior(
        self,
    ) -> None:
        self._run_aria_controller_node_test(
            """\
            const container = new MockElement("div", { classes: ["cowork-subnav-bar"] });
            containersBySelector.set(".cowork-subnav-bar", container);

            const tSessions = new MockElement("button", {
              id: "cowork-tab-sessions",
              classes: ["cowork-subnav-btn", "active"],
              attrs: { "data-subview": "sessions" },
            });
            const tTeam = new MockElement("button", {
              id: "cowork-tab-team",
              classes: ["cowork-subnav-btn"],
              attrs: { "data-subview": "team" },
            });
            const tMemory = new MockElement("button", {
              id: "cowork-tab-memory",
              classes: ["cowork-subnav-btn"],
              attrs: { "data-subview": "memory" },
            });
            [tSessions, tTeam, tMemory].forEach((t) => container.appendChild(t));

            const pSessions = new MockElement("div", { id: "cowork-subview-sessions" });
            const pTeam = new MockElement("div", { id: "cowork-subview-team", classes: ["hidden"] });
            const pMemory = new MockElement("div", { id: "cowork-subview-memory", classes: ["hidden"] });

            const selectedEvents = [];
            const controller = AriaTabController.createTablist({
              container: ".cowork-subnav-bar",
              tabSelector: ".cowork-subnav-btn",
              idPrefix: "cowork-tab",
              label: "Cowork workstation views",
              getKey: (btn) => btn.getAttribute("data-subview"),
              getPanel: (key) => mockDocument.getElementById(`cowork-subview-${key}`),
              onSelect: (key) => selectedEvents.push(key),
            });

            // 1. Roving-tabindex focus restoration:
            // Navigate to "team", move focus into the active panel, then verify that re-entering
            // the tablist via its single tabbable (tabindex="0") stop restores focus to "team".
            tSessions.focus();
            dispatchKey(container, "ArrowRight");
            assert.strictEqual(mockDocument.activeElement, tTeam);
            assert.strictEqual(controller.getActiveKey(), "team");

            const panelButton = new MockElement("button", { id: "team-panel-action" });
            panelButton.focus();
            assert.strictEqual(mockDocument.activeElement, panelButton);

            const tabbableTabs = controller.tabs.filter((t) => t.getAttribute("tabindex") === "0");
            assert.strictEqual(tabbableTabs.length, 1);
            assert.strictEqual(tabbableTabs[0], tTeam);
            assert.strictEqual(tSessions.getAttribute("tabindex"), "-1");
            assert.strictEqual(tMemory.getAttribute("tabindex"), "-1");

            // Re-entering tablist restores focus onto the active tab without resetting to tab 0
            tabbableTabs[0].focus();
            assert.strictEqual(mockDocument.activeElement, tTeam);
            assert.strictEqual(tTeam.getAttribute("aria-selected"), "true");
            assert.strictEqual(pTeam.classList.contains("hidden"), false);

            // 2. Programmatic sync() updates tab & panel state without stealing focus or double-firing onSelect
            const externalControl = new MockElement("button", { id: "external-control" });
            externalControl.focus();
            const countBeforeSync = selectedEvents.length;
            controller.sync("memory");
            assert.strictEqual(controller.getActiveKey(), "memory");
            assert.strictEqual(tMemory.getAttribute("aria-selected"), "true");
            assert.strictEqual(tMemory.getAttribute("tabindex"), "0");
            assert.strictEqual(tTeam.getAttribute("tabindex"), "-1");
            assert.strictEqual(pMemory.classList.contains("hidden"), false);
            assert.strictEqual(pTeam.classList.contains("hidden"), true);
            assert.strictEqual(mockDocument.activeElement, externalControl);
            assert.strictEqual(selectedEvents.length, countBeforeSync);

            // 3. Programmatic activate(..., { focus: true }) restores focus to the target tab and notifies
            controller.activate("sessions", { focus: true });
            assert.strictEqual(controller.getActiveKey(), "sessions");
            assert.strictEqual(mockDocument.activeElement, tSessions);
            assert.strictEqual(pSessions.classList.contains("hidden"), false);
            assert.strictEqual(pMemory.classList.contains("hidden"), true);
            assert.deepStrictEqual(selectedEvents, ["team", "sessions"]);

            // 4. syncAriaCurrent and syncAriaPressed runtime behavior
            const navChat = new MockElement("button", { attrs: { "data-tab": "chat" } });
            const navSettings = new MockElement("button", { attrs: { "data-tab": "settings" } });
            AriaTabController.syncAriaCurrent([navChat, navSettings], (b) => b === navSettings, "page");
            assert.strictEqual(navChat.hasAttribute("aria-current"), false);
            assert.strictEqual(navChat.classList.contains("active"), false);
            assert.strictEqual(navSettings.getAttribute("aria-current"), "page");
            assert.strictEqual(navSettings.classList.contains("active"), true);

            const presetFast = new MockElement("button", { attrs: { "data-vmodel": "fast" } });
            const presetDeep = new MockElement("button", { attrs: { "data-vmodel": "deep" } });
            AriaTabController.syncAriaPressed([presetFast, presetDeep], (b) => b === presetDeep);
            assert.strictEqual(presetFast.getAttribute("aria-pressed"), "false");
            assert.strictEqual(presetFast.classList.contains("active"), false);
            assert.strictEqual(presetDeep.getAttribute("aria-pressed"), "true");
            assert.strictEqual(presetDeep.classList.contains("active"), true);
            """
        )

    def test_chat_history_sidebar_aria_visibility_and_focus_management(self) -> None:
        self.assertIn("chat-history-sidebar", self.parsed.elements_by_id)
        sidebar_tag, sidebar_attrs = self.parsed.elements_by_id["chat-history-sidebar"]
        self.assertEqual(sidebar_tag, "aside")
        self.assertTrue(
            sidebar_attrs.get("aria-label", "").strip(),
            "#chat-history-sidebar must declare a non-empty aria-label",
        )

        self.assertIn("btn-toggle-chat-history", self.parsed.elements_by_id)
        toggle_tag, toggle_attrs = self.parsed.elements_by_id["btn-toggle-chat-history"]
        self.assertEqual(toggle_tag, "button")
        self.assertEqual(toggle_attrs.get("aria-expanded"), "true")
        self.assertEqual(toggle_attrs.get("aria-controls"), "chat-history-sidebar")

        collapsed_rule = re.search(
            r"\.chat-history-sidebar\.collapsed\s*\{([^}]*)\}",
            self.style_css,
            re.S,
        )
        self.assertIsNotNone(
            collapsed_rule,
            ".chat-history-sidebar.collapsed rule must exist in desktop/ui/style.css",
        )
        self.assertIn("visibility: hidden", collapsed_rule.group(1))

        for selector in (
            r"\.btn-toggle-history:focus-visible",
            r"\.btn-close-history-drawer:focus-visible",
        ):
            focus_rule = re.search(
                rf"{selector}\s*\{{([^}}]*)\}}",
                self.style_css,
                re.S,
            )
            self.assertIsNotNone(
                focus_rule,
                f"{selector} rule must exist in desktop/ui/style.css",
            )
            self.assertIn("outline:", focus_rule.group(1))

        self.assertIn("function setChatHistoryCollapsed(", self.app_js)
        self.assertIn("chatHistorySidebar.inert = shouldCollapse;", self.app_js)
        self.assertIn(
            'chatHistorySidebar.setAttribute("aria-hidden", shouldCollapse ? "true" : "false");',
            self.app_js,
        )
        self.assertIn(
            'btnToggleChatHistory.setAttribute("aria-expanded", shouldCollapse ? "false" : "true");',
            self.app_js,
        )
        self.assertIn("btnToggleChatHistory.focus();", self.app_js)

        # Negative control: no direct .classList.add/toggle("collapsed") on chatHistorySidebar
        # outside setChatHistoryCollapsed.
        self.assertNotRegex(
            self.app_js,
            r'chatHistorySidebar\??\.classList\.add\("collapsed"\)',
        )
        toggle_matches = re.findall(
            r'chatHistorySidebar\??\.classList\.toggle\("collapsed"',
            self.app_js,
        )
        self.assertEqual(
            len(toggle_matches),
            1,
            "All chatHistorySidebar collapse toggles must go through setChatHistoryCollapsed",
        )

    def test_light_theme_tokens_meet_wcag_aa_contrast(self) -> None:
        light_block_match = re.search(
            r"body\.light-theme\s*\{(.*?)\}",
            self.style_css,
            re.S,
        )
        self.assertIsNotNone(
            light_block_match,
            "body.light-theme block must be defined in desktop/ui/style.css",
        )
        tokens = dict(
            re.findall(
                r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,8})\s*;",
                light_block_match.group(1),
            )
        )
        bg_base = tokens.get("--bg-base", "").lower()
        self.assertEqual(bg_base, "#ffffff", "Light theme --bg-base must be #ffffff")

        # Negative control: the previously hardcoded inline hex colors fail WCAG 2.2 AA (4.5:1)
        for legacy_hex in (
            "#4ade80",
            "#f87171",
            "#38bdf8",
            "#10b981",
            "#f59e0b",
            "#94a3b8",
        ):
            self.assertLess(
                _contrast_ratio(legacy_hex, bg_base),
                4.5,
                f"Expected legacy hex {legacy_hex} to fail 4.5:1 contrast on {bg_base}",
            )

        required_text_tokens = (
            "--text-main",
            "--text-primary",
            "--text-secondary",
            "--text-muted",
            "--text-dim",
            "--accent-blue",
            "--accent-green",
            "--accent-amber",
            "--accent-red",
        )
        for token in required_text_tokens:
            self.assertIn(
                token,
                tokens,
                f"Missing {token} in body.light-theme",
            )
            ratio = _contrast_ratio(tokens[token], bg_base)
            self.assertGreaterEqual(
                ratio,
                4.5,
                f"Light-theme token {token} ({tokens[token]}) contrast {ratio:.2f}:1 "
                f"on {bg_base} is below WCAG 2.2 AA 4.5:1 minimum",
            )

    def test_no_inline_hex_text_colors_on_themed_surfaces(self) -> None:
        # Negative controls: scanner must detect raw inline hex and var() hex fallbacks
        self.assertIsNotNone(
            _INLINE_HEX_TEXT_COLOR_RE.search('style="color: #4ade80;"')
        )
        self.assertIsNotNone(
            _INLINE_HEX_TEXT_COLOR_RE.search('style="color: var(--warning, #f59e0b);"')
        )
        self.assertIsNone(
            _INLINE_HEX_TEXT_COLOR_RE.search(
                'style="background-color: #070b14; color: var(--accent-blue);"'
            )
        )

        themed_html = _strip_fixed_dark_overlay(self.index_html)
        self.assertNotIn("startup-resource-overlay", themed_html)
        self.assertIn("desktop-titlebar", themed_html)

        html_violations = _INLINE_HEX_TEXT_COLOR_RE.findall(themed_html)
        self.assertEqual(
            html_violations,
            [],
            f"Inline hex text colors found in desktop/ui/index.html: {html_violations}",
        )

        js_violations = _INLINE_HEX_TEXT_COLOR_RE.findall(self.app_js)
        self.assertEqual(
            js_violations,
            [],
            f"Inline hex text colors found in desktop/ui/app.js: {js_violations}",
        )

        # Verify getUpdateVerificationMeta uses semantic CSS custom properties, not raw hex
        verif_meta_match = re.search(
            r"function getUpdateVerificationMeta\(mode\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(
            verif_meta_match,
            "getUpdateVerificationMeta must be defined in desktop/ui/app.js",
        )
        verif_meta_body = verif_meta_match.group(1)
        accent_values = re.findall(r'accentColor\s*:\s*"([^"]+)"', verif_meta_body)
        self.assertTrue(accent_values, "getUpdateVerificationMeta must set accentColor")
        for val in accent_values:
            self.assertTrue(
                val.startswith("var(--"),
                f"accentColor must reference a CSS theme token, found: {val}",
            )
        tone_classes = re.findall(r'textToneClass\s*:\s*"([^"]+)"', verif_meta_body)
        self.assertEqual(
            set(tone_classes),
            {"text-success", "text-warning", "text-muted"},
            f"Unexpected textToneClass values in getUpdateVerificationMeta: {tone_classes}",
        )

        # Verify #lifecycle-tray-disabled-reason uses text-warning without undefined --warning
        self.assertIn("lifecycle-tray-disabled-reason", self.parsed.elements_by_id)
        _, tray_attrs = self.parsed.elements_by_id["lifecycle-tray-disabled-reason"]
        self.assertIn("text-warning", tray_attrs.get("class", "").split())
        self.assertNotIn("--warning", tray_attrs.get("style", ""))

        # Verify #floating-update-pct does not carry .text-accent (!important conflict)
        self.assertIn("floating-update-pct", self.parsed.elements_by_id)
        _, pct_attrs = self.parsed.elements_by_id["floating-update-pct"]
        self.assertNotIn("text-accent", pct_attrs.get("class", "").split())


if __name__ == "__main__":
    unittest.main()
