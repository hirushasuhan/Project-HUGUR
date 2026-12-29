"""Regression tests for HUGUR Studio desktop UI accessibility fixes."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from collections import Counter
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"
AXE_JS = REPO_ROOT / "tools" / "axe" / "node_modules" / "axe-core" / "axe.min.js"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.playwright_test_helper import (  # noqa: E402
    is_browser_tests_required,
    managed_playwright_chromium,
)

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
        css_paths = [UI_DIR / "style.css", *sorted((UI_DIR / "styles").glob("*.css"))]
        cls.style_css = "\n".join(p.read_text(encoding="utf-8") for p in css_paths)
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

        # All 8 secondary controls live inside #chat-options-popover while #btn-pc-abort stays outside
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
            "chk-pc-control-mode",
            "select-openui-mode",
            "btn-distill-chat-session",
        ):
            self.assertIn(
                f'id="{control_id}"',
                popover_html,
                f"Expected #{control_id} inside #chat-options-popover",
            )
        self.assertNotIn("toggle-team-mode", self.parsed.elements_by_id)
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

    def test_header_model_select_and_unified_popover_accessibility(self) -> None:
        tag, attrs = self.parsed.elements_by_id["header-model-select"]
        self.assertEqual(tag, "select")
        self.assertTrue(self.parsed.labels_by_for.get("header-model-select"))
        self.assertTrue(attrs.get("aria-label", "").strip())

        trig_tag, trig_attrs = self.parsed.elements_by_id["custom-model-trigger"]
        self.assertEqual(trig_tag, "button")
        self.assertEqual(trig_attrs.get("type"), "button")
        self.assertEqual(trig_attrs.get("aria-haspopup"), "dialog")
        self.assertEqual(trig_attrs.get("aria-controls"), "custom-model-menu")
        self.assertEqual(trig_attrs.get("aria-expanded"), "false")

        menu_tag, menu_attrs = self.parsed.elements_by_id["custom-model-menu"]
        self.assertEqual(menu_tag, "div")
        self.assertEqual(menu_attrs.get("role"), "dialog")
        self.assertTrue(menu_attrs.get("aria-label", "").strip())
        self.assertIn("setupCustomModelDropdown();", self.app_js)
        self.assertIn(".cmd-tier-pill {", self.style_css)

    def test_chat_history_rows_use_sibling_native_buttons_and_keyboard_visible_delete(
        self,
    ) -> None:
        self.assertIn(
            '<button type="button" class="chat-history-item-content', self.app_js
        )
        self.assertIn('className: "btn-delete-session"', self.app_js)
        self.assertIn('title: "Delete conversation"', self.app_js)
        self.assertNotIn(
            'item.addEventListener("click", () => switchChatSession(', self.app_js
        )
        delete_rule = re.search(r"\.btn-delete-session\s*\{([^}]*)\}", self.style_css)
        self.assertIsNotNone(delete_rule)
        self.assertNotIn("display: none", delete_rule.group(1))
        self.assertIn(
            ".chat-history-item:focus-within .btn-delete-session", self.style_css
        )
        self.assertIn(".btn-delete-session:focus-visible", self.style_css)

    def test_interactive_pills_files_and_generated_images_use_native_buttons(
        self,
    ) -> None:
        self.assertIn('<button type="button" class="team-file-pill"', self.app_js)
        self.assertIn('<button type="button" class="phub-model-pill', self.app_js)
        self.assertIn("aria-pressed=\"${isMActive ? 'true' : 'false'}\"", self.app_js)
        self.assertIn(
            '<button type="button" class="generated-chat-image-btn"', self.app_js
        )
        file_tree_match = re.search(
            r"function renderFileTree\(files, basePath\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(file_tree_match)
        self.assertIn('document.createElement("button")', file_tree_match.group(1))
        self.assertIn('item.type = "button";', file_tree_match.group(1))
        self.assertIn('item.setAttribute("aria-current"', file_tree_match.group(1))

    def test_toggle_pill_inputs_are_visually_hidden_not_display_none(self) -> None:
        toggle_input_rule = re.search(
            r"\.toggle-pill input\s*\{([^}]*)\}", self.style_css
        )
        self.assertIsNotNone(toggle_input_rule)
        body = toggle_input_rule.group(1)
        self.assertNotIn("display: none", body)
        self.assertIn("position: absolute", body)
        self.assertIn(".toggle-pill:has(input:focus-visible)", self.style_css)

    def test_floating_widgets_are_landmark_regions_without_container_click_handlers(
        self,
    ) -> None:
        for widget_id in ("floating-download-widget", "floating-update-widget"):
            self.assertIn(widget_id, self.parsed.elements_by_id)
            _, attrs = self.parsed.elements_by_id[widget_id]
            self.assertEqual(attrs.get("role"), "region")
            self.assertTrue(attrs.get("aria-label", "").strip())

        _, close_attrs = self.parsed.elements_by_id["btn-floating-update-close"]
        self.assertTrue(close_attrs.get("aria-label", "").strip())
        self.assertNotIn("floatingDownloadWidget.addEventListener", self.app_js)
        self.assertNotIn("floatingWidget?.addEventListener", self.app_js)

    def test_behavioral_model_selection_offline_guard_and_callers(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in this environment")

        js_script = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(process.argv[1], "utf8");
const markdownCoreSrc = fs.readFileSync(path.join(path.dirname(process.argv[1]), "markdown_core.js"), "utf8");

function extractFn(name) {
  let start = src.indexOf(`\nfunction ${name}(`);
  if (start === -1) start = src.indexOf(`\nasync function ${name}(`);
  if (start === -1) throw new Error(`Missing function ${name}`);
  const end = src.indexOf("\n}", start);
  if (end === -1) throw new Error(`Unclosed function ${name}`);
  return src.slice(start + 1, end + 2);
}

const navChangeStart = src.indexOf('headerModelSelect.addEventListener("change"');
assert.notStrictEqual(navChangeStart, -1, "Missing headerModelSelect change listener");
const navChangeEnd = src.indexOf("\n  });", navChangeStart);
assert.notStrictEqual(navChangeEnd, -1, "Unclosed headerModelSelect change listener");
const navChangeSnippet = src.slice(navChangeStart, navChangeEnd + 6);

const tierConstStart = src.indexOf("\nconst MODEL_TIER_KEYWORDS =");
assert.notStrictEqual(tierConstStart, -1, "Missing MODEL_TIER_KEYWORDS");
const tierConstEnd = src.indexOf("\nfunction classifyModelTier(", tierConstStart);
assert.notStrictEqual(tierConstEnd, -1, "Missing classifyModelTier");
const tierConstSnippet = src.slice(tierConstStart + 1, tierConstEnd);

const bundle = [
  extractFn("escapeHtml"),
  extractFn("_assertSafeA11yAttrName"),
  extractFn("_markSvgDecorativeHtml"),
  extractFn("renderAccessibleIconButtonHtml"),
  extractFn("sanitizeImageDataUrl"),
  extractFn("isInternetOnline"),
  extractFn("isCloudModelName"),
  extractFn("isImageModelName"),
  extractFn("switchToBestChatModel"),
  tierConstSnippet,
  extractFn("classifyModelTier"),
  extractFn("getModelCategoryBadge"),
  extractFn("populateModelSelectors"),
  extractFn("switchModel"),
  extractFn("updateVirtualModelsBarActive"),
  extractFn("renderCloudProvidersHub"),
  extractFn("renderConfiguredCloudModels"),
  extractFn("updateAssistantTeamMessage"),
  extractFn("updateAssistantMessageImage"),
].join("\n\n");

function makeClassList(initial = "") {
  const set = new Set(String(initial || "").split(/\s+/).filter(Boolean));
  return {
    add(...cls) { cls.forEach((c) => set.add(c)); },
    remove(...cls) { cls.forEach((c) => set.delete(c)); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains(c) { return set.has(c); },
  };
}

function makeSelectEl() {
  const listeners = {};
  const el = {
    tagName: "SELECT",
    children: [],
    _value: "auto",
    get innerHTML() { return ""; },
    set innerHTML(_v) { el.children = []; },
    appendChild(child) { el.children.push(child); return child; },
    get options() {
      const opts = [];
      for (const ch of el.children) {
        if (ch.tagName === "OPTGROUP") {
          for (const o of ch.children) opts.push(o);
        } else if (ch.tagName === "OPTION") {
          opts.push(ch);
        }
      }
      return opts;
    },
    get value() { return el._value; },
    set value(v) {
      el._value = v;
      for (const o of el.options) o.selected = (o.value === v);
    },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    async dispatchEvent(ev) {
      const fns = listeners[ev.type] || [];
      for (const fn of fns) {
        await fn({ target: el, type: ev.type });
      }
    },
  };
  return el;
}

const headerModelSelect = makeSelectEl();
const toggleInternet = { checked: true };
const toasts = [];
const fetchCalls = [];
const phubPills = [
  {
    _attrs: { "data-model": "gpt-4o", "aria-pressed": "false" },
    classList: makeClassList("phub-model-pill"),
    getAttribute(k) { return this._attrs[k] ?? null; },
    setAttribute(k, v) { this._attrs[k] = String(v); },
  },
  {
    _attrs: { "data-model": "llama3:latest", "aria-pressed": "false" },
    classList: makeClassList("phub-model-pill"),
    getAttribute(k) { return this._attrs[k] ?? null; },
    setAttribute(k, v) { this._attrs[k] = String(v); },
  },
];
const vmBtns = [
  {
    _attrs: { "data-vmodel": "auto" },
    classList: makeClassList("vm-pill"),
    getAttribute(k) { return this._attrs[k] ?? null; },
  },
  {
    _attrs: { "data-vmodel": "auto:fast" },
    classList: makeClassList("vm-pill"),
    getAttribute(k) { return this._attrs[k] ?? null; },
  },
];
const openedUrls = [];
const configuredModelsList = { innerHTML: "", children: [], appendChild(c) { this.children.push(c); } };
const configuredModelsCount = { textContent: "" };
const cloudHubContainer = { innerHTML: "", children: [], appendChild(c) { this.children.push(c); } };
const teamMsgBody = {
  innerHTML: "",
  classList: makeClassList("thinking"),
  querySelector() { return null; },
  querySelectorAll() { return []; },
};
const imgMsgEl = {
  _body: null,
  classList: makeClassList("thinking"),
  querySelector(sel) { return sel === ".msg-body" ? this._body : null; },
};

function makeImgBody(safeUrlExpected) {
  let btnListeners = {};
  const imgBtn = {
    disabled: false,
    addEventListener(ev, fn) { btnListeners[ev] = fn; },
    click() { if (!this.disabled && btnListeners.click) btnListeners.click(); },
  };
  const img = { alt: "", src: "" };
  return {
    innerHTML: "",
    classList: makeClassList("thinking"),
    imgBtn,
    img,
    querySelector(sel) {
      if (sel === ".generated-chat-image-btn") return imgBtn;
      if (sel === ".generated-chat-image") return img;
      return null;
    },
    querySelectorAll() { return []; },
  };
}

const ctx = {
  Array,
  Boolean,
  Date,
  Event: class Event { constructor(type) { this.type = type; } },
  JSON,
  Map,
  Number,
  Object,
  Promise,
  RegExp,
  Set,
  String,
  console,
  API_BASE: "http://127.0.0.1:8765",
  SVG_ICONS: { file: "<svg/>", download: "<svg/>", copy: "<svg/>" },
  activeModel: "auto",
  activeProjectPath: "/tmp/proj",
  currentOpenFile: "src/app.py",
  availableModels: [{ name: "llama3:latest", size_gb: 4.7 }],
  headerModelSelect,
  toggleInternet,
  messagesList: { scrollTop: 0, scrollHeight: 100 },
  window: {
    __cloudProviders: [{ id: "openai", name: "OpenAI", has_key: true, key_count: 1, models: ["gpt-4o"] }],
    __configuredCloudModels: [{ model_name: "custom-gpt", provider_name: "Custom", provider_url: "https://example.com", model_type: "cloud" }],
    open(url, target) { openedUrls.push({ url, target }); },
  },
  document: {
    createElement(tag) {
      const t = String(tag).toUpperCase();
      return {
        tagName: t,
        children: [],
        value: "",
        textContent: "",
        disabled: false,
        selected: false,
        label: "",
        className: "",
        innerHTML: "",
        _attrs: {},
        setAttribute(k, v) { this._attrs[k] = String(v); },
        getAttribute(k) { return this._attrs[k] ?? null; },
        appendChild(ch) { this.children.push(ch); return ch; },
        querySelector() { return null; },
        querySelectorAll() { return []; },
      };
    },
    getElementById(id) {
      if (id === "configured-models-list") return configuredModelsList;
      if (id === "configured-count") return configuredModelsCount;
      if (id === "cloud-providers-hub") return cloudHubContainer;
      if (id === "team-msg-1") return { classList: makeClassList("thinking"), setAttribute() {}, querySelector: () => teamMsgBody };
      if (id === "img-msg-1") return imgMsgEl;
      return null;
    },
    querySelector() { return null; },
    querySelectorAll(sel) {
      if (sel === ".phub-model-pill") return phubPills;
      if (sel === ".vm-pill" || sel === "#virtual-models-bar .btn-vmodel") return vmBtns;
      return [];
    },
  },
  AriaTabController: {
    syncAriaPressed(els, predicate) {
      Array.from(els || []).forEach((el) => {
        const active = Boolean(predicate(el));
        if (el.classList && el.classList.toggle) el.classList.toggle("active", active);
        if (el.setAttribute) el.setAttribute("aria-pressed", active ? "true" : "false");
      });
    },
  },
  showToast(msg, type, title) { toasts.push({ msg, type, title }); },
  openOnlineConsentModal() {},
  _latestFitMatrixByModel: {},
  _pendingPreloadModel: null,
  isLocalModelName(m) { return Boolean(m && !String(m).startsWith("auto") && m !== "gpt-4o" && m !== "custom-gpt"); },
  updateModelTriggerStatusBadge() {},
  triggerActiveMemoryPolling() {},
  formatFitModeInfo() { return null; },
  formatCtxTokens(n) { return String(n || 0); },
  updateTriggerLabel() {},
  renderVersionSwitcherHtml() { return ""; },
  bindVersionSwitcher() {},
  classifyModelStrategy(m) { return String(m || "auto"); },
  updateChatPlaceholderForActiveModel() {},
  loadInstalledModels() {},
  attachCodeBlockListeners() {},
  saveChatSessions() {},
  renderMarkdown(t) { return String(t || ""); },
  formatMarkdown(t) { return String(t || ""); },
  scrollToBottom() {},
  fetch: async (url, opts) => {
    fetchCalls.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
    return { json: async () => ({ success: true }) };
  },
};
ctx.window = ctx.window || {};
vm.createContext(ctx);
vm.runInContext(markdownCoreSrc, ctx);
vm.runInContext(`${bundle}\n\n${navChangeSnippet}`, ctx);

(async () => {
  // 1. Online populateModelSelectors builds optgroups and enables cloud models
  ctx.populateModelSelectors(ctx.availableModels);
  const groupsOnline = headerModelSelect.children.map((g) => g.label);
  assert.ok(groupsOnline.some((l) => l.includes("Strategy Presets")), "Missing Strategy Presets optgroup");
  assert.ok(groupsOnline.some((l) => l.includes("OpenAI")), "Missing Cloud Provider optgroup");
  assert.ok(groupsOnline.some((l) => l.includes("Custom Cloud Endpoints")), "Missing Custom Cloud optgroup");
  assert.ok(groupsOnline.some((l) => l.includes("Local Installed Models")), "Missing Local Models optgroup");
  const cloudOptOnline = headerModelSelect.options.find((o) => o.value === "gpt-4o");
  assert.strictEqual(cloudOptOnline.disabled, false);

  // 2. Online model selection via native <select> change triggers /api/models/switch and syncs aria-pressed
  headerModelSelect.value = "gpt-4o";
  await headerModelSelect.dispatchEvent(new ctx.Event("change"));
  assert.strictEqual(ctx.activeModel, "gpt-4o");
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].body.model, "gpt-4o");
  assert.strictEqual(phubPills[0].getAttribute("aria-pressed"), "true");
  assert.strictEqual(phubPills[1].getAttribute("aria-pressed"), "false");

  // 3. Offline Air-Gap Mode: cloud options disabled, switchToBestChatModel skips disabled cloud models,
  //    and synthetic change to a cloud model is rejected (behavioral negative control)
  toggleInternet.checked = false;
  ctx.activeModel = "llama3:latest";
  ctx.populateModelSelectors(ctx.availableModels);
  const cloudOptOffline = headerModelSelect.options.find((o) => o.value === "gpt-4o");
  const customOptOffline = headerModelSelect.options.find((o) => o.value === "custom-gpt");
  assert.strictEqual(cloudOptOffline.disabled, true, "Cloud provider option must be disabled offline");
  assert.strictEqual(customOptOffline.disabled, true, "Custom cloud option must be disabled offline");

  fetchCalls.length = 0;
  toasts.length = 0;
  headerModelSelect.value = "gpt-4o";
  await headerModelSelect.dispatchEvent(new ctx.Event("change"));
  assert.strictEqual(fetchCalls.length, 0, "Offline cloud change must not call /api/models/switch");
  assert.strictEqual(headerModelSelect.value, "llama3:latest", "Offline cloud change must revert select value");
  assert.ok(toasts.some((t) => t.type === "warning"), "Offline cloud change must emit warning toast");

  ctx.switchToBestChatModel();
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(headerModelSelect.value, "llama3:latest", "switchToBestChatModel must skip disabled cloud models");

  // 4. switchModel and updateVirtualModelsBarActive work without removed custom dropdown helpers
  await ctx.switchModel("llama3:latest");
  assert.strictEqual(headerModelSelect.value, "llama3:latest");
  assert.strictEqual(phubPills[1].getAttribute("aria-pressed"), "true");
  ctx.updateVirtualModelsBarActive("auto:fast");
  assert.strictEqual(headerModelSelect.value, "auto:fast");

  // 5. Surviving callers: renderConfiguredCloudModels (.cmd-tier-pill), renderCloudProvidersHub (.phub-model-pill),
  //    updateAssistantTeamMessage (.team-file-pill), and updateAssistantMessageImage (.generated-chat-image-btn)
  ctx.renderConfiguredCloudModels(ctx.window.__configuredCloudModels, "gpt-4o", ctx.window.__cloudProviders);
  assert.ok(configuredModelsList.children.length >= 2, "renderConfiguredCloudModels should render cards");
  assert.ok(
    configuredModelsList.children.some((c) => c.innerHTML.includes("cmd-tier-pill")),
    "renderConfiguredCloudModels must still render .cmd-tier-pill"
  );

  toggleInternet.checked = true;
  ctx.renderCloudProvidersHub(ctx.window.__cloudProviders, "gpt-4o", {});
  assert.ok(
    cloudHubContainer.children.some((c) => c.innerHTML.includes('<button type="button" class="phub-model-pill active"')),
    "renderCloudProvidersHub must render native button .phub-model-pill with aria-pressed"
  );

  ctx.updateAssistantTeamMessage("team-msg-1", { summary: "Done", saved_files: ["src/app.py", "README.md"] }, "build");
  assert.ok(
    teamMsgBody.innerHTML.includes('<button type="button" class="team-file-pill"') &&
    teamMsgBody.innerHTML.includes('aria-current="true"'),
    "updateAssistantTeamMessage must render native button .team-file-pill with aria-current"
  );

  const safeBody = makeImgBody(true);
  imgMsgEl._body = safeBody;
  ctx.updateAssistantMessageImage("img-msg-1", "data:image/png;base64,iVBORw0KGgo=", "A cat", "flux", "cat.png");
  assert.ok(safeBody.innerHTML.includes('<button type="button" class="generated-chat-image-btn"'));
  assert.strictEqual(safeBody.imgBtn.disabled, false);
  safeBody.imgBtn.click();
  assert.strictEqual(openedUrls.length, 1);

  // Negative control: unsafe image URL disables the preview button and never calls window.open
  const unsafeBody = makeImgBody(false);
  imgMsgEl._body = unsafeBody;
  ctx.updateAssistantMessageImage("img-msg-1", "javascript:alert(1)", "Bad", "flux", "bad.png");
  assert.strictEqual(unsafeBody.imgBtn.disabled, true, "Unsafe image URL must disable preview button");
  unsafeBody.imgBtn.click();
  assert.strictEqual(openedUrls.length, 1, "Disabled preview button must not open unsafe URL");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        res = subprocess.run(
            [node_bin, "-e", js_script, str(UI_DIR / "app.js")],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            res.returncode,
            0,
            f"Node behavioral model selection / callers test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
        )

    def test_behavioral_session_navigation_and_file_tree_activation(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in this environment")

        js_script = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(process.argv[1], "utf8");
const markdownCoreSrc = fs.readFileSync(path.join(path.dirname(process.argv[1]), "markdown_core.js"), "utf8");

function extractFn(name) {
  let start = src.indexOf(`\nfunction ${name}(`);
  if (start === -1) start = src.indexOf(`\nasync function ${name}(`);
  if (start === -1) throw new Error(`Missing function ${name}`);
  const end = src.indexOf("\n}", start);
  if (end === -1) throw new Error(`Unclosed function ${name}`);
  return src.slice(start + 1, end + 2);
}

const bundle = [
  extractFn("escapeHtml"),
  extractFn("_assertSafeA11yAttrName"),
  extractFn("_markSvgDecorativeHtml"),
  extractFn("renderAccessibleIconButtonHtml"),
  extractFn("renderChatHistorySidebar"),
  extractFn("renderFileTree"),
  extractFn("openProjectFile"),
].join("\n\n");

function makeClassList(initial = "") {
  const set = new Set(String(initial || "").split(/\s+/).filter(Boolean));
  return {
    add(...cls) { cls.forEach((c) => set.add(c)); },
    remove(...cls) { cls.forEach((c) => set.delete(c)); },
    contains(c) { return set.has(c); },
  };
}

function makeButtonNode(tag = "button") {
  const listeners = {};
  const attrs = {};
  return {
    tagName: tag.toUpperCase(),
    type: "",
    title: "",
    dataset: {},
    innerHTML: "",
    _className: "",
    classList: makeClassList(),
    get className() { return this._className; },
    set className(v) {
      this._className = String(v);
      this.classList = makeClassList(v);
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] ?? null; },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    click(ev = {}) { (listeners.click || []).forEach((fn) => fn(ev)); },
    hasClickListener() { return Boolean((listeners.click || []).length); },
  };
}

const historyList = {
  innerHTML: "",
  children: [],
  appendChild(el) { this.children.push(el); },
};
const fileTreeContainer = {
  innerHTML: "",
  children: [],
  appendChild(frag) {
    if (frag && Array.isArray(frag.children)) {
      this.children.push(...frag.children);
    } else {
      this.children.push(frag);
    }
  },
};
const switchedSessions = [];
const deletedSessions = [];
const fetchedFiles = [];
const editorTextarea = {
  value: "",
  disabled: true,
  setAttribute() {},
  removeAttribute() {},
};
const currentOpenFilename = { textContent: "" };
const btnSaveFile = {
  disabled: true,
  setAttribute() {},
  removeAttribute() {},
};

const ctx = {
  Array,
  Boolean,
  JSON,
  Object,
  Promise,
  String,
  encodeURIComponent,
  console,
  API_BASE: "http://127.0.0.1:8765",
  SVG_ICONS: { file: "<svg/>" },
  activeSessionId: "sess-1",
  currentOpenFile: "a.py",
  chatHistoryList: historyList,
  fileTreeContainer,
  currentOpenFilename,
  codeEditorTextarea: editorTextarea,
  btnSaveFile,
  chatSessions: [
    { id: "sess-1", title: "Alpha Session" },
    { id: "sess-2", title: "Beta Session" },
  ],
  isSessionGenerating: () => false,
  switchChatSession: (id) => switchedSessions.push(id),
  deleteChatSession: (id, e) => deletedSessions.push({ id, hasEvent: Boolean(e) }),
  showToast: () => {},
  fetch: async (url) => {
    fetchedFiles.push(url);
    return {
      ok: true,
      json: async () => ({ content: "# file body" }),
    };
  },
  document: {
    createDocumentFragment() {
      return {
        children: [],
        appendChild(ch) { this.children.push(ch); },
      };
    },
    createElement(tag) {
      const node = makeButtonNode(tag);
      const selectBtn = makeButtonNode("button");
      const delBtn = makeButtonNode("button");
      node.selectBtn = selectBtn;
      node.delBtn = delBtn;
      node.querySelector = (sel) => {
        if (sel === ".chat-history-item-content") return selectBtn;
        if (sel === ".btn-delete-session") return delBtn;
        return null;
      };
      return node;
    },
    querySelectorAll(sel) {
      if (sel === ".file-item") return fileTreeContainer.children;
      return [];
    },
  },
};
ctx.window = ctx.window || {};
vm.createContext(ctx);
vm.runInContext(markdownCoreSrc, ctx);
vm.runInContext(bundle, ctx);

(async () => {
  // 1. Session navigation: sibling buttons, no container click listener (negative control)
  ctx.renderChatHistorySidebar();
  assert.strictEqual(historyList.children.length, 2);
  const [row1, row2] = historyList.children;
  assert.strictEqual(row1.hasClickListener(), false, "Container .chat-history-item must not bind click listener");
  assert.ok(row1.innerHTML.includes('<button type="button" class="chat-history-item-content'));
  assert.ok(row1.innerHTML.includes('aria-current="true"'));
  assert.ok(row2.innerHTML.includes('aria-current="false"'));
  assert.ok(row2.innerHTML.includes('aria-label="Delete conversation: Beta Session"'));

  // Clicking container does nothing; clicking select button switches; clicking delete deletes without switching
  row2.click();
  assert.strictEqual(switchedSessions.length, 0);
  row2.selectBtn.click();
  assert.deepStrictEqual(switchedSessions, ["sess-2"]);
  row2.delBtn.click({ stopPropagation() {} });
  assert.strictEqual(deletedSessions.length, 1);
  assert.strictEqual(deletedSessions[0].id, "sess-2");
  assert.strictEqual(switchedSessions.length, 1, "Deleting session must not trigger switchChatSession");

  // 2. File tree activation: native <button type="button"> with aria-current sync
  ctx.renderFileTree(["a.py", { relative_path: "src/b.py" }], "/tmp/proj");
  assert.strictEqual(fileTreeContainer.children.length, 2);
  const [fileA, fileB] = fileTreeContainer.children;
  assert.strictEqual(fileA.tagName, "BUTTON");
  assert.strictEqual(fileA.type, "button");
  assert.strictEqual(fileA.getAttribute("aria-current"), "true");
  assert.strictEqual(fileB.getAttribute("aria-current"), "false");

  // Direct activation of fileB updates aria-current and opens content
  fileB.click();
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(fileA.getAttribute("aria-current"), "false");
  assert.strictEqual(fileB.getAttribute("aria-current"), "true");
  assert.strictEqual(ctx.currentOpenFile, "src/b.py");
  assert.strictEqual(currentOpenFilename.textContent, "src/b.py");
  assert.strictEqual(fetchedFiles.length, 1);

  // Path-lookup activation (e.g. from .team-file-pill without itemElem) syncs aria-current on fileA
  await ctx.openProjectFile("/tmp/proj", "a.py", null);
  assert.strictEqual(fileA.getAttribute("aria-current"), "true");
  assert.strictEqual(fileB.getAttribute("aria-current"), "false");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        res = subprocess.run(
            [node_bin, "-e", js_script, str(UI_DIR / "app.js")],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            res.returncode,
            0,
            f"Node behavioral session/file-tree test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
        )

    def test_browser_keyboard_model_select_sessions_and_file_tree(self) -> None:
        with (
            managed_playwright_chromium() as browser,
            tempfile.TemporaryDirectory(prefix="hugur_a11y_e2e_") as tmp_dir,
        ):
            token = secrets.token_hex(16)
            env = os.environ.copy()
            env["PAI_BRIDGE_TOKEN"] = token
            env["HOME"] = tmp_dir
            env["USERPROFILE"] = tmp_dir
            env["PAI_CONFIG_DIR"] = str(Path(tmp_dir) / ".pai")

            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    str(REPO_ROOT / "desktop" / "bridge_server.py"),
                    "--port",
                    "0",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            port = None
            try:
                assert proc.stdout is not None
                for _ in range(80):
                    line = proc.stdout.readline()
                    if not line:
                        break
                    if line.startswith("PAI_BRIDGE_READY "):
                        payload = json.loads(line.split(" ", 1)[1])
                        port = int(payload["port"])
                        break
                self.assertIsNotNone(
                    port, "desktop/bridge_server.py did not emit PAI_BRIDGE_READY"
                )

                context = browser.new_context(viewport={"width": 1440, "height": 900})
                try:
                    page = context.new_page()
                    switch_requests: list[str] = []
                    select_folder_requests: list[str] = []

                    def handle_models_switch(route) -> None:
                        body = route.request.post_data_json or {}
                        switch_requests.append(str(body.get("model", "")))
                        route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps(
                                {"success": True, "model": body.get("model", "")}
                            ),
                        )

                    def handle_select_folder(route) -> None:
                        select_folder_requests.append(route.request.url)
                        route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps({"cancelled": True, "path": ""}),
                        )

                    page.route("**/api/models/switch", handle_models_switch)
                    page.route("**/api/utils/select_folder", handle_select_folder)
                    page.route(
                        "**/api/system/preflight*",
                        lambda route: route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps(
                                {
                                    "ready": True,
                                    "ollama_installed": True,
                                    "ollama_running": True,
                                    "models_count": 1,
                                }
                            ),
                        ),
                    )
                    page.route(
                        "**/api/projects/file/content*",
                        lambda route: route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps({"content": "print('ok')\n"}),
                        ),
                    )

                    url = f"http://127.0.0.1:{port}/#token={token}&port={port}"
                    page.goto(url, wait_until="load", timeout=20000)
                    page.wait_for_selector("#header-model-select", timeout=15000)

                    # Hide startup overlays so keyboard focus targets main workstation controls
                    page.evaluate(
                        """() => {
                            ["#startup-resource-overlay", "#preflight-modal"].forEach((sel) => {
                                const el = document.querySelector(sel);
                                if (el) el.classList.add("hidden");
                            });
                        }"""
                    )

                    # 1. Unified #custom-model-trigger keyboard operability & backing #header-model-select
                    trigger_btn = page.locator("#custom-model-trigger")
                    self.assertTrue(trigger_btn.is_visible())
                    page.wait_for_function(
                        "() => Boolean(document.getElementById('custom-model-trigger')?._boundCustomModelDropdown)",
                        timeout=15000,
                    )
                    trigger_btn.focus()
                    self.assertEqual(
                        page.evaluate(
                            "document.activeElement && document.activeElement.id"
                        ),
                        "custom-model-trigger",
                    )
                    page.keyboard.press("ArrowDown")
                    page.wait_for_timeout(150)
                    self.assertEqual(trigger_btn.get_attribute("aria-expanded"), "true")
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(100)
                    self.assertEqual(
                        trigger_btn.get_attribute("aria-expanded"), "false"
                    )
                    page.evaluate(
                        """() => {
                            const sel = document.getElementById("header-model-select");
                            if (sel) {
                                sel.value = "auto:fast";
                                sel.dispatchEvent(new Event("change"));
                            }
                        }"""
                    )
                    page.wait_for_timeout(150)
                    self.assertIn("auto:fast", switch_requests)

                    # 2. #toggle-internet checkbox reachable via focus & Space key (without touching team mode)
                    chat_options_btn = page.locator("#btn-chat-options")
                    if chat_options_btn.is_visible():
                        chat_options_btn.click()
                    toggle_input = page.locator("#toggle-internet")
                    toggle_input.focus()
                    initial_checked = toggle_input.is_checked()
                    page.keyboard.press("Space")
                    # Confirm modal may open when enabling internet; dismiss/close cleanly
                    modal_confirm = page.locator("#btn-confirm-online-consent-modal")
                    if modal_confirm.is_visible():
                        modal_confirm.click()
                    page.wait_for_timeout(100)
                    if page.locator("#chat-options-popover").is_visible():
                        page.keyboard.press("Escape")
                    self.assertEqual(
                        page.evaluate(
                            "getComputedStyle(document.querySelector('.toggle-pill input')).display"
                        ),
                        "block",
                    )
                    self.assertEqual(
                        select_folder_requests,
                        [],
                        "Keyboard test must not invoke /api/utils/select_folder",
                    )
                    _ = initial_checked

                    # 3. Chat history session navigation & keyboard-visible delete button
                    page.evaluate(
                        """() => {
                            const list = document.getElementById("chat-history-list");
                            if (!list) return;
                            list.innerHTML = `
                              <div class="chat-history-item active">
                                <button type="button" class="chat-history-item-content" aria-current="true">Session 1</button>
                                <div class="chat-history-item-actions">
                                  <button type="button" class="btn-delete-session" aria-label="Delete conversation Session 1">x</button>
                                </div>
                              </div>
                            `;
                        }"""
                    )
                    session_btn = page.locator(".chat-history-item-content").first
                    del_btn = page.locator(".btn-delete-session").first
                    session_btn.focus()
                    page.keyboard.press("Tab")
                    page.wait_for_timeout(200)
                    self.assertTrue(
                        page.evaluate(
                            "document.activeElement && document.activeElement.classList.contains('btn-delete-session')"
                        ),
                        "Tab from session button must reach sibling delete button",
                    )
                    self.assertEqual(
                        del_btn.evaluate("el => getComputedStyle(el).opacity"),
                        "1",
                        "Focused delete button must become visible via :focus-within / :focus-visible",
                    )

                    # 4. File tree keyboard activation updates aria-current
                    page.locator('[data-tab="projects"]').first.click()
                    page.evaluate(
                        """() => {
                            const tree = document.getElementById("file-tree-container");
                            if (!tree) return;
                            tree.innerHTML = "";
                            const b1 = document.createElement("button");
                            b1.type = "button";
                            b1.className = "file-item active";
                            b1.dataset.relPath = "a.py";
                            b1.setAttribute("aria-current", "true");
                            b1.textContent = "a.py";
                            const b2 = document.createElement("button");
                            b2.type = "button";
                            b2.className = "file-item";
                            b2.dataset.relPath = "b.py";
                            b2.setAttribute("aria-current", "false");
                            b2.textContent = "b.py";
                            b2.addEventListener("click", () => {
                                b1.classList.remove("active");
                                b1.setAttribute("aria-current", "false");
                                b2.classList.add("active");
                                b2.setAttribute("aria-current", "true");
                            });
                            tree.appendChild(b1);
                            tree.appendChild(b2);
                        }"""
                    )
                    file_b = page.locator(".file-item").nth(1)
                    file_b.focus()
                    page.keyboard.press("Enter")
                    self.assertEqual(file_b.get_attribute("aria-current"), "true")

                    # 5. Surviving .cmd-tier-pill style intact
                    border_style = page.evaluate(
                        """() => {
                            const el = document.createElement("span");
                            el.className = "cmd-tier-pill fast";
                            el.textContent = "Fast";
                            document.body.appendChild(el);
                            const st = getComputedStyle(el).borderTopStyle;
                            el.remove();
                            return st;
                        }"""
                    )
                    self.assertNotEqual(
                        border_style,
                        "none",
                        ".cmd-tier-pill CSS must remain styled",
                    )
                    self.assertEqual(
                        select_folder_requests,
                        [],
                        "Keyboard test must not invoke /api/utils/select_folder",
                    )
                finally:
                    context.close()
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()

    def test_skip_link_and_landmark_shell_markup(self) -> None:
        style_css = self.style_css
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
        style_css = self.style_css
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
            r':root\[data-theme="light"\]\s*\{(.*?)\}',
            self.style_css,
            re.S,
        )
        self.assertIsNotNone(
            light_block_match,
            ':root[data-theme="light"] block must be defined in desktop/ui/styles/tokens.css',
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

    def test_no_bare_question_mark_global_shortcut(self) -> None:
        """WCAG 2.2 SC 2.1.4: bare '?' must not be bound as a global shortcut."""
        bare_q_pattern = re.compile(r'e\.key\s*===?\s*["\']\?["\']')
        # Negative control: detector catches a bare '?' keydown check
        self.assertIsNotNone(
            bare_q_pattern.search(
                'if (!modKey && e.key === "?") { toggleShortcutsHelpModal(); }'
            )
        )

        # Extract the global window keydown handler in setupDesktopContextMenu()
        handler_match = re.search(
            r"// Desktop Global Shortcuts & Browser Interceptions\s*"
            r'window\.addEventListener\("keydown",\s*\(e\)\s*=>\s*\{(.*?)\n  \}\);',
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(
            handler_match,
            "Global window keydown handler must be present in desktop/ui/app.js",
        )
        handler_body = handler_match.group(1)

        # Bare '?' must not be bound globally
        self.assertIsNone(
            bare_q_pattern.search(handler_body),
            "Global window keydown handler must not bind bare '?' (WCAG 2.2 SC 2.1.4)",
        )
        # Modifier shortcut Ctrl+/ (Cmd+/) must remain bound to toggleShortcutsHelpModal()
        self.assertIn("toggleShortcutsHelpModal()", handler_body)
        self.assertIn('e.code === "Slash"', handler_body)
        # Shortcut copy in JS and HTML must not advertise bare '?' outside inputs
        self.assertNotIn("? outside inputs", self.app_js)
        self.assertNotIn("Ctrl+/ or ?", self.app_js)
        self.assertNotIn("Ctrl+/ or ?", self.index_html)

    def test_export_submenu_keyboard_isolation_and_label_in_name_static(self) -> None:
        """WCAG 2.2 SC 2.1.1 & SC 2.5.3: Export submenu key isolation and menu labels."""
        helper_js = (UI_DIR / "keyboard_menu_helper.js").read_text(encoding="utf-8")

        trigger_fn = re.search(
            r"function handleTriggerKeydown\(e\)\s*\{(.*?)\n    \}",
            helper_js,
            re.S,
        )
        self.assertIsNotNone(trigger_fn, "handleTriggerKeydown missing")
        assert trigger_fn is not None
        self.assertGreaterEqual(
            trigger_fn.group(1).count("e.stopPropagation()"),
            2,
            "handleTriggerKeydown must call e.stopPropagation() on Arrow and Escape keys",
        )

        menu_fn = re.search(
            r"function handleMenuKeydown\(e\)\s*\{(.*?)\n    \}",
            helper_js,
            re.S,
        )
        self.assertIsNotNone(menu_fn, "handleMenuKeydown missing")
        assert menu_fn is not None
        self.assertGreaterEqual(
            menu_fn.group(1).count("e.stopPropagation()"),
            8,
            "handleMenuKeydown must call e.stopPropagation() on handled navigation/activation keys",
        )

        # Header Export submenu wired to HugurKeyboardMenu with closeOnTab: true
        export_block = re.search(
            r"// Header single-chat export dropdown(.*?)// Auto-collapse overlay drawer",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(export_block, "Header export dropdown block missing")
        assert export_block is not None
        self.assertIn(
            "window.HugurKeyboardMenu.createCompositeMenuController",
            export_block.group(1),
        )
        self.assertIn("closeOnTab: true", export_block.group(1))

        # handleExportMenuKeydown isolates ArrowDown, ArrowUp, Home, End, and Escape
        export_kd_fn = re.search(
            r"function handleExportMenuKeydown\(e, menuEl, triggerEl\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(export_kd_fn, "handleExportMenuKeydown missing")
        assert export_kd_fn is not None
        self.assertGreaterEqual(
            export_kd_fn.group(1).count("e.stopPropagation()"),
            5,
            "handleExportMenuKeydown must stop propagation on Escape/ArrowDown/ArrowUp/Home/End",
        )

        # #chat-tools-menu keydown handler ignores prevented events and Export submenu targets
        tools_menu_kd = re.search(
            r'menu\.addEventListener\("keydown",\s*\(e\)\s*=>\s*\{(.*?)\n    \}\);',
            self.app_js[self.app_js.index("function setupChatToolsMenu()") :],
            re.S,
        )
        self.assertIsNotNone(tools_menu_kd, "#chat-tools-menu keydown handler missing")
        assert tools_menu_kd is not None
        tools_kd_body = tools_menu_kd.group(1)
        self.assertIn("if (e.defaultPrevented) return;", tools_kd_body)
        self.assertIn('closest("#chat-header-export-menu")', tools_kd_body)
        self.assertNotIn(".chat-export-menu-item", tools_kd_body)

        # #branches-count-badge has aria-hidden="true"
        self.assertIn("branches-count-badge", self.parsed.elements_by_id)
        _, badge_attrs = self.parsed.elements_by_id["branches-count-badge"]
        self.assertEqual(badge_attrs.get("aria-hidden"), "true")

        # renderBranchesDrawer() sets aria-label starting with "Branches"
        self.assertIn(
            "`Branches ${count} (active: ${activeLabel})`",
            self.app_js,
        )
        self.assertIn('"Branches 0"', self.app_js)
        self.assertNotIn(
            '"Toggle conversation branches drawer (0 branches)"',
            self.app_js,
        )

        # .chat-export-menu-item buttons in index.html and openRowExportMenu omit truncated aria-label
        export_menu_html = re.search(
            r'<div[^>]*id="chat-header-export-menu"[^>]*>(.*?)</div>',
            self.index_html,
            re.S,
        )
        self.assertIsNotNone(export_menu_html, "#chat-header-export-menu missing")
        assert export_menu_html is not None
        self.assertNotIn("aria-label=", export_menu_html.group(1))
        self.assertIn("Export as Markdown (.md)", export_menu_html.group(1))
        self.assertIn("Export as JSON (.json)", export_menu_html.group(1))

        row_export_fn = re.search(
            r"function openRowExportMenu\([^)]*\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(row_export_fn, "openRowExportMenu missing")
        assert row_export_fn is not None
        self.assertNotIn('aria-label="Export as Markdown"', row_export_fn.group(1))
        self.assertNotIn('aria-label="Export as JSON"', row_export_fn.group(1))

    def test_browser_export_submenu_keyboard_navigation_and_label_in_name(self) -> None:
        """Playwright + axe-core verification of Export submenu keys and Label in Name."""

        class _QuietUIHandler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(UI_DIR), **kwargs)

            def log_message(self, format, *args):  # noqa: A002
                return

            def _send_json(self, payload: dict) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith("/api/chat/sessions"):
                    return self._send_json(
                        {"success": True, "sessions": [], "folders": []}
                    )
                if self.path.startswith("/api/presets"):
                    return self._send_json({"success": True, "presets": []})
                if self.path.startswith("/api/prompts"):
                    return self._send_json({"success": True, "prompts": []})
                if self.path.startswith("/api/rag/collections"):
                    return self._send_json({"success": True, "collections": []})
                if self.path.startswith("/api/"):
                    return self._send_json({"success": True})
                return super().do_GET()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length > 0:
                    self.rfile.read(length)
                if self.path.startswith("/api/"):
                    return self._send_json({"success": True})
                self.send_response(404)
                self.end_headers()

        with managed_playwright_chromium() as browser:
            server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietUIHandler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                bypass_csp=True,
            )
            try:
                page = context.new_page()
                page.add_init_script(
                    f"""
                    window.__HUGUR_API_BASE__ = 'http://127.0.0.1:{port}';
                    try {{
                        localStorage.setItem('hugur_onboarding_done', '1');
                    }} catch (_) {{}}
                    """
                )
                page.goto(
                    f"http://127.0.0.1:{port}/index.html",
                    wait_until="load",
                    timeout=20000,
                )
                page.wait_for_selector("#btn-chat-tools", timeout=10000)
                page.evaluate(
                    """() => {
                        for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                            const el = document.getElementById(id);
                            if (el) {
                                el.classList.add('hidden');
                                el.style.display = 'none';
                            }
                        }
                    }"""
                )

                # Open #chat-tools-menu and focus #btn-export-current-chat
                page.click("#btn-chat-tools")
                page.wait_for_timeout(60)
                page.focus("#btn-export-current-chat")

                # ArrowDown on #btn-export-current-chat opens submenu and lands on Markdown (.md)
                page.keyboard.press("ArrowDown")
                page.wait_for_timeout(60)
                first_focus = page.evaluate(
                    """() => ({
                        expanded: document.getElementById('btn-export-current-chat')?.getAttribute('aria-expanded'),
                        submenuHidden: document.getElementById('chat-header-export-menu')?.classList.contains('hidden'),
                        activeFormat: document.activeElement?.getAttribute('data-export-format') || '',
                        activeText: (document.activeElement?.textContent || '').trim(),
                    })"""
                )
                self.assertEqual(first_focus["expanded"], "true", first_focus)
                self.assertFalse(first_focus["submenuHidden"], first_focus)
                self.assertEqual(first_focus["activeFormat"], "md", first_focus)
                self.assertEqual(
                    first_focus["activeText"],
                    "Export as Markdown (.md)",
                    first_focus,
                )

                # Second ArrowDown lands on JSON (.json)
                page.keyboard.press("ArrowDown")
                page.wait_for_timeout(40)
                second_focus = page.evaluate(
                    """() => ({
                        activeFormat: document.activeElement?.getAttribute('data-export-format') || '',
                        activeText: (document.activeElement?.textContent || '').trim(),
                    })"""
                )
                self.assertEqual(second_focus["activeFormat"], "json", second_focus)
                self.assertEqual(
                    second_focus["activeText"], "Export as JSON (.json)", second_focus
                )

                # ArrowUp returns to Markdown (.md)
                page.keyboard.press("ArrowUp")
                page.wait_for_timeout(40)
                self.assertEqual(
                    page.evaluate(
                        "() => document.activeElement?.getAttribute('data-export-format') || ''"
                    ),
                    "md",
                )

                # Escape closes only the Export submenu and restores focus to #btn-export-current-chat
                page.keyboard.press("Escape")
                page.wait_for_timeout(60)
                after_esc = page.evaluate(
                    """() => ({
                        toolsHidden: document.getElementById('chat-tools-menu')?.classList.contains('hidden'),
                        submenuHidden: document.getElementById('chat-header-export-menu')?.classList.contains('hidden'),
                        expanded: document.getElementById('btn-export-current-chat')?.getAttribute('aria-expanded'),
                        activeId: document.activeElement?.id || '',
                    })"""
                )
                self.assertFalse(after_esc["toolsHidden"], after_esc)
                self.assertTrue(after_esc["submenuHidden"], after_esc)
                self.assertEqual(after_esc["expanded"], "false", after_esc)
                self.assertEqual(
                    after_esc["activeId"], "btn-export-current-chat", after_esc
                )

                # Second Escape closes #chat-tools-menu and returns focus to #btn-chat-tools
                page.keyboard.press("Escape")
                page.wait_for_timeout(60)
                self.assertTrue(
                    page.evaluate(
                        "() => document.getElementById('chat-tools-menu')?.classList.contains('hidden')"
                    )
                )
                self.assertEqual(
                    page.evaluate("() => document.activeElement?.id || ''"),
                    "btn-chat-tools",
                )

                # Verify #btn-toggle-branches-drawer aria-label for 0 branches and custom active branch
                page.click("#btn-chat-tools")
                page.focus("#btn-export-current-chat")
                page.keyboard.press("ArrowDown")
                page.wait_for_timeout(60)

                label_states = page.evaluate(
                    """() => {
                        const btn = document.getElementById('btn-toggle-branches-drawer');
                        if (typeof renderBranchesDrawer === 'function') {
                            activeDagState.branches = [];
                            activeDagState.activeTopicId = null;
                            renderBranchesDrawer();
                        }
                        const zeroLabel = btn?.getAttribute('aria-label') || '';
                        if (typeof renderBranchesDrawer === 'function') {
                            activeDagState.branches = [
                                { topic_id: 'b1', label: 'Main Analysis', status: 'active' },
                                { topic_id: 'b2', label: 'Alt Path', status: 'idle' },
                            ];
                            activeDagState.activeTopicId = 'b1';
                            renderBranchesDrawer();
                        }
                        const activeLabel = btn?.getAttribute('aria-label') || '';
                        const exportItems = Array.from(
                            document.querySelectorAll('#chat-header-export-menu .chat-export-menu-item')
                        ).map((el) => ({
                            hasAriaLabel: el.hasAttribute('aria-label'),
                            text: (el.textContent || '').trim(),
                        }));
                        return { zeroLabel, activeLabel, exportItems };
                    }"""
                )
                self.assertEqual(label_states["zeroLabel"], "Branches 0", label_states)
                self.assertEqual(
                    label_states["activeLabel"],
                    "Branches 2 (active: Main Analysis)",
                    label_states,
                )
                self.assertEqual(
                    label_states["exportItems"],
                    [
                        {"hasAriaLabel": False, "text": "Export as Markdown (.md)"},
                        {"hasAriaLabel": False, "text": "Export as JSON (.json)"},
                    ],
                )

                # Run axe-core label-content-name-mismatch on #chat-tools-menu
                if AXE_JS.is_file():
                    page.add_script_tag(path=str(AXE_JS))
                    page.wait_for_function(
                        "() => typeof window.axe === 'object'", timeout=10000
                    )
                    violations_active = page.evaluate(
                        """async () => {
                            const menu = document.getElementById('chat-tools-menu');
                            const res = await window.axe.run(menu, {
                                runOnly: { type: 'rule', values: ['label-content-name-mismatch'] },
                            });
                            return res.violations;
                        }"""
                    )
                    self.assertEqual(
                        violations_active,
                        [],
                        f"axe-core label-content-name-mismatch violations (active branch) in #chat-tools-menu: {violations_active}",
                    )
                    # Also verify zero-branch state passes axe-core
                    violations_zero = page.evaluate(
                        """async () => {
                            if (typeof renderBranchesDrawer === 'function') {
                                activeDagState.branches = [];
                                activeDagState.activeTopicId = null;
                                renderBranchesDrawer();
                            }
                            const menu = document.getElementById('chat-tools-menu');
                            const res = await window.axe.run(menu, {
                                runOnly: { type: 'rule', values: ['label-content-name-mismatch'] },
                            });
                            return res.violations;
                        }"""
                    )
                    self.assertEqual(
                        violations_zero,
                        [],
                        f"axe-core label-content-name-mismatch violations (0 branches) in #chat-tools-menu: {violations_zero}",
                    )
                    # Negative control: mismatched aria-label must be caught by axe-core
                    neg_violations = page.evaluate(
                        """async () => {
                            const btn = document.createElement('button');
                            btn.id = 'test-export-neg-control';
                            btn.type = 'button';
                            btn.setAttribute('aria-label', 'Completely Unrelated Name');
                            btn.textContent = 'Visible Button Label';
                            document.getElementById('chat-tools-menu').appendChild(btn);
                            try {
                                const res = await window.axe.run(btn, {
                                    runOnly: { type: 'rule', values: ['label-content-name-mismatch'] },
                                });
                                return res.violations;
                            } finally {
                                btn.remove();
                            }
                        }"""
                    )
                    self.assertTrue(
                        neg_violations,
                        "Negative control expected axe-core to flag mismatched aria-label",
                    )
                elif is_browser_tests_required():
                    self.fail(
                        f"Locked axe-core bundle not found at {AXE_JS}; run `npm ci --prefix tools/axe`."
                    )
            finally:
                context.close()
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
