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
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
APP_JS = get_combined_ui_js_path()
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
  "buildSessionSearchText",
  "getSessionSortTimestamp",
  "sortSessionsByUpdatedDesc",
  "matchesChatSearch",
  "getChatSearchSnippet",
  "renderSearchSnippetHtml",
  "sanitizeExportFilename",
  "stripBase64ImagesFromMarkdown",
  "formatSessionAsMarkdown",
  "formatSessionAsJson",
  "formatAllSessionsAsJson",
];

const escapeHtml = (str) =>
  String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

const bundle =
  "const CHAT_SEARCH_DIGEST_MAX_CHARS = 16384;\n" +
  fns.map((n) => extractFunction(appSrc, n)).join("\n\n");
const ctx = vm.createContext({
  Date,
  Number,
  Array,
  String,
  Boolean,
  JSON,
  Math,
  escapeHtml,
});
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

        unloaded = {
            "id": "s_unloaded",
            "title": "Untitled",
            "messages": None,
            "searchText": "Verified GGUF admission caps for local llama-server.",
            "searchIndexed": True,
        }
        self.assertTrue(_run_js_helper("matchesChatSearch", unloaded, "GGUF admission"))
        self.assertTrue(_run_js_helper("matchesChatSearch", unloaded, "llama-server"))
        self.assertFalse(_run_js_helper("matchesChatSearch", unloaded, "missing-term"))

    def test_build_session_search_text_bounds_and_excludes_non_text_fields(self):
        b64_payload = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
        messages = [
            {
                "role": "user",
                "text": f"Check   GGUF\n\tadmission\ncaps data:image/png;base64,{b64_payload}",
                "thinking": "SECRET_THINKING_SHOULD_NOT_BE_INDEXED",
                "visual_data": {"label": "SECRET_VISUAL_DATA"},
                "teamData": {"response": "SECRET_TEAM_DATA"},
                "openui_state": {"tab": "SECRET_OPENUI_STATE"},
            },
            {
                "role": "assistant",
                "text": "Verified   8 MiB   scan bound.",
                "thinking": "ANOTHER_THINKING_TRACE",
            },
            {
                "role": "system",
                "text": "SYSTEM_ROLE_EXCLUDED",
            },
        ]
        digest = _run_js_helper("buildSessionSearchText", messages)
        self.assertIn("Check GGUF admission caps", digest)
        self.assertIn("Verified 8 MiB scan bound.", digest)
        self.assertNotIn("\n", digest)
        self.assertNotIn("  ", digest)
        self.assertNotIn(b64_payload, digest)
        self.assertNotIn("SECRET_THINKING_SHOULD_NOT_BE_INDEXED", digest)
        self.assertNotIn("SECRET_VISUAL_DATA", digest)
        self.assertNotIn("SECRET_TEAM_DATA", digest)
        self.assertNotIn("SECRET_OPENUI_STATE", digest)
        self.assertNotIn("SYSTEM_ROLE_EXCLUDED", digest)

        huge = [{"role": "user", "text": "word " * 10000}]
        bounded = _run_js_helper("buildSessionSearchText", huge)
        self.assertLessEqual(len(bounded), 16384)
        self.assertGreater(len(bounded), 16000)

    def test_chat_search_snippet_and_xss_escaping_negative_control(self):
        unloaded = {
            "id": "s_unloaded",
            "title": "Architecture Notes",
            "messages": None,
            "searchText": (
                "Introductory notes before the key section. "
                "We verified GGUF admission caps against 8 MiB bounds on startup. "
                "Trailing notes after the match."
            ),
            "searchIndexed": True,
        }
        snippet = _run_js_helper("getChatSearchSnippet", unloaded, "GGUF admission", 64)
        self.assertIn("GGUF admission", snippet)
        self.assertLessEqual(len(snippet), 74)

        xss_snippet = (
            "<img src=x onerror=alert(1)> GGUF admission <script>evil()</script>"
        )
        rendered = _run_js_helper(
            "renderSearchSnippetHtml", xss_snippet, "GGUF admission"
        )
        self.assertNotIn("<img", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered)
        self.assertIn(
            '<strong class="chat-history-snippet-match">GGUF admission</strong>',
            rendered,
        )

    def test_command_palette_matches_unloaded_and_loaded_body_with_snippet(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed in this environment")
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.env.APP_JS, "utf8");
function extractFunction(s, name) {
  const re = new RegExp(`^function ${name}\\(`, "m");
  const m = re.exec(s);
  if (!m) throw new Error(`Function not found: ${name}`);
  const start = m.index;
  const endMatch = /\r?\n\}(?=\r?\n|$)/.exec(s.slice(start));
  if (!endMatch) throw new Error(`Unclosed function: ${name}`);
  return s.slice(start, start + endMatch.index + endMatch[0].length);
}
const bundle = [
  "matchesChatSearch",
  "getChatSearchSnippet",
  "buildCommandPaletteGroups",
].map((n) => extractFunction(src, n)).join("\n\n");

