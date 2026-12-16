"""Regression tests for the shared ARIA modal controller and desktop dialog semantics."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
MODAL_CONTROLLER_JS = REPO_ROOT / "desktop" / "ui" / "modal_controller.js"
BRIDGE_SERVER_PY = REPO_ROOT / "desktop" / "bridge_server.py"


class _IdAndScriptParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements_by_id: dict[str, tuple[str, dict[str, str | None]]] = {}
        self.scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        elem_id = attr_map.get("id")
        if elem_id:
            self.elements_by_id[elem_id] = (tag, attr_map)
        if tag == "script" and attr_map.get("src"):
            self.scripts.append(str(attr_map["src"]))


class TestModalControllerContract(unittest.TestCase):
    """Verify ARIA markup, script wiring, and runtime behavior of ModalController."""

    def test_all_13_desktop_dialogs_have_valid_aria_semantics(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        parser = _IdAndScriptParser()
        parser.feed(html)

        expected_dialogs: dict[str, dict[str, str]] = {
            "chat-interactive-dock": {
                "role": "dialog",
                "aria-label": "Interactive Action Prompt",
            },
            "preflight-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "preflight-modal-title",
            },
            "model-delete-confirm-modal": {
                "role": "alertdialog",
                "aria-modal": "true",
                "aria-labelledby": "model-delete-modal-title",
                "aria-describedby": "model-delete-modal-desc",
            },
            "model-install-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "install-modal-title",
            },
            "cowork-task-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "cowork-task-modal-title",
            },
            "writing-style-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "writing-style-modal-title",
            },
            "api-key-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "api-key-modal-title",
            },
            "api-key-remove-modal": {
                "role": "alertdialog",
                "aria-modal": "true",
                "aria-labelledby": "api-key-remove-modal-title",
                "aria-describedby": "remove-key-modal-desc",
            },
            "online-consent-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "online-consent-title",
                "aria-describedby": "online-consent-lead",
            },
            "update-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "update-modal-title-text",
            },
            "pai-dialog-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "pai-dialog-title",
                "aria-describedby": "pai-dialog-message",
            },
            "memory-optimizer-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "mem-opt-title",
            },
            "skill-distill-modal": {
                "role": "dialog",
                "aria-modal": "true",
                "aria-labelledby": "skill-distill-modal-title",
            },
        }

        for dialog_id, expected_attrs in expected_dialogs.items():
            self.assertIn(
                dialog_id, parser.elements_by_id, f"Missing dialog #{dialog_id}"
            )
            _, attrs = parser.elements_by_id[dialog_id]
            for attr_name, attr_value in expected_attrs.items():
                self.assertEqual(
                    attrs.get(attr_name),
                    attr_value,
                    f"Dialog #{dialog_id} attribute {attr_name!r} mismatch",
                )
            for ref_attr in ("aria-labelledby", "aria-describedby"):
                ref_id = expected_attrs.get(ref_attr)
                if ref_id:
                    self.assertIn(
                        ref_id,
                        parser.elements_by_id,
                        f"Dialog #{dialog_id} {ref_attr}={ref_id!r} does not resolve to an element ID",
                    )

        # Ensure modal_controller.js is loaded before app.js
        modal_idx = next(
            (
                i
                for i, src in enumerate(parser.scripts)
                if src.startswith("modal_controller.js")
            ),
            -1,
        )
        app_idx = next(
            (i for i, src in enumerate(parser.scripts) if src.startswith("app.js")),
            -1,
        )
        self.assertNotEqual(
            modal_idx, -1, "modal_controller.js script tag missing from index.html"
        )
        self.assertNotEqual(app_idx, -1, "app.js script tag missing from index.html")
        self.assertLess(
            modal_idx, app_idx, "modal_controller.js must load before app.js"
        )

    def test_bridge_allowlist_and_asset_manifest_include_modal_controller(self) -> None:
        from desktop import asset_manifest

        self.assertIn("modal_controller.js", asset_manifest.UI_FILES)
        bridge_src = BRIDGE_SERVER_PY.read_text(encoding="utf-8")
        self.assertRegex(
            bridge_src,
            re.compile(r'"/modal_controller\.js"'),
            "desktop/bridge_server.py must allowlist /modal_controller.js",
        )

    def test_modal_controller_lifo_inert_focus_trap_and_destructive_safety(
        self,
    ) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(
            node_bin, "node is required to execute modal_controller.js tests"
        )

        js_harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class MockClassList {
  constructor(initial = []) {
    this._set = new Set(initial);
  }
  add(...names) { names.forEach((n) => this._set.add(n)); }
  remove(...names) { names.forEach((n) => this._set.delete(n)); }
  contains(name) { return this._set.has(name); }
}

class MockElement {
  constructor(tag, { id = "", classes = [], attrs = {} } = {}) {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.classList = new MockClassList(classes);
    this._attrs = Object.assign({}, attrs);
    this.children = [];
    this.parentElement = null;
    this.hidden = false;
    this.disabled = false;
    this.inert = false;
    this.isConnected = true;
    this.offsetParent = {};
    this.style = { removeProperty() {} };
  }
  appendChild(child) {
    child.parentElement = this;
    child.isConnected = this.isConnected;
    this.children.push(child);
    return child;
  }
  remove() {
    if (this.parentElement) {
      this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
      this.parentElement = null;
    }
    this.isConnected = false;
  }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  removeAttribute(k) { delete this._attrs[k]; }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k); }
  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.matches(selector)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  matches(selector) {
    return selector.split(",").some((part) => {
      const s = part.trim();
      if (s === "[inert]") return this.inert || this.hasAttribute("inert");
      if (s.startsWith("#")) return this.id === s.slice(1);
      if (s.startsWith(".")) return this.classList.contains(s.slice(1));
      if (s === "button:not([disabled])") return this.tagName === "BUTTON" && !this.disabled;
      if (s === 'input:not([disabled]):not([type="hidden"])') return this.tagName === "INPUT" && !this.disabled;
      if (s === 'main, [role="main"]' || s === "main") return this.tagName === "MAIN";
      if (s === '[tabindex]:not([tabindex="-1"])') {
        const ti = this.getAttribute("tabindex");
        return ti !== null && ti !== "-1";
      }
      return false;
    });
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (child.matches(selector)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  focus() {
    doc.activeElement = this;
  }
}

const listeners = {};
const body = new MockElement("body");
const titlebar = body.appendChild(new MockElement("div", { id: "desktop-titlebar" }));
const appContainer = body.appendChild(new MockElement("div", { classes: ["app-container"] }));
const mainEl = appContainer.appendChild(new MockElement("main", { id: "main-content" }));
const openerBtn = mainEl.appendChild(new MockElement("button", { id: "btn-open" }));
const branchesDrawer = appContainer.appendChild(new MockElement("aside", { id: "branches-drawer" }));
branchesDrawer.inert = true;
branchesDrawer.setAttribute("inert", "");
const chatDock = mainEl.appendChild(new MockElement("div", { id: "chat-interactive-dock", classes: ["hidden"], attrs: { role: "dialog" } }));
const dockInput = chatDock.appendChild(new MockElement("input", { id: "dock-input" }));

const toastContainer = body.appendChild(new MockElement("div", { id: "toast-container" }));

const modal1 = body.appendChild(new MockElement("div", { id: "api-key-modal", classes: ["modal-backdrop", "hidden"], attrs: { role: "dialog", "aria-modal": "true" } }));
const m1Input = modal1.appendChild(new MockElement("input", { id: "api-key-input" }));
const m1Save = modal1.appendChild(new MockElement("button", { id: "api-key-save" }));

const modal2 = body.appendChild(new MockElement("div", { id: "pai-dialog-modal", classes: ["modal-backdrop", "hidden"], attrs: { role: "alertdialog", "aria-modal": "true" } }));
const m2Danger = modal2.appendChild(new MockElement("button", { id: "pai-dialog-confirm", classes: ["btn-danger-solid"] }));
const m2Cancel = modal2.appendChild(new MockElement("button", { id: "pai-dialog-cancel", classes: ["btn-secondary"] }));

const doc = {
  body,
  documentElement: new MockElement("html"),
  activeElement: openerBtn,
  getElementById(id) {
    const walk = (n) => {
      if (n.id === id) return n;
      for (const c of n.children) {
        const hit = walk(c);
        if (hit) return hit;
      }
      return null;
    };
    return walk(body);
  },
  querySelector(sel) { return body.querySelector(sel); },
  addEventListener(type, fn) {
    listeners[type] = listeners[type] || [];
    listeners[type].push(fn);
  },
};

function dispatchKey(key, shiftKey = false) {
  const ev = {
    key,
    shiftKey,
    defaultPrevented: false,
    stopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.stopped = true; },
  };
  for (const fn of listeners.keydown || []) fn(ev);
  return ev;
}

const sandbox = {
  window: {},
  document: doc,
  getComputedStyle: () => ({ display: "block", visibility: "visible", position: "static" }),
};
sandbox.window = sandbox;

const code = fs.readFileSync(process.argv[1], "utf8");
vm.runInNewContext(code, sandbox);
const MC = sandbox.ModalController;
assert.ok(MC, "ModalController should be exported on window");

// 1. Pre-existing inert (#branches-drawer) must be preserved across #chat-interactive-dock open/close
MC.open(chatDock, { initialFocus: dockInput });
assert.strictEqual(doc.activeElement, dockInput);
assert.strictEqual(branchesDrawer.inert, true);
assert.strictEqual(toastContainer.inert, false);
MC.close(chatDock);
assert.strictEqual(branchesDrawer.inert, true, "pre-existing inert on #branches-drawer must not be cleared");
assert.strictEqual(branchesDrawer.hasAttribute("inert"), true);

// 2. Open modal1 -> inert background, toast non-inert, focus in modal1
openerBtn.focus();
let m1Canceled = 0;
MC.open(modal1, { initialFocus: m1Input, onCancel: () => { m1Canceled += 1; MC.close(modal1); } });
assert.strictEqual(MC.getStackDepth(), 1);
assert.strictEqual(MC.getTopModal(), modal1);
assert.strictEqual(doc.activeElement, m1Input);
assert.strictEqual(appContainer.inert, true);
assert.strictEqual(titlebar.inert, true);
assert.strictEqual(toastContainer.inert, false);

// 3. Tab & Shift+Tab wrap inside modal1
m1Save.focus();
let tabEv = dispatchKey("Tab", false);
assert.strictEqual(tabEv.defaultPrevented, true);
assert.strictEqual(doc.activeElement, m1Input);
tabEv = dispatchKey("Tab", true);
assert.strictEqual(tabEv.defaultPrevented, true);
assert.strictEqual(doc.activeElement, m1Save);

// 4. Stack destructive modal2 on top -> never focuses .btn-danger-solid, focuses cancel
let m2Canceled = 0;
MC.open(modal2, {
  destructive: true,
  initialFocus: m2Danger,
  onCancel: () => { m2Canceled += 1; MC.close(modal2); },
});
assert.strictEqual(MC.getStackDepth(), 2);
assert.strictEqual(MC.getTopModal(), modal2);
assert.strictEqual(doc.activeElement, m2Cancel, "destructive dialog must not auto-focus .btn-danger-solid");
assert.strictEqual(modal1.inert, true, "lower stacked modal must be inert");

// 5. Escape closes only top modal2 and restores focus to modal1 while keeping background inert
dispatchKey("Escape");
assert.strictEqual(m2Canceled, 1);
assert.strictEqual(m1Canceled, 0);
assert.strictEqual(MC.getStackDepth(), 1);
assert.strictEqual(modal1.inert, false);
assert.strictEqual(appContainer.inert, true);
assert.strictEqual(doc.activeElement, m1Save);

// 6. Removed-opener fallback restores focus to <main> instead of body
openerBtn.remove();
dispatchKey("Escape");
assert.strictEqual(m1Canceled, 1);
assert.strictEqual(MC.getStackDepth(), 0);
assert.strictEqual(appContainer.inert, false);
assert.strictEqual(titlebar.inert, false);
assert.strictEqual(doc.activeElement, mainEl, "disconnected opener should fall back to <main>");

console.log(JSON.stringify({ ok: true }));
"""
        proc = subprocess.run(
            [node_bin, "-e", js_harness, str(MODAL_CONTROLLER_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"ModalController JS harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        payload = json.loads(proc.stdout.strip())
        self.assertTrue(payload.get("ok"))


if __name__ == "__main__":
    unittest.main()
