"""Regression tests for HUGUR Studio desktop UI accessibility fixes."""

from __future__ import annotations

import re
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"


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
            "mcp-transport-select",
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


if __name__ == "__main__":
    unittest.main()
