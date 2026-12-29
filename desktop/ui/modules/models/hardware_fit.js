// HUGUR Studio ES Module: models/hardware_fit.js
import { registerCompatGlobals, defineGlobalState, onDomReady } from "../compat/globals.js";

// =========================================================================
// Shared Hardware Readiness & Model Fit Matrix Cache
// =========================================================================
export const hwFitCache = {
  profile: "auto_balanced",
  deepHardware: null,
  fitMatrix: [],
  fitByModel: new Map(),
  memoryStatus: null,
  lastFetchedAt: 0,
  inFlight: null,
};

export function formatCtxTokens(ctxSize) {
  const n = Number(ctxSize || 0);
  if (!Number.isFinite(n) || n <= 0) return "? ctx";
  if (n >= 1024 && n % 1024 === 0) return `${Math.round(n / 1024)}k ctx`;
  if (n >= 1000) return `${(n / 1000).toFixed(1).replace(/\.0$/, "")}k ctx`;
  return `${n} ctx`;
}

export function formatHwProfileLabel(profile) {
  const p = String(profile || "auto_balanced").toLowerCase();
  const labels = {
    auto_balanced: "Auto Balanced",
    max_context: "Max Context",
    max_speed: "Max Speed",
    qlora_training_guard: "QLoRA Guard",
  };
  return labels[p] || "Auto Balanced";
}

export function formatComputeTierLabel(tier) {
  const t = String(tier || "BALANCED").toUpperCase();
  if (t === "COMPRESSED") return "Compressed Tier";
  if (t === "PERFORMANCE" || t === "HIGH") return "Performance Tier";
  if (t === "BALANCED") return "Balanced Tier";
  return `${t.charAt(0) + t.slice(1).toLowerCase()} Tier`;
}

export function normalizeFitModelKey(name) {
  return String(name || "").trim().toLowerCase();
}

export function lookupModelFit(modelName) {
  const key = normalizeFitModelKey(modelName);
  if (!key) return null;
  if (hwFitCache.fitByModel.has(key)) return hwFitCache.fitByModel.get(key);
  const stripped = key.endsWith(":latest") ? key.slice(0, -7) : `${key}:latest`;
  if (hwFitCache.fitByModel.has(stripped)) return hwFitCache.fitByModel.get(stripped);
  return null;
}

export function formatLiveMemorySummary() {
  const mem = hwFitCache.memoryStatus;
  if (mem && mem.avail_ram_mb != null) {
    const availGb = (Number(mem.avail_ram_mb || 0) / 1024).toFixed(1);
    const vramPart = mem.vram_mb ? `VRAM ${(Number(mem.vram_mb) / 1024).toFixed(1)}G` : "CPU";
    return `RAM ${availGb}G · ${vramPart}`;
  }
  const deep = hwFitCache.deepHardware;
  if (deep) {
    const ramMb = deep.memory
      ? (deep.memory.avail_phys_mb != null ? deep.memory.avail_phys_mb : deep.memory.ram_available_mb)
      : null;
    const gpus = (deep.gpu && deep.gpu.gpus) || [];
    const g0 = gpus[0] || {};
    const ramPart = ramMb != null ? `RAM ${(Number(ramMb) / 1024).toFixed(1)}G` : "RAM --";
    const hasGpuVram = (g0.vram_free_mb != null && Number(g0.vram_free_mb) > 0) || (g0.vram_total_mb != null && Number(g0.vram_total_mb) > 0);
    const vramPart = hasGpuVram && g0.vram_free_mb != null ? `VRAM ${(Number(g0.vram_free_mb) / 1024).toFixed(1)}G` : "CPU";
    return `${ramPart} · ${vramPart}`;
  }
  const pillText = document.getElementById("header-memory-text");
  return (pillText && pillText.textContent) || "RAM --";
}

export function renderHardwareReadinessSummary() {
  const deep = hwFitCache.deepHardware || {};
  const tier = (deep.budget && deep.budget.compute_tier) || "BALANCED";
  const spillRisk = deep.vram_spillover_risk != null ? deep.vram_spillover_risk : deep.wddm_spillover_risk;
  const spillTag = _detectedPlatformOs === "windows" ? " · WDDM Spill" : " · VRAM Spill";
  const tierLabel = `${formatComputeTierLabel(tier)}${spillRisk ? spillTag : ""}`;

  const profSel = document.getElementById("setting-hw-profile");
  if (profSel && hwFitCache.profile && profSel.value !== hwFitCache.profile) {
    profSel.value = hwFitCache.profile;
  }

  const tierBadge = document.getElementById("hw-compute-tier-badge");
  if (tierBadge) {
    tierBadge.textContent = tierLabel;
    tierBadge.className = "badge hw-tier-pill " + (tier === "COMPRESSED" ? "badge-unverified" : "badge-subtle");
  }

  const advEl = document.getElementById("hw-inline-advisory");
  if (advEl) {
    const advs = Array.isArray(deep.advisories) ? deep.advisories : [];
    if (advs.length > 0) {
      advEl.textContent = advs.join(" | ");
      advEl.classList.remove("hidden");
      advEl.classList.add("warn");
    } else {
      advEl.textContent = "";
      advEl.classList.add("hidden");
      advEl.classList.remove("warn");
    }
  }

  // Update concise read-only Settings summary
  const settingsProfEl = document.getElementById("settings-hw-profile-summary");
  if (settingsProfEl) {
    settingsProfEl.textContent = formatHwProfileLabel(hwFitCache.profile);
  }
  const settingsTierEl = document.getElementById("settings-hw-tier-summary");
  if (settingsTierEl) {
    settingsTierEl.textContent = tierLabel;
  }
  const settingsModelsEl = document.getElementById("settings-hw-models-summary");
  if (settingsModelsEl) {
    const count = hwFitCache.fitMatrix.length;
    settingsModelsEl.textContent = count > 0
      ? `${count} local model${count === 1 ? "" : "s"} sized in Model Manager.`
      : "Per-model VRAM fit & KV sizing available in Model Manager.";
  }
}

export async function refreshHardwareFitCache({ profileOverride = null, force = false } = {}) {
  const now = Date.now();
  if (!force && !profileOverride && hwFitCache.inFlight) {
    return hwFitCache.inFlight;
  }
  if (!force && !profileOverride && hwFitCache.lastFetchedAt > 0 && (now - hwFitCache.lastFetchedAt) < 8000) {
    return hwFitCache;
  }

  const profSel = document.getElementById("setting-hw-profile");
  const requestedProf = profileOverride || hwFitCache.profile || (profSel && profSel.value) || "auto_balanced";

  const task = (async () => {
    try {
      const deepRes = await fetch(`${API_BASE}/api/hardware/deep_status`);
      const deepData = await deepRes.json();
      const effectiveProf = profileOverride || (deepData && deepData.profile) || requestedProf || "auto_balanced";
      const fitRes = await fetch(`${API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(effectiveProf)}`);
      const fitData = await fitRes.json();

      hwFitCache.profile = effectiveProf;
      if (deepData && deepData.deep_hardware) {
        hwFitCache.deepHardware = deepData.deep_hardware;
      }
      const rows = (fitData && Array.isArray(fitData.matrix)) ? fitData.matrix : [];
      hwFitCache.fitMatrix = rows;
      hwFitCache.fitByModel = new Map();
      rows.forEach((row) => {
        const key = normalizeFitModelKey(row.model || row.model_id || row.name);
        if (key) hwFitCache.fitByModel.set(key, row);
      });
      hwFitCache.lastFetchedAt = Date.now();

      renderHardwareReadinessSummary();
      if (Array.isArray(availableModels) && availableModels.length > 0) {
        renderInstalledModels(availableModels);
        populateModelSelectors(availableModels);
      } else {
        populateModelSelectors(availableModels || []);
      }
    } catch (_) {
      // Non-blocking fallback: preserve any existing cached state
    } finally {
      hwFitCache.inFlight = null;
    }
    return hwFitCache;
  })();

  hwFitCache.inFlight = task;
  return task;
}

export function setupHardwareReadinessControls() {
  const profSel = document.getElementById("setting-hw-profile");
  if (profSel && !profSel._boundHwProf) {
    profSel._boundHwProf = true;
    profSel.addEventListener("change", async () => {
      const nextProf = profSel.value;
      try {
        const r = await fetch(`${API_BASE}/api/hardware/tune_profile`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ profile: nextProf }),
        });
        const j = await r.json();
        if (!r.ok || !j.success) throw new Error(j.error || "Profile update failed");
        hwFitCache.profile = nextProf;
        await refreshHardwareFitCache({ profileOverride: nextProf, force: true });
        showToast(`KV & Context Profile set to ${formatHwProfileLabel(nextProf)}`, "success");
      } catch (err) {
        showToast(`Could not save profile: ${err.message}`, "error");
      }
    });
  }

  const btnSettingsOpenModels = document.getElementById("btn-settings-open-models");
  if (btnSettingsOpenModels && !btnSettingsOpenModels._boundOpenModels) {
    btnSettingsOpenModels._boundOpenModels = true;
    btnSettingsOpenModels.addEventListener("click", async () => {
      switchTab("models");
      if (typeof switchHubTab === "function") {
        switchHubTab("local");
      }
      const activeLocalGguf = _findActiveLocalGgufModel();
      if (activeLocalGguf && typeof openModelLoadSettingsDrawer === "function") {
        await openModelLoadSettingsDrawer(activeLocalGguf);
      }
    });
  }

  const btnOpenHw = document.getElementById("btn-open-hw-inspector");
  if (btnOpenHw && !btnOpenHw._boundHw) {
    btnOpenHw._boundHw = true;
    btnOpenHw.addEventListener("click", async () => {
      window.__HUGUR_API_BASE__ = API_BASE;
      if (window.HugurMcpAppHost && typeof window.HugurMcpAppHost.openPane === "function") {
        try {
          const profSelEl = document.getElementById("setting-hw-profile");
          const activeProf = (profSelEl && profSelEl.value) || hwFitCache.profile || "auto_balanced";
          const [deepRes, fitRes] = await Promise.all([
            fetch(`${API_BASE}/api/hardware/deep_status`),
            fetch(`${API_BASE}/api/hardware/model_fit_matrix?profile=${encodeURIComponent(activeProf)}`),
          ]);
          const deepData = await deepRes.json();
          const fitData = await fitRes.json();
          const payload = {
            ...(deepData.deep_hardware || hwFitCache.deepHardware || {}),
            profile: deepData.profile || activeProf,
            sidecar_slots: (deepData.sidecar_telemetry && deepData.sidecar_telemetry.slots) || [],
            fit_matrix: fitData.matrix || [],
          };
          await window.HugurMcpAppHost.openPane("ui://hugur/hardware-resource-inspector", payload);
        } catch (err) {
          showToast(`Hardware Inspector error: ${err.message}`, "error");
        }
      }
    });
  }
}

export async function loadInstalledModels() {
  const res = await fetchBridgeJson("/api/system/preflight");
  if (res.ok && res.data && res.data.models) {
    const data = res.data;
    availableModels = data.models.installed || [];
    serverVisionReady = Boolean(data.models.vision_ready);
    if (typeof data.models.active_context_window === "number" && data.models.active_context_window >= 2048) {
      serverContextWindow = data.models.active_context_window;
    } else if (data.models.active_context_window) {
      serverContextWindow = Number(data.models.active_context_window) || serverContextWindow;
    }
    const ollamaOffline = Boolean(data.ollama && data.ollama.running === false);

    if (ollamaOffline && availableModels.length === 0 && installedModelsList) {
      renderPanelErrorState(installedModelsList, {
        message: "Local Ollama engine is offline. Start Ollama and retry to view installed models.",
        onRetry: loadInstalledModels,
        panelKey: "installed-models",
        variant: "warning",
      });
    } else {
      BridgeConnectionStore.clearFailedPanel("installed-models");
      renderInstalledModels(availableModels);
    }

    populateModelSelectors(availableModels);
    BridgeConnectionStore.clearFailedPanel("recommended-models");
    renderRecommendedModels(data.models.recommended || []);
    updateAttachmentCapabilities();
    if (data.models.storage) {
      const freeDisplay = document.getElementById("storage-free-display");
      if (freeDisplay) {
        freeDisplay.textContent = `${data.models.storage.free_gb} GB Free (${data.models.storage.drive})`;
      }
      refreshHardwareFitCache({ force: true });
    }
    return;
  }

  console.error("Models fetch error:", res.message || res.status);
  if (installedModelsList) {
    renderPanelErrorState(installedModelsList, {
      message: formatPanelErrorMessage("installed models", res),
      onRetry: loadInstalledModels,
      panelKey: "installed-models",
    });
  }
  if (recommendedModelsGrid && (recommendedModelsGrid.querySelector(".loading-spinner") || recommendedModelsGrid.children.length === 0)) {
    renderPanelErrorState(recommendedModelsGrid, {
      message: formatPanelErrorMessage("recommended models", res),
      onRetry: loadRecommendedModels,
      panelKey: "recommended-models",
    });
  }
}

export function formatHfDownloads(count) {
  const n = Number(count) || 0;
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M downloads`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k downloads`;
  return `${n} downloads`;
}

export function getFitBadgeClass(badge) {
  const b = (badge || "").toUpperCase();
  if (b === "GPU_FULL") return "fit-badge-gpu-full";
  if (b === "LOW_HEADROOM_WARN") return "fit-badge-warn";
  return "fit-badge-hybrid";
}

export async function loadExternalGgufRoots() {
  const bar = document.getElementById("linked-gguf-roots-bar");
  if (!bar) return;
  try {
    const res = await fetch(`${API_BASE}/api/models/gguf_roots`);
    const data = await res.json();
    renderExternalGgufRoots(data.roots || []);
  } catch (err) {
    console.warn("Failed to load external GGUF roots:", err);
  }
}

export function renderExternalGgufRoots(roots) {
  const bar = document.getElementById("linked-gguf-roots-bar");
  if (!bar) return;
  bar.innerHTML = "";
  (roots || []).forEach((r) => {
    const chip = document.createElement("span");
    chip.className = "gguf-root-chip";
    const count = Number(r.gguf_count) || 0;
    const label = document.createElement("span");
    label.textContent = `${r.path} · ${count} GGUF${count === 1 ? "" : "s"}`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gguf-root-chip-unlink";
    btn.title = "Unlink folder (keeps original files on disk)";
    btn.setAttribute("aria-label", `Unlink ${r.path}`);
    btn.textContent = "×";
    btn.addEventListener("click", () => unlinkExternalGgufFolder(r.path));
    chip.appendChild(label);
    chip.appendChild(btn);
    bar.appendChild(chip);
  });
}

export async function importExternalGgufFolder(targetPath) {
  const res = await fetch(`${API_BASE}/api/models/import_gguf`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: targetPath, action: "link_root", runtime: "llamacpp" }),
  });
  const data = await res.json();
  if (!res.ok || !data.success) {
    showToast(data.error || "Failed to import local GGUF folder.", "error", "Import Rejected");
    return;
  }
  const importedCount = (data.imported || []).length;
  const rejectedCount = (data.rejected || []).length;
  let msg = `Linked ${importedCount} GGUF model${importedCount === 1 ? "" : "s"} from ${data.root} (zero-copy).`;
  if (rejectedCount > 0) {
    const reasons = data.rejected.slice(0, 2).map((r) => `${r.filename}: ${r.error}`).join("; ");
    msg += ` Skipped ${rejectedCount} invalid file(s): ${reasons}`;
  }
  showToast(msg, rejectedCount > 0 ? "warning" : "success", "Local GGUF Linked");
  renderExternalGgufRoots(data.roots || []);
  await loadInstalledModels();
}

export async function unlinkExternalGgufFolder(rootPath) {
  try {
    const res = await fetch(`${API_BASE}/api/models/gguf_roots?path=${encodeURIComponent(rootPath)}`, {
      method: "DELETE",
    });
    const data = await res.json();
    if (res.ok && data.success) {
      showToast(`Unlinked '${rootPath}'. Original files were not modified.`, "info", "Folder Unlinked");
      renderExternalGgufRoots(data.roots || []);
      await loadInstalledModels();
    } else {
      showToast(data.error || "Failed to unlink folder.", "error");
    }
  } catch (err) {
    showToast(`Error unlinking folder: ${err.message}`, "error");
  }
}

export async function runHuggingFaceModelSearch(query) {
  const resultsEl = document.getElementById("hf-search-results");
  const offlineNotice = document.getElementById("hf-offline-notice");
  const offlineText = document.getElementById("hf-offline-notice-text");
  const btnSearch = document.getElementById("btn-hf-search");
  if (!resultsEl) return;

  if (btnSearch) btnSearch.disabled = true;
  if (offlineNotice) offlineNotice.classList.add("hidden");
  resultsEl.innerHTML = `<div class="loading-spinner">Searching Hugging Face GGUF models...</div>`;

  try {
    const res = await fetch(`${API_BASE}/api/models/search?q=${encodeURIComponent(query || "")}`);
    const data = await res.json();
    if (data.offline) {
      if (offlineNotice) offlineNotice.classList.remove("hidden");
      if (offlineText) offlineText.textContent = data.error || "Offline Mode is active. Enable Internet to search Hugging Face.";
      resultsEl.innerHTML = "";
      return;
    }
    if (!res.ok || !data.success) {
      resultsEl.innerHTML = `<div class="text-muted text-xs font-mono">${escapeHtml(data.error || "Search failed.")}</div>`;
      return;
    }
    renderHuggingFaceSearchResults(data.results || []);
  } catch (err) {
    resultsEl.innerHTML = `<div class="text-muted text-xs font-mono">Search error: ${escapeHtml(err.message)}</div>`;
  } finally {
    if (btnSearch) btnSearch.disabled = false;
  }
}

export function renderHuggingFaceSearchResults(repos) {
  const resultsEl = document.getElementById("hf-search-results");
  if (!resultsEl) return;
  resultsEl.innerHTML = "";
  if (!repos || repos.length === 0) {
    resultsEl.innerHTML = `<div class="text-muted text-xs font-mono">No matching Hugging Face GGUF repositories found.</div>`;
    return;
  }

  repos.forEach((repo) => {
    const item = document.createElement("div");
    item.className = "hf-repo-item";
    item.dataset.repoId = repo.repo_id;

    const paramHtml = repo.param_badge
      ? `<span class="hf-param-pill">${escapeHtml(repo.param_badge)}</span>`
      : "";

    const headerBtn = document.createElement("button");
    headerBtn.type = "button";
    headerBtn.className = "hf-repo-header";
    headerBtn.innerHTML = `
      <span class="hf-repo-left">
        <svg class="hf-repo-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18l6-6-6-6"></path></svg>
        <span class="hf-repo-id">${escapeHtml(repo.repo_id)}</span>
        ${paramHtml}
      </span>
      <span class="hf-repo-meta">
        <span>${escapeHtml(formatHfDownloads(repo.downloads))}</span>
        <span>GGUF</span>
      </span>
    `;

    const filesContainer = document.createElement("div");
    filesContainer.className = "hf-quant-table hidden";

    let loaded = false;
    headerBtn.addEventListener("click", async () => {
      const willExpand = !item.classList.contains("expanded");
      item.classList.toggle("expanded", willExpand);
      filesContainer.classList.toggle("hidden", !willExpand);
      if (willExpand && !loaded) {
        loaded = true;
        filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">Loading GGUF quantizations &amp; VRAM fit...</span></div>`;
        try {
          const res = await fetch(`${API_BASE}/api/models/hf_files?repo_id=${encodeURIComponent(repo.repo_id)}`);
          const data = await res.json();
          if (data.offline) {
            const offlineNotice = document.getElementById("hf-offline-notice");
            if (offlineNotice) offlineNotice.classList.remove("hidden");
            filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">${escapeHtml(data.error || "Offline Mode active.")}</span></div>`;
            loaded = false;
            return;
          }
          if (!res.ok || !data.success) {
            filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">${escapeHtml(data.error || "Failed to load files.")}</span></div>`;
            loaded = false;
            return;
          }
          renderHuggingFaceQuantRows(filesContainer, repo.repo_id, data.files || []);
        } catch (err) {
          filesContainer.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">Error: ${escapeHtml(err.message)}</span></div>`;
          loaded = false;
        }
      }
    });

    item.appendChild(headerBtn);
    item.appendChild(filesContainer);
    resultsEl.appendChild(item);
  });
}

