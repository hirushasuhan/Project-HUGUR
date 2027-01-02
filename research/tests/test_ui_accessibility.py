"""Automated accessibility regression tests for HUGUR Studio desktop UI.

Verifies WCAG 2.2 AA programmatic labeling invariants across:
- desktop/ui/index.html (static controls, form labels, icon buttons, unique IDs)
- desktop/ui/app.js (shared accessible DOM builders, dynamic icon buttons, key toggles)
- desktop/ui/mcp_app_host.js (dynamic labeled hardware profile selector)
"""

from __future__ import annotations

import re
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_ui_js,
        )
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
INDEX_HTML = UI_DIR / "index.html"
APP_JS = get_combined_ui_js_path()
MCP_HOST_JS = UI_DIR / "mcp_app_host.js"


class _HtmlAccessibilityAuditor(HTMLParser):
    """Parses HTML to collect IDs, labels, form controls, and buttons."""

    def __init__(self) -> None:
        super().__init__()
        self.ids: list[tuple[str, str, int]] = []
        self.labels: list[dict] = []
        self.controls: list[dict] = []
        self.buttons: list[dict] = []
        self._label_stack: list[dict] = []
        self._cur_btn: dict | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        line = self.getpos()[0]

        if "id" in attr_map and attr_map["id"]:
            self.ids.append((attr_map["id"], tag, line))

        if tag == "label":
            entry = {
                "line": line,
                "attrs": attr_map,
                "text": "",
                "has_wrapped_control": False,
            }
            self.labels.append(entry)
            self._label_stack.append(entry)

        if tag in ("input", "select", "textarea"):
            if attr_map.get("type", "").lower() != "hidden":
                wrapped = len(self._label_stack) > 0
                if wrapped:
                    self._label_stack[-1]["has_wrapped_control"] = True
                self.controls.append(
                    {
                        "tag": tag,
                        "line": line,
                        "attrs": attr_map,
                        "wrapped": wrapped,
                    }
                )

        if tag == "button":
            self._cur_btn = {
                "line": line,
                "attrs": attr_map,
                "text": "",
                "has_svg": False,
                "svg_aria_hidden": [],
            }
            self.buttons.append(self._cur_btn)

        if tag == "svg" and self._cur_btn is not None:
            self._cur_btn["has_svg"] = True
            self._cur_btn["svg_aria_hidden"].append(attr_map.get("aria-hidden"))

    def handle_endtag(self, tag: str) -> None:
        if tag == "label" and self._label_stack:
            self._label_stack.pop()
        if tag == "button" and self._cur_btn is not None:
            self._cur_btn = None

    def handle_data(self, data: str) -> None:
        if self._label_stack:
            self._label_stack[-1]["text"] += data
        if self._cur_btn is not None:
            self._cur_btn["text"] += data


def audit_html(html_text: str) -> dict[str, list]:
    """Run static accessibility checks on an HTML document string."""
    auditor = _HtmlAccessibilityAuditor()
    auditor.feed(html_text)

    id_counts = Counter(item[0] for item in auditor.ids)
    duplicate_ids = [
        (id_val, [(tag, ln) for i, tag, ln in auditor.ids if i == id_val])
        for id_val, count in id_counts.items()
        if count > 1
    ]

    all_ids = {item[0] for item in auditor.ids}
    control_ids = {
        c["attrs"].get("id") for c in auditor.controls if c["attrs"].get("id")
    }
    for_targets = {
        lbl["attrs"].get("for") for lbl in auditor.labels if lbl["attrs"].get("for")
    }

    unassociated_form_labels = []
    for lbl in auditor.labels:
        classes = lbl["attrs"].get("class", "").split()
        if "form-label" in classes:
            target = lbl["attrs"].get("for", "").strip()
            if not target or target not in control_ids:
                unassociated_form_labels.append(
                    (lbl["line"], target, lbl["text"].strip())
                )

    unlabeled_controls = []
    for ctrl in auditor.controls:
        attrs = ctrl["attrs"]
        cid = attrs.get("id", "")
        aria_label = attrs.get("aria-label", "").strip()
        aria_labelledby = attrs.get("aria-labelledby", "").strip()
        valid_labelledby = bool(aria_labelledby) and all(
            ref in all_ids for ref in aria_labelledby.split()
        )
        has_name = (
            ctrl["wrapped"]
            or (bool(cid) and cid in for_targets)
            or bool(aria_label)
            or valid_labelledby
        )
        if not has_name:
            unlabeled_controls.append((ctrl["line"], ctrl["tag"], cid))

    unlabeled_buttons = []
    unhidden_icon_svgs = []
    for btn in auditor.buttons:
        attrs = btn["attrs"]
        visible_text = " ".join(btn["text"].split())
        is_icon_or_symbol = (not visible_text) or (
            len(visible_text) <= 2 and not any(ch.isalnum() for ch in visible_text)
        )
        aria_label = attrs.get("aria-label", "").strip()
        aria_labelledby = attrs.get("aria-labelledby", "").strip()
        if is_icon_or_symbol:
            if not aria_label and not aria_labelledby:
                unlabeled_buttons.append(
                    (btn["line"], attrs.get("id", ""), visible_text)
                )
            if btn["has_svg"] and any(val != "true" for val in btn["svg_aria_hidden"]):
                unhidden_icon_svgs.append((btn["line"], attrs.get("id", "")))

    return {
        "duplicate_ids": duplicate_ids,
        "unassociated_form_labels": unassociated_form_labels,
        "unlabeled_controls": unlabeled_controls,
        "unlabeled_buttons": unlabeled_buttons,
        "unhidden_icon_svgs": unhidden_icon_svgs,
    }


