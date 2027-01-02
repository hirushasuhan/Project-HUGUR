// HUGUR Studio ES Module: office/skill_distillation.js
import {
  SVG_ICONS,
  chatInput,
  formAddPlugin,
  pluginCatInput,
  pluginDescInput,
  pluginNameInput,
  skillsCatalogGrid,
  toggleFactcheck,
  toggleInternet,
} from "../client/bridge.js";
import {
  applyFactcheckState,
  applyInternetState,
  isInternetOnline,
  openOnlineConsentModal,
  renderAccessibleIconButtonHtml,
  showToast,
  switchTab,
  updateComposerPrivacyBar,
  updateInternetUIState,
} from "../client/lifecycle.js";
import { API_BASE, escapeHtml } from "../state/store.js";
import { showPaiAlert, showPaiConfirm } from "../ui/modals.js";
const _officeSkillDistillationHooks = {};
export function registerSkillDistillationHooks(hooks = {}) {
  Object.assign(_officeSkillDistillationHooks, hooks);
}
export function assertSkillDistillationHooksRegistered() {
  const missing = ["get_activeProjectPath", "invalidateSkillsCache", "syncChatOptionsUI"].filter((k) => typeof _officeSkillDistillationHooks[k] !== "function");
  if (missing.length > 0) {
    throw new Error(`[office/skill_distillation] Missing required hooks: ${missing.join(", ")}`);
  }
}

export function sanitizeSkillProjectPath(rawPath) {
  const value = String(rawPath ?? "").trim();
  if (!value) return "";
  if (value.includes("\0") || /(?:^|[\\/])\.\.(?:[\\/]|$)/.test(value)) {
    return "";
  }
  return value;
}


export const PLUGIN_PRESETS = {
  nextjs: {
    name: "NextJS Architect",
    category: "Web Development",
    desc: "Generates production Next.js 15 App Router components, Tailwind CSS styling, and SSR routes.",
    skill_prompt: "Prefer React Server Components by default, type props strictly, and include Tailwind responsive classes."
  },
  fastapi: {
    name: "FastAPI Backend",
    category: "API & Backend",
    desc: "Scaffolds asynchronous Python FastAPI endpoints, Pydantic schemas, and SQLAlchemy models.",
    skill_prompt: "Use Pydantic v2 BaseModel validation, explicit HTTP status codes, and parameterized SQL queries."
  },
  qa: {
    name: "QA Test Suite",
    category: "Testing & Quality",
    desc: "Generates automated unit, integration, and end-to-end test cases with pytest and Jest.",
    skill_prompt: "Always include negative-control failure tests alongside happy-path assertions."
  },
  security: {
    name: "Security Auditor",
    category: "Security & Guardrails",
    desc: "Scans code for OWASP Top 10 vulnerabilities, leaked API secrets, and unsafe injection patterns.",
    skill_prompt: "Check trust boundaries, input sanitization, SSRF guards, and least-privilege grants first."
  },
  frontend_dev: {
    name: "Agency: Frontend Developer",
    category: "Agency Engineering",
    desc: "Accessibility-first WCAG AA UI, responsive CSS Grid/Flexbox, and zero dead UI controls.",
    skill_prompt: "Build responsive semantic HTML/CSS/JS with WCAG AA contrast, keyboard navigation, clean error states, and zero placeholder controls."
  },
  ux_architect: {
    name: "Agency: UX Architect",
    category: "Agency Design",
    desc: "CSS design tokens, spacing scales, typography hierarchy, and light/dark theme parity.",
    skill_prompt: "Define CSS custom property tokens, responsive breakpoints, and light/dark parity before feature implementation."
  },
  reality_checker: {
    name: "Agency: Reality Checker & Evidence QA",
    category: "Agency QA",
    desc: "Evidence-obsessed quality gatekeeper rejecting stubbed code and requiring concrete verification proof.",
    skill_prompt: "Default to NEEDS WORK until syntax, edge cases, interactive event wiring, and requirements are verified end-to-end."
  }
};
export function setupPluginForm() {
  if (!formAddPlugin) return;
  formAddPlugin.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = pluginNameInput.value.trim();
    const category = pluginCatInput.value.trim() || "Custom Extensions";
    const description = pluginDescInput.value.trim();
    const skillPrompt = (document.getElementById("plugin-skill-input")?.value || "").trim();

    if (!name || !description) {
      showToast("Plugin name and description are required", "warning");
      return;
    }

    try {
      const res = await fetch(`${API_BASE}/api/plugins/save`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, category, description, skill_prompt: skillPrompt }),
      });
      const data = await res.json();
      if (data.success) {
        const badge = data.scan ? ` (${data.scan.trust_badge} ${data.scan.trust_score}/100)` : "";
        showToast(`Plugin "${name}" installed${badge}!`, "success", "Plugin Installed");
        pluginNameInput.value = "";
        pluginCatInput.value = "";
        pluginDescInput.value = "";
        const skEl = document.getElementById("plugin-skill-input");
        if (skEl) skEl.value = "";
        (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.invalidateSkillsCache === "function" ? _officeSkillDistillationHooks.invalidateSkillsCache() : globalThis.invalidateSkillsCache?.());
      } else {
        const detail = data.scan && data.scan.findings ? `\n\nFindings:\n- ${data.scan.findings.join("\n- ")}` : "";
        await showPaiAlert({
          title: "Plugin Blocked by Trust Scanner",
          badge: "Security",
          badgeTone: "danger",
          message: (data.error || "Unsafe plugin blocked.") + detail,
        });
      }
    } catch (err) {
      showToast(`Failed to add plugin: ${err.message}`, "error");
    }
  });
}

