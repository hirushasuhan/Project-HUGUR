/**
 * HUGUR Desktop UI — Multi-Model Compare Mode & Incremental Streaming Markdown UMD Module.
 *
 * Zero-bundler UMD module loaded via local <script> before desktop/ui/app.js in
 * offline/air-gapped builds, and directly importable via `require()` in Node 22 tests.
 */
(function (global) {
  "use strict";

  function _defaultEscapeHtml(text) {
    if (global && global.HugurMarkdownCore && typeof global.HugurMarkdownCore.escapeHtml === "function") {
      return global.HugurMarkdownCore.escapeHtml(text);
    }
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function createCompareMode(deps) {
    const env = deps || global;
    const _streamContainerStates = new WeakMap();
    const _hybridSlotStates = new WeakMap();
    const _streamThinkStates = new WeakMap();
    let _streamingMarkdownClient = null;

    const getDoc = () => (env && env.document) || (global && global.document);
    const getWin = () => (env && env.window) || global;
    const getNav = () => (env && env.navigator) || (global && global.navigator);
    const getDate = () => (env && env.Date) || Date;
    const getPerf = () => (env && env.performance) || (typeof performance !== "undefined" ? performance : undefined);
    const getSetTimeout = () => (env && env.setTimeout) || setTimeout;
    const getClearTimeout = () => (env && env.clearTimeout) || clearTimeout;
    const getRaf = () =>
      (env && env.requestAnimationFrame) ||
      (global && global.requestAnimationFrame) ||
      ((cb) => getSetTimeout()(cb, 16));
    const getCancelRaf = () =>
      (env && env.cancelAnimationFrame) ||
      (global && global.cancelAnimationFrame) ||
      ((id) => getClearTimeout()(id));
    const getFetch = () => (env && env.fetch) || (global && global.fetch);
    const getAbortController = () => (env && env.AbortController) || AbortController;
    const getConsumeSseStream = () =>
      (env && env.consumeSseStream) ||
      (global && global.consumeSseStream) ||
      (global && global.HugurSseStream && global.HugurSseStream.consumeSseStream);

    const escapeHtml = (text) => {
      if (env && typeof env.escapeHtml === "function") return env.escapeHtml(text);
      return _defaultEscapeHtml(text);
    };

    function _getStreamingMarkdownClient() {
      const win = getWin();
      if (
        !_streamingMarkdownClient &&
        win &&
        win.HugurMarkdownCore &&
        typeof win.HugurMarkdownCore.createStreamingParseClient === "function"
      ) {
        _streamingMarkdownClient = win.HugurMarkdownCore.createStreamingParseClient({
          workerUrl: "markdown_worker.js",
        });
      }
      return _streamingMarkdownClient;
    }

    function _invalidateStreamingMarkdownJob(taskId) {
      if (_streamingMarkdownClient && taskId) {
        _streamingMarkdownClient.invalidate(taskId);
      }
    }

    function _cancelStreamingMarkdownJob(taskId) {
      if (_streamingMarkdownClient && taskId) {
        _streamingMarkdownClient.cancel(taskId);
      }
    }

    function resetStreamingContainerState(containerEl) {
      if (!containerEl) return;
      _streamContainerStates.delete(containerEl);
      _hybridSlotStates.delete(containerEl);
      _streamThinkStates.delete(containerEl);
      delete containerEl._hugurLastMode;
      delete containerEl._hugurLastMdRaw;
      if (containerEl.children && containerEl.children.length) {
        for (let i = 0; i < containerEl.children.length; i++) {
          const child = containerEl.children[i];
          _streamContainerStates.delete(child);
          _hybridSlotStates.delete(child);
          _streamThinkStates.delete(child);
          delete child._hugurLastMode;
          delete child._hugurLastMdRaw;
        }
      }
    }

    function _advanceMarkdownStreamBoundary(text, state) {
      const len = text.length;
      let pos = state.scanPos;

      while (pos < len) {
        const nlIdx = text.indexOf("\n", pos);
        if (nlIdx === -1) {
          break;
        }
        const rawEnd = nlIdx > pos && text.charCodeAt(nlIdx - 1) === 13 ? nlIdx - 1 : nlIdx;
        const line = text.slice(pos, rawEnd);
        const lineEnd = nlIdx + 1;

        if (state.inFence) {
          const closeIdx = line.indexOf("```");
          if (closeIdx !== -1) {
            state.inFence = false;
            const afterClose = line.slice(closeIdx + 3);
            if (/```[a-zA-Z0-9_\-]*$/.test(afterClose)) {
              state.inFence = true;
            } else if (!afterClose.trim()) {
              state.committedEnd = lineEnd;
            }
          }
        } else if (/```[a-zA-Z0-9_\-]*$/.test(line)) {
          state.inFence = true;
        } else if (!line.trim()) {
          state.committedEnd = lineEnd;
        }

        pos = lineEnd;
      }

      state.scanPos = pos;
      state.lastText = text;
      return state.committedEnd;
    }

    function _appendHtmlBefore(containerEl, html, beforeNode) {
      if (!html) return;
      const doc = getDoc();
      const tmp = doc.createElement("div");
      tmp.innerHTML = html;
      if (typeof doc.createDocumentFragment === "function") {
        const frag = doc.createDocumentFragment();
        while (tmp.firstChild) {
          frag.appendChild(tmp.firstChild);
        }
        containerEl.insertBefore(frag, beforeNode);
      } else {
        while (tmp.firstChild) {
          containerEl.insertBefore(tmp.firstChild, beforeNode);
        }
      }
    }

    function _renderIncrementalMarkdown(containerEl, raw, opts = {}) {
      const doc = getDoc();
      const win = getWin();
      const formatMd =
        (env && typeof env.formatMarkdown === "function" && env.formatMarkdown) ||
        (win && win.HugurMarkdownCore && typeof win.HugurMarkdownCore.formatMarkdown === "function"
          ? (t) => win.HugurMarkdownCore.formatMarkdown(t)
          : (t) => escapeHtml(t));

      let state = _streamContainerStates.get(containerEl);
      const needsReset =
        !state ||
        state.mode !== "markdown" ||
        !state.tailEl ||
        state.tailEl.parentNode !== containerEl ||
        !raw.startsWith(state.lastText);

      if (needsReset) {
        containerEl.innerHTML = "";
        const tailEl = doc.createElement("div");
        tailEl.className = "stream-md-tail";
        containerEl.appendChild(tailEl);
        state = {
          mode: "markdown",
          committedEnd: 0,
          scanPos: 0,
          inFence: false,
          lastText: "",
          lastTailText: "",
          tailEl,
          activeBlock: null,
        };
        _streamContainerStates.set(containerEl, state);
      }

      if (raw === state.lastText) {
        return;
      }

      const prevCommittedEnd = state.committedEnd;
      const nextCommittedEnd = _advanceMarkdownStreamBoundary(raw, state);
      if (nextCommittedEnd > prevCommittedEnd) {
        const newlyCommitted = raw.slice(prevCommittedEnd, nextCommittedEnd);
        if (state.activeBlock && env && typeof env._updateActiveMarkdownBlock === "function") {
          env._updateActiveMarkdownBlock(state.activeBlock, newlyCommitted, state.tailEl);
          if (
            state.activeBlock.type === "code" &&
            !state.activeBlock.closed &&
            typeof env._trimCodeElementWhitespace === "function"
          ) {
            env._trimCodeElementWhitespace(state.activeBlock.codeEl);
          }
          containerEl.insertBefore(state.activeBlock.rootEl, state.tailEl);
          if (state.activeBlock.afterNodes && state.activeBlock.afterNodes.length) {
            for (let k = 0; k < state.activeBlock.afterNodes.length; k++) {
              containerEl.insertBefore(state.activeBlock.afterNodes[k], state.tailEl);
            }
          }
          state.activeBlock = null;
          state.tailEl.innerHTML = "";
          state.lastTailText = "";
          if (win && win.HugurRichRender && typeof win.HugurRichRender.hydrateContainer === "function") {
            win.HugurRichRender.hydrateContainer(containerEl);
          }
        } else if (newlyCommitted.trim()) {
          const workerClient = opts && opts.workerClient ? opts.workerClient : null;
          const workerThreshold =
            opts && typeof opts.workerCommitThreshold === "number" ? opts.workerCommitThreshold : 512;
          const useWorkerForCommit =
            !!workerClient &&
            typeof workerClient.requestChunkParse === "function" &&
            (typeof workerClient.canUseWorker !== "function" || workerClient.canUseWorker()) &&
            newlyCommitted.length >= workerThreshold;

          if (useWorkerForCommit) {
            const placeholder = doc.createElement("div");
            placeholder.className = "stream-md-committed-pending";
            containerEl.insertBefore(placeholder, state.tailEl);
            const taskKey = (opts && opts.taskId) || "__md_chunk__";
            const isStillValid = opts && typeof opts.isStillValid === "function" ? opts.isStillValid : null;
            workerClient.requestChunkParse(taskKey, newlyCommitted, (html) => {
              if (isStillValid && !isStillValid()) return;
              if (placeholder.parentNode !== containerEl) return;
              if (html) {
                _appendHtmlBefore(containerEl, html, placeholder);
              }
              if (placeholder.parentNode === containerEl) {
                containerEl.removeChild(placeholder);
              }
              if (win && win.HugurRichRender && typeof win.HugurRichRender.hydrateContainer === "function") {
                win.HugurRichRender.hydrateContainer(containerEl);
              }
              if (env && typeof env._scrollMessagesListIfSticky === "function") {
                env._scrollMessagesListIfSticky();
              }
            });
          } else {
            _appendHtmlBefore(containerEl, formatMd(newlyCommitted), state.tailEl);
            if (win && win.HugurRichRender && typeof win.HugurRichRender.hydrateContainer === "function") {
              win.HugurRichRender.hydrateContainer(containerEl);
            }
          }
        }
      }

      const tailText = raw.slice(nextCommittedEnd);
      if (tailText !== state.lastTailText) {
        if (!tailText) {
          state.activeBlock = null;
          state.tailEl.innerHTML = "";
          state.lastTailText = "";
          return;
        }

        if (!state.activeBlock && env && typeof env._createActiveMarkdownBlock === "function") {
          const created = env._createActiveMarkdownBlock(tailText);
          if (created) {
            state.tailEl.innerHTML = "";
            state.tailEl.appendChild(created.rootEl);
            state.activeBlock = created;
          }
        }

        if (state.activeBlock && env && typeof env._updateActiveMarkdownBlock === "function") {
          env._updateActiveMarkdownBlock(state.activeBlock, tailText, state.tailEl);
        } else {
          state.tailEl.innerHTML = formatMd(tailText);
        }
        state.lastTailText = tailText;
      }
    }

    function getAdaptiveStreamRenderIntervalMs(textLength) {
      const len = Number(textLength || 0);
      if (len >= 4096) return 100;
      if (len >= 2048) return 75;
      return 50;
    }

    function _renderCompareMarkdownInto(el, rawText) {
      if (!el) return;
      const txt = String(rawText || "");
      if (env && typeof env.formatMarkdown === "function") {
        el.innerHTML = env.formatMarkdown(txt);
      } else if (env && typeof env.renderMarkdown === "function") {
        el.innerHTML = env.renderMarkdown(txt);
      } else {
        el.textContent = txt;
      }
    }

    function _getCompareColumnDom(cardEl, colIdx) {
      if (!cardEl || !cardEl._compareState) return null;
      const col = cardEl._compareState.columns[colIdx];
      if (!col) return null;
      if (col._dom && col._dom.colEl) {
        return col._dom;
      }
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
    }

    function _renderCompareLiveMarkdownInto(cardEl, colIdx, bodyEl, liveText) {
      if (!bodyEl) return;
      const txt = String(liveText || "");
      const renderInc =
        (env && typeof env._renderIncrementalMarkdown === "function" && env._renderIncrementalMarkdown) ||
        api._renderIncrementalMarkdown;
      if (typeof renderInc !== "function") {
        api._renderCompareMarkdownInto(bodyEl, txt);
        return;
      }
      const state = cardEl && cardEl._compareState ? cardEl._compareState : null;
      const col = state && state.columns ? state.columns[colIdx] : null;
      const expectedTaskId = col && col.taskId ? String(col.taskId) : "";
      const activeJobs = env && env.activeChatJobs;
      const expectedJob = expectedTaskId && activeJobs ? activeJobs.get(expectedTaskId) : null;
      const taskKey = expectedTaskId || `${(state && state.cardId) || "compare"}:col:${colIdx}`;
      const getClient =
        (env && typeof env._getStreamingMarkdownClient === "function" && env._getStreamingMarkdownClient) ||
        api._getStreamingMarkdownClient;
      const workerClient = typeof getClient === "function" ? getClient() : null;
      const isStillValid = () => {
        if (!cardEl) return false;
        if (typeof cardEl.isConnected === "boolean" && !cardEl.isConnected) return false;
        if (!state || cardEl._compareState !== state) return false;
        const currentCol = state.columns[colIdx];
        if (!currentCol || currentCol !== col) return false;
        if (currentCol.status !== "running") return false;
        if (expectedTaskId) {
          if (String(currentCol.taskId || "") !== expectedTaskId) return false;
          if (activeJobs) {
            const activeJob = activeJobs.get(expectedTaskId);
            if (!activeJob || (expectedJob && activeJob !== expectedJob)) return false;
          }
        }
        return true;
      };
      renderInc(bodyEl, txt, {
        taskId: taskKey,
        workerClient,
        isStillValid,
      });
    }

    function _renderCompareColumnStreamTick(cardEl, colIdx) {
      if (!cardEl || !cardEl._compareState) return;
      const state = cardEl._compareState;
      const col = state.columns[colIdx];
      const dom = api._getCompareColumnDom(cardEl, colIdx);
      if (!col || !dom) return;

      if (dom.telEl) {
        const DateCtor = getDate();
        const sec = ((DateCtor.now() - (col.startTime || DateCtor.now())) / 1000).toFixed(1);
        dom.telEl.textContent = `Streaming · ${sec}s`;
      }

      if (dom.bodyEl) {
        const liveText = String(col.text || "");
        if (liveText) {
          api._renderCompareLiveMarkdownInto(cardEl, colIdx, dom.bodyEl, liveText);
        } else {
          api.resetStreamingContainerState(dom.bodyEl);
          dom.bodyEl.innerHTML = `<div class="compare-col-status-line">${escapeHtml(col.phase || "Generating...")}</div>`;
        }
      }
    }

    function _updateCompareCardFooterState(cardEl) {
      if (!cardEl) return;
      const state = cardEl._compareState;
      if (!state) return;
      const mergeBtn =
        state._mergeBtn || (typeof cardEl.querySelector === "function" ? cardEl.querySelector(".compare-merge-btn") : null);
      if (!mergeBtn) return;
      if (!state._mergeBtn) state._mergeBtn = mergeBtn;
      const completedCount = state.columns.filter(
        (c) => c.status === "completed" && String(c.text || "").trim().length > 0
      ).length;
      const anyRunning = state.columns.some((c) => c.status === "running" || c.status === "queued");
      mergeBtn.disabled = completedCount < 2 || anyRunning || Boolean(state.merging);
      mergeBtn.textContent = state.merging ? "Synthesizing..." : "Merge with Council";
    }

    function _renderCompareCouncilSynthesis(cardEl, councilResult) {
      if (!cardEl || !councilResult) return;
      const doc = getDoc();
      const nav = getNav();
      const host = cardEl.querySelector(".compare-council-host");
      if (!host) return;
      const modelsList = Array.isArray(councilResult.models) ? councilResult.models.join(" + ") : "";
      const synthText = String(councilResult.synthesis || councilResult.formatted_markdown || "");
      const agreements = Array.isArray(councilResult.agreements) ? councilResult.agreements : [];
      const disagreements = Array.isArray(councilResult.disagreements) ? councilResult.disagreements : [];

      const block = doc.createElement("div");
      block.className = "compare-council-block";

      const hdr = doc.createElement("div");
      hdr.className = "compare-council-header";
      const badge = doc.createElement("span");
      badge.className = "compare-council-badge";
      badge.textContent = modelsList ? `Model Council Synthesis · ${modelsList}` : "Model Council Synthesis";
      hdr.appendChild(badge);

      const copyBtn = doc.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "compare-col-btn";
      copyBtn.textContent = "Copy";
      copyBtn.addEventListener("click", async () => {
        try {
          await nav.clipboard.writeText(synthText);
          copyBtn.textContent = "Copied";
          getSetTimeout()(() => {
            copyBtn.textContent = "Copy";
          }, 1200);
        } catch (_) {}
      });
      hdr.appendChild(copyBtn);
      block.appendChild(hdr);

      const bodyDiv = doc.createElement("div");
      bodyDiv.className = "compare-council-body";
      api._renderCompareMarkdownInto(bodyDiv, synthText);
      block.appendChild(bodyDiv);

      if (agreements.length > 0 || disagreements.length > 0) {
        const details = doc.createElement("details");
        details.className = "council-collapsible";
        details.style.marginTop = "10px";
        const summary = doc.createElement("summary");
        summary.textContent = `Consensus Matrix (${agreements.length} agreements, ${disagreements.length} divergences)`;
        details.appendChild(summary);
        const listWrap = doc.createElement("div");
        listWrap.style.marginTop = "6px";
        agreements.slice(0, 4).forEach((ag) => {
          const p = doc.createElement("p");
          p.textContent = `✓ ${ag.point || ag.summary || JSON.stringify(ag)}`;
          listWrap.appendChild(p);
        });
        disagreements.slice(0, 4).forEach((dg) => {
          const p = doc.createElement("p");
          p.textContent = `≠ ${dg.topic || dg.point || dg.summary || JSON.stringify(dg)}`;
          listWrap.appendChild(p);
        });
        details.appendChild(listWrap);
        block.appendChild(details);
      }

      host.innerHTML = "";
      host.appendChild(block);
    }

    function _applyCompareColumnUiState(cardEl, colIdx) {
      if (!cardEl || !cardEl._compareState) return;
      const doc = getDoc();
      const nav = getNav();
      const DateCtor = getDate();
      const state = cardEl._compareState;
      const col = state.columns[colIdx];
      const dom = api._getCompareColumnDom(cardEl, colIdx);
      if (!col || !dom || !dom.colEl) return;

      const { colEl, telEl, actionsEl, bodyEl } = dom;
      const isSelected = Boolean(col.turnId && state.selectedTurnId && col.turnId === state.selectedTurnId);
      colEl.classList.toggle("is-selected", isSelected);

      if (telEl) {
        if (col.status === "queued") {
          telEl.textContent = "Queued (VRAM)";
        } else if (col.status === "running") {
          const sec = ((DateCtor.now() - (col.startTime || DateCtor.now())) / 1000).toFixed(1);
          telEl.textContent = `Streaming · ${sec}s`;
        } else if (col.status === "aborted") {
          telEl.textContent = "Stopped";
        } else if (col.status === "error") {
          telEl.textContent = "Error";
        } else {
          const fmtTel =
            env && typeof env._formatCompareTelemetryText === "function"
              ? env._formatCompareTelemetryText(col.telemetry)
              : "";
          telEl.textContent = fmtTel || "Done";
        }
      }

      let actionsChanged = false;
      if (actionsEl) {
        const isActive = col.status === "running" || col.status === "queued";
        const nextMode = isActive ? "active" : "settled";
        const prevMode = (actionsEl.dataset && actionsEl.dataset.compareActionsMode) || "";
        const hadFocus = Boolean(
          doc && doc.activeElement && typeof actionsEl.contains === "function" && actionsEl.contains(doc.activeElement)
        );
        const modelLabel = String(col.model || "model");

        if (prevMode !== nextMode) {
          actionsChanged = true;
          actionsEl.innerHTML = "";
          if (actionsEl.dataset) {
            actionsEl.dataset.compareActionsMode = nextMode;
          }
          if (nextMode === "active") {
            const stopBtn = doc.createElement("button");
            stopBtn.type = "button";
            stopBtn.className = "compare-col-btn compare-btn-stop";
            stopBtn.textContent = "Stop";
            stopBtn.addEventListener("click", () => {
              const currentCol = cardEl._compareState && cardEl._compareState.columns[colIdx];
              if (currentCol && currentCol.taskId) api.stopCompareColumnJob(currentCol.taskId);
            });
            actionsEl.appendChild(stopBtn);
          } else {
            const retryBtn = doc.createElement("button");
            retryBtn.type = "button";
            retryBtn.className = "compare-col-btn compare-btn-retry";
            retryBtn.textContent = "Retry";
            retryBtn.addEventListener("click", () => {
              api.retryCompareColumn(cardEl, colIdx);
            });
            actionsEl.appendChild(retryBtn);

            const copyBtn = doc.createElement("button");
            copyBtn.type = "button";
            copyBtn.className = "compare-col-btn compare-btn-copy";
            copyBtn.textContent = "Copy";
            copyBtn.addEventListener("click", async () => {
              const currentCol = cardEl._compareState && cardEl._compareState.columns[colIdx];
              try {
                await nav.clipboard.writeText((currentCol && currentCol.text) || "");
                copyBtn.textContent = "Copied";
                getSetTimeout()(() => {
                  copyBtn.textContent = "Copy";
                }, 1200);
              } catch (_) {}
            });
            actionsEl.appendChild(copyBtn);

            const contBtn = doc.createElement("button");
            contBtn.type = "button";
            contBtn.className = "compare-col-btn compare-btn-continue";
            contBtn.textContent = "Continue with this";
            contBtn.addEventListener("click", () => {
              const currentCol = cardEl._compareState && cardEl._compareState.columns[colIdx];
              if (currentCol && currentCol.turnId) api.selectCompareWinner(cardEl, currentCol.turnId);
            });
            actionsEl.appendChild(contBtn);
          }
        }

        if (nextMode === "active") {
          const stopBtn = actionsEl.querySelector(".compare-btn-stop");
          if (stopBtn) {
            stopBtn.setAttribute("aria-label", `Stop ${modelLabel}`);
          }
        } else {
          const retryBtn = actionsEl.querySelector(".compare-btn-retry");
          if (retryBtn) {
            retryBtn.title = `Retry ${modelLabel} without changing sibling columns`;
            retryBtn.setAttribute("aria-label", `Retry ${modelLabel}`);
          }

          const copyBtn = actionsEl.querySelector(".compare-btn-copy");
          if (copyBtn) {
            copyBtn.disabled = !String(col.text || "").trim();
            copyBtn.setAttribute("aria-label", `Copy ${modelLabel} reply`);
          }

          const contBtn = actionsEl.querySelector(".compare-btn-continue");
          if (contBtn) {
            contBtn.classList.toggle("is-selected", isSelected);
            contBtn.setAttribute("aria-pressed", isSelected ? "true" : "false");
            contBtn.disabled = !col.turnId || col.status !== "completed";
            contBtn.setAttribute("aria-label", `Continue with this (${modelLabel})`);
          }
        }

        if (hadFocus && prevMode && prevMode !== nextMode) {
          const nextFocusTarget = actionsEl.querySelector("button:not(:disabled)");
          if (nextFocusTarget && typeof nextFocusTarget.focus === "function") {
            nextFocusTarget.focus();
          }
        }
      }

      const isActiveStatus = col.status === "running" || col.status === "queued";
      if (bodyEl) {
        if (col.status === "error") {
          api.resetStreamingContainerState(bodyEl);
          bodyEl.innerHTML = `<div class="compare-col-error">${escapeHtml(col.error || "Model execution failed.")}</div>`;
        } else if (isActiveStatus) {
          const liveText = String(col.text || "");
          if (liveText) {
            api._renderCompareLiveMarkdownInto(cardEl, colIdx, bodyEl, liveText);
          } else {
            api.resetStreamingContainerState(bodyEl);
            bodyEl.innerHTML = `<div class="compare-col-status-line">${escapeHtml(col.phase || (col.status === "queued" ? "Queued (VRAM safety)..." : "Generating..."))}</div>`;
          }
        } else if (col.status === "aborted") {
          api.resetStreamingContainerState(bodyEl);
          const partial = String(col.text || "").trim();
          if (partial) {
            api._renderCompareMarkdownInto(bodyEl, partial + "\n\n*[Generation stopped]*");
          } else {
            bodyEl.innerHTML = `<div class="compare-col-status-line">Generation stopped. Click Retry to run this model again.</div>`;
          }
        } else {
          api.resetStreamingContainerState(bodyEl);
          api._renderCompareMarkdownInto(bodyEl, col.text || "");
        }
      }

      if (actionsChanged) {
        api._updateCompareCardFooterState(cardEl);
      }
    }

    function createCompareTurnCardElement({
      cardId,
      compareGroupId,
      userTurnId,
      topicId,
      sessionId,
      prompt,
      attachments = [],
      columns,
      selectedTurnId = "",
      mergedCouncilResult = null,
    }) {
      const doc = getDoc();
      const DateCtor = getDate();
      const wrapper = doc.createElement("div");
      wrapper.id = cardId;
      wrapper.className = "message assistant compare-turn-message";
      wrapper.setAttribute("data-compare-group-id", compareGroupId || "");
      if (selectedTurnId) {
        wrapper.setAttribute("data-turn-id", selectedTurnId);
      }

      const card = doc.createElement("div");
      card.className = "compare-turn-card";

      const state = {
        cardId,
        compareGroupId: compareGroupId || "",
        userTurnId: userTurnId || "",
        topicId: topicId || "",
        sessionId: sessionId || (env && env.activeSessionId) || "",
        prompt: prompt || "",
        attachments: Array.isArray(attachments) ? [...attachments] : [],
        selectedTurnId: selectedTurnId || "",
        activeTabIndex: 0,
        isTabView: false,
        merging: false,
        columns: columns.map((c) => ({
          model: c.model,
          taskId: c.taskId || "",
          turnId: c.turnId || "",
          status: c.status || "running",
          phase: c.phase || "Connecting...",
          text: c.text || "",
          error: c.error || "",
          telemetry: c.telemetry || null,
          startTime: c.startTime || DateCtor.now(),
        })),
      };
      wrapper._compareState = state;

      const toolbar = doc.createElement("div");
      toolbar.className = "compare-toolbar";
      if (state.columns.length <= 2) {
        toolbar.style.display = "none";
      }

      const pillsWrap = doc.createElement("div");
      pillsWrap.className = "compare-tab-pills";

      const scrollWrap = doc.createElement("div");
      scrollWrap.className = "compare-columns-scroll a11y-scroll-region";
      scrollWrap.tabIndex = 0;
      scrollWrap.setAttribute("role", "region");
      scrollWrap.setAttribute("aria-label", "Model comparison columns");

      const grid = doc.createElement("div");
      grid.className = `compare-columns-grid ${state.columns.length > 2 ? "is-multi-scroll" : ""}`;

      const syncTabViewUi = () => {
        grid.classList.toggle("is-tab-view", state.isTabView);
        const cols = grid.querySelectorAll(".compare-column");
        cols.forEach((cEl, i) => {
          cEl.classList.toggle("is-tab-visible", i === state.activeTabIndex);
        });
        const pills = pillsWrap.querySelectorAll(".compare-tab-pill");
        pills.forEach((pEl, i) => {
          const isActivePill = i === state.activeTabIndex;
          pEl.classList.toggle("is-active", isActivePill);
          pEl.setAttribute("aria-pressed", isActivePill ? "true" : "false");
        });
        const nextToggleLabel = state.isTabView ? "Columns view" : "Tab view";
        if (viewToggleBtn.textContent !== nextToggleLabel) {
          viewToggleBtn.textContent = nextToggleLabel;
        }
        viewToggleBtn.setAttribute("aria-pressed", state.isTabView ? "true" : "false");
      };
      state._syncTabViewUi = syncTabViewUi;

      const safeCardId = String(cardId || compareGroupId || `compare-card-${DateCtor.now()}`).replace(
        /[^a-zA-Z0-9_-]/g,
        "-"
      );

      state.columns.forEach((col, idx) => {
        const pill = doc.createElement("button");
        pill.type = "button";
        pill.className = `compare-tab-pill ${idx === 0 ? "is-active" : ""}`;
        pill.setAttribute("aria-pressed", idx === 0 ? "true" : "false");
        pill.textContent = col.model;
        pill.addEventListener("click", () => {
          state.activeTabIndex = idx;
          syncTabViewUi();
          if (!state.isTabView) {
            const targetCol = grid.querySelector(`.compare-column[data-col-index="${idx}"]`);
            if (targetCol && typeof targetCol.scrollIntoView === "function") {
              targetCol.scrollIntoView({ behavior: "smooth", inline: "start", block: "nearest" });
            }
          }
        });
        pillsWrap.appendChild(pill);

        const modelHeadingId = `${safeCardId}-col-${idx}-model`;
        const colEl = doc.createElement("article");
        colEl.className = `compare-column ${idx === 0 ? "is-tab-visible" : ""}`;
        colEl.setAttribute("data-col-index", String(idx));
        colEl.setAttribute("data-model", col.model);
        colEl.setAttribute("aria-labelledby", modelHeadingId);
        colEl.innerHTML = `
      <div class="compare-col-header">
        <div class="compare-col-meta">
          <span class="compare-col-model" id="${escapeHtml(modelHeadingId)}" title="${escapeHtml(col.model)}">${escapeHtml(col.model)}</span>
          <span class="compare-col-telemetry"></span>
        </div>
        <div class="compare-col-actions"></div>
      </div>
      <div class="compare-col-body"></div>
    `;
        col._dom = {
          colEl,
          telEl: colEl.querySelector(".compare-col-telemetry"),
          actionsEl: colEl.querySelector(".compare-col-actions"),
          bodyEl: colEl.querySelector(".compare-col-body"),
        };
        grid.appendChild(colEl);
      });

      const viewToggleBtn = doc.createElement("button");
      viewToggleBtn.type = "button";
      viewToggleBtn.className = "compare-view-toggle-btn";
      viewToggleBtn.textContent = "Tab view";
      viewToggleBtn.setAttribute("aria-pressed", "false");
      viewToggleBtn.addEventListener("click", () => {
        state.isTabView = !state.isTabView;
        syncTabViewUi();
      });

      toolbar.appendChild(pillsWrap);
      toolbar.appendChild(viewToggleBtn);
      card.appendChild(toolbar);

      scrollWrap.appendChild(grid);
      card.appendChild(scrollWrap);

      const footer = doc.createElement("div");
      footer.className = "compare-footer-bar";
      const hintText =
        state.columns.length === 2
          ? "Pick a reply to continue this branch, or synthesize both."
          : `Pick a reply to continue this branch, or synthesize all ${state.columns.length}.`;
      footer.innerHTML = `
    <span class="compare-footer-hint">${escapeHtml(hintText)}</span>
    <button type="button" class="compare-merge-btn" disabled>Merge with Council</button>
  `;
      const mergeBtn = footer.querySelector(".compare-merge-btn");
      state._mergeBtn = mergeBtn || null;
      if (mergeBtn) {
        mergeBtn.addEventListener("click", () => api.mergeCompareWithCouncil(wrapper));
      }
      card.appendChild(footer);

      const councilHost = doc.createElement("div");
      councilHost.className = "compare-council-host";
      card.appendChild(councilHost);

      wrapper.appendChild(card);

      state.columns.forEach((_, idx) => api._applyCompareColumnUiState(wrapper, idx));
      if (mergedCouncilResult) {
        api._renderCompareCouncilSynthesis(wrapper, mergedCouncilResult);
      }
      return wrapper;
    }

    function renderHydratedCompareTurnCard({
      activeNode,
      siblings,
      mergedCouncilNode,
      userPrompt,
      sessionId,
      metaByTurnId,
    }) {
      const cols = siblings.map((sib) => {
        const localM = metaByTurnId ? metaByTurnId.get(sib.turn_id) || {} : {};
        return {
          model: sib.model || localM.model || "Model",
          turnId: sib.turn_id,
          status: "completed",
          text: sib.content || localM.text || "",
          telemetry: sib.compare_telemetry || localM.compare_telemetry || null,
        };
      });
      let mergedCouncilResult = null;
      if (mergedCouncilNode) {
        const mMeta = metaByTurnId ? metaByTurnId.get(mergedCouncilNode.turn_id) || {} : {};
        mergedCouncilResult = mMeta.council_result || {
          models:
            (mergedCouncilNode.compare_telemetry && mergedCouncilNode.compare_telemetry.models) ||
            cols.map((c) => c.model),
          synthesis: mergedCouncilNode.content || "",
          agreements: [],
          disagreements: [],
        };
      }
      const el = api.createCompareTurnCardElement({
        cardId: `compare-turn-${activeNode.compare_group_id || activeNode.turn_id}`,
        compareGroupId: activeNode.compare_group_id || "",
        userTurnId: activeNode.parent_turn_id || "",
        topicId: activeNode.topic_id || "",
        sessionId,
        prompt: userPrompt,
        columns: cols,
        selectedTurnId: activeNode.turn_id,
        mergedCouncilResult,
      });
      const sig = `${activeNode.compare_group_id || ""}|${activeNode.turn_id || ""}|${siblings.map((s) => s.turn_id).join(",")}|${mergedCouncilNode ? mergedCouncilNode.turn_id : ""}`;
      el.setAttribute("data-compare-sig", sig);
      return el;
    }

    function buildChatSubmitPayload(options = {}) {
      if (env && typeof env.buildChatSubmitPayload === "function") {
        return env.buildChatSubmitPayload(options);
      }
      const doc = getDoc();
      const storage = (env && env.localStorage) || (global && global.localStorage);
      const opts = options && typeof options === "object" ? options : {};
      const promptText = String(opts.prompt ?? "");
      const trimmedLower = promptText.trim().toLowerCase();
      const isCompare = Boolean(opts.compareMode);
      const isTeam = !isCompare && Boolean(opts.isTeam || trimmedLower.startsWith("/swarm"));

      const chkDeepThinkMode = doc && typeof doc.getElementById === "function" ? doc.getElementById("chk-deep-think-mode") : null;
      const chkCouncilMode = doc && typeof doc.getElementById === "function" ? doc.getElementById("chk-chat-council-mode") : null;
      const chkPcControlMode = doc && typeof doc.getElementById === "function" ? doc.getElementById("chk-pc-control-mode") : null;

      const resolvedDeepThink =
        typeof opts.isDeepThink === "boolean"
          ? opts.isDeepThink
          : Boolean(
              (chkDeepThinkMode && chkDeepThinkMode.checked) ||
                trimmedLower.startsWith("/deep") ||
                trimmedLower.startsWith("/tot") ||
                (!isCompare && trimmedLower.startsWith("/swarm"))
            );
      const resolvedCouncil = isCompare
        ? false
        : typeof opts.isCouncil === "boolean"
          ? opts.isCouncil
          : Boolean((chkCouncilMode && chkCouncilMode.checked) || trimmedLower.startsWith("/council"));
      const resolvedPcControl = isCompare
        ? false
        : typeof opts.isPcControl === "boolean"
          ? opts.isPcControl
          : Boolean(chkPcControlMode && chkPcControlMode.checked);

      const uiModeSelect = doc && typeof doc.getElementById === "function" ? doc.getElementById("select-openui-mode") : null;
      const uiModeVal =
        opts.uiMode ||
        (uiModeSelect && uiModeSelect.value) ||
        (storage && typeof storage.getItem === "function" && storage.getItem("hugur_openui_mode")) ||
        "auto";

      const activeInfParams =
        opts.inferenceParams ||
        (typeof env.getActiveSessionInferenceParams === "function"
          ? env.getActiveSessionInferenceParams()
          : {
              temperature: 0.3,
              top_p: 0.9,
              max_tokens: null,
              num_ctx: null,
              custom_system_prompt: "",
              response_format: null,
            });

      const resolvedSessionId = opts.sessionId ?? (env.activeSessionId || "");
      const resolvedProjectPath = opts.projectPath ?? (env.activeProjectPath || "");
      const resolvedCollectionIds = Array.isArray(opts.collectionIds)
        ? [...opts.collectionIds]
        : Array.isArray(env.activeRagCollectionIds)
          ? [...env.activeRagCollectionIds]
          : [];

      const payload = {
        prompt: promptText,
        model: opts.model ?? (env.activeModel || "auto"),
        session_id: resolvedSessionId,
        project_path: resolvedProjectPath,
        is_team_mode: isTeam,
        is_deep_think: resolvedDeepThink,
        is_council_mode: resolvedCouncil,
        pc_control_mode: resolvedPcControl,
        ui_mode: uiModeVal,
        client_surface: "desktop_studio",
        attachments: Array.isArray(opts.attachments) ? opts.attachments : [],
        temperature: activeInfParams.temperature,
        top_p: activeInfParams.top_p,
        max_tokens: activeInfParams.max_tokens,
        num_ctx: activeInfParams.num_ctx,
        repeat_penalty: activeInfParams.repeat_penalty,
        min_p: activeInfParams.min_p,
        top_k: activeInfParams.top_k,
        seed: activeInfParams.seed,
        stop: activeInfParams.stop,
        custom_system_prompt: activeInfParams.custom_system_prompt,
        response_format: activeInfParams.response_format ?? null,
        collection_ids: resolvedCollectionIds,
      };

      if (Array.isArray(opts.models) && opts.models.length > 0) {
        payload.models = [...opts.models];
      }

      const resolvedPresetId = opts.presetId !== undefined ? opts.presetId : env.activePresetId || "";
      if (resolvedPresetId) {
        payload.preset_id = resolvedPresetId;
        const presetObj =
          opts.presetObj !== undefined
            ? opts.presetObj
            : typeof env.getActivePresetObject === "function"
              ? env.getActivePresetObject()
              : null;
        if (presetObj) {
          const defaultParams =
            env.DEFAULT_CHAT_INFERENCE_PARAMS && typeof env.DEFAULT_CHAT_INFERENCE_PARAMS === "object"
              ? env.DEFAULT_CHAT_INFERENCE_PARAMS
              : { temperature: 0.3, top_p: 0.9, max_tokens: null };
          if (
            payload.temperature === defaultParams.temperature &&
            presetObj.temperature !== undefined &&
            presetObj.temperature !== null
          ) {
            payload.temperature = presetObj.temperature;
          }
          if (
            payload.top_p === defaultParams.top_p &&
            presetObj.top_p !== undefined &&
            presetObj.top_p !== null
          ) {
            payload.top_p = presetObj.top_p;
          }
          if (
            (payload.max_tokens === null || payload.max_tokens === undefined) &&
            presetObj.max_tokens !== undefined &&
            presetObj.max_tokens !== null
          ) {
            payload.max_tokens = presetObj.max_tokens;
          }
        }
      }

      if (opts.includeHistory) {
        payload.history = Array.isArray(opts.history) ? opts.history : [];
      }

      const resolvedEphemeral =
        typeof opts.isEphemeral === "boolean"
          ? opts.isEphemeral
          : typeof env.isTemporarySession === "function"
            ? env.isTemporarySession(resolvedSessionId)
            : false;
      if (resolvedEphemeral) {
        payload.ephemeral = true;
      }

      if (opts.hasExplicitParent) {
        payload.parent_turn_id = opts.parentTurnId ?? null;
      }
      if (opts.topicId) {
        payload.topic_id = opts.topicId;
      }
      if (opts.compareGroupId) {
        payload.compare_group_id = opts.compareGroupId;
      }
      if (opts.regenerate) {
        payload.regenerate = true;
      }
      return payload;
    }

    async function dispatchCompareChatRequest(promptToSend, sentAttachments, userMsgRecord) {
      const DateCtor = getDate();
      const AbortCtrl = getAbortController();
      const targetSessionId = env.activeSessionId;
      const modelsToCompare = [...(env.compareModels || [])].slice(0, env.COMPARE_MAX_MODELS || 4);
      const cardId = "compare-" + DateCtor.now();
      const activeInfParams =
        typeof env.getActiveSessionInferenceParams === "function" ? env.getActiveSessionInferenceParams() : {};
      const structuredGuard =
        typeof env.ensureStructuredOutputValidBeforeSend === "function"
          ? env.ensureStructuredOutputValidBeforeSend(activeInfParams)
          : { ok: true };
      if (!structuredGuard.ok) {
        if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
        if (typeof env.renderChatHistorySidebar === "function") env.renderChatHistorySidebar();
        return;
      }

      let effectiveHistory = [];
      try {
        const activeSesObj = (env.chatSessions || []).find((s) => s.id === targetSessionId);
        if (activeSesObj && Array.isArray(activeSesObj.messages) && activeSesObj.messages.length > 0) {
          const userIdx = userMsgRecord ? activeSesObj.messages.lastIndexOf(userMsgRecord) : -1;
          effectiveHistory = env.buildCleanHistoryFromMessages(
            activeSesObj.messages,
            userIdx >= 0 ? userIdx : activeSesObj.messages.length
          );
        } else if (Array.isArray(env.chatHistory)) {
          effectiveHistory = env.chatHistory.filter(
            (m) =>
              m &&
              (m.role === "user" ||
                (m.role === "assistant" && !/^(?:Error:|Server connection error:)/i.test(String(m.content || "").trim())))
          );
        }
      } catch (_) {
        effectiveHistory = [];
      }

      const createCard =
        env && typeof env.createCompareTurnCardElement === "function"
          ? env.createCompareTurnCardElement
          : api.createCompareTurnCardElement;
      const applyUi =
        env && typeof env._applyCompareColumnUiState === "function"
          ? env._applyCompareColumnUiState
          : api._applyCompareColumnUiState;

      const cardEl = createCard({
        cardId,
        compareGroupId: "",
        userTurnId: "",
        topicId: (env.activeDagState && env.activeDagState.activeTopicId) || "",
        sessionId: targetSessionId,
        prompt: promptToSend,
        attachments: sentAttachments,
        columns: modelsToCompare.map((m) => ({
          model: m,
          status: "running",
          phase: "Submitting compare turn...",
          startTime: DateCtor.now(),
        })),
      });
      if (env.messagesList) {
        env.messagesList.querySelectorAll(".message.welcome").forEach((el) => el.remove());
        env.messagesList.appendChild(cardEl);
        if (typeof env._scrollMessagesListToBottom === "function") {
          env._scrollMessagesListToBottom();
        } else {
          env.messagesList.scrollTop = 1e9;
        }
      }

      const payload = buildChatSubmitPayload({
        prompt: promptToSend,
        model: modelsToCompare[0],
        models: modelsToCompare,
        sessionId: targetSessionId,
        projectPath: env.activeProjectPath,
        compareMode: true,
        attachments: sentAttachments,
        includeHistory: true,
        history: effectiveHistory,
        isEphemeral: typeof env.isTemporarySession === "function" && env.isTemporarySession(targetSessionId),
        presetId: typeof env.activePresetId !== "undefined" ? env.activePresetId : "",
        presetObj: typeof env.getActivePresetObject === "function" ? env.getActivePresetObject() : null,
        inferenceParams: activeInfParams,
        collectionIds: [...(env.activeRagCollectionIds || [])],
      });

      try {
        const submitRes = await getFetch()(`${env.API_BASE}/api/chat/submit`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const submitData = await submitRes.json();
        if (!submitRes.ok || !submitData.success || !Array.isArray(submitData.tasks)) {
          const errMsg = submitData.error || "Compare submit failed.";
          cardEl._compareState.columns.forEach((c, idx) => {
            c.status = "error";
            c.error = errMsg;
            applyUi(cardEl, idx);
          });
          if (typeof env.showToast === "function") env.showToast(errMsg, "error", "Compare Failed");
          return;
        }

        cardEl._compareState.compareGroupId = submitData.compare_group_id || "";
        cardEl._compareState.userTurnId = submitData.user_turn_id || "";
        cardEl._compareState.topicId = submitData.topic_id || "";
        cardEl.setAttribute("data-compare-group-id", submitData.compare_group_id || "");

        const streamPromises = submitData.tasks.map((taskInfo, idx) => {
          const col = cardEl._compareState.columns[idx];
          if (!col) return Promise.resolve();
          col.taskId = taskInfo.task_id;
          col.status = taskInfo.queued ? "queued" : "running";
          col.phase = taskInfo.queued
            ? "Queued (VRAM safety) — waiting for local GPU headroom..."
            : `Generating with ${col.model}...`;
          col.startTime = DateCtor.now();
          applyUi(cardEl, idx);

          const jobInfo = {
            taskId: taskInfo.task_id,
            isCompareChild: true,
            compareGroupId: submitData.compare_group_id || "",
            compareCardId: cardId,
            compareColIndex: idx,
            compareModel: col.model,
            sharedUserTurnId: submitData.user_turn_id || "",
            targetSessionId,
            promptToSend,
            userMsgRecord,
            abortController: new AbortCtrl(),
            streamText: "",
            streamOffset: 0,
            startTime: DateCtor.now(),
          };
          env.activeChatJobs.set(taskInfo.task_id, jobInfo);
          return api.streamCompareColumnJob(taskInfo.task_id, cardEl, idx);
        });

        if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
        if (typeof env.renderChatHistorySidebar === "function") env.renderChatHistorySidebar();
        await Promise.allSettled(streamPromises);
        if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
        if (typeof env.renderChatHistorySidebar === "function") env.renderChatHistorySidebar();
      } catch (err) {
        cardEl._compareState.columns.forEach((c, idx) => {
          c.status = "error";
          c.error = (err && err.message) || "Network error during compare submit";
          applyUi(cardEl, idx);
        });
        if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
      }
    }

    async function streamCompareColumnJob(taskId, cardEl, colIdx) {
      const DateCtor = getDate();
      const activeJobs = env.activeChatJobs;
      const jobInfo = activeJobs && activeJobs.get(taskId);
      if (!jobInfo || !cardEl || !cardEl._compareState) return;
      const col = cardEl._compareState.columns[colIdx];
      if (!col) return;

      const applyUi =
        env && typeof env._applyCompareColumnUiState === "function"
          ? env._applyCompareColumnUiState
          : api._applyCompareColumnUiState;

      const nowMs = () => {
        const perf = getPerf();
        return perf && typeof perf.now === "function" ? perf.now() : DateCtor.now();
      };

      let rafId = null;
      let timerId = null;
      let lastRenderAt = 0;
      let dirty = false;
      let finished = false;

      const cancelScheduledRender = () => {
        if (timerId !== null) {
          getClearTimeout()(timerId);
          timerId = null;
        }
        if (rafId !== null) {
          getCancelRaf()(rafId);
          rafId = null;
        }
        dirty = false;
      };

      const commitRender = () => {
        rafId = null;
        if (!dirty || finished) return;
        if (activeJobs.get(taskId) !== jobInfo) return;
        if (col.status !== "running") return;
        dirty = false;
        lastRenderAt = nowMs();
        api._renderCompareColumnStreamTick(cardEl, colIdx);
      };

      const scheduleRafCommit = () => {
        if (rafId !== null || finished) return;
        rafId = getRaf()(commitRender);
      };

      const scheduleRender = () => {
        if (finished) return;
        dirty = true;
        if (rafId !== null || timerId !== null) return;
        const now = nowMs();
        const intervalMs = api.getAdaptiveStreamRenderIntervalMs((col.text || "").length);
        const elapsed = lastRenderAt > 0 ? now - lastRenderAt : intervalMs;
        if (elapsed >= intervalMs) {
          scheduleRafCommit();
        } else {
          const delay = Math.max(0, intervalMs - elapsed);
          timerId = getSetTimeout()(() => {
            timerId = null;
            scheduleRafCommit();
          }, delay);
        }
      };

      const cleanupStreamingState = () => {
        finished = true;
        cancelScheduledRender();
        if (jobInfo._cancelScheduledRender === cancelScheduledRender) {
          jobInfo._cancelScheduledRender = null;
        }
        if (col._cancelScheduledRender === cancelScheduledRender) {
          col._cancelScheduledRender = null;
        }
        api._cancelStreamingMarkdownJob(taskId);
        const dom = api._getCompareColumnDom(cardEl, colIdx);
        if (dom && dom.bodyEl) {
          api.resetStreamingContainerState(dom.bodyEl);
        }
      };

      jobInfo._cancelScheduledRender = cancelScheduledRender;
      col._cancelScheduledRender = cancelScheduledRender;

      try {
        const res = await getFetch()(
          `${env.API_BASE}/api/chat/stream?task_id=${encodeURIComponent(taskId)}&offset=${Number(jobInfo.streamOffset || 0)}`,
          { signal: jobInfo.abortController ? jobInfo.abortController.signal : undefined }
        );
        if (!res.ok || !res.body) {
          throw new Error(`Stream failed (HTTP ${res.status})`);
        }

        const handleEvent = (evName, rawData) => {
          if (!rawData) return;
          let payload = {};
          try {
            payload = JSON.parse(rawData);
          } catch (_) {
            return;
          }
          jobInfo.streamOffset = (jobInfo.streamOffset || 0) + 1;

          if (evName === "phase" && payload.phase) {
            col.phase = payload.phase;
            if (/queued/i.test(payload.phase)) {
              col.status = "queued";
            } else {
              col.status = "running";
            }
            applyUi(cardEl, colIdx);
          } else if (evName === "reset") {
            api._invalidateStreamingMarkdownJob(taskId);
            cancelScheduledRender();
            col.text = "";
            jobInfo.streamText = "";
            const dom = api._getCompareColumnDom(cardEl, colIdx);
            if (dom && dom.bodyEl) {
              api.resetStreamingContainerState(dom.bodyEl);
            }
            applyUi(cardEl, colIdx);
          } else if (evName === "token" && payload.delta) {
            const prevStatus = col.status;
            col.status = "running";
            col.text = (col.text || "") + payload.delta;
            jobInfo.streamText = col.text;
            if (prevStatus !== "running") {
              applyUi(cardEl, colIdx);
            } else {
              scheduleRender();
            }
          } else if (evName === "done") {
            cleanupStreamingState();
            activeJobs.delete(taskId);
            const r = payload.result || {};
            col.status = "completed";
            col.text = r.response || col.text || "";
            col.turnId = r.assistant_turn_id || col.turnId || "";
            col.telemetry = r.compare_telemetry || {
              latency_ms: r.latency_ms || Math.max(1, DateCtor.now() - (col.startTime || DateCtor.now())),
              tokens_per_sec: r.tokens_per_sec || null,
            };
            if (!cardEl._compareState.selectedTurnId && col.turnId) {
              cardEl._compareState.selectedTurnId = col.turnId;
              cardEl.setAttribute("data-turn-id", col.turnId);
            }
            if (r.topic_routing && Array.isArray(r.topic_routing.branches)) {
              const isTargetActive = env.activeSessionId === jobInfo.targetSessionId;
              if (Array.isArray(r.dag_active_path) && r.dag_active_path.length > 0) {
                if (typeof env.syncLocalSessionFromDagPath === "function") {
                  env.syncLocalSessionFromDagPath(jobInfo.targetSessionId, r.dag_active_path, { forceSave: true });
                }
              }
              if (isTargetActive) {
                env.activeDagState = {
                  ...env.activeDagState,
                  sessionId: jobInfo.targetSessionId,
                  activeTopicId: r.topic_routing.topic_id || (env.activeDagState && env.activeDagState.activeTopicId),
                  branches: r.topic_routing.branches,
                  activePath: Array.isArray(r.dag_active_path)
                    ? r.dag_active_path
                    : env.activeDagState && env.activeDagState.activePath,
                };
                if (typeof env.renderBranchesDrawer === "function") env.renderBranchesDrawer();
                if (Array.isArray(r.dag_active_path) && r.dag_active_path.length > 0) {
                  env.chatHistory = r.dag_active_path
                    .filter((n) => n && (n.role === "user" || n.role === "assistant"))
                    .map((n) => ({ role: n.role, content: n.content || "" }));
                }
              }
            }
            applyUi(cardEl, colIdx);
            if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
          } else if (evName === "aborted") {
            cleanupStreamingState();
            activeJobs.delete(taskId);
            col.status = "aborted";
            if (payload.partial_text) col.text = payload.partial_text;
            applyUi(cardEl, colIdx);
            if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
          } else if (evName === "error") {
            cleanupStreamingState();
            activeJobs.delete(taskId);
            col.status = "error";
            col.error = payload.error || "Execution failed";
            applyUi(cardEl, colIdx);
            if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
          }
        };

        const consumeSse = getConsumeSseStream();
        await consumeSse(res.body, {
          signal: jobInfo.abortController ? jobInfo.abortController.signal : undefined,
          flushTailOnEof: true,
          shouldContinue: () => !finished,
          onEvent: (evName, data) => {
            handleEvent(evName, data);
            if (finished) return false;
          },
        });
        if (!finished) {
          cleanupStreamingState();
          activeJobs.delete(taskId);
          if (jobInfo.abortController && jobInfo.abortController.signal && jobInfo.abortController.signal.aborted) {
            col.status = "aborted";
          } else {
            col.status = "error";
            col.error = col.error || "Stream ended unexpectedly";
          }
          applyUi(cardEl, colIdx);
          if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
        }
      } catch (err) {
        const wasAlreadyAborted = col.status === "aborted";
        cleanupStreamingState();
        activeJobs.delete(taskId);
        if (err && err.name === "AbortError") {
          col.status = "aborted";
          if (!wasAlreadyAborted) {
            applyUi(cardEl, colIdx);
          }
        } else {
          col.status = "error";
          col.error = (err && err.message) || "Stream connection interrupted";
          applyUi(cardEl, colIdx);
        }
        if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
      } finally {
        cancelScheduledRender();
        if (jobInfo._cancelScheduledRender === cancelScheduledRender) {
          jobInfo._cancelScheduledRender = null;
        }
        if (col._cancelScheduledRender === cancelScheduledRender) {
          col._cancelScheduledRender = null;
        }
      }
    }

    function stopCompareColumnJob(taskId, options = {}) {
      const doc = getDoc();
      const activeJobs = env.activeChatJobs;
      const jobInfo = activeJobs && activeJobs.get(taskId);
      if (!jobInfo) return;
      if (typeof jobInfo._cancelScheduledRender === "function") {
        try {
          jobInfo._cancelScheduledRender();
        } catch (_) {}
        jobInfo._cancelScheduledRender = null;
      }
      api._cancelStreamingMarkdownJob(taskId);
      try {
        if (jobInfo.abortController) jobInfo.abortController.abort();
      } catch (_) {}
      getFetch()(`${env.API_BASE}/api/chat/stop`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ task_id: taskId }),
      }).catch(() => {});
      activeJobs.delete(taskId);
      const cardEl = doc && typeof doc.getElementById === "function" ? doc.getElementById(jobInfo.compareCardId) : null;
      if (cardEl && cardEl._compareState) {
        const col = cardEl._compareState.columns[jobInfo.compareColIndex];
        if (col) {
          if (typeof col._cancelScheduledRender === "function") {
            try {
              col._cancelScheduledRender();
            } catch (_) {}
            col._cancelScheduledRender = null;
          }
          const dom = api._getCompareColumnDom(cardEl, jobInfo.compareColIndex);
          if (dom && dom.bodyEl) {
            api.resetStreamingContainerState(dom.bodyEl);
          }
          col.status = "aborted";
          api._applyCompareColumnUiState(cardEl, jobInfo.compareColIndex);
        }
      }
      if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
      if (!options.silentToast && typeof env.showToast === "function") {
        env.showToast(`Stopped ${jobInfo.compareModel}`, "info");
      }
    }

    async function retryCompareColumn(cardEl, colIdx) {
      if (!cardEl || !cardEl._compareState) return;
      const DateCtor = getDate();
      const AbortCtrl = getAbortController();
      const activeJobs = env.activeChatJobs;
      const state = cardEl._compareState;
      const col = state.columns[colIdx];
      if (!col) return;

      if (typeof col._cancelScheduledRender === "function") {
        try {
          col._cancelScheduledRender();
        } catch (_) {}
        col._cancelScheduledRender = null;
      }
      if (col.taskId) {
        const prevTaskId = col.taskId;
        const prevJob = activeJobs ? activeJobs.get(prevTaskId) : null;
        if (prevJob) {
          if (typeof prevJob._cancelScheduledRender === "function") {
            try {
              prevJob._cancelScheduledRender();
            } catch (_) {}
            prevJob._cancelScheduledRender = null;
          }
          try {
            if (prevJob.abortController) prevJob.abortController.abort();
          } catch (_) {}
          activeJobs.delete(prevTaskId);
        }
        api._cancelStreamingMarkdownJob(prevTaskId);
      }
      const dom = api._getCompareColumnDom(cardEl, colIdx);
      if (dom && dom.bodyEl) {
        api.resetStreamingContainerState(dom.bodyEl);
      }

      col.taskId = "";
      col.status = "running";
      col.text = "";
      col.error = "";
      col.phase = `Retrying ${col.model}...`;
      col.startTime = DateCtor.now();
      api._applyCompareColumnUiState(cardEl, colIdx);

      const payload = buildChatSubmitPayload({
        prompt: state.prompt,
        model: col.model,
        sessionId: state.sessionId || env.activeSessionId,
        projectPath: env.activeProjectPath,
        compareMode: true,
        attachments: Array.isArray(state.attachments) ? state.attachments : [],
        includeHistory: false,
        hasExplicitParent: true,
        parentTurnId: state.userTurnId || null,
        topicId: state.topicId || "",
        compareGroupId: state.compareGroupId || "",
        regenerate: Boolean(state.userTurnId),
      });

      try {
        const res = await getFetch()(`${env.API_BASE}/api/chat/submit`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.success || !data.task_id) {
          col.status = "error";
          col.error = data.error || "Retry submission failed";
          api._applyCompareColumnUiState(cardEl, colIdx);
          return;
        }
        col.taskId = data.task_id;
        const jobInfo = {
          taskId: data.task_id,
          isCompareChild: true,
          compareGroupId: state.compareGroupId,
          compareCardId: state.cardId,
          compareColIndex: colIdx,
          compareModel: col.model,
          sharedUserTurnId: state.userTurnId,
          targetSessionId: state.sessionId || env.activeSessionId,
          promptToSend: state.prompt,
          abortController: new AbortCtrl(),
          streamText: "",
          streamOffset: 0,
          startTime: DateCtor.now(),
        };
        activeJobs.set(data.task_id, jobInfo);
        if (typeof env.syncSendButtonForActiveSession === "function") env.syncSendButtonForActiveSession();
        await api.streamCompareColumnJob(data.task_id, cardEl, colIdx);
      } catch (err) {
        col.status = "error";
        col.error = (err && err.message) || "Retry request failed";
        api._applyCompareColumnUiState(cardEl, colIdx);
      }
    }

    async function selectCompareWinner(cardEl, turnId) {
      if (!cardEl || !cardEl._compareState || !turnId) return;
      const state = cardEl._compareState;
      state.selectedTurnId = turnId;
      cardEl.setAttribute("data-turn-id", turnId);
      state.columns.forEach((_, idx) => api._applyCompareColumnUiState(cardEl, idx));
      if (typeof env.switchDagBranch === "function") {
        await env.switchDagBranch({ turn_id: turnId });
      }
    }

    async function mergeCompareWithCouncil(cardEl) {
      if (!cardEl || !cardEl._compareState) return;
      const state = cardEl._compareState;
      if (state.merging) return;

      const responses = {};
      state.columns.forEach((c) => {
        if (c.status === "completed" && String(c.text || "").trim()) {
          responses[c.model] = c.text.trim();
        }
      });
      if (Object.keys(responses).length < 2) {
        if (typeof env.showToast === "function") {
          env.showToast("At least 2 completed model replies are required to merge with Council.", "info");
        }
        return;
      }

      state.merging = true;
      api._updateCompareCardFooterState(cardEl);
      try {
        const mergeSessionId = state.sessionId || env.activeSessionId;
        const mergeBody = {
          session_id: mergeSessionId,
          compare_group_id: state.compareGroupId || "",
          user_turn_id: state.userTurnId || "",
          prompt: state.prompt || "",
          responses,
        };
        if (typeof env.isTemporarySession === "function" && env.isTemporarySession(mergeSessionId)) {
          mergeBody.ephemeral = true;
        }
        const res = await getFetch()(`${env.API_BASE}/api/chat/compare/merge`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(mergeBody),
        });
        const data = await res.json();
        if (!res.ok || !data.success || !data.council_result) {
          if (typeof env.showToast === "function") {
            env.showToast(data.error || "Failed to synthesize with Model Council.", "error");
          }
          return;
        }
        api._renderCompareCouncilSynthesis(cardEl, data.council_result);
      } catch (err) {
        if (typeof env.showToast === "function") {
          env.showToast(`Council merge error: ${err.message}`, "error");
        }
      } finally {
        state.merging = false;
        api._updateCompareCardFooterState(cardEl);
      }
    }

    const api = {
      _getStreamingMarkdownClient,
      _invalidateStreamingMarkdownJob,
      _cancelStreamingMarkdownJob,
      resetStreamingContainerState,
      _advanceMarkdownStreamBoundary,
      _appendHtmlBefore,
      _renderIncrementalMarkdown,
      getAdaptiveStreamRenderIntervalMs,
      _renderCompareMarkdownInto,
      _getCompareColumnDom,
      _renderCompareLiveMarkdownInto,
      _renderCompareColumnStreamTick,
      _updateCompareCardFooterState,
      _renderCompareCouncilSynthesis,
      _applyCompareColumnUiState,
      createCompareTurnCardElement,
      renderHydratedCompareTurnCard,
      dispatchCompareChatRequest,
      streamCompareColumnJob,
      stopCompareColumnJob,
      retryCompareColumn,
      selectCompareWinner,
      mergeCompareWithCouncil,
    };

    return api;
  }

  let defaultInstance = createCompareMode(global);

  function bindHost(host) {
    defaultInstance = createCompareMode(host);
    exportToGlobal(defaultInstance);
    return defaultInstance;
  }

  function exportToGlobal(inst) {
    const exportedNames = [
      "_renderCompareMarkdownInto",
      "_getCompareColumnDom",
      "_renderCompareLiveMarkdownInto",
      "_renderCompareColumnStreamTick",
      "_updateCompareCardFooterState",
      "_renderCompareCouncilSynthesis",
      "_applyCompareColumnUiState",
      "createCompareTurnCardElement",
      "renderHydratedCompareTurnCard",
      "dispatchCompareChatRequest",
      "streamCompareColumnJob",
      "stopCompareColumnJob",
      "retryCompareColumn",
      "selectCompareWinner",
      "mergeCompareWithCouncil",
    ];
    for (const name of exportedNames) {
      global[name] = (...args) => inst[name](...args);
      if (typeof globalThis !== "undefined" && globalThis !== global) {
        globalThis[name] = global[name];
      }
    }
  }

  const moduleApi = {
    createCompareMode,
    bindHost,
    get instance() {
      return defaultInstance;
    },
  };

  exportToGlobal(defaultInstance);
  global.HugurCompareMode = moduleApi;
  if (typeof globalThis !== "undefined" && globalThis !== global) {
    globalThis.HugurCompareMode = moduleApi;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = moduleApi;
  }
})(typeof window !== "undefined" ? window : globalThis);
