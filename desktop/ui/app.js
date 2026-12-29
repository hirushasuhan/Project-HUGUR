/**
 * HUGUR Studio UI Compatibility Entrypoint.
 *
 * The monolithic 55,394-line app.js has been decomposed into browser-native ES
 * modules under `desktop/ui/modules/` and is loaded directly by
 * `desktop/ui/index.html` via `<script type="module" src="modules/main.js">`.
 *
 * This tiny stub remains only for legacy external references that still load
 * `/app.js` directly.
 */
if (typeof window !== "undefined" && !window.__HUGUR_MODULES_LOADED__) {
  window.__HUGUR_MODULES_LOADED__ = true;
  import("./modules/main.js").catch((err) => {
    console.error("[HUGUR] Failed to load ES module entrypoint:", err);
  });
}
