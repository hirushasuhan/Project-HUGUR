// HUGUR Studio ES Module: settings/local_server.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

// ============================================================================
// Developer Tab · Local OpenAI-Compatible Loopback Server Controller
// ============================================================================

export const _devServerState = {
  running: false,
  host: "127.0.0.1",
  port: 1234,
  baseUrl: "http://127.0.0.1:1234/v1",
  requireAuth: true,
  apiKey: "",
  apiKeyMasked: "sk-hugur-••••••••",
  corsEnabled: false,
  autoStart: false,
  suggestedPort: null,
  snippetTab: "cursor",
  logFilter: "all",
  lastLogId: null,
  lastRenderedFilter: null,
  logRequestSeq: 0,
  logsPaused: false,
  pollTimer: null,
  selectedLogId: null,
  inspectorTab: "request",
  inspectorDetail: null,
  inspectorRequestSeq: 0,
  inspectorTriggerEl: null,
  statusError: null,
  logsError: null,
  rotateConfirmOpen: false,
};

export function _devDefaultModelName() {
  if (Array.isArray(availableModels) && availableModels.length > 0) {
    const first = availableModels.find((m) => m && m.name && m.model_type !== "image");
    if (first && first.name) return first.name;
  }
  return "qwen2.5-coder:7b";
}

export function _devBuildQuickConnectSnippet({ includeLiveKey = false } = {}) {
  const baseUrl = _devServerState.baseUrl || `http://127.0.0.1:${_devServerState.port}/v1`;
  const model = _devDefaultModelName();
  const keyValue = _devServerState.requireAuth
    ? (includeLiveKey ? _devServerState.apiKey : (_devServerState.apiKeyMasked || "sk-hugur-••••••••"))
    : "hugur-local";

  if (_devServerState.snippetTab === "continue") {
    return JSON.stringify(
      {
        models: [
          {
            title: "HUGUR Local",
            provider: "openai",
            model,
            apiBase: baseUrl,
            apiKey: keyValue,
          },
        ],
        embeddingsProvider: {
          provider: "openai",
          model: "nomic-embed-text",
          apiBase: baseUrl,
          apiKey: keyValue,
        },
      },
      null,
      2
    );
  }
  if (_devServerState.snippetTab === "curl") {
    const authLine = _devServerState.requireAuth
      ? `  -H "Authorization: Bearer ${keyValue}" \\\n`
      : "";
    return (
      `# Chat completions\n` +
      `curl ${baseUrl}/chat/completions \\\n` +
      authLine +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"model":"${model}","stream":true,"messages":[{"role":"user","content":"Hello"}]}'\n\n` +
      `# Responses API\n` +
      `curl ${baseUrl}/responses \\\n` +
      authLine +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"model":"${model}","stream":true,"input":"Hello"}'\n\n` +
      `# Embeddings\n` +
      `curl ${baseUrl}/embeddings \\\n` +
      authLine +
      `  -H "Content-Type: application/json" \\\n` +
      `  -d '{"model":"nomic-embed-text","input":"Hello from HUGUR"}'`
    );
  }
  if (_devServerState.snippetTab === "claude-code") {
    const anthropicBaseUrl = baseUrl.replace(/\/v1\/?$/, "");
    return (
      `export ANTHROPIC_BASE_URL="${anthropicBaseUrl}"\n` +
      `export ANTHROPIC_AUTH_TOKEN="${keyValue}"\n` +
      `claude --model ${model}`
    );
  }
  if (_devServerState.snippetTab === "codex") {
    return (
      `export OPENAI_BASE_URL="${baseUrl}"\n` +
      `export OPENAI_API_KEY="${keyValue}"\n` +
      `codex --model ${model}`
    );
  }
  return JSON.stringify(
    {
      "openai.apiBase": baseUrl,
      "openai.apiKey": keyValue,
      model,
    },
    null,
    2
  );
}

export function _devRenderQuickConnectSnippet() {
  const codeEl = document.getElementById("dev-quick-connect-code");
  const noteEl = document.getElementById("dev-quick-connect-note");
  const copySnippetBtn = document.getElementById("dev-copy-snippet-btn");
  if (codeEl) {
    codeEl.textContent = _devBuildQuickConnectSnippet({ includeLiveKey: false });
  }
  const missingLiveKey = Boolean(_devServerState.requireAuth && !_devServerState.apiKey);
  if (copySnippetBtn) {
    copySnippetBtn.disabled = missingLiveKey;
  }
  if (noteEl) {
    if (missingLiveKey) {
      noteEl.textContent = "Live API key unavailable. Reconnect to the local bridge before copying.";
      noteEl.classList.add("is-warning");
    } else if (_devServerState.requireAuth) {
      noteEl.textContent = "Key is masked on screen and included when copied.";
      noteEl.classList.remove("is-warning");
    } else {
      noteEl.textContent = "Authentication is disabled; snippet uses the local placeholder key.";
      noteEl.classList.remove("is-warning");
    }
  }
}

export function _devRenderBridgeErrorBanner() {
  const banner = document.getElementById("dev-bridge-error-banner");
  const msgEl = document.getElementById("dev-bridge-error-msg");
  if (!banner) return;
  const activeErr = _devServerState.statusError || _devServerState.logsError;
  if (activeErr) {
    banner.classList.remove("hidden");
    if (msgEl) {
      msgEl.textContent = "Could not reach the local server bridge. Status and logs may be out of date.";
    }
  } else {
    banner.classList.add("hidden");
  }
}

export function _devSetRotateConfirmVisible(visible, { restoreFocus = false } = {}) {
  const strip = document.getElementById("dev-rotate-confirm-strip");
  const rotateBtn = document.getElementById("dev-rotate-key-btn");
  const cancelBtn = document.getElementById("dev-rotate-cancel-btn");
  _devServerState.rotateConfirmOpen = Boolean(visible);
  if (strip) {
    strip.classList.toggle("hidden", !_devServerState.rotateConfirmOpen);
  }
  if (rotateBtn) {
    rotateBtn.setAttribute("aria-expanded", _devServerState.rotateConfirmOpen ? "true" : "false");
  }
  if (_devServerState.rotateConfirmOpen && cancelBtn) {
    cancelBtn.focus();
  } else if (!visible && restoreFocus && rotateBtn) {
    rotateBtn.focus();
  }
}

