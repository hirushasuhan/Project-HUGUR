"""Dynamic JS VM and markup tests for inline # context autocomplete."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = ROOT / "desktop" / "ui" / "index.html"
APP_JS = ROOT / "desktop" / "ui" / "app.js"


class TestContextAutocompleteUI(unittest.TestCase):
    """Verify # context autocomplete markup, token detection, keyboard nav, offline notice, and XSS escaping."""

    def test_index_html_has_context_popup_and_updated_placeholder(self) -> None:
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('id="context-mentions-popup"', html)
        self.assertIn('id="context-mentions-offline-notice"', html)
        self.assertIn('id="context-mentions-list"', html)
        self.assertIn('id="context-mentions-empty"', html)
        self.assertIn('role="listbox"', html)
        self.assertIn("@ / #", html)

    def test_dynamic_context_autocomplete_behavior_in_node_vm(self) -> None:
        script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const appJs = require(path.join(path.dirname(process.argv[2]), '..', '..', 'tests', '_ui_module_loader.cjs')).readAllUiModulesSource();
const mdCoreJs = fs.readFileSync(process.argv[3], 'utf8');

function extractBlock(src, startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  assert(s !== -1, 'Missing start marker: ' + startMarker);
  const e = src.indexOf(endMarker, s);
  assert(e !== -1, 'Missing end marker: ' + endMarker);
  return src.slice(s, e);
}

const escapeFnSrc = extractBlock(
  appJs,
  'function escapeHtml(',
  '\nfunction '
);
const autocompleteClassSrc = extractBlock(
  appJs,
  'class ChatAutocompleteController {',
  '\nconst chatAutocompleteController ='
);
const contextBlockSrc = extractBlock(
  appJs,
  '// 2c. #Context Mentions Autocomplete',
  '\nfunction formatBytes('
);

class FakeClassList {
  constructor(initial = []) { this._set = new Set(initial); }
  add(...cls) { cls.forEach(c => this._set.add(c)); }
  remove(...cls) { cls.forEach(c => this._set.delete(c)); }
  contains(c) { return this._set.has(c); }
  toggle(c, force) {
    if (force === undefined) {
      if (this._set.has(c)) { this._set.delete(c); return false; }
      this._set.add(c); return true;
    }
    if (force) { this._set.add(c); return true; }
    this._set.delete(c); return false;
  }
}

class FakeElement {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.className = '';
    this.classList = new FakeClassList();
    this.attributes = {};
    this.dataset = {};
    this.children = [];
    this.listeners = {};
    this._innerHTML = '';
    this.textContent = '';
    this.value = '';
    this.selectionStart = 0;
    this.focused = false;
    this.clicked = false;
  }
  get innerHTML() { return this._innerHTML; }
  set innerHTML(v) {
    this._innerHTML = String(v || '');
    if (v === '') this.children = [];
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k]; }
  removeAttribute(k) { delete this.attributes[k]; }
  appendChild(el) { this.children.push(el); return el; }
  addEventListener(ev, fn) {
    if (!this.listeners[ev]) this.listeners[ev] = [];
    this.listeners[ev].push(fn);
  }
  dispatchEvent(ev) {
    const fns = this.listeners[ev.type] || [];
    for (const fn of fns) fn(ev);
  }
  querySelectorAll(sel) {
    if (sel === '[role="option"]') {
      const results = [];
      const walk = (node) => {
        for (const c of node.children) {
          if (c.attributes['role'] === 'option') results.push(c);
          walk(c);
        }
      };
      walk(this);
      return results;
    }
    return [];
  }
  querySelector(sel) {
    if (sel === "[data-action='context-enable-online']") {
      if (!this._enableBtn) {
        this._enableBtn = new FakeElement('button');
        this.children.push(this._enableBtn);
      }
      return this._enableBtn;
    }
    return null;
  }
  focus() { this.focused = true; }
  click() {
    this.clicked = true;
    this.dispatchEvent({ type: 'click', preventDefault() {}, stopImmediatePropagation() {} });
  }
  setSelectionRange(s) { this.selectionStart = s; }
  scrollIntoView() {}
}

const chatInput = new FakeElement('textarea', 'chat-input');
const statusEl = new FakeElement('div', 'chat-autocomplete-status');
const slashPopup = new FakeElement('div', 'slash-commands-popup');
slashPopup.classList.add('hidden');
const slashList = new FakeElement('div', 'slash-commands-list');
const contextPopup = new FakeElement('div', 'context-mentions-popup');
contextPopup.classList.add('hidden');
const contextOfflineNotice = new FakeElement('div', 'context-mentions-offline-notice');
contextOfflineNotice.classList.add('hidden');
const contextList = new FakeElement('div', 'context-mentions-list');
const contextEmptyNotice = new FakeElement('div', 'context-mentions-empty');
contextEmptyNotice.classList.add('hidden');
const privacyBtn = new FakeElement('button', 'btn-composer-privacy-action');

