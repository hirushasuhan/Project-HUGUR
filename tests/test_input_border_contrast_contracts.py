"""CSS contract guardrails for WCAG 2.2 SC 1.4.11 form control borders.

Ensures that:
1. ``desktop/ui/styles/tokens.css`` keeps ``--border-control`` (``#6b6b6b`` dark,
   ``#767676`` light), ``--border-strong: var(--border-control)``, and
   ``--border-glow`` intact with >= 3:1 contrast against view surfaces.
2. ``desktop/ui/styles/components.css`` applies ``border: 1px solid var(--border-control)``
   at rest and ``border-color: var(--border-glow)`` on ``:focus``, while preserving
   the two-color ``:focus-visible`` ring in ``components.css`` and ``reset.css``.
3. Standardized view input/select rules in ``@layer views`` inherit borders from
   ``@layer components`` and do not re-introduce ``--border-subtle`` or
   ``--border-frost`` border overrides.
4. Negative controls verify the guardrail catches injected low-contrast border
   declarations.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from tests._ui_modules import read_all_views_css_source

REPO_ROOT = Path(__file__).resolve().parent.parent
STYLES_DIR = REPO_ROOT / "desktop" / "ui" / "styles"
TOKENS_CSS = STYLES_DIR / "tokens.css"
COMPONENTS_CSS = STYLES_DIR / "components.css"
RESET_CSS = STYLES_DIR / "reset.css"
VIEWS_DIR = STYLES_DIR / "views"

LOW_CONTRAST_BORDER_TOKENS: tuple[str, ...] = (
    "--border-subtle",
    "--border-frost",
)

STANDARDIZED_VIEW_INPUT_SELECTORS: dict[str, tuple[str, ...]] = {
    "chat.css": (".chat-history-search-wrap .chat-history-search-input",),
    "providers.css": (".mcp-tool-search-wrap .mcp-tool-search-input",),
    "model_hub.css": (
        "input.hub-search-input, .hub-search-input",
        ".hub-select",
    ),
    "developer.css": (".dev-mono-input",),
    "prompts_presets.css": (".settings-search-input",),
}


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected 6-digit hex color, got {hex_color!r}")
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _channel(c: int) -> float:
        srgb = c / 255.0
        return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4

    r, g, b = (_channel(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _strip_css_comments(css_text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)


def _normalize_selector(selector: str) -> str:
    return re.sub(r"\s+", " ", selector.strip())


def _extract_css_block(css_text: str, selector_pattern: str) -> str:
    match = re.search(selector_pattern + r"\s*\{", css_text, re.DOTALL)
    if not match:
        raise AssertionError(f"Could not locate CSS block for {selector_pattern!r}")
    start = match.end()
    depth = 1
    idx = start
    while idx < len(css_text) and depth > 0:
        ch = css_text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        idx += 1
    return css_text[start : idx - 1]


def _extract_rule_bodies(css_text: str, target_selector: str) -> list[str]:
    """Return all declaration block bodies whose normalized selector matches."""
    cleaned = _strip_css_comments(css_text)
    normalized_target = _normalize_selector(target_selector)
    bodies: list[str] = []
    for match in re.finditer(r"([^{}@]+)\{([^{}]*)\}", cleaned, flags=re.DOTALL):
        sel = _normalize_selector(match.group(1))
        if sel == normalized_target:
            bodies.append(match.group(2))
    return bodies


def find_low_contrast_input_border_violations(
    css_text: str,
    watched_selectors: tuple[str, ...],
) -> list[str]:
    """Detect forbidden low-contrast border overrides on watched input/select rules."""
    cleaned = _strip_css_comments(css_text)
    watched_norm = {_normalize_selector(s) for s in watched_selectors}
    violations: list[str] = []

    for match in re.finditer(r"([^{}@]+)\{([^{}]*)\}", cleaned, flags=re.DOTALL):
        raw_sel = _normalize_selector(match.group(1))
        body = match.group(2)
        base_sel = re.sub(r":(?:focus|hover|active)\b", "", raw_sel).strip()
        if raw_sel not in watched_norm and base_sel not in watched_norm:
            continue

        # Reject explicit border / border-color overrides on watched rules
        for prop_match in re.finditer(
            r"(?:^|;)\s*(border|border-color)\s*:\s*([^;]+);",
            body,
            flags=re.IGNORECASE,
        ):
            prop_name = prop_match.group(1).strip().lower()
            prop_val = prop_match.group(2).strip()
            violations.append(
                f"{raw_sel} declares '{prop_name}: {prop_val}' instead of inheriting from components.css"
            )

        for token in LOW_CONTRAST_BORDER_TOKENS:
            if token in body:
                violations.append(f"{raw_sel} references low-contrast token {token}")

    return violations


class TestInputBorderContrastContracts(unittest.TestCase):
    """Static CSS guardrail enforcing WCAG 2.2 SC 1.4.11 input/select borders."""

    def test_tokens_css_keeps_border_control_and_border_glow_compliant(self) -> None:
        css = TOKENS_CSS.read_text(encoding="utf-8")
        dark_block = _extract_css_block(css, r':root,\s*:root\[data-theme="dark"\]')
        light_block = _extract_css_block(css, r':root\[data-theme="light"\]')

        self.assertRegex(dark_block, r"--border-control\s*:\s*#6b6b6b\s*;")
        self.assertRegex(
            dark_block, r"--border-strong\s*:\s*var\(--border-control\)\s*;"
        )
        self.assertRegex(dark_block, r"--border-glow\s*:\s*#ffffff\s*;")

        self.assertRegex(light_block, r"--border-control\s*:\s*#767676\s*;")
        self.assertRegex(
            light_block, r"--border-strong\s*:\s*var\(--border-control\)\s*;"
        )
        self.assertRegex(light_block, r"--border-glow\s*:\s*#000000\s*;")

        # Verify mathematical contrast against dark (#000000, #050505, #0a0a0a) and light (#ffffff, #fafafa)
        dark_border = _hex_to_rgb("#6b6b6b")
        for bg_hex, min_ratio in (
            ("#000000", 3.90),
            ("#050505", 3.82),
            ("#0a0a0a", 3.72),
        ):
            ratio = _contrast_ratio(dark_border, _hex_to_rgb(bg_hex))
            self.assertGreaterEqual(ratio, 3.0)
            self.assertGreaterEqual(round(ratio, 2), min_ratio)

        light_border = _hex_to_rgb("#767676")
        for bg_hex, min_ratio in (
            ("#ffffff", 4.50),
            ("#fafafa", 4.35),
        ):
            ratio = _contrast_ratio(light_border, _hex_to_rgb(bg_hex))
            self.assertGreaterEqual(ratio, 3.0)
            self.assertGreaterEqual(round(ratio, 2), min_ratio)

    def test_components_css_standardizes_base_form_control_borders_and_focus(
        self,
    ) -> None:
        css = COMPONENTS_CSS.read_text(encoding="utf-8")
        base_selector = (
            r"\.input-text,\s*\.textarea-field,\s*\.select-field,\s*\.form-input,\s*"
            r"textarea,\s*select,\s*"
            r'input\[type="text"\],\s*input\[type="password"\],\s*'
            r'input\[type="number"\],\s*input\[type="search"\]'
        )
        base_block = _extract_css_block(css, base_selector)
        self.assertRegex(
            base_block,
            r"border\s*:\s*1px\s+solid\s+var\(--border-control\)\s*;",
            "Base form control rule in components.css must use var(--border-control)",
        )
        self.assertNotIn("var(--border-subtle)", base_block)
        self.assertNotIn("var(--border-frost)", base_block)

        focus_selector = (
            r"\.input-text:focus,\s*\.textarea-field:focus,\s*\.select-field:focus,\s*"
            r"\.form-input:focus,\s*textarea:focus,\s*select:focus,\s*"
            r'input\[type="text"\]:focus,\s*input\[type="password"\]:focus,\s*'
            r'input\[type="number"\]:focus,\s*input\[type="search"\]:focus'
        )
        focus_block = _extract_css_block(css, focus_selector)
        self.assertRegex(
            focus_block,
            r"border-color\s*:\s*var\(--border-glow\)\s*;",
            "Base form control :focus rule must transition border-color to var(--border-glow)",
        )

        focus_visible_selector = (
            r"\.input-text:focus-visible,\s*\.textarea-field:focus-visible,\s*"
            r"\.select-field:focus-visible,\s*\.form-input:focus-visible,\s*"
            r"textarea:focus-visible,\s*select:focus-visible,\s*"
            r'input\[type="text"\]:focus-visible,\s*input\[type="password"\]:focus-visible,\s*'
            r'input\[type="number"\]:focus-visible,\s*input\[type="search"\]:focus-visible'
        )
        focus_visible_block = _extract_css_block(css, focus_visible_selector)
        self.assertIn(
            "outline: var(--focus-ring-width) solid var(--focus-ring-color);",
            focus_visible_block,
        )
        self.assertIn(
            "outline-offset: var(--focus-ring-offset);",
            focus_visible_block,
        )
        self.assertIn(
            "box-shadow: 0 0 0 var(--focus-ring-offset) var(--focus-ring-offset-color);",
            focus_visible_block,
        )

        reset_css = RESET_CSS.read_text(encoding="utf-8")
        self.assertIn(":focus-visible", reset_css)
        self.assertIn("@media (forced-colors: active)", reset_css)
        self.assertIn("CanvasText", reset_css)

    def test_standardized_view_inputs_inherit_borders_from_components_css(self) -> None:
        all_views_css = read_all_views_css_source()
        self.assertTrue(all_views_css, "Expected non-empty views CSS source")

        for filename, selectors in STANDARDIZED_VIEW_INPUT_SELECTORS.items():
            css_path = VIEWS_DIR / filename
            self.assertTrue(css_path.is_file(), f"Missing view stylesheet {css_path}")
            css_text = css_path.read_text(encoding="utf-8")

            for selector in selectors:
                bodies = _extract_rule_bodies(css_text, selector)
                self.assertTrue(
                    bodies,
                    f"Expected layout rule for {selector!r} to remain in {filename}",
                )
                # Ensure layout geometry (padding or border-radius) is still present
                combined = "\n".join(bodies)
                self.assertIn(
                    "border-radius:",
                    combined,
                    f"{selector} in {filename} must preserve border-radius layout property",
                )
                self.assertIn(
                    "padding:",
                    combined,
                    f"{selector} in {filename} must preserve padding layout property",
                )

            violations = find_low_contrast_input_border_violations(css_text, selectors)
            self.assertEqual(
                violations,
                [],
                f"Low-contrast or redundant input border overrides found in {filename}: {violations}",
            )

    def test_negative_control_guardrail_catches_low_contrast_overrides(self) -> None:
        injected_subtle = """
        @layer views {
          .hub-search-input {
            width: 100%;
            border: 1px solid var(--border-subtle);
            border-radius: var(--radius-md);
          }
        }
        """
        subtle_violations = find_low_contrast_input_border_violations(
            injected_subtle, (".hub-search-input",)
        )
        self.assertTrue(
            any("--border-subtle" in v for v in subtle_violations),
            f"Expected guardrail to catch --border-subtle override, got {subtle_violations}",
        )

        injected_frost = """
        @layer views {
          .dev-mono-input {
            padding: 7px 10px;
            border: 1px solid var(--border-frost);
          }
          .dev-mono-input:focus {
            border-color: var(--border-strong);
          }
        }
        """
        frost_violations = find_low_contrast_input_border_violations(
            injected_frost, (".dev-mono-input",)
        )
        self.assertTrue(
            any("--border-frost" in v for v in frost_violations),
            f"Expected guardrail to catch --border-frost override, got {frost_violations}",
        )
        self.assertTrue(
            any(".dev-mono-input:focus" in v for v in frost_violations),
            f"Expected guardrail to catch redundant :focus border-color override, got {frost_violations}",
        )


if __name__ == "__main__":
    unittest.main()
