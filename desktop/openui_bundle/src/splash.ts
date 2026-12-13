/**
 * Bundled ES module entrypoint for HUGUR Studio splash screen (`desktop/ui/splash.html`).
 * Replaces inline `<script>` and inline `onerror` handlers so strict CSP (`script-src 'self'`)
 * and `withGlobalTauri: false` are enforced on the splash window.
 */
import { listenTauriEvent } from "./tauriBridge";

interface StartupProgressPayload {
  stage?: string;
  percent?: number;
}

function initSplash(): void {
  const logoImg = document.getElementById("splash-logo-img") as HTMLImageElement | null;
  if (logoImg) {
    logoImg.addEventListener("error", () => {
      logoImg.style.display = "none";
    });
  }

  const labelEl = document.getElementById("splash-stage-label");
  const fillEl = document.getElementById("splash-progress-fill");
  const pctEl = document.getElementById("splash-pct");
  let pct = 18;

  const updateBar = (stage: string, nextPct?: number) => {
    if (stage && labelEl) {
      labelEl.textContent = stage;
    }
    if (typeof nextPct === "number" && !Number.isNaN(nextPct)) {
      pct = Math.max(pct, Math.min(100, Math.round(nextPct)));
      if (fillEl) {
        fillEl.style.width = `${pct}%`;
      }
      if (pctEl) {
        pctEl.textContent = `${pct}%`;
      }
    }
  };

  // Smooth fallback progression while waiting for backend resource events
  const stages: Array<[number, string]> = [
    [32, "Connecting to local HUGUR bridge server..."],
    [52, "Scanning local AI models & storage roots..."],
    [70, "Loading Agent & ECC skill catalogs..."],
    [86, "Checking hardware, Ollama & MCP servers..."],
  ];
  let idx = 0;
  window.setInterval(() => {
    if (idx < stages.length && pct < stages[idx][0]) {
      updateBar(stages[idx][1], stages[idx][0]);
      idx += 1;
    }
  }, 650);

  void listenTauriEvent<StartupProgressPayload>("hugur-startup-progress", (payload) => {
    const data = payload || {};
    updateBar(data.stage || "", data.percent);
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initSplash);
} else {
  initSplash();
}
