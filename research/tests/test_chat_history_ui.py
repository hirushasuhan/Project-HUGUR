"""Automated unit and security negative-control tests for client-side chat history UI.

Executes the real `desktop/ui/app.js` chat history helpers inside Node.js `vm`
and verifies the HTML/JS/CSS contracts for:
  1. Live case-insensitive search across titles and message bodies (`matchesChatSearch`).
  2. Chronological sorting and legacy timestamp fallback (`sortSessionsByUpdatedDesc`).
  3. Export filename sanitization negative controls (`sanitizeExportFilename`).
  4. Base64 image stripping and Markdown/JSON export formatting (`stripBase64ImagesFromMarkdown`,
     `formatSessionAsMarkdown`, `formatSessionAsJson`, `formatAllSessionsAsJson`).
  5. Accessibility attributes, `titleEdited` auto-title guard, XSS escaping, and
     `URL.revokeObjectURL` cleanup in `desktop/ui/{index.html,app.js,style.css}`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
APP_JS = REPO_ROOT / "desktop" / "ui" / "app.js"
INDEX_HTML = REPO_ROOT / "desktop" / "ui" / "index.html"
STYLE_CSS = REPO_ROOT / "desktop" / "ui" / "style.css"

NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const appSrc = fs.readFileSync(process.env.APP_JS, "utf8");

function extractFunction(src, name) {
  const re = new RegExp(`^function ${name}\\(`, "m");
  const m = re.exec(src);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(src.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return src.slice(start, start + endMatch.index + endMatch[0].length);
}

const fns = [
  "getSessionSortTimestamp",
  "sortSessionsByUpdatedDesc",
  "matchesChatSearch",
  "sanitizeExportFilename",
  "stripBase64ImagesFromMarkdown",
  "formatSessionAsMarkdown",
  "formatSessionAsJson",
  "formatAllSessionsAsJson",
];

const bundle = fns.map((n) => extractFunction(appSrc, n)).join("\n\n");
const ctx = vm.createContext({ Date, Number, Array, String, Boolean, JSON, Math });
vm.runInContext(bundle, ctx);

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const fn = ctx[input.fn];
if (typeof fn !== "function") {
  throw new Error(`Extracted symbol is not a function: ${input.fn}`);
}
const result = fn(...input.args);
process.stdout.write(JSON.stringify({ result }));
"""


