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

    def test_skip_link_and_landmark_shell_markup(self) -> None:
        style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
        splash_html = (UI_DIR / "splash.html").read_text(encoding="utf-8")

        # Skip link must be the first element inside <body> targeting #main-content
        body_match = re.search(
            r"<body[^>]*>\s*(<a\b[^>]*>.*?</a>)", self.index_html, re.S
        )
        self.assertIsNotNone(body_match, "Skip link must be the first child of <body>")
        assert body_match is not None
        self.assertIn('href="#main-content"', body_match.group(1))
        self.assertIn('class="skip-link"', body_match.group(1))
        self.assertIn(".skip-link:focus", style_css)
        self.assertIn("#main-content:focus", style_css)

        # Exactly one <main> landmark wrapping views-wrapper, not wrapping <header class="top-nav">
        main_tags = re.findall(r"<main\b[^>]*>", self.index_html)
        self.assertEqual(
            len(main_tags), 1, f"Expected 1 <main> landmark, got: {main_tags}"
        )
        self.assertIn('id="main-content"', main_tags[0])
        self.assertIn('tabindex="-1"', main_tags[0])
        self.assertIn('<div class="main-content">', self.index_html)

        # Labeled complementary and navigation landmarks
        for elem_id, expected_tag, expected_label in (
            ("app-sidebar", "aside", "Workspace sidebar"),
            ("chat-history-sidebar", "aside", "Chat history"),
        ):
            self.assertIn(elem_id, self.parsed.elements_by_id)
            tag, attrs = self.parsed.elements_by_id[elem_id]
            self.assertEqual(tag, expected_tag)
            self.assertEqual(attrs.get("aria-label"), expected_label)
        self.assertIn(
            '<nav class="nav-menu" aria-label="Primary navigation">', self.index_html
        )

        # Splash screen must expose a <main> landmark and <h1> title
        self.assertIn('<main class="splash-shell"', splash_html)
        self.assertIn('<h1 class="splash-title">HUGUR Studio</h1>', splash_html)

    def test_all_views_have_h1_headings_and_matching_styles(self) -> None:
        style_css = (UI_DIR / "style.css").read_text(encoding="utf-8")
        self.assertIn(".panel-header h1,", style_css)
        self.assertIn(".dev-header-title h1,", style_css)

        expected_views = [
            "view-chat",
            "view-projects",
            "view-skills",
            "view-models",
            "view-cloud",
            "view-tools",
            "view-settings",
            "view-developer",
            "view-cowork",
        ]
        for view_id in expected_views:
            pattern = rf'<section id="{re.escape(view_id)}" class="tab-view[^"]*">(.*?)</section>'
            match = re.search(pattern, self.index_html, re.S)
            self.assertIsNotNone(match, f"Missing view section #{view_id}")
            assert match is not None
            self.assertRegex(
                match.group(1),
                re.compile(r"<h1\b[^>]*>.*?</h1>", re.S),
                f"View #{view_id} must contain an <h1> heading",
            )

    def test_aria_tablists_nav_current_and_strategy_toggle_group(self) -> None:
        # Primary nav initial aria-current="page" and syncAriaCurrent wiring
        self.assertRegex(
            self.index_html,
            r'<button[^>]*class="nav-item active"[^>]*data-tab="chat"[^>]*aria-current="page"',
        )
        self.assertIn("AriaTabController.syncAriaCurrent(", self.app_js)

        # Virtual strategy presets group and aria-pressed sync
        self.assertIn("virtual-models-bar", self.parsed.elements_by_id)
        _, vbar_attrs = self.parsed.elements_by_id["virtual-models-bar"]
        self.assertEqual(vbar_attrs.get("role"), "group")
        self.assertEqual(vbar_attrs.get("aria-label"), "AI strategy presets")
        self.assertIn("AriaTabController.syncAriaPressed(", self.app_js)

        # All four AriaTabController-managed subtab groups have static ARIA tab/tabpanel markup
        tab_groups = [
            (
                "hm-tab-output",
                "hm-pane-output",
                [
                    "hm-tab-heatmap",
                    "hm-tab-patterns",
                    "hm-tab-grammar",
                    "hm-tab-plagiarism",
                ],
            ),
            (
                "office-ctrl-tab-tickets",
                "office-ctrl-pane-tickets",
                ["office-ctrl-tab-routines", "office-ctrl-tab-para"],
            ),
            (
                "cowork-tab-sessions",
                "cowork-subview-sessions",
                ["cowork-tab-team", "cowork-tab-deliverables", "cowork-tab-memory"],
            ),
            (
                "deliv-tab-plan",
                "team-deliverable-view",
                [
                    "deliv-tab-explore",
                    "deliv-tab-specialist",
                    "deliv-tab-code",
                    "deliv-tab-qa",
                    "deliv-tab-debug",
                ],
            ),
        ]
        for active_tab_id, panel_id, inactive_tab_ids in tab_groups:
            self.assertIn(active_tab_id, self.parsed.elements_by_id)
            _, active_attrs = self.parsed.elements_by_id[active_tab_id]
            self.assertEqual(active_attrs.get("role"), "tab")
            self.assertEqual(active_attrs.get("aria-selected"), "true")
            self.assertEqual(active_attrs.get("tabindex"), "0")
            self.assertEqual(active_attrs.get("aria-controls"), panel_id)

            self.assertIn(panel_id, self.parsed.elements_by_id)
            _, panel_attrs = self.parsed.elements_by_id[panel_id]
            self.assertEqual(panel_attrs.get("role"), "tabpanel")
            self.assertEqual(panel_attrs.get("aria-labelledby"), active_tab_id)

            for inactive_id in inactive_tab_ids:
                self.assertIn(inactive_id, self.parsed.elements_by_id)
                _, inactive_attrs = self.parsed.elements_by_id[inactive_id]
                self.assertEqual(inactive_attrs.get("role"), "tab")
                self.assertEqual(inactive_attrs.get("aria-selected"), "false")
                self.assertEqual(inactive_attrs.get("tabindex"), "-1")

        # Verify AriaTabController keyboard bindings and scoped delivTabBtns selector
        for token in (
            "const AriaTabController = (() => {",
            'e.key === "ArrowRight"',
            'e.key === "ArrowLeft"',
            'e.key === "Home"',
            'e.key === "End"',
            'document.querySelectorAll(".deliverables-tab-bar .deliv-tab-btn")',
        ):
            self.assertIn(token, self.app_js)


if __name__ == "__main__":
    unittest.main()