export function renderHuggingFaceQuantRows(container, repoId, files) {
  container.innerHTML = "";
  if (!files || files.length === 0) {
    container.innerHTML = `<div class="hf-quant-row"><span class="text-muted text-xs font-mono">No single-file .gguf weights found in this repository.</span></div>`;
    return;
  }

  files.forEach((f, idx) => {
    const row = document.createElement("div");
    row.className = "hf-quant-row";
    const badge = f.fit_badge || "HYBRID";
    const badgeCls = getFitBadgeClass(badge);
    const btnCls = idx === 0 && badge === "GPU_FULL" ? "btn btn-primary btn-xs" : "btn btn-secondary btn-xs";
    const sizeText = f.size_gb ? `${Number(f.size_gb).toFixed(2)} GB` : "-- GB";

    row.innerHTML = `
      <div class="hf-quant-info">
        <span class="hf-quant-label" title="${escapeHtml(f.filename)}">${escapeHtml(f.quantization || "GGUF")}</span>
        <span class="hf-quant-size">${escapeHtml(sizeText)}</span>
        <span class="fit-badge ${badgeCls}" title="${escapeHtml(f.advisory || f.fit_mode || badge)}">${escapeHtml(badge)}</span>
      </div>
      <button type="button" class="${btnCls} btn-hf-install-quant">Install</button>
    `;

    const installBtn = row.querySelector(".btn-hf-install-quant");
    if (installBtn) {
      installBtn.addEventListener("click", () => {
        const slug = (f.filename || "").replace(/\.gguf$/i, "").toLowerCase();
        startModelDownload(
          {
            tag: slug,
            name: f.filename,
            hf_url: f.download_url,
            repo_id: repoId,
            filename: f.filename,
            size_bytes: f.size_bytes || 0,
            size: sizeText,
          },
          currentInstallTargetPath || ""
        );
      });
    }
    container.appendChild(row);
  });
}

export function renderInstalledModels(models) {
  if (!installedModelsList) return;
  let focusSnapshot = null;
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  if (activeEl && typeof installedModelsList.contains === "function" && installedModelsList.contains(activeEl)) {
    const focusedBtn = typeof activeEl.closest === "function" ? activeEl.closest("button") : activeEl;
    const targetEl = focusedBtn || activeEl;
    const actionClasses = [
      "btn-activate-model",
      "btn-optimize-activate-model",
      "btn-unload-model",
      "btn-delete-model",
      "btn-unlink-model",
    ];
    const matchedAction = actionClasses.find(
      (cls) => targetEl.classList && typeof targetEl.classList.contains === "function" && targetEl.classList.contains(cls)
    ) || "";
    const parentCard = typeof targetEl.closest === "function" ? targetEl.closest(".model-card") : null;
    const modelName = (typeof targetEl.getAttribute === "function" && targetEl.getAttribute("data-name"))
      || (parentCard && parentCard.dataset ? parentCard.dataset.modelName : "")
      || "";
    const sourceRoot = (typeof targetEl.getAttribute === "function" && targetEl.getAttribute("data-root"))
      || (parentCard && parentCard.dataset ? parentCard.dataset.sourceRoot : "")
      || "";
    focusSnapshot = {
      actionClass: matchedAction,
      modelName,
      sourceRoot,
    };
  }
  installedModelsList.innerHTML = "";
  const managedModels = (models || []).filter((m) => !m.external);
  const badgeEl = document.getElementById("hub-local-count-badge");
  if (badgeEl) {
    badgeEl.textContent = String((models || []).length);
  }
  if (managedModels.length === 0) {
    installedModelsList.innerHTML = `<div class="hub-empty-state">No Ollama or managed models installed yet. Browse Discover or pull a tag in Download Queue.</div>`;
    return;
  }

  managedModels.forEach((m) => {
    const fit = lookupModelFit(m.name);
    const fitInfo = fit ? formatFitModeInfo(fit.fit_mode) : null;
    const fitModeUpper = String((fit && fit.fit_mode) || "").toUpperCase();
    const isLowHeadroom = fitModeUpper === "LOW_HEADROOM_WARN";
    const isInvalidGguf = fitModeUpper === "INVALID_GGUF";
    const isCpuOnly = fitModeUpper === "CPU_RAM_ONLY";

    const residentInfo =
      (typeof _getResidentEngineForModel === "function"
        ? _getResidentEngineForModel(
            m.name,
            typeof _lastRuntimeSnapshot !== "undefined" ? _lastRuntimeSnapshot : null
          )
        : null) ||
      (typeof getResidentModelEntry === "function"
        ? getResidentModelEntry(m.name, _latestMemoryStatus)
        : null);
    const isResident = Boolean(residentInfo);
    const vramMb = residentInfo ? Number(residentInfo.vram_mb || 0) : 0;
    const vramLabel = vramMb > 0 ? `${(vramMb / 1024).toFixed(1)} GB VRAM` : "";

    const card = document.createElement("div");
    card.className = `model-card ${m.is_active ? "active" : ""}`;
    if (card.dataset) {
      card.dataset.modelName = m.name || "";
      if (m.source_root) card.dataset.sourceRoot = m.source_root;
    }
    const isExternal = !!m.is_external;
    const isGguf = (m.runtime || "").toLowerCase().includes("llama.cpp");
    const sizeVal = m.file_size_gb || m.size_gb || 0;
    const metaParts = [`${sizeVal} GB`];
    if (isGguf) metaParts.push("llama.cpp");
    else if (m.model_type !== "image") metaParts.push("Ollama Engine");
    if (m.arch) metaParts.push(m.arch);
    if (isExternal) metaParts.push("Imported");
    if (m.native_ctx) metaParts.push(`Context ${m.native_ctx}`);
    if (vramLabel) metaParts.push(vramLabel);

    let metaText = metaParts.join(" · ");
    if (fit) {
      if (isInvalidGguf) {
        metaText = `${sizeVal} GB · Invalid GGUF metadata`;
      } else {
        const ctxStr = formatCtxTokens(fit.recommended_ctx_size);
        const kvGb = Number(fit.kv_cache_gb ?? 0).toFixed(1);
        const kvDtype = fit.kv_dtype || "q8_0";
        const totalLayers = fit.arch && fit.arch.num_layers != null ? fit.arch.num_layers : null;
        const actualLayers = fit.offload_layers_actual != null
          ? fit.offload_layers_actual
          : (fitModeUpper === "GPU_FULL" && totalLayers != null ? totalLayers : fit.n_gpu_layers);
        const layersStr = isLowHeadroom
          ? "Reclaim recommended"
          : (isCpuOnly
            ? "CPU / RAM only"
            : (totalLayers != null ? `${actualLayers}/${totalLayers} GPU layers` : `${actualLayers ?? "?"} GPU layers`));
        metaText = `${sizeVal} GB · ${ctxStr} · KV ${kvGb} GB (${kvDtype}) · ${layersStr}`;
      }
      if (vramLabel) metaText += ` · ${vramLabel}`;
    }

    const statusBadge = m.is_active
      ? `<span class="active-badge">Active</span>`
      : (isExternal ? `<span class="imported-badge">Imported</span>` : "");

    const removeBtnHtml = isExternal
      ? `<button class="btn btn-sm btn-unlink-model" data-root="${escapeHtml(m.source_root || "")}" title="Unlink external folder without deleting files on disk">Unlink Folder</button>`
      : `<button class="btn btn-sm btn-delete-model" data-name="${escapeHtml(m.name)}" title="Uninstall and remove model to free disk space">
          <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
          Uninstall
        </button>`;

    card.innerHTML = `
      <div class="model-card-header">
        <span class="model-name font-mono-target">${escapeHtml(m.name)}</span>
        <div class="model-card-badges">
          ${isResident ? `<span class="resident-badge" title="${escapeHtml(vramLabel || "Loaded in GPU/RAM memory")}">Resident</span>` : ""}
          ${statusBadge}
          ${fitInfo ? `<span class="model-fit-badge ${fitInfo.cssClass}" title="${escapeHtml(fit.advisory || fitInfo.label)}">${escapeHtml(fitInfo.label)}</span>` : ""}
        </div>
      </div>
      <div class="model-meta model-fit-details font-mono-target">
        <span>${escapeHtml(metaText)}</span>
      </div>
      <div class="model-actions">
        ${!m.is_active ? (isLowHeadroom
          ? `<button type="button" class="btn btn-secondary btn-sm btn-optimize-activate-model" data-name="${escapeHtml(m.name)}" title="Free idle RAM/VRAM via Memory Optimizer before activating this model">Optimize &amp; Activate</button>`
          : `<button type="button" class="btn btn-primary btn-sm btn-activate-model" data-name="${escapeHtml(m.name)}">Activate</button>`) : ""}
        ${(isGguf || String(m.name || "").toLowerCase().endsWith(".gguf") || String(m.path || "").toLowerCase().endsWith(".gguf"))
          ? `<button type="button" class="btn btn-secondary btn-sm btn-load-settings-model" data-name="${escapeHtml(m.name)}" title="Configure context length, GPU offload layers, KV cache, Idle TTL, and Auto-Evict">Load Settings</button>`
          : ""}
        ${isResident ? `<button type="button" class="btn btn-secondary btn-sm btn-unload-model" data-name="${escapeHtml(m.name)}" aria-label="Unload ${escapeHtml(m.name)} from memory" title="Unload this model from VRAM without uninstalling from disk">
          <svg class="btn-icon-xs" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 5 5 14 19 14 12 5"></polygon><line x1="5" x2="19" y1="19" y2="19"></line></svg>
          <span>Unload</span>
        </button>` : ""}
        ${removeBtnHtml}
      </div>
    `;

    const loadSettingsBtn = card.querySelector(".btn-load-settings-model");
    if (loadSettingsBtn) {
      loadSettingsBtn.addEventListener("click", async () => {
        if (typeof openModelLoadSettingsDrawer === "function") {
          await openModelLoadSettingsDrawer(m.name);
        }
      });
    }

    const actBtn = card.querySelector(".btn-activate-model");
    if (actBtn) {
      actBtn.addEventListener("click", async () => {
        await switchModel(m.name);
      });
    }

    const optActBtn = card.querySelector(".btn-optimize-activate-model");
    if (optActBtn) {
      optActBtn.addEventListener("click", async () => {
        optActBtn.disabled = true;
        optActBtn.textContent = "Optimizing...";
        try {
          await executeMemoryOptimization({ stopAllEngines: true });
          await switchModel(m.name);
        } finally {
          optActBtn.disabled = false;
          optActBtn.textContent = "Optimize & Activate";
        }
      });
    }

    const unloadBtn = card.querySelector(".btn-unload-model");
    if (unloadBtn) {
      unloadBtn.addEventListener("click", async () => {
        const eng = (residentInfo && residentInfo.engine) ? String(residentInfo.engine) : "ollama";
        const targetModel = eng === "ollama" ? String(m.name || "") : "";
        await ejectLocalEngine(eng, targetModel, unloadBtn);
      });
    }

    const unlinkBtn = card.querySelector(".btn-unlink-model");
    if (unlinkBtn) {
      unlinkBtn.addEventListener("click", async () => {
        const root = unlinkBtn.getAttribute("data-root");
        if (root) await unlinkExternalGgufFolder(root);
      });
    }

    const delBtn = card.querySelector(".btn-delete-model");
    if (delBtn) {
      delBtn.addEventListener("click", () => {
        openDeleteModelModal(m, delBtn);
      });
    }

    installedModelsList.appendChild(card);
  });

  if (focusSnapshot && typeof installedModelsList.querySelectorAll === "function") {
    const allCards = Array.from(installedModelsList.querySelectorAll(".model-card"));
    const matchingCard = allCards.find((c) => {
      if (focusSnapshot.modelName && c.dataset && c.dataset.modelName === focusSnapshot.modelName) {
        return true;
      }
      if (focusSnapshot.sourceRoot && c.dataset && c.dataset.sourceRoot === focusSnapshot.sourceRoot) {
        return true;
      }
      return false;
    });
    let restoreTarget = null;
    if (matchingCard) {
      if (focusSnapshot.actionClass) {
        restoreTarget = matchingCard.querySelector(`.${focusSnapshot.actionClass}`);
      }
      if (!restoreTarget) {
        restoreTarget = matchingCard.querySelector("button");
      }
    }
    if (!restoreTarget) {
      const allButtons = Array.from(installedModelsList.querySelectorAll("button"));
      restoreTarget = allButtons.find((btn) => {
        if (focusSnapshot.actionClass && btn.classList && !btn.classList.contains(focusSnapshot.actionClass)) {
          return false;
        }
        if (focusSnapshot.modelName && btn.getAttribute("data-name") === focusSnapshot.modelName) {
          return true;
        }
        if (focusSnapshot.sourceRoot && btn.getAttribute("data-root") === focusSnapshot.sourceRoot) {
          return true;
        }
        return false;
      }) || allButtons[0] || null;
    }
    if (restoreTarget && typeof restoreTarget.focus === "function") {
      restoreTarget.focus();
    }
  }
}

let pendingDeleteModel = null;
let pendingDeleteBtn = null;

export function openDeleteModelModal(modelObj, btnElement) {
  pendingDeleteModel = modelObj;
  pendingDeleteBtn = btnElement;

  const modal = document.getElementById("model-delete-confirm-modal");
  const nameEl = document.getElementById("delete-modal-model-name");
  const sizeEl = document.getElementById("delete-modal-model-size");
  const confirmBtn = document.getElementById("btn-confirm-delete-model");
  const confirmLabel = document.getElementById("btn-confirm-delete-label");

  if (!modal) return;

  if (nameEl) nameEl.textContent = modelObj.name;
  if (sizeEl) sizeEl.textContent = modelObj.size_gb ? `~${modelObj.size_gb} GB` : "Variable";
  if (confirmBtn) confirmBtn.disabled = false;
  if (confirmLabel) confirmLabel.textContent = "Uninstall & Free Space";

  modal.classList.remove("hidden");
  modal.style.display = "flex";
}

export function closeDeleteModelModal() {
  const modal = document.getElementById("model-delete-confirm-modal");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
  pendingDeleteModel = null;
  pendingDeleteBtn = null;
}

let latestRecommendedModels = [];
let recommendedSearchQuery = "";
let recommendedCategoryFilter = "all";
let currentInstallTargetModel = null;
let currentInstallTargetPath = "";
let isModelDownloading = false;
let isDownloadPaused = false;
let activeDownloadingModelTag = null;
let activeDownloadPct = 0;
let activeDownloadBytes = "0 MB / 0 MB";
let activeDownloadSpeed = "";
let activeDownloadStatus = "";
let activeDownloadAbortController = null;

export function isSameModelTag(tagA, tagB) {
  if (!tagA || !tagB) return false;
  const a = tagA.trim().toLowerCase();
  const b = tagB.trim().toLowerCase();
  if (a === b) return true;
  const cleanA = a.endsWith(":latest") ? a.slice(0, -7) : a;
  const cleanB = b.endsWith(":latest") ? b.slice(0, -7) : b;
  return cleanA === cleanB;
}

export function matchesRecommendedCategory(rec, categoryFilter) {
  if (!categoryFilter || categoryFilter === "all") return true;
  const hay = `${rec.category || ""} ${rec.name || ""} ${rec.tag || ""} ${rec.desc || ""}`.toLowerCase();
  if (categoryFilter === "coding") {
    return /(coding|coder|software engineering|starcoder|codestral|devstral|code)/.test(hay);
  }
  if (categoryFilter === "reasoning") {
    return /(reasoning|deepseek-r1|\br1\b|qwq|think|math|distill|agent|logic)/.test(hay);
  }
  if (categoryFilter === "vision") {
    return /(vision|llava|moondream|multimodal|image|flux|sdxl|\bvl\b|pixtral)/.test(hay);
  }
  return hay.includes(categoryFilter);
}

export function renderRecommendedModels(recs) {
  if (!recommendedModelsGrid) return;
  latestRecommendedModels = recs || [];
  recommendedModelsGrid.innerHTML = "";

  const q = (recommendedSearchQuery || "").trim().toLowerCase();
  const filtered = latestRecommendedModels.filter((rec) => {
    if (!matchesRecommendedCategory(rec, recommendedCategoryFilter)) return false;
    if (!q) return true;
    const hay = `${rec.name || ""} ${rec.tag || ""} ${rec.category || ""} ${rec.desc || ""}`.toLowerCase();
    return hay.includes(q);
  });

  if (filtered.length === 0) {
    recommendedModelsGrid.innerHTML = `<div class="text-muted text-xs" style="grid-column: 1 / -1; padding: 12px 2px;">No recommended models match your current filter.</div>`;
    return;
  }

  const normActive = (activeDownloadingModelTag || "").trim().toLowerCase();

  filtered.forEach((rec) => {
    const card = document.createElement("div");
    card.className = "recommended-model-card";

    const normTag = (rec.tag || "").trim().toLowerCase();
    const normName = (rec.name || "").trim().toLowerCase();

    const isDownloadingThis = (isModelDownloading || isDownloadPaused) && normActive && (
      isSameModelTag(normActive, normTag) ||
      isSameModelTag(normActive, normName)
    );

    let footerBtnHtml = "";
    if (rec.is_installed) {
      footerBtnHtml = `<span class="active-badge">${SVG_ICONS.check} Installed</span>`;
    } else if (isDownloadingThis) {
      if (isDownloadPaused) {
        footerBtnHtml = `<button type="button" class="btn btn-warning btn-sm btn-download-rec downloading-paused" data-tag="${escapeHtml(rec.tag)}" title="Click to view download popup or resume"><svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg> <span>Paused (${activeDownloadPct || 0}%)</span></button>`;
      } else {
        footerBtnHtml = `<button type="button" class="btn btn-primary btn-sm btn-download-rec downloading-active" data-tag="${escapeHtml(rec.tag)}" title="Click to view live download progress in popup"><span class="spinner-inline"></span> <span>Downloading (${activeDownloadPct || 0}%)...</span></button>`;
      }
    } else if (isModelDownloading || isDownloadPaused) {
      footerBtnHtml = `<button type="button" class="btn btn-secondary btn-sm btn-download-rec" data-tag="${escapeHtml(rec.tag)}" title="Download in progress (${activeDownloadingModelTag || 'another model'}). Click to view details or switch.">Install Model</button>`;
    } else {
      footerBtnHtml = `<button type="button" class="btn btn-primary btn-sm btn-download-rec" data-tag="${escapeHtml(rec.tag)}">Install Model</button>`;
    }

    const fitMode = rec.vram_fit && rec.vram_fit.fit_mode ? String(rec.vram_fit.fit_mode) : "";
    const fitClass = fitMode === "GPU_FULL"
      ? "fit-full"
      : (fitMode.includes("HYBRID") || fitMode.includes("OFFLOAD"))
        ? "fit-hybrid"
        : (fitMode.includes("WARN") || fitMode.includes("CPU"))
          ? "fit-warn"
          : "";
    const fitBadge = fitMode
      ? `<span class="rec-fit-badge ${fitClass}" title="${escapeHtml(rec.vram_fit.advisory || "")}">${escapeHtml(fitMode)}</span>`
      : `<span></span>`;
    card.innerHTML = `
      <div class="rec-model-header">
        <span class="rec-model-name">${escapeHtml(rec.name)}</span>
        <span class="rec-model-size">${escapeHtml(rec.size)}</span>
      </div>
      <div class="rec-model-desc">${escapeHtml(rec.desc)}</div>
      <div class="rec-model-footer">
        ${fitBadge}
        ${footerBtnHtml}
      </div>
    `;

    const dlBtn = card.querySelector(".btn-download-rec");
    if (dlBtn) {
      dlBtn.addEventListener("click", () => {
        openModelInstallModal(rec, false);
      });
    }

    recommendedModelsGrid.appendChild(card);
  });
}