let _skillModalState = {
  mode: "distill", // "distill" | "edit"
  skillId: "",
  projectPath: "",
  sourceBtn: null,
  initialSnapshot: null,
  isLoading: false,
};

function getSkillModalFormSnapshot() {
  return {
    name: document.getElementById("skill-draft-name")?.value ?? "",
    slug: document.getElementById("skill-draft-slug")?.value ?? "",
    scope: document.getElementById("skill-draft-scope")?.value ?? "global",
    category: document.getElementById("skill-draft-category")?.value ?? "",
    description: document.getElementById("skill-draft-description")?.value ?? "",
    tags: document.getElementById("skill-draft-tags")?.value ?? "",
    skill_md: document.getElementById("skill-draft-md")?.value ?? "",
  };
}

function isSkillModalDirty() {
  if (_skillModalState.isLoading || !_skillModalState.initialSnapshot) return false;
  const current = getSkillModalFormSnapshot();
  const initial = _skillModalState.initialSnapshot;
  return (
    current.name !== initial.name
    || current.slug !== initial.slug
    || current.scope !== initial.scope
    || current.category !== initial.category
    || current.description !== initial.description
    || current.tags !== initial.tags
    || current.skill_md !== initial.skill_md
  );
}

function syncSkillModalDirtyState() {
  const dirtyEl = document.getElementById("skill-draft-dirty-indicator");
  if (dirtyEl) {
    dirtyEl.classList.toggle("hidden", !isSkillModalDirty());
  }
}

function setSkillModalInlineError(message) {
  const banner = document.getElementById("skill-draft-error-banner");
  const textEl = document.getElementById("skill-draft-error-text");
  const msg = String(message || "").trim();
  if (textEl) textEl.textContent = msg;
  if (banner) banner.classList.toggle("hidden", !msg);
}

function isSkillSecurityRejection(d) {
  if (!d || typeof d !== "object") return false;
  if (d.scan) return true;
  const errMsg = String(d.error || "");
  return /secret or credential|pluginscanner|trust scanner|security policy/i.test(errMsg);
}

