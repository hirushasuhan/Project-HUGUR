"""Focused Desktop CI tests for the floating Ctrl+F in-chat find bar."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "desktop" / "ui"
JS_TEST_SCRIPT = REPO_ROOT / "tests" / "ui" / "test_chat_find_bar_js.js"


class TestChatFindBar(unittest.TestCase):
    """Validates DOM/CSS invariants and runs the Node behavioral suite."""

    def test_find_bar_markup_and_tokens_present(self) -> None:
        index_html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        css_paths = [UI_DIR / "style.css", *sorted((UI_DIR / "styles").rglob("*.css"))]
        style_css = "\n".join(p.read_text(encoding="utf-8") for p in css_paths)

        self.assertIn('id="chat-find-bar"', index_html)
        self.assertIn('role="search"', index_html)
        self.assertIn('id="chat-find-input"', index_html)
        self.assertIn('id="chat-find-count"', index_html)
        self.assertIn('id="chat-find-context"', index_html)
        self.assertIn('id="btn-chat-find-prev"', index_html)
        self.assertIn('id="btn-chat-find-next"', index_html)
        self.assertIn('id="btn-chat-find-close"', index_html)

        # Find bar must live inside .chat-main-column above #messages-list
        find_idx = index_html.index('id="chat-find-bar"')
        msg_idx = index_html.index('id="messages-list"')
        col_idx = index_html.index('class="chat-main-column"')
        self.assertLess(col_idx, find_idx)
        self.assertLess(find_idx, msg_idx)

        # CSS invariants: design tokens, floating z-index, and WCAG target size
        self.assertIn(".chat-find-bar {", style_css)
        self.assertIn(".chat-find-context {", style_css)
        self.assertIn("z-index: var(--z-floating);", style_css)
        self.assertIn("mark.chat-find-match {", style_css)
        self.assertIn("mark.chat-find-match.is-active {", style_css)
        self.assertIn("--chat-find-active-bg:", style_css)
        self.assertIn("min-width: var(--target-min-size);", style_css)

    def test_chat_find_bar_js_behavior(self) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(
            node_bin, "Node.js is required for Desktop CI JS behavioral tests"
        )
        proc = subprocess.run(
            [node_bin, str(JS_TEST_SCRIPT)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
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
