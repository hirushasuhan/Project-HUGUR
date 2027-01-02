"""Focused Desktop CI tests for the unified header Model & Memory popover."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"
JS_TEST_SCRIPT = REPO_ROOT / "tests" / "ui" / "test_header_model_memory_popover_js.js"


class TestHeaderModelMemoryPopover(unittest.TestCase):
    """Validates DOM/CSS invariants and runs the Node behavioral suite."""

    def test_retired_duplicate_controls_absent_and_popover_tokens_present(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        css_paths = [UI_DIR / "style.css", *sorted((UI_DIR / "styles").glob("*.css"))]
        style_css = "\n".join(p.read_text(encoding="utf-8") for p in css_paths)

        self.assertNotIn('id="header-memory-pill"', index_html)
        self.assertNotIn('id="memory-optimizer-modal"', index_html)
        self.assertNotIn('id="btn-models-optimize-ram"', index_html)

        self.assertIn('id="custom-model-trigger"', index_html)
        self.assertIn('aria-controls="custom-model-menu"', index_html)
        self.assertIn('id="custom-model-menu"', index_html)
        self.assertIn('id="popover-hw-profile"', index_html)
        self.assertIn('id="btn-popover-optimize-mem"', index_html)

        # Popover uses standardized z-index token from master overlay layering
        self.assertIn("z-index: var(--z-popover);", style_css)

    def test_header_model_memory_popover_js_behavior(self) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(
            node_bin, "Node.js is required for Desktop CI JS behavioral tests"
        )
        proc = subprocess.run(
            [node_bin, str(JS_TEST_SCRIPT)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"JS behavioral test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("PASS:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
