// HUGUR Studio ES Module: chat/python_runner.js
// Inline OS-sandboxed Python code block execution controller for Chat Studio.
import { registerCompatGlobals } from "../compat/globals.js";
import { fetchBridgeJson } from "../client/bridge.js";

const _VALID_PNG_B64_RE = /^[A-Za-z0-9+/=\r\n]+$/;
const _activeRunsByWrapper = new WeakMap();
let _runCounter = 0;

function _nextRunId() {
  _runCounter += 1;
  return `pyrun-${Date.now().toString(36)}-${_runCounter}-${Math.random().toString(36).slice(2, 8)}`;
}

function _formatElapsed(elapsedMs) {
  const ms = Number(elapsedMs);
  if (!Number.isFinite(ms) || ms < 0) return "0.00s";
  return `${(ms / 1000).toFixed(2)}s`;
}

function _announceStatus(message, isAlert = false) {
  if (typeof window === "undefined" || !window.HugurA11y) return;
  if (isAlert && typeof window.HugurA11y.announceAlert === "function") {
    window.HugurA11y.announceAlert(message, { force: true });
  } else if (typeof window.HugurA11y.announcePolite === "function") {
    window.HugurA11y.announcePolite(message, { force: true });
  }
}

function _createSvgIcon(kind) {
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("class", "btn-icon-sm");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("aria-hidden", "true");

  if (kind === "play") {
    const poly = document.createElementNS(svgNS, "polygon");
    poly.setAttribute("points", "6 4 20 12 6 20 6 4");
    poly.setAttribute("fill", "currentColor");
    svg.appendChild(poly);
  } else if (kind === "stop") {
    const rect = document.createElementNS(svgNS, "rect");
    rect.setAttribute("x", "6");
    rect.setAttribute("y", "6");
    rect.setAttribute("width", "12");
    rect.setAttribute("height", "12");
    rect.setAttribute("rx", "1");
    rect.setAttribute("fill", "currentColor");
    svg.appendChild(rect);
  } else if (kind === "check") {
    const circle = document.createElementNS(svgNS, "circle");
    circle.setAttribute("cx", "12");
    circle.setAttribute("cy", "12");
    circle.setAttribute("r", "10");
    const path = document.createElementNS(svgNS, "path");
    path.setAttribute("d", "M9 12l2 2 4-4");
    svg.appendChild(circle);
    svg.appendChild(path);
  } else if (kind === "error") {
    const circle = document.createElementNS(svgNS, "circle");
    circle.setAttribute("cx", "12");
    circle.setAttribute("cy", "12");
    circle.setAttribute("r", "10");
    const line1 = document.createElementNS(svgNS, "line");
    line1.setAttribute("x1", "12");
    line1.setAttribute("y1", "8");
    line1.setAttribute("x2", "12");
    line1.setAttribute("y2", "12");
    const line2 = document.createElementNS(svgNS, "line");
    line2.setAttribute("x1", "12");
    line2.setAttribute("y1", "16");
    line2.setAttribute("x2", "12.01");
    line2.setAttribute("y2", "16");
    svg.appendChild(circle);
    svg.appendChild(line1);
    svg.appendChild(line2);
  } else {
    const circle = document.createElementNS(svgNS, "circle");
    circle.setAttribute("cx", "12");
    circle.setAttribute("cy", "12");
    circle.setAttribute("r", "9");
    circle.setAttribute("stroke-dasharray", "36 18");
    svg.appendChild(circle);
  }
  return svg;
}

function _setHeaderRunButtonState(wrapper, isRunning) {
  const btn = wrapper ? wrapper.querySelector(".btn-run-code") : null;
  if (!btn) return;
  btn.textContent = "";
  if (isRunning) {
    btn.classList.add("is-running");
    btn.setAttribute("data-action", "stop-code-block");
    btn.setAttribute("title", "Stop running Python snippet");
    btn.setAttribute("aria-label", "Stop running Python code block");
    btn.appendChild(_createSvgIcon("stop"));
    const span = document.createElement("span");
    span.textContent = "Stop";
    btn.appendChild(span);
  } else {
    btn.classList.remove("is-running");
    btn.setAttribute("data-action", "run-code-block");
    btn.setAttribute("title", "Run Python code block in OS sandbox");
    btn.setAttribute("aria-label", "Run Python code block");
    btn.appendChild(_createSvgIcon("play"));
    const span = document.createElement("span");
    span.textContent = "Run";
    btn.appendChild(span);
  }
}

function _ensureOutputDrawer(wrapper) {
  let drawer = wrapper.querySelector(".code-exec-drawer");
  if (!drawer) {
    drawer = document.createElement("div");
    drawer.className = "code-exec-drawer";
    drawer.setAttribute("role", "region");
    drawer.setAttribute("aria-label", "Python execution output");
    wrapper.appendChild(drawer);
  }
  drawer.classList.remove("hidden");
  return drawer;
}

