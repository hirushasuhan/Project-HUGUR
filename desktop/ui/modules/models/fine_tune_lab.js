// HUGUR Studio ES Module: models/fine_tune_lab.js
import { isLabEnabled, showToast } from "../client/lifecycle.js";
import { escapeHtml } from "../settings/updater_controller.js";
import { API_BASE, registerUiActionHandlers } from "../state/store.js";
import { showPaiConfirm } from "../ui/modals.js";

// 5b. Local Fine-Tuning Studio (Unsloth 4-bit QLoRA + Secret-Scrubbed ShareGPT + Colab/Modelfile Export)
let lastFtDatasetPath = "";
let lastFtScriptPath = "";

export function setupFineTuneLab() {
  const recipeSel = document.getElementById("ft-recipe-select");
  const outNameInp = document.getElementById("ft-output-name");
  const badgeEl = document.getElementById("ft-readiness-badge");
  const statusBox = document.getElementById("ft-status-box");
  const btnDataset = document.getElementById("btn-ft-build-dataset");
  const btnGen = document.getElementById("btn-ft-generate");
  const btnRun = document.getElementById("btn-ft-run-local");
  if (!recipeSel || !statusBox) return;

  async function refreshFtStatus() {
    try {
      const rId = encodeURIComponent(recipeSel.value || "gemma3-270m");
      const res = await fetch(`${API_BASE}/api/finetune/status?recipe=${rId}`);
      const d = await res.json();
      if (d && d.success) {
        if (badgeEl) {
          badgeEl.textContent = d.mode === "local_gpu_ready"
            ? `GPU Ready (${d.vram_gb} GB VRAM)`
            : (d.has_cuda_gpu ? `${d.gpu_name} (${d.vram_gb} GB)` : "Colab Export Ready (No CUDA)");
          badgeEl.className = `mcp-policy-pill ${d.mode === "local_gpu_ready" ? "live" : "readonly"}`;
        }
        if (btnRun) {
          btnRun.classList.toggle("hidden", !d.isolated_venv_ready);
        }
        statusBox.textContent = d.note || "Ready to export dataset or script.";
      }
    } catch { /* ignore */ }
  }

  recipeSel.addEventListener("change", refreshFtStatus);
  registerUiActionHandlers({ _refreshFineTuneStatus: refreshFtStatus });
  if (isLabEnabled("finetune")) {
    refreshFtStatus();
  }

  btnDataset?.addEventListener("click", async () => {
    btnDataset.disabled = true;
    try {
      const res = await fetch(`${API_BASE}/api/finetune/build_splits`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_examples: 400 }),
      });
      const d = await res.json();
      if (d && d.success) {
        lastFtDatasetPath = d.dataset_path || "";
        const cnts = d.counts || {};
        statusBox.innerHTML = `<strong>Group-Safe Splits Ready:</strong> Train=<strong>${Number(cnts.train || 0)}</strong>, Dev=<strong>${Number(cnts.dev || 0)}</strong>, Holdout=<strong>${Number(cnts.holdout || 0)}</strong> &bull; Zero group leakage: <code>${d.zero_group_overlap ? "yes" : "check"}</code> (Skipped: ${Number(d.skipped_count || 0)}).`;
        showToast(`Built group-safe splits (${d.kept_examples} examples)`, "success");
      } else {
        showToast(d.error || "Failed to build dataset", "error");
      }
    } catch (err) {
      showToast(`Dataset build failed: ${err.message}`, "error");
    } finally {
      btnDataset.disabled = false;
    }
  });

  btnGen?.addEventListener("click", async () => {
    btnGen.disabled = true;
    const grpoChk = document.getElementById("ft-enable-grpo");
    try {
      const res = await fetch(`${API_BASE}/api/finetune/generate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          recipe_id: recipeSel.value || "gemma3-270m",
          dataset_path: lastFtDatasetPath,
          output_name: (outNameInp?.value || "hugur-custom-lora").trim(),
          enable_grpo_stage: !!(grpoChk && grpoChk.checked),
        }),
      });
      const d = await res.json();
      if (d && d.success) {
        lastFtScriptPath = d.script_path || "";
        const famKey = (d.family_spec && d.family_spec.key) || "qwen3";
        const grpoLine = d.grpo_script_path ? `<div>&bull; Stage-2 GRPO Script: <code>${escapeHtml(d.grpo_script_path)}</code></div>` : "";
        statusBox.innerHTML = `
          <div><strong>Generated FamilySpec (${escapeHtml(famKey)}) Fine-Tune Artifacts:</strong></div>
          <div>&bull; QLoRA SFT Script: <code>${escapeHtml(d.script_path)}</code></div>
          ${grpoLine}
          <div>&bull; Colab Notebook: <code>${escapeHtml(d.notebook_path)}</code></div>
          <div>&bull; Ollama Command: <code>${escapeHtml(d.ollama_import_cmd)}</code></div>
        `;
        showToast(`Generated scripts, Colab .ipynb & Modelfile for ${d.output_name}`, "success");
      } else {
        showToast(d.error || "Failed to generate artifacts", "error");
      }
    } catch (err) {
      showToast(`Generate error: ${err.message}`, "error");
    } finally {
      btnGen.disabled = false;
    }
  });

  btnRun?.addEventListener("click", async () => {
    if (!lastFtScriptPath) {
      showToast("Generate QLoRA artifacts first (Step 2).", "warning");
      return;
    }
    const ok = await showPaiConfirm({
      title: "Launch Local 4-bit QLoRA Training",
      badge: "Fine-Tune Lab",
      badgeTone: "warn",
      message: "Start local fine-tuning inside the isolated local app data environment?",
      safety: "Executes only the curated, generated script in isolated venv with local GPU headroom.",
      confirmText: "Approve & Train",
      cancelText: "Cancel",
    });
    if (!ok) return;
    try {
      const res = await fetch(`${API_BASE}/api/finetune/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ script_path: lastFtScriptPath, confirm: true }),
      });
      const d = await res.json();
      if (d && d.success) {
        showToast(d.message || "Local training started!", "success");
      } else {
        showToast(d.error || "Could not launch local training", "error");
      }
    } catch (err) {
      showToast(`Launch error: ${err.message}`, "error");
    }
  });
}
