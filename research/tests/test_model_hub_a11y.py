"""Regression tests for Model Hub semantic controls, ARIA, and focus preservation."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
from html.parser import HTMLParser
from pathlib import Path

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"


class _ModelHubMarkupParser(HTMLParser):
    """Lightweight HTML parser extracting Model Hub tablist, panels, and registry filters."""

    def __init__(self) -> None:
        super().__init__()
        self._in_registry_filter = False
        self._registry_depth = 0
        self.hub_tabs: list[dict[str, str]] = []
        self.hub_panels: dict[str, dict[str, str]] = {}
        self.registry_buttons: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())

        if tag == "button" and "hub-tab-btn" in classes:
            self.hub_tabs.append(attr_map)

        if tag == "div" and "hub-tab-panel" in classes and attr_map.get("id"):
            self.hub_panels[attr_map["id"]] = attr_map

        if tag == "div" and attr_map.get("id") == "hub-registry-filter":
            self._in_registry_filter = True
            self._registry_depth = 1
            return

        if self._in_registry_filter:
            self._registry_depth += 1
            if tag == "button" and "hub-seg-btn" in classes:
                self.registry_buttons.append(attr_map)

    def handle_endtag(self, tag: str) -> None:
        if self._in_registry_filter:
            self._registry_depth -= 1
            if self._registry_depth <= 0:
                self._in_registry_filter = False


def _extract_js_function(source: str, signature: str) -> str:
    """Extract a top-level JS function block by brace matching."""
    start = source.find(signature)
    if start == -1:
        raise AssertionError(f"Could not find {signature!r} in app.js")
    paren_close = source.find(")", start + len(signature))
    if paren_close == -1:
        raise AssertionError(f"Missing closing paren for {signature!r}")
    brace_start = source.find("{", paren_close)
    if brace_start == -1:
        raise AssertionError(f"Missing opening brace for {signature!r}")
    depth = 0
    for idx in range(brace_start, len(source)):
        ch = source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise AssertionError(f"Unbalanced braces for {signature!r}")


class TestModelHubAccessibility(unittest.TestCase):
    """Verifies WCAG 2.2 keyboard, ARIA, and focus preservation in Model Hub."""

    def setUp(self) -> None:
        self.index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        self.app_js = read_desktop_ui_js()
        style_parts = [(UI_DIR / "style.css").read_text(encoding="utf-8")]
        styles_dir = UI_DIR / "styles"
        if styles_dir.is_dir():
            for css_file in sorted(styles_dir.rglob("*.css")):
                style_parts.append(css_file.read_text(encoding="utf-8"))
        self.style_css = "\n".join(style_parts)
        self.parser = _ModelHubMarkupParser()
        self.parser.feed(self.index_html)

    def test_hub_tablist_and_panels_markup(self) -> None:
        tabs = self.parser.hub_tabs
        expected = [
            ("hub-tab-discover", "hub-panel-discover", "true", "0"),
            ("hub-tab-local", "hub-panel-local", "false", "-1"),
            ("hub-tab-queue", "hub-panel-queue", "false", "-1"),
        ]
        self.assertEqual(len(tabs), len(expected))
        for tab, (tab_id, panel_id, selected, tabindex) in zip(
            tabs, expected, strict=False
        ):
            self.assertEqual(tab.get("id"), tab_id)
            self.assertEqual(tab.get("role"), "tab")
            self.assertEqual(tab.get("aria-controls"), panel_id)
            self.assertEqual(tab.get("aria-selected"), selected)
            self.assertEqual(tab.get("tabindex"), tabindex)

            panel = self.parser.hub_panels.get(panel_id)
            self.assertIsNotNone(panel, f"Missing panel {panel_id}")
            assert panel is not None
            self.assertEqual(panel.get("role"), "tabpanel")
            self.assertEqual(panel.get("aria-labelledby"), tab_id)

    def test_registry_filter_aria_pressed_markup(self) -> None:
        buttons = self.parser.registry_buttons
        self.assertEqual(
            [(b.get("data-registry"), b.get("aria-pressed")) for b in buttons],
            [
                ("all", "true"),
                ("huggingface", "false"),
                ("ollama", "false"),
                ("curated", "false"),
            ],
        )

    def test_discover_cards_use_native_buttons_and_phrasing_markup(self) -> None:
        body = _extract_js_function(self.app_js, "function renderHubModelList(")
        self.assertIn('document.createElement("button")', body)
        self.assertNotIn('document.createElement("article")', body)
        self.assertIn('card.type = "button"', body)
        self.assertIn('card.setAttribute("aria-pressed"', body)
        self.assertIn("card.dataset.modelId = m.id", body)
        self.assertIn("card.dataset.registry =", body)
        card_html_match = re.search(
            r"card\.innerHTML\s*=\s*`(?P<html>.*?)`;", body, re.DOTALL
        )
        self.assertIsNotNone(card_html_match, "card.innerHTML template not found")
        assert card_html_match is not None
        card_html = card_html_match.group("html")
        self.assertNotIn("<h4", card_html)
        self.assertNotIn("<div", card_html)
        self.assertIn('class="hub-model-title"', card_html)

        sel_body = _extract_js_function(self.app_js, "async function selectHubModel(")
        self.assertIn("c.dataset.modelId === modelSummary.id", sel_body)
        self.assertIn("c.dataset.registry", sel_body)
        self.assertIn('c.setAttribute("aria-pressed"', sel_body)

    def test_quant_radio_updates_in_place_without_replacing_inspector_html(
        self,
    ) -> None:
        insp_body = _extract_js_function(self.app_js, "function renderHubInspector(")
        radio_match = re.search(
            r'insp\.querySelectorAll\(\s*[\'"]input\[name="hub-quant-radio"\][\'"][^)]*\)\.forEach\(\(radio\)\s*=>\s*\{(?P<body>.*?)\}\);',
            insp_body,
            re.DOTALL,
        )
        self.assertIsNotNone(radio_match, "hub-quant-radio change listener not found")
        assert radio_match is not None
        handler_body = radio_match.group("body")
        self.assertIn("updateHubInspectorQuantFit(detail, insp)", handler_body)
        self.assertNotIn("renderHubInspector(detail)", handler_body)

        helper_body = _extract_js_function(
            self.app_js, "function updateHubInspectorQuantFit("
        )
        self.assertIn("#hub-inspector-fit-box", helper_body)
        self.assertIn("fitBox.textContent", helper_body)
        self.assertIn(".hub-quant-option", helper_body)
        self.assertNotIn("insp.innerHTML", helper_body)

    def test_installed_models_preserves_focus_and_labels_unload_button(self) -> None:
        body = _extract_js_function(self.app_js, "function renderInstalledModels(")
        self.assertIn("installedModelsList.contains(activeEl)", body)
        self.assertIn("btn-unload-model", body)
        self.assertIn('aria-label="Unload ${escapeHtml(m.name)} from memory"', body)
        self.assertIn('class="btn-icon-xs" aria-hidden="true"', body)
        self.assertIn("restoreTarget.focus()", body)

    def test_focus_visible_css_rules_for_model_hub_controls(self) -> None:
        for selector in (
            ".hub-model-card:focus-visible",
            ".hub-quant-option:has(input:focus-visible)",
        ):
            self.assertIn(selector, self.style_css)

    def test_dynamic_node_vm_behavior_and_focus_preservation(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not available")

        fn_switch = _extract_js_function(self.app_js, "function switchHubTab(")
        fn_init = _extract_js_function(self.app_js, "function initModelHub(")
        fn_list = _extract_js_function(self.app_js, "function renderHubModelList(")
        fn_select = _extract_js_function(self.app_js, "async function selectHubModel(")
        fn_update_quant = _extract_js_function(
            self.app_js, "function updateHubInspectorQuantFit("
        )
        fn_inspector = _extract_js_function(self.app_js, "function renderHubInspector(")
        fn_installed = _extract_js_function(
            self.app_js, "function renderInstalledModels("
        )

        harness_js = f"""
