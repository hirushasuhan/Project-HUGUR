"""Shared helpers for reading modularized desktop UI & bridge sources in tests.

After decomposing ``desktop/ui/app.js`` into ``desktop/ui/modules/**/*.js``,
``desktop/ui/styles/views.css`` into ``desktop/ui/styles/views/*.css``, and
``desktop/bridge_server.py`` into ``desktop/bridge/**/*.py``, tests that inspect
or extract functions from desktop source text can call these helpers to read the
ordered modular sources consistently.
"""

from __future__ import annotations

import atexit
import re
import shutil
import tempfile
from pathlib import Path

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_IMPORT_LINE_RE = re.compile(r"^\s*import\s+[^;]+;\s*$", re.MULTILINE)
_EXPORT_PREFIX_RE = re.compile(
    r"^export\s+(?=(?:async\s+)?function\b|const\b|let\b|var\b|class\b)",
    re.MULTILINE,
)
_REEXPORT_LINE_RE = re.compile(
    r"^\s*export\s*\{[^}]*\}(?:\s*from\s*[\"'][^\"']+[\"'])?\s*;\s*$",
    re.MULTILINE,
)
_COMPAT_GLUE_RE = re.compile(
    r"^\s*(?:registerCompatGlobals|defineGlobalState)\([^\n]*\);\s*$",
    re.MULTILINE,
)
_MAIN_IMPORT_RE = re.compile(r'^\s*import\s+"\.\/([^"]+\.js)"\s*;', re.MULTILINE)
_CSS_IMPORT_RE = re.compile(r'@import\s+url\(["\']\.\/(views\/[^"\']+\.css)["\']\)\s*;')


def _strip_esm_for_eval(text: str) -> str:
    text = _IMPORT_LINE_RE.sub("", text)
    text = _REEXPORT_LINE_RE.sub("", text)
    text = _EXPORT_PREFIX_RE.sub("", text)
    text = _COMPAT_GLUE_RE.sub("", text)
    text = re.sub(
        r"(?<!function\s)\bonDomReady\(",
        'document.addEventListener("DOMContentLoaded", ',
        text,
    )
    return text


def list_desktop_ui_module_paths(repo_root: Path | None = None) -> list[Path]:
    """Return ordered ES module paths under desktop/ui/modules/."""
    root = repo_root or _DEFAULT_REPO_ROOT
    modules_dir = root / "desktop" / "ui" / "modules"
    main_js = modules_dir / "main.js"
    ordered: list[Path] = []
    seen: set[Path] = set()

    compat_globals = modules_dir / "compat" / "globals.js"
    if compat_globals.is_file():
        ordered.append(compat_globals)
        seen.add(compat_globals.resolve())

    if main_js.is_file():
        main_text = main_js.read_text(encoding="utf-8")
        for rel in _MAIN_IMPORT_RE.findall(main_text):
            p = (modules_dir / rel).resolve()
            if p.is_file() and p not in seen:
                ordered.append(p)
                seen.add(p)

    for p in sorted(modules_dir.rglob("*.js")):
        rp = p.resolve()
        if rp not in seen and p.name != "main.js":
            ordered.append(p)
            seen.add(rp)

    if main_js.is_file() and main_js.resolve() not in seen:
        ordered.append(main_js)

    return ordered


def read_desktop_ui_js(
    repo_root: Path | None = None,
    *,
    strip_esm_syntax: bool = True,
) -> str:
    """Read and concatenate all desktop/ui/modules/**/*.js files in load order."""
    chunks: list[str] = []
    for path in list_desktop_ui_module_paths(repo_root):
        text = path.read_text(encoding="utf-8")
        if strip_esm_syntax:
            text = _strip_esm_for_eval(text)
        chunks.append(text)
    return "\n".join(chunks)


def read_desktop_views_css(repo_root: Path | None = None) -> str:
    """Read and concatenate desktop/ui/styles/views/*.css in cascade manifest order."""
    root = repo_root or _DEFAULT_REPO_ROOT
    styles_dir = root / "desktop" / "ui" / "styles"
    manifest = styles_dir / "views.css"
    ordered: list[Path] = []
    seen: set[Path] = set()

    if manifest.is_file():
        manifest_text = manifest.read_text(encoding="utf-8")
        for rel in _CSS_IMPORT_RE.findall(manifest_text):
            p = (styles_dir / rel).resolve()
            if p.is_file() and p not in seen:
                ordered.append(p)
                seen.add(p)

    views_dir = styles_dir / "views"
    if views_dir.is_dir():
        for p in sorted(views_dir.glob("*.css")):
            rp = p.resolve()
            if rp not in seen:
                ordered.append(p)
                seen.add(rp)

    return "\n".join(p.read_text(encoding="utf-8") for p in ordered)