export function syncDownloadUI(pct, statusText, bytesText, isPaused = false, speedText = undefined) {
  if (pct !== undefined && pct !== null) activeDownloadPct = pct;
  if (statusText) activeDownloadStatus = statusText;
  if (bytesText) activeDownloadBytes = bytesText;
  if (speedText !== undefined) activeDownloadSpeed = speedText;

  const tag = activeDownloadingModelTag || "Model";
  const pctNum = Math.max(0, Math.min(100, Math.round(Number(activeDownloadPct) || 0)));
  const progressValueText = isPaused
    ? `Paused at ${pctNum}%${activeDownloadBytes ? ` (${activeDownloadBytes})` : ""}`
    : `${pctNum}%${activeDownloadBytes ? ` (${activeDownloadBytes})` : ""}`;
  const applyProgressA11y = (trackEl, label) => {
    if (!trackEl) return;
    if (window.HugurA11y && typeof window.HugurA11y.setProgressBar === "function") {
      window.HugurA11y.setProgressBar(trackEl, {
        value: pctNum,
        min: 0,
        max: 100,
        valueText: progressValueText,
        label,
      });
    } else {
      trackEl.setAttribute("role", "progressbar");
      trackEl.setAttribute("aria-valuemin", "0");
      trackEl.setAttribute("aria-valuemax", "100");
      trackEl.setAttribute("aria-valuenow", String(pctNum));
      trackEl.setAttribute("aria-valuetext", progressValueText);
      trackEl.setAttribute("aria-label", label);
    }
  };

  // 1. Modal Elements
  const statusEl = document.getElementById("install-modal-status-text");
  const pctEl = document.getElementById("install-modal-pct-text");
  const barEl = document.getElementById("install-modal-progress-bar");
  const modalTrackEl = document.getElementById("install-modal-progress-track") || barEl?.parentElement;
  const bytesEl = document.getElementById("install-modal-bytes-text");
  const pauseBtn = document.getElementById("btn-pause-install-download");

  if (statusEl && activeDownloadStatus) statusEl.textContent = activeDownloadStatus;
  if (pctEl) pctEl.textContent = `${activeDownloadPct}%`;
  if (barEl) barEl.style.width = `${activeDownloadPct}%`;
  applyProgressA11y(modalTrackEl, `Downloading ${tag}`);
  if (bytesEl && activeDownloadBytes) bytesEl.textContent = activeDownloadBytes;

  const playSvg = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>`;
  const pauseSvg = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="6" y="4" width="4" height="16"></rect><rect x="14" y="4" width="4" height="16"></rect></svg>`;

  if (pauseBtn) {
    if (isPaused) {
      pauseBtn.classList.remove("text-danger");
      pauseBtn.classList.add("btn-primary", "paused");
      pauseBtn.innerHTML = `${playSvg}<span id="btn-pause-download-label">Resume Download</span>`;
    } else {
      pauseBtn.classList.remove("btn-primary", "paused");
      pauseBtn.classList.add("text-danger");
      pauseBtn.innerHTML = `${pauseSvg}<span id="btn-pause-download-label">Pause Download</span>`;
    }
  }

  // 2. Global Floating Widget
  const floatingWidget = document.getElementById("floating-download-widget");
  const floatingName = document.getElementById("floating-dl-name");
  const floatingPct = document.getElementById("floating-dl-pct");
  const floatingBar = document.getElementById("floating-mini-bar-fill");
  const floatingBytes = document.getElementById("floating-dl-bytes");
  const floatingPauseBtn = document.getElementById("btn-floating-pause");

  if (floatingWidget) {
    floatingWidget.classList.remove("hidden");
    if (floatingName) floatingName.textContent = isPaused ? `⏸ Paused: ${tag}` : `Downloading ${tag}`;
    if (floatingPct) floatingPct.textContent = `${activeDownloadPct}%`;
    if (floatingBar) floatingBar.style.width = `${activeDownloadPct}%`;
    applyProgressA11y(
      document.getElementById("floating-download-progress-track") || floatingBar?.parentElement,
      `Background download progress for ${tag}`
    );
    if (floatingBytes) floatingBytes.textContent = activeDownloadBytes;
    if (floatingPauseBtn) {
      floatingPauseBtn.classList.toggle("paused", !!isPaused);
      floatingPauseBtn.innerHTML = isPaused
        ? `${playSvg}<span id="btn-floating-pause-text">Resume</span>`
        : `${pauseSvg}<span id="btn-floating-pause-text">Pause</span>`;
    }
  }

  // 3. Header Pill
  const headerPill = document.getElementById("header-downloading-pill");
  const headerText = document.getElementById("header-download-text");
  if (headerPill) {
    headerPill.classList.remove("hidden");
    if (headerText) {
      headerText.textContent = isPaused ? `⏸ ${tag} ${activeDownloadPct}%` : `⬇ ${tag} ${activeDownloadPct}%`;
    }
  }

  // 4. Models Strip Banner on Models Page
  const strip = document.getElementById("models-active-download-strip");
  const stripTitle = document.getElementById("models-strip-title");
  const stripStatus = document.getElementById("models-strip-status");
  const stripBar = document.getElementById("models-strip-bar");
  const stripPct = document.getElementById("models-strip-pct-val");
  const stripBytes = document.getElementById("models-strip-bytes");
  const stripPauseBtn = document.getElementById("btn-models-strip-pause");

  if (strip) {
    strip.classList.remove("hidden");
    if (stripTitle) stripTitle.textContent = isPaused ? `⏸ Paused: ${tag}` : `Downloading ${tag}`;
    if (stripStatus) stripStatus.textContent = activeDownloadStatus || "In progress...";
    if (stripBar) stripBar.style.width = `${activeDownloadPct}%`;
    applyProgressA11y(
      document.getElementById("models-strip-progress-track") || stripBar?.parentElement,
      `Model download progress for ${tag}`
    );
    if (stripPct) stripPct.textContent = `${activeDownloadPct}%`;
    if (stripBytes) stripBytes.textContent = activeDownloadBytes;
    if (stripPauseBtn) {
      stripPauseBtn.classList.toggle("paused", !!isPaused);
      stripPauseBtn.classList.toggle("text-danger", !isPaused);
      stripPauseBtn.innerHTML = isPaused
        ? `${playSvg}<span id="btn-models-strip-pause-label">Resume</span>`
        : `${pauseSvg}<span id="btn-models-strip-pause-label">Pause</span>`;
    }
  }

  // 5. Card buttons live update
  const activeCardBtn = Array.from(document.querySelectorAll(".btn-download-rec")).find((el) => el.getAttribute("data-tag") === tag) ||
                        document.querySelector(`.btn-download-rec.downloading-active`) ||
                        document.querySelector(`.btn-download-rec.downloading-paused`);
  if (activeCardBtn) {
    if (isPaused) {
      activeCardBtn.className = "btn btn-warning btn-sm btn-download-rec downloading-paused";
      activeCardBtn.innerHTML = `<svg class="btn-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg> <span>Paused (${activeDownloadPct}%)</span>`;
    } else {
      activeCardBtn.className = "btn btn-primary btn-sm btn-download-rec downloading-active";
      activeCardBtn.innerHTML = `<span class="spinner-inline"></span> <span>Downloading (${activeDownloadPct}%)...</span>`;
    }
  }

  // 6. Pull input progress on main page
  if (pullProgressContainer) pullProgressContainer.classList.remove("hidden");
  if (pullProgressBar) pullProgressBar.style.width = `${activeDownloadPct}%`;
  applyProgressA11y(
    document.getElementById("pull-progress-track") || pullProgressBar?.parentElement,
    `Custom model download progress for ${tag}`
  );
  if (pullPercentText) pullPercentText.textContent = `${activeDownloadPct}%`;
  if (pullStatusText && activeDownloadStatus) pullStatusText.textContent = activeDownloadStatus;

  // 7. Inline chat first-run setup card progress
  syncInlineSetupDownloadUI(isPaused);

  // Announce only major milestones (paused, 25%, 50%, 75%) so rapid 1% ticks do not flood speech.
  if (window.HugurA11y && typeof window.HugurA11y.announceProgressMilestone === "function" && isModelDownloading) {
    window.HugurA11y.announceProgressMilestone(`model-download:${tag}`, {
      label: `Downloading ${tag}`,
      status: isPaused ? "paused" : "progress",
      pct: pctNum,
    });
  }
}

export function hideDownloadWidgets() {
  document.getElementById("floating-download-widget")?.classList.add("hidden");
  document.getElementById("header-downloading-pill")?.classList.add("hidden");
  document.getElementById("models-active-download-strip")?.classList.add("hidden");
  if (pullProgressContainer) pullProgressContainer.classList.add("hidden");
}

export async function loadRecommendedModels() {
  const res = await fetchBridgeJson("/api/models/recommended");
  if (res.ok && res.data && res.data.success && res.data.recommended) {
    BridgeConnectionStore.clearFailedPanel("recommended-models");
    renderRecommendedModels(res.data.recommended);
    return;
  }
  console.warn("Failed to load recommended models:", res.message || res.status);
  if (recommendedModelsGrid) {
    renderPanelErrorState(recommendedModelsGrid, {
      message: formatPanelErrorMessage("recommended models", res),
      onRetry: loadRecommendedModels,
      panelKey: "recommended-models",
    });
  }
}

export function pauseActiveDownload() {
  if (isModelDownloading) {
    if (activeDownloadAbortController) {
      activeDownloadAbortController.abort();
      activeDownloadAbortController = null;
    }
    isModelDownloading = false;
    isDownloadPaused = true;

    syncDownloadUI(activeDownloadPct, `Download paused at ${activeDownloadPct}%. Progress saved.`, activeDownloadBytes, true);

    const confirmLabel = document.getElementById("btn-confirm-install-label");
    if (confirmLabel) confirmLabel.textContent = "Confirm & Resume Download";
    const cancelBtn = document.getElementById("btn-cancel-install-modal");
    if (cancelBtn) cancelBtn.style.display = "";

    showToast(`Model download paused for ${activeDownloadingModelTag || "model"} (${activeDownloadPct}%).`, "warning", "Download Paused");

    if (latestRecommendedModels.length > 0) {
      renderRecommendedModels(latestRecommendedModels);
    }
  } else if (isDownloadPaused) {
    resumeActiveDownload();
  }
}

export function cancelActiveDownload() {
  if (activeDownloadAbortController) {
    activeDownloadAbortController.abort();
    activeDownloadAbortController = null;
  }
  const cancelledModel = activeDownloadingModelTag || "model";
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadPct = 0;
  activeDownloadBytes = "0 MB / 0 MB";
  activeDownloadSpeed = "";
  activeDownloadStatus = "";

  hideDownloadWidgets();
  resetInlineSetupDownloadUI("");

  const progressSec = document.getElementById("install-modal-progress-section");
  if (progressSec) progressSec.classList.add("hidden");

  const confirmBtn = document.getElementById("btn-confirm-install-model");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (confirmBtn) {
    confirmBtn.disabled = false;
    confirmBtn.classList.remove("btn-secondary");
    confirmBtn.classList.add("btn-primary");
  }
  if (confirmLabel) confirmLabel.textContent = "Confirm & Download Model";
  if (cancelBtn) cancelBtn.style.display = "";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  showToast(`Cancelled download for ${cancelledModel}.`, "info", "Download Cancelled");

  if (latestRecommendedModels.length > 0) {
    renderRecommendedModels(latestRecommendedModels);
  }
}

export function resumeActiveDownload() {
  isDownloadPaused = false;
  if (!currentInstallTargetModel && activeDownloadingModelTag) {
    currentInstallTargetModel = { tag: activeDownloadingModelTag, name: activeDownloadingModelTag };
  }
  if (currentInstallTargetModel) {
    showToast(`Resuming download for ${activeDownloadingModelTag || currentInstallTargetModel.name}...`, "info", "Download Resumed");
    startModelDownload(currentInstallTargetModel, currentInstallTargetPath);
  }
}

export function getNavigableCustomModelItems() {
  const modelsCol = document.getElementById("cmd-models-col") || document.getElementById("custom-model-menu");
  if (!modelsCol) return [];
  const items = [];
  modelsCol.querySelectorAll('.cmd-option, .cmd-provider-row, [role="menuitem"]').forEach((el) => {
    const sub = el.closest(".cmd-submenu");
    if (sub) {
      const provItem = sub.closest(".cmd-provider-item");
      if (!provItem || !provItem.classList.contains("is-open")) return;
    }
    items.push(el);
  });
  return items;
}

export function focusCustomModelItem(targetEl) {
  if (!targetEl || typeof targetEl.focus !== "function") return;
  const modelsCol = document.getElementById("cmd-models-col") || document.getElementById("custom-model-menu");
  if (modelsCol) {
    modelsCol.querySelectorAll('.cmd-option.is-kb-focused, .cmd-provider-row.is-kb-focused, [role="menuitem"].is-kb-focused').forEach((el) => {
      el.classList.remove("is-kb-focused");
    });
  }
  targetEl.classList.add("is-kb-focused");
  targetEl.focus();
}

export function focusInitialCustomModelItem(preferLast = false) {
  const items = getNavigableCustomModelItems();
  if (items.length === 0) return;
  if (preferLast) {
    focusCustomModelItem(items[items.length - 1]);
    return;
  }
  const activeOpt = items.find((el) => el.classList.contains("cmd-option") && el.classList.contains("is-active"));
  focusCustomModelItem(activeOpt || items[0]);
}

let customModelMenuController = null;

export function setProviderSubmenuExpanded(provItem, expanded) {
  if (!provItem) return;
  const row = provItem.querySelector(".cmd-provider-row");
  if (row) {
    row.setAttribute("aria-expanded", expanded ? "true" : "false");
  }
}

export function activateCustomModelOption(optEl) {
  if (!optEl) return;
  if (optEl.classList.contains("is-offline-disabled") || optEl.getAttribute("aria-disabled") === "true") {
    showToast("Cloud model is disabled in complete Offline Air-Gap mode. Enable Internet to use this model.", "warning", "Offline Mode");
    return;
  }
  if (String(optEl.tagName || "").toUpperCase() === "BUTTON" && optEl.getAttribute("role") === "menuitem") {
    if (!optEl.disabled && typeof optEl.click === "function") {
      optEl.click();
    }
    return;
  }
  const presetId = optEl.getAttribute("data-preset-id");
  if (presetId && typeof selectAssistantPreset === "function") {
    selectAssistantPreset(presetId, { restoreFocus: true });
    return;
  }
  const val = optEl.getAttribute("data-value");
  if (!val) return;
  if (typeof compareMode !== "undefined" && compareMode) {
    const virtualSet = new Set(["auto", "auto:fast", "auto:smart", "fusion"]);
    if (virtualSet.has(val.toLowerCase())) {
      showToast("Select 2 to 4 concrete local or cloud models for side-by-side comparison.", "info", "Compare Mode");
      return;
    }
    if (typeof toggleCompareModelSelection === "function") {
      toggleCompareModelSelection(val);
    }
    return;
  }
  selectCustomModel(val, { restoreFocus: true });
}

export function setupCustomModelDropdown() {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!trigger || !menu) return;
  if (trigger._boundCustomModelDropdown) return;
  trigger._boundCustomModelDropdown = true;

  const modelsCol = document.getElementById("cmd-models-col") || menu;
  const isMenuClosed = () =>
    menu.classList.contains("hidden") ||
    menu.hasAttribute("hidden") ||
    (typeof getComputedStyle === "function" && getComputedStyle(menu).display === "none");

  if (window.HugurKeyboardMenu && typeof window.HugurKeyboardMenu.createCompositeMenuController === "function") {
    customModelMenuController = window.HugurKeyboardMenu.createCompositeMenuController({
      trigger,
      menu: modelsCol,
      itemSelector: '.cmd-option, .cmd-provider-row, [role="menuitem"]',
      submenuTriggerSelector: '.cmd-provider-row[aria-haspopup="menu"]',
      submenuContainerSelector: '.cmd-provider-item',
      submenuSelector: '.cmd-submenu[role="menu"]',
      isOpen: () => !isMenuClosed(),
      closeOnTab: modelsCol === menu,
      onOpenMenu: ({ focusMode } = {}) => {
        openCustomModelMenu({ focusMode: focusMode || "initial" });
      },
      onCloseMenu: ({ restoreFocus = false } = {}) => {
        closeCustomModelMenu({ restoreFocus });
      },
      onOpenSubmenu: (pRow) => {
        const provItem = pRow?.closest(".cmd-provider-item");
        if (!provItem) return;
        modelsCol.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((other) => {
          if (other !== provItem) {
            other.classList.remove("is-open", "is-hovered");
            setProviderSubmenuExpanded(other, false);
          }
        });
        provItem.classList.add("is-open");
        setProviderSubmenuExpanded(provItem, true);
        positionProviderSubmenu(provItem);
      },
      onCloseSubmenu: (pRow) => {
        const provItem = pRow?.closest(".cmd-provider-item");
        if (!provItem) return;
        provItem.classList.remove("is-open", "is-hovered");
        setProviderSubmenuExpanded(provItem, false);
      },
      onActivateItem: (optEl) => {
        activateCustomModelOption(optEl);
      },
    });
  }

  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    if (isMenuClosed()) {
      openCustomModelMenu({ focusMode: "initial" });
    } else {
      closeCustomModelMenu({ restoreFocus: true });
    }
  });

  if (typeof setupCompareModeToggle === "function") {
    setupCompareModeToggle();
  }

  if (!customModelMenuController) {
    trigger.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        if (isMenuClosed()) {
          openCustomModelMenu();
        }
        focusInitialCustomModelItem(e.key === "ArrowUp");
      } else if (e.key === "Enter" || e.key === " ") {
        if (isMenuClosed()) {
          e.preventDefault();
          e.stopPropagation();
          openCustomModelMenu();
          focusInitialCustomModelItem(false);
        }
      } else if (e.key === "Escape" && !isMenuClosed()) {
        e.preventDefault();
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
      }
    });

    menu.addEventListener("keydown", (e) => {
      if (isMenuClosed()) return;
      const tag = e.target && e.target.tagName ? String(e.target.tagName).toUpperCase() : "";
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
        return;
      }
      // Let native select/button in the memory column handle its own keys
      if (tag === "SELECT" || tag === "INPUT" || (tag === "BUTTON" && e.target.getAttribute("role") !== "menuitem")) {
        return;
      }
      const items = getNavigableCustomModelItems();
      if (items.length === 0) return;
      const currentIdx = items.indexOf(document.activeElement);

      if (e.key === "ArrowDown") {
        e.preventDefault();
        const nextIdx = currentIdx < 0 ? 0 : (currentIdx + 1) % items.length;
        focusCustomModelItem(items[nextIdx]);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        const prevIdx = currentIdx <= 0 ? items.length - 1 : currentIdx - 1;
        focusCustomModelItem(items[prevIdx]);
      } else if (e.key === "Home") {
        e.preventDefault();
        focusCustomModelItem(items[0]);
      } else if (e.key === "End") {
        e.preventDefault();
        focusCustomModelItem(items[items.length - 1]);
      } else if (e.key === "Enter" || e.key === " ") {
        const focused = document.activeElement;
        if (focused && focused.classList && focused.classList.contains("cmd-option")) {
          e.preventDefault();
          e.stopPropagation();
          activateCustomModelOption(focused);
        } else if (focused && focused.classList && focused.classList.contains("cmd-provider-row")) {
          e.preventDefault();
          e.stopPropagation();
          focused.click();
          const provItem = focused.closest(".cmd-provider-item");
          if (provItem && provItem.classList.contains("is-open")) {
            const firstSubOpt = provItem.querySelector(".cmd-submenu .cmd-option");
            if (firstSubOpt) focusCustomModelItem(firstSubOpt);
          }
        } else if (focused && String(focused.tagName || "").toUpperCase() === "BUTTON" && focused.getAttribute("role") === "menuitem") {
          e.preventDefault();
          e.stopPropagation();
          activateCustomModelOption(focused);
        }
      }
    });
  }

  if (typeof DisclosureOverlayController !== "undefined") {
    DisclosureOverlayController.register("custom-model-menu", {
      panel: "#custom-model-menu",
      triggers: ["#custom-model-trigger"],
      hiddenClass: "hidden",
      useHiddenAttr: true,
      activeClassOnTrigger: "is-open",
      closeOnOutsideClick: true,
      closeOnEscape: true,
      onClose: (menuEl) => {
        if (!menuEl) return;
        menuEl.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((item) => {
          item.classList.remove("is-open");
          item.classList.remove("is-hovered");
          setProviderSubmenuExpanded(item, false);
        });
      },
    });
  }

  menu.addEventListener("focusout", (e) => {
    if (isMenuClosed()) return;
    const nextFocus = e.relatedTarget;
    if (nextFocus && (menu.contains(nextFocus) || trigger.contains(nextFocus))) {
      return;
    }
    if (nextFocus) {
      closeCustomModelMenu({ restoreFocus: false });
    }
  });
}

export function positionProviderSubmenu(provItem) {
  const sub = provItem?.querySelector(".cmd-submenu");
  if (!sub) return;
  const rect = provItem.getBoundingClientRect();
  const subW = Math.min(300, Math.max(220, window.innerWidth - 260));
  const leftPos = Math.max(12, Math.min(rect.right - 2, window.innerWidth - subW - 12));
  const maxSubH = Math.max(160, Math.min(340, window.innerHeight - 24));
  sub.style.width = `${subW}px`;
  sub.style.left = `${leftPos}px`;
  sub.style.maxHeight = `${maxSubH}px`;
  const estH = Math.min(maxSubH, Math.max(120, sub.scrollHeight || 220));
  const topPos = Math.max(8, Math.min(rect.top - 4, window.innerHeight - estH - 12));
  sub.style.top = `${topPos}px`;
}

