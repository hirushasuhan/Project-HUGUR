// HUGUR Studio ES Module: chat/voice_dictation.js
import { chatInput } from "../client/bridge.js";
import { showToast, switchTab } from "../client/lifecycle.js";
import { API_BASE } from "../state/store.js";
const _chatVoiceDictationHooks = {};
export function registerVoiceDictationHooks(hooks = {}) {
  Object.assign(_chatVoiceDictationHooks, hooks);
}
export function assertVoiceDictationHooksRegistered() {
  const missing = ["switchSettingsCategoryTab", "syncComposerFollowupGhost"].filter((k) => typeof _chatVoiceDictationHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[chat/voice_dictation] Missing required hooks: ${missing.join(", ")}`);
  }
}


export const AUDIO_SETTINGS_STORAGE_KEY = "pai_audio_settings";
export const DEFAULT_AUDIO_SETTINGS = Object.freeze({
  sttModel: "base",
  ttsVoice: "system:default",
  ttsSpeed: 1.0,
  autoRead: false,
});
const VALID_TTS_SPEEDS = Object.freeze([0.75, 1, 1.25, 1.5, 2]);

function _normalizeReadAloudSpeed(rawSpeed) {
  const parsedSpeed = Number(rawSpeed);
  return Number.isFinite(parsedSpeed) && VALID_TTS_SPEEDS.includes(parsedSpeed)
    ? parsedSpeed
    : DEFAULT_AUDIO_SETTINGS.ttsSpeed;
}

let _audioCapabilitiesCache = null;
 // { msgEl, btnEl, speedSelectEl, audio, objectUrl, abortController, text }
export let _activeReadAloud = null;
export let _pendingDictationRecovery = null;
let _dictationState = null;  // { stream, recorder, chunks, audioCtx, analyser, rafId, timerId, startMs, cancelled }
 // { blob, mimeType, durationSec, objectUrls, retrying }

export function getAudioSettings() {
  try {
    const raw = localStorage.getItem(AUDIO_SETTINGS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_AUDIO_SETTINGS };
    const parsed = JSON.parse(raw);
    const validModels = ["tiny", "base", "small", "medium"];
    const sttModel = validModels.includes(parsed.sttModel) ? parsed.sttModel : DEFAULT_AUDIO_SETTINGS.sttModel;
    const ttsVoice = typeof parsed.ttsVoice === "string" && parsed.ttsVoice.trim()
      ? parsed.ttsVoice.trim()
      : DEFAULT_AUDIO_SETTINGS.ttsVoice;
    const ttsSpeed = _normalizeReadAloudSpeed(parsed.ttsSpeed);
    const autoRead = Boolean(parsed.autoRead);
    return { sttModel, ttsVoice, ttsSpeed, autoRead };
  } catch {
    return { ...DEFAULT_AUDIO_SETTINGS };
  }
}

export function saveAudioSettings(nextPartial) {
  const merged = { ...getAudioSettings(), ...(nextPartial || {}) };
  try {
    localStorage.setItem(AUDIO_SETTINGS_STORAGE_KEY, JSON.stringify(merged));
  } catch { /* ignore */ }
  syncAudioSettingsControls(merged);
  return merged;
}

export function syncAudioSettingsControls(cfg) {
  const settings = cfg || getAudioSettings();
  const sttEl = document.getElementById("setting-audio-stt-model");
  const voiceEl = document.getElementById("setting-audio-tts-voice");
  const speedEl = document.getElementById("setting-audio-tts-speed");
  const autoEl = document.getElementById("setting-audio-auto-read");
  if (sttEl && sttEl.value !== settings.sttModel) sttEl.value = settings.sttModel;
  if (voiceEl) {
    const hasOption = Array.from(voiceEl.options).some((opt) => opt.value === settings.ttsVoice);
    if (hasOption) voiceEl.value = settings.ttsVoice;
  }
  if (speedEl) speedEl.value = String(settings.ttsSpeed);
  if (autoEl) autoEl.checked = Boolean(settings.autoRead);
}

export function formatAudioSpeedLabel(speed) {
  const num = Number(speed);
  if (!Number.isFinite(num)) return "1.0x";
  return Number.isInteger(num) ? `${num.toFixed(1)}x` : `${num}x`;
}

export function stripMarkdownForSpeech(text) {
  if (!text) return "";
  let cleaned = String(text);
  cleaned = cleaned.replace(/<think>[\s\S]*?<\/think>/gi, " ");
  cleaned = cleaned.replace(/```[\s\S]*?```/g, " code block omitted. ");
  cleaned = cleaned.replace(/~~~[\s\S]*?~~~/g, " code block omitted. ");
  cleaned = cleaned.replace(/<[^>]+>/g, " ");
  cleaned = cleaned.replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1");
  cleaned = cleaned.replace(/\[([^\]]+)\]\([^)]*\)/g, "$1");
  cleaned = cleaned.replace(/https?:\/\/\S+/g, "");
  cleaned = cleaned.replace(/`([^`]+)`/g, "$1");
  cleaned = cleaned.replace(/^\s*\|?[\s:-]+\|[\s|:-]*$/gm, " ");
  cleaned = cleaned.replace(/\|/g, ", ");
  cleaned = cleaned.replace(/^\s{0,3}#{1,6}\s+/gm, "");
  cleaned = cleaned.replace(/^\s*>\s?/gm, "");
  cleaned = cleaned.replace(/^\s*([-*_]){3,}\s*$/gm, " ");
  cleaned = cleaned.replace(/^\s*[-*+]\s+/gm, "");
  cleaned = cleaned.replace(/^\s*\d+\.\s+/gm, "");
  cleaned = cleaned.replace(/(\*\*|__|~~)/g, "");
  cleaned = cleaned.replace(/(^|[^\w])[_*]+|[_*]+(?=$|[^\w])/g, "$1");
  cleaned = cleaned.replace(/\*/g, "");
  cleaned = cleaned.replace(/\s+/g, " ").trim();
  return cleaned;
}

export function clearPendingDictationRecovery() {
  if (!_pendingDictationRecovery) return;
  const urls = Array.isArray(_pendingDictationRecovery.objectUrls)
    ? _pendingDictationRecovery.objectUrls
    : [];
  urls.forEach((url) => {
    try {
      URL.revokeObjectURL(url);
    } catch { /* ignore */ }
  });
  _pendingDictationRecovery = null;
}

let _audioNoticeRefreshInFlight = false;
let _audioInstallInFlight = false;

export function openAudioSettings() {
  if (typeof switchTab === "function") {
    switchTab("settings");
  }
  if (typeof (typeof _chatVoiceDictationHooks !== "undefined" && typeof _chatVoiceDictationHooks.switchSettingsCategoryTab === "function" ? _chatVoiceDictationHooks.switchSettingsCategoryTab : globalThis.switchSettingsCategoryTab) === "function") {
    (typeof _chatVoiceDictationHooks !== "undefined" && typeof _chatVoiceDictationHooks.switchSettingsCategoryTab === "function" ? _chatVoiceDictationHooks.switchSettingsCategoryTab : globalThis.switchSettingsCategoryTab)("voice");
  }
  loadAudioRuntimeStatus();
  const card = document.getElementById("audio-voice-settings-card");
  if (card && typeof card.scrollIntoView === "function") {
    card.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  const heading =
    card && typeof card.querySelector === "function" ? card.querySelector("h3") : null;
  const refreshBtn = document.getElementById("btn-refresh-audio-status");
  const canFocusHeading = Boolean(
    heading &&
      typeof heading.focus === "function" &&
      (typeof heading.hasAttribute !== "function" || heading.hasAttribute("tabindex"))
  );
  const focusTarget =
    (canFocusHeading && heading) ||
    (refreshBtn && !refreshBtn.disabled && typeof refreshBtn.focus === "function" && refreshBtn) ||
    null;
  if (focusTarget) {
    try {
      focusTarget.focus({ preventScroll: true });
    } catch {
      focusTarget.focus();
    }
  }
}

export function _audioMimeToExtension(mimeType) {
  const base = String(mimeType || "").split(";")[0].trim().toLowerCase();
  if (base === "audio/ogg") return ".ogg";
  if (base === "audio/mp4" || base === "audio/x-m4a" || base === "audio/m4a") return ".mp4";
  if (base === "audio/wav" || base === "audio/wave" || base === "audio/x-wav") return ".wav";
  return ".webm";
}

export function downloadPendingDictationAudio() {
  const recovery = _pendingDictationRecovery;
  if (!recovery || !recovery.blob) return;
  const ext = _audioMimeToExtension(recovery.mimeType || recovery.blob.type);
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const filename = `hugur-dictation-${stamp}${ext}`;
  const url = URL.createObjectURL(recovery.blob);
  if (!Array.isArray(recovery.objectUrls)) recovery.objectUrls = [];
  recovery.objectUrls.push(url);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.rel = "noopener";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => {
    try {
      URL.revokeObjectURL(url);
    } catch { /* ignore */ }
    if (recovery.objectUrls) {
      recovery.objectUrls = recovery.objectUrls.filter((item) => item !== url);
    }
  }, 1000);
}

export function _isComposerAudioNoticeButtonEnabled(el) {
  if (!el || el.disabled || typeof el.focus !== "function") return false;
  if (typeof el.getAttribute === "function" && el.getAttribute("aria-disabled") === "true") {
    return false;
  }
  if (el.classList && typeof el.classList.contains === "function" && el.classList.contains("hidden")) {
    return false;
  }
  return true;
}

export function showComposerAudioNotice(message, tone = "warn", options = {}) {
  const box = document.getElementById("composer-audio-notice");
  const textEl = document.getElementById("composer-audio-notice-text");
  const actionsEl = document.getElementById("composer-audio-notice-actions");
  if (!box || !textEl) return;

  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadFocusInside = Boolean(
    activeEl && typeof box.contains === "function" && box.contains(activeEl)
  );
  const activeId = hadFocusInside && activeEl.id ? String(activeEl.id) : "";

  const text = String(message || "");
  textEl.textContent = text;
  box.classList.toggle("is-info", tone === "info");

  if (actionsEl) {
    actionsEl.innerHTML = "";
    const actions = Array.isArray(options?.actions) ? options.actions : [];
    if (actions.length > 0) {
      actions.forEach((action) => {
        if (!action || !action.label) return;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `composer-audio-notice-btn ${action.variant === "primary" ? "is-primary" : "is-secondary"}`;
        if (action.id) btn.id = action.id;
        btn.textContent = String(action.label);
        if (action.disabled) btn.disabled = true;
        if (action.ariaDisabled) btn.setAttribute("aria-disabled", "true");
        if (typeof action.onClick === "function") {
          btn.addEventListener("click", () => {
            if (
              btn.disabled ||
              (typeof btn.getAttribute === "function" && btn.getAttribute("aria-disabled") === "true")
            ) {
              return;
            }
            action.onClick(btn);
          });
        }
        actionsEl.appendChild(btn);
      });
      actionsEl.classList.remove("hidden");
    } else {
      actionsEl.classList.add("hidden");
    }
  }

  box.classList.remove("hidden");

  if (text) {
    if (tone === "info") {
      _announceComposerAudioStatus(text, { force: true });
    } else {
      _announceComposerAudioAlert(text, { force: true });
    }
  }

  if (hadFocusInside) {
    let nextFocus = null;
    if (activeId) {
      const sameTarget = document.getElementById(activeId);
      if (
        sameTarget &&
        typeof box.contains === "function" &&
        box.contains(sameTarget) &&
        _isComposerAudioNoticeButtonEnabled(sameTarget)
      ) {
        nextFocus = sameTarget;
      }
    }
    if (
      !nextFocus &&
      actionsEl &&
      (!actionsEl.classList || !actionsEl.classList.contains("hidden")) &&
      typeof actionsEl.querySelectorAll === "function"
    ) {
      nextFocus =
        Array.from(actionsEl.querySelectorAll("button")).find(
          _isComposerAudioNoticeButtonEnabled
        ) || null;
    }
    if (!nextFocus) {
      const dismissBtn = document.getElementById("btn-dismiss-audio-notice");
      if (
        dismissBtn &&
        typeof box.contains === "function" &&
        box.contains(dismissBtn) &&
        _isComposerAudioNoticeButtonEnabled(dismissBtn)
      ) {
        nextFocus = dismissBtn;
      }
    }
    if (nextFocus) {
      nextFocus.focus();
    } else {
      _restoreDictationFocus();
    }
  }
}

export function hideComposerAudioNotice(options = {}) {
  const box = document.getElementById("composer-audio-notice");
  const actionsEl = document.getElementById("composer-audio-notice-actions");
  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const hadFocusInside = Boolean(
    box && activeEl && typeof box.contains === "function" && box.contains(activeEl)
  );
  if (actionsEl) {
    actionsEl.innerHTML = "";
    actionsEl.classList.add("hidden");
  }
  if (box) box.classList.add("hidden");
  if (options && options.clearRecovery) {
    clearPendingDictationRecovery();
  }
  if (hadFocusInside) {
    _restoreDictationFocus();
  }
}

export function _announceComposerAudioStatus(message, opts) {
  if (
    typeof window !== "undefined" &&
    window.HugurA11y &&
    typeof window.HugurA11y.announceStatus === "function"
  ) {
    window.HugurA11y.announceStatus(message, opts);
  }
}

export function _announceComposerAudioAlert(message, opts) {
  if (
    typeof window !== "undefined" &&
    window.HugurA11y &&
    typeof window.HugurA11y.announceAlert === "function"
  ) {
    window.HugurA11y.announceAlert(message, opts);
  }
}

export function _isFocusInDictationOrLost() {
  const active = typeof document !== "undefined" ? document.activeElement : null;
  if (!active || active === document.body || active === document.documentElement) {
    return true;
  }
  const recBar = document.getElementById("composer-recording-bar");
  if (recBar && typeof recBar.contains === "function" && recBar.contains(active)) {
    return true;
  }
  return false;
}

export function _restoreDictationFocus() {
  const targetInput =
    (typeof chatInput !== "undefined" && chatInput) ||
    document.getElementById("chat-input");
  if (targetInput && !targetInput.disabled && typeof targetInput.focus === "function") {
    targetInput.focus();
    return;
  }
  const btnDictate = document.getElementById("btn-dictate");
  if (btnDictate && !btnDictate.disabled && typeof btnDictate.focus === "function") {
    btnDictate.focus();
  }
}

export function _setReadAloudButtonIdle(btnEl, speedSelectEl) {
  if (btnEl) {
    btnEl.classList.remove("is-playing", "is-loading");
    btnEl.setAttribute("aria-pressed", "false");
    btnEl.setAttribute("title", "Read this assistant reply aloud locally");
    const labelSpan = btnEl.querySelector(".read-aloud-label");
    if (labelSpan) labelSpan.textContent = "Read Aloud";
  }
  if (speedSelectEl) {
    speedSelectEl.classList.add("hidden");
  }
}

export function stopActiveReadAloud(options = {}) {
  if (!_activeReadAloud) return;
  const cur = _activeReadAloud;
  _activeReadAloud = null;
  try {
    if (cur.abortController) cur.abortController.abort();
  } catch { /* ignore */ }
  try {
    if (cur.audio) {
      cur.audio.pause();
      cur.audio.src = "";
    }
  } catch { /* ignore */ }
  try {
    if (cur.objectUrl) URL.revokeObjectURL(cur.objectUrl);
  } catch { /* ignore */ }
  _setReadAloudButtonIdle(cur.btnEl, cur.speedSelectEl);

  const reason = options && typeof options === "object" ? options.reason : undefined;
  if (reason === "ended") {
    _announceComposerAudioStatus("Read Aloud playback finished.");
  } else if (reason === "stopped" || reason === undefined) {
    _announceComposerAudioStatus("Read Aloud stopped.");
  }
}

export async function toggleReadAloudForMessage(msgEl, rawText, btnEl, speedSelectEl) {
  if (!btnEl) return;
  if (_activeReadAloud && _activeReadAloud.btnEl === btnEl) {
    stopActiveReadAloud({ reason: "stopped" });
    return;
  }

  stopActiveReadAloud({ reason: "switch" });

  const spokenText = stripMarkdownForSpeech(rawText);
  if (!spokenText) {
    showComposerAudioNotice("This reply has no speakable text after removing code blocks.", "info");
    return;
  }

  const settings = getAudioSettings();
  const initialSettingsSpeed = settings.ttsSpeed;
  const abortController = new AbortController();
  const state = {
    msgEl,
    btnEl,
    speedSelectEl,
    audio: null,
    objectUrl: null,
    abortController,
    text: spokenText,
  };
  _activeReadAloud = state;

  btnEl.classList.add("is-loading");
  btnEl.setAttribute("aria-pressed", "true");
  const labelSpan = btnEl.querySelector(".read-aloud-label");
  if (labelSpan) labelSpan.textContent = "Synthesizing...";
  _announceComposerAudioStatus("Synthesizing Read Aloud audio...");

  try {
    const res = await fetch(`${API_BASE}/api/audio/speech`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: abortController.signal,
      body: JSON.stringify({
        text: spokenText,
        voice: settings.ttsVoice,
        speed: 1.0,
      }),
    });

    if (_activeReadAloud !== state) return;

    if (!res.ok) {
      let errMsg = `Local Read Aloud failed (HTTP ${res.status}).`;
      try {
        const errData = await res.json();
        errMsg = errData.error || errMsg;
      } catch { /* ignore */ }
      stopActiveReadAloud({ reason: "error" });
      showComposerAudioNotice(errMsg, "warn", {
        actions: [
          {
            id: "btn-audio-notice-settings",
            label: "Open Audio Settings",
            variant: "secondary",
            onClick: () => openAudioSettings(),
          },
        ],
      });
      return;
    }

    const wavBlob = await res.blob();
    if (_activeReadAloud !== state) return;

    const latestSettings = getAudioSettings();
    const rawPlaybackSpeed =
      latestSettings.ttsSpeed !== initialSettingsSpeed
        ? latestSettings.ttsSpeed
        : (speedSelectEl && speedSelectEl.value !== "" ? speedSelectEl.value : latestSettings.ttsSpeed);
    const playbackSpeed = _normalizeReadAloudSpeed(rawPlaybackSpeed);

    const objectUrl = URL.createObjectURL(wavBlob);
    const audio = new Audio(objectUrl);
    if ("preservesPitch" in audio) {
      audio.preservesPitch = true;
    } else if ("webkitPreservesPitch" in audio) {
      audio.webkitPreservesPitch = true;
    } else if ("mozPreservesPitch" in audio) {
      audio.mozPreservesPitch = true;
    }
    audio.playbackRate = playbackSpeed;
    state.audio = audio;
    state.objectUrl = objectUrl;

    btnEl.classList.remove("is-loading");
    btnEl.classList.add("is-playing");
    btnEl.setAttribute("aria-pressed", "true");
    btnEl.setAttribute("title", "Stop Read Aloud playback");
    if (labelSpan) labelSpan.textContent = `Stop (${formatAudioSpeedLabel(audio.playbackRate)})`;
    if (speedSelectEl) {
      speedSelectEl.value = String(audio.playbackRate);
      speedSelectEl.classList.remove("hidden");
    }
    hideComposerAudioNotice();

    audio.addEventListener("ended", () => {
      if (_activeReadAloud === state) stopActiveReadAloud({ reason: "ended" });
    });
    audio.addEventListener("error", () => {
      if (_activeReadAloud === state) {
        stopActiveReadAloud({ reason: "error" });
        showComposerAudioNotice("Audio playback failed in the local WebView.", "warn");
      }
    });

    await audio.play();
    if (_activeReadAloud === state) {
      _announceComposerAudioStatus("Read Aloud playback started.");
    }
  } catch (err) {
    if (err && err.name === "AbortError") return;
    if (_activeReadAloud === state) {
      stopActiveReadAloud({ reason: "error" });
      const msg = `Local Read Aloud error: ${err && err.message ? err.message : String(err)}`;
      showComposerAudioNotice(msg, "warn");
    }
  }
}

export function maybeAutoReadAssistantMessage(botMsgId, rawText) {
  const settings = getAudioSettings();
  if (!settings.autoRead || !rawText) return;
  const msgEl = document.getElementById(botMsgId);
  if (!msgEl) return;
  const btnRead = msgEl.querySelector(".btn-read-aloud-msg");
  const speedSelect = msgEl.querySelector(".read-aloud-speed-select");
  if (btnRead) {
    toggleReadAloudForMessage(msgEl, rawText, btnRead, speedSelect);
  }
}

export function _formatElapsedSeconds(totalSeconds) {
  const mins = Math.floor(totalSeconds / 60);
  const secs = Math.floor(totalSeconds % 60);
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function _resetDictationUi() {
  const form = document.getElementById("chat-form");
  const recBar = document.getElementById("composer-recording-bar");
  const btnDictate = document.getElementById("btn-dictate");
  const btnConfirm = document.getElementById("btn-recording-confirm");
  const btnSendEl = document.getElementById("btn-send");
  const statusEl = document.getElementById("recording-status-text");
  const meterEl = document.getElementById("recording-level-meter");

  if (form) form.classList.remove("is-recording");
  (typeof _chatVoiceDictationHooks !== "undefined" && typeof _chatVoiceDictationHooks.syncComposerFollowupGhost === "function" ? _chatVoiceDictationHooks.syncComposerFollowupGhost : globalThis.syncComposerFollowupGhost)();
  if (recBar) recBar.classList.add("hidden");
  if (btnDictate) btnDictate.setAttribute("aria-pressed", "false");
  if (btnConfirm) {
    btnConfirm.disabled = false;
    const span = btnConfirm.querySelector("span");
    if (span) span.textContent = "Transcribe";
  }
  if (btnSendEl) btnSendEl.disabled = false;
  if (statusEl) statusEl.textContent = "Recording locally · 0:00";
  if (meterEl) {
    meterEl.setAttribute("aria-valuenow", "0");
    meterEl.querySelectorAll(".recording-level-bar").forEach((bar) => {
      bar.style.height = "6px";
      bar.classList.remove("is-active");
    });
  }
}

export function _cleanupDictationResources(state) {
  if (!state) return;
  if (state.rafId) cancelAnimationFrame(state.rafId);
  if (state.timerId) {
    clearTimeout(state.timerId);
    state.timerId = null;
  }
  try {
    if (state.stream) {
      state.stream.getTracks().forEach((track) => track.stop());
    }
  } catch { /* ignore */ }
  try {
    if (state.audioCtx && state.audioCtx.state !== "closed") {
      state.audioCtx.close();
    }
  } catch { /* ignore */ }
}

export function cancelLocalDictation() {
  const state = _dictationState;
  const hadActiveDictation = Boolean(state);
  _dictationState = null;
  if (state) {
    state.cancelled = true;
    try {
      if (state.recorder && state.recorder.state !== "inactive") {
        state.recorder.stop();
      }
    } catch { /* ignore */ }
    _cleanupDictationResources(state);
  }
  _resetDictationUi();
  _restoreDictationFocus();
  if (hadActiveDictation) {
    _announceComposerAudioStatus("Recording canceled.");
  }
}

export function _blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const result = String(reader.result || "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(reader.error || new Error("Failed to read recorded audio."));
    reader.readAsDataURL(blob);
  });
}

export function _showDictationRecoveryNotice(reasonText, recovery) {
  const durationLabel = _formatElapsedSeconds(recovery?.durationSec || 0);
  const baseReason = String(reasonText || "Local transcription failed.").trim().replace(/\.?$/, ".");
  const fullMessage = `${baseReason} Your ${durationLabel} recording is saved in memory.`;
  showComposerAudioNotice(fullMessage, "warn", {
    actions: [
      {
        id: "btn-audio-notice-retry",
        label: recovery?.retrying ? "Retrying..." : "Retry",
        variant: "primary",
        ariaDisabled: Boolean(recovery?.retrying),
        onClick: () => retryPendingDictation(),
      },
      {
        id: "btn-audio-notice-download",
        label: "Download Audio",
        variant: "secondary",
        onClick: () => downloadPendingDictationAudio(),
      },
      {
        id: "btn-audio-notice-settings",
        label: "Open Audio Settings",
        variant: "secondary",
        onClick: () => openAudioSettings(),
      },
    ],
  });
}

export async function _installOfflineDictation() {
  if (_audioInstallInFlight) return;
  _audioInstallInFlight = true;
  _showDictationPreflightNotice("Installing offline dictation runtime...");
  try {
    const response = await fetch(`${API_BASE}/api/audio/install_stt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const result = await response.json();
    if (!response.ok || result.success !== true) {
      throw new Error(result.error || `Install failed (HTTP ${response.status}).`);
    }
    for (let attempt = 0; attempt < 400; attempt++) {
      const status = await loadAudioRuntimeStatus();
      const install = status?.stt?.install;
      if (install?.status === "ready") {
        showComposerAudioNotice(install.message || "Offline dictation runtime installed.", "info");
        return;
      }
      if (install?.status === "failed") {
        throw new Error(install.message || "Offline dictation installation failed.");
      }
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
    throw new Error("Dictation installation timed out. Refresh status to check the result.");
  } catch (err) {
    _audioInstallInFlight = false;
    _showDictationPreflightNotice(`Offline dictation install failed: ${err?.message || "Unknown error"}`);
  } finally {
    _audioInstallInFlight = false;
  }
}

export function _showDictationPreflightNotice(reasonText) {
  const message = String(
    reasonText ||
      "Local voice dictation is unavailable because no offline speech-to-text runtime was detected."
  );
  showComposerAudioNotice(message, "warn", {
    actions: [
      {
        id: "btn-audio-notice-install-stt",
        label: _audioInstallInFlight ? "Installing..." : "Install Offline Dictation",
        variant: "primary",
        disabled: _audioInstallInFlight,
        onClick: () => _installOfflineDictation(),
      },
      {
        id: "btn-audio-notice-settings",
        label: "Open Audio Settings",
        variant: "secondary",
        onClick: () => openAudioSettings(),
      },
      {
        id: "btn-audio-notice-refresh",
        label: "Refresh Status",
        variant: "secondary",
        onClick: async (btn) => {
          if (_audioNoticeRefreshInFlight) return;
          _audioNoticeRefreshInFlight = true;
          if (btn) {
            btn.setAttribute("aria-disabled", "true");
            btn.textContent = "Checking...";
          }
          try {
            const updated = await loadAudioRuntimeStatus();
            if (updated && updated.stt && updated.stt.available) {
              showComposerAudioNotice(
                "Local speech-to-text is ready. Click the microphone button to start dictating.",
                "info"
              );
            } else {
              _showDictationPreflightNotice(
                updated
                  ? "Local voice dictation is still unavailable. Install an offline speech-to-text runtime in Audio Settings."
                  : "Could not reach the local audio service. Reconnect the bridge and refresh status."
              );
            }
          } finally {
            _audioNoticeRefreshInFlight = false;
          }
        },
      },
    ],
  });
}

export async function _submitPendingDictation(recovery) {
  if (!recovery || !recovery.blob) return;
  const settings = getAudioSettings();
  try {
    const base64Audio = await _blobToBase64(recovery.blob);
    const res = await fetch(`${API_BASE}/api/audio/transcriptions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        audio_base64: base64Audio,
        mime_type: recovery.mimeType || recovery.blob.type || "audio/webm",
        model: settings.sttModel,
      }),
    });

    const data = await res.json().catch(() => ({}));
    recovery.retrying = false;

    if (!res.ok || !data.success) {
      const errMsg = data.error || `Local transcription failed (HTTP ${res.status}).`;
      _pendingDictationRecovery = recovery;
      _showDictationRecoveryNotice(errMsg, recovery);
      return;
    }

    clearPendingDictationRecovery();
    const transcript = String(data.text || "").trim();
    if (!transcript) {
      showComposerAudioNotice(
        "No speech was detected in the recording. Try speaking closer to the microphone.",
        "info"
      );
      return;
    }

    hideComposerAudioNotice();
    if (chatInput) {
      const existing = chatInput.value || "";
      const separator = existing && !/\s$/.test(existing) ? " " : "";
      chatInput.value = `${existing}${separator}${transcript}`;
      chatInput.dispatchEvent(new Event("input", { bubbles: true }));
      chatInput.focus();
      chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
    }
    _announceComposerAudioStatus("Dictation inserted into message input.");
  } catch (err) {
    recovery.retrying = false;
    _pendingDictationRecovery = recovery;
    const msg = err && err.message
      ? `Local transcription could not complete (${err.message}).`
      : "Local transcription could not complete.";
    _showDictationRecoveryNotice(msg, recovery);
  }
}

