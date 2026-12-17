"""Regression tests for HUGUR Studio desktop UI accessibility fixes."""

from __future__ import annotations

import re
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"


# Matches inline CSS `color: #hex` or `color: var(..., #hex)` while ignoring
# `background-color:` / `border-color:` properties.
_INLINE_HEX_TEXT_COLOR_RE = re.compile(
    r"(?<![a-zA-Z0-9_-])color\s*:\s*(?:#[0-9a-fA-F]{3,8}\b|var\([^)]*#[0-9a-fA-F]{3,8}\b[^)]*\))"
)


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    value = hex_color.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        raise ValueError(f"Unsupported hex color format: {hex_color}")
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


def _relative_luminance(hex_color: str) -> float:
    def _channel(c: int) -> float:
        srgb = c / 255.0
        return srgb / 12.92 if srgb <= 0.04045 else ((srgb + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb(hex_color)
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _strip_fixed_dark_overlay(html_text: str) -> str:
    """Exclude #startup-resource-overlay, which pairs light text with a fixed #070b14 backdrop."""
    return re.sub(
        r'<div\s+id="startup-resource-overlay"[^>]*>.*?</div>\s*</div>',
        "",
        html_text,
        count=1,
        flags=re.S,
    )


class _AccessibilityHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.labels_by_for: dict[str, list[dict[str, str]]] = {}
        self.elements_by_id: dict[str, tuple[str, dict[str, str]]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        el_id = attr_map.get("id", "")
        if el_id:
            self.ids.append(el_id)
            self.elements_by_id[el_id] = (tag, attr_map)
        if tag == "label":
            target = attr_map.get("for", "")
            if target:
                self.labels_by_for.setdefault(target, []).append(attr_map)


class TestDesktopAccessibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        cls.style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
        cls.app_js = (UI_DIR / "app.js").read_text(encoding="utf-8")
        cls.mcp_host_js = (UI_DIR / "mcp_app_host.js").read_text(encoding="utf-8")
        cls.parsed = _AccessibilityHTMLParser()
        cls.parsed.feed(cls.index_html)

    def test_no_duplicate_ids_in_index_html(self) -> None:
        duplicates = {k: v for k, v in Counter(self.parsed.ids).items() if v > 1}
        self.assertEqual(
            duplicates,
            {},
            f"Duplicate IDs found in desktop/ui/index.html: {duplicates}",
        )

    def test_critical_selects_have_static_programmatic_names(self) -> None:
        select_ids = [
            "header-model-select",
            "header-project-select",
            "agency-division-filter",
            "ft-recipe-select",
            "setting-hw-profile",
        ]
        for select_id in select_ids:
            self.assertIn(
                select_id,
                self.parsed.elements_by_id,
                f"Missing <select id='{select_id}'>",
            )
            tag, attrs = self.parsed.elements_by_id[select_id]
            self.assertEqual(tag, "select")
            has_label_for = bool(self.parsed.labels_by_for.get(select_id))
            has_aria_label = bool(attrs.get("aria-label", "").strip())
            has_aria_labelledby = bool(attrs.get("aria-labelledby", "").strip())
            self.assertTrue(
                has_label_for or has_aria_label or has_aria_labelledby,
                f"Select #{select_id} must have a static programmatic name",
            )

    def test_api_key_visibility_toggles_are_distinct_and_bound(self) -> None:
        self.assertIn("btn-toggle-key-visibility", self.parsed.elements_by_id)
        self.assertIn("btn-toggle-modal-key-visibility", self.parsed.elements_by_id)
        self.assertIn(
            'document.getElementById("btn-toggle-modal-key-visibility")', self.app_js
        )

    def test_mcp_app_host_hardware_profile_select_is_associated_with_label(
        self,
    ) -> None:
        self.assertIn('profSel.id = "hugur-mcp-hw-profile-select";', self.mcp_host_js)
        self.assertIn(
            'profLabel.htmlFor = "hugur-mcp-hw-profile-select";', self.mcp_host_js
        )

    def test_runtime_enhancer_targets_real_containers_and_excludes_streaming_list(
        self,
    ) -> None:
        html_ids = set(self.parsed.ids)

        # Verify all CONTROL_ACCESSIBLE_LABELS keys exist in index.html
        label_map_match = re.search(
            r"const CONTROL_ACCESSIBLE_LABELS = Object\.freeze\(\{(.*?)\}\);",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(
            label_map_match,
            "CONTROL_ACCESSIBLE_LABELS must be defined in desktop/ui/app.js",
        )
        mapped_ids = re.findall(r'"([^"]+)"\s*:', label_map_match.group(1))
        missing_mapped = [cid for cid in mapped_ids if cid not in html_ids]
        self.assertEqual(
            missing_mapped,
            [],
            f"Mapped control IDs missing from index.html: {missing_mapped}",
        )

        # Verify all observed container IDs exist in index.html and exclude #messages-list
        containers_match = re.search(
            r"const containerIds = \[(.*?)\];",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(
            containers_match,
            "containerIds list must be defined in initAccessibilityEnhancer",
        )
        container_ids = re.findall(r'"([^"]+)"', containers_match.group(1))
        self.assertTrue(container_ids, "containerIds must not be empty")
        missing_containers = [cid for cid in container_ids if cid not in html_ids]
        self.assertEqual(
            missing_containers,
            [],
            f"Observed container IDs missing from index.html: {missing_containers}",
        )
        self.assertNotIn("messages-list", container_ids)
        self.assertIn('"messages-list"', self.app_js)

    def test_chat_options_popover_and_deduplicated_header(self) -> None:
        # Duplicate strategy bar and engine badge must remain removed
        self.assertNotIn("virtual-models-bar", self.parsed.elements_by_id)
        self.assertNotIn("chat-active-engine-badge", self.parsed.elements_by_id)

        # Popover trigger and dialog attributes
        self.assertIn("btn-chat-options", self.parsed.elements_by_id)
        trigger_tag, trigger_attrs = self.parsed.elements_by_id["btn-chat-options"]
        self.assertEqual(trigger_tag, "button")
        self.assertEqual(trigger_attrs.get("aria-haspopup"), "dialog")
        self.assertEqual(trigger_attrs.get("aria-expanded"), "false")
        self.assertEqual(trigger_attrs.get("aria-controls"), "chat-options-popover")

        self.assertIn("chat-options-popover", self.parsed.elements_by_id)
        popover_tag, popover_attrs = self.parsed.elements_by_id["chat-options-popover"]
        self.assertEqual(popover_tag, "div")
        self.assertEqual(popover_attrs.get("role"), "dialog")
        self.assertTrue(popover_attrs.get("aria-label", "").strip())

        # Active chips container and badge exist
        self.assertIn("chat-active-mode-chips", self.parsed.elements_by_id)
        self.assertIn("chat-options-badge", self.parsed.elements_by_id)

        # All 9 secondary controls live inside #chat-options-popover while #btn-pc-abort stays outside
        popover_match = re.search(
            r'<div id="chat-options-popover"[^>]*>.*?(?=</div>\s*</div>\s*</div>\s*</div>)',
            self.index_html,
            re.S,
        )
        self.assertIsNotNone(
            popover_match, "Could not locate #chat-options-popover markup"
        )
        popover_html = popover_match.group(0)
        for control_id in (
            "toggle-internet",
            "toggle-factcheck",
            "chk-show-citations",
            "chk-deep-think-mode",
            "chk-chat-council-mode",
            "toggle-team-mode",
            "chk-pc-control-mode",
            "select-openui-mode",
            "btn-distill-chat-session",
        ):
            self.assertIn(
                f'id="{control_id}"',
                popover_html,
                f"Expected #{control_id} inside #chat-options-popover",
            )
        self.assertIn("btn-pc-abort", self.parsed.elements_by_id)
        self.assertNotIn('id="btn-pc-abort"', popover_html)

        # Fail-closed Local-Only defaults preserved on internet and fact-check toggles
        _, internet_attrs = self.parsed.elements_by_id["toggle-internet"]
        _, factcheck_attrs = self.parsed.elements_by_id["toggle-factcheck"]
        self.assertNotIn("checked", internet_attrs)
        self.assertNotIn("checked", factcheck_attrs)

        # app.js wires popover lifecycle, safe chip rendering, and slash-command sync
        for snippet in (
            "setupChatOptionsPopover()",
            "function closeChatOptionsPopover(",
            "function syncChatOptionsUI()",
            "closeChatOptionsPopover();",
        ):
            self.assertIn(snippet, self.app_js)

    def test_chat_history_sidebar_aria_visibility_and_focus_management(self) -> None:
        self.assertIn("chat-history-sidebar", self.parsed.elements_by_id)
        sidebar_tag, sidebar_attrs = self.parsed.elements_by_id["chat-history-sidebar"]
        self.assertEqual(sidebar_tag, "aside")
        self.assertTrue(
            sidebar_attrs.get("aria-label", "").strip(),
            "#chat-history-sidebar must declare a non-empty aria-label",
        )

        self.assertIn("btn-toggle-chat-history", self.parsed.elements_by_id)
        toggle_tag, toggle_attrs = self.parsed.elements_by_id["btn-toggle-chat-history"]
        self.assertEqual(toggle_tag, "button")
        self.assertEqual(toggle_attrs.get("aria-expanded"), "true")
        self.assertEqual(toggle_attrs.get("aria-controls"), "chat-history-sidebar")

        collapsed_rule = re.search(
            r"\.chat-history-sidebar\.collapsed\s*\{([^}]*)\}",
            self.style_css,
            re.S,
        )
        self.assertIsNotNone(
            collapsed_rule,
            ".chat-history-sidebar.collapsed rule must exist in desktop/ui/style.css",
        )
        self.assertIn("visibility: hidden", collapsed_rule.group(1))

        for selector in (
            r"\.btn-toggle-history:focus-visible",
            r"\.btn-close-history-drawer:focus-visible",
        ):
            focus_rule = re.search(
                rf"{selector}\s*\{{([^}}]*)\}}",
                self.style_css,
                re.S,
            )
            self.assertIsNotNone(
                focus_rule,
                f"{selector} rule must exist in desktop/ui/style.css",
            )
            self.assertIn("outline:", focus_rule.group(1))

        self.assertIn("function setChatHistoryCollapsed(", self.app_js)
        self.assertIn("chatHistorySidebar.inert = shouldCollapse;", self.app_js)
        self.assertIn(
            'chatHistorySidebar.setAttribute("aria-hidden", shouldCollapse ? "true" : "false");',
            self.app_js,
        )
        self.assertIn(
            'btnToggleChatHistory.setAttribute("aria-expanded", shouldCollapse ? "false" : "true");',
            self.app_js,
        )
        self.assertIn("btnToggleChatHistory.focus();", self.app_js)

        # Negative control: no direct .classList.add/toggle("collapsed") on chatHistorySidebar
        # outside setChatHistoryCollapsed.
        self.assertNotRegex(
            self.app_js,
            r'chatHistorySidebar\??\.classList\.add\("collapsed"\)',
        )
        toggle_matches = re.findall(
            r'chatHistorySidebar\??\.classList\.toggle\("collapsed"',
            self.app_js,
        )
        self.assertEqual(
            len(toggle_matches),
            1,
            "All chatHistorySidebar collapse toggles must go through setChatHistoryCollapsed",
        )

    def test_light_theme_tokens_meet_wcag_aa_contrast(self) -> None:
        light_block_match = re.search(
            r"body\.light-theme\s*\{(.*?)\}",
            self.style_css,
            re.S,
        )
        self.assertIsNotNone(
            light_block_match,
            "body.light-theme block must be defined in desktop/ui/style.css",
        )
        tokens = dict(
            re.findall(
                r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,8})\s*;",
                light_block_match.group(1),
            )
        )
        bg_base = tokens.get("--bg-base", "").lower()
        self.assertEqual(bg_base, "#ffffff", "Light theme --bg-base must be #ffffff")

        # Negative control: the previously hardcoded inline hex colors fail WCAG 2.2 AA (4.5:1)
        for legacy_hex in (
            "#4ade80",
            "#f87171",
            "#38bdf8",
            "#10b981",
            "#f59e0b",
            "#94a3b8",
        ):
            self.assertLess(
                _contrast_ratio(legacy_hex, bg_base),
                4.5,
                f"Expected legacy hex {legacy_hex} to fail 4.5:1 contrast on {bg_base}",
            )

        required_text_tokens = (
            "--text-main",
            "--text-primary",
            "--text-secondary",
            "--text-muted",
            "--text-dim",
            "--accent-blue",
            "--accent-green",
            "--accent-amber",
            "--accent-red",
        )
        for token in required_text_tokens:
            self.assertIn(
                token,
                tokens,
                f"Missing {token} in body.light-theme",
            )
            ratio = _contrast_ratio(tokens[token], bg_base)
            self.assertGreaterEqual(
                ratio,
                4.5,
                f"Light-theme token {token} ({tokens[token]}) contrast {ratio:.2f}:1 "
                f"on {bg_base} is below WCAG 2.2 AA 4.5:1 minimum",
            )

    def test_no_inline_hex_text_colors_on_themed_surfaces(self) -> None:
        # Negative controls: scanner must detect raw inline hex and var() hex fallbacks
        self.assertIsNotNone(
            _INLINE_HEX_TEXT_COLOR_RE.search('style="color: #4ade80;"')
        )
        self.assertIsNotNone(
            _INLINE_HEX_TEXT_COLOR_RE.search('style="color: var(--warning, #f59e0b);"')
        )
        self.assertIsNone(
            _INLINE_HEX_TEXT_COLOR_RE.search(
                'style="background-color: #070b14; color: var(--accent-blue);"'
            )
        )

        themed_html = _strip_fixed_dark_overlay(self.index_html)
        self.assertNotIn("startup-resource-overlay", themed_html)
        self.assertIn("desktop-titlebar", themed_html)

        html_violations = _INLINE_HEX_TEXT_COLOR_RE.findall(themed_html)
        self.assertEqual(
            html_violations,
            [],
            f"Inline hex text colors found in desktop/ui/index.html: {html_violations}",
        )

        js_violations = _INLINE_HEX_TEXT_COLOR_RE.findall(self.app_js)
        self.assertEqual(
            js_violations,
            [],
            f"Inline hex text colors found in desktop/ui/app.js: {js_violations}",
        )

        # Verify getUpdateVerificationMeta uses semantic CSS custom properties, not raw hex
        verif_meta_match = re.search(
            r"function getUpdateVerificationMeta\(mode\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(
            verif_meta_match,
            "getUpdateVerificationMeta must be defined in desktop/ui/app.js",
        )
        verif_meta_body = verif_meta_match.group(1)
        accent_values = re.findall(r'accentColor\s*:\s*"([^"]+)"', verif_meta_body)
        self.assertTrue(accent_values, "getUpdateVerificationMeta must set accentColor")
        for val in accent_values:
            self.assertTrue(
                val.startswith("var(--"),
                f"accentColor must reference a CSS theme token, found: {val}",
            )
        tone_classes = re.findall(r'textToneClass\s*:\s*"([^"]+)"', verif_meta_body)
        self.assertEqual(
            set(tone_classes),
            {"text-success", "text-warning", "text-muted"},
            f"Unexpected textToneClass values in getUpdateVerificationMeta: {tone_classes}",
        )

        # Verify #lifecycle-tray-disabled-reason uses text-warning without undefined --warning
        self.assertIn("lifecycle-tray-disabled-reason", self.parsed.elements_by_id)
        _, tray_attrs = self.parsed.elements_by_id["lifecycle-tray-disabled-reason"]
        self.assertIn("text-warning", tray_attrs.get("class", "").split())
        self.assertNotIn("--warning", tray_attrs.get("style", ""))

        # Verify #floating-update-pct does not carry .text-accent (!important conflict)
        self.assertIn("floating-update-pct", self.parsed.elements_by_id)
        _, pct_attrs = self.parsed.elements_by_id["floating-update-pct"]
        self.assertNotIn("text-accent", pct_attrs.get("class", "").split())


if __name__ == "__main__":
    unittest.main()
