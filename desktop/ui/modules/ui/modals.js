// HUGUR Studio ES Module: ui/modals.js

export let _paiModalActiveClose = null;

export function showPaiModal(options = {}) {
  const modal = document.getElementById("pai-dialog-modal");
  if (!modal) {
    return Promise.resolve(options.mode === "prompt" ? null : false);
  }

  if (typeof _paiModalActiveClose === "function") {
    _paiModalActiveClose(options.mode === "prompt" ? null : false);
  }

  const titleEl = document.getElementById("pai-dialog-title");
  const badgeEl = document.getElementById("pai-dialog-badge");
  const msgEl = document.getElementById("pai-dialog-message");
  const safetyEl = document.getElementById("pai-dialog-safety");
  const codeEl = document.getElementById("pai-dialog-code");
  const inputWrapEl = document.getElementById("pai-dialog-input-wrap");
  const inputEl = document.getElementById("pai-dialog-input");
  const inputToggleEl = document.getElementById("pai-dialog-input-toggle");
  const copyBtn = document.getElementById("pai-dialog-copy");
  const cancelBtn = document.getElementById("pai-dialog-cancel");
  const secondaryBtn = document.getElementById("pai-dialog-secondary");
  const confirmBtn = document.getElementById("pai-dialog-confirm");
  const closeBtn = document.getElementById("pai-dialog-close");

  const mode = options.mode || "confirm";
  const previousFocus = document.activeElement;

  if (titleEl) titleEl.textContent = options.title || "HUGUR Studio";

  if (badgeEl) {
    badgeEl.classList.remove("hidden", "badge-danger", "badge-warn");
    if (options.badge) {
      badgeEl.textContent = options.badge;
      if (options.badgeTone === "danger") badgeEl.classList.add("badge-danger");
      else if (options.badgeTone === "warn") badgeEl.classList.add("badge-warn");
    } else {
      badgeEl.textContent = "";
      badgeEl.classList.add("hidden");
    }
  }

  if (msgEl) {
    if (options.message) {
      msgEl.textContent = options.message;
      msgEl.classList.remove("hidden");
      modal.setAttribute("aria-describedby", "pai-dialog-message");
    } else {
      msgEl.textContent = "";
      msgEl.classList.add("hidden");
      modal.removeAttribute("aria-describedby");
    }
  }

  if (safetyEl) {
    const resolvedSafetyText = String(options.safety || options.safetyNote || "").trim();
    const secBadges = new Set(["toolbroker", "toolfirewall", "mcp", "mcp policy", "security", "hitl", "terminal"]);
    const isSecurityPrompt = !!(
      options.securityScoped ||
      options.badgeTone === "warn" ||
      options.badgeTone === "danger" ||
      (options.badge && secBadges.has(String(options.badge).toLowerCase()))
    );
    const finalSafetyText = resolvedSafetyText || (
      isSecurityPrompt ? "Security-scoped action requires explicit confirmation before execution." : ""
    );
    if (finalSafetyText) {
      safetyEl.textContent = finalSafetyText;
      safetyEl.classList.remove("hidden");
    } else {
      safetyEl.textContent = "";
      safetyEl.classList.add("hidden");
    }
  }

  if (codeEl) {
    if (options.code) {
      codeEl.textContent = options.code;
      codeEl.classList.remove("hidden");
    } else {
      codeEl.textContent = "";
      codeEl.classList.add("hidden");
    }
  }

  if (copyBtn) {
    if (options.code) {
      copyBtn.textContent = "Copy";
      copyBtn.classList.remove("hidden");
    } else {
      copyBtn.classList.add("hidden");
    }
  }

  const isSecretPrompt = mode === "prompt" && (
    Boolean(options.secret) ||
    Boolean(options.maskInput) ||
    options.inputType === "password"
  );

  if (inputWrapEl && inputEl) {
    if (mode === "prompt") {
      inputEl.type = isSecretPrompt ? "password" : (options.inputType || "text");
      inputEl.value = options.defaultValue || "";
      inputEl.placeholder = options.placeholder || "";
      inputEl.classList.toggle("has-secret-toggle", isSecretPrompt);
      if (isSecretPrompt) {
        inputEl.setAttribute("autocomplete", "new-password");
        inputEl.spellcheck = false;
      } else {
        inputEl.setAttribute("autocomplete", "off");
      }
      if (inputToggleEl) {
        inputToggleEl.setAttribute("aria-pressed", "false");
        inputToggleEl.setAttribute("aria-label", "Show secret value");
        inputToggleEl.classList.toggle("hidden", !isSecretPrompt);
      }
      inputWrapEl.classList.remove("hidden");
    } else {
      inputEl.value = "";
      inputEl.type = "text";
      inputEl.classList.remove("has-secret-toggle");
      if (inputToggleEl) {
        inputToggleEl.classList.add("hidden");
        inputToggleEl.setAttribute("aria-pressed", "false");
        inputToggleEl.setAttribute("aria-label", "Show secret value");
      }
      inputWrapEl.classList.add("hidden");
    }
  }

  if (cancelBtn) {
    cancelBtn.textContent = options.cancelText || "Cancel";
    if (mode === "alert") {
      cancelBtn.classList.add("hidden");
    } else {
      cancelBtn.classList.remove("hidden");
    }
  }

  if (secondaryBtn) {
    secondaryBtn.classList.remove("btn-danger-outline", "btn-secondary");
    if (options.secondaryText) {
      secondaryBtn.textContent = options.secondaryText;
      secondaryBtn.classList.add(options.secondaryDanger ? "btn-danger-outline" : "btn-secondary");
      secondaryBtn.classList.remove("hidden");
    } else {
      secondaryBtn.textContent = "";
      secondaryBtn.classList.add("hidden");
    }
  }

  if (confirmBtn) {
    confirmBtn.textContent = options.confirmText || (mode === "alert" ? "OK" : "Confirm");
    confirmBtn.classList.remove("btn-danger-solid");
    if (options.danger) {
      confirmBtn.classList.add("btn-danger-solid");
    }
  }

  const isAlertDialog = Boolean(options.danger || options.badgeTone === "danger" || options.badgeTone === "warn");
  modal.setAttribute("role", isAlertDialog ? "alertdialog" : "dialog");
  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    let settled = false;

    const cleanup = (result) => {
      if (settled) return;
      settled = true;
      _paiModalActiveClose = null;
      if (inputEl) {
        inputEl.value = "";
        inputEl.type = "text";
        inputEl.classList.remove("has-secret-toggle");
      }
      if (inputToggleEl) {
        inputToggleEl.classList.add("hidden");
        inputToggleEl.setAttribute("aria-pressed", "false");
        inputToggleEl.setAttribute("aria-label", "Show secret value");
        inputToggleEl.removeEventListener("click", onInputToggle);
      }
      modal.classList.add("hidden");
      modal.setAttribute("role", "dialog");
      if (secondaryBtn) {
        secondaryBtn.classList.add("hidden");
      }
      modal.removeEventListener("click", onBackdropClick);
      confirmBtn?.removeEventListener("click", onConfirm);
      secondaryBtn?.removeEventListener("click", onSecondary);
      cancelBtn?.removeEventListener("click", onCancel);
      closeBtn?.removeEventListener("click", onCancel);
      copyBtn?.removeEventListener("click", onCopy);
      inputEl?.removeEventListener("keydown", onInputKeyDown);
      if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === "function") {
        try { previousFocus.focus(); } catch { /* ignore */ }
      } else if (document.body && typeof document.body.focus === "function") {
        try { document.body.focus(); } catch { /* ignore */ }
      }
      resolve(result);
    };

    _paiModalActiveClose = cleanup;

    const onConfirm = () => {
      if (options.confirmResult !== undefined) {
        cleanup(options.confirmResult);
      } else if (mode === "prompt") {
        const promptValue = inputEl ? inputEl.value : "";
        cleanup(promptValue);
      } else {
        cleanup(true);
      }
    };

    const onSecondary = () => {
      cleanup(options.secondaryResult !== undefined ? options.secondaryResult : "secondary");
    };

    const onInputToggle = () => {
      if (!inputEl || !inputToggleEl) return;
      const reveal = inputEl.type === "password";
      inputEl.type = reveal ? "text" : "password";
      inputToggleEl.setAttribute("aria-pressed", reveal ? "true" : "false");
      inputToggleEl.setAttribute("aria-label", reveal ? "Hide secret value" : "Show secret value");
    };

    const onCancel = () => {
      if (options.cancelResult !== undefined) {
        cleanup(options.cancelResult);
      } else {
        cleanup(mode === "prompt" ? null : false);
      }
    };

    const onCopy = async () => {
      if (!options.code || !copyBtn) return;
      try {
        await navigator.clipboard.writeText(options.code);
        copyBtn.textContent = "Copied!";
        setTimeout(() => {
          if (!settled) copyBtn.textContent = "Copy";
        }, 1600);
      } catch {
        copyBtn.textContent = "Copy failed";
      }
    };

    const onBackdropClick = (e) => {
      if (e.target === modal) {
        onCancel();
      }
    };

    const onInputKeyDown = (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        onConfirm();
      }
    };

    modal.addEventListener("click", onBackdropClick);
    confirmBtn?.addEventListener("click", onConfirm);
    secondaryBtn?.addEventListener("click", onSecondary);
    cancelBtn?.addEventListener("click", onCancel);
    closeBtn?.addEventListener("click", onCancel);
    copyBtn?.addEventListener("click", onCopy);
    inputEl?.addEventListener("keydown", onInputKeyDown);
    if (isSecretPrompt && inputToggleEl) {
      inputToggleEl.addEventListener("click", onInputToggle);
    }

    setTimeout(() => {
      if (settled) return;
      if (mode === "prompt" && inputEl) {
        inputEl.focus();
        inputEl.select();
      } else if (options.danger) {
        if (cancelBtn && !cancelBtn.classList.contains("hidden") && !cancelBtn.disabled) {
          cancelBtn.focus();
        } else if (closeBtn && !closeBtn.disabled) {
          closeBtn.focus();
        } else if (typeof modal.focus === "function") {
          if (!modal.hasAttribute("tabindex")) modal.setAttribute("tabindex", "-1");
          modal.focus();
        }
      } else if (confirmBtn && !confirmBtn.disabled) {
        confirmBtn.focus();
      }
    }, 10);
  });
}

export function showPaiConfirm(options) {
  return showPaiModal({ ...options, mode: "confirm" });
}

export function showPaiPrompt(options) {
  return showPaiModal({ ...options, mode: "prompt" });
}

export function showPaiAlert(options) {
  return showPaiModal({ ...options, mode: "alert" });
}

// Cross-module state setters
export function __set__paiModalActiveClose(v) {
  _paiModalActiveClose = v;
}