export async function retryPendingDictation() {
  const recovery = _pendingDictationRecovery;
  if (!recovery || !recovery.blob || recovery.retrying) return;
  recovery.retrying = true;
  const retryBtn = document.getElementById("btn-audio-notice-retry");
  if (retryBtn) {
    retryBtn.setAttribute("aria-disabled", "true");
    retryBtn.textContent = "Retrying...";
  }
  await _submitPendingDictation(recovery);
}

export async function confirmLocalDictation() {
  const state = _dictationState;
  if (!state || state.confirming) return;
  state.confirming = true;

  const btnConfirm = document.getElementById("btn-recording-confirm");
  const statusEl = document.getElementById("recording-status-text");
  if (btnConfirm) {
    btnConfirm.disabled = true;
    const span = btnConfirm.querySelector("span");
    if (span) span.textContent = "Transcribing...";
  }
  if (statusEl) statusEl.textContent = "Transcribing locally...";
  _announceComposerAudioStatus("Transcribing local recording...");

  const durationSec = Math.max(0, Math.round((Date.now() - state.startMs) / 1000));

  try {
    const audioBlob = await new Promise((resolve) => {
      if (!state.recorder || state.recorder.state === "inactive") {
        resolve(new Blob(state.chunks, { type: state.mimeType || "audio/webm" }));
        return;
      }
      state.recorder.addEventListener(
        "stop",
        () => {
          resolve(new Blob(state.chunks, { type: state.recorder.mimeType || state.mimeType || "audio/webm" }));
        },
        { once: true }
      );
      state.recorder.stop();
    });

    _cleanupDictationResources(state);
    _dictationState = null;

    if (state.cancelled) {
      const shouldRestoreFocus = _isFocusInDictationOrLost();
      _resetDictationUi();
      if (shouldRestoreFocus) _restoreDictationFocus();
      return;
    }

    const recovery = {
      blob: audioBlob,
      mimeType: audioBlob.type || state.mimeType || "audio/webm",
      durationSec,
      objectUrls: [],
      retrying: false,
    };
    clearPendingDictationRecovery();
    _pendingDictationRecovery = recovery;

    const shouldRestoreFocus = _isFocusInDictationOrLost();
    _resetDictationUi();
    await _submitPendingDictation(recovery);
    if (shouldRestoreFocus && _isFocusInDictationOrLost()) _restoreDictationFocus();
  } catch (err) {
    const shouldRestoreFocus = _isFocusInDictationOrLost();
    _cleanupDictationResources(state);
    _dictationState = null;
    _resetDictationUi();
    if (shouldRestoreFocus) _restoreDictationFocus();
    showComposerAudioNotice(`Local dictation failed: ${err && err.message ? err.message : String(err)}`, "warn");
  }
}

