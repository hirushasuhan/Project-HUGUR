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
        cls.style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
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

    def test_native_header_model_select_and_custom_menu_removed(self) -> None:
        tag, attrs = self.parsed.elements_by_id["header-model-select"]
        self.assertEqual(tag, "select")
        classes = attrs.get("class", "").split()
        self.assertNotIn(
            "hidden-accessible",
            classes,
            "#header-model-select must be visible rather than hidden behind a custom menu",
        )
        self.assertTrue(self.parsed.labels_by_for.get("header-model-select"))
        self.assertTrue(attrs.get("aria-label", "").strip())

        for removed_id in (
            "custom-model-dropdown",
            "custom-model-trigger",
            "custom-model-menu",
        ):
            self.assertNotIn(removed_id, self.parsed.elements_by_id)
            self.assertNotIn(removed_id, self.app_js)
        for removed_fn in (
            "setupCustomModelDropdown",
            "updateTriggerLabel",
            "selectCustomModel",
        ):
            self.assertNotIn(removed_fn, self.app_js)
        self.assertNotIn(".custom-model-menu", self.style_css)
        self.assertNotIn(".custom-model-trigger", self.style_css)

    def test_chat_history_rows_use_sibling_native_buttons_and_keyboard_visible_delete(
        self,
    ) -> None:
        self.assertIn(
            '<button type="button" class="chat-history-item-content"', self.app_js
        )
        self.assertIn(
            'class="btn-delete-session" title="Delete conversation" aria-label=',
            self.app_js,
        )
        self.assertNotIn(
            'item.addEventListener("click", () => switchChatSession(', self.app_js
        )
        delete_rule = re.search(r"\.btn-delete-session\s*\{([^}]*)\}", self.style_css)
        self.assertIsNotNone(delete_rule)
        self.assertNotIn("display: none", delete_rule.group(1))
        self.assertIn(
            ".chat-history-item:focus-within .btn-delete-session", self.style_css
        )
        self.assertIn(".btn-delete-session:focus-visible", self.style_css)

    def test_interactive_pills_files_and_generated_images_use_native_buttons(
        self,
    ) -> None:
        self.assertIn('<button type="button" class="team-file-pill"', self.app_js)
        self.assertIn('<button type="button" class="phub-model-pill', self.app_js)
        self.assertIn("aria-pressed=\"${isMActive ? 'true' : 'false'}\"", self.app_js)
        self.assertIn(
            '<button type="button" class="generated-chat-image-btn"', self.app_js
        )
        file_tree_match = re.search(
            r"function renderFileTree\(files, basePath\)\s*\{(.*?)\n\}",
            self.app_js,
            re.S,
        )
        self.assertIsNotNone(file_tree_match)
        self.assertIn('document.createElement("button")', file_tree_match.group(1))
        self.assertIn('item.type = "button";', file_tree_match.group(1))
        self.assertIn('item.setAttribute("aria-current"', file_tree_match.group(1))

    def test_toggle_pill_inputs_are_visually_hidden_not_display_none(self) -> None:
        toggle_input_rule = re.search(
            r"\.toggle-pill input\s*\{([^}]*)\}", self.style_css
        )
        self.assertIsNotNone(toggle_input_rule)
        body = toggle_input_rule.group(1)
        self.assertNotIn("display: none", body)
        self.assertIn("position: absolute", body)
        self.assertIn(".toggle-pill:has(input:focus-visible)", self.style_css)

    def test_floating_widgets_are_landmark_regions_without_container_click_handlers(
        self,
    ) -> None:
        for widget_id in ("floating-download-widget", "floating-update-widget"):
            self.assertIn(widget_id, self.parsed.elements_by_id)
            _, attrs = self.parsed.elements_by_id[widget_id]
            self.assertEqual(attrs.get("role"), "region")
            self.assertTrue(attrs.get("aria-label", "").strip())

        _, close_attrs = self.parsed.elements_by_id["btn-floating-update-close"]
        self.assertTrue(close_attrs.get("aria-label", "").strip())
        self.assertNotIn("floatingDownloadWidget.addEventListener", self.app_js)
        self.assertNotIn("floatingWidget?.addEventListener", self.app_js)


if __name__ == "__main__":
    unittest.main()
