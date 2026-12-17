"""Focused visual/DOM regression tests for startup shell and dark/light theme states.

Covers PR #111 monochrome harmonization and B1 presentation-only CSP invariants across:
- desktop/ui/splash.html (monochrome startup shell, external splash.js, zero inline handlers)
- desktop/ui/index.html (initial data-theme="dark", CSS-variable #startup-resource-overlay)
- desktop/ui/style.css (dark/light --bg-surface-hover tokens, .learned-skill-pill,
  .vis-link, .mcp-tier-badge, .chat-interactive-dock / .cid-*)
- desktop/ui/openui_theme.css (dark/light HUGUR token binding and --radius-lg radii)
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

SPLASH_HTML = REPO_ROOT / "desktop" / "ui" / "splash.html"
INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
STYLE_CSS = REPO_ROOT / "desktop" / "ui" / "style.css"
OPENUI_THEME_CSS = REPO_ROOT / "desktop" / "ui" / "openui_theme.css"

FORBIDDEN_LEGACY_SPLASH_COLORS = (
    "#0f172a",
    "#070b14",
    "#04070d",
    "#38bdf8",
    "#22d3ee",
    "#06b6d4",
    "#818cf8",
    "rgba(56, 189, 248",
    "rgba(6, 182, 212",
    "rgba(59, 130, 246",
)

FORBIDDEN_LEGACY_DOCK_COLORS = (
    "#06b6d4",
    "#0284c7",
    "#22d3ee",
    "#60a5fa",
    "#1d4ed8",
    "rgba(6, 182, 212",
    "rgba(59, 130, 246",
)

INLINE_EVENT_HANDLER_RE = re.compile(r"\bon[a-z]+\s*=", re.IGNORECASE)
INLINE_SCRIPT_RE = re.compile(
    r"<script(?![^>]*\bsrc=)[^>]*>.*?</script>",
    re.IGNORECASE | re.DOTALL,
)
HTML_DARK_THEME_RE = re.compile(
    r'<html\b[^>]*\bdata-theme\s*=\s*["\']dark["\'][^>]*>',
    re.IGNORECASE,
)


def extract_css_rule_block(css: str, selector_anchor: str) -> str:
    """Return the first balanced {...} block following selector_anchor."""
    idx = css.find(selector_anchor)
    if idx == -1:
        return ""
    open_idx = css.find("{", idx)
    if open_idx == -1:
        return ""
    depth = 0
    for pos in range(open_idx, len(css)):
        ch = css[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return css[open_idx : pos + 1]
    return ""


def find_forbidden_tokens(text: str, forbidden: tuple[str, ...]) -> list[str]:
    """Return any forbidden palette substrings present (case-insensitive)."""
    lowered = text.lower()
    return [tok for tok in forbidden if tok.lower() in lowered]


def has_initial_dark_theme_attr(html: str) -> bool:
    """Return True if the root <html> element declares data-theme="dark"."""
    return bool(HTML_DARK_THEME_RE.search(html))


def has_inline_script_or_handler(html: str) -> bool:
    """Return True if HTML contains an inline <script> body or on*= handler."""
    return bool(INLINE_SCRIPT_RE.search(html) or INLINE_EVENT_HANDLER_RE.search(html))


class TestStartupShellMonochromeAndBoundary(unittest.TestCase):
    """Verify desktop/ui/splash.html monochrome palette and CSP DOM boundary."""

    def test_splash_html_monochrome_palette_and_dom_structure(self):
        html = SPLASH_HTML.read_text(encoding="utf-8")

        self.assertEqual(
            find_forbidden_tokens(html, FORBIDDEN_LEGACY_SPLASH_COLORS),
            [],
            "desktop/ui/splash.html must not contain legacy slate-navy/cyan/indigo colors",
        )

        body_rule = extract_css_rule_block(html, "html, body")
        self.assertIn("background: #000000;", body_rule)
        self.assertIn("color: #e5e5e5;", body_rule)

        shell_rule = extract_css_rule_block(html, ".splash-shell")
        self.assertIn("background: #000000;", shell_rule)
        self.assertIn("border: 1px solid #262626;", shell_rule)

        logo_rule = extract_css_rule_block(html, ".splash-logo-wrap")
        self.assertIn("background: #0a0a0a;", logo_rule)
        self.assertIn("box-shadow: none;", logo_rule)

        title_rule = extract_css_rule_block(html, ".splash-title")
        self.assertIn("color: #ffffff;", title_rule)

        subtitle_rule = extract_css_rule_block(html, ".splash-subtitle")
        self.assertIn("color: #737373;", subtitle_rule)

        progress_fill = extract_css_rule_block(html, ".progress-fill")
        self.assertIn("background: #ffffff;", progress_fill)
        self.assertIn("box-shadow: none;", progress_fill)

        pulse_dot = extract_css_rule_block(html, ".pulse-dot")
        self.assertIn("background: #ffffff;", pulse_dot)

        for required_id in (
            'id="splash-logo"',
            'id="splash-stage-text"',
            'id="splash-stage-label"',
            'id="splash-progress-fill"',
            'id="splash-pct"',
        ):
            self.assertIn(
                required_id, html, f"Missing required splash DOM node {required_id}"
            )

    def test_splash_html_csp_boundary_no_inline_scripts_or_handlers(self):
        html = SPLASH_HTML.read_text(encoding="utf-8")
        self.assertIn('<script src="splash.js"></script>', html)
        self.assertFalse(
            has_inline_script_or_handler(html),
            "desktop/ui/splash.html must not contain inline <script> blocks or on*= handlers",
        )


class TestIndexStartupOverlayAndThemeBootstrap(unittest.TestCase):
    """Verify desktop/ui/index.html initial dark theme and startup overlay tokens."""

    def test_index_html_initial_dark_theme_and_startup_overlay(self):
        html = INDEX_HTML.read_text(encoding="utf-8")

        self.assertTrue(
            has_initial_dark_theme_attr(html),
            'desktop/ui/index.html must declare data-theme="dark" on <html> for pre-JS theme match',
        )
        self.assertIn('<body class="dark-theme', html)

        overlay_start = html.find('id="startup-resource-overlay"')
        self.assertNotEqual(
            overlay_start,
            -1,
            "Missing #startup-resource-overlay in desktop/ui/index.html",
        )
        overlay_snippet = html[overlay_start : overlay_start + 700]

        self.assertIn("background:var(--bg-base, #000000);", overlay_snippet)
        self.assertIn("color:var(--text-primary, #ffffff);", overlay_snippet)
        self.assertIn("color:var(--text-muted, #a3a3a3);", overlay_snippet)
        self.assertEqual(
            find_forbidden_tokens(overlay_snippet, ("#070b14", "#e2e8f0", "#94a3b8")),
            [],
            "#startup-resource-overlay must not hardcode legacy dark slate hex colors",
        )
        self.assertFalse(
            has_inline_script_or_handler(overlay_snippet),
            "#startup-resource-overlay must not introduce inline scripts or event handlers",
        )


class TestDarkLightThemeTokensAndComponents(unittest.TestCase):
    """Verify desktop/ui/style.css and openui_theme.css dark/light monochrome states."""

    def test_style_css_dark_and_light_surface_hover_tokens(self):
        css = STYLE_CSS.read_text(encoding="utf-8")

        dark_block = extract_css_rule_block(
            css, ':root,\n:root[data-theme="dark"],\nbody.dark-theme'
        )
        if not dark_block:
            dark_block = extract_css_rule_block(css, "body.dark-theme {")
        self.assertIn("--bg-surface-hover: #121212;", dark_block)
        self.assertIn("--bg-base:", dark_block)
        self.assertIn("--text-primary:", dark_block)

        light_block = extract_css_rule_block(
            css, ':root[data-theme="light"],\nbody.light-theme'
        )
        if not light_block:
            light_block = extract_css_rule_block(css, "body.light-theme {")
        self.assertIn("--bg-surface-hover: #f5f5f5;", light_block)
        self.assertIn("--bg-base:", light_block)
        self.assertIn("--text-primary:", light_block)

    def test_style_css_monochrome_components_and_semantic_hitl_accents(self):
        css = STYLE_CSS.read_text(encoding="utf-8")

        skill_pill = extract_css_rule_block(css, ".learned-skill-pill,")
        self.assertIn("background: var(--bg-surface-hover);", skill_pill)
        self.assertNotIn("rgba(59, 130, 246", skill_pill)

        vis_link = extract_css_rule_block(css, ".vis-link {")
        self.assertIn("color: var(--text-primary);", vis_link)
        self.assertIn("text-decoration-color: var(--border-strong);", vis_link)
        self.assertNotIn("#38bdf8", vis_link.lower())

        mcp_verified = extract_css_rule_block(css, ".mcp-tier-badge.verified")
        self.assertIn("color: var(--text-primary);", mcp_verified)
        self.assertNotIn("#38bdf8", mcp_verified.lower())

        mcp_reference = extract_css_rule_block(css, ".mcp-tier-badge.reference")
        self.assertIn("color: var(--text-secondary);", mcp_reference)
        self.assertNotIn("#a855f7", mcp_reference.lower())

        mcp_official = extract_css_rule_block(css, ".mcp-tier-badge.official")
        self.assertIn("color: var(--accent-green);", mcp_official)

        mcp_native = extract_css_rule_block(css, ".mcp-tier-badge.native")
        self.assertIn("color: var(--accent-amber);", mcp_native)

        dock_start = css.find(".chat-interactive-dock {")
        self.assertNotEqual(
            dock_start, -1, "Missing .chat-interactive-dock rule in style.css"
        )
        dock_end = css.find(".cid-option-num {", dock_start)
        self.assertNotEqual(
            dock_end, -1, "Missing .cid-option-num anchor after .chat-interactive-dock"
        )
        dock_section = css[dock_start:dock_end]

        self.assertEqual(
            find_forbidden_tokens(dock_section, FORBIDDEN_LEGACY_DOCK_COLORS),
            [],
            ".chat-interactive-dock / .cid-* section must not contain legacy cyan/blue accents",
        )
        self.assertIn("border-left: 3px solid var(--text-primary);", dock_section)
        self.assertIn("body.light-theme .chat-interactive-dock", dock_section)
        self.assertIn("border-left-color: var(--accent-amber);", dock_section)
        self.assertIn("color: var(--accent-green);", dock_section)
        self.assertIn("color: var(--accent-red);", dock_section)

    def test_openui_theme_css_dark_and_light_token_binding(self):
        css = OPENUI_THEME_CSS.read_text(encoding="utf-8")

        dark_block = extract_css_rule_block(css, "body.dark-theme .hugur-openui-root")
        light_block = extract_css_rule_block(css, "body.light-theme .hugur-openui-root")

        for label, block in (("dark", dark_block), ("light", light_block)):
            self.assertTrue(
                block, f"Missing OpenUI {label} theme block in openui_theme.css"
            )
            for required_binding in (
                "--openui-background: var(--bg-base);",
                "--openui-text-neutral-primary: var(--text-primary);",
                "--openui-interactive-accent-default: var(--btn-primary-bg);",
                "--openui-text-success-primary: var(--accent-green);",
                "--openui-text-alert-primary: var(--accent-amber);",
                "--openui-text-danger-primary: var(--accent-red);",
            ):
                self.assertIn(
                    required_binding,
                    block,
                    f"OpenUI {label} theme block missing {required_binding}",
                )

        for selector in (
            ".hugur-openui-root .openui-card {",
            ".hugur-openui-root .openui-table-container {",
            ".hugur-openui-root .openui-form {",
        ):
            block = extract_css_rule_block(css, selector)
            self.assertIn(
                "border-radius: var(--radius-lg)",
                block,
                f"{selector} must use var(--radius-lg)",
            )


class TestStartupThemeNegativeControls(unittest.TestCase):
    """Negative controls verifying that regressions are caught fail-closed."""

    def test_negative_controls_detect_palette_and_boundary_regressions(self):
        self.assertEqual(
            find_forbidden_tokens(
                ".splash-subtitle { color: #38bdf8; }", FORBIDDEN_LEGACY_SPLASH_COLORS
            ),
            ["#38bdf8"],
        )
        self.assertEqual(
            find_forbidden_tokens(
                ".cid-badge { color: #0284c7; }", FORBIDDEN_LEGACY_DOCK_COLORS
            ),
            ["#0284c7"],
        )
        self.assertFalse(
            has_initial_dark_theme_attr(
                '<!DOCTYPE html><html lang="en"><body></body></html>'
            )
        )
        self.assertTrue(
            has_inline_script_or_handler('<img src="x" onerror="alert(1)">')
        )
        self.assertTrue(
            has_inline_script_or_handler("<script>window.__TAURI__ = 1;</script>")
        )
        self.assertFalse(
            has_inline_script_or_handler('<script src="splash.js"></script>')
        )


if __name__ == "__main__":
    unittest.main()
