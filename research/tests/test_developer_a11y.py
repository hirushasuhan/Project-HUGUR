"""Regression tests for Developer view tablist, table, and scroll accessibility."""

from __future__ import annotations

import re
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
from html.parser import HTMLParser
from pathlib import Path

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"


class _DeveloperMarkupParser(HTMLParser):
    """Lightweight HTML parser extracting accessibility attributes in #view-developer."""

    def __init__(self) -> None:
        super().__init__()
        self._in_dev_view = False
        self._dev_depth = 0
        self._in_logs_table = False
        self._logs_table_depth = 0
        self._capture_tag: str | None = None
        self._capture_attrs: dict[str, str] = {}
        self._capture_text: list[str] = []

        self.snippet_tabs: list[dict[str, str]] = []
        self.snippet_panel: dict[str, str] | None = None
        self.logs_heading: tuple[dict[str, str], str] | None = None
        self.logs_table_wrap: dict[str, str] | None = None
        self.logs_captions: list[tuple[dict[str, str], str]] = []
        self.logs_headers: list[tuple[dict[str, str], str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())

        if tag == "section" and attr_map.get("id") == "view-developer":
            self._in_dev_view = True
            self._dev_depth = 1
            return

        if not self._in_dev_view:
            return

        self._dev_depth += 1

        if tag == "button" and "data-dev-snippet" in attr_map:
            self.snippet_tabs.append(attr_map)
        elif tag == "pre" and attr_map.get("id") == "dev-quick-connect-code":
            self.snippet_panel = attr_map
        elif tag == "h3" and attr_map.get("id") == "dev-logs-heading":
            self._capture_tag = "h3"
            self._capture_attrs = attr_map
            self._capture_text = []
        elif tag == "div" and "dev-logs-table-wrap" in classes:
            self.logs_table_wrap = attr_map
        elif tag == "table" and "dev-logs-table" in classes:
            self._in_logs_table = True
            self._logs_table_depth = 1
        elif self._in_logs_table:
            self._logs_table_depth += 1
            if tag in ("caption", "th"):
                self._capture_tag = tag
                self._capture_attrs = attr_map
                self._capture_text = []

    def handle_data(self, data: str) -> None:
        if self._capture_tag is not None:
            self._capture_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_dev_view:
            return

        if self._capture_tag == tag:
            text = "".join(self._capture_text).strip()
            if tag == "h3":
                self.logs_heading = (self._capture_attrs, text)
            elif tag == "caption":
                self.logs_captions.append((self._capture_attrs, text))
            elif tag == "th":
                self.logs_headers.append((self._capture_attrs, text))
            self._capture_tag = None
            self._capture_attrs = {}
            self._capture_text = []

        if self._in_logs_table:
            self._logs_table_depth -= 1
            if self._logs_table_depth <= 0:
                self._in_logs_table = False

        self._dev_depth -= 1
        if self._dev_depth <= 0:
            self._in_dev_view = False


class TestDeveloperAccessibility(unittest.TestCase):
    """Verifies WCAG 2.2 tablist, table, and keyboard scroll semantics in #view-developer."""

    def setUp(self) -> None:
        self.index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        self.app_js = read_desktop_ui_js()
        style_parts = [(UI_DIR / "style.css").read_text(encoding="utf-8")]
        styles_dir = UI_DIR / "styles"
        if styles_dir.is_dir():
            for css_file in sorted(styles_dir.rglob("*.css")):
                style_parts.append(css_file.read_text(encoding="utf-8"))
        self.style_css = "\n".join(style_parts)
        self.parser = _DeveloperMarkupParser()
        self.parser.feed(self.index_html)

    def test_quick_connect_tablist_and_tabpanel_markup(self) -> None:
        tabs = self.parser.snippet_tabs
        self.assertEqual(
            [t.get("id") for t in tabs],
            [
                "dev-tab-cursor",
                "dev-tab-continue",
                "dev-tab-curl",
                "dev-tab-claude-code",
                "dev-tab-codex",
            ],
        )
        for idx, tab in enumerate(tabs):
            self.assertEqual(tab.get("role"), "tab")
            self.assertEqual(tab.get("aria-controls"), "dev-quick-connect-code")
            self.assertEqual(tab.get("aria-selected"), "true" if idx == 0 else "false")
            self.assertEqual(tab.get("tabindex"), "0" if idx == 0 else "-1")

        panel = self.parser.snippet_panel
        self.assertIsNotNone(panel)
        assert panel is not None
        self.assertEqual(panel.get("role"), "tabpanel")
        self.assertEqual(panel.get("aria-labelledby"), "dev-tab-cursor")
        self.assertEqual(panel.get("tabindex"), "0")

    def test_live_server_logs_table_and_scroll_region_markup(self) -> None:
        self.assertIsNotNone(self.parser.logs_heading)
        assert self.parser.logs_heading is not None
        self.assertEqual(self.parser.logs_heading[1], "Live Server Logs")

        wrap = self.parser.logs_table_wrap
        self.assertIsNotNone(wrap)
        assert wrap is not None
        self.assertEqual(wrap.get("tabindex"), "0")
        self.assertEqual(wrap.get("role"), "region")
        self.assertEqual(wrap.get("aria-labelledby"), "dev-logs-heading")

        self.assertEqual(len(self.parser.logs_captions), 1)
        cap_attrs, cap_text = self.parser.logs_captions[0]
        self.assertIn("sr-only", cap_attrs.get("class", "").split())
        self.assertTrue(len(cap_text) > 0)

        self.assertEqual(
            [text for _, text in self.parser.logs_headers],
            ["Time", "Method", "Endpoint", "Model", "Status", "Tokens", "Latency"],
        )
        for attrs, _ in self.parser.logs_headers:
            self.assertEqual(attrs.get("scope"), "col")

    def test_app_js_wires_roving_tabindex_and_arrow_key_navigation(self) -> None:
        match = re.search(
            r"function setupDeveloperLocalServer\(\)\s*\{(?P<body>.*?)\n\}",
            self.app_js,
            re.DOTALL,
        )
        self.assertIsNotNone(match, "setupDeveloperLocalServer() not found in app.js")
        assert match is not None
        body = match.group("body")

        for token in (
            "activateSnippetTab",
            'setAttribute("aria-selected"',
            'setAttribute("tabindex"',
            'setAttribute("aria-labelledby"',
            '"keydown"',
            '"ArrowRight"',
            '"ArrowLeft"',
            '"Home"',
            '"End"',
            "ev.preventDefault()",
        ):
            self.assertIn(token, body)

    def test_style_css_defines_sr_only_and_focus_visible_indicators(self) -> None:
        for selector in (
            ".sr-only",
            ".dev-seg-btn:focus-visible",
            ".dev-code-block:focus-visible",
            ".dev-logs-table-wrap:focus-visible",
        ):
            self.assertIn(selector, self.style_css)


if __name__ == "__main__":
    unittest.main()
