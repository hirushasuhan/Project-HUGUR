"""Regression tests for reduced-motion CSS rules and Settings motion control.

Verifies WCAG 2.2 SC 2.2.2 (Pause, Stop, Hide), SC 2.3.3 (Animation from
Interactions), Technique C39, Technique G4, and Technique G186 across:
- desktop/ui/style.css
- desktop/ui/splash.html
- desktop/ui/index.html
- desktop/ui/app.js
- website/index.html
"""

from __future__ import annotations

import re
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

STYLE_CSS = REPO_ROOT / "desktop" / "ui" / "style.css"
STYLES_DIR = REPO_ROOT / "desktop" / "ui" / "styles"
SPLASH_HTML = REPO_ROOT / "desktop" / "ui" / "splash.html"
DESKTOP_INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
DESKTOP_APP_JS = get_combined_ui_js_path()
WEBSITE_INDEX_HTML = REPO_ROOT / "website" / "index.html"


def _read_desktop_css() -> str:
    """Return combined desktop CSS across style.css and modular styles/*.css."""
    parts = [STYLE_CSS.read_text(encoding="utf-8")]
    if STYLES_DIR.is_dir():
        for css_file in sorted(STYLES_DIR.rglob("*.css")):
            parts.append(css_file.read_text(encoding="utf-8"))
    return "\n".join(parts)


REDUCED_MOTION_MEDIA_RE = re.compile(
    r"@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{",
    re.IGNORECASE,
)
PULSE_DOT_ARIA_HIDDEN_RE = re.compile(
    r'<span\b[^>]*\bclass="[^"]*\bpulse-dot\b[^"]*"[^>]*\baria-hidden="true"[^>]*>'
    r'|<span\b[^>]*\baria-hidden="true"[^>]*\bclass="[^"]*\bpulse-dot\b[^"]*"[^>]*>',
    re.IGNORECASE,
)


def _extract_brace_block(text: str, open_brace_idx: int) -> str:
    """Return the balanced {...} substring starting at open_brace_idx."""
    depth = 0
    for idx in range(open_brace_idx, len(text)):
        ch = text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx : idx + 1]
    return ""


def _has_reduced_motion_media(text: str) -> bool:
    return bool(REDUCED_MOTION_MEDIA_RE.search(text))


def _has_aria_hidden_pulse_dot(html: str) -> bool:
    return bool(PULSE_DOT_ARIA_HIDDEN_RE.search(html))


class TestReducedMotionStylesheets(unittest.TestCase):
    """Verify @media (prefers-reduced-motion: reduce) and attribute overrides."""

    def test_desktop_style_css_reduced_motion_and_attribute_overrides(self):
        css = _read_desktop_css()
        matches = list(REDUCED_MOTION_MEDIA_RE.finditer(css))
        self.assertTrue(
            matches,
            "desktop/ui/style.css (and styles/*.css) missing @media (prefers-reduced-motion: reduce)",
        )
        media_block = "\n".join(_extract_brace_block(css, m.end() - 1) for m in matches)
        self.assertTrue(
            media_block.strip(),
            "Unbalanced @media (prefers-reduced-motion: reduce) block in desktop CSS",
        )

        required_selectors = [
            ".pulse-indicator",
            ".chat-generating-spinner::before",
            ".dot-flashing",
            ".dot-flashing::before",
            ".dot-flashing::after",
            ".spin",
            ".spinner-inline",
            ".spinner-small",
            ".conn-dot.testing",
            ".office-wire-active",
            ".office-desk-card.working",
            ".office-working-dots::after",
        ]
        for selector in required_selectors:
            self.assertIn(
                selector,
                media_block,
                f"Missing {selector} in @media reduced-motion block",
            )
            self.assertIn(
                f'html[data-reduced-motion="true"] {selector}',
                css,
                f'Missing html[data-reduced-motion="true"] override for {selector}',
            )

        self.assertIn("animation: none", media_block)
        self.assertIn("transition: none", media_block)
        self.assertIn("opacity: 1", media_block)
        self.assertIn("border-color: var(--accent-green)", media_block)
        self.assertIn('content: "..."', media_block)

        self.assertIn('html[data-reduced-motion="true"] *', css)

    def test_splash_html_reduced_motion_and_aria_hidden(self):
        html = SPLASH_HTML.read_text(encoding="utf-8")
        splash_css = html
        layout_css = STYLES_DIR / "layout.css"
        if 'href="styles/layout.css' in html and layout_css.is_file():
            splash_css = html + "\n" + layout_css.read_text(encoding="utf-8")
        match = REDUCED_MOTION_MEDIA_RE.search(splash_css)
        self.assertIsNotNone(
            match,
            "desktop/ui/splash.html (or linked styles/layout.css) missing @media (prefers-reduced-motion: reduce)",
        )
        media_block = _extract_brace_block(splash_css, match.end() - 1)
        self.assertIn(".pulse-dot", media_block)
        self.assertIn("animation: none", media_block)
        self.assertIn(".progress-fill", media_block)
        self.assertIn("transition: none", media_block)
        self.assertTrue(
            _has_aria_hidden_pulse_dot(html),
            'desktop/ui/splash.html .pulse-dot must include aria-hidden="true"',
        )

    def test_website_index_html_reduced_motion(self):
        html = WEBSITE_INDEX_HTML.read_text(encoding="utf-8")
        match = REDUCED_MOTION_MEDIA_RE.search(html)
        self.assertIsNotNone(
            match, "website/index.html missing @media (prefers-reduced-motion: reduce)"
        )
        media_block = _extract_brace_block(html, match.end() - 1)
        self.assertIn("body", media_block)
        self.assertIn(".btn", media_block)
        self.assertIn("transition: none", media_block)

    def test_negative_controls(self):
        self.assertFalse(_has_reduced_motion_media("body { transition: all 0.2s; }"))
        self.assertFalse(_has_aria_hidden_pulse_dot('<span class="pulse-dot"></span>'))


class TestSettingsMotionControl(unittest.TestCase):
    """Verify Settings Motion Preference UI control and app.js persistence."""

    def test_index_html_motion_preference_radio_group(self):
        html = DESKTOP_INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn("Motion Preference", html)
        for val in ("auto", "reduce", "full"):
            pattern = re.compile(
                rf'<input\b[^>]*name="setting-motion-mode"[^>]*value="{val}"',
                re.IGNORECASE,
            )
            self.assertIsNotNone(
                pattern.search(html),
                f"Missing setting-motion-mode radio option for value={val!r} in desktop/ui/index.html",
            )

    def test_app_js_motion_preference_wiring(self):
        js = read_desktop_ui_js()
        self.assertIn("function setMotionMode(", js)
        self.assertIn('"pai_reduced_motion"', js)
        self.assertIn('"data-reduced-motion"', js)
        self.assertIn('window.matchMedia("(prefers-reduced-motion: reduce)")', js)
        self.assertIn('input[name="setting-motion-mode"]', js)
        self.assertIn('localStorage.removeItem("pai_reduced_motion")', js)


if __name__ == "__main__":
    unittest.main()