export function positionUnifiedPopover() {
  const dropdown = document.getElementById("custom-model-dropdown");
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!dropdown || !trigger || !menu) return;

  const sidebar = document.querySelector(".sidebar, .app-sidebar");
  const sidebarRight = sidebar ? Math.ceil(sidebar.getBoundingClientRect().right) : 0;
  const minLeft = sidebarRight > 0 ? sidebarRight + 8 : 12;
  const maxAllowedW = Math.max(300, window.innerWidth - minLeft - 12);
  const popW = Math.min(620, maxAllowedW);

  const dropRect = dropdown.getBoundingClientRect();
  const desiredViewportLeft = Math.max(minLeft, Math.min(dropRect.left, window.innerWidth - popW - 12));
  const relLeft = Math.round(desiredViewportLeft - dropRect.left);

  const trigRect = trigger.getBoundingClientRect();
  const availH = Math.max(260, Math.floor(window.innerHeight - trigRect.bottom - 18));

  menu.style.width = `${popW}px`;
  menu.style.left = `${relLeft}px`;
  menu.style.maxHeight = `${availH}px`;
}

export function openCustomModelMenu(options = {}) {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  positionUnifiedPopover();
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("custom-model-menu")) {
    DisclosureOverlayController.open("custom-model-menu", {
      trigger,
      focus: !customModelMenuController && options.focusMode !== "none",
    });
  } else {
    menu.classList.remove("hidden");
    menu.removeAttribute("hidden");
    menu.setAttribute("aria-hidden", "false");
    try { menu.inert = false; } catch (_) {}
    menu.removeAttribute("inert");
    trigger.classList.add("is-open");
    trigger.setAttribute("aria-expanded", "true");
  }
  if (customModelMenuController) {
    customModelMenuController.syncRovingTabindex();
    const focusMode = options.focusMode || "initial";
    if (focusMode === "first") {
      customModelMenuController.focusFirstItem();
    } else if (focusMode === "last") {
      customModelMenuController.focusLastItem();
    } else if (focusMode !== "none") {
      customModelMenuController.focusInitialItem();
    }
  }

  // Non-blocking background refresh if cached fit data is missing or stale
  if (typeof hwFitCache !== "undefined" && typeof refreshHardwareFitCache === "function") {
    if (!hwFitCache.lastFetchedAt || (Date.now() - hwFitCache.lastFetchedAt) > 15000) {
      refreshHardwareFitCache({ force: false });
    }
  }
  // Refresh live memory status (with top external apps) and model fit matrix on open
  refreshMemoryOptimizerPill(true);
  refreshModelFitMatrix();
}

export function closeCustomModelMenu(options = {}) {
  const trigger = document.getElementById("custom-model-trigger");
  const menu = document.getElementById("custom-model-menu");
  if (!menu || !trigger) return;
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("custom-model-menu")) {
    DisclosureOverlayController.close("custom-model-menu", {
      restoreFocus: Boolean(options && options.restoreFocus),
    });
    return;
  }
  const wasOpen = !menu.classList.contains("hidden") && !menu.hasAttribute("hidden");
  menu.classList.add("hidden");
  menu.setAttribute("hidden", "");
  menu.setAttribute("aria-hidden", "true");
  try { menu.inert = true; } catch (_) {}
  menu.setAttribute("inert", "");
  trigger.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  menu.querySelectorAll(".cmd-provider-item.is-open, .cmd-provider-item.is-hovered").forEach((item) => {
    item.classList.remove("is-open");
    item.classList.remove("is-hovered");
    setProviderSubmenuExpanded(item, false);
  });
  if (options && options.restoreFocus && wasOpen && typeof trigger.focus === "function") {
    trigger.focus();
  }
}

export const MODEL_TIER_KEYWORDS = {
  reasoning: [
    "bonsai",
    "ternary",
    "r1",
    "reasoner",
    "deepseek-r1",
    "o1",
    "o3",
    "qwq",
    "thinking",
  ],
  code: ["coder", "starcoder"],
  pro: [
    "deepseek",
    "hydrogen",
    "carbon",
    "pro",
    "ultra",
    "opus",
    "sonnet",
    "70b",
    "405b",
    "large",
  ],
  fast: [
    "flash-lite",
    "instant",
    "tiny",
    "lite",
    "nano",
    "haiku",
    "1b",
    "1.5b",
    "2b",
    "e2b",
  ],
  balanced: [
    "flash",
    "versatile",
    "balanced",
    "turbo",
    "3b",
    "4b",
    "7b",
    "8b",
    "9b",
    "12b",
    "14b",
    "27b",
    "32b",
  ],
};

export const MODEL_TIER_BADGES = {
  reasoning: { label: "Reasoning", cssClass: "reasoning" },
  code: { label: "Code", cssClass: "code" },
  pro: { label: "Pro", cssClass: "pro" },
  fast: { label: "Fast", cssClass: "fast" },
  balanced: { label: "Balanced", cssClass: "balanced" },
  general: { label: "General", cssClass: "general" },
};

export const MODEL_TIER_STRATEGY = {
  reasoning: "auto:smart",
  code: "auto:smart",
  pro: "auto:smart",
  fast: "auto:fast",
  balanced: "auto",
  general: "auto",
};

export function classifyModelTier(modelName) {
  const m = String(modelName || "").toLowerCase();

  // 1. Deep Reasoning & Math models
  if (MODEL_TIER_KEYWORDS.reasoning.some((kw) => m.includes(kw))) {
    return "reasoning";
  }

  // 2. Code specialized models
  if (
    MODEL_TIER_KEYWORDS.code.some((kw) => m.includes(kw)) ||
    (m.includes("code") && !m.includes("decode"))
  ) {
    return "code";
  }

  // 3. Pro / Flagship / Frontier / High-parameter models
  if (MODEL_TIER_KEYWORDS.pro.some((kw) => m.includes(kw))) {
    return "pro";
  }

  // 4. Ultra-Fast / lightweight models (must check BEFORE regular flash!)
  if (
    MODEL_TIER_KEYWORDS.fast.some((kw) => m.includes(kw)) ||
    (m.includes("mini") && !m.includes("gemini"))
  ) {
    return "fast";
  }

  // 5. Balanced / Versatile / Medium Workhorse models
  if (MODEL_TIER_KEYWORDS.balanced.some((kw) => m.includes(kw))) {
    return "balanced";
  }

  return "general";
}

export function getModelCategoryBadge(modelName) {
  const tier = classifyModelTier(modelName);
  return { ...(MODEL_TIER_BADGES[tier] || MODEL_TIER_BADGES.general) };
}

export function updateTriggerLabel(labelText) {
  _activeTriggerLabel = labelText || "Auto (Balanced Routing)";
  updateUnifiedHeaderTrigger();
  if (typeof updateModelTriggerStatusBadge === "function") {
    updateModelTriggerStatusBadge();
  }
}

export function selectCustomModel(modelValue, options = {}) {
  if (!headerModelSelect) return;
  const isOffline = (toggleInternet && !toggleInternet.checked);
  if (isOffline) {
    const cloudProviders = window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(modelValue)) {
      showToast("Cloud models are disabled while Offline Air-Gap Mode is active.", "warning", "Offline Mode");
      return;
    }
  }
  if (!options.keepPreset && typeof clearActivePreset === "function") {
    clearActivePreset({ skipRepopulate: true });
  }
  headerModelSelect.value = modelValue;
  activeModel = modelValue;
  headerModelSelect.dispatchEvent(new Event("change"));
  closeCustomModelMenu({ restoreFocus: options.restoreFocus !== false });
  populateModelSelectors(availableModels);
}

