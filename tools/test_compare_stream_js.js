#!/usr/bin/env node
"use strict";

/**
 * Executable JavaScript behavioral tests for compare-mode request submission
 * and SSE streaming in desktop/ui/app.js:
 *  1. Background `done` session isolation (activeDagState, renderBranchesDrawer, chatHistory)
 *  2. Active-session `done` global UI update
 *  3. Premature SSE EOF job cleanup and error status transition
 *  4. Aborted stream EOF handling (status = "aborted", not "error")
 *  5. Final SSE block without trailing blank line flushed before EOF check
 *  6. Compare submit payload parity (response_format, preset_id, preset overrides)
 *  7. Compare submit structured-output validation guard before card/fetch creation
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { readAllUiModulesSource } = require("./_ui_module_loader.cjs");
const vm = require("node:vm");

const REPO_ROOT = path.resolve(__dirname, "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");
const SSE_STREAM_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "sse_stream.js");
const APP_JS_SRC = readAllUiModulesSource();
const SSE_STREAM_JS_SRC = fs.readFileSync(SSE_STREAM_JS_PATH, "utf8");

function extractFunctionSource(source, fnName) {
  const markers = [`async function ${fnName}(`, `function ${fnName}(`];
  let start = -1;
  for (const marker of markers) {
    start = source.indexOf(marker);
    if (start !== -1) break;
  }
  assert.notEqual(start, -1, `Could not find function ${fnName} in ${APP_JS_PATH}`);
  const parenStart = source.indexOf("(", start);
  assert.notEqual(parenStart, -1, `Could not find opening paren for ${fnName}`);
  let parenDepth = 0;
  let parenEnd = -1;
  for (let i = parenStart; i < source.length; i += 1) {
    if (source[i] === "(") parenDepth += 1;
    else if (source[i] === ")") {
      parenDepth -= 1;
      if (parenDepth === 0) {
        parenEnd = i;
        break;
      }
    }
  }
  assert.notEqual(parenEnd, -1, `Could not find closing paren for ${fnName}`);
  const braceStart = source.indexOf("{", parenEnd);
  assert.notEqual(braceStart, -1, `Could not find opening brace for ${fnName}`);

  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let inLineComment = false;
  let inBlockComment = false;
  let escaped = false;

  for (let i = braceStart; i < source.length; i += 1) {
    const ch = source[i];
    const next = source[i + 1];

    if (inLineComment) {
      if (ch === "\n") inLineComment = false;
      continue;
    }
    if (inBlockComment) {
      if (ch === "*" && next === "/") {
        inBlockComment = false;
        i += 1;
      }
      continue;
    }
    if (inSingle) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === "`") inTemplate = false;
      continue;
    }

    if (ch === "/" && next === "/") {
      inLineComment = true;
      i += 1;
      continue;
    }
    if (ch === "/" && next === "*") {
      inBlockComment = true;
      i += 1;
      continue;
    }
    if (ch === "'") {
      inSingle = true;
      continue;
    }
    if (ch === '"') {
      inDouble = true;
      continue;
    }
    if (ch === "`") {
      inTemplate = true;
      continue;
    }
    if (ch === "{") {
      depth += 1;
    } else if (ch === "}") {
      depth -= 1;
      if (depth === 0) {
        return source.slice(start, i + 1);
      }
    }
  }
  assert.fail(`Unterminated function body for ${fnName}`);
}

const BUILD_CHAT_SUBMIT_PAYLOAD_SRC = extractFunctionSource(APP_JS_SRC, "buildChatSubmitPayload");
const DISPATCH_COMPARE_SRC = extractFunctionSource(APP_JS_SRC, "dispatchCompareChatRequest");
const STREAM_COMPARE_SRC = extractFunctionSource(APP_JS_SRC, "streamCompareColumnJob");

function makeSseResponse(chunks) {
  const encoder = new TextEncoder();
  let idx = 0;
  return {
    ok: true,
    status: 200,
    body: {
      getReader() {
        return {
          async read() {
            if (idx < chunks.length) {
              const chunk = chunks[idx++];
              return { done: false, value: encoder.encode(chunk) };
            }
            return { done: true, value: undefined };
          },
        };
      },
    },
  };
}

function makeCompareCard(cardId, sessionId, models) {
  const attrs = new Map();
  return {
    id: cardId,
    _attrs: attrs,
    _compareState: {
      cardId,
      compareGroupId: "grp-1",
      userTurnId: "u-1",
      topicId: "topic-1",
      sessionId,
      prompt: "Compare prompt",
      selectedTurnId: "",
      columns: models.map((model) => ({
        model,
        status: "running",
        phase: "Generating...",
        text: "",
        error: "",
        turnId: "",
        startTime: Date.now() - 25,
      })),
    },
    setAttribute(k, v) {
      attrs.set(k, String(v));
    },
    getAttribute(k) {
      return attrs.get(k) || "";
    },
  };
}

function createHarness(options = {}) {
  const activeChatJobs = new Map();
  const syncLocalCalls = [];
  const uiStateCalls = [];
  const fetchCalls = [];
  const appendedCards = [];
  let renderBranchesCount = 0;
  let syncSendButtonCount = 0;
  let renderSidebarCount = 0;
  const toasts = [];

  const defaultInferenceParams = Object.freeze({
    temperature: 0.3,
    top_p: 0.9,
    max_tokens: null,
    num_ctx: null,
    custom_system_prompt: "",
    response_format: null,
  });

  const sandbox = {
    console,
    Map,
    Set,
    Array,
    Object,
    Number,
    String,
    Boolean,
    Date,
    Math,
    Promise,
    Error,
    TextDecoder,
    AbortController,
    encodeURIComponent,
    setTimeout,
    clearTimeout,
    requestAnimationFrame(cb) {
      return setTimeout(() => cb(Date.now()), 0);
    },
    cancelAnimationFrame(id) {
      clearTimeout(id);
    },
    _renderCompareColumnStreamTick() {},
    API_BASE: "http://127.0.0.1:8765",
    COMPARE_MAX_MODELS: 4,
    DEFAULT_CHAT_INFERENCE_PARAMS: defaultInferenceParams,
    activeSessionId: options.activeSessionId || "session-A",
    activeProjectPath: "/workspace/project",
    activeRagCollectionIds: options.activeRagCollectionIds || ["col-1"],
    activePresetId: options.activePresetId || "",
    compareModels: options.compareModels || ["model-a", "model-b"],
    chatSessions: options.chatSessions || [],
    chatHistory: options.chatHistory || [],
    __set_chatHistory(next) {
      sandbox.chatHistory = next;
      return next;
    },
    activeDagState: options.activeDagState || {
      sessionId: options.activeSessionId || "session-A",
      activeTopicId: "topic-init",
      branches: [{ id: "branch-init" }],
      activePath: [],
    },
    __set_activeDagState(next) {
      sandbox.activeDagState = next;
      return next;
    },
    activeChatJobs,
    localStorage: {
      getItem(k) {
        return k === "hugur_openui_mode" ? "auto" : null;
      },
    },
    document: {
      getElementById(id) {
        if (id === "select-openui-mode") return { value: "auto" };
        return null;
      },
    },
    messagesList: {
      scrollTop: 0,
      querySelectorAll() {
        return [];
      },
      appendChild(el) {
        appendedCards.push(el);
        return el;
      },
    },
    createCompareTurnCardElement(cfg) {
      return makeCompareCard(cfg.cardId, cfg.sessionId, cfg.columns.map((c) => c.model));
    },
    buildCleanHistoryFromMessages(msgs) {
      return msgs.map((m) => ({ role: m.role, content: m.content }));
    },
    getActiveSessionInferenceParams() {
      return Object.assign({}, defaultInferenceParams, options.inferenceParams || {});
    },
    ensureStructuredOutputValidBeforeSend(params) {
      if (typeof options.ensureStructuredOutputValidBeforeSend === "function") {
        return options.ensureStructuredOutputValidBeforeSend(params);
      }
      return { ok: true, params };
    },
    getActivePresetObject() {
      return options.presetObj || null;
    },
    isTemporarySession(sessionId) {
      return Boolean(options.ephemeralSessions && options.ephemeralSessions.includes(sessionId));
    },
    syncLocalSessionFromDagPath(sessionId, dagPath, opts) {
      syncLocalCalls.push({ sessionId, dagPath, opts });
    },
    renderBranchesDrawer() {
      renderBranchesCount += 1;
    },
    _getCompareColumnDom(cardEl, colIdx) {
      if (!cardEl || !cardEl._compareState) return null;
      const col = cardEl._compareState.columns[colIdx];
      if (!col) return null;
      if (col._dom && col._dom.colEl) return col._dom;
      if (typeof cardEl.querySelector !== "function") return null;
      const colEl = cardEl.querySelector(`.compare-column[data-col-index="${colIdx}"]`);
      if (!colEl) return null;
      const dom = {
        colEl,
        telEl: colEl.querySelector(".compare-col-telemetry"),
        actionsEl: colEl.querySelector(".compare-col-actions"),
        bodyEl: colEl.querySelector(".compare-col-body"),
      };
      col._dom = dom;
      return dom;
    },
    _applyCompareColumnUiState(cardEl, colIdx) {
      uiStateCalls.push({
        cardId: cardEl._compareState.cardId,
        colIdx,
        status: cardEl._compareState.columns[colIdx].status,
        error: cardEl._compareState.columns[colIdx].error || "",
      });
    },
    syncSendButtonForActiveSession() {
      syncSendButtonCount += 1;
    },
    renderChatHistorySidebar() {
      renderSidebarCount += 1;
    },
    showToast(msg, type, title) {
      toasts.push({ msg, type, title });
    },
    async fetch(url, init) {
      fetchCalls.push({ url, init });
      if (typeof options.fetchImpl === "function") {
        return options.fetchImpl(url, init);
      }
      throw new Error(`Unexpected fetch: ${url}`);
    },
  };

  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  sandbox.uiState = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SSE_STREAM_JS_SRC, sandbox, { filename: SSE_STREAM_JS_PATH });
  vm.runInContext(
    `${BUILD_CHAT_SUBMIT_PAYLOAD_SRC}\n${DISPATCH_COMPARE_SRC}\n${STREAM_COMPARE_SRC}`,
    sandbox,
    { filename: APP_JS_PATH }
  );

  return {
    sandbox,
    activeChatJobs,
    syncLocalCalls,
    uiStateCalls,
    fetchCalls,
    appendedCards,
    toasts,
    getRenderBranchesCount: () => renderBranchesCount,
    getSyncSendButtonCount: () => syncSendButtonCount,
    getRenderSidebarCount: () => renderSidebarCount,
  };
}

function toPlain(value) {
  return JSON.parse(JSON.stringify(value));
}

async function runTest(name, fn) {
  try {
    await fn();
    console.log(`PASS: ${name}`);
  } catch (err) {
    console.error(`FAIL: ${name}`);
    throw err;
  }
}

async function main() {
  // 1. Background done event isolates active session UI/state while persisting target session
  await runTest("background compare done keeps active session DAG/history isolated and persists target session", async () => {
    const sessionBDag = {
      sessionId: "session-B",
      activeTopicId: "topic-B",
      branches: [{ id: "branch-B" }],
      activePath: [{ role: "user", content: "Session B prompt" }],
    };
    const sessionBHistory = [{ role: "user", content: "Session B prompt" }];
    const donePayload = {
      result: {
        response: "Answer for session A",
        assistant_turn_id: "turn-A-1",
        topic_routing: {
          topic_id: "topic-A",
          branches: [{ id: "branch-A" }],
        },
        dag_active_path: [
          { role: "user", content: "Session A prompt" },
          { role: "assistant", content: "Answer for session A" },
        ],
      },
    };

    const h = createHarness({
      activeSessionId: "session-B",
      activeDagState: sessionBDag,
      chatHistory: sessionBHistory,
      fetchImpl: async () =>
        makeSseResponse([`event: done\ndata: ${JSON.stringify(donePayload)}\n\n`]),
    });

    const cardEl = makeCompareCard("card-A", "session-A", ["model-a"]);
    h.activeChatJobs.set("task-bg", {
      taskId: "task-bg",
      targetSessionId: "session-A",
      abortController: new AbortController(),
      streamText: "",
      streamOffset: 0,
    });

    await h.sandbox.streamCompareColumnJob("task-bg", cardEl, 0);

    assert.equal(h.activeChatJobs.has("task-bg"), false, "completed background task must be removed");
    assert.equal(cardEl._compareState.columns[0].status, "completed");
    assert.equal(h.syncLocalCalls.length, 1, "target session must still be persisted via syncLocalSessionFromDagPath");
    assert.equal(h.syncLocalCalls[0].sessionId, "session-A");
    assert.deepEqual(toPlain(h.syncLocalCalls[0].opts), { forceSave: true });
    assert.deepEqual(toPlain(h.sandbox.activeDagState), sessionBDag, "activeDagState must remain untouched for session-B");
    assert.equal(h.getRenderBranchesCount(), 0, "renderBranchesDrawer must not run for background session");
    assert.deepEqual(toPlain(h.sandbox.chatHistory), sessionBHistory, "chatHistory must remain untouched for session-B");
    assert.ok(h.getSyncSendButtonCount() >= 1);
  });

  // 2. Active-session done event still updates activeDagState, branches drawer, and chatHistory
  await runTest("active-session compare done updates activeDagState, branches drawer, and chatHistory", async () => {
    const donePayload = {
      result: {
        response: "Active answer",
        assistant_turn_id: "turn-active-1",
        topic_routing: {
          topic_id: "topic-active",
          branches: [{ id: "branch-active" }],
        },
        dag_active_path: [
          { role: "user", content: "Hello" },
          { role: "assistant", content: "Active answer" },
        ],
      },
    };

    const h = createHarness({
      activeSessionId: "session-A",
      fetchImpl: async () =>
        makeSseResponse([`event: done\ndata: ${JSON.stringify(donePayload)}\n\n`]),
    });

    const cardEl = makeCompareCard("card-active", "session-A", ["model-a"]);
    h.activeChatJobs.set("task-active", {
      taskId: "task-active",
      targetSessionId: "session-A",
      abortController: new AbortController(),
      streamText: "",
      streamOffset: 0,
    });

    await h.sandbox.streamCompareColumnJob("task-active", cardEl, 0);

    assert.equal(h.activeChatJobs.has("task-active"), false);
    assert.equal(h.syncLocalCalls.length, 1);
    assert.equal(h.sandbox.activeDagState.sessionId, "session-A");
    assert.equal(h.sandbox.activeDagState.activeTopicId, "topic-active");
    assert.deepEqual(toPlain(h.sandbox.activeDagState.branches), [{ id: "branch-active" }]);
    assert.equal(h.getRenderBranchesCount(), 1);
    assert.deepEqual(toPlain(h.sandbox.chatHistory), [
      { role: "user", content: "Hello" },
      { role: "assistant", content: "Active answer" },
    ]);
  });

  // 3. Premature EOF removes task from activeChatJobs and transitions column to error
  await runTest("premature SSE EOF cleans up activeChatJobs and marks column as error", async () => {
    const h = createHarness({
      activeSessionId: "session-A",
      fetchImpl: async () =>
        makeSseResponse([`event: token\ndata: ${JSON.stringify({ delta: "partial " })}\n\n`]),
    });

    const cardEl = makeCompareCard("card-eof", "session-A", ["model-a"]);
    h.activeChatJobs.set("task-eof", {
      taskId: "task-eof",
      targetSessionId: "session-A",
      abortController: new AbortController(),
      streamText: "",
      streamOffset: 0,
    });

    await h.sandbox.streamCompareColumnJob("task-eof", cardEl, 0);

    assert.equal(h.activeChatJobs.has("task-eof"), false, "EOF must delete leaked task from activeChatJobs");
    assert.equal(cardEl._compareState.columns[0].status, "error");
    assert.ok(cardEl._compareState.columns[0].error.length > 0, "EOF error message must be populated");
    assert.equal(cardEl._compareState.columns[0].text, "partial ");
    assert.equal(h.uiStateCalls[h.uiStateCalls.length - 1].status, "error");
    assert.ok(h.getSyncSendButtonCount() >= 1);
  });

  // 4. Aborted stream closing at EOF marks column as aborted rather than error
  await runTest("SSE EOF after abortController.abort() marks column as aborted and cleans up job", async () => {
    const abortController = new AbortController();
    const h = createHarness({
      activeSessionId: "session-A",
      fetchImpl: async () => {
        abortController.abort();
        return makeSseResponse([]);
      },
    });

    const cardEl = makeCompareCard("card-abort", "session-A", ["model-a"]);
    h.activeChatJobs.set("task-abort", {
      taskId: "task-abort",
      targetSessionId: "session-A",
      abortController,
      streamText: "",
      streamOffset: 0,
    });

    await h.sandbox.streamCompareColumnJob("task-abort", cardEl, 0);

    assert.equal(h.activeChatJobs.has("task-abort"), false);
    assert.equal(cardEl._compareState.columns[0].status, "aborted");
    assert.equal(h.uiStateCalls[h.uiStateCalls.length - 1].status, "aborted");
    assert.ok(h.getSyncSendButtonCount() >= 1);
  });

  // 5. Final SSE block without trailing blank line is flushed on EOF before !finished check
  await runTest("final SSE done event without trailing blank line is flushed on EOF", async () => {
    const donePayload = {
      result: {
        response: "Flushed final response",
        assistant_turn_id: "turn-flush-1",
      },
    };
    const h = createHarness({
      activeSessionId: "session-A",
      fetchImpl: async () =>
        makeSseResponse([`event: done\ndata: ${JSON.stringify(donePayload)}`]),
    });

    const cardEl = makeCompareCard("card-flush", "session-A", ["model-a"]);
    h.activeChatJobs.set("task-flush", {
      taskId: "task-flush",
      targetSessionId: "session-A",
      abortController: new AbortController(),
      streamText: "",
      streamOffset: 0,
    });

    await h.sandbox.streamCompareColumnJob("task-flush", cardEl, 0);

    assert.equal(h.activeChatJobs.has("task-flush"), false);
    assert.equal(cardEl._compareState.columns[0].status, "completed");
    assert.equal(cardEl._compareState.columns[0].text, "Flushed final response");
  });

  // 6. Compare submit payload includes response_format, preset_id, and preset overrides
  await runTest("dispatchCompareChatRequest sends response_format, preset_id, and preset parameter overrides", async () => {
    const responseFormat = {
      type: "json_schema",
      json_schema: { name: "summary", schema: { type: "object" } },
    };
    const h = createHarness({
      activeSessionId: "session-A",
      activePresetId: "preset-coder",
      presetObj: {
        id: "preset-coder",
        temperature: 0.15,
        top_p: 0.8,
        max_tokens: 2048,
      },
      inferenceParams: {
        temperature: 0.3, // default -> should inherit preset 0.15
        top_p: 0.9,       // default -> should inherit preset 0.8
        max_tokens: null, // default -> should inherit preset 2048
        num_ctx: 8192,
        custom_system_prompt: "Be concise.",
        response_format: responseFormat,
      },
      fetchImpl: async (url) => {
        if (url.endsWith("/api/chat/submit")) {
          return {
            ok: true,
            status: 200,
            async json() {
              return {
                success: true,
                compare_group_id: "grp-99",
                user_turn_id: "u-99",
                topic_id: "t-99",
                tasks: [
                  { task_id: "t-1", queued: false },
                  { task_id: "t-2", queued: false },
                ],
              };
            },
          };
        }
        return makeSseResponse([
          `event: done\ndata: ${JSON.stringify({ result: { response: "ok", assistant_turn_id: "a-1" } })}\n\n`,
        ]);
      },
    });

    await h.sandbox.dispatchCompareChatRequest("Write JSON", [], null);

    const submitCall = h.fetchCalls.find((c) => c.url.endsWith("/api/chat/submit"));
    assert.ok(submitCall, "must POST to /api/chat/submit");
    const sent = JSON.parse(submitCall.init.body);
    assert.deepEqual(sent.response_format, responseFormat);
    assert.equal(sent.preset_id, "preset-coder");
    assert.equal(sent.temperature, 0.15);
    assert.equal(sent.top_p, 0.8);
    assert.equal(sent.max_tokens, 2048);
    assert.deepEqual(sent.models, ["model-a", "model-b"]);
  });

  // 7. Explicit non-default session params are preserved over preset defaults
  await runTest("dispatchCompareChatRequest preserves explicit non-default session params over preset overrides", async () => {
    const h = createHarness({
      activeSessionId: "session-A",
      activePresetId: "preset-coder",
      presetObj: {
        id: "preset-coder",
        temperature: 0.15,
        top_p: 0.8,
        max_tokens: 2048,
      },
      inferenceParams: {
        temperature: 0.7, // non-default -> keep 0.7
        top_p: 0.95,      // non-default -> keep 0.95
        max_tokens: 512,  // non-default -> keep 512
        response_format: { type: "json_object" },
      },
      fetchImpl: async (url) => {
        if (url.endsWith("/api/chat/submit")) {
          return {
            ok: true,
            status: 200,
            async json() {
              return { success: false, error: "stop after payload inspect" };
            },
          };
        }
        throw new Error(`Unexpected URL: ${url}`);
      },
    });

    await h.sandbox.dispatchCompareChatRequest("Hello", [], null);

    const submitCall = h.fetchCalls.find((c) => c.url.endsWith("/api/chat/submit"));
    assert.ok(submitCall);
    const sent = JSON.parse(submitCall.init.body);
    assert.equal(sent.preset_id, "preset-coder");
    assert.equal(sent.temperature, 0.7);
    assert.equal(sent.top_p, 0.95);
    assert.equal(sent.max_tokens, 512);
    assert.deepEqual(sent.response_format, { type: "json_object" });
  });

  // 8. Structured output validation blocks compare submit before creating card or posting
  await runTest("dispatchCompareChatRequest aborts before card creation and fetch when structured output is invalid", async () => {
    let guardCalled = 0;
    const h = createHarness({
      activeSessionId: "session-A",
      ensureStructuredOutputValidBeforeSend() {
        guardCalled += 1;
        return { ok: false, error: "Invalid JSON Schema" };
      },
      fetchImpl: async () => {
        throw new Error("fetch must not be called when structured output is invalid");
      },
    });

    await h.sandbox.dispatchCompareChatRequest("Hello", [], null);

    assert.equal(guardCalled, 1);
    assert.equal(h.fetchCalls.length, 0, "must not POST when structured output validation fails");
    assert.equal(h.appendedCards.length, 0, "must not append orphaned compare card on validation failure");
    assert.equal(h.getSyncSendButtonCount(), 1);
    assert.equal(h.getRenderSidebarCount(), 1);
  });

  console.log("ALL COMPARE STREAM TESTS PASSED");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
