#!/usr/bin/env node
"use strict";

/**
 * Executable behavioral Node.js VM tests and failing negative controls for
 * local voice dictation focus management and Read Aloud HugurA11y status
 * announcements in desktop/ui/app.js (WCAG 2.2 SC 2.4.3 & SC 4.1.3).
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { readAllUiModulesSource } = require("./_ui_module_loader.cjs");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const APP_JS_SRC = readAllUiModulesSource();

function extractAudioSection(source) {
  const startMarker = "const DEFAULT_AUDIO_SETTINGS = Object.freeze({";
  const endMarker = "function initLocalVoiceDictation(";
  const startIdx = source.indexOf(startMarker);
  const endIdx = source.indexOf(endMarker);
  if (startIdx < 0 || endIdx < 0 || endIdx <= startIdx) {
    throw new Error("Could not locate composer audio / dictation section in desktop/ui/app.js");
  }
  return source.slice(startIdx, endIdx);
}

const AUDIO_SECTION_SRC = extractAudioSection(APP_JS_SRC);

function createMockAudioEnv(options = {}) {
  const byId = new Map();
  let nowMs = 1_000_000;
  let nextTimerId = 1;
  const timers = new Map();
  const announcements = [];
  const toasts = [];
  const notices = [];
  const createdAudios = [];
  let doc = null;

  class FakeClassList {
    constructor(el) {
      this._el = el;
      this._set = new Set();
    }
    add(...names) {
      for (const n of names) this._set.add(n);
      this._el._syncVisibilityFocus();
    }
    remove(...names) {
      for (const n of names) this._set.delete(n);
    }
    toggle(name, force) {
      if (force === undefined) {
        if (this._set.has(name)) {
          this._set.delete(name);
          return false;
        }
        this._set.add(name);
        this._el._syncVisibilityFocus();
        return true;
      }
      if (force) {
        this._set.add(name);
        this._el._syncVisibilityFocus();
        return true;
      }
      this._set.delete(name);
      return false;
    }
    contains(name) {
      return this._set.has(name);
    }
  }

  class FakeElement {
    constructor(tagName, id = "") {
      this.tagName = String(tagName || "div").toUpperCase();
      this.id = id;
      this.classList = new FakeClassList(this);
      this.attributes = new Map();
      this.children = [];
      this.parentNode = null;
      this.textContent = "";
      this.value = "";
      this.disabled = false;
      this.style = {};
      this.dataset = {};
      this._listeners = new Map();
      this.focusCalls = 0;
      this.selectionStart = 0;
      this.selectionEnd = 0;
      if (id) byId.set(id, this);
    }

    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      if (child.id) byId.set(child.id, child);
      return child;
    }

    contains(node) {
      let cur = node;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
      return false;
    }

    setAttribute(name, val) {
      this.attributes.set(String(name), String(val));
    }

    getAttribute(name) {
      return this.attributes.has(String(name)) ? this.attributes.get(String(name)) : null;
    }

    querySelector(selector) {
      if (selector === "span") {
        return this.children.find((c) => c.tagName === "SPAN") || null;
      }
      if (selector === ".read-aloud-label") {
        return this.children.find((c) => c.classList.contains("read-aloud-label")) || null;
      }
      return null;
    }

    querySelectorAll(selector) {
      if (selector === ".recording-level-bar") {
        return this.children.filter((c) => c.classList.contains("recording-level-bar"));
      }
      return [];
    }

    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }

    dispatchEvent(evt) {
      const list = this._listeners.get(evt.type) || [];
      for (const fn of list) fn(evt);
      return true;
    }

    focus() {
      if (this.disabled) return;
      this.focusCalls += 1;
      doc.activeElement = this;
    }

    setSelectionRange(start, end) {
      this.selectionStart = start;
      this.selectionEnd = end;
    }

    _syncVisibilityFocus() {
      if (!doc) return;
      // Simulate real browser behavior: hiding an element (or adding .is-recording
      // which sets display:none on .btn-dictate and .chat-textarea) drops focus to body.
      if (this.classList.contains("hidden") && this.contains(doc.activeElement)) {
        doc.activeElement = body;
      }
      if (
        this.id === "chat-form" &&
        this.classList.contains("is-recording") &&
        (doc.activeElement === btnDictate || doc.activeElement === chatInputEl)
      ) {
        doc.activeElement = body;
      }
    }
  }

  const body = new FakeElement("body");
  const documentElement = new FakeElement("html");
  const form = new FakeElement("form", "chat-form");
  const chatInputEl = options.omitChatInput ? null : new FakeElement("textarea", "chat-input");
  const recBar = new FakeElement("div", "composer-recording-bar");
  recBar.classList.add("hidden");
  const statusEl = new FakeElement("span", "recording-status-text");
  const meterEl = new FakeElement("div", "recording-level-meter");
  const btnCancel = new FakeElement("button", "btn-recording-cancel");
  const btnConfirm = options.omitConfirmButton ? null : new FakeElement("button", "btn-recording-confirm");
  if (btnConfirm) {
    const confirmSpan = new FakeElement("span");
    confirmSpan.textContent = "Transcribe";
    btnConfirm.appendChild(confirmSpan);
    if (options.disableConfirmButton) btnConfirm.disabled = true;
  }
  recBar.appendChild(statusEl);
  recBar.appendChild(meterEl);
  recBar.appendChild(btnCancel);
  if (btnConfirm) recBar.appendChild(btnConfirm);

  const btnDictate = new FakeElement("button", "btn-dictate");
  const btnSend = new FakeElement("button", "btn-send");
  const btnSettings = new FakeElement("button", "btn-settings");
  const noticeBox = new FakeElement("div", "composer-audio-notice");
  noticeBox.classList.add("hidden");
  const noticeText = new FakeElement("span", "composer-audio-notice-text");
  noticeBox.appendChild(noticeText);

  body.appendChild(noticeBox);
  body.appendChild(form);
  if (chatInputEl) form.appendChild(chatInputEl);
  form.appendChild(recBar);
  form.appendChild(btnDictate);
  form.appendChild(btnSend);
  body.appendChild(btnSettings);

  doc = {
    body,
    documentElement,
    activeElement: btnDictate,
    getElementById(id) {
      return byId.get(String(id)) || null;
    },
  };

  function fakeSetTimeout(fn, delay) {
    const id = nextTimerId++;
    timers.set(id, { id, fn, fireAt: nowMs + Math.max(0, Number(delay) || 0) });
    return id;
  }

  function fakeClearTimeout(id) {
    timers.delete(id);
  }

  function advanceTime(ms) {
    const target = nowMs + ms;
    while (true) {
      let next = null;
      for (const t of timers.values()) {
        if (t.fireAt <= target && (!next || t.fireAt < next.fireAt)) {
          next = t;
        }
      }
      if (!next) break;
      timers.delete(next.id);
      nowMs = next.fireAt;
      next.fn();
    }
    nowMs = target;
  }

  class FakeMediaRecorder {
    constructor(stream, opts = {}) {
      this.stream = stream;
      this.mimeType = opts.mimeType || "audio/webm";
      this.state = "inactive";
      this._listeners = new Map();
    }
    static isTypeSupported() {
      return true;
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      const list = this._listeners.get("stop") || [];
      for (const fn of list) fn({});
    }
  }

  class FakeFileReader {
    readAsDataURL() {
      this.result = "data:audio/webm;base64,QUJD";
      if (typeof this.onloadend === "function") this.onloadend();
    }
  }

  class FakeBlob {
    constructor(parts, opts = {}) {
      this.parts = parts || [];
      this.type = opts.type || "audio/webm";
    }
  }

  class FakeAudio {
    constructor(src) {
      this.src = src;
      this.playbackRate = 1.0;
      this.paused = false;
      this._listeners = new Map();
      createdAudios.push(this);
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    emit(type) {
      const list = this._listeners.get(type) || [];
      for (const fn of list) fn({});
    }
    pause() {
      this.paused = true;
    }
    async play() {
      if (options.playError) {
        throw options.playError;
      }
      return undefined;
    }
  }

  class FakeAbortController {
    constructor() {
      this.signal = { aborted: false };
    }
    abort() {
      this.signal.aborted = true;
    }
  }

  const fakeWindow = {
    HugurA11y: {
      announceStatus(msg, opts) {
        announcements.push({ msg: String(msg), opts: opts || null, at: nowMs });
        return true;
      },
    },
  };

  let fetchImpl =
    options.fetchImpl ||
    (async () => ({
      ok: true,
      status: 200,
      async json() {
        return { success: true, text: "hello local voice" };
      },
      async blob() {
        return new FakeBlob([Buffer.from("RIFF")], { type: "audio/wav" });
      },
    }));

  const context = vm.createContext({
    window: fakeWindow,
    document: doc,
    navigator: {
      mediaDevices: {
        async getUserMedia() {
          return {
            getTracks() {
              return [{ stop() {} }];
            },
          };
        },
      },
    },
    MediaRecorder: FakeMediaRecorder,
    FileReader: FakeFileReader,
    Blob: FakeBlob,
    Audio: FakeAudio,
    AbortController: FakeAbortController,
    Event: class FakeEvent {
      constructor(type, opts) {
        this.type = type;
        this.bubbles = Boolean(opts && opts.bubbles);
      }
    },
    URL: {
      createObjectURL() {
        return "blob:hugur-test-audio";
      },
      revokeObjectURL() {},
    },
    Date: { now: () => nowMs },
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClearTimeout,
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
    API_BASE: "http://127.0.0.1:8765",
    chatInput: chatInputEl,
    _activeReadAloud: null,
    _dictationState: null,
    stripMarkdownForSpeech: (text) => String(text || "").trim(),
    getAudioSettings: () => ({ ttsVoice: "piper:default", ttsSpeed: 1.0, sttModel: "base", autoRead: false }),
    formatAudioSpeedLabel: (rate) => `${rate}x`,
    showToast: (msg, level, title) => toasts.push({ msg, level, title }),
    syncComposerFollowupGhost: () => {},
    fetch: (...args) => fetchImpl(...args),
  });

  vm.runInContext(AUDIO_SECTION_SRC, context, { filename: "app.js#audio-section" });
  const initialAudioCaps =
    options.audioCapabilitiesCache !== undefined
      ? options.audioCapabilitiesCache
      : { stt: { available: true }, tts: { available: true } };
  vm.runInContext(
    `_audioCapabilitiesCache = ${JSON.stringify(initialAudioCaps)};`,
    context
  );

  // Wrap showComposerAudioNotice to record calls while preserving DOM update
  const origShowNotice = context.showComposerAudioNotice;
  context.showComposerAudioNotice = (message, tone) => {
    notices.push({ message, tone });
    return origShowNotice(message, tone);
  };

  return {
    context,
    document: doc,
    body,
    form,
    chatInputEl,
    recBar,
    statusEl,
    btnCancel,
    btnConfirm,
    btnDictate,
    btnSettings,
    noticeBox,
    noticeText,
    announcements,
    toasts,
    notices,
    createdAudios,
    advanceTime,
    setFetch(fn) {
      fetchImpl = fn;
    },
    makeReadAloudButton(id) {
      const btn = new FakeElement("button", id);
      const span = new FakeElement("span");
      span.classList.add("read-aloud-label");
      span.textContent = "Read Aloud";
      btn.appendChild(span);
      return btn;
    },
  };
}

async function caseDictationStartFocusesConfirmAndNoTimerSpam() {
  const env = createMockAudioEnv();
  env.document.activeElement = env.btnDictate;

  await env.context.startLocalDictation();

  assert.equal(env.form.classList.contains("is-recording"), true);
  assert.equal(env.recBar.classList.contains("hidden"), false);
  assert.equal(
    env.document.activeElement,
    env.btnConfirm,
    "startLocalDictation() must move focus to #btn-recording-confirm instead of dropping to body"
  );
  assert.equal(env.announcements.length, 1);
  assert.match(env.announcements[0].msg, /recording started/i);

  // Advance 2.5 seconds (5 x 500ms timer ticks): visual text updates, zero new live announcements
  env.advanceTime(2500);
  assert.equal(env.statusEl.textContent, "Recording locally · 0:02");
  assert.equal(
    env.announcements.length,
    1,
    "500ms elapsed timer ticks must NOT emit HugurA11y status announcements"
  );
}

async function caseDictationStartFallsBackToCancel() {
  const env = createMockAudioEnv({ disableConfirmButton: true });
  env.document.activeElement = env.btnDictate;

  await env.context.startLocalDictation();

  assert.equal(
    env.document.activeElement,
    env.btnCancel,
    "startLocalDictation() must fall back to #btn-recording-cancel when confirm is disabled"
  );
}

async function caseDictationCancelRestoresFocusAndAnnounces() {
  const env = createMockAudioEnv();
  await env.context.startLocalDictation();
  env.announcements.length = 0;

  env.context.cancelLocalDictation();
  assert.equal(env.document.activeElement, env.chatInputEl);
  assert.equal(env.announcements.length, 1);
  assert.match(env.announcements[0].msg, /canceled/i);

  // Fallback to #btn-dictate when chatInput is unavailable
  const envNoInput = createMockAudioEnv({ omitChatInput: true });
  await envNoInput.context.startLocalDictation();
  envNoInput.context.cancelLocalDictation();
  assert.equal(envNoInput.document.activeElement, envNoInput.btnDictate);
}

async function caseDictationConfirmTranscribingAndInsert() {
  const env = createMockAudioEnv();
  await env.context.startLocalDictation();
  env.announcements.length = 0;

  await env.context.confirmLocalDictation();

  assert.equal(env.chatInputEl.value, "hello local voice");
  assert.equal(env.document.activeElement, env.chatInputEl);
  assert.equal(env.announcements.length, 2);
  assert.match(env.announcements[0].msg, /transcribing/i);
  assert.match(env.announcements[1].msg, /inserted/i);
}

async function caseDictationConfirmErrorEmptyCancelFocusGuard() {
  // 1. HTTP error when focus dropped to body (e.g. confirm button disabled) -> restores to chatInput
  {
    const env = createMockAudioEnv({
      fetchImpl: async () => {
        env.document.activeElement = env.body;
        return {
          ok: false,
          status: 503,
          async json() {
            return { success: false, error: "STT unavailable" };
          },
        };
      },
    });
    await env.context.startLocalDictation();
    await env.context.confirmLocalDictation();
    assert.equal(env.document.activeElement, env.chatInputEl);
    assert.equal(env.notices.length, 1);
  }

  // 2. Empty transcript when focus is inside recording bar and chatInput unavailable -> restores to #btn-dictate
  {
    const env = createMockAudioEnv({
      omitChatInput: true,
      fetchImpl: async () => {
        env.document.activeElement = env.btnCancel;
        return {
          ok: true,
          status: 200,
          async json() {
            return { success: true, text: "   " };
          },
        };
      },
    });
    await env.context.startLocalDictation();
    await env.context.confirmLocalDictation();
    assert.equal(env.document.activeElement, env.btnDictate);
    assert.equal(env.notices.length, 1);
  }

  // 3. Network error when user navigated elsewhere (#btn-settings) -> must NOT steal focus
  {
    const env = createMockAudioEnv({
      fetchImpl: async () => {
        env.document.activeElement = env.btnSettings;
        throw new Error("bridge offline");
      },
    });
    await env.context.startLocalDictation();
    await env.context.confirmLocalDictation();
    assert.equal(
      env.document.activeElement,
      env.btnSettings,
      "confirmLocalDictation() error path must NOT steal focus when user moved elsewhere"
    );
    assert.equal(env.notices.length, 1);
  }
}

async function caseReadAloudLifecycleAndSwitchDedupe() {
  const env = createMockAudioEnv();
  const btn1 = env.makeReadAloudButton("read-1");
  const btn2 = env.makeReadAloudButton("read-2");

  // Start message 1 -> Synthesizing + Playback started
  await env.context.toggleReadAloudForMessage({}, "Hello first message", btn1, null);
  assert.deepEqual(
    env.announcements.map((a) => a.msg),
    ["Synthesizing Read Aloud audio...", "Read Aloud playback started."]
  );

  // Switch directly to message 2 -> NO spurious "Read Aloud stopped." announcement
  env.announcements.length = 0;
  await env.context.toggleReadAloudForMessage({}, "Hello second message", btn2, null);
  assert.deepEqual(
    env.announcements.map((a) => a.msg),
    ["Synthesizing Read Aloud audio...", "Read Aloud playback started."]
  );

  // Playback finishes naturally via ended event
  env.announcements.length = 0;
  const audio2 = env.createdAudios[env.createdAudios.length - 1];
  audio2.emit("ended");
  assert.deepEqual(
    env.announcements.map((a) => a.msg),
    ["Read Aloud playback finished."]
  );

  // Explicit user stop
  env.announcements.length = 0;
  await env.context.toggleReadAloudForMessage({}, "Hello again", btn1, null);
  env.announcements.length = 0;
  await env.context.toggleReadAloudForMessage({}, "Hello again", btn1, null);
  assert.deepEqual(
    env.announcements.map((a) => a.msg),
    ["Read Aloud stopped."]
  );

  // Error path (HTTP 503): announces synthesis start only, no duplicate stop/error announceStatus
  env.announcements.length = 0;
  env.notices.length = 0;
  env.setFetch(async () => ({
    ok: false,
    status: 503,
    async json() {
      return { error: "Piper missing" };
    },
  }));
  await env.context.toggleReadAloudForMessage({}, "Error case", btn1, null);
  assert.deepEqual(
    env.announcements.map((a) => a.msg),
    ["Synthesizing Read Aloud audio..."]
  );
  assert.equal(env.notices.length, 1);
}

async function caseNegativeControls() {
  // Negative control 1: hiding #btn-dictate via .is-recording without focus transfer drops focus to body
  const env = createMockAudioEnv();
  env.document.activeElement = env.btnDictate;
  env.form.classList.add("is-recording");
  assert.equal(
    env.document.activeElement,
    env.body,
    "Negative control: adding .is-recording without focus transfer drops focus to document.body"
  );

  // Negative control 2: unguarded _restoreDictationFocus() would steal focus from #btn-settings
  env.document.activeElement = env.btnSettings;
  assert.equal(env.context._isFocusInDictationOrLost(), false);
  env.context._restoreDictationFocus();
  assert.equal(
    env.document.activeElement,
    env.chatInputEl,
    "Negative control: calling _restoreDictationFocus() without _isFocusInDictationOrLost() guard steals focus"
  );
}

const CASES = {
  dictation_start_focuses_confirm_and_no_timer_spam: caseDictationStartFocusesConfirmAndNoTimerSpam,
  dictation_start_falls_back_to_cancel: caseDictationStartFallsBackToCancel,
  dictation_cancel_restores_focus_and_announces: caseDictationCancelRestoresFocusAndAnnounces,
  dictation_confirm_transcribing_and_insert: caseDictationConfirmTranscribingAndInsert,
  dictation_confirm_error_empty_cancel_focus_guard: caseDictationConfirmErrorEmptyCancelFocusGuard,
  read_aloud_lifecycle_and_switch_dedupe: caseReadAloudLifecycleAndSwitchDedupe,
  negative_controls: caseNegativeControls,
};

async function main() {
  const args = process.argv.slice(2);
  const caseIdx = args.indexOf("--case");
  if (caseIdx >= 0 && args[caseIdx + 1]) {
    const name = args[caseIdx + 1];
    if (!CASES[name]) {
      console.error(`Unknown test case: ${name}`);
      process.exit(2);
    }
    await CASES[name]();
    console.log(`PASS ${name}`);
    return;
  }

  for (const [name, fn] of Object.entries(CASES)) {
    await fn();
    console.log(`PASS ${name}`);
  }
}

main().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
