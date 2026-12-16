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


if __name__ == "__main__":
    unittest.main()