export function _devRenderPortConflict(errorMsg, suggestedPort) {
  const banner = document.getElementById("dev-port-conflict-banner");
  const msgEl = document.getElementById("dev-port-conflict-msg");
  const altBtn = document.getElementById("dev-use-alt-port-btn");
  if (!banner) return;
  if (errorMsg) {
    banner.classList.remove("hidden");
    if (msgEl) msgEl.textContent = errorMsg;
    if (altBtn) {
      if (suggestedPort) {
        altBtn.classList.remove("hidden");
        altBtn.textContent = `Use Port ${suggestedPort}`;
        altBtn.dataset.altPort = String(suggestedPort);
      } else {
        altBtn.classList.add("hidden");
      }
    }
  } else {
    banner.classList.add("hidden");
  }
}

export function _devApplyStatusToUI(data) {
  if (!data || typeof data !== "object") return;
  _devServerState.running = Boolean(data.running);
  if (data.host) _devServerState.host = data.host;
  if (data.port) _devServerState.port = Number(data.port);
  _devServerState.baseUrl = data.base_url || `http://${_devServerState.host}:${_devServerState.port}/v1`;
  if (typeof data.require_auth === "boolean") _devServerState.requireAuth = data.require_auth;
  if (typeof data.api_key === "string") _devServerState.apiKey = data.api_key;
  if (typeof data.api_key_masked === "string") _devServerState.apiKeyMasked = data.api_key_masked;
  if (typeof data.cors_enabled === "boolean") _devServerState.corsEnabled = data.cors_enabled;
  if (typeof data.auto_start === "boolean") _devServerState.autoStart = data.auto_start;
  _devServerState.suggestedPort = data.suggested_port || null;

  const toggleBtn = document.getElementById("dev-server-toggle-btn");
  const toggleLabel = document.getElementById("dev-server-toggle-label");
  const dot = document.getElementById("dev-endpoint-dot");
  const urlEl = document.getElementById("dev-endpoint-url");
  const portInput = document.getElementById("dev-port-input");
  const authToggle = document.getElementById("dev-auth-toggle");
  const keyInput = document.getElementById("dev-api-key-input");
  const corsToggle = document.getElementById("dev-cors-toggle");
  const autoStartCb = document.getElementById("dev-autostart-checkbox");

  if (toggleBtn) toggleBtn.setAttribute("aria-pressed", String(_devServerState.running));
  if (toggleLabel) toggleLabel.textContent = _devServerState.running ? "Server Running" : "Server Stopped";
  if (dot) dot.classList.toggle("running", _devServerState.running);
  if (urlEl) urlEl.textContent = _devServerState.baseUrl;
  if (portInput && document.activeElement !== portInput) {
    portInput.value = String(_devServerState.port);
  }
  if (authToggle) authToggle.setAttribute("aria-checked", String(_devServerState.requireAuth));
  if (keyInput) keyInput.value = _devServerState.apiKeyMasked || "sk-hugur-••••••••";
  if (corsToggle) corsToggle.setAttribute("aria-checked", String(_devServerState.corsEnabled));
  if (autoStartCb) autoStartCb.checked = _devServerState.autoStart;

  if (data.last_error) {
    _devRenderPortConflict(data.last_error, data.suggested_port);
  } else {
    _devRenderPortConflict("", null);
  }
  _devRenderQuickConnectSnippet();
}

export function _devFormatLatency(ms) {
  const n = Number(ms || 0);
  if (n >= 1000) return `${(n / 1000).toFixed(2)}s`;
  return `${Math.round(n)}ms`;
}

export function _devFormatTokens(entry) {
  const total = Number(entry?.total_tokens ?? entry?.token_estimate ?? 0);
  if (!Number.isFinite(total) || total <= 0) return "--";
  return `${total.toLocaleString()} tok`;
}

export function _devScrubSecretsText(text) {
  if (typeof text !== "string" || !text) return "";
  return text
    .replace(/\bBearer\s+[A-Za-z0-9._~+/=-]{4,}/gi, "Bearer [REDACTED]")
    .replace(/sk-hugur-[A-Za-z0-9_-]+/g, "sk-hugur-[REDACTED]");
}

export function _devCreateEmptyLogRow(filter) {
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 7;
  td.className = "dev-logs-empty";
  td.textContent =
    filter === "all"
      ? "No API requests recorded yet. Start the Local Server and send a request to /v1/models or /v1/chat/completions."
      : "No matching server logs for this filter.";
  tr.appendChild(td);
  return tr;
}

export function _devCreateOfflineLogRow() {
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 7;
  td.className = "dev-logs-empty dev-logs-offline";
  td.textContent = "Unable to load server logs while the local bridge is offline.";
  tr.appendChild(td);
  return tr;
}

export function _devRenderOfflineLogsState() {
  const tbody = document.getElementById("dev-logs-tbody");
  if (!tbody) return;
  if (tbody.querySelector("tr.dev-log-row")) return;
  const frag = document.createDocumentFragment();
  frag.appendChild(_devCreateOfflineLogRow());
  tbody.textContent = "";
  tbody.appendChild(frag);
}