export function initSkillDistillModal() {
  const modal = document.getElementById("skill-distill-modal");
  const form = document.getElementById("form-skill-distill");
  const closeBtn = document.getElementById("btn-close-skill-modal");
  const cancelBtn = document.getElementById("btn-cancel-skill-modal");
  const slugInput = document.getElementById("skill-draft-slug");
  const cmdPreview = document.getElementById("skill-draft-cmd-preview");
  const optBtn = document.getElementById("btn-optimize-skill-modal");
  if (!modal || !form || modal._wired) return;
  modal._wired = true;

  const closeModal = () => {
    modal.classList.add("hidden");
    setSkillModalInlineError("");
  };
  closeBtn?.addEventListener("click", closeModal);
  cancelBtn?.addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });

  form.addEventListener("input", syncSkillModalDirtyState);
  form.addEventListener("change", syncSkillModalDirtyState);

  slugInput?.addEventListener("input", () => {
    const norm = slugInput.value.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "custom-workflow";
    if (cmdPreview) cmdPreview.textContent = `/${norm}`;
  });

  const saveSkillDraft = async ({ closeOnSuccess = true } = {}) => {
    const saveBtn = document.getElementById("btn-confirm-save-skill");
    const name = document.getElementById("skill-draft-name")?.value.trim() || "";
    const slug = document.getElementById("skill-draft-slug")?.value.trim() || "";
    const scope = document.getElementById("skill-draft-scope")?.value || "global";
    const category = document.getElementById("skill-draft-category")?.value.trim() || "Workflow Skill";
    const description = document.getElementById("skill-draft-description")?.value.trim() || "";
    const tagsRaw = document.getElementById("skill-draft-tags")?.value || "";
    const tags = tagsRaw.split(",").map((s) => s.trim()).filter(Boolean);
    const skillMd = document.getElementById("skill-draft-md")?.value.trim() || "";
    const projPath = sanitizeSkillProjectPath(_skillModalState.projectPath || (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.get_activeProjectPath === "function" ? _officeSkillDistillationHooks.get_activeProjectPath() : globalThis.activeProjectPath) || "");

    setSkillModalInlineError("");

    if (scope === "project" && !projPath) {
      setSkillModalInlineError("Workspace project required: select an Active Project folder before saving to Workspace (.hugur/skills/).");
      return false;
    }
    if (saveBtn) saveBtn.disabled = true;
    try {
      const endpoint = _skillModalState.mode === "edit" ? "/api/skills/update" : "/api/skills/save_distilled";
      const res = await fetch(`${API_BASE}${endpoint}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id: _skillModalState.skillId || "",
          name,
          slug,
          scope,
          category,
          description,
          tags,
          skill_md: skillMd,
          project_path: projPath,
        }),
      });
      const d = await res.json();
      if (res.ok && d.success) {
        if (d.skill?.id) {
          _skillModalState.skillId = d.skill.id;
        }
        _skillModalState.initialSnapshot = getSkillModalFormSnapshot();
        syncSkillModalDirtyState();
        const badge = d.scan ? ` (${d.scan.trust_badge} ${d.scan.trust_score}/100)` : "";
        showToast(`Saved /${d.skill?.slug || slug}${badge}`, "success", "Workflow Skill Saved");
        if (_skillModalState.sourceBtn) {
          const sp = _skillModalState.sourceBtn.querySelector("span");
          if (sp) sp.textContent = "Saved Skill";
          _skillModalState.sourceBtn.disabled = true;
        }
        if (closeOnSuccess) {
          closeModal();
        }
        (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.invalidateSkillsCache === "function" ? _officeSkillDistillationHooks.invalidateSkillsCache() : globalThis.invalidateSkillsCache?.());
        return true;
      }
      if (isSkillSecurityRejection(d)) {
        const detail = d.scan?.findings?.length ? `\n\nFindings:\n- ${d.scan.findings.join("\n- ")}` : "";
        await showPaiAlert({
          title: "Skill Blocked by Trust Scanner",
          badge: "Security",
          badgeTone: "danger",
          message: (d.error || "Skill could not be saved.") + detail,
        });
      } else {
        setSkillModalInlineError(d.error || "Skill could not be saved.");
      }
      return false;
    } catch (err) {
      setSkillModalInlineError(`Save failed: ${err.message}`);
      showToast(`Save failed: ${err.message}`, "error");
      return false;
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  };

  optBtn?.addEventListener("click", async () => {
    const sid = _skillModalState.skillId;
    if (!sid || _skillModalState.isLoading) return;
    if (isSkillModalDirty()) {
      const choice = await showPaiConfirm({
        title: "Unsaved Skill Changes",
        badge: "Unsaved Edits",
        badgeTone: "warn",
        message: "AutoResearch Optimize runs on the saved copy of this skill and reloads the editor. Save your changes first, or discard them to optimize the saved copy?",
        safety: "Cancel leaves all unsaved edits intact in the editor.",
        confirmText: "Save & Optimize",
        confirmResult: "save",
        secondaryText: "Discard & Optimize",
        secondaryResult: "discard",
        secondaryDanger: true,
        cancelText: "Cancel",
        cancelResult: false,
      });
      if (!choice || choice === "cancel") {
        return;
      }
      if (choice === "save") {
        const saved = await saveSkillDraft({ closeOnSuccess: false });
        if (!saved) return;
      }
    }
    const activeSid = _skillModalState.skillId || sid;
    optBtn.disabled = true;
    const origText = optBtn.textContent;
    optBtn.textContent = "Optimizing...";
    try {
      const res = await fetch(`${API_BASE}/api/skills/optimize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          skill_id: activeSid,
          project_path: sanitizeSkillProjectPath(_skillModalState.projectPath || (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.get_activeProjectPath === "function" ? _officeSkillDistillationHooks.get_activeProjectPath() : globalThis.activeProjectPath) || ""),
          max_rounds: 2,
        }),
      });
      const d = await res.json();
      if (res.ok && d.success) {
        const msg = d.improved
          ? `Baseline ${Math.round((d.baseline_score || 0) * 100)}% -> Improved ${Math.round((d.final_score || 0) * 100)}%`
          : `Score stayed at ${Math.round((d.baseline_score || 0) * 100)}% (verified against PluginScanner).`;
        showToast(msg, d.improved ? "success" : "info", "AutoResearch Optimize");
        await openSkillDistillModal({ mode: "edit", skill_id: activeSid, project_path: _skillModalState.projectPath });
        (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.invalidateSkillsCache === "function" ? _officeSkillDistillationHooks.invalidateSkillsCache() : globalThis.invalidateSkillsCache?.());
      } else {
        showToast(d.error || "Optimization failed", "error");
      }
    } catch (err) {
      showToast(`Optimize error: ${err.message}`, "error");
    } finally {
      optBtn.disabled = false;
      optBtn.textContent = origText;
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveSkillDraft({ closeOnSuccess: true });
  });
}

