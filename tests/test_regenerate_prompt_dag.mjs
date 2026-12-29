import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const chatDag = require("../desktop/ui/assets/modules/chat_dag.js");
const { createMockElement: _createDomMockElement } = require("../tools/dom_mock_helper.js");

function createMockElement(opts = {}) {
  return createTestElement(opts);
}

function createTestElement({ id = "", attrs = {}, dataset = {} } = {}) {
  const el = _createDomMockElement("div", { id, attrs });
  for (const [k, v] of Object.entries(dataset)) {
    el.dataset[k] = v;
  }
  return el;
}

/**
 * Isolated harness loading real hasPersistedBackendDagContext, dispatchChatRequest,
 * and regeneratePrompt from desktop/ui/assets/modules/chat_dag.js.
 */
function createRegenerateHarness({
  activeSessionId = "sess-1",
  sessions = [],
  activeDagState = { sessionId: null, activeTopicId: null, branches: [], activePath: [] },
  elementsById = {},
  assistantElements = [],
  lastSentPrompt = "",
} = {}) {
  const submittedRequests = [];
  const toasts = [];
  const resetCalls = [];
  const placeholderCalls = [];

  const mockDocument = {
    getElementById(id) {
      return elementsById[id] || null;
    },
  };

  const mockMessagesList = {
    querySelector(selector) {
      const m = selector.match(/data-session-msg-id="([^"]+)"/);
      if (m) {
        return assistantElements.find((el) => el.dataset?.sessionMsgId === m[1]) || null;
      }
      return null;
    },
    querySelectorAll() {
      return assistantElements;
    },
  };

  let msgIdCounter = 1;
  const host = {
    console,
    API_BASE: "http://127.0.0.1:8765",
    MAX_FALLBACK_CHAT_HISTORY_MESSAGES: 20,
    DEFAULT_CHAT_INFERENCE_PARAMS: { temperature: 0.3, top_p: 0.9, max_tokens: null },
    activeSessionId,
    activeModel: "test-model",
    activeProjectPath: "",
    activeRagCollectionIds: [],
    activePresetId: "",
    activeChatJobs: new Map(),
    chatSessions: sessions,
    chatHistory: [],
    activeDagState,
    lastSentPrompt,
    toggleTeamMode: { checked: false },
    chatInput: null,
    document: mockDocument,
    messagesList: mockMessagesList,
    localStorage: {
      getItem() {
        return null;
      },
    },
    isSessionGenerating() {
      return false;
    },
    showToast(msg, level) {
      toasts.push({ msg, level });
    },
    ensureMessageId(record) {
      if (!record.id) record.id = `msg-rec-${msgIdCounter++}`;
      return record.id;
    },
    buildCleanHistoryFromMessages(messages, cutoff) {
      return messages.slice(0, cutoff).map((m) => ({
        role: m.role,
        content: m.text || "",
      }));
    },
    resetAssistantBubbleToLoading(botMsgId, isTeam) {
      resetCalls.push({ botMsgId, isTeam });
    },
    appendAssistantPlaceholder(botMsgId, isTeam) {
      placeholderCalls.push({ botMsgId, isTeam });
    },
    abortPendingFollowupRequest() {},
    clearFollowupGhostText() {},
    clearRenderedFollowupChips() {},
    syncSendButtonForActiveSession() {},
    renderChatHistorySidebar() {},
    refreshMemoryOptimizerPill() {},
    getActiveSessionInferenceParams() {
      return {
        temperature: 0.3,
        top_p: 0.9,
        max_tokens: null,
        num_ctx: null,
        custom_system_prompt: "",
        response_format: null,
      };
    },
    ensureStructuredOutputValidBeforeSend() {
      return { ok: true };
    },
    async streamChatJobUntilComplete() {},
    async fetch(url, init = {}) {
      const payload = init.body ? JSON.parse(init.body) : null;
      submittedRequests.push({ url, payload });
      return {
        ok: true,
        status: 200,
        async json() {
          return { success: true, task_id: `task-${submittedRequests.length}` };
        },
      };
    },
  };

  async function flushMicrotasks(rounds = 8) {
    for (let i = 0; i < rounds; i++) {
      await Promise.resolve();
    }
  }

  return {
    regeneratePrompt: (promptOrTarget, targetOpts) => chatDag.regeneratePrompt(promptOrTarget, targetOpts, host),
    dispatchChatRequest: (promptToSend, botMsgId, sentAttachments, userMsgRecord, isTeam, options) =>
      chatDag.dispatchChatRequest(promptToSend, botMsgId, sentAttachments, userMsgRecord, isTeam, options, host),
    hasPersistedBackendDagContext: (targetSessionId, dagOptions) =>
      chatDag.hasPersistedBackendDagContext(targetSessionId, dagOptions, host),
    submittedRequests,
    toasts,
    resetCalls,
    placeholderCalls,
    flushMicrotasks,
  };
}