export async function startLocalDictation() {
  if (_dictationState) {
    cancelLocalDictation();
    return;
  }

  let caps = _audioCapabilitiesCache;
  if (!caps) {
    caps = await loadAudioRuntimeStatus();
  }
  if (!caps || !caps.stt || !caps.stt.available) {
    _showDictationPreflightNotice(
      caps
        ? "Local voice dictation is unavailable because no offline speech-to-text runtime is installed."
        : "Local voice dictation is unavailable because the local audio service could not be reached."
    );
    return;
  }

  clearPendingDictationRecovery();
  hideComposerAudioNotice();

  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
    showComposerAudioNotice(
      "Microphone capture is unavailable in this environment. Ensure microphone permissions are enabled in OS Privacy Settings.",
      "warn"
    );
    return;
  }
  if (typeof MediaRecorder === "undefined") {
    showComposerAudioNotice(
      "MediaRecorder is not supported in this WebView runtime.",
      "warn"
    );
    return;
  }

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (err) {
    const name = err && err.name ? err.name : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      showComposerAudioNotice(
        "Microphone permission was denied. Allow microphone access for HUGUR Studio in your OS Privacy Settings and try again.",
        "warn"
      );
    } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      showComposerAudioNotice(
        "No microphone input device was found. Connect a microphone and try again.",
        "warn"
      );
    } else {
      showComposerAudioNotice(
        `Could not start microphone capture: ${err && err.message ? err.message : String(err)}`,
        "warn"
      );
    }
    return;
  }

  const candidateMimes = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/ogg;codecs=opus",
    "audio/mp4",
  ];
  let chosenMime = "";
  if (typeof MediaRecorder.isTypeSupported === "function") {
    chosenMime = candidateMimes.find((m) => MediaRecorder.isTypeSupported(m)) || "";
  }

  let recorder;
  try {
    recorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
  } catch (err) {
    stream.getTracks().forEach((t) => t.stop());
    showComposerAudioNotice(`Could not initialize local audio recorder: ${err.message}`, "warn");
    return;
  }

  const state = {
    stream,
    recorder,
    mimeType: chosenMime || recorder.mimeType || "audio/webm",
    chunks: [],
    audioCtx: null,
    analyser: null,
    rafId: null,
    timerId: null,
    startMs: Date.now(),
    cancelled: false,
    confirming: false,
  };
  _dictationState = state;

  recorder.addEventListener("dataavailable", (evt) => {
    if (evt.data && evt.data.size > 0) {
      state.chunks.push(evt.data);
    }
  });

  // Setup live Web Audio RMS/frequency meter
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      const audioCtx = new AudioCtx();
      const source = audioCtx.createMediaStreamSource(stream);
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 64;
      source.connect(analyser);
      state.audioCtx = audioCtx;
      state.analyser = analyser;

      const meterEl = document.getElementById("recording-level-meter");
      const bars = meterEl ? Array.from(meterEl.querySelectorAll(".recording-level-bar")) : [];
      const freqData = new Uint8Array(analyser.frequencyBinCount);

      const updateMeter = () => {
        if (_dictationState !== state || state.cancelled || state.confirming) return;
        analyser.getByteFrequencyData(freqData);
        let sum = 0;
        for (let i = 0; i < freqData.length; i++) sum += freqData[i];
        const avgPct = Math.min(100, Math.round((sum / Math.max(1, freqData.length) / 255) * 140));
        if (meterEl) meterEl.setAttribute("aria-valuenow", String(avgPct));
        for (let i = 0; i < bars.length; i++) {
          const binIdx = Math.min(freqData.length - 1, Math.floor((i / Math.max(1, bars.length)) * freqData.length));
          const val = freqData[binIdx] || 0;
          const heightPx = Math.max(4, Math.min(24, Math.round(4 + (val / 255) * 20)));
          bars[i].style.height = `${heightPx}px`;
          bars[i].classList.toggle("is-active", val > 40);
        }
        state.rafId = requestAnimationFrame(updateMeter);
      };
      state.rafId = requestAnimationFrame(updateMeter);
    }
  } catch {
    // Web Audio meter is optional; recording continues cleanly without it
  }

  // Elapsed timer (uses chained setTimeout rather than raw setInterval per lifecycle policy)
  const statusEl = document.getElementById("recording-status-text");
  const scheduleElapsedTick = () => {
    if (_dictationState !== state || state.cancelled || state.confirming) {
      state.timerId = null;
      return;
    }
    state.timerId = setTimeout(() => {
      state.timerId = null;
      if (_dictationState !== state || state.cancelled || state.confirming) return;
      const elapsedSec = Math.floor((Date.now() - state.startMs) / 1000);
      if (statusEl) statusEl.textContent = `Recording locally · ${_formatElapsedSeconds(elapsedSec)}`;
      scheduleElapsedTick();
    }, 500);
  };
  scheduleElapsedTick();

  // Switch composer into inline recording mode
  const form = document.getElementById("chat-form");
  const recBar = document.getElementById("composer-recording-bar");
  const btnDictate = document.getElementById("btn-dictate");
  const btnSendEl = document.getElementById("btn-send");
  const btnConfirm = document.getElementById("btn-recording-confirm");
  const btnCancel = document.getElementById("btn-recording-cancel");
  if (form) form.classList.add("is-recording");
  (typeof _chatVoiceDictationHooks !== "undefined" && typeof _chatVoiceDictationHooks.syncComposerFollowupGhost === "function" ? _chatVoiceDictationHooks.syncComposerFollowupGhost : globalThis.syncComposerFollowupGhost)();
  if (recBar) recBar.classList.remove("hidden");
  if (btnDictate) btnDictate.setAttribute("aria-pressed", "true");
  if (btnSendEl) btnSendEl.disabled = true;
  if (statusEl) statusEl.textContent = "Recording locally · 0:00";

  if (btnConfirm && !btnConfirm.disabled && typeof btnConfirm.focus === "function") {
    btnConfirm.focus();
  } else if (btnCancel && !btnCancel.disabled && typeof btnCancel.focus === "function") {
    btnCancel.focus();
  }
  _announceComposerAudioStatus("Local voice recording started.");

  recorder.start(250);
}

