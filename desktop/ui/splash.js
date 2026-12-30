(function () {
  "use strict";

  const logoEl = document.getElementById("splash-logo");
  if (logoEl) {
    logoEl.addEventListener("error", () => {
      logoEl.style.display = "none";
    });
    if (logoEl.complete && logoEl.naturalWidth === 0) {
      logoEl.style.display = "none";
    }
  }

  const labelEl = document.getElementById("splash-stage-label");
  const trackEl = document.getElementById("splash-progress-track");
  const fillEl = document.getElementById("splash-progress-fill");
  const pctEl = document.getElementById("splash-pct");
  let pct = 18;
  const updateBar = (stage, nextPct) => {
    if (stage && labelEl) labelEl.textContent = stage;
    if (typeof nextPct === "number" && !Number.isNaN(nextPct)) {
      pct = Math.max(pct, Math.min(100, Math.round(nextPct)));
      if (fillEl) fillEl.style.width = pct + "%";
      if (pctEl) pctEl.textContent = pct + "%";
      if (trackEl) {
        trackEl.setAttribute("aria-valuenow", String(pct));
        const curStage = (stage || (labelEl && labelEl.textContent) || "").trim();
        trackEl.setAttribute("aria-valuetext", curStage ? `${pct}% — ${curStage}` : `${pct}%`);
      }
    }
  };

  // Smooth fallback progression while waiting for backend resource events
  const stages = [
    [32, "Connecting to local HUGUR bridge server..."],
    [52, "Scanning local AI models & storage roots..."],
    [70, "Loading Agent & ECC skill catalogs..."],
    [86, "Checking hardware, Ollama & MCP servers..."],
  ];
  let idx = 0;
  setInterval(() => {
    if (idx < stages.length && pct < stages[idx][0]) {
      updateBar(stages[idx][1], stages[idx][0]);
      idx++;
    }
  }, 650);

  try {
    const unlistenPromise = window.__TAURI__?.event?.listen?.("hugur-startup-progress", (ev) => {
      const payload = (ev && ev.payload) || {};
      updateBar(payload.stage || "", payload.percent);
    });
    if (unlistenPromise && typeof unlistenPromise.catch === "function") {
      unlistenPromise.catch(() => {});
    }
  } catch { /* ignore */ }
})();
