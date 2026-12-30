(function () {
  "use strict";
  try {
    var mode = localStorage.getItem("pai_color_mode") || "dark";
    var effective = mode === "auto"
      ? (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark")
      : (mode === "light" ? "light" : "dark");
    document.documentElement.setAttribute("data-theme", effective);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", effective === "light" ? "#ffffff" : "#000000");
  } catch { /* ignore */ }
})();