export function initLocalVoiceDictation() {
  const btnDictate = document.getElementById("btn-dictate");
  const btnCancel = document.getElementById("btn-recording-cancel");
  const btnConfirm = document.getElementById("btn-recording-confirm");
  const btnDismissNotice = document.getElementById("btn-dismiss-audio-notice");

  if (btnDictate && !btnDictate.dataset.boundAudio) {
    btnDictate.dataset.boundAudio = "1";
    btnDictate.addEventListener("click", () => startLocalDictation());
  }
  if (btnCancel && !btnCancel.dataset.boundAudio) {
    btnCancel.dataset.boundAudio = "1";
    btnCancel.addEventListener("click", () => cancelLocalDictation());
  }
  if (btnConfirm && !btnConfirm.dataset.boundAudio) {
    btnConfirm.dataset.boundAudio = "1";
    btnConfirm.addEventListener("click", () => confirmLocalDictation());
  }
  if (btnDismissNotice && !btnDismissNotice.dataset.boundAudio) {
    btnDismissNotice.dataset.boundAudio = "1";
    btnDismissNotice.addEventListener("click", () => hideComposerAudioNotice({ clearRecovery: true }));
  }
}

export function _renderAudioRuntimeStatus(statusEl, data) {
  if (!statusEl) return;
  statusEl.innerHTML = "";
  if (!data) {
    const fallback = document.createElement("span");
    fallback.textContent = "Local-Only Audio · Bridge status unavailable (will retry when connected).";
    statusEl.appendChild(fallback);
    return;
  }

  const rows = document.createElement("div");
  rows.className = "audio-runtime-status-rows";

  const makeRow = (label, ready, detail) => {
    const row = document.createElement("div");
    row.className = "audio-runtime-status-row";
    const badge = document.createElement("span");
    badge.className = `audio-runtime-badge ${ready ? "is-ready" : "is-missing"}`;
    badge.textContent = `${label}: ${ready ? "Ready" : "Unavailable"}`;
    const desc = document.createElement("span");
    desc.className = "audio-runtime-detail";
    desc.textContent = detail;
    row.appendChild(badge);
    row.appendChild(desc);
    return row;
  };

  const sttReady = Boolean(data.stt && data.stt.available);
  const sttDetail = sttReady
    ? `Offline engine: ${data.stt.engine}`
    : (data.stt?.setup_instructions || "Install faster-whisper or whisper-cli locally.");
  rows.appendChild(makeRow("STT", sttReady, sttDetail));

  const ttsReady = Boolean(data.tts && data.tts.available);
  const ttsDetail = ttsReady
    ? `Offline engine: ${data.tts.engine}`
    : (data.tts?.setup_instructions || "Install Piper with a local model or espeak-ng.");
  rows.appendChild(makeRow("TTS", ttsReady, ttsDetail));

  if (data.tts && data.tts.piper_note) {
    const note = document.createElement("div");
    note.className = "audio-runtime-note";
    note.textContent = String(data.tts.piper_note);
    rows.appendChild(note);
  }

  statusEl.appendChild(rows);
}