class TestDesktopUiAccessibility(unittest.TestCase):
    """Regression suite for HUGUR Studio semantic HTML & accessible DOM helpers."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        cls.app_js_text = read_desktop_ui_js()
        cls.mcp_js_text = MCP_HOST_JS.read_text(encoding="utf-8")
        cls.audit = audit_html(cls.html_text)

    def test_no_duplicate_ids_in_index_html(self) -> None:
        self.assertEqual(
            self.audit["duplicate_ids"],
            [],
            f"Duplicate IDs found in index.html: {self.audit['duplicate_ids']}",
        )

    def test_all_form_labels_have_valid_for_target(self) -> None:
        self.assertEqual(
            self.audit["unassociated_form_labels"],
            [],
            f"Unassociated .form-label elements: {self.audit['unassociated_form_labels']}",
        )

    def test_all_form_controls_have_accessible_names(self) -> None:
        self.assertEqual(
            self.audit["unlabeled_controls"],
            [],
            f"Unlabeled form controls in index.html: {self.audit['unlabeled_controls']}",
        )

    def test_all_icon_buttons_labeled_and_svgs_hidden(self) -> None:
        self.assertEqual(
            self.audit["unlabeled_buttons"],
            [],
            f"Unlabeled icon/symbol buttons: {self.audit['unlabeled_buttons']}",
        )
        self.assertEqual(
            self.audit["unhidden_icon_svgs"],
            [],
            f"Icon button SVGs missing aria-hidden='true': {self.audit['unhidden_icon_svgs']}",
        )

    def test_both_api_key_visibility_toggles_unique_and_accessible(self) -> None:
        self.assertIn('id="btn-toggle-key-visibility"', self.html_text)
        self.assertIn('id="btn-toggle-modal-key-visibility"', self.html_text)
        self.assertEqual(self.html_text.count('id="btn-toggle-key-visibility"'), 1)
        self.assertEqual(
            self.html_text.count('id="btn-toggle-modal-key-visibility"'), 1
        )
        self.assertIn(
            'document.getElementById("btn-toggle-modal-key-visibility")',
            self.app_js_text,
        )
        self.assertIn('setAttribute("aria-pressed"', self.app_js_text)
        self.assertIn('setAttribute("aria-label"', self.app_js_text)

    def test_shared_dom_builders_used_in_app_js_and_mcp_host(self) -> None:
        self.assertIn("function renderAccessibleIconButtonHtml(", self.app_js_text)
        self.assertIn("function createAccessibleIconButton(", self.app_js_text)
        self.assertIn("function createLabeledField(", self.app_js_text)
        self.assertIn("const HugurDomHelpers = {", self.app_js_text)

        for cls_name in (
            "toast-close",
            "aid-remove-btn",
            "aid-collapse-btn",
            "btn-delete-session",
            "btn-remove-key",
        ):
            self.assertRegex(
                self.app_js_text,
                rf'className:\s*"[^"]*\b{re.escape(cls_name)}\b',
            )

        # Ensure no raw icon-only <button> template strings remain without aria-label
        raw_unlabeled_icon_buttons = []
        for match in re.finditer(
            r"<button\b[^>]*>.*?</button>", self.app_js_text, re.S
        ):
            snippet = match.group(0)
            if "aria-label" in snippet:
                continue
            inner = re.sub(r"^<button\b[^>]*>", "", snippet)
            inner = re.sub(r"</button>$", "", inner)
            text_only = re.sub(r"<[^>]+>", "", inner).strip()
            if not text_only or text_only in ("&times;", "×", "✕", "✖", "+", "-", "−"):
                line_no = self.app_js_text[: match.start()].count("\n") + 1
                raw_unlabeled_icon_buttons.append((line_no, snippet[:120]))
        self.assertEqual(
            raw_unlabeled_icon_buttons,
            [],
            f"Unlabeled dynamic icon buttons in app.js: {raw_unlabeled_icon_buttons}",
        )

        # Verify mcp_app_host.js uses shared labeled select builder with htmlFor/id
        self.assertIn("function _createLabeledSelect(", self.mcp_js_text)
        self.assertIn("labelEl.htmlFor = id;", self.mcp_js_text)
        self.assertIn("selectEl.id = id;", self.mcp_js_text)
        self.assertIn('idPrefix: "mcp-hw-profile-select"', self.mcp_js_text)

    def test_negative_controls_detect_accessibility_violations(self) -> None:
        bad_html = """
        <form>
          <label class="form-label">Broken Label</label>
          <input id="dup-id" type="text" placeholder="Only placeholder" />
          <select id="dup-id"><option>One</option></select>
          <button id="icon-only"><svg><path d="M0 0"/></svg></button>
        </form>
        """
        result = audit_html(bad_html)
        self.assertEqual(len(result["duplicate_ids"]), 1)
        self.assertEqual(len(result["unassociated_form_labels"]), 1)
        self.assertEqual(len(result["unlabeled_controls"]), 2)
        self.assertEqual(len(result["unlabeled_buttons"]), 1)
        self.assertEqual(len(result["unhidden_icon_svgs"]), 1)


if __name__ == "__main__":
    unittest.main()
