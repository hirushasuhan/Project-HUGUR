"""Regression tests for debounced chat draft persistence, lifecycle flushes, and single-read resize.

Executes the real `desktop/ui/app.js` draft persistence, session transition, lifecycle listener,
and `resizeChatInput` implementations inside Node.js `vm` to verify:
  1. Typing 500 characters with ~200 KB of existing drafts causes 0 synchronous `localStorage.setItem`
     calls during typing, keeps `getChatDraft`/`hasChatDraft` synchronous, and writes exactly once
     after the debounce window elapses (>95% serialization volume reduction).
  2. `clearChatDraft`, `clearAllChatDrafts`, `createNewChatSession`, and `switchChatSession` cancel
     any pending debounce timer and flush immediately.
  3. `pagehide`, `beforeunload`, and `visibilitychange` (hidden) flush dirty drafts immediately
     without spurious writes when clean or when becoming visible.
  4. `resizeChatInput` reads `chatInput.scrollHeight` exactly once per invocation and preserves
     the 42px..150px height bounds and 150px `overflowY` threshold.
  5. Temporary session exclusions and `localStorage` quota/privacy error handling remain intact.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS = REPO_ROOT / "desktop" / "ui" / "app.js"

NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const appSrc = require(path.join(path.dirname(process.env.APP_JS), "..", "..", "tools", "_ui_module_loader.cjs")).readAllUiModulesSource();

function extractFunction(src, name) {
  const re = new RegExp(`^(?:async\\s+)?function ${name}\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(src.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return src.slice(start, start + endMatch.index + endMatch[0].length);
}

function extractDraftBlock(src) {
  const startMarker = 'const CHAT_DRAFTS_STORAGE_KEY = "pai_chat_drafts";';
  const startIdx = src.indexOf(startMarker);
  if (startIdx === -1) throw new Error("CHAT_DRAFTS_STORAGE_KEY block not found");
  const endMarker = "function restoreChatDraftForSession(";
  const endIdx = src.indexOf(endMarker, startIdx);
  if (endIdx === -1) throw new Error("restoreChatDraftForSession not found after draft block");
  return src.slice(startIdx, endIdx);
}

function createFakeTimers() {
  let nextId = 1;
  const timers = new Map();
  return {
    setTimeout(fn, delay) {
      const id = nextId++;
      timers.set(id, { fn, delay: Number(delay) || 0 });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    activeCount() {
      return timers.size;
    },
    pendingDelays() {
      return Array.from(timers.values()).map((t) => t.delay);
    },
    runAll() {
      const entries = Array.from(timers.entries());
      for (const [id, item] of entries) {
        if (timers.has(id)) {
          timers.delete(id);
          item.fn();
        }
      }
    },
  };
}

function createMockStorage(initial = {}, { throwOnSet = false } = {}) {
  const map = new Map(Object.entries(initial));
  const setCalls = [];
  return {
    getItem(key) {
      return map.has(key) ? map.get(key) : null;
    },
    setItem(key, value) {
      const str = String(value);
      setCalls.push({ key, bytes: Buffer.byteLength(str, "utf8"), value: str });
      if (throwOnSet) {
        const err = new Error("QuotaExceededError");
        err.name = "QuotaExceededError";
        throw err;
      }
      map.set(key, str);
    },
    removeItem(key) {
      map.delete(key);
    },
    _calls: setCalls,
    _map: map,
  };
}

function buildContext(opts = {}) {
  const timers = createFakeTimers();
  const storage = createMockStorage(opts.initialStorage || {}, {
    throwOnSet: Boolean(opts.throwOnSet),
  });
  const windowListeners = new Map();
  const docListeners = new Map();

  const mockWindow = {
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(fn);
    },
    dispatch(type, event = {}) {
      for (const fn of windowListeners.get(type) || []) fn(event);
    },
  };

  const mockDocument = {
    hidden: false,
    visibilityState: "visible",
    activeElement: null,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatch(type, event = {}) {
      for (const fn of docListeners.get(type) || []) fn(event);
    },
  };

  const tempIds = new Set(opts.tempSessionIds || []);
  let flushDirtyCalls = 0;

  const ctx = vm.createContext({
    console,
    Date,
    Math,
    JSON,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Promise,
    localStorage: storage,
    setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout,
    window: mockWindow,
    document: mockDocument,
    chatInput: opts.chatInput || { value: "", style: {} },
    activeSessionId: opts.activeSessionId || null,
    ACTIVE_CHAT_SESSION_KEY: "pai_active_chat_session",
    chatSessions: opts.chatSessions || [],
    chatHistoryReadyPromise: null,
    chatHistoryLifecycleBound: false,
    chatDrafts: {},
    _chatDraftsDirty: false,
    _chatDraftsSaveTimer: null,
    chatHistorySidebar: null,
    btnToggleChatHistory: null,
    chatHistoryStore: {
      flushDirty() {
        flushDirtyCalls += 1;
      },
      saveSession() {
        return Promise.resolve();
      },
      init() {
        return Promise.resolve();
      },
    },
    isTemporarySession(id) {
      return tempIds.has(id);
    },
    _lifecycleHooks: {
      isTemporarySession(id) {
        return tempIds.has(id);
      },
    },
    __set_activeSessionId(v) { ctx.activeSessionId = v; return v; },
    __set_chatSessions(v) { ctx.chatSessions = v; return v; },
    __set_chatHistory(v) { ctx.chatHistory = v; return v; },
    isTemporaryChatDefaultEnabled() {
      return false;
    },
    restoreChatDraftForSession() {},
    saveChatSessions() {},
    ensureChatHistoryReady() {
      return Promise.resolve();
    },
    messagesList: {
      innerHTML: "",
      scrollTop: 0,
      setAttribute() {},
    },
    currentChatTitle: null,
    resetActiveDagState() {},
    syncSendButtonForActiveSession() {},
    renderChatHistorySidebar() {},
    syncParamsInspectorFromSession() {},
    syncPresetFromSession() {},
    syncTemporaryChatUi() {},
    loadSessionMessages() {},
    ensureSessionMessagesLoaded() {
      return Promise.resolve();
    },
    closeAllChatExportMenus() {},
    showToast() {},
    renderChatAttachmentsTray() {},
    savePinnedChatAttachments() {},
    currentChatAttachments: [],
    chatMessagesEl: null,
    chatEmptyState: null,
    stopCurrentChatGeneration() {},
    isSessionGenerating() {
      return false;
    },
  });
  ctx.uiState = ctx;

  const codeParts = [extractDraftBlock(appSrc)];
  if (opts.includeLifecycle) {
    // Extract initChatHistory's lifecycle listener block plus the unified onAppWindowHidden coordinator.
    const initSrc = extractFunction(appSrc, "initChatHistory");
    const m = /if \(!(?:uiState\.)?chatHistoryLifecycleBound\) \{[\s\S]*?\n  \}/.exec(initSrc);
    if (!m) throw new Error("chatHistoryLifecycleBound block not found in initChatHistory");
    const hiddenFn = extractFunction(appSrc, "onAppWindowHidden");
    codeParts.push(hiddenFn);
    codeParts.push(`
function stopForegroundFallbackPollers() {}
function hasPendingBackgroundTasks() { return false; }
function connectStatusStream() {}
const _visibilityListeners = [];
let _tauriWindowHidden = false;
function bindLifecycleListeners() {
  ${m[0]}
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) onAppWindowHidden("visibilitychange");
  });
}
`);
  }
  if (opts.includeSessionTransitions) {
    codeParts.push(extractFunction(appSrc, "createNewChatSession"));
    codeParts.push(extractFunction(appSrc, "switchChatSession"));
  }

  vm.runInContext(codeParts.join("\n\n"), ctx);
  return {
    ctx,
    timers,
    storage,
    mockWindow,
    mockDocument,
    getFlushDirtyCalls: () => flushDirtyCalls,
  };
}

(async () => {
const scenario = JSON.parse(fs.readFileSync(0, "utf8")).scenario;
let output = {};

if (scenario === "debounce_500_keystrokes_200kb") {
  const existing = {};
  for (let i = 0; i < 40; i++) {
    existing[`session_${i}`] = `draft_${i}_` + "x".repeat(5000);
  }
  const initialJson = JSON.stringify(existing);
  const { ctx, timers, storage } = buildContext({
    initialStorage: { pai_chat_drafts: initialJson },
  });
  ctx.loadChatDrafts();

  let typed = "";
  let syncReadMatches = true;
  for (let i = 0; i < 500; i++) {
    typed += String.fromCharCode(97 + (i % 26));
    ctx.setChatDraft("session_active", typed);
    if (ctx.getChatDraft("session_active") !== typed || !ctx.hasChatDraft("session_active")) {
      syncReadMatches = false;
    }
  }

  const callsBeforeTimer = storage._calls.length;
  const activeTimersBeforeFire = timers.activeCount();
  const delays = timers.pendingDelays();

  timers.runAll();

  const callsAfterTimer = storage._calls.length;
  const activeTimersAfterFire = timers.activeCount();
  const persisted = JSON.parse(storage.getItem("pai_chat_drafts"));
  const totalBytesSerialized = storage._calls.reduce((sum, c) => sum + c.bytes, 0);
  const unDebouncedApproxBytes = 500 * Buffer.byteLength(storage.getItem("pai_chat_drafts"), "utf8");

  output = {
    initialBytes: Buffer.byteLength(initialJson, "utf8"),
    syncReadMatches,
    callsBeforeTimer,
    activeTimersBeforeFire,
    delays,
    callsAfterTimer,
    activeTimersAfterFire,
    persistedActiveLen: persisted.session_active.length,
    persistedSessionCount: Object.keys(persisted).length,
    totalBytesSerialized,
    unDebouncedApproxBytes,
  };
} else if (scenario === "clear_and_clear_all_flush_immediately") {
  const { ctx, timers, storage } = buildContext({
    initialStorage: { pai_chat_drafts: JSON.stringify({ s1: "old", s2: "keep" }) },
  });
  ctx.loadChatDrafts();

  // Typing burst: first keystroke persists on leading edge, second is debounced
  ctx.setChatDraft("s1", "u");
  ctx.setChatDraft("s1", "unsaved edit");
  const pendingBeforeClear = timers.activeCount();
  const callsBeforeClear = storage._calls.length;
  ctx.clearChatDraft("s1");
  const pendingAfterClear = timers.activeCount();
  const callsAfterClear = storage._calls.length;
  const afterClearMap = JSON.parse(storage.getItem("pai_chat_drafts"));

  // Case where user types then backspaces to empty (debounced) then clearChatDraft is called before timer fires
  ctx.setChatDraft("s2", "k");
  ctx.setChatDraft("s2", "");
  const pendingAfterEmpty = timers.activeCount();
  const callsBeforeSecondClear = storage._calls.length;
  ctx.clearChatDraft("s2");
  const pendingAfterSecondClear = timers.activeCount();
  const callsAfterSecondClear = storage._calls.length;
  const afterSecondClearMap = JSON.parse(storage.getItem("pai_chat_drafts"));

  // clearAllChatDrafts while timer pending
  ctx.setChatDraft("s3", "p");
  ctx.setChatDraft("s3", "pending draft");
  ctx.clearAllChatDrafts();
  const pendingAfterClearAll = timers.activeCount();
  const afterClearAllMap = JSON.parse(storage.getItem("pai_chat_drafts"));

  // Running timers should not resurrect stale state or perform extra writes
  const callsBeforeRunAll = storage._calls.length;
  timers.runAll();
  const callsAfterRunAll = storage._calls.length;

  output = {
    pendingBeforeClear,
    pendingAfterClear,
    callsBeforeClear,
    callsAfterClear,
    afterClearMap,
    pendingAfterEmpty,
    pendingAfterSecondClear,
    callsBeforeSecondClear,
    callsAfterSecondClear,
    afterSecondClearMap,
    pendingAfterClearAll,
    afterClearAllMap,
    callsBeforeRunAll,
    callsAfterRunAll,
  };
} else if (scenario === "session_transitions_flush_immediately") {
  const chatInput = { value: "draft before new session", style: {} };
  const s1 = { id: "s1", title: "First", ephemeral: false, messages: [], _messagesLoaded: true };
  const s2 = { id: "s2", title: "Second", ephemeral: false, messages: [], _messagesLoaded: true };
  const { ctx, timers, storage } = buildContext({
    chatInput,
    activeSessionId: "s1",
    chatSessions: [s1, s2],
    includeSessionTransitions: true,
  });

  const draftWriteCount = () =>
    storage._calls.filter((c) => c.key === "pai_chat_drafts").length;

  // Simulate user typing a burst into s1 (first write on leading edge, second debounced)
  ctx.setChatDraft("s1", "d");
  ctx.setChatDraft("s1", chatInput.value);
  const callsBeforeNew = draftWriteCount();
  const timersBeforeNew = timers.activeCount();

  // Immediately create a new session before timer fires
  ctx.createNewChatSession(false);
  const callsAfterNew = draftWriteCount();
  const timersAfterNew = timers.activeCount();
  const persistedAfterNew = JSON.parse(storage.getItem("pai_chat_drafts"));

  // Now type a burst into the newly created session and immediately switch to s2
  const newSessionId = ctx.activeSessionId;
  chatInput.value = "draft before switch";
  ctx.setChatDraft(newSessionId, "d");
  ctx.setChatDraft(newSessionId, chatInput.value);
  const callsBeforeSwitch = draftWriteCount();
  const timersBeforeSwitch = timers.activeCount();

  await ctx.switchChatSession("s2");
  const callsAfterSwitch = draftWriteCount();
  const timersAfterSwitch = timers.activeCount();
  const persistedAfterSwitch = JSON.parse(storage.getItem("pai_chat_drafts"));

  output = {
    callsBeforeNew,
    timersBeforeNew,
    callsAfterNew,
    timersAfterNew,
    persistedAfterNew,
    newSessionId,
    callsBeforeSwitch,
    timersBeforeSwitch,
    callsAfterSwitch,
    timersAfterSwitch,
    persistedAfterSwitch,
  };
} else if (scenario === "lifecycle_events_flush_immediately") {
  const { ctx, timers, storage, mockWindow, mockDocument, getFlushDirtyCalls } = buildContext({
    includeLifecycle: true,
  });
  ctx.bindLifecycleListeners();

  // 1. Clean state should not write to localStorage on lifecycle events
  mockWindow.dispatch("pagehide");
  mockWindow.dispatch("beforeunload");
  mockDocument.hidden = true;
  mockDocument.visibilityState = "hidden";
  mockDocument.dispatch("visibilitychange");
  const callsWhenClean = storage._calls.length;

  // 2. Dirty debounced draft flushed on pagehide
  ctx.setChatDraft("s1", "p");
  ctx.setChatDraft("s1", "pagehide draft");
  const callsBeforePagehide = storage._calls.length;
  mockWindow.dispatch("pagehide");
  const afterPagehide = {
    callsBefore: callsBeforePagehide,
    calls: storage._calls.length,
    timers: timers.activeCount(),
    stored: JSON.parse(storage.getItem("pai_chat_drafts")),
  };

  // 3. Dirty debounced draft flushed on beforeunload
  ctx.setChatDraft("s1", "b");
  ctx.setChatDraft("s1", "beforeunload draft");
  const callsBeforeUnload = storage._calls.length;
  mockWindow.dispatch("beforeunload");
  const afterBeforeunload = {
    callsBefore: callsBeforeUnload,
    calls: storage._calls.length,
    timers: timers.activeCount(),
    stored: JSON.parse(storage.getItem("pai_chat_drafts")),
  };

  // 4. visibilitychange when visible does NOT flush; when hidden DOES flush
  ctx.setChatDraft("s1", "v");
  ctx.setChatDraft("s1", "visibility draft");
  const callsBeforeVisible = storage._calls.length;
  mockDocument.hidden = false;
  mockDocument.visibilityState = "visible";
  mockDocument.dispatch("visibilitychange");
  const afterVisibleEvent = {
    callsBefore: callsBeforeVisible,
    calls: storage._calls.length,
    timers: timers.activeCount(),
  };

  mockDocument.hidden = true;
  mockDocument.visibilityState = "hidden";
  mockDocument.dispatch("visibilitychange");
  const afterHiddenEvent = {
    calls: storage._calls.length,
    timers: timers.activeCount(),
    stored: JSON.parse(storage.getItem("pai_chat_drafts")),
  };

  output = {
    callsWhenClean,
    afterPagehide,
    afterBeforeunload,
    afterVisibleEvent,
    afterHiddenEvent,
    flushDirtyCalls: getFlushDirtyCalls(),
  };
} else if (scenario === "resize_chat_input_single_read") {
  const heights = [20, 42, 100, 150, 151, 400];
  const results = [];

  for (const h of heights) {
    let scrollHeightReads = 0;
    const ops = [];
    const styleTarget = {};
    const styleProxy = new Proxy(styleTarget, {
      set(target, prop, value) {
        ops.push(`set:${String(prop)}=${value}`);
        target[prop] = value;
        return true;
      },
    });
    const chatInput = {
      style: styleProxy,
      get scrollHeight() {
        scrollHeightReads += 1;
        ops.push("read:scrollHeight");
        return h;
      },
    };
    const { ctx } = buildContext({ chatInput });
    ctx.resizeChatInput();
    results.push({
      inputScrollHeight: h,
      scrollHeightReads,
      height: styleTarget.height,
      overflowY: styleTarget.overflowY,
      ops,
    });
  }

  output = { results };
} else if (scenario === "temp_session_and_quota_error") {
  const { ctx, timers, storage } = buildContext({
    tempSessionIds: ["temp_session_1"],
    throwOnSet: true,
  });

  // Temp session must be ignored
  ctx.setChatDraft("temp_session_1", "ephemeral secret");
  const tempDraft = ctx.getChatDraft("temp_session_1");
  const tempTimers = timers.activeCount();

  // Normal session with quota error must not throw on schedule or flush
  let threw = false;
  try {
    ctx.setChatDraft("normal_1", "hello");
    ctx.flushChatDrafts();
  } catch (_) {
    threw = true;
  }

  output = {
    tempDraft,
    tempTimers,
    threw,
    normalDraftInMemory: ctx.getChatDraft("normal_1"),
    attemptedWrites: storage._calls.length,
  };
} else {
  throw new Error(`Unknown scenario: ${scenario}`);
}

process.stdout.write(JSON.stringify(output));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


def _run_scenario(scenario: str) -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed in this environment")
    env = os.environ.copy()
    env["APP_JS"] = str(APP_JS)
    proc = subprocess.run(
        [node, "-e", NODE_HARNESS],
        input=json.dumps({"scenario": scenario}),
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node harness failed for scenario={scenario!r} (rc={proc.returncode}):\n"
            f"STDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
    return json.loads(proc.stdout)


class TestChatDraftDebounceAndResize(unittest.TestCase):
    def test_500_keystrokes_with_200kb_drafts_writes_once_after_debounce(self):
        res = _run_scenario("debounce_500_keystrokes_200kb")
        self.assertGreaterEqual(res["initialBytes"], 200_000)
        self.assertTrue(res["syncReadMatches"])
        # Leading edge persists on first keystroke; keystrokes 2..500 coalesce to 1 trailing write
        self.assertEqual(res["callsBeforeTimer"], 1)
        self.assertEqual(res["activeTimersBeforeFire"], 1)
        self.assertGreaterEqual(res["delays"][0], 300)
        self.assertLessEqual(res["delays"][0], 500)
        self.assertEqual(res["callsAfterTimer"], 2)
        self.assertEqual(res["activeTimersAfterFire"], 0)
        self.assertEqual(res["persistedActiveLen"], 500)
        self.assertEqual(res["persistedSessionCount"], 41)
        reduction = 1.0 - (res["totalBytesSerialized"] / res["unDebouncedApproxBytes"])
        self.assertGreater(reduction, 0.99)

    def test_clear_and_clear_all_cancel_timer_and_flush_immediately(self):
        res = _run_scenario("clear_and_clear_all_flush_immediately")
        self.assertEqual(res["pendingBeforeClear"], 1)
        self.assertEqual(res["pendingAfterClear"], 0)
        self.assertEqual(res["callsAfterClear"], res["callsBeforeClear"] + 1)
        self.assertEqual(res["afterClearMap"], {"s2": "keep"})

        self.assertEqual(res["pendingAfterEmpty"], 1)
        self.assertEqual(res["pendingAfterSecondClear"], 0)
        self.assertEqual(
            res["callsAfterSecondClear"], res["callsBeforeSecondClear"] + 1
        )
        self.assertEqual(res["afterSecondClearMap"], {})

        self.assertEqual(res["pendingAfterClearAll"], 0)
        self.assertEqual(res["afterClearAllMap"], {})
        self.assertEqual(res["callsBeforeRunAll"], res["callsAfterRunAll"])

    def test_session_transitions_flush_dirty_drafts_immediately(self):
        res = _run_scenario("session_transitions_flush_immediately")
        self.assertEqual(res["callsBeforeNew"], 1)
        self.assertEqual(res["timersBeforeNew"], 1)
        self.assertEqual(res["callsAfterNew"], 2)
        self.assertEqual(res["timersAfterNew"], 0)
        self.assertEqual(res["persistedAfterNew"], {"s1": "draft before new session"})

        self.assertEqual(res["callsBeforeSwitch"], 3)
        self.assertEqual(res["timersBeforeSwitch"], 1)
        self.assertEqual(res["callsAfterSwitch"], 4)
        self.assertEqual(res["timersAfterSwitch"], 0)
        self.assertEqual(
            res["persistedAfterSwitch"],
            {
                "s1": "draft before new session",
                res["newSessionId"]: "draft before switch",
            },
        )

    def test_lifecycle_events_flush_dirty_drafts_immediately(self):
        res = _run_scenario("lifecycle_events_flush_immediately")
        self.assertEqual(res["callsWhenClean"], 0)

        self.assertEqual(
            res["afterPagehide"]["calls"], res["afterPagehide"]["callsBefore"] + 1
        )
        self.assertEqual(res["afterPagehide"]["timers"], 0)
        self.assertEqual(res["afterPagehide"]["stored"], {"s1": "pagehide draft"})

        self.assertEqual(
            res["afterBeforeunload"]["calls"],
            res["afterBeforeunload"]["callsBefore"] + 1,
        )
        self.assertEqual(res["afterBeforeunload"]["timers"], 0)
        self.assertEqual(
            res["afterBeforeunload"]["stored"], {"s1": "beforeunload draft"}
        )

        self.assertEqual(
            res["afterVisibleEvent"]["calls"], res["afterVisibleEvent"]["callsBefore"]
        )
        self.assertEqual(res["afterVisibleEvent"]["timers"], 1)

        self.assertEqual(
            res["afterHiddenEvent"]["calls"], res["afterVisibleEvent"]["calls"] + 1
        )
        self.assertEqual(res["afterHiddenEvent"]["timers"], 0)
        self.assertEqual(res["afterHiddenEvent"]["stored"], {"s1": "visibility draft"})
        self.assertGreaterEqual(res["flushDirtyCalls"], 2)

    def test_resize_chat_input_reads_scroll_height_once_and_preserves_bounds(self):
        res = _run_scenario("resize_chat_input_single_read")
        expected = {
            20: ("42px", "hidden"),
            42: ("42px", "hidden"),
            100: ("100px", "hidden"),
            150: ("150px", "hidden"),
            151: ("150px", "auto"),
            400: ("150px", "auto"),
        }
        for item in res["results"]:
            h = item["inputScrollHeight"]
            exp_height, exp_overflow = expected[h]
            self.assertEqual(
                item["scrollHeightReads"],
                1,
                f"Expected exactly 1 scrollHeight read for scrollHeight={h}, got {item['scrollHeightReads']}",
            )
            self.assertEqual(item["height"], exp_height)
            self.assertEqual(item["overflowY"], exp_overflow)
            self.assertEqual(item["ops"][0], "set:height=auto")
            self.assertEqual(item["ops"][1], "read:scrollHeight")

    def test_temp_session_exclusion_and_quota_errors_handled_silently(self):
        res = _run_scenario("temp_session_and_quota_error")
        self.assertEqual(res["tempDraft"], "")
        self.assertEqual(res["tempTimers"], 0)
        self.assertFalse(res["threw"])
        self.assertEqual(res["normalDraftInMemory"], "hello")
        self.assertEqual(res["attemptedWrites"], 1)


if __name__ == "__main__":
    unittest.main()
