import { readAllUiModulesSource } from "./_ui_module_loader.mjs";
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..");
const APP_JS_PATH = path.join(REPO_ROOT, "desktop", "ui", "app.js");

const APP_JS_SOURCE = readAllUiModulesSource();

/**
 * Extracts a top-level function declaration by exact signature prefix using brace matching.
 */
function extractFunctionSource(source, signaturePrefix) {
  const start = source.indexOf(signaturePrefix);
  assert.notEqual(start, -1, `Could not locate '${signaturePrefix}' in desktop/ui/app.js`);
  const braceStart = source.indexOf("{", start);
  assert.notEqual(braceStart, -1, `Could not locate opening brace for '${signaturePrefix}'`);

  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let inLineComment = false;
  let inBlockComment = false;
  let escaped = false;

  for (let i = braceStart; i < source.length; i++) {
    const ch = source[i];
    const next = source[i + 1];

    if (inLineComment) {
      if (ch === "\n") inLineComment = false;
      continue;
    }
    if (inBlockComment) {
      if (ch === "*" && next === "/") {
        inBlockComment = false;
        i++;
      }
      continue;
    }
    if (inSingle) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === "'") {
        inSingle = false;
      }
      continue;
    }
    if (inDouble) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inDouble = false;
      }
      continue;
    }
    if (inTemplate) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === "`") {
        inTemplate = false;
      }
      continue;
    }

    if (ch === "/" && next === "/") {
      inLineComment = true;
      i++;
      continue;
    }
    if (ch === "/" && next === "*") {
      inBlockComment = true;
      i++;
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
      depth++;
    } else if (ch === "}") {
      depth--;
      if (depth === 0) {
        return source.slice(start, i + 1);
      }
    }
  }
  throw new Error(`Unterminated function body for '${signaturePrefix}'`);
}

const EXTRACTED_CODE = [
  extractFunctionSource(APP_JS_SOURCE, "function sanitizeImportSessionId("),
  extractFunctionSource(APP_JS_SOURCE, "function allocateClientUniqueSessionId("),
  extractFunctionSource(APP_JS_SOURCE, "async function commitChatImport("),
].join("\n\n");

function makeImportItem({
  id,
  title,
  isDuplicate = false,
  selected = true,
  updatedAt = "2026-01-01T00:00:00.000Z",
}) {
  return {
    id,
    title,
    isDuplicate,
    selected,
    createdAt: updatedAt,
    updatedAt,
    pinned: false,
    titleEdited: false,
    messages: [{ role: "user", content: `Hello from ${title}` }],
    rawPayload: {
      id,
      title,
      messages: [{ role: "user", content: `Hello from ${title}` }],
    },
  };
}

function createCommitHarness({
  items,
  conflictMode = "skip",
  skippedInvalidCount = 0,
  existingSessions = [],
  activeSessionId = null,
  fetchImpl,
}) {
  const persistedBatches = [];
  const toasts = [];
  const switchedIds = [];
  const hydratedIds = [];
  const loadedSessions = [];
  let sidebarRenderCount = 0;
  let modalRenderCount = 0;
  let modalClosedCount = 0;

  const chatImportState = {
    isCommitting: false,
    conflictMode,
    formatKey: "hugur_v1",
    items,
    skippedInvalidCount,
    errorMessage: "",
  };

  const chatSessions = existingSessions.map((s) => ({ ...s }));

  const sandbox = {
    API_BASE: "http://127.0.0.1:8765",
    chatImportState,
    chatSessions,
    activeSessionId,
    console: { debug() {}, warn() {}, error() {} },
    Date,
    Map,
    Set,
    Array,
    JSON,
    Math,
    String,
    fetch: fetchImpl,
    ensureChatHistoryReady: async () => {},
    renderChatImportModal: () => {
      modalRenderCount++;
    },
    renderChatHistorySidebar: () => {
      sidebarRenderCount++;
    },
    closeChatImportModal: () => {
      modalClosedCount++;
      chatImportState.isCommitting = false;
    },
    chatHistoryStore: {
      importSessions: async (sessions) => {
        persistedBatches.push(Array.from(sessions, (s) => ({ ...s })));
      },
    },
    loadSessionMessages: (ses) => {
      loadedSessions.push(ses);
    },
    switchChatSession: async (id) => {
      switchedIds.push(id);
      sandbox.activeSessionId = id;
    },
    fetchAndHydrateSessionDag: async (id) => {
      hydratedIds.push(id);
    },
    showToast: (message, level) => {
      toasts.push({ message, level });
    },
  };

  vm.runInNewContext(EXTRACTED_CODE, sandbox, {
    filename: "desktop/ui/app.js#commitChatImport",
  });

  return {
    commitChatImport: sandbox.commitChatImport,
    chatImportState,
    chatSessions,
    persistedBatches,
    toasts,
    switchedIds,
    hydratedIds,
    loadedSessions,
    get sidebarRenderCount() {
      return sidebarRenderCount;
    },
    get modalRenderCount() {
      return modalRenderCount;
    },
    get modalClosedCount() {
      return modalClosedCount;
    },
  };
}

