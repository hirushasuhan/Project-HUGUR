"""Regression tests for shared accessible scroll regions and semantic tables across desktop/ui."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
import unittest

try:
    from research.tests._desktop_sources import get_combined_ui_js_path
except ImportError:
    try:
        from tests._desktop_sources import get_combined_ui_js_path
    except ImportError:
        from _desktop_sources import get_combined_ui_js_path
from html.parser import HTMLParser
from pathlib import Path

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"


class _FragmentParser(HTMLParser):
    """Collects tags, attributes, and text for HTML snippets and index.html checks."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str], str]] = []
        self._stack: list[tuple[str, dict[str, str], list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        self._stack.append((tag, attr_map, []))

    def handle_data(self, data: str) -> None:
        for _, _, buf in self._stack:
            buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag:
                t, attr_map, buf = self._stack.pop(idx)
                self.elements.append((t, attr_map, "".join(buf).strip()))
                break

    def by_tag(self, tag: str) -> list[tuple[dict[str, str], str]]:
        return [(attrs, text) for t, attrs, text in self.elements if t == tag]


def _parse_html(html: str) -> _FragmentParser:
    parser = _FragmentParser()
    parser.feed(html)
    return parser


def _run_app_js_eval(script_body: str) -> dict:
    """Executes extracted app.js helper/renderer functions in an isolated Node vm context."""
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node binary is not available in PATH")

    runner = textwrap.dedent(
        f"""
        const fs = require("fs");
        const vm = require("vm");
        const appSrc = fs.readFileSync({json.dumps(str(get_combined_ui_js_path()))}, "utf8");
        const markdownCoreSrc = fs.readFileSync({json.dumps(str(UI_DIR / "markdown_core.js"))}, "utf8");
        const openuiSrc = fs.readFileSync({json.dumps(str(UI_DIR / "openui_host.js"))}, "utf8");

        function extractFunction(src, name) {{
          const re = new RegExp("^function " + name + "\\\\(", "m");
          const m = re.exec(src);
          if (!m) throw new Error("Function not found: " + name);
          const start = m.index;
          const endMatch = /\\r?\\n\\}}(?=\\r?\\n|$)/.exec(src.slice(start));
          if (!endMatch) throw new Error("Unclosed function: " + name);
          return src.slice(start, start + endMatch.index + endMatch[0].length);
        }}

        const fnNames = [
          "sanitizeUrl",
          "escapeHtml",
          "renderScrollableCodeRegion",
          "renderAccessibleTable",
          "_visPctClass",
          "renderRichVisualCard",
          "_renderColorProgressBar",
          "_applyInlineMd",
          "_isMdTableRow",
          "_isMdTableSep",
          "_splitTableCells",
          "_buildCodeBlockHeaderInnerHtml",
          "_buildCodeBlockHtml",
          "_buildMdTableHeaderMeta",
          "_renderMdTableRowCellsHtml",
          "formatMarkdown",
          "renderDeliverableTab",
        ];
        const extracted = fnNames.map((n) => extractFunction(appSrc, n)).join("\\n\\n");
        const teamDeliverableView = {{ innerHTML: "" }};
        const currentDeliverables = {{}};
        const SVG_ICONS = {{ dev: "<svg></svg>" }};
        const context = vm.createContext({{
          window: {{}},
          console,
          Array,
          Object,
          String,
          Number,
          Math,
          RegExp,
          JSON,
          Error,
          teamDeliverableView,
          currentDeliverables,
          SVG_ICONS,
        }});
        vm.runInContext(markdownCoreSrc, context);
        vm.runInContext(extracted, context);
        {script_body}
        """
    )

    proc = subprocess.run(
        [node, "-e", runner],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node runner failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout)


class TestScrollAndTableAccessibility(unittest.TestCase):
    """Verifies WCAG 2.2 keyboard scroll regions, semantic tables, and focus-visible rules."""

    def setUp(self) -> None:
        self.index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        css_paths = [UI_DIR / "style.css", *sorted((UI_DIR / "styles").rglob("*.css"))]
        self.style_css = "\n".join(p.read_text(encoding="utf-8") for p in css_paths)
        self.openui_theme_css = (UI_DIR / "openui_theme.css").read_text(
            encoding="utf-8"
        )
        self.openui_host_js = (UI_DIR / "openui_host.js").read_text(encoding="utf-8")

    def _assert_scroll_region(
        self,
        attrs: dict[str, str],
        *,
        require_labelledby: bool = False,
    ) -> None:
        classes = set(attrs.get("class", "").split())
        self.assertIn("a11y-scroll-region", classes)
        self.assertEqual(attrs.get("tabindex"), "0")
        self.assertEqual(attrs.get("role"), "region")
        if require_labelledby:
            self.assertTrue(len(attrs.get("aria-labelledby", "").strip()) > 0)
        else:
            has_name = bool(
                attrs.get("aria-label", "").strip()
                or attrs.get("aria-labelledby", "").strip()
            )
            self.assertTrue(has_name, f"Scroll region missing accessible name: {attrs}")

    def test_chat_markdown_code_blocks_and_tables_are_accessible(self) -> None:
        result = _run_app_js_eval(
            textwrap.dedent(
                """
                const md = [
                  "```python",
                  "print('hello world from a very wide line of python code')",
                  "```",
                  "",
                  "```",
                  "plain code fence",
                  "```",
                  "",
                  "| Service | Endpoint | Latency |",
                  "| --- | --- | --- |",
                  "| Core | /v1/chat | 42ms |",
                  "| Bridge | /api/health | 8ms |",
                ].join("\\n");
                const html = context.formatMarkdown(md);
                process.stdout.write(JSON.stringify({ html }));
                """
            )
        )
        parsed = _parse_html(result["html"])

        pres = parsed.by_tag("pre")
        self.assertEqual(len(pres), 2)
        self._assert_scroll_region(pres[0][0])
        self.assertEqual(pres[0][0].get("aria-label"), "Code block (python)")
        self._assert_scroll_region(pres[1][0])
        self.assertEqual(pres[1][0].get("aria-label"), "Code block")

        wraps = [
            attrs
            for attrs, _ in parsed.by_tag("div")
            if "md-table-wrap" in attrs.get("class", "").split()
        ]
        self.assertEqual(len(wraps), 1)
        self._assert_scroll_region(wraps[0])
        self.assertEqual(wraps[0].get("aria-label"), "Chat data table")

        captions = parsed.by_tag("caption")
        self.assertEqual(len(captions), 1)
        self.assertIn("sr-only", captions[0][0].get("class", "").split())
        self.assertEqual(captions[0][1], "Chat data table")

        headers = parsed.by_tag("th")
        self.assertEqual(
            [text for _, text in headers], ["Service", "Endpoint", "Latency"]
        )
        for attrs, _ in headers:
            self.assertEqual(attrs.get("scope"), "col")

    def test_team_deliverables_pre_blocks_and_hypothesis_table_are_accessible(
        self,
    ) -> None:
        result = _run_app_js_eval(
            textwrap.dedent(
                """
                context.currentDeliverables.plan = "1. Build shared helpers";
                context.currentDeliverables.explorer_findings = "desktop/ui/app.js";
                context.currentDeliverables.specialist = "Accessibility checklist";
                context.currentDeliverables.code = { "app.js": "const x = 1;" };
                context.currentDeliverables.qa = "PASS";
                context.currentDeliverables.debug_report = {
                  bug: "Overflow skipped by keyboard",
                  confirmed_root_cause: "Missing tabindex=0 on scroll containers",
                  hypotheses: [
                    { id: "H1", hypothesis: "Missing tabindex", status: "CONFIRMED" },
                    { id: "H2", hypothesis: "Missing scope=col", status: "CONFIRMED" },
                  ],
                  fix: "Add renderScrollableCodeRegion and renderAccessibleTable",
                };
                const outputs = {};
                for (const tab of ["plan", "explore", "specialist", "code", "qa", "debug"]) {
                  context.renderDeliverableTab(tab);
                  outputs[tab] = context.teamDeliverableView.innerHTML;
                }
                process.stdout.write(JSON.stringify(outputs));
                """
            )
        )

        for tab in ("plan", "explore", "specialist", "code", "qa", "debug"):
            parsed = _parse_html(result[tab])
            pres = parsed.by_tag("pre")
            self.assertGreaterEqual(
                len(pres), 1, f"Expected <pre> in deliverable tab {tab}"
            )
            for pre_attrs, _ in pres:
                self._assert_scroll_region(pre_attrs)

        debug_parsed = _parse_html(result["debug"])
        headings = {
            attrs.get("id"): text
            for attrs, text in debug_parsed.by_tag("h4")
            if attrs.get("id")
        }
        self.assertIn("deliverable-hypothesis-heading", headings)

        wraps = [
            attrs
            for attrs, _ in debug_parsed.by_tag("div")
            if "md-table-wrap" in attrs.get("class", "").split()
        ]
        self.assertEqual(len(wraps), 1)
        self._assert_scroll_region(wraps[0], require_labelledby=True)
        self.assertEqual(
            wraps[0].get("aria-labelledby"), "deliverable-hypothesis-heading"
        )

        captions = debug_parsed.by_tag("caption")
        self.assertEqual(len(captions), 1)
        self.assertIn("sr-only", captions[0][0].get("class", "").split())
        self.assertEqual(captions[0][1], "Hypothesis Evaluation Table")

        headers = debug_parsed.by_tag("th")
        self.assertEqual(
            [text for _, text in headers],
            ["ID", "Falsifiable Hypothesis", "Status"],
        )
        for attrs, _ in headers:
            self.assertEqual(attrs.get("scope"), "col")

    def test_terminal_and_dev_server_visual_cards_are_accessible(self) -> None:
        result = _run_app_js_eval(
            textwrap.dedent(
                """
                const termHtml = context.renderRichVisualCard({
                  kind: "terminal",
                  shell: "bash",
                  command: "pytest -q",
                  exit_code: 0,
                  duration_ms: 120,
                  stdout: "all tests passed",
                });
                const devHtml = context.renderRichVisualCard({
                  kind: "terminal_dev_server",
                  pid: 4242,
                  command: "npm run dev",
                  url: "http://127.0.0.1:5173",
                  stdout: "Server listening on http://127.0.0.1:5173",
                });
                process.stdout.write(JSON.stringify({ termHtml, devHtml }));
                """
            )
        )

        for key in ("termHtml", "devHtml"):
            parsed = _parse_html(result[key])
            pres = [
                attrs
                for attrs, _ in parsed.by_tag("pre")
                if "vis-terminal-out" in attrs.get("class", "").split()
            ]
            self.assertEqual(len(pres), 1, f"Expected .vis-terminal-out in {key}")
            self._assert_scroll_region(pres[0])

    def test_static_pai_dialog_code_and_openui_fallback_markup(self) -> None:
        parsed_index = _parse_html(self.index_html)
        dialog_pres = [
            attrs
            for attrs, _ in parsed_index.by_tag("pre")
            if attrs.get("id") == "pai-dialog-code"
        ]
        self.assertEqual(len(dialog_pres), 1)
        self._assert_scroll_region(dialog_pres[0])
        self.assertIn("pai-dialog-code", dialog_pres[0].get("class", "").split())

        fallback_match = re.search(
            r"function _renderFallback\([^)]*\)\s*\{(?P<body>.*?)\n\s*function _loadOpenUIStylesheet",
            self.openui_host_js,
            re.DOTALL,
        )
        self.assertIsNotNone(
            fallback_match, "_renderFallback not found in openui_host.js"
        )
        assert fallback_match is not None
        fallback_body = fallback_match.group("body")
        self.assertIn(
            'document.createElement("pre")',
            fallback_body,
            "Fallback <pre> element creation not found in _renderFallback",
        )
        class_match = re.search(r'pre\.className\s*=\s*"([^"]+)"', fallback_body)
        self.assertIsNotNone(
            class_match,
            "Fallback <pre> className assignment not found in _renderFallback",
        )
        assert class_match is not None
        fallback_pre_attrs: dict[str, str] = {"class": class_match.group(1)}
        for attr_match in re.finditer(
            r'pre\.setAttribute\(\s*"([^"]+)"\s*,\s*"([^"]*)"\s*\)',
            fallback_body,
        ):
            fallback_pre_attrs[attr_match.group(1)] = attr_match.group(2)
        self._assert_scroll_region(fallback_pre_attrs)
        self.assertIn(
            "hugur-openui-source-pre", fallback_pre_attrs.get("class", "").split()
        )

    def test_helpers_escape_untrusted_accessible_labels_and_captions(self) -> None:
        result = _run_app_js_eval(
            textwrap.dedent(
                """
                const codeHtml = context.renderScrollableCodeRegion("safe", {
                  label: 'bad" onclick="alert(1)',
                });
                const tableHtml = context.renderAccessibleTable(["Col"], ["<tr><td>1</td></tr>"], {
                  caption: '<img src=x onerror=alert(1)>',
                  ariaLabel: 'tbl" onmouseover="alert(1)',
                });
                process.stdout.write(JSON.stringify({ codeHtml, tableHtml }));
                """
            )
        )
        self.assertNotIn('onclick="alert(1)"', result["codeHtml"])
        self.assertIn("&quot;", result["codeHtml"])
        self.assertNotIn("<img", result["tableHtml"])
        self.assertNotIn('onmouseover="alert(1)"', result["tableHtml"])
        self.assertIn("&lt;img", result["tableHtml"])

    def test_stylesheets_define_shared_focus_visible_rules(self) -> None:
        self.assertIn(".sr-only", self.style_css)
        style_rule = re.search(
            r"\.a11y-scroll-region:focus-visible\s*\{(?P<body>[^}]+)\}",
            self.style_css,
            re.DOTALL,
        )
        self.assertIsNotNone(
            style_rule, ".a11y-scroll-region:focus-visible missing in style.css"
        )
        assert style_rule is not None
        self.assertIn("outline: 2px solid var(--text-main)", style_rule.group("body"))
        self.assertIn("outline-offset:", style_rule.group("body"))

        theme_rule = re.search(
            r"\.a11y-scroll-region:focus-visible\s*\{(?P<body>[^}]+)\}",
            self.openui_theme_css,
            re.DOTALL,
        )
        self.assertIsNotNone(
            theme_rule,
            ".a11y-scroll-region:focus-visible missing in openui_theme.css",
        )
        assert theme_rule is not None
        self.assertIn("outline: 2px solid var(--text-main)", theme_rule.group("body"))
        self.assertIn("outline-offset:", theme_rule.group("body"))


if __name__ == "__main__":
    unittest.main()
