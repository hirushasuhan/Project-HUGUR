"""Regression tests for shared keyboard focus tokens and 24px compact controls.

Verifies WCAG 2.2 SC 2.4.7 (Focus Visible), Technique C40 (two-color focus
indicator), Windows High Contrast Mode (forced-colors: active), and SC 2.5.8
(Target Size Minimum, >= 24x24 CSS px) across:
- desktop/ui/style.css
- desktop/ui/openui_theme.css
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

UI_DIR = REPO_ROOT / "desktop" / "ui"
STYLE_CSS = UI_DIR / "style.css"
STYLES_DIR = UI_DIR / "styles"
OPENUI_THEME_CSS = UI_DIR / "openui_theme.css"


def _load_desktop_style_css() -> str:
    css_files = [STYLE_CSS, *sorted(STYLES_DIR.rglob("*.css"))]
    return "\n".join(path.read_text(encoding="utf-8") for path in css_files)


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


def _find_rule_block(css: str, selector_pattern: str) -> str:
    match = re.search(selector_pattern + r"\s*\{", css, re.MULTILINE)
    if not match:
        return ""
    return _extract_brace_block(css, match.end() - 1)


def _find_all_rule_blocks(css: str, selector_pattern: str) -> list[str]:
    return [
        _extract_brace_block(css, match.end() - 1)
        for match in re.finditer(selector_pattern + r"\s*\{", css, re.MULTILINE)
    ]


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


class TestFocusTokensAndTargetSizes(unittest.TestCase):
    """Verify two-color focus tokens, forced-colors, and 24px target sizes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.style_css = _load_desktop_style_css()
        cls.openui_css = OPENUI_THEME_CSS.read_text(encoding="utf-8")

    def test_focus_tokens_defined_in_dark_and_light_themes(self) -> None:
        dark_block = _find_rule_block(
            self.style_css,
            r'^\s*:root,\s*:root\[data-theme="dark"\]',
        )
        self.assertTrue(
            dark_block, "Dark theme token block not found in desktop UI stylesheets"
        )
        for decl in (
            "--focus-ring-color: #ffffff;",
            "--focus-ring-offset-color: #000000;",
            "--focus-ring-width: 2px;",
            "--focus-ring-offset: 2px;",
        ):
            self.assertIn(decl, dark_block)

        light_block = _find_rule_block(
            self.style_css,
            r'^\s*:root\[data-theme="light"\]',
        )
        self.assertTrue(
            light_block, "Light theme token block not found in desktop UI stylesheets"
        )
        for decl in (
            "--focus-ring-color: #000000;",
            "--focus-ring-offset-color: #ffffff;",
            "--focus-ring-width: 2px;",
            "--focus-ring-offset: 2px;",
        ):
            self.assertIn(decl, light_block)

        # OpenUI theme parity (uses semantic design tokens governed by Stylelint)
        for decl in (
            "--focus-ring-color: var(--text-main);",
            "--focus-ring-offset-color: var(--bg-base);",
            "--focus-ring-width: 2px;",
            "--focus-ring-offset: 2px;",
        ):
            self.assertIn(decl, self.openui_css)

    def test_global_focus_visible_and_forced_colors_support(self) -> None:
        focus_block = _find_rule_block(
            self.style_css,
            r":focus-visible,\s*\.toggle-pill:has\(input:focus-visible\),\s*\.radio-pill:has\(input:focus-visible\)",
        )
        self.assertTrue(
            focus_block,
            "Global :focus-visible block not found in desktop UI stylesheets",
        )
        self.assertIn(
            "outline: var(--focus-ring-width) solid var(--focus-ring-color);",
            focus_block,
        )
        self.assertIn("outline-offset: var(--focus-ring-offset);", focus_block)
        self.assertIn(
            "box-shadow: 0 0 0 var(--focus-ring-offset) var(--focus-ring-offset-color);",
            focus_block,
        )

        forced_match = re.search(
            r"@media\s*\(\s*forced-colors\s*:\s*active\s*\)\s*\{", self.style_css
        )
        self.assertIsNotNone(
            forced_match,
            "Desktop UI stylesheets missing @media (forced-colors: active)",
        )
        forced_block = _extract_brace_block(self.style_css, forced_match.end() - 1)
        for required in (
            ":focus-visible",
            ".toggle-pill:has(input:focus-visible)",
            ".radio-pill:has(input:focus-visible)",
            ".switch input:focus-visible + .slider",
            ".chat-form:focus-within",
            ".chat-input-wrapper:focus-within",
            ".code-editor-pane:focus-within",
            "CanvasText",
            "box-shadow: none;",
        ):
            self.assertIn(required, forced_block)

        # OpenUI focus-visible + forced-colors
        openui_focus = _find_rule_block(
            self.openui_css, r"\.hugur-openui-root\s+:focus-visible"
        )
        self.assertTrue(
            openui_focus, "openui_theme.css missing .hugur-openui-root :focus-visible"
        )
        self.assertIn("--focus-ring-color", openui_focus)
        self.assertIn("--focus-ring-offset-color", openui_focus)
        self.assertIn("@media (forced-colors: active)", self.openui_css)
        self.assertIn("CanvasText", self.openui_css)

    def test_no_bare_outline_none_outside_chat_textarea(self) -> None:
        clean_css = _strip_comments(self.style_css)
        outline_none_matches = list(
            re.finditer(r"outline\s*:\s*none\b", clean_css, re.IGNORECASE)
        )
        self.assertEqual(
            len(outline_none_matches),
            1,
            "Only .chat-textarea (covered by .chat-form/.chat-input-wrapper:focus-within) "
            "may suppress native outline",
        )
        # Verify the single occurrence is inside .chat-textarea
        pos = outline_none_matches[0].start()
        preceding = clean_css[max(0, pos - 400) : pos]
        self.assertIn(".chat-textarea", preceding)

        # Confirm wrapper :focus-within rules render the two-color ring
        for selector_re in (
            r"^\s*\.chat-form:focus-within,\s*\.chat-input-wrapper:focus-within",
            r"^\s*\.code-editor-pane:focus-within",
            r"^\s*\.switch input:focus-visible \+ \.slider",
        ):
            blocks = _find_all_rule_blocks(self.style_css, selector_re)
            self.assertTrue(blocks, f"Missing focus ring rule for {selector_re}")
            self.assertTrue(
                any(
                    "var(--focus-ring-color)" in block
                    and "var(--focus-ring-offset-color)" in block
                    for block in blocks
                ),
                f"No two-color focus ring rule found for {selector_re}",
            )

    def test_delete_session_button_accessible_on_focus_within(self) -> None:
        btn_block = _find_rule_block(self.style_css, r"^\s*\.btn-delete-session")
        self.assertTrue(btn_block, ".btn-delete-session block not found")
        self.assertNotIn("display: none", btn_block)
        self.assertIn("opacity: 0;", btn_block)
        self.assertIn("min-width: 24px;", btn_block)
        self.assertIn("min-height: 24px;", btn_block)

        reveal_block = _find_rule_block(
            self.style_css,
            r"\.chat-history-item:hover \.btn-delete-session,\s*"
            r"\.chat-history-item:focus-within \.btn-delete-session,\s*"
            r"\.chat-history-item\.active \.btn-delete-session",
        )
        self.assertTrue(
            reveal_block,
            "Missing focus-within/active reveal rule for .btn-delete-session",
        )
        self.assertIn("opacity: 1;", reveal_block)

    def test_compact_controls_meet_24px_minimum_target_size(self) -> None:
        square_min_selectors = [
            r"^\s*\.btn-delete-session",
            r"^\s*\.btn-clear-history-compact",
            r"^\s*\.btn-chat-options",
            r"^\s*\.chat-mode-chip-remove",
            r"^\s*\.btn-msg-action",
            r"^\s*\.btn-copy-code",
            r"^\s*\.chat-attachment-chip \.att-remove",
            r"^\s*\.btn-xs",
            r"^\s*\.btn-reset-pill",
            r"^\s*\.toast-close",
        ]
        for selector_re in square_min_selectors:
            block = _find_rule_block(self.style_css, selector_re)
            self.assertTrue(block, f"Missing CSS rule for {selector_re}")
            self.assertIn(
                "min-width: 24px;", block, f"{selector_re} missing min-width: 24px"
            )
            self.assertIn(
                "min-height: 24px;", block, f"{selector_re} missing min-height: 24px"
            )

        # .custom-model-trigger has min-width >= 24px and min-height >= 24px
        trigger_block = _find_rule_block(self.style_css, r"^\s*\.custom-model-trigger")
        self.assertTrue(trigger_block, "Missing .custom-model-trigger block")
        self.assertRegex(trigger_block, r"min-height:\s*(?:[3-9]\d|\d{3,}|2[4-9])px;")
        self.assertRegex(trigger_block, r"min-width:\s*(?:[3-9]\d|\d{3,}|2[4-9])px;")

        # .switch resized to 44x24px
        switch_block = _find_rule_block(self.style_css, r"^\s*\.switch")
        self.assertTrue(switch_block, "Missing .switch block")
        self.assertIn("width: 44px;", switch_block)
        self.assertIn("height: 24px;", switch_block)
        self.assertIn("min-width: 44px;", switch_block)
        self.assertIn("min-height: 24px;", switch_block)


if __name__ == "__main__":
    unittest.main()