export async function loadAudioRuntimeStatus() {
  const statusEl = document.getElementById("audio-runtime-status");
  const voiceSelect = document.getElementById("setting-audio-tts-voice");
  try {
    const res = await fetch(`${API_BASE}/api/audio/status`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    _audioCapabilitiesCache = data;

    if (voiceSelect && data.tts && Array.isArray(data.tts.voices) && data.tts.voices.length > 0) {
      const currentSettings = getAudioSettings();
      voiceSelect.innerHTML = "";
      data.tts.voices.forEach((v) => {
        const opt = document.createElement("option");
        opt.value = String(v.id || "system:default");
        opt.textContent = String(v.label || v.id || "System Default");
        voiceSelect.appendChild(opt);
      });
      const validIds = data.tts.voices.map((v) => v.id);
      const fallbackVoice = data.tts.default_voice || validIds[0] || DEFAULT_AUDIO_SETTINGS.ttsVoice;
      if (validIds.includes(currentSettings.ttsVoice)) {
        voiceSelect.value = currentSettings.ttsVoice;
      } else {
        voiceSelect.value = fallbackVoice;
        saveAudioSettings({ ttsVoice: fallbackVoice });
      }
    }

    _renderAudioRuntimeStatus(statusEl, data);
    return data;
  } catch {
    _renderAudioRuntimeStatus(statusEl, null);
    return null;
  }
}

export function initAudioSettings() {
  syncAudioSettingsControls(getAudioSettings());

  const sttEl = document.getElementById("setting-audio-stt-model");
  const voiceEl = document.getElementById("setting-audio-tts-voice");
  const speedEl = document.getElementById("setting-audio-tts-speed");
  const autoEl = document.getElementById("setting-audio-auto-read");
  const btnRefresh = document.getElementById("btn-refresh-audio-status");

  if (sttEl && !sttEl.dataset.boundAudio) {
    sttEl.dataset.boundAudio = "1";
    sttEl.addEventListener("change", () => saveAudioSettings({ sttModel: sttEl.value }));
  }
  if (voiceEl && !voiceEl.dataset.boundAudio) {
    voiceEl.dataset.boundAudio = "1";
    voiceEl.addEventListener("change", () => saveAudioSettings({ ttsVoice: voiceEl.value }));
  }
  if (speedEl && !speedEl.dataset.boundAudio) {
    speedEl.dataset.boundAudio = "1";
    speedEl.addEventListener("change", () => {
      const nextSpeed = Number(speedEl.value || 1);
      saveAudioSettings({ ttsSpeed: nextSpeed });
      if (_activeReadAloud && _activeReadAloud.audio) {
        _activeReadAloud.audio.playbackRate = nextSpeed;
        const lbl = _activeReadAloud.btnEl?.querySelector(".read-aloud-label");
        if (lbl) lbl.textContent = `Stop (${formatAudioSpeedLabel(nextSpeed)})`;
        if (_activeReadAloud.speedSelectEl) _activeReadAloud.speedSelectEl.value = String(nextSpeed);
      }
    });
  }
  if (autoEl && !autoEl.dataset.boundAudio) {
    autoEl.dataset.boundAudio = "1";
    autoEl.addEventListener("change", () => saveAudioSettings({ autoRead: autoEl.checked }));
  }
  if (btnRefresh && !btnRefresh.dataset.boundAudio) {
    btnRefresh.dataset.boundAudio = "1";
    btnRefresh.addEventListener("click", () => {
      loadAudioRuntimeStatus();
      showToast("Refreshed local STT & TTS runtime status.", "info");
    });
  }

  loadAudioRuntimeStatus();
}

// Cross-module state setters
export function __set__activeReadAloud(next) {
  _activeReadAloud = next;
  return _activeReadAloud;
}
export function __set__pendingDictationRecovery(next) {
  _pendingDictationRecovery = next;
  return _pendingDictationRecovery;
}