const elementsById = {
  'chat-input': chatInput,
  'chat-autocomplete-status': statusEl,
  'slash-commands-popup': slashPopup,
  'slash-commands-list': slashList,
  'context-mentions-popup': contextPopup,
  'context-mentions-offline-notice': contextOfflineNotice,
  'context-mentions-list': contextList,
  'context-mentions-empty': contextEmptyNotice,
  'btn-composer-privacy-action': privacyBtn,
};

let onlineFlag = true;
let renderRagCalls = 0;
let renderTrayCalls = 0;
let saveRagCalls = 0;
let fetchCalls = [];
let toasts = [];
let pendingSnapshots = [];

const sandbox = {
  window: {},
  document: {
    getElementById: (id) => elementsById[id] || null,
    createElement: (tag) => new FakeElement(tag),
    addEventListener: () => {},
  },
  requestAnimationFrame: (fn) => fn(),
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  AbortController,
  API_BASE: 'http://127.0.0.1:8765',
  MAX_ATTACHMENTS_PER_MESSAGE: 10,
  activeSessionId: 'sess_vm_1',
  activeModel: 'llama3.2',
  serverContextWindow: 16384,
  attachmentInspectorCollapsed: true,
  chatInput,
  chatAutocompleteStatus: statusEl,
  slashPopup,
  slashList,
  ragCollectionsLoadedOnce: true,
  ragCollectionsLoading: false,
  ragCollections: [
    { id: 'col-api', name: 'API Specs', file_count: 12 },
    { id: 'col-run', name: 'Local Runbooks', file_count: 8 },
    { id: 'col-xss', name: 'Sec <img src=x onerror=alert(1)>', file_count: 1 },
  ],
  activeRagCollectionIds: [],
  currentChatAttachments: [],
  pendingAttachmentParses: [],
  pendingAttachmentSeq: 0,
  isInternetOnline: () => onlineFlag,
  saveActiveRagCollections: () => { saveRagCalls++; },
  renderRagCollectionsList: () => { renderRagCalls++; },
  renderChatAttachmentsTray: () => {
    renderTrayCalls++;
    pendingSnapshots.push(sandbox.pendingAttachmentParses.length);
  },
  syncAttachmentSendGuardState: () => {},
  savePinnedChatAttachments: () => {},
  getActiveModelContextWindow: () => 16384,
  formatBytes: (b) => `${b} B`,
  formatTokenCount: (t) => `${t}`,
  resizeChatInput: () => {},
  setChatDraft: () => {},
  showToast: (msg, kind, title) => { toasts.push({ msg, kind, title }); },
  fetch: async (url, opts) => {
    fetchCalls.push({ url, body: JSON.parse(opts.body) });
    return {
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        attachment_id: 'att-url-1',
        session_id: 'sess_vm_1',
        filename: 'example.com_docs.txt',
        display_name: 'example.com/docs',
        url: 'https://example.com/docs',
        type: 'txt',
        mime_type: 'text/plain',
        size: 1024,
        char_count: 1000,
        token_estimate: 250,
        fit_mode: 'inline',
        recommended_fit_mode: 'inline',
        source: 'url',
        vault_saved: true,
      }),
    };
  },
};

sandbox.uiState = sandbox;
vm.createContext(sandbox);
sandbox.window = sandbox;
vm.runInContext(
  mdCoreJs + '\n' +
  escapeFnSrc + '\n' +
  autocompleteClassSrc + '\n' +
  'var chatAutocompleteController = new ChatAutocompleteController(chatInput, chatAutocompleteStatus);\n' +
  contextBlockSrc + '\n' +
  'chatAutocompleteController.register("slash", { popupEl: slashPopup, listEl: slashList, optionIdPrefix: "slash-option" });\n' +
  'setupContextAutocomplete();',
  sandbox
);

// 1. Token detection positive & negative controls
assert.deepStrictEqual(
  JSON.parse(JSON.stringify(sandbox.detectContextAtCursor('#api', 4))),
  { start: 0, end: 4, query: 'api' }
);
assert.deepStrictEqual(
  JSON.parse(JSON.stringify(sandbox.detectContextAtCursor('Compare with (#https://example.com', 34))),
  { start: 14, end: 34, query: 'https://example.com' }
);
assert.strictEqual(sandbox.detectContextAtCursor('# Heading ', 10), null, '# Heading + space must not match');
assert.strictEqual(sandbox.detectContextAtCursor('color#123456', 12), null, 'mid-token #123456 must not match');

// 2. Mutual exclusion: opening context closes slash popup
sandbox.chatAutocompleteController.open('slash');
assert.strictEqual(slashPopup.classList.contains('hidden'), false);