const assert = require("assert");
const vm = require("vm");

function makeClassList(el) {{
  return {{
    add(...cls) {{
      const set = new Set((el.className || "").split(/\\s+/).filter(Boolean));
      cls.forEach((c) => set.add(c));
      el.className = Array.from(set).join(" ");
    }},
    remove(...cls) {{
      const set = new Set((el.className || "").split(/\\s+/).filter(Boolean));
      cls.forEach((c) => set.delete(c));
      el.className = Array.from(set).join(" ");
    }},
    toggle(c, force) {{
      const set = new Set((el.className || "").split(/\\s+/).filter(Boolean));
      const shouldAdd = force === undefined ? !set.has(c) : Boolean(force);
      if (shouldAdd) set.add(c);
      else set.delete(c);
      el.className = Array.from(set).join(" ");
      return shouldAdd;
    }},
    contains(c) {{
      return (el.className || "").split(/\\s+/).filter(Boolean).includes(c);
    }},
  }};
}}

function makeEl(tag, attrs = {{}}) {{
  const el = {{
    tagName: tag.toUpperCase(),
    id: attrs.id || "",
    type: attrs.type || "",
    value: attrs.value || "",
    className: attrs.className || "",
    dataset: Object.assign({{}}, attrs.dataset || {{}}),
    attrs: Object.assign({{}}, attrs.attrs || {{}}),
    children: [],
    parentNode: null,
    listeners: {{}},
    _innerHTML: "",
    textContent: "",
    disabled: false,
    checked: Boolean(attrs.checked),
    setAttribute(k, v) {{
      this.attrs[k] = String(v);
      if (k === "id") this.id = String(v);
      if (k === "class") this.className = String(v);
      if (k === "data-name") this.dataset.name = String(v);
      if (k === "data-root") this.dataset.root = String(v);
      if (k === "data-registry") this.dataset.registry = String(v);
      if (k === "data-hub-tab") this.dataset.hubTab = String(v);
    }},
    getAttribute(k) {{
      if (k in this.attrs) return this.attrs[k];
      if (k === "data-name" && "name" in this.dataset) return this.dataset.name;
      if (k === "data-root" && "root" in this.dataset) return this.dataset.root;
      return null;
    }},
    addEventListener(type, fn) {{
      if (!this.listeners[type]) this.listeners[type] = [];
      this.listeners[type].push(fn);
    }},
    dispatch(type, ev = {{}}) {{
      (this.listeners[type] || []).forEach((fn) => fn(ev));
    }},
    appendChild(child) {{
      child.parentNode = this;
      this.children.push(child);
      return child;
    }},
    contains(node) {{
      if (node === this) return true;
      return this.children.some((c) => c.contains(node));
    }},
    closest(sel) {{
      let cur = this;
      while (cur) {{
        if (sel === "button" && cur.tagName === "BUTTON") return cur;
        if (sel.startsWith(".") && cur.classList.contains(sel.slice(1))) return cur;
        cur = cur.parentNode;
      }}
      return null;
    }},
    focus() {{
      doc.activeElement = this;
    }},
    querySelectorAll(sel) {{
      const out = [];
      function walk(node) {{
        for (const ch of node.children) {{
          if (matches(ch, sel)) out.push(ch);
          walk(ch);
        }}
      }}
      walk(this);
      return out;
    }},
    querySelector(sel) {{
      return this.querySelectorAll(sel)[0] || null;
    }},
  }};
  el.classList = makeClassList(el);
  Object.defineProperty(el, "innerHTML", {{
    get() {{ return el._innerHTML; }},
    set(val) {{
      el._innerHTML = String(val);
      el.children = [];
      // Lightweight parser for rendered buttons and quant options in tests
      const btnRe = /<button([^>]*)>([\\s\\S]*?)<\\/button>/g;
      let m;
      while ((m = btnRe.exec(el._innerHTML)) !== null) {{
        const attrStr = m[1];
        const b = makeEl("button");
        const clsM = attrStr.match(/class="([^"]*)"/);
        if (clsM) b.className = clsM[1];
        const nameM = attrStr.match(/data-name="([^"]*)"/);
        if (nameM) b.setAttribute("data-name", nameM[1]);
        const rootM = attrStr.match(/data-root="([^"]*)"/);
        if (rootM) b.setAttribute("data-root", rootM[1]);
        const ariaM = attrStr.match(/aria-label="([^"]*)"/);
        if (ariaM) b.setAttribute("aria-label", ariaM[1]);
        el.appendChild(b);
      }}
      const fitM = el._innerHTML.match(/<div class="([^"]*)" id="hub-inspector-fit-box">([\\s\\S]*?)<\\/div>/);
      if (fitM) {{
        const fitBox = makeEl("div", {{ id: "hub-inspector-fit-box", className: fitM[1] }});
        fitBox.textContent = fitM[2].trim();
        el.appendChild(fitBox);
      }}
      const quantRe = /<label class="(hub-quant-option[^"]*)">[\\s\\S]*?<input type="radio" name="hub-quant-radio" value="(\\d+)"([^>]*)\\/>[\\s\\S]*?<\\/label>/g;
      while ((m = quantRe.exec(el._innerHTML)) !== null) {{
        const lbl = makeEl("label", {{ className: m[1] }});
        const radio = makeEl("input", {{
          type: "radio",
          value: m[2],
          attrs: {{ name: "hub-quant-radio" }},
          checked: m[3].includes("checked"),
        }});
        lbl.appendChild(radio);
        el.appendChild(lbl);
      }}
    }},
  }});
  return el;
}}