describe("regeneratePrompt DAG branching flags", () => {
  it("resolves parentTurnId from botMsgEl data-parent-turn-id and topicId from activeDagState", async () => {
    const botEl = createMockElement({
      id: "bot-1",
      attrs: { "data-parent-turn-id": "turn_u1", "data-turn-id": "turn_a1" },
      dataset: { sessionMsgId: "m-a1" },
    });
    const userRec = { id: "m-u1", role: "user", text: "Explain DAG branching" };
    const assistantRec = { id: "m-a1", role: "assistant", text: "Old answer", userPrompt: "Explain DAG branching" };

    const h = createRegenerateHarness({
      activeSessionId: "sess-dag",
      sessions: [{ id: "sess-dag", messages: [userRec, assistantRec] }],
      activeDagState: {
        sessionId: "sess-dag",
        activeTopicId: "topic_main",
        branches: [{ topic_id: "topic_main" }],
        activePath: [
          { turn_id: "turn_u1", role: "user", content: "Explain DAG branching", topic_id: "topic_main" },
          { turn_id: "turn_a1", parent_turn_id: "turn_u1", role: "assistant", content: "Old answer", topic_id: "topic_main" },
        ],
      },
      elementsById: { "bot-1": botEl },
      assistantElements: [botEl],
    });

    h.regeneratePrompt("Explain DAG branching", {
      botMsgId: "bot-1",
      sessionMsgRef: assistantRec,
      sessionMsgId: "m-a1",
    });
    await h.flushMicrotasks();

    assert.equal(h.submittedRequests.length, 1);
    const { url, payload } = h.submittedRequests[0];
    assert.equal(url, "http://127.0.0.1:8765/api/chat/submit");
    assert.equal(payload.regenerate, true);
    assert.equal(payload.parent_turn_id, "turn_u1");
    assert.equal(payload.topic_id, "topic_main");
    assert.equal("history" in payload, false, "persisted DAG context should omit fallback client history");
  });

  it("resolves parentTurnId and topicId from targetRecord and userRecord when DOM attributes are absent", async () => {
    const botEl = createMockElement({
      id: "bot-2",
      dataset: { sessionMsgId: "m-a2" },
    });
    const userRec = { id: "m-u2", role: "user", text: "Generate image", turn_id: "turn_u2", topic_id: "topic_img" };
    const assistantRec = { id: "m-a2", role: "assistant", text: "Image v1", parent_turn_id: "turn_u2" };

    const h = createRegenerateHarness({
      activeSessionId: "sess-2",
      sessions: [{ id: "sess-2", messages: [userRec, assistantRec] }],
      activeDagState: { sessionId: "other-session", activeTopicId: "topic_wrong", branches: [], activePath: [] },
      elementsById: { "bot-2": botEl },
      assistantElements: [botEl],
    });

    h.regeneratePrompt("/image a cat", {
      botMsgId: "bot-2",
      sessionMsgRef: assistantRec,
      sessionMsgId: "m-a2",
    });
    await h.flushMicrotasks();

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal(payload.regenerate, true);
    assert.equal(payload.parent_turn_id, "turn_u2");
    assert.equal(payload.topic_id, "topic_img", "should use userRecord.topic_id and not leak mismatched activeDagState");
  });

  it("falls back to activeDagState.activePath when DOM and session records lack parent_turn_id", async () => {
    const botEl = createMockElement({
      id: "bot-3",
      attrs: { "data-turn-id": "turn_a3" },
      dataset: { sessionMsgId: "m-a3" },
    });
    const userRec = { id: "m-u3", role: "user", text: "Retry team sprint" };
    const assistantRec = { id: "m-a3", role: "assistant", text: "Partial sprint", is_team: true };

    const h = createRegenerateHarness({
      activeSessionId: "sess-3",
      sessions: [{ id: "sess-3", messages: [userRec, assistantRec] }],
      activeDagState: {
        sessionId: "sess-3",
        activeTopicId: "topic_team",
        branches: [{ topic_id: "topic_team" }],
        activePath: [
          { turn_id: "turn_u3", role: "user", content: "Retry team sprint", topic_id: "topic_team" },
          { turn_id: "turn_a3", parent_turn_id: "turn_u3", role: "assistant", content: "Partial sprint", topic_id: "topic_team" },
        ],
      },
      elementsById: { "bot-3": botEl },
      assistantElements: [botEl],
    });

    h.regeneratePrompt("Retry team sprint", {
      botMsgId: "bot-3",
      sessionMsgRef: assistantRec,
      sessionMsgId: "m-a3",
      isTeam: true,
    });
    await h.flushMicrotasks();

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal(payload.regenerate, true);
    assert.equal(payload.parent_turn_id, "turn_u3");
    assert.equal(payload.topic_id, "topic_team");
    assert.equal(payload.is_team_mode, true);
  });

  it("falls back to activeDagState.activePath by prompt content when turn_id is also absent", async () => {
    const botEl = createMockElement({
      id: "bot-3b",
      dataset: { sessionMsgId: "m-a3b" },
    });
    const userRec = { id: "m-u3b", role: "user", text: "Enable PC control and click submit" };
    const assistantRec = { id: "m-a3b", role: "assistant", text: "PC control disabled" };

    const h = createRegenerateHarness({
      activeSessionId: "sess-3b",
      sessions: [{ id: "sess-3b", messages: [userRec, assistantRec] }],
      activeDagState: {
        sessionId: "sess-3b",
        activeTopicId: "topic_pc",
        branches: [{ topic_id: "topic_pc" }],
        activePath: [
          { turn_id: "turn_u3b", role: "user", content: "Enable PC control and click submit", topic_id: "topic_pc" },
          { turn_id: "turn_a3b", parent_turn_id: "turn_u3b", role: "assistant", content: "PC control disabled", topic_id: "topic_pc" },
        ],
      },
      elementsById: { "bot-3b": botEl },
      assistantElements: [botEl],
    });

    h.regeneratePrompt("Enable PC control and click submit", {
      botMsgId: "bot-3b",
      sessionMsgRef: assistantRec,
      sessionMsgId: "m-a3b",
    });
    await h.flushMicrotasks();

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal(payload.regenerate, true);
    assert.equal(payload.parent_turn_id, "turn_u3b");
    assert.equal(payload.topic_id, "topic_pc");
  });

  it("respects explicit opts.parentTurnId and opts.topicId over DOM and record values", async () => {
    const botEl = createMockElement({
      id: "bot-4",
      attrs: { "data-parent-turn-id": "turn_dom" },
      dataset: { sessionMsgId: "m-a4" },
    });
    const userRec = { id: "m-u4", role: "user", text: "Prompt", turn_id: "turn_rec", topic_id: "topic_rec" };
    const assistantRec = { id: "m-a4", role: "assistant", text: "Resp", parent_turn_id: "turn_rec", topic_id: "topic_rec" };

    const h = createRegenerateHarness({
      activeSessionId: "sess-4",
      sessions: [{ id: "sess-4", messages: [userRec, assistantRec] }],
      elementsById: { "bot-4": botEl },
      assistantElements: [botEl],
    });

    h.regeneratePrompt("Prompt", {
      botMsgId: "bot-4",
      sessionMsgRef: assistantRec,
      parentTurnId: "turn_explicit",
      topicId: "topic_explicit",
    });
    await h.flushMicrotasks();

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal(payload.regenerate, true);
    assert.equal(payload.parent_turn_id, "turn_explicit");
    assert.equal(payload.topic_id, "topic_explicit");
  });

  it("omits parent_turn_id and preserves fallback history for legacy messages or failed first turns", async () => {
    const botEl = createMockElement({
      id: "bot-legacy",
      dataset: { sessionMsgId: "m-err" },
    });
    const priorUser = { id: "m-u0", role: "user", text: "Earlier question" };
    const priorAssistant = { id: "m-a0", role: "assistant", text: "Earlier answer" };
    const userRec = { id: "m-u1", role: "user", text: "Failed prompt" };
    const errRec = { id: "m-err", role: "assistant", text: "Error: timeout", userPrompt: "Failed prompt" };

    const h = createRegenerateHarness({
      activeSessionId: "sess-legacy",
      sessions: [{ id: "sess-legacy", messages: [priorUser, priorAssistant, userRec, errRec] }],
      activeDagState: { sessionId: "sess-legacy", activeTopicId: null, branches: [], activePath: [] },
      elementsById: { "bot-legacy": botEl },
      assistantElements: [botEl],
    });

    h.regeneratePrompt("Failed prompt", {
      botMsgId: "bot-legacy",
      sessionMsgRef: errRec,
      sessionMsgId: "m-err",
    });
    await h.flushMicrotasks();

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal(payload.regenerate, true);
    assert.equal("parent_turn_id" in payload, false, "must not send parent_turn_id: null when no persisted user turn exists");
    assert.equal("topic_id" in payload, false, "must not send empty topic_id");
    assert.deepEqual(payload.history, [
      { role: "user", content: "Earlier question" },
      { role: "assistant", content: "Earlier answer" },
    ]);
  });

  it("does not bind a failed follow-up turn retry to an earlier persisted turn in activePath", async () => {
    const botEl = createMockElement({
      id: "bot-err-2",
      dataset: { sessionMsgId: "m-err-2" },
    });
    const u1 = { id: "m-u1", role: "user", text: "First prompt", turn_id: "turn_u1", topic_id: "topic_1" };
    const a1 = { id: "m-a1", role: "assistant", text: "First answer", turn_id: "turn_a1", parent_turn_id: "turn_u1", topic_id: "topic_1" };
    const u2 = { id: "m-u2", role: "user", text: "Second prompt that failed" };
    const a2Err = { id: "m-err-2", role: "assistant", text: "Error: rate limit", userPrompt: "Second prompt that failed" };

    const h = createRegenerateHarness({
      activeSessionId: "sess-followup-err",
      sessions: [{ id: "sess-followup-err", messages: [u1, a1, u2, a2Err] }],
      activeDagState: {
        sessionId: "sess-followup-err",
        activeTopicId: "topic_1",
        branches: [{ topic_id: "topic_1" }],
        activePath: [
          { turn_id: "turn_u1", role: "user", content: "First prompt", topic_id: "topic_1" },
          { turn_id: "turn_a1", parent_turn_id: "turn_u1", role: "assistant", content: "First answer", topic_id: "topic_1" },
        ],
      },
      elementsById: { "bot-err-2": botEl },
      assistantElements: [botEl],
    });

    h.regeneratePrompt("Second prompt that failed", {
      botMsgId: "bot-err-2",
      sessionMsgRef: a2Err,
      sessionMsgId: "m-err-2",
    });
    await h.flushMicrotasks();

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal(payload.regenerate, true);
    assert.equal("parent_turn_id" in payload, false, "failed unpersisted follow-up turn must not attach to turn_u1");
    assert.equal(payload.topic_id, "topic_1");
  });
});