// 3. Typing # opens context popup, filters collections, escapes XSS, announces count
chatInput.value = '#';
chatInput.selectionStart = 1;
chatInput.dispatchEvent({ type: 'input' });
assert.strictEqual(contextPopup.classList.contains('hidden'), false);
assert.strictEqual(slashPopup.classList.contains('hidden'), true, 'slash popup must close when context opens');
assert.strictEqual(contextList.querySelectorAll('[role="option"]').length, 3);
assert(statusEl.textContent.includes('3 context options'), 'Expected live status announcement');
const xssOption = contextList.querySelectorAll('[role="option"]')[2];
assert(!xssOption.innerHTML.includes('<img '), 'XSS payload must be HTML-escaped');
assert(xssOption.innerHTML.includes('&lt;img '), 'Escaped entity expected');

// 4. Keyboard navigation + Enter toggles collection & syncs drawer + tray
chatInput.value = 'Use #api';
chatInput.selectionStart = 8;
chatInput.dispatchEvent({ type: 'input' });
assert.strictEqual(contextList.querySelectorAll('[role="option"]').length, 1);
let prevented = false;
chatInput.dispatchEvent({
  type: 'keydown',
  key: 'Enter',
  shiftKey: false,
  preventDefault() { prevented = true; },
  stopImmediatePropagation() {},
});
assert.strictEqual(prevented, true);
assert.strictEqual(contextPopup.classList.contains('hidden'), true);
assert.strictEqual(chatInput.value, 'Use ');
assert.strictEqual(sandbox.activeRagCollectionIds.includes('col-api'), true);
assert(renderRagCalls >= 1 && renderTrayCalls >= 1 && saveRagCalls >= 1);

// 5. Typing # Heading closes popup cleanly
chatInput.value = '# Heading';
chatInput.selectionStart = 9;
chatInput.dispatchEvent({ type: 'input' });
assert.strictEqual(contextPopup.classList.contains('hidden'), true);

// 6. Offline URL query shows sibling offline notice and exposes enable-online as listbox option while keeping local collections
onlineFlag = false;
chatInput.value = '#https://example.com/docs';
chatInput.selectionStart = chatInput.value.length;
chatInput.dispatchEvent({ type: 'input' });
assert.strictEqual(contextPopup.classList.contains('hidden'), false);
assert.strictEqual(contextOfflineNotice.classList.contains('hidden'), false, 'Sibling offline notice should be visible');
assert(contextOfflineNotice.textContent.includes('Local-Only mode'), 'Offline notice text expected');
const offlineOpts = contextList.querySelectorAll('[role="option"]');
assert.strictEqual(offlineOpts.length, 4, 'Enable-online option plus 3 local collections remain visible offline');
assert.strictEqual(offlineOpts[0].dataset.contextAction, 'enable-online');
chatInput.dispatchEvent({
  type: 'keydown',
  key: 'Enter',
  shiftKey: false,
  preventDefault() {},
  stopImmediatePropagation() {},
});
assert.strictEqual(privacyBtn.clicked, true, 'Offline action should trigger #btn-composer-privacy-action');
assert.strictEqual(contextPopup.classList.contains('hidden'), true);
assert.strictEqual(contextOfflineNotice.classList.contains('hidden'), true);

// 7. Online URL query attaches webpage via POST /api/chat/attach_url
onlineFlag = true;
chatInput.value = 'Check #https://example.com/docs';
chatInput.selectionStart = chatInput.value.length;
chatInput.dispatchEvent({ type: 'input' });
const opts = contextList.querySelectorAll('[role="option"]');
assert.strictEqual(opts[0].dataset.contextAction, 'attach-url');
chatInput.dispatchEvent({
  type: 'keydown',
  key: 'Tab',
  shiftKey: false,
  preventDefault() {},
  stopImmediatePropagation() {},
});

(async () => {
  await new Promise(r => setImmediate(r));
  assert.strictEqual(chatInput.value, 'Check ');
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].url, 'http://127.0.0.1:8765/api/chat/attach_url');
  assert.strictEqual(fetchCalls[0].body.url, 'https://example.com/docs');
  assert(pendingSnapshots.includes(1), 'Pending attachment row should have been rendered during fetch');
  assert.strictEqual(sandbox.pendingAttachmentParses.length, 0, 'Pending row should be cleared after fetch');
  assert.strictEqual(sandbox.currentChatAttachments.length, 1);
  assert.strictEqual(sandbox.currentChatAttachments[0].name, 'example.com/docs');
  assert.strictEqual(sandbox.currentChatAttachments[0].token_estimate, 250);
  console.log(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [
                "node",
                "-",
                str(APP_JS),
                str(ROOT / "desktop" / "ui" / "markdown_core.js"),
            ],
            input=script,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data.get("ok"))


if __name__ == "__main__":
    unittest.main()
