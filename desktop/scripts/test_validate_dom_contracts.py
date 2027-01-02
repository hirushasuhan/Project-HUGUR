#!/usr/bin/env python3
"""Positive and negative-control unit tests for validate_dom_contracts.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from desktop.scripts.validate_dom_contracts import (
    ALLOWED_DYNAMIC_IDS,
    DEFAULT_UI_DIR,
    REPO_ROOT,
    strip_js_comments,
    validate_dom_contracts,
)


def _write_valid_fixture(root: Path) -> Path:
    ui_dir = root / "desktop" / "ui"
    (ui_dir / "modules").mkdir(parents=True)
    (ui_dir / "assets" / "vendor").mkdir(parents=True)
    (ui_dir / "assets" / "openui").mkdir(parents=True)

    (ui_dir / "index.html").write_text(
        (
            "<!DOCTYPE html><html><body>\n"
            '  <div id="app-root"></div>\n'
            '  <button id="btn-submit"></button>\n'
            '  <aside id="drawer-panel"><span class="title"></span></aside>\n'
            "</body></html>\n"
        ),
        encoding="utf-8",
    )
    (ui_dir / "splash.html").write_text(
        (
            "<!DOCTYPE html><html><body>\n"
            '  <div id="splash-status"></div>\n'
            "</body></html>\n"
        ),
        encoding="utf-8",
    )
    (ui_dir / "modules" / "app.js").write_text(
        (
            'const root = document.getElementById("app-root");\n'
            'const btn = _elById("btn-submit");\n'
            'const title = document.querySelector("#drawer-panel .title");\n'
            'const splash = document.getElementById("splash-status");\n'
            'const createdHtml = `<div id="dyn-template-id"></div>`;\n'
            'const createdEl = document.createElement("div");\n'
            'createdEl.id = "dyn-prop-id";\n'
            'createdEl.setAttribute("id", "dyn-attr-id");\n'
            'document.getElementById("dyn-template-id");\n'
            'document.getElementById("dyn-prop-id");\n'
            'document.getElementById("dyn-attr-id");\n'
            'document.getElementById("allowlisted-builder-id");\n'
        ),
        encoding="utf-8",
    )
    # Vendored files with unbacked lookups must be ignored.
    (ui_dir / "assets" / "vendor" / "lib.js").write_text(
        'document.getElementById("vendor-only-id");\n',
        encoding="utf-8",
    )
    (ui_dir / "assets" / "openui" / "bundle.js").write_text(
        'document.querySelector("#openui-only-id");\n',
        encoding="utf-8",
    )
    return ui_dir


class TestValidateDomContracts(unittest.TestCase):
    def test_real_desktop_ui_passes_with_zero_orphans_and_duplicates(self) -> None:
        report = validate_dom_contracts(ui_dir=DEFAULT_UI_DIR, repo_root=REPO_ROOT)
        self.assertTrue(
            report.ok,
            f"Expected desktop/ui DOM contracts to pass, got: "
            f"missing={report.missing_html_files}, "
            f"duplicates={report.duplicate_html_ids}, "
            f"orphans={report.orphaned_lookups}, "
            f"unused_allowlist={report.unused_allowlist_ids}",
        )
        self.assertEqual(len(report.duplicate_html_ids), 0)
        self.assertEqual(len(report.orphaned_lookups), 0)
        self.assertEqual(len(report.unused_allowlist_ids), 0)
        self.assertGreater(len(report.html_ids), 1000)
        self.assertGreater(report.js_files_scanned, 10)
        self.assertEqual(len(ALLOWED_DYNAMIC_IDS), 5)

    def test_valid_synthetic_fixture_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_dir = _write_valid_fixture(root)
            report = validate_dom_contracts(
                ui_dir=ui_dir,
                repo_root=root,
                allowed_dynamic_ids={"allowlisted-builder-id": "test fixture"},
            )
            self.assertTrue(report.ok)
            self.assertEqual(report.js_files_scanned, 1)
            self.assertEqual(len(report.orphaned_lookups), 0)
            self.assertEqual(len(report.duplicate_html_ids), 0)
            self.assertEqual(len(report.unused_allowlist_ids), 0)

    def test_negative_control_orphaned_get_element_by_id_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_dir = _write_valid_fixture(root)
            (ui_dir / "modules" / "stale.js").write_text(
                'const ok = document.getElementById("app-root");\n'
                'const bad = document.getElementById("missing-legacy-btn");\n',
                encoding="utf-8",
            )
            report = validate_dom_contracts(
                ui_dir=ui_dir,
                repo_root=root,
                allowed_dynamic_ids={"allowlisted-builder-id": "test fixture"},
            )
            self.assertFalse(report.ok)
            self.assertEqual(len(report.orphaned_lookups), 1)
            orphan = report.orphaned_lookups[0]
            self.assertEqual(orphan.rel_path, "desktop/ui/modules/stale.js")
            self.assertEqual(orphan.line, 2)
            self.assertEqual(orphan.dom_id, "missing-legacy-btn")

    def test_negative_control_orphaned_query_selector_and_el_by_id_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_dir = _write_valid_fixture(root)
            (ui_dir / "modules" / "stale_qs.js").write_text(
                'const a = document.querySelector("#ghost-panel .inner");\n'
                'const b = _elById("ghost-bridge-el");\n',
                encoding="utf-8",
            )
            report = validate_dom_contracts(
                ui_dir=ui_dir,
                repo_root=root,
                allowed_dynamic_ids={"allowlisted-builder-id": "test fixture"},
            )
            self.assertFalse(report.ok)
            orphan_ids = {(item.dom_id, item.line) for item in report.orphaned_lookups}
            self.assertEqual(
                orphan_ids,
                {("ghost-panel", 1), ("ghost-bridge-el", 2)},
            )

    def test_negative_control_duplicate_html_id_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_dir = _write_valid_fixture(root)
            (ui_dir / "index.html").write_text(
                (
                    "<!DOCTYPE html><html><body>\n"
                    '  <div id="app-root"></div>\n'
                    '  <button id="btn-submit"></button>\n'
                    '  <aside id="drawer-panel"></aside>\n'
                    '  <div id="app-root"></div>\n'
                    "</body></html>\n"
                ),
                encoding="utf-8",
            )
            report = validate_dom_contracts(
                ui_dir=ui_dir,
                repo_root=root,
                allowed_dynamic_ids={"allowlisted-builder-id": "test fixture"},
            )
            self.assertFalse(report.ok)
            self.assertEqual(len(report.duplicate_html_ids), 1)
            dup = report.duplicate_html_ids[0]
            self.assertEqual(dup.dom_id, "app-root")
            self.assertEqual(dup.first_line, 2)
            self.assertEqual(dup.duplicate_line, 5)

    def test_negative_control_stale_allowlist_entry_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_dir = _write_valid_fixture(root)
            report = validate_dom_contracts(
                ui_dir=ui_dir,
                repo_root=root,
                allowed_dynamic_ids={
                    "allowlisted-builder-id": "still used",
                    "unused-stale-id": "never queried",
                    "app-root": "already in index.html",
                },
            )
            self.assertFalse(report.ok)
            self.assertEqual(
                report.unused_allowlist_ids,
                ("app-root", "unused-stale-id"),
            )

    def test_comment_stripping_ignores_commented_lookups_and_preserves_lines(
        self,
    ) -> None:
        js_src = (
            '// document.getElementById("commented-line-id");\n'
            "/*\n"
            '  document.getElementById("commented-block-id");\n'
            "*/\n"
            'const url = "https://example.com//not-a-comment";\n'
            "const re = /https?:\\/\\//;\n"
            'const real = document.getElementById("missing-on-line-7");\n'
        )
        stripped = strip_js_comments(js_src)
        self.assertEqual(stripped.count("\n"), js_src.count("\n"))
        self.assertNotIn("commented-line-id", stripped)
        self.assertNotIn("commented-block-id", stripped)
        self.assertIn("https://example.com//not-a-comment", stripped)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ui_dir = _write_valid_fixture(root)
            (ui_dir / "modules" / "comments.js").write_text(js_src, encoding="utf-8")
            report = validate_dom_contracts(
                ui_dir=ui_dir,
                repo_root=root,
                allowed_dynamic_ids={"allowlisted-builder-id": "test fixture"},
            )
            self.assertFalse(report.ok)
            self.assertEqual(len(report.orphaned_lookups), 1)
            self.assertEqual(report.orphaned_lookups[0].dom_id, "missing-on-line-7")
            self.assertEqual(report.orphaned_lookups[0].line, 7)


if __name__ == "__main__":
    unittest.main()