export function _devCreateLogRow(entry) {
  const tr = document.createElement("tr");
  const entryId = entry && entry.id !== undefined ? Number(entry.id) : null;
  const hasEntryId = entryId !== null && Number.isFinite(entryId);
  const isSelected = hasEntryId && _devServerState.selectedLogId === entryId;
  tr.className = "dev-log-row";
  if (hasEntryId) {
    tr.dataset.logId = String(entryId);
    if (isSelected) {
      tr.classList.add("dev-log-row-selected");
    }
  }

  const tdTime = document.createElement("td");
  tdTime.className = "dev-log-time";
  tdTime.textContent = entry.time_display || "";
  tr.appendChild(tdTime);

  const tdMethod = document.createElement("td");
  const mPill = document.createElement("span");
  mPill.className = "dev-method-pill";
  mPill.textContent = entry.method || "GET";
  tdMethod.appendChild(mPill);
  tr.appendChild(tdMethod);

  const tdPath = document.createElement("td");
  if (hasEntryId) {
    const inspectBtn = document.createElement("button");
    inspectBtn.type = "button";
    inspectBtn.className = "dev-log-inspect-btn";
    inspectBtn.textContent = entry.path || "";
    inspectBtn.setAttribute(
      "aria-label",
      `Inspect ${entry.method || "GET"} ${entry.path || ""} (${entry.status_text || entry.status || ""})`
    );
    inspectBtn.setAttribute("aria-controls", "dev-request-inspector");
    inspectBtn.setAttribute("aria-expanded", isSelected ? "true" : "false");
    inspectBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      openDeveloperLogInspector(entryId, inspectBtn);
    });
    inspectBtn.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown") {
        const next = tr.nextElementSibling;
        const nextBtn =
          next && next.classList.contains("dev-log-row")
            ? next.querySelector(".dev-log-inspect-btn")
            : null;
        if (nextBtn) {
          ev.preventDefault();
          nextBtn.focus();
        }
      } else if (ev.key === "ArrowUp") {
        const prev = tr.previousElementSibling;
        const prevBtn =
          prev && prev.classList.contains("dev-log-row")
            ? prev.querySelector(".dev-log-inspect-btn")
            : null;
        if (prevBtn) {
          ev.preventDefault();
          prevBtn.focus();
        }
      }
    });
    tr.addEventListener("click", (ev) => {
      if (ev.target && ev.target.closest && ev.target.closest(".dev-log-inspect-btn")) {
        return;
      }
      openDeveloperLogInspector(entryId, inspectBtn);
    });
    tdPath.appendChild(inspectBtn);
  } else {
    tdPath.textContent = entry.path || "";
  }
  if (entry.error) {
    const errSpan = document.createElement("span");
    errSpan.className = "dev-log-error-sub";
    errSpan.title = entry.error;
    errSpan.textContent = entry.error;
    tdPath.appendChild(errSpan);
  }
  tr.appendChild(tdPath);

  const tdModel = document.createElement("td");
  const modelSpan = document.createElement("span");
  modelSpan.textContent = entry.model || "-";
  tdModel.appendChild(modelSpan);
  if (entry.stream) {
    const streamBadge = document.createElement("span");
    streamBadge.className = "dev-stream-pill";
    streamBadge.textContent = "stream";
    tdModel.appendChild(streamBadge);
  }
  tr.appendChild(tdModel);

  const tdStatus = document.createElement("td");
  const st = Number(entry.status || 0);
  tdStatus.className = st >= 400 ? "dev-status-err" : "dev-status-ok";
  tdStatus.textContent = entry.status_text || String(st);
  tr.appendChild(tdStatus);

  const tdTokens = document.createElement("td");
  tdTokens.className = "dev-col-right dev-log-tokens";
  tdTokens.textContent = _devFormatTokens(entry);
  tr.appendChild(tdTokens);

  const tdLatency = document.createElement("td");
  tdLatency.className = "dev-col-right";
  tdLatency.textContent = _devFormatLatency(entry.latency_ms);
  tr.appendChild(tdLatency);

  return tr;
}

export function _devSyncSelectedLogRowHighlight() {
  const tbody = document.getElementById("dev-logs-tbody");
  if (!tbody) return;
  const sel = _devServerState.selectedLogId;
  tbody.querySelectorAll("tr.dev-log-row").forEach((row) => {
    const isMatch = sel !== null && Number(row.dataset.logId) === sel;
    row.classList.toggle("dev-log-row-selected", isMatch);
    const btn = row.querySelector(".dev-log-inspect-btn");
    if (btn) {
      btn.setAttribute("aria-expanded", isMatch ? "true" : "false");
    }
  });
}

export function _devExtractToolsView(detail) {
  if (!detail || typeof detail !== "object") {
    return { count: 0, payload: { tools: [], tool_choice: null, tool_calls: [] } };
  }
  const req = detail.request_payload && typeof detail.request_payload === "object"
    ? detail.request_payload
    : null;
  const resp = detail.response_payload && typeof detail.response_payload === "object"
    ? detail.response_payload
    : null;
  const declaredTools = req && Array.isArray(req.tools) ? req.tools : [];
  const toolChoice = req && req.tool_choice !== undefined ? req.tool_choice : null;
  let returnedToolCalls = [];
  if (resp && Array.isArray(resp.choices) && resp.choices[0]?.message?.tool_calls) {
    returnedToolCalls = resp.choices[0].message.tool_calls;
  } else if (resp && Array.isArray(resp.output)) {
    returnedToolCalls = resp.output.filter(
      (item) => item && item.type === "function_call"
    );
  } else if (resp && Array.isArray(resp.content)) {
    returnedToolCalls = resp.content.filter((blk) => blk && blk.type === "tool_use");
  }
  const prevResponseId =
    (typeof req?.previous_response_id === "string" && req.previous_response_id) ||
    (typeof resp?.previous_response_id === "string" && resp.previous_response_id) ||
    null;
  const count = returnedToolCalls.length > 0
    ? returnedToolCalls.length
    : (Number(detail.tool_call_count || 0) || declaredTools.length);
  const payload = {
    tool_choice: toolChoice,
    tools: declaredTools,
    tool_calls: returnedToolCalls,
  };
  if (prevResponseId) {
    payload.previous_response_id = prevResponseId;
  }
  if (resp && resp.object === "response" && typeof resp.id === "string" && resp.id) {
    payload.response_id = resp.id;
  }
  return {
    count,
    payload,
  };
}

export function _devFormatPayloadText(value, emptyLabel) {
  if (value === null || value === undefined) {
    return emptyLabel;
  }
  if (typeof value === "string") {
    return _devScrubSecretsText(value);
  }
  try {
    return _devScrubSecretsText(JSON.stringify(value, null, 2));
  } catch (_) {
    return _devScrubSecretsText(String(value));
  }
}