export function populateModelSelectors(models) {
  window.__modelsHydratedOnce = true;
  if (typeof populateFollowUpModelSelector === "function") {
    populateFollowUpModelSelector(models);
  }
  const isOffline = (toggleInternet && !toggleInternet.checked);
  let currentVal = activeModel || (headerModelSelect ? headerModelSelect.value : "auto");
  if (isOffline) {
    const cloudProviders = window.__cloudProviders || [];
    const allCloudModels = [];
    cloudProviders.forEach(p => (p.models || []).forEach(m => allCloudModels.push(m)));
    (window.__configuredCloudModels || []).forEach(cm => allCloudModels.push(cm.model_name));
    if (allCloudModels.includes(currentVal)) {
      const local = (models || []).find(m => m.name && !allCloudModels.includes(m.name));
      currentVal = local ? local.name : "auto";
      activeModel = currentVal;
    }
  }

  if (typeof populateTitleGenerationModelSelectors === "function") {
    populateTitleGenerationModelSelectors(models || []);
  }

  if (!headerModelSelect) return;
  headerModelSelect.innerHTML = "";
  let hasSelected = false;
  let activeDisplayLabel = "";

  const menuEl = document.getElementById("custom-model-menu");
  const modelsColEl = document.getElementById("cmd-models-col") || menuEl;
  const menuWasOpen = Boolean(menuEl && !menuEl.classList.contains("hidden") && !menuEl.hasAttribute("hidden"));
  let focusedOptionValue = null;
  let focusedProviderId = null;
  let focusedMenuItemId = null;
  if (menuWasOpen && modelsColEl && document.activeElement && modelsColEl.contains(document.activeElement)) {
    if (document.activeElement.classList && document.activeElement.classList.contains("cmd-option")) {
      focusedOptionValue = document.activeElement.getAttribute("data-value");
    } else if (document.activeElement.classList && document.activeElement.classList.contains("cmd-provider-row")) {
      const prov = document.activeElement.closest(".cmd-provider-item");
      focusedProviderId = prov ? prov.getAttribute("data-provider-id") : null;
    } else if (document.activeElement.getAttribute && document.activeElement.getAttribute("role") === "menuitem" && document.activeElement.id) {
      focusedMenuItemId = document.activeElement.id;
    }
  }
  if (modelsColEl) modelsColEl.innerHTML = "";

  // 1. Intelligent Strategy Presets (Auto / Fast / Smart / Fusion)
  const grpStrategies = document.createElement("optgroup");
  grpStrategies.label = "Strategy Presets";
  const virtualModels = [
    { value: "auto", label: "Auto (Balanced Routing)" },
    { value: "auto:fast", label: "Fast (Speed Optimized)" },
    { value: "auto:smart", label: "Smart (Deep Reasoning / R1)" },
    { value: "fusion", label: "Fusion (Multi-Model Synthesis)" },
  ];

  let stratHtml = `<div class="cmd-group" role="group" aria-label="Strategy Presets"><div class="cmd-group-title" aria-hidden="true">Strategy Presets</div>`;
  virtualModels.forEach((vm) => {
    const opt = document.createElement("option");
    opt.value = vm.value;
    opt.textContent = vm.label;
    const isAct = (vm.value === currentVal && !hasSelected);
    if (isAct) {
      opt.selected = true;
      activeModel = vm.value;
      hasSelected = true;
      activeDisplayLabel = vm.label;
    }
    grpStrategies.appendChild(opt);

    stratHtml += `
      <div class="cmd-option ${isAct ? 'is-active' : ''}" role="menuitemradio" aria-checked="${isAct ? 'true' : 'false'}" tabindex="-1" data-value="${escapeHtml(vm.value)}">
        <div class="cmd-opt-main">
          <span class="cmd-opt-name">${escapeHtml(vm.label)}</span>
        </div>
        ${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
      </div>
    `;
  });
  stratHtml += `</div>`;
  headerModelSelect.appendChild(grpStrategies);

  // 2. Active Cloud Models (Cascading Hover Submenus by Provider Company!)
  const cloudProviders = window.__cloudProviders || [];
  let cloudHtml = "";

  cloudProviders.forEach((prov) => {
    const isZeroKey = Boolean(prov.zero_key);
    const hasKeys = (prov.key_count && prov.key_count > 0) || isZeroKey || Boolean(prov.has_key);
    const modelsList = prov.models || [];
    if (hasKeys && modelsList.length > 0) {
      const grpProv = document.createElement("optgroup");
      const provTitle = prov.name || prov.id.toUpperCase();
      const submenuId = `cmd-submenu-${String(prov.id || "provider").replace(/[^a-zA-Z0-9_-]/g, "_")}`;
      grpProv.label = `${provTitle} (${isZeroKey && !prov.key_count ? 'Zero-Key Cloud' : 'Cloud'}${isOffline ? ' - Offline' : ''})`;

      let subItemsHtml = "";
      modelsList.forEach((mName) => {
        const opt = document.createElement("option");
        opt.value = mName;
        const badge = getModelCategoryBadge(mName);
        if (isOffline) {
          opt.disabled = true;
          opt.textContent = `${mName} (${badge.label} Cloud - Offline)`;
        } else {
          opt.textContent = `${mName} (${badge.label} Cloud)`;
        }
        const isAct = (mName === currentVal && !hasSelected && !isOffline);
        if (isAct) {
          opt.selected = true;
          activeModel = mName;
          hasSelected = true;
          activeDisplayLabel = (isZeroKey && mName === prov.default_model)
            ? provTitle
            : `${mName} (${provTitle})`;
        }
        grpProv.appendChild(opt);

        const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
        const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
        const optTitle = isOffline ? "Offline Mode: Cloud model disabled" : mName;
        const isCmpChecked = isCompareActive && activeCompareModels.includes(mName);
        const optRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
        const optAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
        subItemsHtml += `
          <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${optRole}" aria-checked="${optAriaChecked}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${escapeHtml(mName)}" title="${escapeHtml(optTitle)}">
            <div class="cmd-opt-main">
              ${isCompareActive ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>` : ''}
              <span class="cmd-opt-name">${escapeHtml(mName)}</span>
              <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
            </div>
            ${(!isCompareActive && isAct) ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
          </div>
        `;
      });
      headerModelSelect.appendChild(grpProv);

      const provHasActiveModel = modelsList.includes(currentVal);
      const statusDotText = isOffline
        ? "● Offline (Disabled)"
        : isZeroKey && !(prov.key_count > 0)
          ? "● Zero-Key Free"
          : "● Connected";
      cloudHtml += `
        <div class="cmd-provider-item ${provHasActiveModel ? 'has-active-child' : ''}" data-provider-id="${escapeHtml(prov.id)}" ${isOffline ? 'style="opacity: 0.55;"' : ''}>
          <div class="cmd-provider-row" role="menuitem" aria-haspopup="menu" aria-expanded="false" aria-controls="${escapeHtml(submenuId)}" tabindex="-1">
            <div class="cmd-provider-left">
              <span class="cmd-provider-bullet" aria-hidden="true"></span>
              <span class="cmd-provider-title">${escapeHtml(provTitle)}</span>
              <span class="cmd-count-badge">${modelsList.length}</span>
            </div>
            <svg class="cmd-flyout-arrow" aria-hidden="true" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"></polyline></svg>
          </div>
          <!-- Flyout Submenu on Hover, Click, or ArrowRight -->
          <div class="cmd-submenu" id="${escapeHtml(submenuId)}" role="menu" aria-label="${escapeHtml(provTitle)} Models">
            <div class="cmd-submenu-header" aria-hidden="true">
              <span>${escapeHtml(provTitle)} Models</span>
              <span class="cmd-active-key-dot" title="${isOffline ? 'Offline - Disconnected' : statusDotText}">${statusDotText}</span>
            </div>
            <div class="cmd-submenu-list">
              ${subItemsHtml}
            </div>
          </div>
        </div>
      `;
    }
  });

  // 3. Configured Custom Cloud Endpoints
  const cloudList = window.__configuredCloudModels || [];
  if (cloudList.length > 0) {
    const grpCloud = document.createElement("optgroup");
    grpCloud.label = `Custom Cloud Endpoints${isOffline ? ' (Offline)' : ''}`;
    let customSubHtml = "";
    cloudList.forEach((cm) => {
      const opt = document.createElement("option");
      opt.value = cm.model_name;
      const badge = cm.model_type === "image" ? { label: "Image", cssClass: "pro" } : getModelCategoryBadge(cm.model_name);
      if (isOffline) {
        opt.disabled = true;
        opt.textContent = `${cm.model_name} (${badge.label} - Offline)`;
      } else {
        opt.textContent = `${cm.model_name} (${badge.label})`;
      }
      const isAct = (cm.model_name === currentVal && !hasSelected && !isOffline);
      if (isAct) {
        opt.selected = true;
        activeModel = cm.model_name;
        hasSelected = true;
        activeDisplayLabel = `${cm.model_name} (Custom)`;
      }
      grpCloud.appendChild(opt);

      const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
      const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
      const customOptTitle = isOffline ? "Offline Mode: Custom endpoint disabled" : cm.model_name;
      const isCmpChecked = isCompareActive && activeCompareModels.includes(cm.model_name);
      const optRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
      const optAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
      customSubHtml += `
        <div class="cmd-option ${isOffline ? 'is-offline-disabled' : ''} ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${optRole}" aria-checked="${optAriaChecked}" ${isOffline ? 'aria-disabled="true"' : ''} tabindex="-1" data-value="${escapeHtml(cm.model_name)}" title="${escapeHtml(customOptTitle)}">
          <div class="cmd-opt-main">
            ${isCompareActive ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>` : ''}
            <span class="cmd-opt-name">${escapeHtml(cm.model_name)}</span>
            <span class="cmd-tier-pill ${badge.cssClass}">${badge.label}${isOffline ? ' (Offline)' : ''}</span>
          </div>
          ${(!isCompareActive && isAct) ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}
        </div>
      `;
    });
    headerModelSelect.appendChild(grpCloud);

    cloudHtml += `
      <div class="cmd-provider-item" data-provider-id="custom" ${isOffline ? 'style="opacity: 0.55;"' : ''}>
        <div class="cmd-provider-row" role="menuitem" aria-haspopup="menu" aria-expanded="false" aria-controls="cmd-submenu-custom" tabindex="-1">
          <div class="cmd-provider-left">
            <span class="cmd-provider-bullet custom" aria-hidden="true"></span>
            <span class="cmd-provider-title">Custom Endpoints</span>
            <span class="cmd-count-badge">${cloudList.length}</span>
          </div>
          <svg class="cmd-flyout-arrow" aria-hidden="true" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"></polyline></svg>
        </div>
        <div class="cmd-submenu" id="cmd-submenu-custom" role="menu" aria-label="Custom Cloud Endpoints">
          <div class="cmd-submenu-header" aria-hidden="true">
            <span>Custom Cloud Endpoints</span>
            <span class="cmd-active-key-dot" title="${isOffline ? 'Offline - Disconnected' : 'Connected'}">${isOffline ? '● Offline (Disabled)' : '● Connected'}</span>
          </div>
          <div class="cmd-submenu-list">
            ${customSubHtml}
          </div>
        </div>
      </div>
    `;
  }

  // 4. Local Installed Models (Ollama) — enriched with live VRAM fit & context size
  let localHtml = "";
  if (models && models.length > 0) {
    const grpLocal = document.createElement("optgroup");
    grpLocal.label = "Local Installed Models (Ollama)";
    localHtml += `<div class="cmd-group" role="group" aria-label="Local Installed Models (Ollama)"><div class="cmd-group-title" aria-hidden="true">Local Installed Models (Ollama)</div>`;

    const _sameTag = (a, b) => (typeof isSameModelTag === "function" ? isSameModelTag(a, b) : a === b);
    const hasExactLocalMatch = models.some((m) => _sameTag(m.name, currentVal));
    models.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.name;
      const badge = getModelCategoryBadge(m.name);
      const fitInfo = _latestFitMatrixByModel[m.name] || (typeof lookupModelFit === "function" ? lookupModelFit(m.name) : null);
      const fitFmt = fitInfo ? formatFitModeInfo(fitInfo.fit_mode) : null;
      const ctxStr = fitInfo ? formatPopoverCtxTokens(fitInfo.recommended_ctx_size) : "";
      const kvStr = fitInfo ? `KV ${Number(fitInfo.kv_cache_gb ?? 0).toFixed(1)} GB` : "";
      opt.textContent = fitFmt
        ? `${m.name} · ${fitFmt.label} (${ctxStr} ctx, ${kvStr})`
        : `${m.name} (${badge.label} Tier)`;
      const isAct = (hasExactLocalMatch ? _sameTag(m.name, currentVal) : Boolean(m.is_active)) && !hasSelected;
      if (isAct) {
        opt.selected = true;
        activeModel = m.name;
        hasSelected = true;
        activeDisplayLabel = m.name;
      }
      grpLocal.appendChild(opt);

      const subMeta = fitInfo
        ? `${ctxStr} ctx · ${kvStr}`
        : `${badge.label} Tier`;
      const rightBadgeHtml = fitFmt
        ? `<span class="cmd-fit-badge ${fitFmt.cssClass}" title="${escapeHtml(fitInfo.advisory || fitFmt.label)}">${escapeHtml(fitFmt.label)}</span>`
        : `<span class="cmd-fit-badge">${escapeHtml(badge.label)}</span>`;

      const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
      const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
      const isCmpChecked = isCompareActive && activeCompareModels.includes(m.name);
      const localRole = isCompareActive ? "menuitemcheckbox" : "menuitemradio";
      const localAriaChecked = isCompareActive ? (isCmpChecked ? "true" : "false") : (isAct ? "true" : "false");
      localHtml += `
        <div class="cmd-option is-local-model ${isAct ? 'is-active' : ''} ${isCmpChecked ? 'is-compare-checked' : ''}" role="${localRole}" aria-checked="${localAriaChecked}" tabindex="-1" data-value="${escapeHtml(m.name)}">
          <div class="cmd-local-left">
            ${isCompareActive
              ? `<span class="cmd-compare-checkbox" aria-hidden="true">${isCmpChecked ? '✓' : ''}</span>`
              : `<span class="cmd-local-check-slot">${isAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ''}</span>`
            }
            <div class="cmd-local-meta">
              <span class="cmd-opt-name">${escapeHtml(m.name)}</span>
              <span class="cmd-opt-sub">${escapeHtml(subMeta)}</span>
            </div>
          </div>
          ${rightBadgeHtml}
        </div>
      `;
    });
    localHtml += `</div>`;
    headerModelSelect.appendChild(grpLocal);
  } else {
    localHtml = `<div class="cmd-group" role="group" aria-label="Local Installed Models (Ollama)"><div class="cmd-group-title" aria-hidden="true">Local Installed Models (Ollama)</div><div class="cmd-empty-local-hint" id="cmd-no-local-models-hint">No local models installed — using Auto routing fallback.</div></div>`;
  }

  // 0. Custom Assistants Group (Top of #custom-model-menu)
  const presetsList = (typeof assistantPresets !== "undefined" && Array.isArray(assistantPresets))
    ? assistantPresets
    : [];
  const activePresetObj = typeof getActivePresetObject === "function" ? getActivePresetObject() : null;
  let presetsHtml = `<div class="cmd-group" role="group" aria-label="Custom Assistants"><div class="cmd-group-header-row"><div class="cmd-group-title" aria-hidden="true">Custom Assistants</div><button type="button" class="cmd-new-preset-btn" id="cmd-new-preset-btn" role="menuitem" tabindex="-1">+ New Preset</button></div>`;
  if (presetsList.length > 0) {
    presetsList.forEach((p) => {
      const isPresetAct = Boolean(activePresetObj && activePresetObj.id === p.id);
      const subModel = p.base_model || "auto";
      presetsHtml += `
        <div class="cmd-preset-row">
          <div class="cmd-option is-preset-option ${isPresetAct ? "is-active" : ""}" role="menuitemradio" aria-checked="${isPresetAct ? "true" : "false"}" tabindex="-1" data-preset-id="${escapeHtml(p.id)}">
            <div class="cmd-opt-main">
              <span class="cmd-opt-name">${escapeHtml(p.name)}</span>
              <span class="cmd-opt-sub">${escapeHtml(subModel)}</span>
            </div>
            ${isPresetAct ? '<svg class="cmd-check-icon" aria-hidden="true" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"></polyline></svg>' : ""}
          </div>
          <button type="button" class="cmd-preset-edit-btn" data-edit-preset-id="${escapeHtml(p.id)}" role="menuitem" tabindex="-1" aria-label="Edit preset ${escapeHtml(p.name)}">Edit</button>
        </div>
      `;
    });
  } else {
    presetsHtml += `<div class="cmd-presets-empty">No saved presets yet. Click + New Preset to bundle model, prompt &amp; tools.</div>`;
  }
  presetsHtml += `</div>`;

  // Assemble left column of unified popover (Custom Assistants first, then Local Models, Routing Strategies & Cloud Providers)
  if (modelsColEl) {
    let fullMenuHtml = "";
    const isCompareActive = typeof compareMode !== "undefined" && Boolean(compareMode);
    const activeCompareModels = typeof compareModels !== "undefined" && Array.isArray(compareModels) ? compareModels : [];
    const maxCompareModels = typeof COMPARE_MAX_MODELS !== "undefined" ? COMPARE_MAX_MODELS : 4;
    if (isCompareActive) {
      fullMenuHtml += `
        <div class="cmd-compare-banner" id="cmd-compare-banner" role="group" aria-label="Compare Mode Actions">
          <span class="cmd-compare-banner-title">Compare (${activeCompareModels.length}/${maxCompareModels})</span>
          <div class="cmd-compare-banner-actions">
            <button type="button" class="cmd-compare-banner-btn" id="cmd-compare-clear-btn" role="menuitem" tabindex="-1">Clear</button>
            <button type="button" class="cmd-compare-banner-btn is-primary" id="cmd-compare-done-btn" role="menuitem" tabindex="-1">Done</button>
          </div>
        </div>
      `;
    }
    fullMenuHtml += `${presetsHtml}<div class="cmd-divider" role="separator"></div>`;
    if (localHtml) {
      fullMenuHtml += `${localHtml}<div class="cmd-divider" role="separator"></div>`;
    }
    fullMenuHtml += stratHtml;
    if (cloudHtml) {
      fullMenuHtml += `<div class="cmd-divider" role="separator"></div><div class="cmd-group" role="group" aria-label="Cloud AI Providers"><div class="cmd-group-title" aria-hidden="true">Cloud AI Providers (Hover / Click)</div>${cloudHtml}</div>`;
    }
    const footerProfileLabel = typeof formatHwProfileLabel === "function"
      ? formatHwProfileLabel((typeof hwFitCache !== "undefined" && hwFitCache.profile) || _activeHwProfile)
      : _activeHwProfile;
    const footerMemSummary = typeof formatLiveMemorySummary === "function"
      ? formatLiveMemorySummary()
      : "";
    fullMenuHtml += `
      <div class="cmd-hw-footer" id="cmd-hw-footer" role="group" aria-label="Hardware and Model Actions">
        <div class="cmd-hw-footer-status">
          <span>KV: ${escapeHtml(footerProfileLabel)}</span>
          <span>${escapeHtml(footerMemSummary)}</span>
        </div>
        <div class="cmd-hw-footer-actions">
          <button type="button" class="cmd-hw-footer-btn" id="cmd-footer-optimize-btn" role="menuitem" tabindex="-1">Optimize Memory</button>
          <button type="button" class="cmd-hw-footer-btn" id="cmd-footer-models-btn" role="menuitem" tabindex="-1">Model Manager</button>
        </div>
      </div>
    `;
    modelsColEl.innerHTML = fullMenuHtml;

    const menuNewPresetBtn = modelsColEl.querySelector("#cmd-new-preset-btn");
    if (menuNewPresetBtn) {
      menuNewPresetBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof openPresetEditorDrawer === "function") {
          openPresetEditorDrawer(null, { returnFocusEl: document.getElementById("custom-model-trigger") });
        }
      });
    }
    modelsColEl.querySelectorAll(".cmd-preset-edit-btn").forEach((editBtn) => {
      editBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const pid = editBtn.getAttribute("data-edit-preset-id");
        const targetPreset = presetsList.find((p) => p && p.id === pid);
        if (targetPreset && typeof openPresetEditorDrawer === "function") {
          openPresetEditorDrawer(targetPreset, { returnFocusEl: document.getElementById("custom-model-trigger") });
        }
      });
    });
    const cmpClearBtn = modelsColEl.querySelector("#cmd-compare-clear-btn");
    if (cmpClearBtn) {
      cmpClearBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof compareModels !== "undefined") {
          compareModels = [];
        }
        try { localStorage.setItem("hugur_compare_models", "[]"); } catch (_) {}
        if (typeof syncCompareModeUi === "function") {
          syncCompareModeUi();
        }
        populateModelSelectors(availableModels);
      });
    }
    const cmpDoneBtn = modelsColEl.querySelector("#cmd-compare-done-btn");
    if (cmpDoneBtn) {
      cmpDoneBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeCustomModelMenu({ restoreFocus: true });
      });
    }

    const footerOptBtn = modelsColEl.querySelector("#cmd-footer-optimize-btn");
    if (footerOptBtn) {
      footerOptBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeCustomModelMenu();
        if (typeof openMemoryOptimizerModal === "function") {
          openMemoryOptimizerModal();
        }
      });
    }
    const footerModelsBtn = modelsColEl.querySelector("#cmd-footer-models-btn");
    if (footerModelsBtn) {
      footerModelsBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeCustomModelMenu();
        if (typeof switchTab === "function") {
          switchTab("models");
        }
      });
    }

    // Provider flyout interaction: click-to-pin & hover grace period
    modelsColEl.querySelectorAll(".cmd-provider-item").forEach((provItem) => {
      let leaveTimer = null;
      provItem.addEventListener("mouseenter", () => {
        if (leaveTimer) {
          clearTimeout(leaveTimer);
          leaveTimer = null;
        }
        provItem.classList.add("is-hovered");
        setProviderSubmenuExpanded(provItem, true);
        positionProviderSubmenu(provItem);
      });
      provItem.addEventListener("mouseleave", () => {
        leaveTimer = setTimeout(() => {
          provItem.classList.remove("is-hovered");
          if (!provItem.classList.contains("is-open")) {
            setProviderSubmenuExpanded(provItem, false);
          }
        }, 220); // 220ms grace buffer so diagonal mouse movement never loses flyout
      });
    });

    if (!modelsColEl.dataset.scrollBound) {
      modelsColEl.dataset.scrollBound = "1";
      modelsColEl.addEventListener("scroll", () => {
        const activeSub = modelsColEl.querySelector(".cmd-provider-item.is-hovered, .cmd-provider-item.is-open");
        if (activeSub) positionProviderSubmenu(activeSub);
      }, { passive: true });
      window.addEventListener("resize", () => {
        if (menuEl && !menuEl.classList.contains("hidden") && !menuEl.hasAttribute("hidden")) {
          positionUnifiedPopover();
          const activeSub = modelsColEl.querySelector(".cmd-provider-item.is-hovered, .cmd-provider-item.is-open");
          if (activeSub) positionProviderSubmenu(activeSub);
        }
      });
    }

    // Click on provider row toggles/pins submenu open
    modelsColEl.querySelectorAll(".cmd-provider-row").forEach((pRow) => {
      pRow.addEventListener("click", (e) => {
        e.stopPropagation();
        const item = pRow.closest(".cmd-provider-item");
        if (!item) return;
        const isOpen = item.classList.contains("is-open");
        modelsColEl.querySelectorAll(".cmd-provider-item.is-open").forEach((other) => {
          if (other !== item) {
            other.classList.remove("is-open");
            setProviderSubmenuExpanded(other, false);
          }
        });
        if (isOpen) {
          item.classList.remove("is-open");
          setProviderSubmenuExpanded(item, false);
        } else {
          item.classList.add("is-open");
          setProviderSubmenuExpanded(item, true);
          positionProviderSubmenu(item);
        }
      });
    });

    // Attach click events on all .cmd-option items
    modelsColEl.querySelectorAll(".cmd-option").forEach((optEl) => {
      optEl.addEventListener("click", (e) => {
        e.stopPropagation();
        activateCustomModelOption(optEl);
      });
    });

    if (customModelMenuController) {
      customModelMenuController.syncRovingTabindex();
    }

    if (menuWasOpen && (focusedOptionValue || focusedProviderId || focusedMenuItemId)) {
      let restoreEl = null;
      if (focusedOptionValue) {
        modelsColEl.querySelectorAll(".cmd-option").forEach((el) => {
          if (!restoreEl && el.getAttribute("data-value") === focusedOptionValue) {
            restoreEl = el;
          }
        });
      } else if (focusedProviderId) {
        modelsColEl.querySelectorAll(".cmd-provider-item").forEach((item) => {
          if (!restoreEl && item.getAttribute("data-provider-id") === focusedProviderId) {
            restoreEl = item.querySelector(".cmd-provider-row");
          }
        });
      } else if (focusedMenuItemId) {
        restoreEl = modelsColEl.querySelector(`#${focusedMenuItemId}`);
      }
      if (restoreEl && typeof restoreEl.focus === "function") {
        restoreEl.focus();
      }
    }
  }

  // If nothing selected, choose first available model option
  if (!hasSelected && headerModelSelect.options.length > 0) {
    headerModelSelect.options[0].selected = true;
    activeModel = headerModelSelect.options[0].value;
    activeDisplayLabel = headerModelSelect.options[0].textContent;
  }

  const activePresetForLabel = typeof getActivePresetObject === "function" ? getActivePresetObject() : null;
  if (activePresetForLabel) {
    const resolvedModelLabel = typeof getResolvedModelForPreset === "function"
      ? getResolvedModelForPreset(activePresetForLabel)
      : (activeDisplayLabel || currentVal || "auto");
    updateTriggerLabel(`${activePresetForLabel.name} · ${resolvedModelLabel}`);
  } else {
    updateTriggerLabel(activeDisplayLabel || currentVal || "Auto (Balanced Routing)");
  }
  if (typeof updateActivePresetBadge === "function") {
    updateActivePresetBadge();
  }
  if (typeof validateActivePresetResources === "function") {
    validateActivePresetResources();
  }
  updateChatPlaceholderForActiveModel();
  updateVirtualModelsBarActive(activeModel);
}

export function syncActiveModelAcrossViews(modelName) {
  activeModel = modelName;
  if (Array.isArray(availableModels)) {
    availableModels.forEach((m) => {
      if (m && typeof m === "object") {
        m.is_active = isSameModelTag(m.name, modelName);
      }
    });
  }
  if (headerModelSelect) {
    headerModelSelect.value = modelName;
  }
  if (typeof renderInstalledModels === "function" && installedModelsList && Array.isArray(availableModels)) {
    renderInstalledModels(availableModels);
  }
  if (typeof populateModelSelectors === "function") {
    populateModelSelectors(availableModels || []);
  }
  document.querySelectorAll(".phub-model-pill").forEach((pill) => {
    const isMatch = pill.getAttribute("data-model") === modelName;
    pill.classList.toggle("active", isMatch);
    pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
  });
}