describe("dispatchChatRequest regenerate and parent_turn_id behavior", () => {
  it("defensively maps isRegenerate: true to payload.regenerate while keeping parent_turn_id gated on hasExplicitParent", async () => {
    const h = createRegenerateHarness({
      activeSessionId: "sess-defensive",
      sessions: [{ id: "sess-defensive", messages: [] }],
    });

    await h.dispatchChatRequest("Retry me", "bot-def", [], null, false, {
      isRegenerate: true,
      targetSessionId: "sess-defensive",
      parentTurnId: "turn_ignored_without_explicit_flag",
    });

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal(payload.regenerate, true);
    assert.equal("parent_turn_id" in payload, false, "parent_turn_id must remain gated on dagOptions.hasExplicitParent");
  });

  it("keeps standard message submissions unchanged (no regenerate or parent_turn_id)", async () => {
    const h = createRegenerateHarness({
      activeSessionId: "sess-normal",
      sessions: [{ id: "sess-normal", messages: [] }],
    });

    await h.dispatchChatRequest("Hello world", "bot-normal", [], null, false, {});

    assert.equal(h.submittedRequests.length, 1);
    const { payload } = h.submittedRequests[0];
    assert.equal("regenerate" in payload, false);
    assert.equal("parent_turn_id" in payload, false);
  });
});
