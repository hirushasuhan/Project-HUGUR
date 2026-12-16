(function () {
  "use strict";
  try {
    var mode = localStorage.getItem("pai_color_mode") || "dark";
    var eff =
      mode === "auto"
        ? window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
          ? "light"
          : "dark"
        : mode === "light"
          ? "light"
          : "dark";
    document.documentElement.setAttribute("data-theme", eff);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", eff === "light" ? "#ffffff" : "#000000");
    }
  } catch (_) {
    document.documentElement.setAttribute("data-theme", "dark");
  }
})();