def read_desktop_components_css(repo_root: Path | None = None) -> str:
    """Read and concatenate desktop/ui/styles/components*.css in cascade order."""
    root = repo_root or _DEFAULT_REPO_ROOT
    styles_dir = root / "desktop" / "ui" / "styles"
    ordered: list[Path] = []
    seen: set[Path] = set()
    for name in (
        "components_popups.css",
        "components.css",
        "components_overlays.css",
        "components_dock_compare.css",
    ):
        cand = styles_dir / name
        if cand.is_file():
            ordered.append(cand)
            seen.add(cand.resolve())
    for cand in sorted(styles_dir.glob("components*.css")):
        if cand.resolve() not in seen:
            ordered.append(cand)
            seen.add(cand.resolve())
    return "\n".join(p.read_text(encoding="utf-8") for p in ordered)


def read_desktop_layout_css(repo_root: Path | None = None) -> str:
    """Read and concatenate desktop/ui/styles/layout*.css in cascade order."""
    root = repo_root or _DEFAULT_REPO_ROOT
    styles_dir = root / "desktop" / "ui" / "styles"
    ordered: list[Path] = []
    seen: set[Path] = set()
    for name in ("layout.css", "layout_workspace.css"):
        cand = styles_dir / name
        if cand.is_file():
            ordered.append(cand)
            seen.add(cand.resolve())
    for cand in sorted(styles_dir.glob("layout*.css")):
        if cand.resolve() not in seen:
            ordered.append(cand)
            seen.add(cand.resolve())
    return "\n".join(p.read_text(encoding="utf-8") for p in ordered)


def read_desktop_bridge_py(repo_root: Path | None = None) -> str:
    """Read and concatenate desktop/bridge_server.py and desktop/bridge/**/*.py."""
    root = repo_root or _DEFAULT_REPO_ROOT
    desktop_dir = root / "desktop"
    paths: list[Path] = []
    facade = desktop_dir / "bridge_server.py"
    if facade.is_file():
        paths.append(facade)
    bridge_dir = desktop_dir / "bridge"
    if bridge_dir.is_dir():
        for p in sorted(bridge_dir.rglob("*.py")):
            if "__pycache__" not in p.parts:
                paths.append(p)
    return "\n".join(p.read_text(encoding="utf-8") for p in paths)


_COMBINED_JS_CACHE: dict[Path, Path] = {}
_COMBINED_TEMP_DIRS: list[Path] = []


def _cleanup_temp_dirs() -> None:
    for d in _COMBINED_TEMP_DIRS:
        shutil.rmtree(d, ignore_errors=True)


atexit.register(_cleanup_temp_dirs)


def get_combined_ui_js_path(repo_root: Path | None = None) -> Path:
    """Write combined modular UI JS into a cached temp dir alongside sibling UI scripts."""
    root = (repo_root or _DEFAULT_REPO_ROOT).resolve()
    cached = _COMBINED_JS_CACHE.get(root)
    if cached is not None and cached.is_file():
        return cached

    tmp_dir = Path(tempfile.mkdtemp(prefix="hugur_ui_modules_"))
    _COMBINED_TEMP_DIRS.append(tmp_dir)
    ui_dir = root / "desktop" / "ui"
    for sibling in (
        "markdown_core.js",
        "markdown_worker.js",
        "openui_host.js",
        "mcp_app_host.js",
        "rich_render.js",
        "a11y_live.js",
        "sse_stream.js",
        "csp_sanitizer.js",
    ):
        src = ui_dir / sibling
        if src.is_file():
            shutil.copy2(src, tmp_dir / sibling)

    combined_path = tmp_dir / "app.js"
    combined_path.write_text(read_desktop_ui_js(root), encoding="utf-8")
    _COMBINED_JS_CACHE[root] = combined_path
    return combined_path