function _buildDrawerHeader(statusKind, statusLabel, isRunning) {
  const header = document.createElement("div");
  header.className = "code-exec-header";

  const statusWrap = document.createElement("div");
  statusWrap.className = `code-exec-status is-${statusKind}`;
  const iconKind =
    statusKind === "running"
      ? "spinner"
      : statusKind === "ok"
        ? "check"
        : "error";
  statusWrap.appendChild(_createSvgIcon(iconKind));
  const statusText = document.createElement("span");
  statusText.className = "code-exec-status-text";
  statusText.textContent = statusLabel;
  statusWrap.appendChild(statusText);
  header.appendChild(statusWrap);

  const actions = document.createElement("div");
  actions.className = "code-exec-actions";

  if (isRunning) {
    const stopBtn = document.createElement("button");
    stopBtn.type = "button";
    stopBtn.className = "code-exec-action-btn is-stop";
    stopBtn.setAttribute("data-action", "stop-code-block");
    stopBtn.setAttribute("aria-label", "Stop Python execution");
    stopBtn.textContent = "Stop";
    actions.appendChild(stopBtn);
  } else {
    const rerunBtn = document.createElement("button");
    rerunBtn.type = "button";
    rerunBtn.className = "code-exec-action-btn";
    rerunBtn.setAttribute("data-action", "rerun-code-block");
    rerunBtn.setAttribute("aria-label", "Re-run Python code block");
    rerunBtn.textContent = "Re-run";
    actions.appendChild(rerunBtn);

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "code-exec-action-btn";
    clearBtn.setAttribute("data-action", "clear-code-output");
    clearBtn.setAttribute("aria-label", "Clear Python execution output");
    clearBtn.textContent = "Clear";
    actions.appendChild(clearBtn);
  }

  header.appendChild(actions);
  return header;
}

function _buildStreamSection(title, text, options = {}) {
  const { ariaLabel, extraClass = "", truncated = false } = options;
  const section = document.createElement("div");
  section.className = "code-exec-section";

  const labelRow = document.createElement("div");
  labelRow.className = "code-exec-label-row";
  const label = document.createElement("span");
  label.className = "code-exec-label";
  label.textContent = title;
  labelRow.appendChild(label);

  if (truncated) {
    const badge = document.createElement("span");
    badge.className = "code-exec-truncated-badge";
    badge.textContent = "Truncated";
    labelRow.appendChild(badge);
  }
  section.appendChild(labelRow);

  const pre = document.createElement("pre");
  pre.className = `code-exec-stream a11y-scroll-region${extraClass ? ` ${extraClass}` : ""}`;
  pre.setAttribute("tabindex", "0");
  pre.setAttribute("role", "region");
  pre.setAttribute("aria-label", ariaLabel || title);
  pre.textContent = text;
  section.appendChild(pre);
  return section;
}

function _renderRunningDrawer(wrapper) {
  const drawer = _ensureOutputDrawer(wrapper);
  drawer.textContent = "";
  drawer.setAttribute("data-exec-status", "running");
  drawer.appendChild(_buildDrawerHeader("running", "OS Sandbox · Running...", true));

  const body = document.createElement("div");
  body.className = "code-exec-body";
  const note = document.createElement("div");
  note.className = "code-exec-empty-note";
  note.textContent = "Executing snippet inside isolated OS sandbox (no network access)...";
  body.appendChild(note);
  drawer.appendChild(body);
}