export async function switchModel(modelName) {
  if (!isInternetOnline() && isCloudModelName(modelName)) {
    openOnlineConsentModal("internet", {
      onConfirm: () => switchModel(modelName),
    });
    return { ok: false, reason: "consent_required" };
  }
  const shouldPreload = isLocalModelName(modelName);
  try {
    if (shouldPreload) {
      _pendingPreloadModel = modelName;
      updateModelTriggerStatusBadge();
    } else {
      _pendingPreloadModel = null;
    }
    const res = await fetch(`${API_BASE}/api/models/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: modelName, preload: shouldPreload }),
    });
    const contentType = (res.headers && res.headers.get("content-type")) || "";
    let data = null;
    if (contentType.toLowerCase().includes("application/json")) {
      try {
        data = await res.json();
      } catch (_parseErr) {
        data = null;
      }
    }
    if (!res.ok || !data || !data.success) {
      _pendingPreloadModel = null;
      updateModelTriggerStatusBadge();
      const errMsg =
        (data && typeof data.error === "string" && data.error.trim()) ||
        (res.ok
          ? `Failed to switch model to ${modelName}.`
          : `Could not switch to ${modelName} (bridge returned HTTP ${res.status}).`);
      showToast(errMsg, "error", "Model Switch Failed");
      return { ok: false, reason: res.ok ? "api_error" : "http_error", error: errMsg };
    }
    if (typeof syncActiveModelAcrossViews === "function") {
      syncActiveModelAcrossViews(modelName);
    } else {
      activeModel = modelName;
      if (headerModelSelect) headerModelSelect.value = modelName;
      document.querySelectorAll(".phub-model-pill").forEach((pill) => {
        const isMatch = pill.getAttribute("data-model") === modelName;
        pill.classList.toggle("active", isMatch);
        pill.setAttribute("aria-pressed", isMatch ? "true" : "false");
      });
    }
    if (typeof updateTriggerLabel === "function") updateTriggerLabel(modelName);
    updateChatPlaceholderForActiveModel();
    updateVirtualModelsBarActive(modelName);
    if (data.lifecycle && typeof applyRuntimeLifecyclePatch === "function") {
      applyRuntimeLifecyclePatch(data.lifecycle);
    }
    if (data.preloading) {
      _pendingPreloadModel = data.loading_model || modelName;
      updateModelTriggerStatusBadge();
      triggerActiveMemoryPolling(true);
      showToast(`Loading ${modelName} into GPU memory...`, "info", "Preloading Model");
    } else {
      _pendingPreloadModel = null;
      updateModelTriggerStatusBadge();
      showToast(`Model switched to ${modelName}`, "success");
    }
    loadInstalledModels();
    if (typeof updateZeroKeySetupBanner === "function") {
      updateZeroKeySetupBanner();
    }
    return { ok: true, preloading: Boolean(data.preloading) };
  } catch (err) {
    _pendingPreloadModel = null;
    updateModelTriggerStatusBadge();
    const errMsg = _sanitizeHubErrorMessage(err, `Failed to switch model to ${modelName}.`);
    showToast(errMsg, "error", "Model Switch Failed");
    return { ok: false, reason: "network_error", error: errMsg };
  }
}

export async function checkInstallPathStorage(pathVal) {
  const infoEl = document.getElementById("install-modal-storage-info");
  const confirmBtn = document.getElementById("btn-confirm-install-model");
  if (!infoEl) return;
  infoEl.textContent = "Checking disk space, GPU/VRAM & RAM readiness...";
  infoEl.className = "storage-hint-ok";
  try {
    const modelTag = (currentInstallTargetModel && (currentInstallTargetModel.tag || currentInstallTargetModel.name)) || "";
    if (modelTag) {
      const pq = `?model=${encodeURIComponent(modelTag)}${pathVal ? `&path=${encodeURIComponent(pathVal)}` : ""}`;
      const pRes = await fetch(`${API_BASE}/api/models/preflight_fit${pq}`);
      const fit = await pRes.json();
      if (fit && fit.success) {
        const diskLabel = `${fit.disk_free_gb} GB free (need ~${fit.required_disk_gb} GB)`;
        if (!fit.disk_ok) {
          infoEl.textContent = `Insufficient Disk: ${diskLabel} · ${fit.advisory || ""}`;
          infoEl.className = "storage-hint-warn";
          if (confirmBtn && !isModelDownloading) confirmBtn.disabled = true;
          return;
        }
        if (confirmBtn && !isModelDownloading) confirmBtn.disabled = false;
        infoEl.textContent = `Ready [${fit.fit_mode || "OK"}] · ${diskLabel} · ${fit.gpu_label || fit.gpu_backend || "CPU"}`;
        infoEl.className = fit.run_ready ? "storage-hint-ok" : "storage-hint-warn";
        return;
      }
    }
    const q = pathVal ? `?path=${encodeURIComponent(pathVal)}` : "";
    const res = await fetch(`${API_BASE}/api/models/storage${q}`);
    const data = await res.json();
    if (data.success && data.storage) {
      const free = data.storage.free_gb;
      const drive = data.storage.drive || "C:";
      if (free < 2.0) {
        infoEl.textContent = `Low Disk Space: Only ${free} GB Free on ${drive}`;
        infoEl.className = "storage-hint-warn";
      } else {
        infoEl.textContent = `Storage Available: ${free} GB Free on ${drive}`;
        infoEl.className = "storage-hint-ok";
      }
    } else {
      infoEl.textContent = "Custom folder destination verified.";
    }
  } catch (e) {
    infoEl.textContent = "Storage destination verified.";
  }
}

export async function openModelInstallModal(modelInfo, autoStart = false) {
  currentInstallTargetModel = modelInfo;

  const modal = document.getElementById("model-install-modal");
  const titleEl = document.getElementById("install-modal-title");
  const tagEl = document.getElementById("install-modal-model-tag");
  const sizeEl = document.getElementById("install-modal-model-size");
  const descEl = document.getElementById("install-modal-model-desc");
  const pathInput = document.getElementById("install-modal-path-input");
  const progressSec = document.getElementById("install-modal-progress-section");
  const confirmBtn = document.getElementById("btn-confirm-install-model");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (!modal) return;

  // Unhide modal immediately for instant click response and ensure display is flex
  modal.classList.remove("hidden");
  modal.style.display = "flex";

  const mTag = modelInfo.tag || modelInfo.name;
  if (titleEl) titleEl.textContent = `Install AI Model: ${modelInfo.name || modelInfo.tag}`;
  if (tagEl) tagEl.textContent = mTag;
  if (sizeEl) sizeEl.textContent = modelInfo.size ? `~${modelInfo.size}` : "Variable";
  if (descEl) descEl.textContent = modelInfo.desc || "High-performance open weights calibrated for coding, fast chat and deep reasoning.";

  // Populate install destination path cleanly from current storage or live API
  const defaultPath = currentInstallTargetPath || (pathInput && pathInput.value ? pathInput.value : "") || "";
  if (modelInfo.targetPath && pathInput) {
    pathInput.value = modelInfo.targetPath;
    checkInstallPathStorage(modelInfo.targetPath);
  } else if (pathInput) {
    if (!pathInput.value) pathInput.value = defaultPath;
    checkInstallPathStorage(pathInput.value);
  }

  // Non-blocking background fetch for live storage directory info
  fetch(`${API_BASE}/api/models/storage`)
    .then((res) => res.json())
    .then((data) => {
      if (data && data.success && data.path && pathInput && !modelInfo.targetPath && !currentInstallTargetPath) {
        pathInput.value = data.path;
        checkInstallPathStorage(data.path);
      }
    })
    .catch(() => {});

  // Check if this model is actively downloading or paused
  const normActive = (activeDownloadingModelTag || "").trim().toLowerCase();
  const normTag = (mTag || "").trim().toLowerCase();
  const normName = (modelInfo.name || "").trim().toLowerCase();
  const isThisActive = (isModelDownloading || isDownloadPaused) && normActive && (
    isSameModelTag(normActive, normTag) ||
    isSameModelTag(normActive, normName)
  );

  if (isModelDownloading && !isThisActive) {
    showToast(`Download already in progress: '${activeDownloadingModelTag}' (${Math.round(activeDownloadPct)}%).`, "warning", "Download in Progress");
    const activeObj = latestRecommendedModels.find(r => isSameModelTag(r.tag, activeDownloadingModelTag) || isSameModelTag(r.name, activeDownloadingModelTag)) || {
      tag: activeDownloadingModelTag,
      name: activeDownloadingModelTag,
      size: "Variable",
      desc: "Currently downloading model weights...",
    };
    return openModelInstallModal(activeObj, false);
  }

  if (isThisActive && progressSec) {
    progressSec.classList.remove("hidden");
    syncDownloadUI(activeDownloadPct, activeDownloadStatus, activeDownloadBytes, isDownloadPaused);
    if (confirmLabel) confirmLabel.textContent = isDownloadPaused ? "Resume Download" : "Run in Background & Close";
    if (cancelBtn) cancelBtn.style.display = "";
  } else {
    // Modal always opens in review/configure mode: user can freely check/browse path before confirming
    if (progressSec) progressSec.classList.add("hidden");
    if (confirmBtn) {
      confirmBtn.disabled = false;
      confirmBtn.classList.remove("btn-secondary");
      confirmBtn.classList.add("btn-primary");
    }
    if (confirmLabel) confirmLabel.textContent = "Confirm & Download Model";
    if (cancelBtn) cancelBtn.style.display = "";
  }
}

export function handleDownloadSuccess(modelName) {
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadAbortController = null;
  activeDownloadPct = 100;
  activeDownloadSpeed = "";

  if (window.HugurA11y && typeof window.HugurA11y.announceProgressMilestone === "function") {
    window.HugurA11y.announceProgressMilestone(`model-download:${modelName || "Model"}`, {
      label: `Downloading ${modelName || "Model"}`,
      status: "completed",
      pct: 100,
      silent: true,
    });
  }

  syncDownloadUI(100, `Successfully installed ${modelName}!`, activeDownloadBytes, false, "");

  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");
  if (confirmLabel) confirmLabel.textContent = "Done / Close";
  if (cancelBtn) cancelBtn.style.display = "none";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  hideDownloadWidgets();
  dismissInlineSetupCard();
  showToast(`Successfully downloaded and installed ${modelName}!`, "success", "Download Complete");
  const isEmbeddingInstall =
    /(?:embed|bge-|e5-|minilm)/i.test(modelName || "") ||
    (currentInstallTargetModel && currentInstallTargetModel.model_type === "embedding");
  Promise.resolve(loadInstalledModels())
    .then(() => {
      if (modelName && !isEmbeddingInstall) {
        return switchModel(modelName);
      }
    })
    .catch(() => {});
  loadRecommendedModels();
  loadModelStoragePath();
  if (typeof fetchRagCollections === "function") {
    fetchRagCollections();
  }
}

export function formatDownloadError(rawError) {
  if (!rawError) return "An unexpected error occurred during download.";
  if (typeof rawError !== "string") {
    try {
      rawError = JSON.stringify(rawError);
    } catch (_) {
      rawError = String(rawError);
    }
  }

  const lower = rawError.toLowerCase();

  // Check for Cloudflare 522 or connection timeout (do not match unrelated Cloudflare provider messages)
  if (rawError.includes("522") || lower.includes("cloudflare 522") || lower.includes("registry.ollama.ai") || lower.includes("connection timed out") || lower.includes("timed out")) {
    return "Ollama Registry Connection Timeout (Cloudflare 522). The official model registry (registry.ollama.ai) is temporarily overloaded or unreachable. Please wait 1-2 minutes and click Retry.";
  }
  // Check for 502 / 503 / 504 server errors
  if (rawError.includes("502") || rawError.includes("503") || lower.includes("bad gateway") || lower.includes("service unavailable")) {
    return "Ollama Registry Gateway Error (502/503). Registry service is temporarily unavailable. Please retry shortly.";
  }
  if (rawError.includes("504") || lower.includes("gateway timeout") || lower.includes("request timed out")) {
    return "Network Gateway Timeout (504). Connection timed out while downloading model layers. Please check your internet connection.";
  }
  // Check for disk full
  if (lower.includes("no space left on device") || rawError.includes("DISK_FULL") || lower.includes("disk full") || lower.includes("not enough disk space")) {
    return "Insufficient disk storage. Please free up space on your drive or configure an external model storage path.";
  }
  // Check for model not found
  if (lower.includes("file does not exist") || lower.includes("manifest: file does not exist") || lower.includes("not found") || rawError.includes("404")) {
    return "Model manifest not found on Ollama registry. Please check if the model name or tag is correct.";
  }
  // If JSON is embedded in the error string, parse detail or title
  const jsonMatch = rawError.match(/\{[\s\S]*\}/);
  if (jsonMatch) {
    try {
      const parsed = JSON.parse(jsonMatch[0]);
      if (parsed.detail) return parsed.detail;
      if (parsed.title) return parsed.title;
      if (parsed.message) return parsed.message;
    } catch (_) {}
  }
  // Clean up prefix
  return rawError.replace(/^pull model manifest:\s*/i, "").replace(/^error:\s*/i, "").trim();
}

export function handleDownloadFailure(errorMsg) {
  const failedTag = activeDownloadingModelTag || "Model";
  isModelDownloading = false;
  isDownloadPaused = false;
  activeDownloadingModelTag = null;
  activeDownloadAbortController = null;

  if (window.HugurA11y && typeof window.HugurA11y.announceProgressMilestone === "function") {
    window.HugurA11y.announceProgressMilestone(`model-download:${failedTag}`, {
      label: `Downloading ${failedTag}`,
      status: "failed",
      pct: activeDownloadPct,
      silent: true,
    });
  }

  const friendlyError = formatDownloadError(errorMsg);
  activeDownloadSpeed = "";

  syncDownloadUI(0, `Download failed: ${friendlyError}`, "0 MB / 0 MB", false, "");
  hideDownloadWidgets();
  resetInlineSetupDownloadUI(friendlyError);

  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");
  if (confirmLabel) confirmLabel.textContent = "Close";
  if (cancelBtn) cancelBtn.style.display = "";

  if (btnPullModel) {
    btnPullModel.disabled = false;
    btnPullModel.innerHTML = `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg><span>Start Download & Install</span>`;
  }

  showToast(`Model download failed: ${friendlyError}`, "error");
  if (latestRecommendedModels.length > 0) {
    renderRecommendedModels(latestRecommendedModels);
  }
}

export function startModelDownload(modelInfo, targetPath = "") {
  currentInstallTargetModel = modelInfo;
  currentInstallTargetPath = targetPath;
  const modelName = modelInfo.tag || modelInfo.name;
  isModelDownloading = true;
  isDownloadPaused = false;
  activeDownloadingModelTag = modelName;
  activeDownloadAbortController = new AbortController();
  activeDownloadPct = 0;
  activeDownloadBytes = "0 MB / 0 MB";
  activeDownloadSpeed = "";
  let lastSpeedSampleTime = Date.now();
  let lastSpeedSampleBytes = 0;

  if (window.HugurA11y) {
    if (typeof window.HugurA11y.resetProgressMilestones === "function") {
      window.HugurA11y.resetProgressMilestones(`model-download:${modelName}`);
    }
    if (typeof window.HugurA11y.announceProgressMilestone === "function") {
      window.HugurA11y.announceProgressMilestone(`model-download:${modelName}`, {
        label: `Downloading ${modelName}`,
        status: "started",
        pct: 0,
      });
    }
  }

  const progressSec = document.getElementById("install-modal-progress-section");
  const targetEl = document.getElementById("install-modal-save-target");
  const confirmLabel = document.getElementById("btn-confirm-install-label");
  const cancelBtn = document.getElementById("btn-cancel-install-modal");

  if (progressSec) progressSec.classList.remove("hidden");
  if (targetEl) targetEl.textContent = targetPath ? `Target: ${targetPath.split(/[\/\\]/).filter(Boolean).pop() || targetPath}` : "Target: Default models folder";
  if (confirmLabel) confirmLabel.textContent = "Run in Background & Close";
  if (cancelBtn) cancelBtn.style.display = "";

  syncDownloadUI(activeDownloadPct || 0, `Connecting & initializing download for ${modelName}...`, activeDownloadBytes || "0 MB / 0 MB", false);

  if (btnPullModel) {
    btnPullModel.disabled = true;
    btnPullModel.innerHTML = `<span class="spinner-inline"></span> <span>Downloading ${escapeHtml(modelName)}...</span>`;
  }

  if (latestRecommendedModels.length > 0) {
    renderRecommendedModels(latestRecommendedModels);
  }

  const payload = { model: modelName };
  if (targetPath) payload.path = targetPath;
  if (modelInfo.hf_url) payload.hf_url = modelInfo.hf_url;
  if (modelInfo.repo_id) payload.repo_id = modelInfo.repo_id;
  if (modelInfo.filename) payload.filename = modelInfo.filename;
  if (modelInfo.size_bytes) payload.size_bytes = modelInfo.size_bytes;

  fetch(`${API_BASE}/api/models/pull`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: activeDownloadAbortController.signal,
  }).then(async (response) => {
    if (!response.ok) {
      let errDetail = `Server responded with status ${response.status}`;
      try {
        const errJson = await response.json();
        if (errJson.error) errDetail = errJson.error;
      } catch (_) {}
      throw new Error(errDetail);
    }

    let hasCompletedSuccess = false;
    let terminalHandled = false;

    await consumeSseStream(response.body, {
      signal: activeDownloadAbortController.signal,
      flushTailOnEof: true,
      onEvent: (_evName, rawData) => {
        try {
          const d = JSON.parse(rawData);
          if (d.error) {
            terminalHandled = true;
            handleDownloadFailure(d.error);
            return false;
          }
          if (d.status === "error") {
            terminalHandled = true;
            handleDownloadFailure(d.error || "Model download error encountered.");
            return false;
          }
          if (d.status === "success" || (typeof d.status === "string" && d.status.toLowerCase().includes("installed successfully"))) {
            hasCompletedSuccess = true;
          }

          let statusMsg = d.status || "";
          let bytesStr = activeDownloadBytes;
          let speedStr = activeDownloadSpeed;
          let pct = activeDownloadPct || 0;

          const isRuntimePhase = d.phase === "runtime" || /runtime|cudart|extracting|\.zip|llama\.cpp|stable-diffusion\.cpp/i.test(statusMsg);
          if (typeof d.total === "number" && d.total > 0 && typeof d.completed === "number") {
            const nowMs = Date.now();
            const deltaMs = nowMs - lastSpeedSampleTime;
            if (d.completed < lastSpeedSampleBytes) {
              lastSpeedSampleBytes = d.completed;
              lastSpeedSampleTime = nowMs;
            } else if (deltaMs >= 450 && d.completed > lastSpeedSampleBytes) {
              const bytesPerSec = ((d.completed - lastSpeedSampleBytes) * 1000) / deltaMs;
              if (bytesPerSec >= 1024 * 1024) {
                speedStr = `${(bytesPerSec / (1024 * 1024)).toFixed(1)} MB/s`;
              } else if (bytesPerSec >= 1024) {
                speedStr = `${Math.round(bytesPerSec / 1024)} KB/s`;
              }
              lastSpeedSampleBytes = d.completed;
              lastSpeedSampleTime = nowMs;
            }
            if (isRuntimePhase) {
              pct = Math.max(pct, Math.max(1, Math.min(12, Math.round((d.completed / d.total) * 12))));
              const completedMB = (d.completed / (1024 * 1024)).toFixed(1);
              const totalMB = (d.total / (1024 * 1024)).toFixed(1);
              bytesStr = `Runtime ${completedMB} MB / ${totalMB} MB`;
            } else if (d.total >= 5 * 1024 * 1024) {
              const baseOffset = pct <= 12 && statusMsg.includes("[1/") ? 12 : 0;
              const rawPct = Math.round((d.completed / d.total) * 100);
              pct = Math.min(99, Math.max(baseOffset > 0 ? 12 : 2, rawPct));
              if (d.completed === 0) pct = Math.max(pct, 1);
              const completedMB = (d.completed / (1024 * 1024)).toFixed(1);
              const totalMB = (d.total / (1024 * 1024)).toFixed(1);
              bytesStr = `${completedMB} MB / ${totalMB} MB`;
            } else {
              pct = Math.max(pct, 1);
              const completedKB = (d.completed / 1024).toFixed(0);
              const totalKB = (d.total / 1024).toFixed(0);
              bytesStr = statusMsg.includes("Connecting") ? statusMsg : `${completedKB} KB / ${totalKB} KB (Preparing)`;
            }
          } else if (statusMsg) {
            pct = Math.max(pct, 1);
          }

          if (hasCompletedSuccess) {
            pct = 100;
            statusMsg = `Successfully installed ${modelName}!`;
            speedStr = "";
          }

          syncDownloadUI(pct, statusMsg, bytesStr, false, speedStr);

          if (hasCompletedSuccess) {
            terminalHandled = true;
            handleDownloadSuccess(modelName);
            return false;
          }
        } catch (e) {}
      },
    });

    if (!terminalHandled && !activeDownloadAbortController?.signal?.aborted && !isDownloadPaused) {
      if (hasCompletedSuccess) {
        handleDownloadSuccess(modelName);
      } else {
        handleDownloadFailure("Download was interrupted before completion. Model weights were not fully saved.");
      }
    }
  }).catch(err => {
    if (err.name === "AbortError" || isDownloadPaused) {
      return;
    }
    handleDownloadFailure(err.message);
  });
}

export function pullModel(modelName, targetPath = "") {
  openModelInstallModal({
    tag: modelName,
    name: modelName,
    size: "Variable",
    desc: "Local open-weight intelligence model.",
    targetPath: targetPath,
  });
}

// 7. Cloud Keys & Config
export function setupCloudKeys() {
  // Wire GitHub PAT save/clear + initial status load
  const ghInput = document.getElementById("github-token-input");
  const ghSaveBtn = document.getElementById("btn-save-github-token");
  const ghClearBtn = document.getElementById("btn-clear-github-token");
  const ghBadge = document.getElementById("github-token-status");
  const refreshGhStatus = async () => {
    try {
      const r = await fetch(`${API_BASE}/api/github/config`);
      const d = await r.json();
      if (ghBadge && d && d.success) {
        ghBadge.textContent = d.configured ? `Configured (${d.source}: ${d.masked})` : "Using Git Credential Manager / None";
      }
    } catch (_) {}
  };
  refreshGhStatus();
  if (ghSaveBtn && ghInput) {
    ghSaveBtn.addEventListener("click", async () => {
      const tok = ghInput.value.trim();
      if (!tok) { showToast("Enter a GitHub token first.", "warn"); return; }
      const r = await fetch(`${API_BASE}/api/github/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: tok }),
      });
      const d = await r.json();
      if (d.success) {
        ghInput.value = "";
        showToast(d.message || "GitHub token saved.", "success");
        refreshGhStatus();
      } else {
        showToast(d.error || "Invalid token", "error");
      }
    });
  }
  if (ghClearBtn) {
    ghClearBtn.addEventListener("click", async () => {
      await fetch(`${API_BASE}/api/github/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: "" }),
      });
      showToast("GitHub token cleared.", "info");
      refreshGhStatus();
    });
  }
  const btnTestCloudModel = document.getElementById("btn-test-cloud-model");
  const cloudConnDot = document.getElementById("cloud-conn-dot");
  const cloudConnStatus = document.getElementById("cloud-conn-status");
  const btnTestCloudLabel = document.getElementById("btn-test-cloud-label");
  const btnFetchCloudModels = document.getElementById("btn-fetch-cloud-models");
  const btnFetchCloudModelsLabel = document.getElementById("btn-fetch-cloud-models-label");
  const cloudDiscoverStatus = document.getElementById("cloud-discover-status");
  const cloudDiscoverNotice = document.getElementById("cloud-discover-notice");
  const cloudModelPicker = document.getElementById("cloud-model-picker");
  const btnToggleModelPicker = document.getElementById("btn-toggle-model-picker");
  const cfgModelSearch = document.getElementById("cfg-model-search");
  const cloudDiscoveredModelsList = document.getElementById("cloud-discovered-models-list");
  const cloudTrustPortRow = document.getElementById("cloud-trust-port-row");
  const cfgTrustLoopbackPort = document.getElementById("cfg-trust-loopback-port");
  const cloudTrustPortText = document.getElementById("cloud-trust-port-text");
  let selectedPresetProv = "custom";
  let selectedPresetZero = false;
  let discoveredCloudModels = [];

  const DEFAULT_LOCAL_LOOPBACK_PORTS = [11434, 3001, 1234, 1337, 8000, 8080, 10000];

  const parseLoopbackPort = (rawUrl) => {
    const clean = (rawUrl || "").trim();
    if (!clean) return null;
    try {
      const parsed = new URL(clean);
      const host = (parsed.hostname || "").toLowerCase();
      if (host !== "127.0.0.1" && host !== "localhost" && host !== "::1" && host !== "[::1]") {
        return null;
      }
      const port = parsed.port
        ? Number(parsed.port)
        : parsed.protocol === "https:"
          ? 443
          : 80;
      return Number.isInteger(port) && port >= 1 && port <= 65535 ? port : null;
    } catch {
      return null;
    }
  };

  const getAllowedLocalLoopbackPorts = () => {
    const fromServer = Array.isArray(window.__allowedLoopbackPorts)
      ? window.__allowedLoopbackPorts
      : DEFAULT_LOCAL_LOOPBACK_PORTS;
    const trusted = Array.isArray(window.__trustedLoopbackPorts)
      ? window.__trustedLoopbackPorts
      : [];
    return new Set([...DEFAULT_LOCAL_LOOPBACK_PORTS, ...fromServer, ...trusted]);
  };

  const isAllowedLocalLoopbackUrl = (rawUrl) => {
    const port = parseLoopbackPort(rawUrl);
    if (port === null) return false;
    if (getAllowedLocalLoopbackPorts().has(port)) return true;
    return Boolean(cfgTrustLoopbackPort?.checked) && port >= 1024;
  };

  const syncCustomPortTrustVisibility = (forceShow = false, attention = false) => {
    if (!cloudTrustPortRow) return;
    const port = parseLoopbackPort(cfgProviderUrl?.value || "");
    const allowed = getAllowedLocalLoopbackPorts();
    const isCustomLoopback = port !== null && !allowed.has(port);
    if (isCustomLoopback || forceShow) {
      cloudTrustPortRow.hidden = false;
      cloudTrustPortRow.classList.toggle("needs-attention", Boolean(attention));
      if (cloudTrustPortText) {
        cloudTrustPortText.textContent =
          port !== null
            ? `Trust custom localhost port :${port}`
            : "Trust custom localhost port";
      }
    } else {
      cloudTrustPortRow.hidden = true;
      cloudTrustPortRow.classList.remove("needs-attention");
      if (cfgTrustLoopbackPort) cfgTrustLoopbackPort.checked = false;
    }
  };

  const setDiscoverStatus = (state, text = "") => {
    if (!cloudDiscoverStatus) return;
    cloudDiscoverStatus.textContent = "";
    cloudDiscoverStatus.className = state
      ? `cloud-discover-status ${state}`
      : "cloud-discover-status";
    if (!text) return;
    const dot = document.createElement("span");
    dot.className = "cloud-discover-status-dot";
    dot.setAttribute("aria-hidden", "true");
    cloudDiscoverStatus.appendChild(dot);
    cloudDiscoverStatus.appendChild(document.createTextNode(text));
  };

  const setDiscoverNotice = (text = "", isError = false) => {
    if (!cloudDiscoverNotice) return;
    if (!text) {
      cloudDiscoverNotice.hidden = true;
      cloudDiscoverNotice.textContent = "";
      cloudDiscoverNotice.classList.remove("error");
      return;
    }
    cloudDiscoverNotice.hidden = false;
    cloudDiscoverNotice.classList.toggle("error", Boolean(isError));
    cloudDiscoverNotice.textContent = text;
  };

  const setPickerExpanded = (expanded) => {
    if (!cloudModelPicker || !btnToggleModelPicker) return;
    const show = Boolean(expanded) && discoveredCloudModels.length > 0;
    cloudModelPicker.hidden = !show;
    btnToggleModelPicker.setAttribute("aria-expanded", String(show));
  };

  const renderDiscoveredModelOptions = (filterQuery = "") => {
    if (!cloudDiscoveredModelsList) return;
    cloudDiscoveredModelsList.textContent = "";
    const q = (filterQuery || "").trim().toLowerCase();
    const currentSelected = (cfgModelName?.value || "").trim();
    const filtered = discoveredCloudModels.filter((m) =>
      !q ? true : m.toLowerCase().includes(q)
    );
    if (!filtered.length) {
      const emptyLi = document.createElement("li");
      emptyLi.className = "cloud-model-empty";
      emptyLi.textContent = q
        ? `No discovered models matching "${filterQuery.trim()}".`
        : "No models returned by endpoint.";
      cloudDiscoveredModelsList.appendChild(emptyLi);
      return;
    }
    filtered.forEach((modelId) => {
      const li = document.createElement("li");
      li.setAttribute("role", "presentation");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cloud-model-option";
      btn.setAttribute("role", "option");
      const isSelected = modelId === currentSelected;
      btn.setAttribute("aria-selected", String(isSelected));
      if (isSelected) btn.classList.add("is-selected");

      const labelSpan = document.createElement("span");
      labelSpan.textContent = modelId;
      btn.appendChild(labelSpan);

      if (isSelected) {
        const svgNS = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(svgNS, "svg");
        svg.setAttribute("class", "cloud-model-option-check");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("fill", "none");
        svg.setAttribute("stroke", "currentColor");
        svg.setAttribute("stroke-width", "2.2");
        svg.setAttribute("aria-hidden", "true");
        const poly = document.createElementNS(svgNS, "polyline");
        poly.setAttribute("points", "20 6 9 17 4 12");
        svg.appendChild(poly);
        btn.appendChild(svg);
      }

      btn.addEventListener("click", () => {
        if (cfgModelName) cfgModelName.value = modelId;
        renderDiscoveredModelOptions(cfgModelSearch?.value || "");
        resetCloudConnIndicator();
      });
      li.appendChild(btn);
      cloudDiscoveredModelsList.appendChild(li);
    });
  };

  const setCloudConnIndicator = (state, text = "") => {
    if (cloudConnDot) {
      cloudConnDot.className = state ? `conn-dot ${state}` : "conn-dot";
    }
    if (cloudConnStatus) {
      cloudConnStatus.className = state ? `conn-status-text ${state}` : "conn-status-text";
      cloudConnStatus.textContent = text;
    }
  };

  const resetCloudConnIndicator = () => {
    setCloudConnIndicator("", "");
    if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Test Connection";
  };

  [cfgModelName, cfgProviderUrl, cfgApiKey].forEach((inp) => {
    inp?.addEventListener("input", resetCloudConnIndicator);
  });
  cfgProviderUrl?.addEventListener("input", () => {
    syncCustomPortTrustVisibility(false, false);
    setDiscoverNotice("");
  });
  cfgModelName?.addEventListener("input", () => {
    if (discoveredCloudModels.length > 0) {
      renderDiscoveredModelOptions(cfgModelSearch?.value || "");
    }
  });
  cfgModelSearch?.addEventListener("input", () => {
    renderDiscoveredModelOptions(cfgModelSearch.value);
  });
  btnToggleModelPicker?.addEventListener("click", () => {
    const isOpen = btnToggleModelPicker.getAttribute("aria-expanded") === "true";
    setPickerExpanded(!isOpen);
  });
  document.querySelectorAll('input[name="model-type"]').forEach((r) => {
    r.addEventListener("change", resetCloudConnIndicator);
  });

  document.querySelectorAll(".preset-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".preset-pill").forEach((other) => {
        other.setAttribute("aria-pressed", String(other === btn));
      });
      cfgModelName.value = btn.getAttribute("data-name") || "";
      cfgProviderUrl.value = btn.getAttribute("data-url") || "";
      selectedPresetProv = btn.getAttribute("data-prov") || "custom";
      selectedPresetZero = btn.getAttribute("data-zero") === "true";
      const isLocalPreset = btn.getAttribute("data-local") === "true";
      cfgApiKey.dataset.zeroKey = selectedPresetZero ? "true" : "false";
      const mtype = btn.getAttribute("data-type") || "chat";
      const radio = document.querySelector(`input[name="model-type"][value="${mtype}"]`);
      if (radio) radio.checked = true;
      discoveredCloudModels = [];
      if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
      setPickerExpanded(false);
      setDiscoverStatus("", "");
      setDiscoverNotice("");
      syncCustomPortTrustVisibility(false, false);
      resetCloudConnIndicator();
      if (isLocalPreset) {
        cfgApiKey.value = "";
      } else if (selectedPresetZero) {
        cfgApiKey.value = "zero-key-open";
      } else {
        cfgApiKey.value = "";
        cfgApiKey.focus();
      }
    });
  });

  btnFetchCloudModels?.addEventListener("click", async () => {
    const providerUrl = cfgProviderUrl.value.trim();
    const apiKey = cfgApiKey.value.trim();
    const trustPort = Boolean(cfgTrustLoopbackPort?.checked);
    const isLoopbackTarget = parseLoopbackPort(providerUrl) !== null;

    if (!providerUrl) {
      setDiscoverStatus("fail", "Missing URL");
      showToast("Please enter a Provider / Base URL first.", "warning");
      return;
    }

    if (!isInternetOnline() && !isLoopbackTarget) {
      openOnlineConsentModal("internet");
      return;
    }

    btnFetchCloudModels.disabled = true;
    if (btnFetchCloudModelsLabel) btnFetchCloudModelsLabel.textContent = "Fetching...";
    setDiscoverStatus("loading", "Fetching /models...");
    setDiscoverNotice("");

    try {
      const res = await fetch(`${API_BASE}/api/cloud/discover_models`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider_url: providerUrl,
          api_key: apiKey,
          provider: selectedPresetProv || "custom",
          trust_loopback_port: trustPort,
        }),
      });
      const data = await res.json();
      const ms = Math.round((data.latency_sec || 0) * 1000);
      if (data.success) {
        discoveredCloudModels = Array.isArray(data.models) ? data.models : [];
        if (typeof data.trusted_port === "number") {
          const prev = Array.isArray(window.__trustedLoopbackPorts)
            ? window.__trustedLoopbackPorts
            : [];
          if (!prev.includes(data.trusted_port)) {
            window.__trustedLoopbackPorts = [...prev, data.trusted_port];
          }
          syncCustomPortTrustVisibility(false, false);
        }
        if (cfgModelSearch) cfgModelSearch.value = "";
        if (discoveredCloudModels.length > 0) {
          if (cfgModelName && !cfgModelName.value.trim()) {
            cfgModelName.value = discoveredCloudModels[0];
          }
          if (btnToggleModelPicker) btnToggleModelPicker.hidden = false;
          renderDiscoveredModelOptions("");
          setPickerExpanded(true);
          const plural = discoveredCloudModels.length === 1 ? "model" : "models";
          setDiscoverStatus("ok", `${discoveredCloudModels.length} ${plural} found in ${ms}ms`);
          setDiscoverNotice("");
        } else {
          if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
          setPickerExpanded(false);
          setDiscoverStatus("warn", `0 models in ${ms}ms`);
          setDiscoverNotice(
            "Endpoint responded but returned no models. Enter a model ID manually in Model Name."
          );
        }
      } else if (data.needs_loopback_trust) {
        discoveredCloudModels = [];
        if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
        setPickerExpanded(false);
        syncCustomPortTrustVisibility(true, true);
        setDiscoverStatus("warn", `Port :${data.loopback_port} needs trust`);
        setDiscoverNotice(data.error || "Enable 'Trust custom localhost port' and retry Fetch Models.");
      } else {
        discoveredCloudModels = [];
        if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
        setPickerExpanded(false);
        const isUnsupported = Boolean(data.unsupported);
        setDiscoverStatus(isUnsupported ? "warn" : "fail", isUnsupported ? "/models unavailable" : "Discovery failed");
        setDiscoverNotice(
          data.error || "Could not fetch /models. You can still type the model ID manually.",
          !isUnsupported
        );
      }
    } catch (err) {
      discoveredCloudModels = [];
      if (btnToggleModelPicker) btnToggleModelPicker.hidden = true;
      setPickerExpanded(false);
      setDiscoverStatus("fail", "Discovery error");
      setDiscoverNotice(`Could not query /models (${err.message}). Enter the model ID manually.`, true);
    } finally {
      btnFetchCloudModels.disabled = false;
      if (btnFetchCloudModelsLabel) btnFetchCloudModelsLabel.textContent = "Fetch Models";
    }
  });

  btnTestCloudModel?.addEventListener("click", async () => {
    const modelName = cfgModelName.value.trim();
    const providerUrl = cfgProviderUrl.value.trim();
    let apiKey = cfgApiKey.value.trim();
    const modelType = document.querySelector('input[name="model-type"]:checked')?.value || "chat";
    const trustPort = Boolean(cfgTrustLoopbackPort?.checked);
    const isLoopbackGw = isAllowedLocalLoopbackUrl(providerUrl);
    if (!apiKey && (selectedPresetZero || isLoopbackGw)) {
      apiKey = "zero-key-open";
    }

    if (!providerUrl) {
      setCloudConnIndicator("fail", "Missing URL");
      showToast("Please enter a Provider / Base URL first.", "warning");
      return;
    }

    if (!isInternetOnline() && !isLoopbackGw) {
      openOnlineConsentModal("internet");
      return;
    }

    btnTestCloudModel.disabled = true;
    if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Pinging...";
    setCloudConnIndicator("testing", "Pinging endpoint...");

    try {
      const res = await fetch(`${API_BASE}/api/cloud/test_connection`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: selectedPresetProv || "custom",
          model_name: modelName,
          provider_url: providerUrl,
          api_key: apiKey,
          model_type: modelType,
          trust_loopback_port: trustPort,
        }),
      });
      const data = await res.json();
      if (data.success) {
        const ms = Math.round((data.latency_sec || 0) * 1000);
        setCloudConnIndicator("ok", `Connected · ${ms}ms`);
        if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Test Connection";
        showToast(data.message || `Connection verified in ${ms}ms`, "success", "Connection OK");
      } else {
        const errMsg = data.message || data.error || "Connection failed";
        const shortErr = errMsg.length > 48 ? `${errMsg.slice(0, 45)}...` : errMsg;
        setCloudConnIndicator("fail", `Failed · ${shortErr}`);
        if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Retry Test";
        showToast(errMsg, "error", "Connection Failed");
      }
    } catch (err) {
      setCloudConnIndicator("fail", `Error · ${err.message}`);
      if (btnTestCloudLabel) btnTestCloudLabel.textContent = "Retry Test";
      showToast(`Connection test error: ${err.message}`, "error");
    } finally {
      btnTestCloudModel.disabled = false;
    }
  });

  btnToggleKeyVis?.addEventListener("click", () => {
    if (!cfgApiKey) return;
    const willShow = cfgApiKey.type === "password";
    cfgApiKey.type = willShow ? "text" : "password";
    btnToggleKeyVis.setAttribute("aria-pressed", String(willShow));
    btnToggleKeyVis.setAttribute("aria-label", willShow ? "Hide API key" : "Show API key");
  });

  cloudForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const modelName = cfgModelName.value.trim();
    const providerUrl = cfgProviderUrl.value.trim();
    let apiKey = cfgApiKey.value.trim();
    const modelType = document.querySelector('input[name="model-type"]:checked')?.value || "chat";
    const trustPort = Boolean(cfgTrustLoopbackPort?.checked);
    const isLoopbackGw = isAllowedLocalLoopbackUrl(providerUrl);
    if (!apiKey && (selectedPresetZero || isLoopbackGw)) {
      apiKey = "zero-key-open";
    }

    if (!modelName || !providerUrl || !apiKey) {
      showToast("Please fill in model name, provider URL, and API key", "warning");
      return;
    }

    try {
      const res = await fetch(`${API_BASE}/api/cloud/save_model`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model_name: modelName,
          provider_url: providerUrl,
          api_key: apiKey,
          model_type: modelType,
          provider: selectedPresetProv || "custom",
          trust_loopback_port: trustPort,
        }),
      });
      const data = await res.json();
      if (data.success) {
        showToast(`Cloud model "${modelName}" configured & activated!`, "success", "Model Connected");
        cfgApiKey.value = "";
        loadCloudModels();
      } else {
        showToast(data.error || "Failed to save cloud model", "error");
      }
    } catch (err) {
      showToast(`Save error: ${err.message}`, "error");
    }
  });

  initApiKeyModals();
}

export const PROVIDER_KEY_LINKS = {
  groq: { name: "Groq Cloud Console", url: "https://console.groq.com/keys" },
  cerebras: { name: "Cerebras Cloud Dashboard", url: "https://cloud.cerebras.ai/" },
  gemini: { name: "Google AI Studio", url: "https://aistudio.google.com/app/apikey" },
  nvidia: { name: "NVIDIA NIM Build Portal", url: "https://build.nvidia.com/settings/api-keys" },
  huggingface: { name: "HuggingFace Tokens", url: "https://huggingface.co/settings/tokens" },
  deepseek: { name: "DeepSeek Open Platform", url: "https://platform.deepseek.com/api_keys" },
  openrouter: { name: "OpenRouter Key Management", url: "https://openrouter.ai/keys" },
  mistral: { name: "Mistral La Plateforme", url: "https://console.mistral.ai/api-keys/" },
  cohere: { name: "Cohere Dashboard", url: "https://dashboard.cohere.com/api-keys" },
  zhipu: { name: "Z.ai / Zhipu API Console", url: "https://z.ai/manage-apikey/apikey-list" },
  siliconflow: { name: "SiliconFlow Console", url: "https://siliconflow.com" },
  ollama_cloud: { name: "Ollama Cloud Keys", url: "https://ollama.com/settings/keys" },
  cloudflare: { name: "Cloudflare Workers AI", url: "https://dash.cloudflare.com" },
  kilo: { name: "Kilo AI Gateway (Optional Key)", url: "https://app.kilo.ai" },
  ovh: { name: "OVH AI Endpoints", url: "https://endpoints.ai.cloud.ovh.net" },
  llm7: { name: "LLM7.io Free Token", url: "https://llm7.io" },
  aihorde: { name: "AI Horde Priority Key", url: "https://aihorde.net/register" },
  pollinations: { name: "Pollinations.ai", url: "https://enter.pollinations.ai/" },
  together: { name: "Together AI Settings", url: "https://api.together.xyz/settings/api-keys" },
};

let pendingRemoveProviderId = null;
let pendingRemoveProviderName = null;

export function openApiKeyModal(pId, pData) {
  const modal = document.getElementById("api-key-modal");
  const provIdInp = document.getElementById("key-modal-provider-id");
  const titleEl = document.getElementById("api-key-modal-title");
  const subtitleEl = document.getElementById("api-key-modal-subtitle");
  const keyInp = document.getElementById("key-modal-input");
  const helpEl = document.getElementById("key-modal-help");

  if (!modal || !provIdInp || !keyInp) return;

  const provName = pData?.name || pId.toUpperCase();
  provIdInp.value = pId;
  if (titleEl) titleEl.textContent = `Add API Key - ${provName}`;
  if (subtitleEl) subtitleEl.textContent = `Add an API key to the ${provName} provider pool.`;

  keyInp.value = "";
  keyInp.type = "password";
  const btnModalToggleVis = document.getElementById("btn-toggle-modal-key-visibility");
  if (btnModalToggleVis) {
    btnModalToggleVis.setAttribute("aria-pressed", "false");
    btnModalToggleVis.setAttribute("aria-label", "Show API key");
  }
  const iconEye = document.getElementById("icon-eye-key");
  if (iconEye) {
    iconEye.innerHTML = '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
  }

  if (helpEl) {
    const linkInfo = PROVIDER_KEY_LINKS[pId.toLowerCase()] || (pData?.signup_url ? { name: pData?.name || pId, url: pData.signup_url } : null);
    if (linkInfo && linkInfo.url) {
      helpEl.innerHTML = `Need a key? Get one for free at <a href="${escapeHtml(linkInfo.url)}" target="_blank" rel="noopener noreferrer" style="color: var(--accent-blue); text-decoration: underline;">${escapeHtml(linkInfo.name)}</a>.`;
    } else {
      helpEl.textContent = "Your API key is encrypted and stored in your local HUGUR configuration.";
    }
  }

  modal.classList.remove("hidden");
  modal.style.display = "flex";
  setTimeout(() => keyInp.focus(), 60);
}

export function closeApiKeyModal() {
  const modal = document.getElementById("api-key-modal");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
}

export function openRemoveKeyModal(pId, pData) {
  const modal = document.getElementById("api-key-remove-modal");
  const descEl = document.getElementById("remove-key-modal-desc");
  if (!modal) return;
  pendingRemoveProviderId = pId;
  pendingRemoveProviderName = pData?.name || pId.toUpperCase();
  if (descEl) {
    descEl.textContent = `Are you sure you want to remove the most recently added API key from the ${pendingRemoveProviderName} pool?`;
  }
  modal.classList.remove("hidden");
  modal.style.display = "flex";
}

export function closeRemoveKeyModal() {
  const modal = document.getElementById("api-key-remove-modal");
  if (modal) {
    modal.classList.add("hidden");
    modal.style.display = "none";
  }
  pendingRemoveProviderId = null;
  pendingRemoveProviderName = null;
}

export function initApiKeyModals() {
  const keyModal = document.getElementById("api-key-modal");
  const keyForm = document.getElementById("api-key-modal-form");
  const btnCloseKey = document.getElementById("btn-close-key-modal");
  const btnCancelKey = document.getElementById("btn-cancel-key-modal");
  const btnToggleVis = document.getElementById("btn-toggle-modal-key-visibility");
  const keyInp = document.getElementById("key-modal-input");

  btnCloseKey?.addEventListener("click", closeApiKeyModal);
  btnCancelKey?.addEventListener("click", closeApiKeyModal);
  keyModal?.addEventListener("click", (e) => {
    if (e.target === keyModal) closeApiKeyModal();
  });

  btnToggleVis?.addEventListener("click", () => {
    if (!keyInp) return;
    const isPass = keyInp.type === "password";
    keyInp.type = isPass ? "text" : "password";
    btnToggleVis.setAttribute("aria-pressed", String(isPass));
    btnToggleVis.setAttribute("aria-label", isPass ? "Hide API key" : "Show API key");
    const iconEye = document.getElementById("icon-eye-key");
    if (iconEye) {
      iconEye.innerHTML = isPass
        ? '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line>'
        : '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
    }
  });

  keyForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const provId = document.getElementById("key-modal-provider-id")?.value;
    const keyVal = keyInp?.value?.trim();
    if (!provId || !keyVal) return;

    const submitBtn = document.getElementById("btn-save-key-modal");
    if (submitBtn) submitBtn.disabled = true;

    try {
      const res = await fetch(`${API_BASE}/api/cloud/add_key`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provId, key: keyVal, api_key: keyVal }),
      });
      const resData = await res.json();
      if (resData.success) {
        closeApiKeyModal();
        showToast(resData.message || `API Key added to ${provId.toUpperCase()} pool (${resData.key_count || 1} keys active)`, "success", "Pool Expanded");
        loadCloudModels();
      } else {
        showToast(`Failed to add key: ${resData.error || resData.message || "Unknown error"}`, "error");
      }
    } catch (err) {
      showToast(`Error adding key: ${err.message}`, "error");
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  // Remove Key Modal
  const remModal = document.getElementById("api-key-remove-modal");
  const btnCloseRem = document.getElementById("btn-close-remove-key-modal");
  const btnCancelRem = document.getElementById("btn-cancel-remove-key-modal");
  const btnConfirmRem = document.getElementById("btn-confirm-remove-key-modal");

  btnCloseRem?.addEventListener("click", closeRemoveKeyModal);
  btnCancelRem?.addEventListener("click", closeRemoveKeyModal);
  remModal?.addEventListener("click", (e) => {
    if (e.target === remModal) closeRemoveKeyModal();
  });

  btnConfirmRem?.addEventListener("click", async () => {
    if (!pendingRemoveProviderId) return;
    const pId = pendingRemoveProviderId;
    const pName = pendingRemoveProviderName;
    btnConfirmRem.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/cloud/remove_key`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: pId, key_index: -1 }),
      });
      const resData = await res.json();
      if (resData.success) {
        closeRemoveKeyModal();
        showToast(`Key removed from ${pName} (${resData.remaining_keys || 0} remaining)`, "info");
        loadCloudModels();
      } else {
        showToast(`Failed to remove key: ${resData.error || resData.message || "Unknown error"}`, "error");
      }
    } catch (err) {
      showToast(`Error removing key: ${err.message}`, "error");
    } finally {
      btnConfirmRem.disabled = false;
    }
  });
}