def _run_js_helper(fn_name: str, *args):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed in this environment")
    env = os.environ.copy()
    env["APP_JS"] = str(APP_JS)
    proc = subprocess.run(
        [node, "-e", NODE_HARNESS],
        input=json.dumps({"fn": fn_name, "args": list(args)}),
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node harness failed for {fn_name} (rc={proc.returncode}):\n"
            f"STDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
    return json.loads(proc.stdout)["result"]


class TestChatHistoryHelpers(unittest.TestCase):
    def test_matches_chat_search_title_body_and_legacy_sessions(self):
        session = {
            "id": "s1",
            "title": "Rust Policy Core Audit",
            "messages": [
                {"role": "user", "text": "Check GGUF admission caps"},
                {"role": "assistant", "text": "Verified 8 MiB scan bound."},
            ],
        }
        self.assertTrue(_run_js_helper("matchesChatSearch", session, ""))
        self.assertTrue(_run_js_helper("matchesChatSearch", session, "   "))
        self.assertTrue(_run_js_helper("matchesChatSearch", session, "policy core"))
        self.assertTrue(_run_js_helper("matchesChatSearch", session, "GGUF"))
        self.assertTrue(_run_js_helper("matchesChatSearch", session, "8 mib"))
        self.assertFalse(
            _run_js_helper("matchesChatSearch", session, "nonexistent-token")
        )

        legacy = {"id": "s_legacy"}
        self.assertTrue(_run_js_helper("matchesChatSearch", legacy, ""))
        self.assertFalse(_run_js_helper("matchesChatSearch", legacy, "anything"))

    def test_sort_sessions_by_updated_desc_with_fallbacks(self):
        older = {"id": "a", "updatedAt": "2026-12-10T10:00:00Z"}
        newer = {"id": "b", "updatedAt": "2026-12-16T10:00:00Z"}
        created_only = {"id": "c", "createdAt": "2026-12-14T10:00:00Z"}
        corrupt = {"id": "d", "updatedAt": "not-a-date"}

        self.assertGreater(_run_js_helper("sortSessionsByUpdatedDesc", older, newer), 0)
        self.assertLess(_run_js_helper("sortSessionsByUpdatedDesc", newer, older), 0)
        self.assertGreater(
            _run_js_helper("sortSessionsByUpdatedDesc", older, created_only), 0
        )
        self.assertEqual(_run_js_helper("getSessionSortTimestamp", corrupt), 0)

    def test_sanitize_export_filename_negative_controls(self):
        traversal = "../../etc/passwd\x00\x1f\x7f"
        cleaned = _run_js_helper("sanitizeExportFilename", traversal)
        self.assertNotIn("/", cleaned)
        self.assertNotIn("\\", cleaned)
        self.assertNotIn("\x00", cleaned)
        self.assertNotIn("\x1f", cleaned)
        self.assertNotIn("\x7f", cleaned)
        self.assertFalse(cleaned.startswith("."))

        win_reserved = 'Q4: <Report> "Draft" | *Final*?'
        cleaned_win = _run_js_helper("sanitizeExportFilename", win_reserved)
        for ch in '<>:"|?*/\\':
            self.assertNotIn(ch, cleaned_win)
        self.assertIn("Q4", cleaned_win)
        self.assertIn("Final", cleaned_win)

        self.assertEqual(
            _run_js_helper("sanitizeExportFilename", "///...***"), "hugur-chat"
        )
        self.assertEqual(
            _run_js_helper("sanitizeExportFilename", "", "custom-fallback"),
            "custom-fallback",
        )

        long_name = "a" * 120
        cleaned_long = _run_js_helper("sanitizeExportFilename", long_name)
        self.assertLessEqual(len(cleaned_long), 64)

    def test_strip_base64_images_and_format_markdown_omits_raw_payloads(self):
        b64_payload = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
        raw_md = (
            f"Before ![diagram](data:image/png;base64,{b64_payload}) "
            f"and inline data:image/jpeg;base64,{b64_payload} after"
        )
        stripped = _run_js_helper("stripBase64ImagesFromMarkdown", raw_md)
        self.assertNotIn(b64_payload, stripped)
        self.assertNotIn("data:image/", stripped)
        self.assertIn("[Image omitted: diagram]", stripped)
        self.assertIn("[image data omitted]", stripped)

        session = {
            "id": "sess_export_1",
            "title": "Architecture Review",
            "createdAt": "2026-12-15T08:00:00Z",
            "updatedAt": "2026-12-16T09:30:00Z",
            # Legacy undefined pinned/titleEdited should work cleanly
            "messages": [
                {
                    "role": "user",
                    "timestamp": "2026-12-16T09:00:00Z",
                    "text": f"Inspect this: ![shot](data:image/png;base64,{b64_payload})",
                    "attachments": [{"name": "diagram.png"}],
                },
                {
                    "role": "assistant",
                    "timestamp": "2026-12-16T09:01:00Z",
                    "is_image": True,
                    "filename": "render.png",
                    "text": f"Caption data:image/png;base64,{b64_payload}",
                },
            ],
        }
        md = _run_js_helper("formatSessionAsMarkdown", session)
        self.assertIn("# Architecture Review", md)
        self.assertIn("- **Pinned:** No", md)
        self.assertIn("## User (2026-12-16T09:00:00Z)", md)
        self.assertIn("## Assistant (2026-12-16T09:01:00Z)", md)
        self.assertIn("_Attachments: diagram.png_", md)
        self.assertIn("_[Generated image: render.png — binary image data omitted]_", md)
        self.assertNotIn(b64_payload, md)
        self.assertNotIn("data:image/", md)

    def test_format_session_and_bulk_json_exports(self):
        s1 = {
            "id": "s1",
            "title": "Pinned Note",
            "createdAt": "2026-12-15T00:00:00Z",
            "updatedAt": "2026-12-16T00:00:00Z",
            "pinned": True,
            "titleEdited": True,
            "messages": [{"role": "user", "text": "Hello"}],
        }
        s2 = {
            "id": "s2",
            "title": "Legacy Note",
            "messages": [],
        }

        single = json.loads(_run_js_helper("formatSessionAsJson", s1))
        self.assertEqual(single["id"], "s1")
        self.assertTrue(single["pinned"])
        self.assertTrue(single["titleEdited"])
        self.assertEqual(len(single["messages"]), 1)
        self.assertTrue(single["exportedAt"])

        bulk = json.loads(_run_js_helper("formatAllSessionsAsJson", [s1, s2]))
        self.assertEqual(bulk["version"], 1)
        self.assertEqual(bulk["sessionCount"], 2)
        self.assertEqual([s["id"] for s in bulk["sessions"]], ["s1", "s2"])


class TestChatHistoryUIContracts(unittest.TestCase):
    def test_index_html_controls_accessibility_and_no_inline_handlers(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        required_ids = (
            "chat-history-search",
            "btn-clear-chat-search",
            "btn-export-all-history",
            "current-chat-title",
            "btn-export-current-chat",
            "chat-header-export-menu",
        )
        for elem_id in required_ids:
            self.assertIn(f'id="{elem_id}"', html, f"Missing #{elem_id} in index.html")

        # Verify aria-label presence on the search/export controls
        for elem_id in (
            "chat-history-search",
            "btn-clear-chat-search",
            "btn-export-all-history",
            "btn-export-current-chat",
        ):
            m = re.search(rf"<[^>]*\bid=\"{re.escape(elem_id)}\"[^>]*>", html)
            self.assertIsNotNone(m, f"Tag not found for #{elem_id}")
            self.assertIn(
                "aria-label=", m.group(0), f"Missing aria-label on #{elem_id}"
            )
            self.assertNotRegex(
                m.group(0), r"\bon[a-z]+\s*=", f"Inline handler on #{elem_id}"
            )

        # #current-chat-title uses its visible title text as its accessible name
        # (WCAG 2.2 SC 2.5.3 Label in Name) and references #current-chat-title-hint
        # via aria-describedby instead of overriding it with a static aria-label.
        title_match = re.search(r'<[^>]*\bid="current-chat-title"[^>]*>', html)
        self.assertIsNotNone(title_match, "Tag not found for #current-chat-title")
        self.assertNotIn(
            "aria-label=",
            title_match.group(0),
            "#current-chat-title must not override visible text with static aria-label",
        )
        self.assertIn(
            'aria-describedby="current-chat-title-hint"',
            title_match.group(0),
            "Missing aria-describedby on #current-chat-title",
        )
        self.assertNotRegex(
            title_match.group(0),
            r"\bon[a-z]+\s*=",
            "Inline handler on #current-chat-title",
        )
        self.assertIn(
            'id="current-chat-title-hint"',
            html,
            "Missing #current-chat-title-hint in index.html",
        )

    def test_app_js_guards_title_edited_escaping_and_blob_revoke(self):
        src = APP_JS.read_text(encoding="utf-8")
        self.assertIn("session.titleEdited = true", src)
        self.assertIn("!session.titleEdited", src)
        self.assertIn("URL.revokeObjectURL", src)
        self.assertIn("escapeHtml(session.title", src)

    def test_style_css_preserves_sidebar_width_and_focus_within_actions(self):
        styles_dir = STYLE_CSS.parent / "styles"
        css_files = [STYLE_CSS] + sorted(styles_dir.glob("*.css"))
        css = "\n".join(p.read_text(encoding="utf-8") for p in css_files)
        self.assertIn("width: 228px;", css)
        self.assertIn(".chat-history-item:focus-within .chat-history-row-buttons", css)


if __name__ == "__main__":
    unittest.main()