function _renderResultDrawer(wrapper, payload) {
  const drawer = _ensureOutputDrawer(wrapper);
  drawer.textContent = "";

  const status = String(payload && payload.status ? payload.status : "error");
  const elapsedText = _formatElapsed(payload && payload.elapsed_ms);
  drawer.setAttribute("data-exec-status", status);

  let statusKind = "error";
  let statusLabel = `OS Sandbox · Error · ${elapsedText}`;
  if (status === "ok") {
    statusKind = "ok";
    statusLabel = `OS Sandbox · ${elapsedText}`;
  } else if (status === "blocked") {
    statusKind = "warn";
    statusLabel = "OS Sandbox · Blocked by AST Guard";
  } else if (status === "syntax_error") {
    statusKind = "error";
    statusLabel = "OS Sandbox · Syntax Error";
  } else if (status === "timeout") {
    statusKind = "warn";
    statusLabel = `OS Sandbox · Timed Out · ${elapsedText}`;
  } else if (status === "terminated") {
    statusKind = "warn";
    statusLabel = `OS Sandbox · Stopped · ${elapsedText}`;
  } else if (status === "memory_limit") {
    statusKind = "error";
    statusLabel = `OS Sandbox · Memory Limit · ${elapsedText}`;
  } else if (status === "sandbox_unavailable") {
    statusKind = "error";
    statusLabel = "OS Sandbox · Unavailable";
  }

  drawer.appendChild(_buildDrawerHeader(statusKind, statusLabel, false));

  const body = document.createElement("div");
  body.className = "code-exec-body";

  const errorText = String((payload && payload.error) || "").trim();
  if (status !== "ok" && errorText) {
    const banner = document.createElement("div");
    banner.className = `code-exec-banner is-${statusKind}`;
    banner.setAttribute("role", "alert");

    const bannerTitle = document.createElement("div");
    bannerTitle.className = "code-exec-banner-title";
    if (status === "sandbox_unavailable") {
      bannerTitle.textContent = "OS Sandbox Unavailable (Fail-Closed)";
    } else if (status === "blocked") {
      bannerTitle.textContent = "Execution Blocked by Security Guard";
    } else if (status === "timeout") {
      bannerTitle.textContent = "Execution Timed Out";
    } else if (status === "terminated") {
      bannerTitle.textContent = "Execution Stopped";
    } else if (status === "memory_limit") {
      bannerTitle.textContent = "Sandbox Memory Limit Exceeded";
    } else {
      bannerTitle.textContent = "Execution Failed";
    }
    banner.appendChild(bannerTitle);

    const bannerDetail = document.createElement("div");
    bannerDetail.className = "code-exec-banner-detail";
    bannerDetail.textContent =
      status === "sandbox_unavailable"
        ? `${errorText}. No code was executed. Ensure bubblewrap (Linux) or AppContainer (Windows) is available on this host.`
        : errorText;
    banner.appendChild(bannerDetail);

    body.appendChild(banner);
  }

  const stdoutText = String((payload && payload.stdout) || "");
  const stderrText = String((payload && payload.stderr) || "");
  const resultText =
    payload && typeof payload.result === "string" && payload.result.length > 0
      ? payload.result
      : "";

  const hasStdout = stdoutText.length > 0;
  const hasResult = resultText.length > 0;
  const hasStderr = stderrText.length > 0;

  if (hasStdout || hasResult) {
    const grid = document.createElement("div");
    grid.className =
      hasStdout && hasResult ? "code-exec-grid is-dual" : "code-exec-grid";
    if (hasStdout) {
      grid.appendChild(
        _buildStreamSection("STDOUT", stdoutText, {
          ariaLabel: "Python standard output",
          truncated: Boolean(payload && payload.stdout_truncated),
        })
      );
    }
    if (hasResult) {
      grid.appendChild(
        _buildStreamSection("RESULT", resultText, {
          ariaLabel: "Python expression result",
          extraClass: "code-exec-result",
        })
      );
    }
    body.appendChild(grid);
  }

  if (hasStderr) {
    body.appendChild(
      _buildStreamSection("STDERR", stderrText, {
        ariaLabel: "Python standard error",
        extraClass: "code-exec-stderr",
        truncated: Boolean(payload && payload.stderr_truncated),
      })
    );
  }

  const rawImages = Array.isArray(payload && payload.images) ? payload.images : [];
  const validImages = rawImages.filter(
    (img) =>
      img &&
      img.mime === "image/png" &&
      typeof img.data_b64 === "string" &&
      img.data_b64.length > 0 &&
      _VALID_PNG_B64_RE.test(img.data_b64)
  );

  if (validImages.length > 0) {
    const chartsWrap = document.createElement("div");
    chartsWrap.className = "code-exec-charts";
    validImages.forEach((img, idx) => {
      const frame = document.createElement("div");
      frame.className = "code-exec-chart-frame";
      const imgEl = document.createElement("img");
      imgEl.className = "code-exec-chart-img";
      imgEl.alt =
        validImages.length === 1
          ? "Python matplotlib chart output"
          : `Python matplotlib chart output ${idx + 1}`;
      imgEl.src = `data:image/png;base64,${img.data_b64.replace(/\s+/g, "")}`;
      frame.appendChild(imgEl);
      chartsWrap.appendChild(frame);
    });
    body.appendChild(chartsWrap);
  }

  if (status === "ok" && !hasStdout && !hasResult && !hasStderr && validImages.length === 0) {
    const note = document.createElement("div");
    note.className = "code-exec-empty-note";
    note.textContent = "Completed with no output.";
    body.appendChild(note);
  }

  drawer.appendChild(body);
}