export function classifyModelStrategy(modelName) {
  if (!modelName) return "auto";
  const m = String(modelName).toLowerCase();
  if (m === "auto" || m === "pai-auto") return "auto";
  if (m === "auto:fast" || m === "fast") return "auto:fast";
  if (m === "auto:smart" || m === "smart") return "auto:smart";
  if (m === "fusion" || m === "auto:fusion") return "fusion";

  const tier = classifyModelTier(modelName);
  return MODEL_TIER_STRATEGY[tier] || "auto";
}

export const CHAT_OPTION_MODE_CHIPS = [
  { id: "toggle-internet", label: "Internet" },
  { id: "toggle-factcheck", label: "Fact-Check" },
  { id: "chk-deep-think-mode", label: "Deep Think" },
  { id: "chk-chat-council-mode", label: "Model Council" },
  { id: "chk-pc-control-mode", label: "PC Control" },
];

export function positionHeaderFloatingPopover(triggerEl, panelEl) {
  if (!triggerEl || !panelEl || typeof window === "undefined") return;
  panelEl.classList.add("floating");
  const triggerRect = triggerEl.getBoundingClientRect();
  const panelRect = panelEl.getBoundingClientRect();
  const margin = 8;
  const vw = window.innerWidth || document.documentElement?.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement?.clientHeight || 800;
  const panelWidth = panelRect.width || 260;
  const panelHeight = panelRect.height || 240;

  let left = triggerRect.right - panelWidth;
  if (left + panelWidth > vw - margin) {
    left = vw - panelWidth - margin;
  }
  if (left < margin) {
    left = margin;
  }

  let top = triggerRect.bottom + 6;
  if (top + panelHeight > vh - margin && triggerRect.top - panelHeight - 6 >= margin) {
    top = triggerRect.top - panelHeight - 6;
  } else if (top + panelHeight > vh - margin) {
    top = Math.max(margin, vh - panelHeight - margin);
  }

  panelEl.style.left = `${Math.round(left)}px`;
  panelEl.style.top = `${Math.round(top)}px`;
  panelEl.style.right = "auto";
}

