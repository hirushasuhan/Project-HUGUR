"""Unit tests for tools/check_js_import_boundaries.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_js_import_boundaries as verifier  # noqa: E402


def _write_module(root: Path, rel_path: str, content: str) -> None:
    target = root / "desktop" / "ui" / "modules" / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


class TestCheckJsImportBoundaries(unittest.TestCase):
    """Verify JS ES module layer boundaries, main.js isolation, and SCC/TDZ ratchets."""

    def test_live_repository_passes_with_zero_upward_edges(self) -> None:
        report = verifier.check_js_import_boundaries(REPO_ROOT)
        self.assertTrue(
            report.passed,
            f"Live repo failed JS boundary audit: {[v.format() for v in report.violations]}",
        )
        self.assertEqual(report.upward_edges, 0)
        self.assertEqual(len(report.violations), 0)
        self.assertLessEqual(report.max_scc_size, verifier.MAX_SCC_SIZE)
        self.assertLessEqual(
            report.tdz_circular_bindings, verifier.MAX_TDZ_CIRCULAR_BINDINGS
        )
        self.assertGreaterEqual(report.files_scanned, 37)

    def test_rejects_upward_layer_imports(self) -> None:
        cases = [
            ("state -> client", "state/a.js", "client/b.js", "../client/b.js"),
            ("client -> feature", "client/a.js", "chat/b.js", "../chat/b.js"),
            ("ui -> feature", "ui/a.js", "models/b.js", "../models/b.js"),
            (
                "diagnostics -> feature",
                "diagnostics/a.js",
                "settings/b.js",
                "../settings/b.js",
            ),
            ("compat -> state", "compat/a.js", "state/b.js", "../state/b.js"),
        ]
        for label, src_rel, dst_rel, spec in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _write_module(root, dst_rel, "export const value = 1;\n")
                _write_module(root, src_rel, f'import {{ value }} from "{spec}";\n')
                report = verifier.check_js_import_boundaries(root)
                self.assertFalse(report.passed, f"{label} must fail boundary audit")
                self.assertEqual(report.upward_edges, 1)
                self.assertTrue(
                    any(v.rule == "NO_UPWARD_LAYER_IMPORT" for v in report.violations),
                    f"Expected NO_UPWARD_LAYER_IMPORT for {label}, got {report.violations}",
                )

    def test_rejects_import_of_main_js_composition_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_module(root, "main.js", "export const rootBoot = true;\n")
            _write_module(
                root,
                "chat/feature.js",
                'import { rootBoot } from "../main.js";\nconsole.log(rootBoot);\n',
            )
            report = verifier.check_js_import_boundaries(root)
            self.assertFalse(report.passed)
            self.assertTrue(
                any(v.rule == "NO_MAIN_IMPORT" for v in report.violations),
                f"Expected NO_MAIN_IMPORT violation, got {report.violations}",
            )

    def test_allows_main_js_to_import_any_layer_and_downward_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_module(root, "compat/globals.js", "export const g = 1;\n")
            _write_module(
                root,
                "state/store.js",
                'import { g } from "../compat/globals.js";\nexport const s = g;\n',
            )
            _write_module(
                root,
                "client/bridge.js",
                'import { s } from "../state/store.js";\nexport const c = s;\n',
            )
            _write_module(
                root,
                "ui/drawers.js",
                'import { c } from "../client/bridge.js";\nexport const u = c;\n',
            )
            _write_module(
                root,
                "chat/renderer.js",
                'import { u } from "../ui/drawers.js";\nexport const f = u;\n',
            )
            _write_module(
                root,
                "main.js",
                'import { g } from "./compat/globals.js";\n'
                'import { f } from "./chat/renderer.js";\n'
                "console.log(g, f);\n",
            )
            report = verifier.check_js_import_boundaries(root)
            self.assertTrue(
                report.passed, f"Unexpected violations: {report.violations}"
            )
            self.assertEqual(report.upward_edges, 0)
            self.assertEqual(report.max_scc_size, 0)
            self.assertEqual(report.tdz_circular_bindings, 0)

    def test_scc_size_and_tdz_ratchets_fail_when_exceeded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_module(
                root,
                "chat/a.js",
                'import { bConst } from "./b.js";\nexport const aConst = 1;\nconsole.log(bConst);\n',
            )
            _write_module(
                root,
                "chat/b.js",
                'import { cConst } from "./c.js";\nexport const bConst = 2;\nconsole.log(cConst);\n',
            )
            _write_module(
                root,
                "chat/c.js",
                'import { aConst } from "./a.js";\nexport const cConst = 3;\nconsole.log(aConst);\n',
            )
            report = verifier.check_js_import_boundaries(
                root, max_scc_size=2, max_tdz_circular_bindings=2
            )
            self.assertFalse(report.passed)
            rules = {v.rule for v in report.violations}
            self.assertIn("SCC_SIZE_RATCHET", rules)
            self.assertIn("TDZ_CIRCULAR_BINDINGS_RATCHET", rules)
            self.assertEqual(report.max_scc_size, 3)
            self.assertEqual(report.tdz_circular_bindings, 3)


if __name__ == "__main__":
    unittest.main()