function matches(el, sel) {{
  if (sel === "button") return el.tagName === "BUTTON";
  if (sel === 'input[name="hub-quant-radio"]') {{
    return el.tagName === "INPUT" && el.getAttribute("name") === "hub-quant-radio";
  }}
  if (sel.startsWith("#")) return el.id === sel.slice(1);
  if (sel.startsWith(".")) return el.classList.contains(sel.slice(1));
  return false;
}}

const hubTabs = [
  makeEl("button", {{ id: "hub-tab-discover", className: "hub-tab-btn active", dataset: {{ hubTab: "discover" }}, attrs: {{ "aria-selected": "true", tabindex: "0" }} }}),
  makeEl("button", {{ id: "hub-tab-local", className: "hub-tab-btn", dataset: {{ hubTab: "local" }}, attrs: {{ "aria-selected": "false", tabindex: "-1" }} }}),
  makeEl("button", {{ id: "hub-tab-queue", className: "hub-tab-btn", dataset: {{ hubTab: "queue" }}, attrs: {{ "aria-selected": "false", tabindex: "-1" }} }}),
];
const hubPanels = [
  makeEl("div", {{ id: "hub-panel-discover", className: "hub-tab-panel active" }}),
  makeEl("div", {{ id: "hub-panel-local", className: "hub-tab-panel" }}),
  makeEl("div", {{ id: "hub-panel-queue", className: "hub-tab-panel" }}),
];
const regBtns = [
  makeEl("button", {{ className: "hub-seg-btn active", dataset: {{ registry: "all" }}, attrs: {{ "aria-pressed": "true" }} }}),
  makeEl("button", {{ className: "hub-seg-btn", dataset: {{ registry: "huggingface" }}, attrs: {{ "aria-pressed": "false" }} }}),
  makeEl("button", {{ className: "hub-seg-btn", dataset: {{ registry: "ollama" }}, attrs: {{ "aria-pressed": "false" }} }}),
  makeEl("button", {{ className: "hub-seg-btn", dataset: {{ registry: "curated" }}, attrs: {{ "aria-pressed": "false" }} }}),
];
const listEl = makeEl("section", {{ id: "hub-model-list" }});
const inspEl = makeEl("aside", {{ id: "hub-model-inspector" }});
const installedList = makeEl("div", {{ id: "installed-models-list" }});
const badgeEl = makeEl("span", {{ id: "hub-local-count-badge" }});