export async function openSkillDistillModal(opts = {}) {
  initSkillDistillModal();
  const modal = document.getElementById("skill-distill-modal");
  if (!modal) return;
  const titleEl = document.getElementById("skill-distill-modal-title");
  const loadingEl = document.getElementById("skill-draft-loading");
  const scanBadge = document.getElementById("skill-draft-scan-badge");
  const nameInp = document.getElementById("skill-draft-name");
  const slugInp = document.getElementById("skill-draft-slug");
  const cmdPreview = document.getElementById("skill-draft-cmd-preview");
  const scopeSel = document.getElementById("skill-draft-scope");
  const catInp = document.getElementById("skill-draft-category");
  const descInp = document.getElementById("skill-draft-description");
  const tagsInp = document.getElementById("skill-draft-tags");
  const mdArea = document.getElementById("skill-draft-md");
  const l3Wrap = document.getElementById("skill-draft-l3-wrap");
  const l3List = document.getElementById("skill-draft-l3-list");
  const optBtn = document.getElementById("btn-optimize-skill-modal");
  const optHint = document.getElementById("skill-optimize-hint");

  const projPath = sanitizeSkillProjectPath(opts.project_path || (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.get_activeProjectPath === "function" ? _officeSkillDistillationHooks.get_activeProjectPath() : globalThis.activeProjectPath) || "");
  const isEdit = opts.mode === "edit" && opts.skill_id;
  _skillModalState = {
    mode: isEdit ? "edit" : "distill",
    skillId: opts.skill_id || "",
    projectPath: projPath,
    sourceBtn: opts.sourceBtn || null,
    initialSnapshot: null,
    isLoading: true,
  };
  setSkillModalInlineError("");
  syncSkillModalDirtyState();

  if (scopeSel) {
    const projOpt = scopeSel.querySelector('option[value="project"]');
    if (projOpt) {
      projOpt.disabled = !projPath;
      projOpt.textContent = projPath ? "Workspace Repo (.hugur/skills/)" : "Workspace Repo (Select Project First)";
    }
    scopeSel.value = projPath && opts.scope === "project" ? "project" : "global";
  }

  if (titleEl) titleEl.textContent = isEdit ? "Inspect & Edit Workflow Skill (SKILL.md)" : "Save Workflow Skill (Draft Review)";
  if (optBtn) optBtn.classList.toggle("hidden", !isEdit);
  if (optHint) optHint.classList.toggle("hidden", !isEdit);
  if (l3Wrap) l3Wrap.classList.add("hidden");
  if (scanBadge) {
    scanBadge.className = "mcp-policy-pill readonly";
    scanBadge.textContent = isEdit ? "LOADING..." : "DISTILLING...";
  }
  if (loadingEl) loadingEl.classList.remove("hidden");
  modal.classList.remove("hidden");

  try {
    let payloadSkill = null;
    let scanInfo = null;
    if (isEdit) {
      const res = await fetch(`${API_BASE}/api/skills/read?id=${encodeURIComponent(opts.skill_id)}&project_path=${encodeURIComponent(projPath)}`);
      const d = await res.json();
      if (!d.success || !d.skill) {
        showToast(d.error || "Could not load SKILL.md", "error");
        modal.classList.add("hidden");
        return;
      }
      payloadSkill = d.skill;
      scanInfo = { trust_badge: d.skill.trust_badge || "REVIEW", trust_score: d.skill.trust_score || 0 };
      if (Array.isArray(d.skill.level3_files) && d.skill.level3_files.length > 0 && l3Wrap && l3List) {
        l3List.textContent = d.skill.level3_files.join(", ");
        l3Wrap.classList.remove("hidden");
      }
    } else {
      const res = await fetch(`${API_BASE}/api/skills/preview_distill`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt: opts.prompt || "",
          response: opts.response || "",
          history: opts.history || null,
          session_id: opts.session_id || "",
          task_id: opts.task_id || "",
          project_path: projPath,
          scope: projPath ? "project" : "global",
        }),
      });
      const d = await res.json();
      if (!d.success || !d.draft) {
        showToast(d.error || "Could not distill workflow skill.", "warning");
        modal.classList.add("hidden");
        return;
      }
      payloadSkill = d.draft;
      scanInfo = d.scan;
      _skillModalState.skillId = d.draft.id || "";
    }

    if (nameInp) nameInp.value = payloadSkill.name || "";
    const slugVal = payloadSkill.slug || "custom-workflow";
    if (slugInp) slugInp.value = slugVal;
    if (cmdPreview) cmdPreview.textContent = `/${slugVal}`;
    if (scopeSel && payloadSkill.scope) {
      scopeSel.value = (payloadSkill.scope === "project" && projPath) ? "project" : "global";
    }
    if (catInp) catInp.value = payloadSkill.category || "Workflow Skill";
    if (descInp) descInp.value = payloadSkill.description || "";
    if (tagsInp) tagsInp.value = Array.isArray(payloadSkill.tags) ? payloadSkill.tags.join(", ") : "";
    if (mdArea) mdArea.value = payloadSkill.skill_md || "";
    if (scanBadge && scanInfo) {
      const cls = scanInfo.trust_badge === "BLOCKED" ? "lockdown" : (scanInfo.trust_badge === "REVIEW" ? "vault" : "live");
      scanBadge.className = `mcp-policy-pill ${cls}`;
      scanBadge.textContent = `${scanInfo.trust_badge || "VERIFIED"} ${Number(scanInfo.trust_score || 95)}/100`;
    }
    _skillModalState.initialSnapshot = getSkillModalFormSnapshot();
  } catch (err) {
    showToast(`Skill preview failed: ${err.message}`, "error");
    modal.classList.add("hidden");
  } finally {
    _skillModalState.isLoading = false;
    syncSkillModalDirtyState();
    if (loadingEl) loadingEl.classList.add("hidden");
  }
}

