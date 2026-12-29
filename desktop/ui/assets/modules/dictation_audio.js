/**
 * Hugur Local Voice Dictation & Read Aloud Audio UMD module.
 * Zero-bundler, offline-safe module extracted from desktop/ui/app.js.
 * Exposes window.HugurDictationAudio (and module.exports in CommonJS).
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HugurDictationAudio = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : typeof window !== "undefined" ? window : this, function (root) {
  "use strict";

  function createDictationAudio(host) {
    const h = host || root || {};
    if (!h.window) h.window = h;
    if (!h.Date) h.Date = Date;
    if (!h.setTimeout) h.setTimeout = setTimeout;
    if (!h.clearTimeout) h.clearTimeout = clearTimeout;
    if (!h.URL && typeof URL !== "undefined") h.URL = URL;
    if (!h.Blob && typeof Blob !== "undefined") h.Blob = Blob;
    if (!h.FileReader && typeof FileReader !== "undefined") h.FileReader = FileReader;
    if (!h.Audio && typeof Audio !== "undefined") h.Audio = Audio;
    if (!h.AbortController && typeof AbortController !== "undefined") h.AbortController = AbortController;
    if (!h.Event && typeof Event !== "undefined") h.Event = Event;
    if (!h.MediaRecorder && typeof MediaRecorder !== "undefined") h.MediaRecorder = MediaRecorder;
    if (!h.navigator && typeof navigator !== "undefined") h.navigator = navigator;
    if (!h.requestAnimationFrame && typeof requestAnimationFrame !== "undefined") h.requestAnimationFrame = requestAnimationFrame;
    if (!h.cancelAnimationFrame && typeof cancelAnimationFrame !== "undefined") h.cancelAnimationFrame = cancelAnimationFrame;

const AUDIO_SETTINGS_STORAGE_KEY = h.AUDIO_SETTINGS_STORAGE_KEY || "pai_audio_settings";

const DEFAULT_AUDIO_SETTINGS = Object.freeze({
  sttModel: "base",
  ttsVoice: "system:default",
  ttsSpeed: 1.0,
  autoRead: false,
});

let _audioCapabilitiesCache = null;
let _activeReadAloud = null; // { msgEl, btnEl, speedSelectEl, audio, objectUrl, abortController, text }
let _dictationState = null;  // { stream, recorder, chunks, audioCtx, analyser, rafId, timerId, startMs, cancelled }
let _pendingDictationRecovery = null; // { blob, mimeType, durationSec, objectUrls, retrying }

function getAudioSettings() {
  try {
    const raw = h.localStorage.getItem(AUDIO_SETTINGS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_AUDIO_SETTINGS };
    const parsed = JSON.parse(raw);
    const validModels = ["tiny", "base", "small", "medium"];
    const validSpeeds = [0.75, 1, 1.25, 1.5, 2];
    const sttModel = validModels.includes(parsed.sttModel) ? parsed.sttModel : DEFAULT_AUDIO_SETTINGS.sttModel;
    const ttsVoice = typeof parsed.ttsVoice === "string" && parsed.ttsVoice.trim()
      ? parsed.ttsVoice.trim()
      : DEFAULT_AUDIO_SETTINGS.ttsVoice;
    const parsedSpeed = Number(parsed.ttsSpeed);
    const ttsSpeed = validSpeeds.includes(parsedSpeed) ? parsedSpeed : DEFAULT_AUDIO_SETTINGS.ttsSpeed;
    const autoRead = Boolean(parsed.autoRead);
    return { sttModel, ttsVoice, ttsSpeed, autoRead };
  } catch (_) {
    return { ...DEFAULT_AUDIO_SETTINGS };
  }
}

function saveAudioSettings(nextPartial) {
  const merged = { ...getAudioSettings(), ...(nextPartial || {}) };
  try {
    h.localStorage.setItem(AUDIO_SETTINGS_STORAGE_KEY, JSON.stringify(merged));
  } catch (_) {}
  syncAudioSettingsControls(merged);
  return merged;
}

function syncAudioSettingsControls(cfg) {
  const settings = cfg || h.getAudioSettings();
  const sttEl = h.document.getElementById("setting-audio-stt-model");
  const voiceEl = h.document.getElementById("setting-audio-tts-voice");
  const speedEl = h.document.getElementById("setting-audio-tts-speed");
  const autoEl = h.document.getElementById("setting-audio-auto-read");
  if (sttEl && sttEl.value !== settings.sttModel) sttEl.value = settings.sttModel;
  if (voiceEl) {
    const hasOption = Array.from(voiceEl.options).some((opt) => opt.value === settings.ttsVoice);
    if (hasOption) voiceEl.value = settings.ttsVoice;
  }
  if (speedEl) speedEl.value = String(settings.ttsSpeed);
  if (autoEl) autoEl.checked = Boolean(settings.autoRead);
}

function formatAudioSpeedLabel(speed) {
  const num = Number(speed);
  if (!Number.isFinite(num)) return "1.0x";
  return Number.isInteger(num) ? `${num.toFixed(1)}x` : `${num}x`;
}

function stripMarkdownForSpeech(text) {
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

function clearPendingDictationRecovery() {
  if (!_pendingDictationRecovery) return;
  const urls = Array.isArray(_pendingDictationRecovery.objectUrls)
    ? _pendingDictationRecovery.objectUrls
    : [];
  urls.forEach((url) => {
    try {
      h.URL.revokeObjectURL(url);
    } catch (_) {}
  });
  _pendingDictationRecovery = null;
}

function openAudioSettings() {
  if (typeof h.switchTab === "function") {
    h.switchTab("settings");
  }
  if (typeof h.loadAudioRuntimeStatus === "function") {
    h.loadAudioRuntimeStatus();
  }
  const card = h.document.getElementById("audio-voice-settings-card");
  if (card && typeof card.scrollIntoView === "function") {
    card.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

function _audioMimeToExtension(mimeType) {
  const base = String(mimeType || "").split(";")[0].trim().toLowerCase();
  if (base === "audio/ogg") return ".ogg";
  if (base === "audio/mp4" || base === "audio/x-m4a" || base === "audio/m4a") return ".mp4";
  if (base === "audio/wav" || base === "audio/wave" || base === "audio/x-wav") return ".wav";
  return ".webm";
}

function downloadPendingDictationAudio() {
  const recovery = _pendingDictationRecovery;
  if (!recovery || !recovery.blob) return;
  const ext = _audioMimeToExtension(recovery.mimeType || recovery.blob.type);
  const stamp = new h.Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const filename = `hugur-dictation-${stamp}${ext}`;
  const url = h.URL.createObjectURL(recovery.blob);
  if (!Array.isArray(recovery.objectUrls)) recovery.objectUrls = [];
  recovery.objectUrls.push(url);
  const link = h.document.createElement("a");
  link.href = url;
  link.download = filename;
  link.rel = "noopener";
  h.document.body.appendChild(link);
  link.click();
  link.remove();
  h.setTimeout(() => {
    try {
      h.URL.revokeObjectURL(url);
    } catch (_) {}
    if (recovery.objectUrls) {
      recovery.objectUrls = recovery.objectUrls.filter((item) => item !== url);
    }
  }, 1000);
}

function showComposerAudioNotice(message, tone = "warn", options = {}) {
  if (typeof h.onComposerAudioNotice === "function") h.onComposerAudioNotice(message, tone);
  const box = h.document.getElementById("composer-audio-notice");
  const textEl = h.document.getElementById("composer-audio-notice-text");
  const actionsEl = h.document.getElementById("composer-audio-notice-actions");
  if (!box || !textEl) return;
  textEl.textContent = String(message || "");
  box.classList.toggle("is-info", tone === "info");

  if (actionsEl) {
    actionsEl.innerHTML = "";
    const actions = Array.isArray(options?.actions) ? options.actions : [];
    if (actions.length > 0) {
      actions.forEach((action) => {
        if (!action || !action.label) return;
        const btn = h.document.createElement("button");
        btn.type = "button";
        btn.className = `composer-audio-notice-btn ${action.variant === "primary" ? "is-primary" : "is-secondary"}`;
        if (action.id) btn.id = action.id;
        btn.textContent = String(action.label);
        if (action.disabled) btn.disabled = true;
        if (typeof action.onClick === "function") {
          btn.addEventListener("click", () => action.onClick(btn));
        }
        actionsEl.appendChild(btn);
      });
      actionsEl.classList.remove("hidden");
    } else {
      actionsEl.classList.add("hidden");
    }
  }

  box.classList.remove("hidden");
}

function hideComposerAudioNotice(options = {}) {
  const box = h.document.getElementById("composer-audio-notice");
  const actionsEl = h.document.getElementById("composer-audio-notice-actions");
  if (actionsEl) {
    actionsEl.innerHTML = "";
    actionsEl.classList.add("hidden");
  }
  if (box) box.classList.add("hidden");
  if (options && options.clearRecovery) {
    clearPendingDictationRecovery();
  }
}

function _announceComposerAudioStatus(message, opts) {
  if (
    typeof h.window !== "undefined" &&
    h.window.HugurA11y &&
    typeof h.window.HugurA11y.announceStatus === "function"
  ) {
    h.window.HugurA11y.announceStatus(message, opts);
  }
}

function _isFocusInDictationOrLost() {
  const active = typeof h.document !== "undefined" ? h.document.activeElement : null;
  if (!active || active === h.document.body || active === h.document.documentElement) {
    return true;
  }
  const recBar = h.document.getElementById("composer-recording-bar");
  if (recBar && typeof recBar.contains === "function" && recBar.contains(active)) {
    return true;
  }
  return false;
}

function _restoreDictationFocus() {
  const targetInput =
    (typeof h.chatInput !== "undefined" && h.chatInput) ||
    h.document.getElementById("chat-input");
  if (targetInput && !targetInput.disabled && typeof targetInput.focus === "function") {
    targetInput.focus();
    return;
  }
  const btnDictate = h.document.getElementById("btn-dictate");
  if (btnDictate && !btnDictate.disabled && typeof btnDictate.focus === "function") {
    btnDictate.focus();
  }
}

function _setReadAloudButtonIdle(btnEl, speedSelectEl) {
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

function stopActiveReadAloud(options = {}) {
  if (!_activeReadAloud) return;
  const cur = _activeReadAloud;
  _activeReadAloud = null;
  try {
    if (cur.abortController) cur.abortController.abort();
  } catch (_) {}
  try {
    if (cur.audio) {
      cur.audio.pause();
      cur.audio.src = "";
    }
  } catch (_) {}
  try {
    if (cur.objectUrl) h.URL.revokeObjectURL(cur.objectUrl);
  } catch (_) {}
  _setReadAloudButtonIdle(cur.btnEl, cur.speedSelectEl);

  const reason = options && typeof options === "object" ? options.reason : undefined;
  if (reason === "ended") {
    _announceComposerAudioStatus("Read Aloud playback finished.");
  } else if (reason === "stopped" || reason === undefined) {
    _announceComposerAudioStatus("Read Aloud stopped.");
  }
}

async function toggleReadAloudForMessage(msgEl, rawText, btnEl, speedSelectEl) {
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
  const activeSpeed = speedSelectEl ? Number(speedSelectEl.value || settings.ttsSpeed || 1) : settings.ttsSpeed;
  const abortController = new h.AbortController();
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
    const res = await h.fetch(`${h.API_BASE}/api/audio/speech`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: abortController.signal,
      body: JSON.stringify({
        text: spokenText,
        voice: settings.ttsVoice,
        speed: activeSpeed,
      }),
    });

    if (_activeReadAloud !== state) return;

    if (!res.ok) {
      let errMsg = `Local Read Aloud failed (HTTP ${res.status}).`;
      try {
        const errData = await res.json();
        errMsg = errData.error || errMsg;
      } catch (_) {}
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

    const objectUrl = h.URL.createObjectURL(wavBlob);
    const audio = new h.Audio(objectUrl);
    audio.playbackRate = Number.isFinite(activeSpeed) ? activeSpeed : 1.0;
    state.audio = audio;
    state.objectUrl = objectUrl;

    btnEl.classList.remove("is-loading");
    btnEl.classList.add("is-playing");
    btnEl.setAttribute("aria-pressed", "true");
    btnEl.setAttribute("title", "Stop Read Aloud playback");
    if (labelSpan) labelSpan.textContent = `Stop (${h.formatAudioSpeedLabel(audio.playbackRate)})`;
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

function maybeAutoReadAssistantMessage(botMsgId, rawText) {
  const settings = getAudioSettings();
  if (!settings.autoRead || !rawText) return;
  const msgEl = h.document.getElementById(botMsgId);
  if (!msgEl) return;
  const btnRead = msgEl.querySelector(".btn-read-aloud-msg");
  const speedSelect = msgEl.querySelector(".read-aloud-speed-select");
  if (btnRead) {
    toggleReadAloudForMessage(msgEl, rawText, btnRead, speedSelect);
  }
}

function _formatElapsedSeconds(totalSeconds) {
  const mins = Math.floor(totalSeconds / 60);
  const secs = Math.floor(totalSeconds % 60);
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function _resetDictationUi() {
  const form = h.document.getElementById("chat-form");
  const recBar = h.document.getElementById("composer-recording-bar");
  const btnDictate = h.document.getElementById("btn-dictate");
  const btnConfirm = h.document.getElementById("btn-recording-confirm");
  const btnSendEl = h.document.getElementById("btn-send");
  const statusEl = h.document.getElementById("recording-status-text");
  const meterEl = h.document.getElementById("recording-level-meter");

  if (form) form.classList.remove("is-recording");
  if (typeof h.syncComposerFollowupGhost === "function") h.syncComposerFollowupGhost();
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

function _cleanupDictationResources(state) {
  if (!state) return;
  if (state.rafId) h.cancelAnimationFrame(state.rafId);
  if (state.timerId) {
    h.clearTimeout(state.timerId);
    state.timerId = null;
  }
  try {
    if (state.stream) {
      state.stream.getTracks().forEach((track) => track.stop());
    }
  } catch (_) {}
  try {
    if (state.audioCtx && state.audioCtx.state !== "closed") {
      state.audioCtx.close();
    }
  } catch (_) {}
}

function cancelLocalDictation() {
  const state = _dictationState;
  const hadActiveDictation = Boolean(state);
  _dictationState = null;
  if (state) {
    state.cancelled = true;
    try {
      if (state.recorder && state.recorder.state !== "inactive") {
        state.recorder.stop();
      }
    } catch (_) {}
    _cleanupDictationResources(state);
  }
  _resetDictationUi();
  _restoreDictationFocus();
  if (hadActiveDictation) {
    _announceComposerAudioStatus("Recording canceled.");
  }
}

function _blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new h.FileReader();
    reader.onloadend = () => {
      const result = String(reader.result || "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(reader.error || new Error("Failed to read recorded audio."));
    reader.readAsDataURL(blob);
  });
}

function _showDictationRecoveryNotice(reasonText, recovery) {
  const durationLabel = _formatElapsedSeconds(recovery?.durationSec || 0);
  const baseReason = String(reasonText || "Local transcription failed.").trim().replace(/\.?$/, ".");
  const fullMessage = `${baseReason} Your ${durationLabel} recording is saved in memory.`;
  showComposerAudioNotice(fullMessage, "warn", {
    actions: [
      {
        id: "btn-audio-notice-retry",
        label: recovery?.retrying ? "Retrying..." : "Retry",
        variant: "primary",
        disabled: Boolean(recovery?.retrying),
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

function _showDictationPreflightNotice(reasonText) {
  const message = String(
    reasonText ||
      "Local voice dictation is unavailable because no offline speech-to-text runtime was detected."
  );
  showComposerAudioNotice(message, "warn", {
    actions: [
      {
        id: "btn-audio-notice-settings",
        label: "Open Audio Settings",
        variant: "primary",
        onClick: () => openAudioSettings(),
      },
      {
        id: "btn-audio-notice-refresh",
        label: "Refresh Status",
        variant: "secondary",
        onClick: async (btn) => {
          if (btn) {
            btn.disabled = true;
            btn.textContent = "Checking...";
          }
          const updated = typeof h.loadAudioRuntimeStatus === "function" ? await h.loadAudioRuntimeStatus() : null;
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
        },
      },
    ],
  });
}

async function _submitPendingDictation(recovery) {
  if (!recovery || !recovery.blob) return;
  const settings = getAudioSettings();
  try {
    const base64Audio = await _blobToBase64(recovery.blob);
    const res = await h.fetch(`${h.API_BASE}/api/audio/transcriptions`, {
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
    if (h.chatInput) {
      const existing = h.chatInput.value || "";
      const separator = existing && !/\s$/.test(existing) ? " " : "";
      h.chatInput.value = `${existing}${separator}${transcript}`;
      h.chatInput.dispatchEvent(new h.Event("input", { bubbles: true }));
      h.chatInput.focus();
      h.chatInput.setSelectionRange(h.chatInput.value.length, h.chatInput.value.length);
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

async function retryPendingDictation() {
  const recovery = _pendingDictationRecovery;
  if (!recovery || !recovery.blob || recovery.retrying) return;
  recovery.retrying = true;
  const retryBtn = h.document.getElementById("btn-audio-notice-retry");
  if (retryBtn) {
    retryBtn.disabled = true;
    retryBtn.textContent = "Retrying...";
  }
  await _submitPendingDictation(recovery);
}

async function confirmLocalDictation() {
  const state = _dictationState;
  if (!state || state.confirming) return;
  state.confirming = true;

  const btnConfirm = h.document.getElementById("btn-recording-confirm");
  const statusEl = h.document.getElementById("recording-status-text");
  if (btnConfirm) {
    btnConfirm.disabled = true;
    const span = btnConfirm.querySelector("span");
    if (span) span.textContent = "Transcribing...";
  }
  if (statusEl) statusEl.textContent = "Transcribing locally...";
  _announceComposerAudioStatus("Transcribing local recording...");

  const durationSec = Math.max(0, Math.round((h.Date.now() - state.startMs) / 1000));

  try {
    const audioBlob = await new Promise((resolve) => {
      if (!state.recorder || state.recorder.state === "inactive") {
        resolve(new h.Blob(state.chunks, { type: state.mimeType || "audio/webm" }));
        return;
      }
      state.recorder.addEventListener(
        "stop",
        () => {
          resolve(new h.Blob(state.chunks, { type: state.recorder.mimeType || state.mimeType || "audio/webm" }));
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

async function startLocalDictation() {
  if (_dictationState) {
    cancelLocalDictation();
    return;
  }

  let caps = _audioCapabilitiesCache;
  if (!caps && typeof h.loadAudioRuntimeStatus === "function") {
    caps = await h.loadAudioRuntimeStatus();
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

  if (!h.navigator.mediaDevices || typeof h.navigator.mediaDevices.getUserMedia !== "function") {
    showComposerAudioNotice(
      "Microphone capture is unavailable in this environment. Ensure microphone permissions are enabled in OS Privacy Settings.",
      "warn"
    );
    return;
  }
  if (typeof h.MediaRecorder === "undefined") {
    showComposerAudioNotice(
      "MediaRecorder is not supported in this WebView runtime.",
      "warn"
    );
    return;
  }

  let stream;
  try {
    stream = await h.navigator.mediaDevices.getUserMedia({ audio: true });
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
  if (typeof h.MediaRecorder.isTypeSupported === "function") {
    chosenMime = candidateMimes.find((m) => h.MediaRecorder.isTypeSupported(m)) || "";
  }

  let recorder;
  try {
    recorder = chosenMime ? new h.MediaRecorder(stream, { mimeType: chosenMime }) : new h.MediaRecorder(stream);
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
    startMs: h.Date.now(),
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
    const AudioCtx = h.window.AudioContext || h.window.webkitAudioContext;
    if (AudioCtx) {
      const audioCtx = new AudioCtx();
      const source = audioCtx.createMediaStreamSource(stream);
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 64;
      source.connect(analyser);
      state.audioCtx = audioCtx;
      state.analyser = analyser;

      const meterEl = h.document.getElementById("recording-level-meter");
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
        state.rafId = h.requestAnimationFrame(updateMeter);
      };
      state.rafId = h.requestAnimationFrame(updateMeter);
    }
  } catch (_) {
    // Web Audio meter is optional; recording continues cleanly without it
  }

  // Elapsed timer (uses chained setTimeout rather than raw setInterval per lifecycle policy)
  const statusEl = h.document.getElementById("recording-status-text");
  const scheduleElapsedTick = () => {
    if (_dictationState !== state || state.cancelled || state.confirming) {
      state.timerId = null;
      return;
    }
    state.timerId = h.setTimeout(() => {
      state.timerId = null;
      if (_dictationState !== state || state.cancelled || state.confirming) return;
      const elapsedSec = Math.floor((h.Date.now() - state.startMs) / 1000);
      if (statusEl) statusEl.textContent = `Recording locally · ${_formatElapsedSeconds(elapsedSec)}`;
      scheduleElapsedTick();
    }, 500);
  };
  scheduleElapsedTick();

  // Switch composer into inline recording mode
  const form = h.document.getElementById("chat-form");
  const recBar = h.document.getElementById("composer-recording-bar");
  const btnDictate = h.document.getElementById("btn-dictate");
  const btnSendEl = h.document.getElementById("btn-send");
  const btnConfirm = h.document.getElementById("btn-recording-confirm");
  const btnCancel = h.document.getElementById("btn-recording-cancel");
  if (form) form.classList.add("is-recording");
  if (typeof h.syncComposerFollowupGhost === "function") h.syncComposerFollowupGhost();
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



    const api = {
      DEFAULT_AUDIO_SETTINGS,
      getAudioCapabilitiesCache: () => _audioCapabilitiesCache,
      setAudioCapabilitiesCache: (v) => { _audioCapabilitiesCache = v; },
      _isFocusInDictationOrLost,
      _restoreDictationFocus,
      showComposerAudioNotice,
      startLocalDictation,
      cancelLocalDictation,
      confirmLocalDictation,
      toggleReadAloudForMessage,
      stopActiveReadAloud,
    };
    // Allow tests or host to spy on showComposerAudioNotice while keeping internal calls routed
    return api;
  }

  let _defaultInstance = null;
  function bindHost(host) {
    _defaultInstance = createDictationAudio(host);
    return _defaultInstance;
  }

  return {
    createDictationAudio,
    bindHost,
    get instance() {
      if (!_defaultInstance) _defaultInstance = createDictationAudio(root);
      return _defaultInstance;
    },
  };
});