const switched = [];
const ctx = vm.createContext({
  Array, String, Number, Boolean, Math, JSON,
  chatSessions: [
    {
      id: "s_unloaded",
      title: "Old Audit",
      messages: null,
      _messagesLoaded: false,
      searchText: "Discussed GGUF admission caps for local inference.",
      searchIndexed: true,
    },
    {
      id: "s_loaded",
      title: "Active Chat",
      messages: [{ role: "assistant", text: "Another GGUF admission note in memory." }],
      _messagesLoaded: true,
    },
    {
      id: "s_other",
      title: "Unrelated",
      messages: null,
      _messagesLoaded: false,
      searchText: "Nothing relevant here.",
      searchIndexed: true,
    },
  ],
  activeSessionId: "s_loaded",
  currentTab: "chat",
  currentColorMode: "dark",
  headerModelSelect: null,
  activeModel: "auto",
  SLASH_COMMANDS: [],
  ZERO_ARG_SLASH_COMMANDS: new Set(),
  chatInput: { focus() {} },
  isSessionGenerating: () => false,
  getChatDraft: () => "",
  hasChatDraft: () => false,
  switchTab: () => {},
  switchChatSession: (id) => switched.push(id),
  _getActiveSessionId: () => ctx.activeSessionId,
  _getChatSessions: () => ctx.chatSessions,
  _getChatHistoryStore: () => null,
  _paletteHooks: {
    getActiveSessionId: () => ctx.activeSessionId,
    getChatSessions: () => ctx.chatSessions,
    getActiveModel: () => ctx.activeModel,
    getCurrentTab: () => ctx.currentTab,
    getCurrentColorMode: () => ctx.currentColorMode,
    getSlashCommands: () => ctx.SLASH_COMMANDS,
    getZeroArgSlashCommands: () => ctx.ZERO_ARG_SLASH_COMMANDS,
    isSessionGenerating: () => false,
    getChatDraft: () => "",
    hasChatDraft: () => false,
    matchesChatSearch: (...args) => ctx.matchesChatSearch(...args),
    getChatSearchSnippet: (...args) => ctx.getChatSearchSnippet(...args),
    switchTab: () => {},
    switchChatSession: (id) => switched.push(id),
  },
});
vm.runInContext(bundle, ctx);
const groups = ctx.buildCommandPaletteGroups("GGUF admission");
const savedGroup = groups.find((g) => g.title === "Saved Chats");
if (!savedGroup) throw new Error("Saved Chats group missing");
savedGroup.items[0].run();
process.stdout.write(JSON.stringify({
  items: savedGroup.items.map((it) => ({ id: it.id, label: it.label, sub: it.sub || "", meta: it.meta || "" })),
  switched,
}));
"""
        env = os.environ.copy()
        env["APP_JS"] = str(APP_JS)
        proc = subprocess.run(
            [node, "-e", harness],
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=env,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"STDERR: {proc.stderr}")
        out = json.loads(proc.stdout)
        ids = [it["id"] for it in out["items"]]
        self.assertEqual(ids, ["chat:s_unloaded", "chat:s_loaded"])
        self.assertIn("GGUF admission", out["items"][0]["sub"])
        self.assertIn("GGUF admission", out["items"][1]["sub"])
        self.assertEqual(out["switched"], ["s_unloaded"])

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
        self.assertEqual(bulk["version"], 2)
        self.assertEqual(bulk["folderCount"], 0)
        self.assertEqual(bulk["folders"], [])
        self.assertEqual(bulk["sessionCount"], 2)
        self.assertEqual([s["id"] for s in bulk["sessions"]], ["s1", "s2"])
        self.assertIsNone(bulk["sessions"][0]["folderId"])


class TestChatHistoryUIContracts(unittest.TestCase):
    def test_index_html_controls_accessibility_and_no_inline_handlers(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        required_ids = (
            "btn-new-folder",
            "folder-settings-drawer",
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
            "btn-new-folder",
            "folder-settings-drawer",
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
        src = read_desktop_ui_js()
        self.assertIn("session.titleEdited = true", src)
        self.assertIn("!session.titleEdited", src)
        self.assertIn("URL.revokeObjectURL", src)
        self.assertIn("escapeHtml(session.title", src)

    def test_style_css_preserves_sidebar_width_and_focus_within_actions(self):
        styles_dir = STYLE_CSS.parent / "styles"
        css_files = [STYLE_CSS] + sorted(styles_dir.rglob("*.css"))
        css = "\n".join(p.read_text(encoding="utf-8") for p in css_files)
        self.assertIn("width: 228px;", css)
        self.assertIn(".chat-history-item:focus-within .chat-history-row-buttons", css)


if __name__ == "__main__":
    unittest.main()