describe("commitChatImport original_id mapping and skipped/failed filtering", () => {
  it("3-session skip batch: backend-skipped ses_A does not shift IDs or overwrite ses_B", async () => {
    const h = createCommitHarness({
      conflictMode: "skip",
      existingSessions: [
        {
          id: "ses_existing",
          title: "Pre-existing Chat",
          updatedAt: "2026-01-01T00:00:00.000Z",
        },
      ],
      items: [
        makeImportItem({ id: "ses_A", title: "Dup A", updatedAt: "2026-01-02T00:00:00.000Z" }),
        makeImportItem({ id: "ses_B", title: "New B", updatedAt: "2026-01-03T00:00:00.000Z" }),
        makeImportItem({ id: "ses_C", title: "New C", updatedAt: "2026-01-04T00:00:00.000Z" }),
      ],
      fetchImpl: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          conflict_mode: "skip",
          imported: [
            { original_id: "ses_B", id: "ses_B", title: "New B" },
            { original_id: "ses_C", id: "ses_C", title: "New C" },
          ],
          skipped: [{ id: "ses_A", reason: "duplicate_skipped" }],
          errors: [],
        }),
      }),
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 1);
    assert.deepEqual(
      h.persistedBatches[0].map((s) => ({ id: s.id, title: s.title })),
      [
        { id: "ses_B", title: "New B" },
        { id: "ses_C", title: "New C" },
      ]
    );
    assert.equal(
      h.chatSessions.find((s) => s.id === "ses_A"),
      undefined,
      "backend-skipped ses_A must not be added to chatSessions"
    );
    assert.equal(h.chatSessions.find((s) => s.id === "ses_B")?.title, "New B");
    assert.equal(h.chatSessions.find((s) => s.id === "ses_C")?.title, "New C");
    assert.deepEqual(h.switchedIds, ["ses_B"]);
    assert.deepEqual(h.hydratedIds, ["ses_B"]);
    assert.equal(h.toasts.length, 1);
    assert.equal(h.toasts[0].message, "Imported 2 chats (1 skipped)");
  });

  it("3-session batch with skipped duplicate, rejected item, and keep_both rename persists only accepted renamed session", async () => {
    const h = createCommitHarness({
      conflictMode: "keep_both",
      items: [
        makeImportItem({ id: "ses_skip", title: "Skipped Dup" }),
        makeImportItem({ id: "ses_err", title: "Rejected Secret Chat" }),
        makeImportItem({ id: "ses_rename", title: "Renamed Chat" }),
      ],
      fetchImpl: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          conflict_mode: "keep_both",
          imported: [
            { original_id: "ses_rename", id: "ses_rename_copy_1", title: "Renamed Chat" },
          ],
          skipped: [{ id: "ses_skip", reason: "duplicate_skipped" }],
          errors: [{ id: "ses_err", error: "Secret detected" }],
        }),
      }),
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 1);
    assert.deepEqual(
      h.persistedBatches[0].map((s) => ({ id: s.id, title: s.title })),
      [{ id: "ses_rename_copy_1", title: "Renamed Chat" }]
    );
    assert.deepEqual(
      h.chatSessions.map((s) => s.id),
      ["ses_rename_copy_1"]
    );
    assert.deepEqual(h.switchedIds, ["ses_rename_copy_1"]);
    assert.deepEqual(h.hydratedIds, ["ses_rename_copy_1"]);
    assert.equal(
      h.toasts[0].message,
      "Imported 1 chat (1 skipped) · 1 backend warnings"
    );
  });

  it("duplicate original_id entries in one batch resolve in order via per-key queue", async () => {
    const h = createCommitHarness({
      conflictMode: "keep_both",
      items: [
        makeImportItem({ id: "ses_dup", title: "First Copy", updatedAt: "2026-01-01T00:00:00.000Z" }),
        makeImportItem({ id: "ses_dup", title: "Second Copy", updatedAt: "2026-01-02T00:00:00.000Z" }),
      ],
      fetchImpl: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          conflict_mode: "keep_both",
          imported: [
            { original_id: "ses_dup", id: "ses_dup", title: "First Copy" },
            { original_id: "ses_dup", id: "ses_dup_copy_1", title: "Second Copy" },
          ],
          skipped: [],
          errors: [],
        }),
      }),
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 1);
    assert.deepEqual(
      h.persistedBatches[0].map((s) => ({ id: s.id, title: s.title })),
      [
        { id: "ses_dup", title: "First Copy" },
        { id: "ses_dup_copy_1", title: "Second Copy" },
      ]
    );
  });

  it("falls back to rec.id when older bridge responses omit original_id", async () => {
    const h = createCommitHarness({
      conflictMode: "skip",
      items: [
        makeImportItem({ id: "ses_legacy_1", title: "Legacy One" }),
        makeImportItem({ id: "ses_legacy_2", title: "Legacy Two" }),
      ],
      fetchImpl: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          imported: [{ id: "ses_legacy_2", title: "Legacy Two" }],
          skipped: [{ id: "ses_legacy_1", reason: "duplicate_skipped" }],
          errors: [],
        }),
      }),
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 1);
    assert.deepEqual(
      h.persistedBatches[0].map((s) => ({ id: s.id, title: s.title })),
      [{ id: "ses_legacy_2", title: "Legacy Two" }]
    );
  });

  it("all-skipped batch (HTTP 200) skips IndexedDB write and session switching while reporting skipped count", async () => {
    const h = createCommitHarness({
      conflictMode: "skip",
      items: [
        makeImportItem({ id: "ses_1", title: "Dup 1" }),
        makeImportItem({ id: "ses_2", title: "Dup 2" }),
      ],
      fetchImpl: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          conflict_mode: "skip",
          imported: [],
          skipped: [
            { id: "ses_1", reason: "duplicate_skipped" },
            { id: "ses_2", reason: "duplicate_skipped" },
          ],
          errors: [],
        }),
      }),
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 0);
    assert.equal(h.chatSessions.length, 0);
    assert.equal(h.switchedIds.length, 0);
    assert.equal(h.hydratedIds.length, 0);
    assert.equal(h.sidebarRenderCount, 0);
    assert.equal(h.modalClosedCount, 1);
    assert.equal(h.toasts[0].message, "Imported 0 chats (2 skipped)");
  });

  it("all-rejected batch (HTTP 400 structured response without data.error) does not fall back to IndexedDB", async () => {
    const h = createCommitHarness({
      conflictMode: "skip",
      items: [
        makeImportItem({ id: "ses_skip", title: "Dup" }),
        makeImportItem({ id: "ses_bad_1", title: "Bad 1" }),
        makeImportItem({ id: "ses_bad_2", title: "Bad 2" }),
      ],
      fetchImpl: async () => ({
        ok: false,
        status: 400,
        json: async () => ({
          success: false,
          conflict_mode: "skip",
          imported: [],
          skipped: [{ id: "ses_skip", reason: "duplicate_skipped" }],
          errors: [
            { id: "ses_bad_1", error: "Secret detected" },
            { id: "ses_bad_2", error: "Secret detected" },
          ],
          imported_count: 0,
          skipped_count: 1,
          error_count: 2,
        }),
      }),
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 0);
    assert.equal(h.chatSessions.length, 0);
    assert.equal(h.switchedIds.length, 0);
    assert.equal(h.hydratedIds.length, 0);
    assert.equal(h.modalClosedCount, 1);
    assert.equal(
      h.toasts[0].message,
      "Imported 0 chats (1 skipped) · 2 backend warnings"
    );
  });

  it("overwrite import preserves existing replacement behavior for active session", async () => {
    const h = createCommitHarness({
      conflictMode: "overwrite",
      activeSessionId: "ses_existing",
      existingSessions: [
        {
          id: "ses_existing",
          title: "Old Title",
          updatedAt: "2026-01-01T00:00:00.000Z",
        },
      ],
      items: [
        makeImportItem({
          id: "ses_existing",
          title: "Updated Title",
          isDuplicate: true,
          updatedAt: "2026-01-05T00:00:00.000Z",
        }),
      ],
      fetchImpl: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          conflict_mode: "overwrite",
          imported: [
            { original_id: "ses_existing", id: "ses_existing", title: "Updated Title" },
          ],
          skipped: [],
          errors: [],
        }),
      }),
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 1);
    assert.equal(h.chatSessions.length, 1);
    assert.equal(h.chatSessions[0].title, "Updated Title");
    assert.equal(h.loadedSessions.length, 1);
    assert.equal(h.loadedSessions[0].title, "Updated Title");
    assert.equal(h.switchedIds.length, 0);
    assert.deepEqual(h.hydratedIds, ["ses_existing"]);
    assert.equal(h.toasts[0].message, "Imported 1 chat");
  });

  it("offline fallback persists all prepared entries to IndexedDB when bridge sync fails", async () => {
    const h = createCommitHarness({
      conflictMode: "skip",
      items: [
        makeImportItem({ id: "ses_off_1", title: "Offline 1", updatedAt: "2026-01-02T00:00:00.000Z" }),
        makeImportItem({ id: "ses_off_2", title: "Offline 2", updatedAt: "2026-01-03T00:00:00.000Z" }),
      ],
      fetchImpl: async () => {
        throw new Error("ECONNREFUSED");
      },
    });

    await h.commitChatImport();

    assert.equal(h.persistedBatches.length, 1);
    assert.deepEqual(
      h.persistedBatches[0].map((s) => ({ id: s.id, title: s.title })),
      [
        { id: "ses_off_1", title: "Offline 1" },
        { id: "ses_off_2", title: "Offline 2" },
      ]
    );
    assert.deepEqual(
      h.chatSessions.map((s) => s.id),
      ["ses_off_2", "ses_off_1"]
    );
    assert.deepEqual(h.switchedIds, ["ses_off_1"]);
    assert.equal(h.hydratedIds.length, 0);
    assert.equal(h.toasts[0].message, "Imported 2 chats (local IndexedDB only)");
  });
});