export function _devBuildReplayCurl(detail) {
  if (!detail || typeof detail !== "object") return "";
  const method = String(detail.method || "POST").toUpperCase();
  const origin = (_devServerState.baseUrl || `http://${_devServerState.host}:${_devServerState.port}/v1`)
    .replace(/\/v1\/?$/, "");
  const path = String(detail.path || "/v1/chat/completions");
  const url = `${origin}${path.startsWith("/") ? path : `/${path}`}`;
  const lines = [`curl -X ${method} "${url}"`];
  const hasBody =
    method !== "GET" &&
    method !== "HEAD" &&
    method !== "DELETE" &&
    detail.request_payload !== null &&
    detail.request_payload !== undefined;
  if (hasBody || method === "POST" || method === "PUT" || method === "PATCH") {
    lines.push(`  -H "Content-Type: application/json"`);
  }
  if (path.startsWith("/v1/messages")) {
    lines.push(`  -H "anthropic-version: 2023-06-01"`);
    if (
      _devServerState.requireAuth ||
      (detail.headers && (detail.headers["x-api-key"] || detail.headers.Authorization))
    ) {
      lines.push(`  -H "x-api-key: <YOUR_HUGUR_API_KEY>"`);
    }
  } else if (
    _devServerState.requireAuth ||
    (detail.headers && (detail.headers.Authorization || detail.headers["x-api-key"]))
  ) {
    lines.push(`  -H "Authorization: Bearer <YOUR_HUGUR_API_KEY>"`);
  }
  if (hasBody) {
    let bodyStr = "";
    if (typeof detail.request_payload === "string") {
      bodyStr = _devScrubSecretsText(detail.request_payload);
    } else {
      bodyStr = _devScrubSecretsText(JSON.stringify(detail.request_payload));
    }
    const escaped = bodyStr.replace(/'/g, "'\\''");
    lines.push(`  -d '${escaped}'`);
  }
  return lines.join(" \\\n");
}

export function _devRenderInspectorTabContent() {
  const codeEl = document.getElementById("dev-inspector-code");
  const panelEl = document.getElementById("dev-inspector-panel");
  const noticeEl = document.getElementById("dev-inspector-notice");
  const detail = _devServerState.inspectorDetail;
  const activeTab = _devServerState.inspectorTab || "request";

  document.querySelectorAll("[data-dev-inspector-tab]").forEach((btn) => {
    const isAct = btn.getAttribute("data-dev-inspector-tab") === activeTab;
    btn.classList.toggle("active", isAct);
    btn.setAttribute("aria-selected", isAct ? "true" : "false");
    btn.tabIndex = isAct ? 0 : -1;
    if (isAct && panelEl && btn.id) {
      panelEl.setAttribute("aria-labelledby", btn.id);
    }
  });

  if (!codeEl) return;
  if (!detail) {
    codeEl.textContent = "Loading request details...";
    if (noticeEl) noticeEl.classList.add("hidden");
    return;
  }

  const notices = [];
  if (detail.payload_evicted) {
    notices.push(
      "Full request/response payloads for this entry were evicted from the bounded in-memory cache to cap memory usage. Summary metadata, token breakdown, and redacted headers remain available."
    );
  } else {
    if (activeTab === "request" && detail.request_truncated) {
      notices.push(
        `Request payload exceeded the 64 KiB cap (${Number(detail.request_bytes || 0).toLocaleString()} bytes) and was truncated.`
      );
    }
    if (activeTab === "response" && detail.response_truncated) {
      notices.push(
        `Response payload exceeded the 64 KiB cap (${Number(detail.response_bytes || 0).toLocaleString()} bytes) and was truncated.`
      );
    }
  }
  if (noticeEl) {
    if (notices.length > 0) {
      noticeEl.textContent = notices.join(" ");
      noticeEl.classList.remove("hidden");
    } else {
      noticeEl.textContent = "";
      noticeEl.classList.add("hidden");
    }
  }

  if (activeTab === "request") {
    codeEl.textContent = detail.payload_evicted
      ? "// Request payload evicted from bounded cache."
      : _devFormatPayloadText(detail.request_payload, "// No request body captured for this request.");
  } else if (activeTab === "response") {
    codeEl.textContent = detail.payload_evicted
      ? "// Response payload evicted from bounded cache."
      : _devFormatPayloadText(detail.response_payload, "// No response body captured for this request.");
  } else if (activeTab === "tools") {
    if (detail.payload_evicted) {
      codeEl.textContent = "// Tool schemas and tool calls evicted from bounded cache.";
    } else {
      const toolsInfo = _devExtractToolsView(detail);
      codeEl.textContent = _devFormatPayloadText(toolsInfo.payload, "// No tools or tool_calls recorded.");
    }
  } else if (activeTab === "headers") {
    codeEl.textContent = _devFormatPayloadText(
      detail.headers || {},
      "// No request headers recorded."
    );
  }
}

export function _devRenderInspectorDetail(detail) {
  _devServerState.inspectorDetail = detail;
  const endpointEl = document.getElementById("dev-inspector-endpoint");
  const statusEl = document.getElementById("dev-inspector-status");
  const latencyEl = document.getElementById("dev-inspector-latency");
  const modelEl = document.getElementById("dev-inspector-model");
  const promptEl = document.getElementById("dev-inspector-prompt-tok");
  const completionEl = document.getElementById("dev-inspector-completion-tok");
  const totalEl = document.getElementById("dev-inspector-total-tok");
  const finishEl = document.getElementById("dev-inspector-finish-reason");
  const chainMetaEl = document.getElementById("dev-inspector-chain-meta");
  const prevIdEl = document.getElementById("dev-inspector-prev-id");
  const toolsTabBtn = document.getElementById("dev-inspector-tab-tools");

  if (!detail) {
    if (endpointEl) endpointEl.textContent = "Loading...";
    if (chainMetaEl) chainMetaEl.classList.add("hidden");
    _devRenderInspectorTabContent();
    return;
  }

  if (endpointEl) {
    endpointEl.textContent = `${detail.method || "GET"} ${detail.path || ""}`;
  }
  if (statusEl) {
    const st = Number(detail.status || 0);
    statusEl.textContent = detail.status_text || String(st);
    statusEl.classList.toggle("ok", st >= 200 && st < 400);
    statusEl.classList.toggle("err", st >= 400);
  }
  if (latencyEl) latencyEl.textContent = _devFormatLatency(detail.latency_ms);
  if (modelEl) modelEl.textContent = detail.model || "--";

  const pTok = Number(detail.prompt_tokens || 0);
  const cTok = Number(detail.completion_tokens || 0);
  const tTok = Number(detail.total_tokens ?? detail.token_estimate ?? (pTok + cTok));
  if (promptEl) promptEl.textContent = pTok.toLocaleString();
  if (completionEl) completionEl.textContent = cTok.toLocaleString();
  if (totalEl) totalEl.textContent = tTok.toLocaleString();
  if (finishEl) finishEl.textContent = detail.finish_reason || "--";

  if (chainMetaEl && prevIdEl) {
    const reqObj = detail.request_payload && typeof detail.request_payload === "object"
      ? detail.request_payload
      : null;
    const respObj = detail.response_payload && typeof detail.response_payload === "object"
      ? detail.response_payload
      : null;
    const prevId =
      (typeof reqObj?.previous_response_id === "string" && reqObj.previous_response_id) ||
      (typeof respObj?.previous_response_id === "string" && respObj.previous_response_id) ||
      "";
    if (prevId) {
      prevIdEl.textContent = prevId;
      chainMetaEl.classList.remove("hidden");
    } else {
      prevIdEl.textContent = "--";
      chainMetaEl.classList.add("hidden");
    }
  }

  if (toolsTabBtn) {
    const toolsInfo = _devExtractToolsView(detail);
    toolsTabBtn.textContent = toolsInfo.count > 0 ? `Tools (${toolsInfo.count})` : "Tools";
  }

  _devRenderInspectorTabContent();
}

export async function openDeveloperLogInspector(logId, triggerEl = null) {
  const drawer = document.getElementById("dev-request-inspector");
  if (!drawer) return;
  if (typeof RightDrawerCoordinator !== "undefined" && typeof RightDrawerCoordinator.beforeOpen === "function") {
    RightDrawerCoordinator.beforeOpen("dev-request-inspector");
  }
  const numericLogId = Number(logId);
  let resolvedTrigger = triggerEl;
  if (resolvedTrigger && resolvedTrigger.tagName === "TR" && typeof resolvedTrigger.querySelector === "function") {
    resolvedTrigger = resolvedTrigger.querySelector(".dev-log-inspect-btn") || resolvedTrigger;
  }
  if (!resolvedTrigger && Number.isFinite(numericLogId)) {
    const tbody = document.getElementById("dev-logs-tbody");
    const row = tbody ? tbody.querySelector(`tr.dev-log-row[data-log-id="${numericLogId}"]`) : null;
    resolvedTrigger = row ? row.querySelector(".dev-log-inspect-btn") : null;
  }
  _devServerState.selectedLogId = numericLogId;
  if (resolvedTrigger) _devServerState.inspectorTriggerEl = resolvedTrigger;
  _devSyncSelectedLogRowHighlight();

  const managedByDisclosure =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("dev-request-inspector");
  if (managedByDisclosure) {
    DisclosureOverlayController.open("dev-request-inspector", {
      trigger: resolvedTrigger,
      focus: true,
    });
  } else {
    drawer.classList.remove("hidden");
    drawer.setAttribute("aria-hidden", "false");
    try { drawer.inert = false; } catch (_) {}
    drawer.removeAttribute("inert");
    const closeBtn = document.getElementById("dev-inspector-close-btn");
    if (closeBtn && typeof closeBtn.focus === "function") {
      try { closeBtn.focus(); } catch (_) {}
    }
  }
  _devRenderInspectorDetail(null);

  const reqSeq = ++_devServerState.inspectorRequestSeq;
  try {
    const resp = await fetch(`${API_BASE}/api/local-server/logs/${encodeURIComponent(logId)}`);
    if (reqSeq !== _devServerState.inspectorRequestSeq) return;
    if (!resp.ok) {
      const codeEl = document.getElementById("dev-inspector-code");
      if (codeEl) codeEl.textContent = `// Failed to load log #${logId} (HTTP ${resp.status}).`;
      return;
    }
    const data = await resp.json();
    if (reqSeq !== _devServerState.inspectorRequestSeq) return;
    if (data && data.log) {
      _devRenderInspectorDetail(data.log);
    }
  } catch (err) {
    if (reqSeq !== _devServerState.inspectorRequestSeq) return;
    const codeEl = document.getElementById("dev-inspector-code");
    if (codeEl) codeEl.textContent = `// Error loading log #${logId}: ${err?.message || "network error"}`;
  }
}

export function closeDeveloperLogInspector(options = {}) {
  const drawer = document.getElementById("dev-request-inspector");
  if (!drawer) return;
  const managedByDisclosure =
    typeof DisclosureOverlayController !== "undefined" &&
    DisclosureOverlayController.has("dev-request-inspector");
  if (managedByDisclosure) {
    DisclosureOverlayController.close("dev-request-inspector", {
      restoreFocus: options.restoreFocus !== false,
    });
    return;
  }
  _devServerState.inspectorRequestSeq += 1;
  _devServerState.selectedLogId = null;
  _devServerState.inspectorDetail = null;
  drawer.classList.add("hidden");
  drawer.setAttribute("aria-hidden", "true");
  try { drawer.inert = true; } catch (_) {}
  drawer.setAttribute("inert", "");
  _devSyncSelectedLogRowHighlight();
  if (options.restoreFocus !== false) {
    const trig = _devServerState.inspectorTriggerEl;
    if (trig && trig.isConnected && typeof trig.focus === "function") {
      try {
        trig.focus();
      } catch (_) {}
    } else {
      const fallback = document.querySelector(".dev-logs-table-wrap");
      if (fallback && typeof fallback.focus === "function") {
        try {
          fallback.focus();
        } catch (_) {}
      }
    }
  }
  _devServerState.inspectorTriggerEl = null;
}

export function _devRenderLogs(payload, options = {}) {
  const tbody = document.getElementById("dev-logs-tbody");
  const countBadge = document.getElementById("dev-logs-count");
  if (!tbody) return;
  const logs = Array.isArray(payload?.logs) ? payload.logs : [];
  const total = Number(payload?.total ?? logs.length);
  const latestId = typeof payload?.latest_id === "number" ? payload.latest_id : null;
  const reset = Boolean(payload?.reset);
  const filter = options.filter || _devServerState.logFilter || "all";
  const incremental = Boolean(options.incremental) && !reset;

  const badgeText = `${total} ${total === 1 ? "event" : "events"}`;
  if (countBadge && countBadge.textContent !== badgeText) {
    countBadge.textContent = badgeText;
  }

  const isShowingEmpty =
    tbody.children.length === 1 &&
    Boolean(tbody.firstElementChild?.querySelector(".dev-logs-empty")) &&
    !tbody.firstElementChild?.querySelector(".dev-logs-offline");

  if (incremental) {
    if (latestId !== null) {
      _devServerState.lastLogId = latestId;
    }
    _devServerState.lastRenderedFilter = filter;
    if (logs.length === 0) {
      if (total === 0 && !isShowingEmpty) {
        const frag = document.createDocumentFragment();
        frag.appendChild(_devCreateEmptyLogRow(filter));
        tbody.textContent = "";
        tbody.appendChild(frag);
      }
      return;
    }
    const emptyRow = tbody.querySelector(".dev-logs-empty")?.closest("tr");
    if (emptyRow && emptyRow.parentElement === tbody) {
      emptyRow.remove();
    }
    const frag = document.createDocumentFragment();
    for (const entry of logs) {
      frag.appendChild(_devCreateLogRow(entry));
    }
    tbody.insertBefore(frag, tbody.firstChild);
    while (tbody.children.length > 200) {
      tbody.removeChild(tbody.lastElementChild);
    }
    return;
  }

  _devServerState.lastLogId = latestId;
  _devServerState.lastRenderedFilter = filter;

  const frag = document.createDocumentFragment();
  if (logs.length === 0) {
    frag.appendChild(_devCreateEmptyLogRow(filter));
  } else {
    for (const entry of logs) {
      frag.appendChild(_devCreateLogRow(entry));
    }
  }
  tbody.textContent = "";
  tbody.appendChild(frag);
}

export async function fetchDeveloperServerStatus() {
  try {
    const resp = await fetch(`${API_BASE}/api/local-server/status`);
    if (!resp.ok) {
      _devServerState.statusError = `HTTP ${resp.status}`;
      _devRenderBridgeErrorBanner();
      _devRenderOfflineLogsState();
      return false;
    }
    const data = await resp.json();
    _devServerState.statusError = null;
    _devApplyStatusToUI(data);
    _devRenderBridgeErrorBanner();
    return true;
  } catch (err) {
    _devServerState.statusError = err?.message || "Bridge unreachable";
    _devRenderBridgeErrorBanner();
    _devRenderOfflineLogsState();
    return false;
  }
}

export async function fetchDeveloperServerLogs(options = {}) {
  const force = Boolean(options && options.force);
  if (_devServerState.logsPaused && !force) return false;
  const reqFilter = _devServerState.logFilter || "all";
  const reqSeq = ++_devServerState.logRequestSeq;
  const useCursor =
    !force &&
    _devServerState.lastLogId !== null &&
    _devServerState.lastRenderedFilter === reqFilter;
  try {
    const q = encodeURIComponent(reqFilter);
    let url = `${API_BASE}/api/local-server/logs?status=${q}&limit=200&include_headers=false`;
    if (useCursor) {
      url += `&after_id=${encodeURIComponent(_devServerState.lastLogId)}`;
    }
    const resp = await fetch(url);
    if (
      reqSeq !== _devServerState.logRequestSeq ||
      reqFilter !== (_devServerState.logFilter || "all")
    ) {
      return false;
    }
    if (!resp.ok) {
      _devServerState.logsError = `HTTP ${resp.status}`;
      _devRenderBridgeErrorBanner();
      _devRenderOfflineLogsState();
      return false;
    }
    const data = await resp.json();
    if (
      reqSeq !== _devServerState.logRequestSeq ||
      reqFilter !== (_devServerState.logFilter || "all")
    ) {
      return false;
    }
    _devServerState.logsError = null;
    _devRenderLogs(data, {
      incremental: useCursor && !data?.reset,
      filter: reqFilter,
    });
    _devRenderBridgeErrorBanner();
    if (_devServerState.statusError && !force) {
      fetchDeveloperServerStatus();
    }
    return true;
  } catch (err) {
    if (
      reqSeq !== _devServerState.logRequestSeq ||
      reqFilter !== (_devServerState.logFilter || "all")
    ) {
      return false;
    }
    _devServerState.logsError = err?.message || "Bridge unreachable";
    _devRenderBridgeErrorBanner();
    _devRenderOfflineLogsState();
    return false;
  }
}

export async function updateDeveloperServerConfig(updates) {
  try {
    const resp = await fetch(`${API_BASE}/api/local-server/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updates),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.status === 409 && data.port_conflict) {
      _devApplyStatusToUI(data);
      const portInputEl = document.getElementById("dev-port-input");
      if (portInputEl && data.port) {
        portInputEl.value = String(_devServerState.port);
      }
      _devRenderPortConflict(data.error, data.suggested_port);
      showToast(data.error || "Port already in use.", "warning", "Port Conflict");
      return data;
    }
    if (!resp.ok || data.success === false) {
      showToast(data.error || "Failed to update local server configuration.", "error");
      return data;
    }
    _devApplyStatusToUI(data);
    return data;
  } catch (err) {
    showToast(`Config update failed: ${err.message}`, "error");
    return null;
  }
}

export const _devServerLogsPoller = createSingleFlightPoller(async () => {
  if (currentTab !== "developer" || isAppWindowHidden()) {
    _devServerLogsPoller.stop();
    return;
  }
  await fetchDeveloperServerLogs();
}, 1000);

registerVisibilityListener((hidden) => {
  if (hidden) {
    _devServerLogsPoller.stop();
  } else if (currentTab === "developer") {
    fetchDeveloperServerStatus();
    _devServerLogsPoller.start(true);
  }
});

export function onEnterDeveloperTab() {
  fetchDeveloperServerStatus();
  fetchDeveloperServerLogs();
  _devServerLogsPoller.start(false);
}

export function onLeaveDeveloperTab() {
  _devServerLogsPoller.stop();
  _devSetRotateConfirmVisible(false, { restoreFocus: false });
}

export function setupDeveloperLocalServer() {
  const toggleBtn = document.getElementById("dev-server-toggle-btn");
  const copyUrlBtn = document.getElementById("dev-copy-url-btn");
  const portInput = document.getElementById("dev-port-input");
  const portApplyBtn = document.getElementById("dev-port-apply-btn");
  const altPortBtn = document.getElementById("dev-use-alt-port-btn");
  const retryBridgeBtn = document.getElementById("dev-retry-bridge-btn");
  const authToggle = document.getElementById("dev-auth-toggle");
  const copyKeyBtn = document.getElementById("dev-copy-key-btn");
  const rotateKeyBtn = document.getElementById("dev-rotate-key-btn");
  const rotateCancelBtn = document.getElementById("dev-rotate-cancel-btn");
  const rotateConfirmBtn = document.getElementById("dev-rotate-confirm-btn");
  const corsToggle = document.getElementById("dev-cors-toggle");
  const autoStartCb = document.getElementById("dev-autostart-checkbox");
  const copySnippetBtn = document.getElementById("dev-copy-snippet-btn");
  const pauseBtn = document.getElementById("dev-logs-pause-btn");
  const clearBtn = document.getElementById("dev-logs-clear-btn");

  _devRenderQuickConnectSnippet();

  if (retryBridgeBtn) {
    retryBridgeBtn.addEventListener("click", async () => {
      retryBridgeBtn.disabled = true;
      retryBridgeBtn.textContent = "Retrying...";
      try {
        await Promise.all([
          fetchDeveloperServerStatus(),
          fetchDeveloperServerLogs({ force: true }),
        ]);
      } finally {
        retryBridgeBtn.disabled = false;
        retryBridgeBtn.textContent = "Retry Connection";
      }
    });
  }

  if (toggleBtn) {
    toggleBtn.addEventListener("click", async () => {
      toggleBtn.disabled = true;
      try {
        if (_devServerState.running) {
          const resp = await fetch(`${API_BASE}/api/local-server/stop`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
          });
          const data = await resp.json().catch(() => ({}));
          _devApplyStatusToUI(data);
          showToast("Local OpenAI server stopped.", "info", "Developer Server");
        } else {
          const reqPort = portInput ? Number(portInput.value || _devServerState.port) : _devServerState.port;
          const resp = await fetch(`${API_BASE}/api/local-server/start`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ port: reqPort }),
          });
          const data = await resp.json().catch(() => ({}));
          if (resp.status === 409 && data.port_conflict) {
            _devApplyStatusToUI(data);
            _devRenderPortConflict(data.error, data.suggested_port);
            showToast(data.error || "Port already in use.", "warning", "Port Conflict");
          } else if (resp.ok && data.running) {
            _devApplyStatusToUI(data);
            showToast(`Listening on ${data.base_url}`, "success", "Local Server Running");
          } else {
            showToast(data.error || "Failed to start local OpenAI server.", "error");
          }
        }
      } catch (err) {
        showToast(`Local server error: ${err.message}`, "error");
      } finally {
        toggleBtn.disabled = false;
      }
    });
  }

  if (copyUrlBtn) {
    copyUrlBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(_devServerState.baseUrl);
        const orig = copyUrlBtn.textContent;
        copyUrlBtn.textContent = "Copied!";
        setTimeout(() => { copyUrlBtn.textContent = orig; }, 1400);
      } catch (_) {
        showToast("Unable to copy URL to clipboard.", "warning");
      }
    });
  }

  const applyPort = async () => {
    if (!portInput) return;
    const p = Number(portInput.value);
    if (!Number.isInteger(p) || p < 1024 || p > 65535) {
      showToast("Port must be an integer between 1024 and 65535.", "warning");
      portInput.value = String(_devServerState.port);
      return;
    }
    const res = await updateDeveloperServerConfig({ port: p });
    if (res && res.success) {
      showToast(`Local server port set to ${res.port}.`, "success", "Developer Server");
    }
  };

  if (portApplyBtn) portApplyBtn.addEventListener("click", applyPort);
  if (portInput) {
    portInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        applyPort();
      }
    });
  }

  if (altPortBtn) {
    altPortBtn.addEventListener("click", async () => {
      const alt = Number(altPortBtn.dataset.altPort || 0);
      if (!alt) return;
      if (portInput) portInput.value = String(alt);
      const resp = await fetch(`${API_BASE}/api/local-server/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ port: alt }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.running) {
        _devApplyStatusToUI(data);
        showToast(`Switched to ${data.base_url}`, "success", "Local Server Running");
      } else {
        showToast(data.error || "Failed to bind alternate port.", "error");
      }
    });
  }

  if (authToggle) {
    authToggle.addEventListener("click", async () => {
      const nextVal = !_devServerState.requireAuth;
      const res = await updateDeveloperServerConfig({ require_auth: nextVal });
      if (res && res.success) {
        showToast(
          nextVal ? "Bearer API key authentication enabled." : "Bearer API key authentication disabled.",
          "info",
          "Developer Server"
        );
      }
    });
  }

  if (copyKeyBtn) {
    copyKeyBtn.addEventListener("click", async () => {
      if (!_devServerState.apiKey) return;
      try {
        await navigator.clipboard.writeText(_devServerState.apiKey);
        const orig = copyKeyBtn.textContent;
        copyKeyBtn.textContent = "Copied";
        setTimeout(() => { copyKeyBtn.textContent = orig; }, 1400);
      } catch (_) {
        showToast("Unable to copy API key to clipboard.", "warning");
      }
    });
  }

  if (rotateKeyBtn) {
    rotateKeyBtn.addEventListener("click", () => {
      _devSetRotateConfirmVisible(!_devServerState.rotateConfirmOpen, { restoreFocus: false });
    });
  }

  if (rotateCancelBtn) {
    rotateCancelBtn.addEventListener("click", () => {
      _devSetRotateConfirmVisible(false, { restoreFocus: true });
    });
  }

  if (rotateConfirmBtn) {
    rotateConfirmBtn.addEventListener("click", async () => {
      rotateConfirmBtn.disabled = true;
      if (rotateCancelBtn) rotateCancelBtn.disabled = true;
      try {
        const res = await updateDeveloperServerConfig({ rotate_key: true });
        if (res && res.success) {
          _devSetRotateConfirmVisible(false, { restoreFocus: true });
          showToast("Generated a new local Bearer API key.", "success", "Key Rotated");
        }
      } finally {
        rotateConfirmBtn.disabled = false;
        if (rotateCancelBtn) rotateCancelBtn.disabled = false;
      }
    });
  }

  if (corsToggle) {
    corsToggle.addEventListener("click", async () => {
      const nextVal = !_devServerState.corsEnabled;
      const res = await updateDeveloperServerConfig({ cors_enabled: nextVal });
      if (res && res.success) {
        showToast(
          nextVal ? "CORS enabled for Local OpenAI Server." : "CORS disabled for Local OpenAI Server.",
          "info",
          "Developer Server"
        );
      }
    });
  }

  if (autoStartCb) {
    autoStartCb.addEventListener("change", async () => {
      const nextVal = Boolean(autoStartCb.checked);
      autoStartCb.disabled = true;
      try {
        const res = await updateDeveloperServerConfig({ auto_start: nextVal });
        if (!res || res.success !== true) {
          autoStartCb.checked = _devServerState.autoStart;
        }
      } finally {
        autoStartCb.disabled = false;
      }
    });
  }

  const snippetTabs = Array.from(document.querySelectorAll("[data-dev-snippet]"));
  const snippetPanel = document.getElementById("dev-quick-connect-code");
  const activateSnippetTab = (targetBtn, moveFocus = false) => {
    if (!targetBtn) return;
    snippetTabs.forEach((b) => {
      const isSelected = b === targetBtn;
      b.classList.toggle("active", isSelected);
      b.setAttribute("aria-selected", isSelected ? "true" : "false");
      b.setAttribute("tabindex", isSelected ? "0" : "-1");
    });
    if (snippetPanel && targetBtn.id) {
      snippetPanel.setAttribute("aria-labelledby", targetBtn.id);
    }
    _devServerState.snippetTab = targetBtn.getAttribute("data-dev-snippet") || "cursor";
    _devRenderQuickConnectSnippet();
    if (moveFocus) {
      targetBtn.focus();
    }
  };

  snippetTabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => {
      activateSnippetTab(btn, false);
    });
    btn.addEventListener("keydown", (ev) => {
      let nextIdx = -1;
      if (ev.key === "ArrowRight") {
        nextIdx = (idx + 1) % snippetTabs.length;
      } else if (ev.key === "ArrowLeft") {
        nextIdx = (idx - 1 + snippetTabs.length) % snippetTabs.length;
      } else if (ev.key === "Home") {
        nextIdx = 0;
      } else if (ev.key === "End") {
        nextIdx = snippetTabs.length - 1;
      }
      if (nextIdx !== -1) {
        ev.preventDefault();
        activateSnippetTab(snippetTabs[nextIdx], true);
      }
    });
  });

  if (copySnippetBtn) {
    let copySnippetResetTimer = null;
    copySnippetBtn.addEventListener("click", async () => {
      if (_devServerState.requireAuth && !_devServerState.apiKey) {
        showToast("Live API key is not loaded yet. Retry the bridge connection before copying.", "warning", "Key Unavailable");
        return;
      }
      const snippetText = _devBuildQuickConnectSnippet({ includeLiveKey: true });
      try {
        await navigator.clipboard.writeText(snippetText);
        copySnippetBtn.textContent = "Copied!";
        if (copySnippetResetTimer) clearTimeout(copySnippetResetTimer);
        copySnippetResetTimer = setTimeout(() => {
          copySnippetBtn.textContent = "Copy Snippet";
          copySnippetResetTimer = null;
        }, 1400);
        if (_devServerState.requireAuth) {
          showToast("Copied Quick Connect snippet with live API key.", "success", "Snippet Copied");
        } else {
          showToast("Copied Quick Connect snippet to clipboard.", "info", "Snippet Copied");
        }
      } catch (_) {
        showToast("Unable to copy snippet.", "warning");
      }
    });
  }

  document.querySelectorAll("[data-dev-log-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-dev-log-filter]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      _devServerState.logFilter = btn.getAttribute("data-dev-log-filter") || "all";
      _devServerState.lastLogId = null;
      fetchDeveloperServerLogs();
    });
  });

  if (pauseBtn) {
    pauseBtn.addEventListener("click", () => {
      _devServerState.logsPaused = !_devServerState.logsPaused;
      pauseBtn.textContent = _devServerState.logsPaused ? "Resume" : "Pause";
      pauseBtn.classList.toggle("active", _devServerState.logsPaused);
      if (!_devServerState.logsPaused) fetchDeveloperServerLogs();
    });
  }

  if (clearBtn) {
    clearBtn.addEventListener("click", async () => {
      try {
        closeDeveloperLogInspector({ restoreFocus: false });
        _devServerState.logRequestSeq += 1;
        _devServerState.lastLogId = null;
        _devServerState.lastRenderedFilter = null;
        await fetch(`${API_BASE}/api/local-server/logs/clear`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        _devRenderLogs(
          { total: 0, logs: [], reset: true },
          { incremental: false, filter: _devServerState.logFilter || "all" }
        );
      } catch (_) {}
    });
  }

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("dev-request-inspector", {
      panel: "#dev-request-inspector",
      hiddenClass: "hidden",
      initialFocus: "#dev-inspector-close-btn",
      restoreFocusFallback: ".dev-logs-table-wrap",
      closeOnOutsideClick: false,
      closeOnEscape: true,
      onClose: () => {
        _devServerState.inspectorRequestSeq += 1;
        _devServerState.selectedLogId = null;
        _devServerState.inspectorDetail = null;
        _devServerState.inspectorTriggerEl = null;
        _devSyncSelectedLogRowHighlight();
      },
    });
  }

  const inspectorCloseBtn = document.getElementById("dev-inspector-close-btn");
  if (inspectorCloseBtn) {
    inspectorCloseBtn.addEventListener("click", () => {
      closeDeveloperLogInspector({ restoreFocus: true });
    });
  }

  const inspectorTabs = Array.from(document.querySelectorAll("[data-dev-inspector-tab]"));
  inspectorTabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => {
      _devServerState.inspectorTab = btn.getAttribute("data-dev-inspector-tab") || "request";
      _devRenderInspectorTabContent();
    });
    btn.addEventListener("keydown", (ev) => {
      let nextIdx = -1;
      if (ev.key === "ArrowRight") nextIdx = (idx + 1) % inspectorTabs.length;
      else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + inspectorTabs.length) % inspectorTabs.length;
      else if (ev.key === "Home") nextIdx = 0;
      else if (ev.key === "End") nextIdx = inspectorTabs.length - 1;
      if (nextIdx !== -1) {
        ev.preventDefault();
        const target = inspectorTabs[nextIdx];
        _devServerState.inspectorTab = target.getAttribute("data-dev-inspector-tab") || "request";
        _devRenderInspectorTabContent();
        target.focus();
      }
    });
  });

  const copyJsonBtn = document.getElementById("dev-inspector-copy-json-btn");
  if (copyJsonBtn) {
    copyJsonBtn.addEventListener("click", async () => {
      const codeEl = document.getElementById("dev-inspector-code");
      const text = _devScrubSecretsText(codeEl ? codeEl.textContent || "" : "");
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        const orig = copyJsonBtn.textContent;
        copyJsonBtn.textContent = "Copied!";
        setTimeout(() => { copyJsonBtn.textContent = orig; }, 1400);
      } catch (_) {
        showToast("Unable to copy JSON.", "warning");
      }
    });
  }

  const copyCurlBtn = document.getElementById("dev-inspector-copy-curl-btn");
  if (copyCurlBtn) {
    copyCurlBtn.addEventListener("click", async () => {
      const curlText = _devBuildReplayCurl(_devServerState.inspectorDetail);
      if (!curlText) return;
      try {
        await navigator.clipboard.writeText(curlText);
        const orig = copyCurlBtn.textContent;
        copyCurlBtn.textContent = "Copied!";
        setTimeout(() => { copyCurlBtn.textContent = orig; }, 1400);
      } catch (_) {
        showToast("Unable to copy cURL command.", "warning");
      }
    });
  }

  _devRenderQuickConnectSnippet();
}


registerCompatGlobals({ _devDefaultModelName, _devBuildQuickConnectSnippet, _devRenderQuickConnectSnippet, _devRenderBridgeErrorBanner, _devSetRotateConfirmVisible, _devRenderPortConflict, _devApplyStatusToUI, _devFormatLatency, _devFormatTokens, _devScrubSecretsText, _devCreateEmptyLogRow, _devCreateOfflineLogRow, _devRenderOfflineLogsState, _devCreateLogRow, _devSyncSelectedLogRowHighlight, _devExtractToolsView, _devFormatPayloadText, _devBuildReplayCurl, _devRenderInspectorTabContent, _devRenderInspectorDetail, openDeveloperLogInspector, closeDeveloperLogInspector, _devRenderLogs, fetchDeveloperServerStatus, fetchDeveloperServerLogs, updateDeveloperServerConfig, onEnterDeveloperTab, onLeaveDeveloperTab, setupDeveloperLocalServer, _devServerState, _devServerLogsPoller }, "settings/local_server.js");
