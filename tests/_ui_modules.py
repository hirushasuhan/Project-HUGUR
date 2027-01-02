"""Shared helper for reading modularized UI ES modules under desktop/ui/modules/."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_MODULES_DIR = REPO_ROOT / "desktop" / "ui" / "modules"

_EXPORT_PREFIX_RE = re.compile(
    r"^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)",
    re.MULTILINE,
)
_IMPORT_STMT_RE = re.compile(
    r'^import\s+(?:[\s\S]*?\s+from\s+)?["\'][^"\']+["\'];\s*$',
    re.MULTILINE,
)
_EXPORT_BLOCK_RE = re.compile(
    r"^export\s*\{[\s\S]*?\}(?:\s*from\s*[\"'][^\"']+[\"'])?;\s*$",
    re.MULTILINE,
)
_COMPAT_CALL_RE = re.compile(
    r"^(?:registerCompatGlobals|defineGlobalState)\(.*\);\s*$",
    re.MULTILINE,
)


def _ordered_module_paths() -> list[Path]:
    main_js = (UI_MODULES_DIR / "main.js").read_text(encoding="utf-8")
    ordered: list[Path] = []
    seen: set[str] = set()

    def _add(rel: str) -> None:
        if rel == "compat/globals.js" or rel in seen:
            return
        cand = UI_MODULES_DIR / rel
        if cand.is_file():
            seen.add(rel)
            ordered.append(cand)

    for match in re.finditer(
        r'import\s+(?:[\s\S]*?\s+from\s+)?["\']\.\/([^"\']+\.js)["\'];',
        main_js,
    ):
        _add(match.group(1))
    for match in re.finditer(r'"([a-z0-9_]+/[a-z0-9_]+\.js)"', main_js):
        _add(match.group(1))
    return ordered


def read_all_ui_modules_source(*, strip_esm_syntax: bool = True) -> str:
    """Return combined source of all domain ES modules in main.js load order."""
    parts: list[str] = []
    for path in _ordered_module_paths():
        text = path.read_text(encoding="utf-8")
        if strip_esm_syntax:
            text = _IMPORT_STMT_RE.sub("", text)
            text = _EXPORT_BLOCK_RE.sub("", text)
            text = _COMPAT_CALL_RE.sub("", text)
            text = _EXPORT_PREFIX_RE.sub("", text)
        parts.append(text)
    return "\n".join(parts)


def read_all_views_css_source() -> str:
    """Return combined CSS source of desktop/ui/styles/views.css and all views/*.css modules."""
    styles_dir = REPO_ROOT / "desktop" / "ui" / "styles"
    views_dir = styles_dir / "views"
    parts: list[str] = []
    views_manifest = styles_dir / "views.css"
    if views_manifest.is_file():
        parts.append(views_manifest.read_text(encoding="utf-8"))
    if views_dir.is_dir():
        for css_path in sorted(views_dir.glob("*.css")):
            parts.append(css_path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def read_all_components_css_source() -> str:
    """Return combined CSS source of all components*.css modules in cascade order."""
    styles_dir = REPO_ROOT / "desktop" / "ui" / "styles"
    ordered_names = (
        "components_popups.css",
        "components.css",
        "components_overlays.css",
        "components_dock_compare.css",
    )
    parts: list[str] = []
    seen: set[Path] = set()
    for name in ordered_names:
        cand = styles_dir / name
        if cand.is_file():
            parts.append(cand.read_text(encoding="utf-8"))
            seen.add(cand.resolve())
    for cand in sorted(styles_dir.glob("components*.css")):
        if cand.resolve() not in seen:
            parts.append(cand.read_text(encoding="utf-8"))
    return "\n".join(parts)


def read_all_layout_css_source() -> str:
    """Return combined CSS source of all layout*.css modules in cascade order."""
    styles_dir = REPO_ROOT / "desktop" / "ui" / "styles"
    ordered_names = ("layout.css", "layout_workspace.css")
    parts: list[str] = []
    seen: set[Path] = set()
    for name in ordered_names:
        cand = styles_dir / name
        if cand.is_file():
            parts.append(cand.read_text(encoding="utf-8"))
            seen.add(cand.resolve())
    for cand in sorted(styles_dir.glob("layout*.css")):
        if cand.resolve() not in seen:
            parts.append(cand.read_text(encoding="utf-8"))
    return "\n".join(parts)