export async function runPythonCodeBlock(wrapper) {
  if (!wrapper) return;
  const existing = _activeRunsByWrapper.get(wrapper);
  if (existing && existing.running) {
    return;
  }

  const codeEl = wrapper.querySelector("code");
  const code = codeEl ? (codeEl.textContent || codeEl.innerText || "") : "";
  if (!code.trim()) return;

  const runId = _nextRunId();
  const abortController = new AbortController();
  const runState = {
    runId,
    running: true,
    stopping: false,
    abortController,
  };
  _activeRunsByWrapper.set(wrapper, runState);

  _setHeaderRunButtonState(wrapper, true);
  _renderRunningDrawer(wrapper);
  _announceStatus("Running Python code block in OS sandbox.");

  try {
    const res = await fetchBridgeJson("/api/chat/execute-python", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, run_id: runId }),
      timeoutMs: 65000,
      signal: abortController.signal,
    });

    if (_activeRunsByWrapper.get(wrapper) !== runState) {
      return;
    }

    const data = res && res.data && typeof res.data === "object" ? res.data : null;
    if (data && typeof data.status === "string") {
      _renderResultDrawer(wrapper, data);
      if (data.status === "ok") {
        _announceStatus(`Python execution completed in ${_formatElapsed(data.elapsed_ms)}.`);
      } else {
        _announceStatus(data.error || `Python execution finished with status ${data.status}.`, true);
      }
    } else if (!res || !res.ok) {
      const msg = (data && data.error) || (res && res.message) || "Failed to execute Python snippet.";
      _renderResultDrawer(wrapper, {
        status: res && res.status === 503 ? "sandbox_unavailable" : "error",
        error: msg,
        stdout: "",
        stderr: "",
        result: null,
        images: [],
        elapsed_ms: 0,
      });
      _announceStatus(msg, true);
    }
  } catch (err) {
    if (_activeRunsByWrapper.get(wrapper) !== runState) {
      return;
    }
    const msg = err && err.message ? err.message : "Failed to reach local HUGUR bridge.";
    _renderResultDrawer(wrapper, {
      status: "error",
      error: msg,
      stdout: "",
      stderr: "",
      result: null,
      images: [],
      elapsed_ms: 0,
    });
    _announceStatus(msg, true);
  } finally {
    if (_activeRunsByWrapper.get(wrapper) === runState) {
      runState.running = false;
      _setHeaderRunButtonState(wrapper, false);
    }
  }
}

export async function stopPythonCodeBlock(wrapper) {
  if (!wrapper) return;
  const runState = _activeRunsByWrapper.get(wrapper);
  if (!runState || !runState.running || runState.stopping) return;
  runState.stopping = true;

  const statusEl = wrapper.querySelector(".code-exec-status-text");
  if (statusEl) {
    statusEl.textContent = "OS Sandbox · Stopping...";
  }
  _announceStatus("Stopping Python execution.");

  try {
    await fetchBridgeJson("/api/chat/execute-python/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: runState.runId }),
      timeoutMs: 5000,
    });
  } catch (_) {
    try {
      runState.abortController.abort();
    } catch (_) {}
  }
}

export function clearPythonCodeOutput(wrapper) {
  if (!wrapper) return;
  const runState = _activeRunsByWrapper.get(wrapper);
  if (runState && runState.running) {
    stopPythonCodeBlock(wrapper);
  }
  _activeRunsByWrapper.delete(wrapper);
  _setHeaderRunButtonState(wrapper, false);
  const drawer = wrapper.querySelector(".code-exec-drawer");
  if (drawer) {
    drawer.remove();
  }
  const runBtn = wrapper.querySelector(".btn-run-code");
  if (runBtn && typeof runBtn.focus === "function") {
    runBtn.focus();
  }
}

export const HugurPythonRunner = {
  runFromButton(btn) {
    const wrapper = btn && typeof btn.closest === "function" ? btn.closest(".code-block-wrapper") : null;
    if (wrapper) return runPythonCodeBlock(wrapper);
    return undefined;
  },
  stopFromButton(btn) {
    const wrapper = btn && typeof btn.closest === "function" ? btn.closest(".code-block-wrapper") : null;
    if (wrapper) return stopPythonCodeBlock(wrapper);
    return undefined;
  },
  rerunFromButton(btn) {
    const wrapper = btn && typeof btn.closest === "function" ? btn.closest(".code-block-wrapper") : null;
    if (wrapper) return runPythonCodeBlock(wrapper);
    return undefined;
  },
  clearFromButton(btn) {
    const wrapper = btn && typeof btn.closest === "function" ? btn.closest(".code-block-wrapper") : null;
    if (wrapper) clearPythonCodeOutput(wrapper);
  },
  getRunState(wrapper) {
    return wrapper ? _activeRunsByWrapper.get(wrapper) || null : null;
  },
};

if (typeof window !== "undefined") {
  window.HugurPythonRunner = HugurPythonRunner;
}

registerCompatGlobals(
  {
    HugurPythonRunner,
    runPythonCodeBlock,
    stopPythonCodeBlock,
    clearPythonCodeOutput,
  },
  "chat/python_runner.js"
);