export function renderSkillsList(skills) {
  if (!skillsCatalogGrid) return;
  skillsCatalogGrid.innerHTML = "";
  const ribbonSkills = document.getElementById("ribbon-skills-count");
  if (ribbonSkills) {
    const activeCount = skills.filter((s) => s.enabled).length;
    ribbonSkills.textContent = `${activeCount} Active`;
  }
  const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
  skills.forEach((skill) => {
    const card = document.createElement("div");
    card.className = `skill-card ${skill.enabled ? "active" : ""}`;

    const iconSvg = (typeof skill.icon === "string" && Object.prototype.hasOwnProperty.call(SVG_ICONS, skill.icon))
      ? SVG_ICONS[skill.icon]
      : (SVG_ICONS.zap || SVG_ICONS.shield);
    const isCore = ["internet", "factcheck", "ai_team", "project_workspace", "image_gen", "antigravity", "router"].includes(skill.id);
    const isCustom = !isCore;
    const deleteBtnHtml = isCustom ? renderAccessibleIconButtonHtml({
      label: `Delete plugin ${skill.name || skill.id || ""}`.trim(),
      title: "Delete plugin",
      className: "btn btn-secondary btn-icon-only btn-sm btn-delete-plugin",
      attrs: { "data-id": skill.id },
      iconHtml: `<svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>`,
    }) : '';

    const trustScore = Number.isFinite(skill.trust_score) ? skill.trust_score : 100;
    const trustBadge = skill.trust_badge || "CORE";
    const trustClass = trustBadge === "BLOCKED" ? "lockdown" : (trustBadge === "REVIEW" ? "vault" : "live");
    const isAutoLearned = !!(skill.auto_learned || String(skill.id || "").startsWith("learned_"));
    const usageCount = Number.isFinite(skill.usage_count) ? skill.usage_count : 0;
    const slashCmd = skill.slash_command || (skill.slug ? `/${skill.slug}` : "");
    const scopePill = skill.scope === "project"
      ? `<span class="skill-scope-pill project">${escapeHtml(skill.workspace_source || ".hugur/skills")}</span>`
      : (isCustom ? `<span class="skill-scope-pill">GLOBAL</span>` : "");
    const learnedTagHtml = isAutoLearned
      ? `<span class="skill-usage-badge">LEARNED${usageCount > 0 ? ` • ${usageCount}x` : ""}</span>`
      : (String(skill.id || "").startsWith("agency_") ? `<span class="skill-usage-badge agency">AGENCY</span>` : "");
    const customActionsHtml = isCustom ? `
      <div class="skill-card-actions">
        ${slashCmd ? `<button type="button" class="btn btn-primary btn-xs btn-use-skill-chat" data-cmd="${escapeHtml(slashCmd)}">Use ${escapeHtml(slashCmd)}</button>` : ""}
        <button type="button" class="btn btn-secondary btn-xs btn-edit-skill-md" data-id="${escapeHtml(skill.id)}">Inspect / Edit SKILL.md</button>
        <button type="button" class="btn btn-secondary btn-xs btn-optimize-skill-card" data-id="${escapeHtml(skill.id)}">Optimize</button>
      </div>
    ` : "";
    card.innerHTML = `
      <div class="skill-header">
        <div class="skill-identity">
          <div class="skill-icon-wrap">${iconSvg}</div>
          <div class="skill-title-group">
            <span class="skill-name">${escapeHtml(skill.name)}</span>
            <span class="skill-cat">${escapeHtml(skill.category)}</span>
          </div>
        </div>
        <div class="flex-center-gap">
          <label class="switch">
            <input type="checkbox" class="skill-toggle-input" data-id="${escapeHtml(skill.id)}" ${skill.enabled ? "checked" : ""} />
            <span class="slider"></span>
          </label>
          ${deleteBtnHtml}
        </div>
      </div>
      <div class="skill-desc">${escapeHtml(skill.description)}</div>
      ${customActionsHtml}
      <div class="skill-footer">
        <span class="skill-status-tag ${skill.enabled ? "enabled" : "disabled"}">${skill.enabled ? "ACTIVE" : "INACTIVE"}</span>
        ${scopePill}
        ${learnedTagHtml}
        <span class="mcp-policy-pill ${trustClass}">${escapeHtml(trustBadge)} ${trustScore}/100</span>
      </div>
    `;

    card.querySelector(".btn-use-skill-chat")?.addEventListener("click", (ev) => {
      const cmd = ev.currentTarget.getAttribute("data-cmd") || "";
      switchTab("chat");
      if (chatInput && cmd) {
        chatInput.value = `${cmd} `;
        chatInput.focus();
        chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
      }
      showToast(`Inserted ${cmd} in Chat. Describe your target task to run this skill.`, "info");
    });

    card.querySelector(".btn-edit-skill-md")?.addEventListener("click", () => {
      const rawProjPath = (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.get_activeProjectPath === "function" ? _officeSkillDistillationHooks.get_activeProjectPath() : globalThis.activeProjectPath) || "";
      const safeProjPath = typeof sanitizeSkillProjectPath === "function" ? sanitizeSkillProjectPath(rawProjPath) : rawProjPath;
      openSkillDistillModal({ mode: "edit", skill_id: skill.id, project_path: safeProjPath });
    });

    card.querySelector(".btn-optimize-skill-card")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      btn.textContent = "Optimizing...";
      try {
        const rawProjPath = (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.get_activeProjectPath === "function" ? _officeSkillDistillationHooks.get_activeProjectPath() : globalThis.activeProjectPath) || "";
        const safeProjPath = typeof sanitizeSkillProjectPath === "function" ? sanitizeSkillProjectPath(rawProjPath) : rawProjPath;
        const res = await fetch(`${API_BASE}/api/skills/optimize`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ skill_id: skill.id, project_path: safeProjPath, max_rounds: 2 }),
        });
        const d = await res.json();
        if (d.success) {
          showToast(
            d.improved
              ? `Improved "${skill.name}": ${Math.round((d.baseline_score || 0) * 100)}% -> ${Math.round((d.final_score || 0) * 100)}%`
              : `"${skill.name}" verified at ${Math.round((d.baseline_score || 0) * 100)}%`,
            d.improved ? "success" : "info",
            "AutoResearch Complete"
          );
          (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.invalidateSkillsCache === "function" ? _officeSkillDistillationHooks.invalidateSkillsCache() : globalThis.invalidateSkillsCache?.());
        } else {
          showToast(d.error || "Optimization failed", "error");
        }
      } catch (err) {
        showToast(`Optimize failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Optimize";
      }
    });

    const toggle = card.querySelector(".skill-toggle-input");
    toggle.addEventListener("change", async (e) => {
      const val = e.target.checked;
      if (skill.id === "internet") {
        if (val) {
          e.target.checked = false;
          openOnlineConsentModal("internet");
          return;
        }
        await applyInternetState(false);
        if (isInternetOnline()) {
          e.target.checked = true;
        }
        return;
      }
      if (skill.id === "factcheck") {
        if (val) {
          e.target.checked = false;
          openOnlineConsentModal(isInternetOnline() ? "factcheck" : "factcheck_and_internet");
          return;
        }
        const ok = await applyFactcheckState(false);
        if (!ok) {
          e.target.checked = true;
        }
        return;
      }
      try {
        const res = await fetch(`${API_BASE}/api/skills/toggle`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ skill: skill.id, enabled: val }),
        });
        const d = await res.json();
        if (res.ok && d.success) {
          showToast(`Skill "${skill.name}" ${val ? "activated" : "deactivated"}`, "info", "Skill Updated");
          if (skill.id === "internet") {
            if (toggleInternet) toggleInternet.checked = val;
            updateInternetUIState(val, null, val ? Boolean(toggleFactcheck && toggleFactcheck.checked) : false);
          }
          if (skill.id === "factcheck") {
            if (toggleFactcheck) toggleFactcheck.checked = val;
            updateComposerPrivacyBar(Boolean(toggleInternet && toggleInternet.checked), val);
          }
          (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.syncChatOptionsUI === "function" ? _officeSkillDistillationHooks.syncChatOptionsUI() : globalThis.syncChatOptionsUI?.());
          (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.invalidateSkillsCache === "function" ? _officeSkillDistillationHooks.invalidateSkillsCache() : globalThis.invalidateSkillsCache?.());
        } else {
          e.target.checked = !val;
          showToast(d.error || `Failed to toggle skill "${skill.name}"`, "warning", "Skill Toggle Blocked");
        }
      } catch (err) {
        e.target.checked = !val;
        showToast(`Failed to toggle skill: ${err.message}`, "error");
      }
    });

    const delBtn = card.querySelector(".btn-delete-plugin");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await showPaiConfirm({
          title: "Delete Custom Plugin",
          badge: "Plugin",
          badgeTone: "danger",
          message: `Delete custom plugin "${skill.name}"?`,
          confirmText: "Delete",
          cancelText: "Cancel",
          danger: true,
        });
        if (!ok) return;
        try {
          const rawProjPath = (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.get_activeProjectPath === "function" ? _officeSkillDistillationHooks.get_activeProjectPath() : globalThis.activeProjectPath) || "";
          const safeProjPath = typeof sanitizeSkillProjectPath === "function" ? sanitizeSkillProjectPath(rawProjPath) : rawProjPath;
          const res = await fetch(`${API_BASE}/api/plugins/delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: skill.id, project_path: safeProjPath }),
          });
          const d = await res.json();
          if (res.ok && d.success) {
            showToast(`Deleted plugin "${skill.name}"`, "success");
            (typeof _officeSkillDistillationHooks !== "undefined" && typeof _officeSkillDistillationHooks.invalidateSkillsCache === "function" ? _officeSkillDistillationHooks.invalidateSkillsCache() : globalThis.invalidateSkillsCache?.());
          } else {
            showToast(d.error || `Failed to delete plugin "${skill.name}"`, "error", "Delete Failed");
          }
        } catch (err) {
          showToast(`Failed to delete plugin: ${err.message}`, "error");
        }
      });
    }

    if (frag) {
      frag.appendChild(card);
    } else {
      skillsCatalogGrid.appendChild(card);
    }
  });
  if (frag) skillsCatalogGrid.appendChild(frag);
}