export function syncChatToolsBadge() {
  const aggregateBadge = document.getElementById("chat-tools-badge");
  if (!aggregateBadge) return;
  const badgeIds = [
    "branches-count-badge",
    "documents-active-count-badge",
    "preview-count-badge",
    "prompts-count-badge",
  ];
  let total = 0;
  badgeIds.forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    const val = parseInt(String(el.textContent || "0").trim(), 10);
    if (!Number.isNaN(val) && val > 0) {
      total += val;
    }
  });
  aggregateBadge.textContent = String(total);
  aggregateBadge.classList.toggle("hidden", total === 0);
  const trigger = document.getElementById("btn-chat-tools");
  if (trigger) {
    trigger.setAttribute("aria-label", total > 0 ? `Tools ${total}` : "Tools");
  }
}

export function closeChatToolsMenu({ restoreFocus = false } = {}) {
  const menu = document.getElementById("chat-tools-menu");
  const trigger = document.getElementById("btn-chat-tools");
  const exportMenu = document.getElementById("chat-header-export-menu");
  const exportBtn = document.getElementById("btn-export-current-chat");
  if (exportMenu) exportMenu.classList.add("hidden");
  if (exportBtn) exportBtn.setAttribute("aria-expanded", "false");
  if (!menu || !trigger) return;
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("chat-tools-menu")) {
    DisclosureOverlayController.close("chat-tools-menu", { restoreFocus });
    return;
  }
  const wasOpen = !menu.classList.contains("hidden");
  menu.classList.add("hidden");
  menu.setAttribute("aria-hidden", "true");
  try { menu.inert = true; } catch (_) {}
  menu.setAttribute("inert", "");
  trigger.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus) {
    trigger.focus();
  }
}

export function syncChatHeaderCompactMode() {
  const headerBar = document.querySelector(".chat-header-bar");
  if (!headerBar || typeof window === "undefined") return;
  const mainCol = document.querySelector(".chat-main-column");
  const barWidth = headerBar.clientWidth || 0;
  const mainColWidth = mainCol ? mainCol.clientWidth : barWidth;
  const anyRightDrawerOpen = Boolean(
    document.querySelector(
      "#chat-params-inspector:not(.collapsed), #documents-drawer:not(.collapsed), #branches-drawer:not(.collapsed), #prompts-drawer:not(.collapsed), #artifact-preview-drawer:not(.collapsed), #preset-editor-drawer:not(.collapsed)"
    )
  );
  const shouldCompact =
    window.innerWidth <= 1024 ||
    (barWidth > 0 && barWidth <= 760) ||
    (anyRightDrawerOpen &&
      ((barWidth > 0 && barWidth <= 920) || (mainColWidth > 0 && mainColWidth <= 760)));
  headerBar.classList.toggle("is-compact", shouldCompact);
}

export function setupChatToolsMenu() {
  const trigger = document.getElementById("btn-chat-tools");
  const menu = document.getElementById("chat-tools-menu");

  if (typeof window !== "undefined") {
    window.syncChatToolsBadge = syncChatToolsBadge;
    window.closeChatToolsMenu = closeChatToolsMenu;
    window.syncChatHeaderCompactMode = syncChatHeaderCompactMode;
  }

  if (trigger && menu) {
    if (typeof DisclosureOverlayController !== "undefined") {
      DisclosureOverlayController.register("chat-tools-menu", {
        panel: "#chat-tools-menu",
        triggers: ["#btn-chat-tools"],
        hiddenClass: "hidden",
        activeClassOnTrigger: "is-open",
        initialFocus: "#btn-toggle-branches-drawer",
        closeOnOutsideClick: true,
        outsideClickContainer: "#chat-tools-wrapper",
        closeOnEscape: true,
        onOpen: (panel) => {
          positionHeaderFloatingPopover(trigger, panel);
        },
        onClose: () => {
          const exportMenu = document.getElementById("chat-header-export-menu");
          const exportBtn = document.getElementById("btn-export-current-chat");
          if (exportMenu) exportMenu.classList.add("hidden");
          if (exportBtn) exportBtn.setAttribute("aria-expanded", "false");
        },
      });
    }

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("chat-tools-menu")) {
        DisclosureOverlayController.toggle("chat-tools-menu", { trigger });
        return;
      }
      const willOpen = menu.classList.contains("hidden");
      menu.classList.toggle("hidden", !willOpen);
      menu.setAttribute("aria-hidden", String(!willOpen));
      try { menu.inert = !willOpen; } catch (_) {}
      if (willOpen) {
        menu.removeAttribute("inert");
        positionHeaderFloatingPopover(trigger, menu);
      } else {
        menu.setAttribute("inert", "");
      }
      trigger.classList.toggle("is-open", willOpen);
      trigger.setAttribute("aria-expanded", String(willOpen));
    });

    trigger.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("chat-tools-menu")) {
          DisclosureOverlayController.open("chat-tools-menu", { trigger });
        } else {
          trigger.click();
        }
      }
    });

    menu.addEventListener("keydown", (e) => {
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
      const items = Array.from(menu.querySelectorAll(".chat-tools-menu-item, .chat-export-menu:not(.hidden) .chat-export-menu-item"))
        .filter((el) => !el.disabled && !el.closest(".hidden"));
      if (items.length === 0) return;
      const idx = items.indexOf(document.activeElement);
      e.preventDefault();
      if (e.key === "Home") {
        items[0].focus();
      } else if (e.key === "End") {
        items[items.length - 1].focus();
      } else if (e.key === "ArrowDown") {
        items[(idx + 1) % items.length].focus();
      } else if (e.key === "ArrowUp") {
        items[(idx - 1 + items.length) % items.length].focus();
      }
    });
  }

  syncChatToolsBadge();
  syncChatHeaderCompactMode();

  if (typeof window !== "undefined") {
    const repositionOpenHeaderPopovers = () => {
      syncChatHeaderCompactMode();
      const toolsMenu = document.getElementById("chat-tools-menu");
      const toolsBtn = document.getElementById("btn-chat-tools");
      if (toolsMenu && toolsBtn && !toolsMenu.classList.contains("hidden")) {
        positionHeaderFloatingPopover(toolsBtn, toolsMenu);
      }
      const optsPopover = document.getElementById("chat-options-popover");
      const optsBtn = document.getElementById("btn-chat-options");
      if (optsPopover && optsBtn && !optsPopover.classList.contains("hidden")) {
        positionHeaderFloatingPopover(optsBtn, optsPopover);
      }
    };
    window.addEventListener("resize", repositionOpenHeaderPopovers);
    if (typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(() => syncChatHeaderCompactMode());
      const headerBar = document.querySelector(".chat-header-bar");
      const mainCol = document.querySelector(".chat-main-column");
      if (headerBar) ro.observe(headerBar);
      if (mainCol) ro.observe(mainCol);
    }
  }
}

export function closeChatOptionsPopover({ restoreFocus = false } = {}) {
  const popover = document.getElementById("chat-options-popover");
  const trigger = document.getElementById("btn-chat-options");
  if (!popover || !trigger) return;
  if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("chat-options-popover")) {
    DisclosureOverlayController.close("chat-options-popover", { restoreFocus });
    return;
  }
  const wasOpen = !popover.classList.contains("hidden");
  popover.classList.add("hidden");
  popover.setAttribute("aria-hidden", "true");
  try { popover.inert = true; } catch (_) {}
  popover.setAttribute("inert", "");
  trigger.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus) {
    trigger.focus();
  }
}

export function syncChatOptionsUI() {
  const chipsContainer = document.getElementById("chat-active-mode-chips");
  const badge = document.getElementById("chat-options-badge");
  const activeModes = [];

  CHAT_OPTION_MODE_CHIPS.forEach((mode) => {
    const input = document.getElementById(mode.id);
    if (input && input.checked) {
      activeModes.push({ ...mode, input });
    }
  });

  const btnTempChat = document.getElementById("btn-toggle-temp-chat");
  const isTempActive =
    (typeof isTemporarySession === "function" && isTemporarySession(activeSessionId)) ||
    Boolean(btnTempChat && btnTempChat.getAttribute("aria-pressed") === "true");
  if (isTempActive) {
    activeModes.push({
      id: "btn-toggle-temp-chat",
      label: "Temp Chat",
      onRemove: async () => {
        if (typeof ensureChatHistoryReady === "function") {
          await ensureChatHistoryReady();
        }
        if (typeof toggleTemporaryChatMode === "function") {
          await toggleTemporaryChatMode();
        }
      },
    });
  }

  if (chipsContainer) {
    const prevRemoveBtns = Array.from(chipsContainer.querySelectorAll(".chat-mode-chip-remove"));
    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    const hadFocusInChips = Boolean(activeEl && chipsContainer.contains(activeEl));
    const prevIdx = hadFocusInChips ? prevRemoveBtns.indexOf(activeEl) : -1;

    chipsContainer.textContent = "";
    activeModes.forEach((mode) => {
      const chip = document.createElement("span");
      chip.className = "chat-mode-chip";
      chip.dataset.modeId = mode.id;

      const textSpan = document.createElement("span");
      textSpan.textContent = mode.label;

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "chat-mode-chip-remove";
      removeBtn.setAttribute("aria-label", `Disable ${mode.label}`);
      removeBtn.title = `Disable ${mode.label}`;
      removeBtn.textContent = "×";
      removeBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (typeof mode.onRemove === "function") {
          mode.onRemove();
          return;
        }
        if (mode.input) {
          mode.input.checked = false;
          mode.input.dispatchEvent(new Event("change"));
        }
      });

      chip.appendChild(textSpan);
      chip.appendChild(removeBtn);
      chipsContainer.appendChild(chip);
    });

    if (hadFocusInChips && typeof DisclosureOverlayController !== "undefined") {
      DisclosureOverlayController.recoverFocus({
        container: chipsContainer,
        itemSelector: ".chat-mode-chip-remove",
        previousIndex: prevIdx >= 0 ? prevIdx : 0,
        fallbacks: ["#btn-chat-options", "#chat-input"],
        force: true,
      });
    }
  }

  if (badge) {
    badge.textContent = String(activeModes.length);
    badge.classList.toggle("hidden", activeModes.length === 0);
  }
  if (typeof syncCompareModeOptionsAndStatusBar === "function") {
    syncCompareModeOptionsAndStatusBar();
  }
}

export function setupChatOptionsPopover() {
  const trigger = document.getElementById("btn-chat-options");
  const popover = document.getElementById("chat-options-popover");

  if (trigger && popover) {
    if (typeof DisclosureOverlayController !== "undefined") {
      DisclosureOverlayController.register("chat-options-popover", {
        panel: "#chat-options-popover",
        triggers: ["#btn-chat-options"],
        hiddenClass: "hidden",
        activeClassOnTrigger: "is-open",
        initialFocus: "#toggle-internet",
        closeOnOutsideClick: true,
        outsideClickContainer: "#chat-options-wrapper",
        closeOnEscape: true,
        onOpen: (panel) => {
          positionHeaderFloatingPopover(trigger, panel);
        },
      });
    }

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      if (typeof DisclosureOverlayController !== "undefined" && DisclosureOverlayController.has("chat-options-popover")) {
        DisclosureOverlayController.toggle("chat-options-popover", { trigger });
        return;
      }
      const willOpen = popover.classList.contains("hidden");
      popover.classList.toggle("hidden", !willOpen);
      if (willOpen) {
        positionHeaderFloatingPopover(trigger, popover);
      }
      trigger.classList.toggle("is-open", willOpen);
      trigger.setAttribute("aria-expanded", String(willOpen));
    });
  }

  ["chk-deep-think-mode", "chk-chat-council-mode", "chk-pc-control-mode"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("change", () => syncChatOptionsUI());
    }
  });

  const chkAutoTitle = document.getElementById("chk-auto-generate-titles");
  if (chkAutoTitle) {
    chkAutoTitle.checked = isAutoTitleEnabled();
    chkAutoTitle.addEventListener("change", (e) => {
      setAutoTitleEnabled(Boolean(e.target && e.target.checked));
    });
  }

  const selChatTitleModel = document.getElementById("select-chat-title-model");
  if (selChatTitleModel) {
    populateTitleGenerationModelSelectors(availableModels || []);
    selChatTitleModel.addEventListener("change", (e) => {
      setTitleGenerationModel(e.target ? e.target.value : "");
    });
  }

  syncChatOptionsUI();
}

export function updateVirtualModelsBarActive(modelName) {
  const current = modelName || activeModel || "auto";

  // Synchronize header dropdown to match active model if present
  if (headerModelSelect && headerModelSelect.value !== current) {
    const matchingOpt = Array.from(headerModelSelect.options).find(opt => opt.value === current);
    if (matchingOpt) {
      headerModelSelect.value = current;
    }
  }
}


registerCompatGlobals({ formatCtxTokens, formatHwProfileLabel, formatComputeTierLabel, normalizeFitModelKey, lookupModelFit, formatLiveMemorySummary, renderHardwareReadinessSummary, refreshHardwareFitCache, setupHardwareReadinessControls, loadInstalledModels, formatHfDownloads, getFitBadgeClass, loadExternalGgufRoots, renderExternalGgufRoots, importExternalGgufFolder, unlinkExternalGgufFolder, runHuggingFaceModelSearch, renderHuggingFaceSearchResults, renderHuggingFaceQuantRows, renderInstalledModels, openDeleteModelModal, closeDeleteModelModal, isSameModelTag, matchesRecommendedCategory, renderRecommendedModels, syncDownloadUI, hideDownloadWidgets, loadRecommendedModels, pauseActiveDownload, cancelActiveDownload, resumeActiveDownload, getNavigableCustomModelItems, focusCustomModelItem, focusInitialCustomModelItem, setProviderSubmenuExpanded, activateCustomModelOption, setupCustomModelDropdown, positionProviderSubmenu, positionUnifiedPopover, openCustomModelMenu, closeCustomModelMenu, classifyModelTier, getModelCategoryBadge, updateTriggerLabel, selectCustomModel, populateModelSelectors, syncActiveModelAcrossViews, switchModel, checkInstallPathStorage, openModelInstallModal, handleDownloadSuccess, formatDownloadError, handleDownloadFailure, startModelDownload, pullModel, setupCloudKeys, openApiKeyModal, closeApiKeyModal, openRemoveKeyModal, closeRemoveKeyModal, initApiKeyModals, classifyModelStrategy, positionHeaderFloatingPopover, syncChatToolsBadge, closeChatToolsMenu, syncChatHeaderCompactMode, setupChatToolsMenu, closeChatOptionsPopover, syncChatOptionsUI, setupChatOptionsPopover, updateVirtualModelsBarActive, hwFitCache, MODEL_TIER_KEYWORDS, MODEL_TIER_BADGES, MODEL_TIER_STRATEGY, PROVIDER_KEY_LINKS, CHAT_OPTION_MODE_CHIPS }, "models/hardware_fit.js");
defineGlobalState("pendingDeleteModel", () => pendingDeleteModel, (__v) => { pendingDeleteModel = __v; });
defineGlobalState("pendingDeleteBtn", () => pendingDeleteBtn, (__v) => { pendingDeleteBtn = __v; });
defineGlobalState("latestRecommendedModels", () => latestRecommendedModels, (__v) => { latestRecommendedModels = __v; });
defineGlobalState("recommendedSearchQuery", () => recommendedSearchQuery, (__v) => { recommendedSearchQuery = __v; });
defineGlobalState("recommendedCategoryFilter", () => recommendedCategoryFilter, (__v) => { recommendedCategoryFilter = __v; });
defineGlobalState("currentInstallTargetModel", () => currentInstallTargetModel, (__v) => { currentInstallTargetModel = __v; });
defineGlobalState("currentInstallTargetPath", () => currentInstallTargetPath, (__v) => { currentInstallTargetPath = __v; });
defineGlobalState("isModelDownloading", () => isModelDownloading, (__v) => { isModelDownloading = __v; });
defineGlobalState("isDownloadPaused", () => isDownloadPaused, (__v) => { isDownloadPaused = __v; });
defineGlobalState("activeDownloadingModelTag", () => activeDownloadingModelTag, (__v) => { activeDownloadingModelTag = __v; });
defineGlobalState("activeDownloadPct", () => activeDownloadPct, (__v) => { activeDownloadPct = __v; });
defineGlobalState("activeDownloadBytes", () => activeDownloadBytes, (__v) => { activeDownloadBytes = __v; });
defineGlobalState("activeDownloadSpeed", () => activeDownloadSpeed, (__v) => { activeDownloadSpeed = __v; });
defineGlobalState("activeDownloadStatus", () => activeDownloadStatus, (__v) => { activeDownloadStatus = __v; });
defineGlobalState("activeDownloadAbortController", () => activeDownloadAbortController, (__v) => { activeDownloadAbortController = __v; });
defineGlobalState("customModelMenuController", () => customModelMenuController, (__v) => { customModelMenuController = __v; });
defineGlobalState("pendingRemoveProviderId", () => pendingRemoveProviderId, (__v) => { pendingRemoveProviderId = __v; });
defineGlobalState("pendingRemoveProviderName", () => pendingRemoveProviderName, (__v) => { pendingRemoveProviderName = __v; });