const byId = {{
  "hub-model-list": listEl,
  "hub-model-inspector": inspEl,
  "installed-models-list": installedList,
  "hub-local-count-badge": badgeEl,
}};

const doc = {{
  activeElement: null,
  createElement: (tag) => makeEl(tag),
  getElementById: (id) => byId[id] || inspEl.querySelector("#" + id) || null,
  querySelectorAll: (sel) => {{
    if (sel === ".hub-tab-btn") return hubTabs;
    if (sel === ".hub-tab-panel") return hubPanels;
    if (sel === "#hub-registry-filter .hub-seg-btn") return regBtns;
    if (sel === ".hub-model-card") return listEl.querySelectorAll(".hub-model-card");
    return [];
  }},
}};

let residentNames = new Set(["qwen2.5:7b"]);
const sandbox = {{
  document: doc,
  installedModelsList: installedList,
  _hubState: {{
    activeTab: "discover",
    query: "",
    registry: "all",
    capability: "all",
    fitsHardware: false,
    models: [],
    selectedModelId: null,
    selectedRegistry: null,
    selectedQuantIdx: 0,
    includeMmproj: false,
    targetRuntime: "llama.cpp",
  }},
  _latestMemoryStatus: null,
  API_BASE: "http://127.0.0.1:8765",
  escapeHtml: (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"),
  _formatDownloads: (n) => String(n || 0),
  _formatBytesShort: (b) => String(b || 0) + " B",
  lookupModelFit: () => null,
  formatFitModeInfo: () => null,
  formatCtxTokens: (c) => String(c || 0),
  getResidentModelEntry: (name) => (residentNames.has(name) ? {{ engine: "ollama", vram_mb: 4096 }} : null),
  loadHubWatchFolders: () => {{}},
  loadInstalledModels: () => {{}},
  loadHubQueue: () => {{}},
  loadHubSearch: () => {{}},
  handleHubQueueAction: () => {{}},
  switchModel: async () => {{}},
  ejectLocalEngine: async () => {{}},
  unlinkExternalGgufFolder: async () => {{}},
  openDeleteModelModal: () => {{}},
  fetch: async () => ({{ json: async () => ({{ success: false }}) }}),
  URLSearchParams,
}};

vm.createContext(sandbox);
vm.runInContext({json.dumps(fn_switch + "\n" + fn_init + "\n" + fn_list + "\n" + fn_select + "\n" + fn_update_quant + "\n" + fn_inspector + "\n" + fn_installed)}, sandbox);

// 1. Tablist arrow navigation + roving tabindex
sandbox.initModelHub();
let prevented = false;
hubTabs[0].dispatch("keydown", {{ key: "ArrowRight", preventDefault: () => {{ prevented = true; }} }});
assert.strictEqual(prevented, true);
assert.strictEqual(sandbox._hubState.activeTab, "local");
assert.strictEqual(hubTabs[0].getAttribute("tabindex"), "-1");
assert.strictEqual(hubTabs[1].getAttribute("tabindex"), "0");
assert.strictEqual(hubTabs[1].getAttribute("aria-selected"), "true");
assert.strictEqual(doc.activeElement, hubTabs[1]);

hubTabs[1].dispatch("keydown", {{ key: "End", preventDefault: () => {{}} }});
assert.strictEqual(sandbox._hubState.activeTab, "queue");
assert.strictEqual(doc.activeElement, hubTabs[2]);

hubTabs[2].dispatch("keydown", {{ key: "Home", preventDefault: () => {{}} }});
assert.strictEqual(sandbox._hubState.activeTab, "discover");
assert.strictEqual(doc.activeElement, hubTabs[0]);

// 2. Registry filter aria-pressed
regBtns[1].dispatch("click");
assert.strictEqual(regBtns[0].getAttribute("aria-pressed"), "false");
assert.strictEqual(regBtns[1].getAttribute("aria-pressed"), "true");
assert.strictEqual(regBtns[2].getAttribute("aria-pressed"), "false");
assert.strictEqual(regBtns[3].getAttribute("aria-pressed"), "false");
regBtns[3].dispatch("click");
assert.strictEqual(sandbox._hubState.registry, "curated");
assert.strictEqual(regBtns[1].getAttribute("aria-pressed"), "false");
assert.strictEqual(regBtns[3].getAttribute("aria-pressed"), "true");

// 3. Discover cards: native <button>, same ID across two registries
const models = [
  {{ id: "llama3.2", name: "Llama 3.2 (HF)", registry: "huggingface", params: "3B", downloads: 100 }},
  {{ id: "llama3.2", name: "Llama 3.2 (Ollama)", registry: "ollama", params: "3B", downloads: 200 }},
];
sandbox.renderHubModelList(models);
assert.strictEqual(listEl.children.length, 2);
assert.strictEqual(listEl.children[0].tagName, "BUTTON");
assert.strictEqual(listEl.children[0].type, "button");
assert.strictEqual(listEl.children[0].dataset.registry, "huggingface");
assert.strictEqual(listEl.children[1].dataset.registry, "ollama");

sandbox.selectHubModel(models[1]);
assert.strictEqual(listEl.children[0].classList.contains("selected"), false);
assert.strictEqual(listEl.children[0].getAttribute("aria-pressed"), "false");
assert.strictEqual(listEl.children[1].classList.contains("selected"), true);
assert.strictEqual(listEl.children[1].getAttribute("aria-pressed"), "true");

// 4. Quantization radio change updates fit box in place without replacing insp.innerHTML or dropping focus
const detail = {{
  id: "qwen/qwen2.5",
  name: "Qwen 2.5",
  registry: "huggingface",
  num_layers: 32,
  quantizations: [
    {{ quant: "Q4_K_M", size_gb: 4.5, fit: {{ fit_badge: "FITS GPU", fit_level: "good", gpu_layers: 32, total_layers: 32, estimated_vram_gb: 5.1 }} }},
    {{ quant: "Q8_0", size_gb: 8.2, fit: {{ fit_badge: "PARTIAL OFFLOAD", fit_level: "warn", gpu_layers: 18, total_layers: 32, estimated_vram_gb: 8.9 }} }},
  ],
}};
sandbox._hubState.selectedQuantIdx = 0;
sandbox.renderHubInspector(detail);
const radios = inspEl.querySelectorAll('input[name="hub-quant-radio"]');
assert.strictEqual(radios.length, 2);
const originalRadioRef = radios[1];
originalRadioRef.focus();
originalRadioRef.checked = true;
originalRadioRef.dispatch("change");
assert.strictEqual(doc.activeElement, originalRadioRef, "Focus must stay on radio after quantization change");
const fitBox = inspEl.querySelector("#hub-inspector-fit-box");
assert.ok(fitBox.className.includes("warn"));
assert.ok(fitBox.textContent.includes("PARTIAL OFFLOAD"));
const opts = inspEl.querySelectorAll(".hub-quant-option");
assert.strictEqual(opts[0].classList.contains("active"), false);
assert.strictEqual(opts[1].classList.contains("active"), true);

// Negative/edge case: zero quantizations and missing fit metadata must not throw
sandbox.updateHubInspectorQuantFit({{ id: "empty-model", quantizations: [] }}, inspEl);
assert.ok(fitBox.textContent.includes("CPU OFFLOAD"));

// 5. renderInstalledModels focus preservation & unload fallback
const installed = [
  {{ name: "qwen2.5:7b", is_active: false, size_gb: 4.7 }},
  {{ name: "llama3.2:3b", is_active: true, size_gb: 2.0 }},
];
sandbox.renderInstalledModels(installed);
const unloadBtn = installedList.querySelector(".btn-unload-model");
assert.ok(unloadBtn);
assert.strictEqual(unloadBtn.getAttribute("aria-label"), "Unload qwen2.5:7b from memory");
unloadBtn.focus();

// Re-render while still resident -> focus restored to new .btn-unload-model
sandbox.renderInstalledModels(installed);
assert.ok(doc.activeElement && doc.activeElement.classList.contains("btn-unload-model"));
assert.strictEqual(doc.activeElement.getAttribute("data-name"), "qwen2.5:7b");

// Unload completes (no longer resident) -> focus falls back to surviving button on same card
residentNames = new Set();
sandbox.renderInstalledModels(installed);
assert.ok(doc.activeElement && doc.activeElement.classList.contains("btn-activate-model"));
assert.strictEqual(doc.activeElement.getAttribute("data-name"), "qwen2.5:7b");

console.log("MODEL_HUB_A11Y_VM_OK");
"""
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".cjs", encoding="utf-8", delete=False
        ) as tmp:
            tmp.write(harness_js)
            tmp_path = tmp.name

        try:
            proc = subprocess.run(
                [node_bin, tmp_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Node VM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertIn("MODEL_HUB_A11Y_VM_OK", proc.stdout)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
