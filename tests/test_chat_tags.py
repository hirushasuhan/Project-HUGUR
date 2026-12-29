"""Unit, JS VM, and Playwright E2E tests for multi-label chat tags, sidebar filtering, and Open WebUI tag import."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from desktop import bridge_server
from tests._ui_modules import read_all_ui_modules_source

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
APP_JS = UI_DIR / "app.js"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"
CAPTURE_SCREENSHOTS = os.environ.get("HUGUR_CAPTURE_TAG_SCREENSHOTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _extract_js_function(source: str, func_name: str) -> str:
    """Extracts a top-level JS function declaration from app.js by brace matching."""
    marker = f"function {func_name}("
    start = source.find(marker)
    if start == -1:
        raise ValueError(f"Function {func_name} not found in app.js")
    brace_start = source.find("{", start)
    depth = 0
    in_str: str | None = None
    escaped = False
    for idx in range(brace_start, len(source)):
        ch = source[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise ValueError(f"Unterminated function {func_name}")


class TestChatTagsBackend(unittest.TestCase):
    """Backend tag normalization, Open WebUI meta.tags import, and flat session persistence."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.sessions_dir = Path(self._tmp.name)
        self.mgr = bridge_server.ChatJobManager()
        self.mgr.sessions_dir = self.sessions_dir

    def tearDown(self) -> None:
        self.mgr.shutdown()
        self._tmp.cleanup()

    def test_normalize_chat_tags_bounds_dedup_and_xss_negative_control(self) -> None:
        raw = [
            "  Rust ",
            "rust",
            "BUG FIX",
            "<script>alert(1)</script>",
            "",
            "   ",
            123,
            None,
            "a" * 50,
            *[f"tag-{i}" for i in range(30)],
        ]
        normalized = self.mgr._normalize_chat_tags(raw)
        self.assertLessEqual(len(normalized), 20)
        self.assertEqual(normalized[0], "rust")
        self.assertEqual(normalized[1], "bug-fix")
        self.assertEqual(normalized[2], "scriptalert1script")
        self.assertEqual(normalized[3], "a" * 32)
        self.assertEqual(len(set(normalized)), len(normalized))
        for tag in normalized:
            self.assertLessEqual(len(tag), 32)
            self.assertEqual(tag, tag.lower())
            self.assertNotIn("<", tag)
            self.assertNotIn(">", tag)

    def test_open_webui_import_preserves_meta_tags_and_chat_tags_fallback(self) -> None:
        owui_items = [
            {
                "id": "owui_meta_tags_1",
                "title": "Rust Architecture",
                "created_at": 1710000000,
                "updated_at": 1710000100,
                "meta": {"tags": ["Rust", "Architecture", "  rust  ", "Ollama"]},
                "chat": {
                    "title": "Rust Architecture",
                    "history": {
                        "currentId": "m2",
                        "messages": {
                            "m1": {
                                "id": "m1",
                                "parentId": None,
                                "childrenIds": ["m2"],
                                "role": "user",
                                "content": "Review async traits",
                            },
                            "m2": {
                                "id": "m2",
                                "parentId": "m1",
                                "childrenIds": [],
                                "role": "assistant",
                                "content": "Use AFIT or boxed futures.",
                            },
                        },
                    },
                },
            },
            {
                "id": "owui_chat_tags_fallback_2",
                "title": "Fallback Chat Tags",
                "created_at": 1710000200,
                "chat": {
                    "tags": ["BugFix", "Local LLM"],
                    "messages": [
                        {"role": "user", "content": "Fix timeout"},
                        {"role": "assistant", "content": "Increase read timeout"},
                    ],
                },
            },
        ]
        result = self.mgr.import_sessions_batch(owui_items, conflict_mode="overwrite")
        self.assertTrue(result["success"])
        self.assertEqual(result["imported_count"], 2)
        self.assertEqual(
            result["imported"][0]["tags"], ["rust", "architecture", "ollama"]
        )
        self.assertEqual(result["imported"][1]["tags"], ["bugfix", "local-llm"])

        flat_1 = self.mgr.load_flat_session("owui_meta_tags_1")
        self.assertIsNotNone(flat_1)
        assert flat_1 is not None
        self.assertEqual(flat_1["tags"], ["rust", "architecture", "ollama"])

        flat_2 = self.mgr.load_flat_session("owui_chat_tags_fallback_2")
        self.assertIsNotNone(flat_2)
        assert flat_2 is not None
        self.assertEqual(flat_2["tags"], ["bugfix", "local-llm"])

    def test_legacy_session_without_tags_loads_cleanly(self) -> None:
        legacy_path = self.sessions_dir / "legacy_no_tags.json"
        legacy_path.write_text(
            json.dumps(
                {
                    "id": "legacy_no_tags",
                    "title": "Old Chat",
                    "messages": [{"role": "user", "text": "hello"}],
                }
            ),
            encoding="utf-8",
        )
        dag = self.mgr.load_or_migrate_session_dag("legacy_no_tags")
        payload = self.mgr._build_flat_session_payload(
            "legacy_no_tags",
            dag,
            existing_data=json.loads(legacy_path.read_text(encoding="utf-8")),
        )
        self.assertEqual(payload["tags"], [])


class TestChatTagsFrontendUnit(unittest.TestCase):
    """JS VM unit tests for tag normalization, tag: search, perf (<50ms for 500 chats), and JSON round-trip."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app_src = read_all_ui_modules_source()

    def _run_node(self, script: str) -> dict[str, Any]:
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(
                f"Node script failed (rc={proc.returncode})\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
            )
        return json.loads(proc.stdout.strip())

    def test_tag_search_multi_select_performance_and_roundtrip(self) -> None:
        fn_names = [
            "normalizeChatTag",
            "normalizeChatTags",
            "extractImportTags",
            "parseChatSearchQuery",
            "matchesChatSearch",
            "getChatSearchSnippet",
            "formatSessionAsJson",
            "formatAllSessionsAsJson",
            "normalizeImportIsoTimestamp",
            "isUnsafeImportSessionId",
            "sanitizeImportSessionId",
            "parseTreeMapConversation",
            "detectAndParseChatImportData",
        ]
        extracted = "\n\n".join(
            _extract_js_function(self.app_src, name) for name in fn_names
        )
        harness = f"""
const vm = require("vm");
const ctx = vm.createContext({{
  CHAT_TAG_MAX_LEN: 32,
  CHAT_TAGS_MAX_PER_SESSION: 20,
  CHAT_TAG_UNTAGGED_FILTER: "__untagged__",
  activeChatTagFilters: new Set(),
  chatFolders: [],
  Date,
  Math,
  Set,
  Map,
  Array,
  Object,
  String,
  Number,
  Boolean,
  JSON,
  RegExp,
  Error,
  console,
}});
vm.runInContext({json.dumps(extracted)}, ctx);

// 1. Normalization bounds & XSS negative control
const norm = ctx.normalizeChatTags([
  "  Rust  ", "RUST", "Bug Fix", "<img onerror=alert(1)>", "a".repeat(50), ...Array.from({{length: 25}}, (_, i) => "t" + i)
]);

// 2. Search with tag:<name>, tag:untagged, text + tag:, and multi-select chips
const sRust = {{ id: "1", title: "Fix timeout", tags: ["rust", "bugfix"], messages: [{{ role: "user", text: "bridge server" }}] }};
const sArch = {{ id: "2", title: "System design", tags: ["architecture"], messages: [{{ role: "user", text: "overview" }}] }};
const sUntagged = {{ id: "3", title: "Scratch notes", messages: [{{ role: "user", text: "plain" }}] }};

const searchChecks = {{
  tagRustMatchesRust: ctx.matchesChatSearch(sRust, "tag:rust", new Set()),
  tagRustExcludesArch: !ctx.matchesChatSearch(sArch, "tag:rust", new Set()),
  tagCombinedMatches: ctx.matchesChatSearch(sRust, "tag:Rust bridge", new Set()),
  tagCombinedExcludes: !ctx.matchesChatSearch(sRust, "tag:rust nonexistent", new Set()),
  tagUntaggedMatchesLegacy: ctx.matchesChatSearch(sUntagged, "tag:untagged", new Set()),
  tagUntaggedExcludesTagged: !ctx.matchesChatSearch(sRust, "tag:untagged", new Set()),
  multiChipOrMatchesRust: ctx.matchesChatSearch(sRust, "", new Set(["rust", "architecture"])),
  multiChipOrMatchesArch: ctx.matchesChatSearch(sArch, "", new Set(["rust", "architecture"])),
  multiChipOrExcludesUntagged: !ctx.matchesChatSearch(sUntagged, "", new Set(["rust", "architecture"])),
  untaggedChipMatchesLegacy: ctx.matchesChatSearch(sUntagged, "", new Set(["__untagged__"])),
  snippetIgnoresTagToken: ctx.getChatSearchSnippet(sRust, "tag:rust bridge", 64).includes("bridge"),
}};

// 3. Performance check: 500 saved chats under 50ms
const fiveHundred = Array.from({{ length: 500 }}, (_, i) => ({{
  id: "s_" + i,
  title: "Conversation " + i,
  tags: i % 5 === 0 ? ["rust", "architecture"] : (i % 3 === 0 ? ["ollama"] : []),
  searchText: "body text for session " + i + " with keywords",
}}));
const t0 = performance.now();
const perfMatches = fiveHundred.filter((s) => ctx.matchesChatSearch(s, "tag:rust keywords", new Set(["rust", "ollama"])));
const elapsedMs = performance.now() - t0;

// 4. HUGUR JSON export & re-import round-trip + Open WebUI meta.tags / chat.tags import
const exportedSingle = JSON.parse(ctx.formatSessionAsJson(sRust));
const reimportedSingle = ctx.detectAndParseChatImportData(exportedSingle, new Set());
const exportedAll = JSON.parse(ctx.formatAllSessionsAsJson([sRust, sUntagged], []));
const reimportedAll = ctx.detectAndParseChatImportData(exportedAll, new Set());

const owuiPayload = [
  {{
    id: "ow1",
    title: "OWUI Tagged",
    created_at: 1710000000,
    meta: {{ tags: ["Rust", "Architecture"] }},
    chat: {{
      messages: [{{ role: "user", content: "hi" }}, {{ role: "assistant", content: "hello" }}],
    }},
  }},
  {{
    id: "ow2",
    title: "OWUI Fallback",
    created_at: 1710000000,
    chat: {{
      tags: ["Ollama"],
      messages: [{{ role: "user", content: "vram" }}],
    }},
  }},
];
const parsedOwui = ctx.detectAndParseChatImportData(owuiPayload, new Set());

console.log(JSON.stringify({{
  norm,
  searchChecks,
  perfMatchCount: perfMatches.length,
  elapsedMs,
  exportedSingleTags: exportedSingle.tags,
  reimportedSingleTags: reimportedSingle.items[0].tags,
  reimportedAllTags: reimportedAll.items.map((it) => it.tags),
  parsedOwuiTags: parsedOwui.items.map((it) => it.tags),
}}));
"""
        out = self._run_node(harness)
        self.assertEqual(len(out["norm"]), 20)
        self.assertEqual(out["norm"][0], "rust")
        self.assertEqual(out["norm"][1], "bug-fix")
        self.assertEqual(out["norm"][3], "a" * 32)
        for key, val in out["searchChecks"].items():
            self.assertTrue(val, f"Expected search check {key} to be True")
        self.assertEqual(out["perfMatchCount"], 100)
        self.assertLess(
            out["elapsedMs"],
            50.0,
            f"Filtering 500 chats took {out['elapsedMs']:.2f}ms (budget: <50ms)",
        )
        self.assertEqual(out["exportedSingleTags"], ["rust", "bugfix"])
        self.assertEqual(out["reimportedSingleTags"], ["rust", "bugfix"])
        self.assertEqual(out["reimportedAllTags"], [["rust", "bugfix"], []])
        self.assertEqual(out["parsedOwuiTags"], [["rust", "architecture"], ["ollama"]])


class _MockDesktopBridgeHandler(SimpleHTTPRequestHandler):
    """Serves `desktop/ui` static assets and mocks `/api/*` endpoints for browser E2E."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            self._send_json(
                {
                    "status": "online",
                    "version": "1.0.0",
                    "internet_enabled": False,
                    "ollama_running": False,
                }
            )
            return
        if path == "/api/system/preflight":
            self._send_json(
                {
                    "success": True,
                    "internet_enabled": False,
                    "ollama_running": False,
                    "models": [],
                    "active_model": "",
                    "projects": [],
                }
            )
            return
        if path.startswith("/api/"):
            self._send_json({"success": True, "items": [], "sessions": []})
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or "0")
        if length > 0:
            self.rfile.read(length)
        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright not available",
)
class TestChatTagsBrowserE2E(unittest.TestCase):
    """Live Chromium E2E tests for tag filter chips, tag: search, header & row popovers, keyboard nav, and XSS guard."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise AssertionError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 is set but Playwright is unavailable"
            )
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockDesktopBridgeHandler)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
        if hasattr(cls, "thread"):
            cls.thread.join(timeout=3)

    def test_tag_filtering_header_and_row_popover_keyboard_and_xss_guard(self) -> None:
        with sync_playwright() as pw:
            launch_kwargs: dict[str, Any] = {
                "headless": True,
                "args": ["--no-sandbox", "--disable-gpu"],
            }
            chrome_path = Path("/usr/bin/google-chrome")
            if chrome_path.is_file():
                launch_kwargs["executable_path"] = str(chrome_path)
            browser = pw.chromium.launch(**launch_kwargs)
            try:
                context = browser.new_context(
                    viewport={"width": 1440, "height": 900},
                    bypass_csp=True,
                )
                page = context.new_page()
                page.goto(
                    f"{self.base_url}/index.html",
                    wait_until="load",
                    timeout=30000,
                )
                page.wait_for_selector("#chat-history-tag-filter-bar", timeout=15000)

                # Dismiss any startup onboarding overlay if present
                page.evaluate(
                    """() => {
                        document.querySelectorAll('.modal-backdrop, [inert]').forEach((el) => {
                            if (el.classList.contains('modal-backdrop')) el.classList.add('hidden');
                            el.removeAttribute('inert');
                        });
                    }"""
                )

                # Seed folders and saved chats (including 3-tag overflow & untagged chat)
                page.evaluate(
                    """() => {
                        chatFolders = [
                            { id: 'folder_core', name: 'Core Engine', parentId: null, isExpanded: true, sortOrder: 0 },
                            { id: 'folder_ops', name: 'Local Ops', parentId: null, isExpanded: true, sortOrder: 1 }
                        ];
                        chatSessions = [
                            {
                                id: 'ses_timeout',
                                title: 'Fix bridge_server timeout',
                                createdAt: '2026-12-20T10:00:00Z',
                                updatedAt: '2026-12-20T12:00:00Z',
                                pinned: false,
                                titleEdited: true,
                                folderId: 'folder_core',
                                tags: ['rust', 'bugfix'],
                                messages: [{ role: 'user', text: 'Investigate bridge timeout' }],
                                _messagesLoaded: true
                            },
                            {
                                id: 'ses_async',
                                title: 'Rust async trait notes',
                                createdAt: '2026-12-20T09:00:00Z',
                                updatedAt: '2026-12-20T11:00:00Z',
                                pinned: false,
                                titleEdited: true,
                                folderId: 'folder_core',
                                tags: ['rust', 'architecture', 'perf'],
                                messages: [{ role: 'user', text: 'Compare async trait patterns' }],
                                _messagesLoaded: true
                            },
                            {
                                id: 'ses_vram',
                                title: 'Ollama VRAM tuning',
                                createdAt: '2026-12-20T08:00:00Z',
                                updatedAt: '2026-12-20T10:00:00Z',
                                pinned: false,
                                titleEdited: true,
                                folderId: 'folder_ops',
                                tags: ['ollama'],
                                messages: [{ role: 'user', text: 'Tune context length' }],
                                _messagesLoaded: true
                            },
                            {
                                id: 'ses_untagged',
                                title: 'Quick scratchpad',
                                createdAt: '2026-12-20T07:00:00Z',
                                updatedAt: '2026-12-20T09:00:00Z',
                                pinned: false,
                                titleEdited: true,
                                folderId: null,
                                messages: [{ role: 'user', text: 'Unlabeled session' }],
                                _messagesLoaded: true
                            }
                        ];
                        activeSessionId = 'ses_timeout';
                        if (typeof currentChatTitle !== 'undefined' && currentChatTitle) {
                            currentChatTitle.textContent = 'Fix bridge_server timeout';
                        }
                        syncChatHeaderTagsUi(chatSessions[0]);
                        renderChatHistorySidebar();
                    }"""
                )

                # 1. Verify row pills: max 2 tags + '+1' overflow on ses_async
                async_tags = page.locator(
                    '.chat-history-item[data-session-id="ses_async"] .chat-history-item-tag'
                ).all_text_contents()
                self.assertEqual(async_tags, ["rust", "architecture", "+1"])

                # 2. Verify header tag button displays 'Tags (2)'
                self.assertEqual(
                    page.locator("#chat-header-tags-label").text_content(), "Tags (2)"
                )

                # 3. Verify sidebar tag filter bar chips
                chips = page.locator(
                    "#chat-history-tag-filter-bar .chat-tag-filter-chip"
                ).all_text_contents()
                self.assertEqual(
                    chips,
                    [
                        "All",
                        "Untagged",
                        "architecture",
                        "bugfix",
                        "ollama",
                        "perf",
                        "rust",
                    ],
                )

                # Keyboard Enter on 'rust' chip retains focus on the recreated 'rust' chip (WCAG 2.4.3)
                rust_chip = page.locator(
                    '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="rust"]'
                )
                rust_chip.focus()
                rust_chip.press("Enter")
                self.assertEqual(
                    page.evaluate(
                        "() => document.activeElement?.dataset?.tagFilter || ''"
                    ),
                    "rust",
                )
                visible_ids = page.locator(".chat-history-item").evaluate_all(
                    "els => els.map(e => e.dataset.sessionId)"
                )
                self.assertEqual(visible_ids, ["ses_timeout", "ses_async"])

                # Escape on active filter chip clears filters and restores focus to '__all__'
                page.keyboard.press("Escape")
                self.assertEqual(
                    page.evaluate(
                        "() => document.activeElement?.dataset?.tagFilter || ''"
                    ),
                    "__all__",
                )
                visible_ids = page.locator(".chat-history-item").evaluate_all(
                    "els => els.map(e => e.dataset.sessionId)"
                )
                self.assertEqual(len(visible_ids), 4)

                # Click 'rust' chip -> filters to ses_timeout & ses_async across folders
                page.locator(
                    '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="rust"]'
                ).click()
                visible_ids = page.locator(".chat-history-item").evaluate_all(
                    "els => els.map(e => e.dataset.sessionId)"
                )
                self.assertEqual(visible_ids, ["ses_timeout", "ses_async"])

                # Multi-select: also click 'ollama' -> shows rust OR ollama across both folders
                page.locator(
                    '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="ollama"]'
                ).click()
                visible_ids = page.locator(".chat-history-item").evaluate_all(
                    "els => els.map(e => e.dataset.sessionId)"
                )
                self.assertEqual(visible_ids, ["ses_timeout", "ses_async", "ses_vram"])

                # Click 'All' to clear chip filter, then click 'Untagged'
                page.locator(
                    '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="__all__"]'
                ).click()
                page.locator(
                    '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="__untagged__"]'
                ).click()
                visible_ids = page.locator(".chat-history-item").evaluate_all(
                    "els => els.map(e => e.dataset.sessionId)"
                )
                self.assertEqual(visible_ids, ["ses_untagged"])

                # Reset to All and test `tag:ollama` in #chat-history-search
                page.locator(
                    '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="__all__"]'
                ).click()
                page.fill("#chat-history-search", "tag:ollama")
                page.wait_for_function(
                    "() => document.querySelectorAll('.chat-history-item').length === 1",
                    timeout=3000,
                )
                visible_ids = page.locator(".chat-history-item").evaluate_all(
                    "els => els.map(e => e.dataset.sessionId)"
                )
                self.assertEqual(visible_ids, ["ses_vram"])
                page.fill("#chat-history-search", "")
                page.wait_for_function(
                    "() => document.querySelectorAll('.chat-history-item').length === 4",
                    timeout=3000,
                )

                # 4. Open chat header tag popover, verify combobox ARIA & contrast, capture screenshots
                page.locator("#btn-chat-header-tags").click()
                page.wait_for_selector("#chat-tag-editor-popover")

                # Verify .chat-tag-input border contrast >= 3.0 in both dark and light themes (WCAG 1.4.11)
                contrast_fn = """() => {
                    const parseRgb = (str) => {
                        const m = str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                        return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
                    };
                    const lum = ([r, g, b]) => {
                        const ch = [r, g, b].map((v) => {
                            const s = v / 255;
                            return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                        });
                        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
                    };
                    const inputEl = document.querySelector('#chat-tag-editor-popover .chat-tag-input');
                    const popEl = document.querySelector('#chat-tag-editor-popover');
                    inputEl.blur();
                    document.documentElement.offsetHeight;
                    if (typeof document.getAnimations === 'function') {
                        document.getAnimations().forEach((a) => { try { a.finish(); } catch (_) {} });
                    }
                    const borderRgb = parseRgb(getComputedStyle(inputEl).borderTopColor);
                    const bgRgb = parseRgb(getComputedStyle(popEl).backgroundColor);
                    const l1 = lum(borderRgb);
                    const l2 = lum(bgRgb);
                    const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                    inputEl.focus();
                    return ratio;
                }"""
                dark_contrast = page.evaluate(contrast_fn)
                self.assertGreaterEqual(dark_contrast, 3.0)
                page.evaluate(
                    "() => document.documentElement.setAttribute('data-theme', 'light')"
                )
                light_contrast = page.evaluate(contrast_fn)
                self.assertGreaterEqual(light_contrast, 3.0)
                page.evaluate(
                    "() => document.documentElement.setAttribute('data-theme', 'dark')"
                )

                if CAPTURE_SCREENSHOTS:
                    page.locator(
                        '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="rust"]'
                    ).click()
                    # Re-open popover for dark mode screenshot
                    page.locator("#btn-chat-header-tags").click()
                    page.wait_for_selector("#chat-tag-editor-popover")
                    page.screenshot(path="/tmp/chat_tags_dark.png")
                    # Switch to light theme for light mode screenshot
                    page.evaluate(
                        "() => document.documentElement.setAttribute('data-theme', 'light')"
                    )
                    page.screenshot(path="/tmp/chat_tags_light.png")
                    page.evaluate(
                        "() => document.documentElement.setAttribute('data-theme', 'dark')"
                    )
                    page.locator(
                        '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="__all__"]'
                    ).click()
                    page.locator("#btn-chat-header-tags").click()
                    page.wait_for_selector("#chat-tag-editor-popover")

                # Verify combobox ARIA wiring on .chat-tag-input and #chat-tag-suggestions-listbox (WCAG 4.1.2)
                tag_input = page.locator("#chat-tag-editor-popover .chat-tag-input")
                self.assertEqual(tag_input.get_attribute("role"), "combobox")
                self.assertEqual(tag_input.get_attribute("aria-autocomplete"), "list")
                self.assertEqual(
                    tag_input.get_attribute("aria-controls"),
                    "chat-tag-suggestions-listbox",
                )
                self.assertEqual(tag_input.get_attribute("aria-expanded"), "true")
                self.assertIsNone(tag_input.get_attribute("aria-activedescendant"))
                self.assertEqual(
                    page.locator("#chat-tag-suggestions-listbox").get_attribute("role"),
                    "listbox",
                )

                # ArrowDown / ArrowUp updates aria-activedescendant & option aria-selected
                tag_input.press("ArrowDown")
                self.assertEqual(
                    tag_input.get_attribute("aria-activedescendant"),
                    "chat-tag-suggestion-option-0",
                )
                self.assertEqual(
                    page.locator("#chat-tag-suggestion-option-0").get_attribute(
                        "aria-selected"
                    ),
                    "true",
                )
                tag_input.press("ArrowDown")
                self.assertEqual(
                    tag_input.get_attribute("aria-activedescendant"),
                    "chat-tag-suggestion-option-1",
                )
                tag_input.press("ArrowUp")
                self.assertEqual(
                    tag_input.get_attribute("aria-activedescendant"),
                    "chat-tag-suggestion-option-0",
                )

                # Typing an already-assigned tag ('rust') collapses suggestions & clears aria-activedescendant
                tag_input.fill("rust")
                self.assertEqual(tag_input.get_attribute("aria-expanded"), "false")
                self.assertIsNone(tag_input.get_attribute("aria-activedescendant"))
                tag_input.fill("")
                self.assertEqual(tag_input.get_attribute("aria-expanded"), "true")

                # Keyboard ArrowDown + Enter selects first suggestion ('architecture') & announces status
                tag_input.press("ArrowDown")
                tag_input.press("Enter")
                self.assertEqual(
                    page.locator("#chat-header-tags-label").text_content(), "Tags (3)"
                )
                self.assertIsNone(tag_input.get_attribute("aria-activedescendant"))
                page.wait_for_function(
                    "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').includes('Added tag architecture')",
                    timeout=3000,
                )

                # Negative control: XSS tag input must sanitize & never inject <img>
                tag_input.fill("<img src=x onerror=alert(1)>")
                tag_input.press("Enter")
                injected_imgs = page.locator("#chat-tag-editor-popover img").count()
                self.assertEqual(injected_imgs, 0)

                # Remove the sanitized XSS tag pill & verify live announcement
                page.locator(
                    '#chat-tag-editor-popover .chat-tag-pill-remove[aria-label^="Remove img"]'
                ).click()
                self.assertEqual(
                    page.locator("#chat-header-tags-label").text_content(), "Tags (3)"
                )
                page.wait_for_function(
                    "() => (document.getElementById('hugur-a11y-live-polite')?.textContent || '').includes('Removed tag img')",
                    timeout=3000,
                )

                # Press Escape -> popover closes & focus returns to #btn-chat-header-tags
                tag_input.press("Escape")
                self.assertEqual(page.locator("#chat-tag-editor-popover").count(), 0)
                active_id = page.evaluate("() => document.activeElement?.id || ''")
                self.assertEqual(active_id, "btn-chat-header-tags")

                # 5. Open tag popover from sidebar row action button (.btn-tag-session), edit tags, & verify Escape focus restoration
                untagged_row = page.locator(
                    '.chat-history-item[data-session-id="ses_untagged"]'
                )
                untagged_row.hover()
                untagged_row.locator(".btn-tag-session").click()
                page.wait_for_selector("#chat-tag-editor-popover")
                row_tag_input = page.locator("#chat-tag-editor-popover .chat-tag-input")
                row_tag_input.fill("release-notes")
                row_tag_input.press("Enter")
                untagged_row_tags = page.locator(
                    '.chat-history-item[data-session-id="ses_untagged"] .chat-history-item-tag'
                ).all_text_contents()
                self.assertEqual(untagged_row_tags, ["release-notes"])

                # Escape after sidebar re-render must restore focus to the rebound .btn-tag-session (not BODY)
                row_tag_input.press("Escape")
                self.assertEqual(page.locator("#chat-tag-editor-popover").count(), 0)
                focused_row_state = page.evaluate(
                    """() => {
                        const el = document.activeElement;
                        const row = el?.closest?.('.chat-history-item');
                        return {
                            isTagBtn: Boolean(el?.classList?.contains('btn-tag-session')),
                            sessionId: row?.dataset?.sessionId || '',
                            expanded: el?.getAttribute?.('aria-expanded') || '',
                        };
                    }"""
                )
                self.assertEqual(
                    focused_row_state,
                    {
                        "isTagBtn": True,
                        "sessionId": "ses_untagged",
                        "expanded": "false",
                    },
                )

                # Edge case: when a tag edit filters the row out of the sidebar, Escape falls back to #btn-chat-header-tags (never BODY)
                page.locator(
                    '#chat-history-tag-filter-bar .chat-tag-filter-chip[data-tag-filter="release-notes"]'
                ).click()
                filtered_row = page.locator(
                    '.chat-history-item[data-session-id="ses_untagged"]'
                )
                filtered_row.hover()
                filtered_row.locator(".btn-tag-session").click()
                page.wait_for_selector("#chat-tag-editor-popover")
                page.locator(
                    '#chat-tag-editor-popover .chat-tag-pill-remove[aria-label="Remove release-notes tag"]'
                ).click()
                self.assertEqual(
                    page.locator(
                        '.chat-history-item[data-session-id="ses_untagged"]'
                    ).count(),
                    0,
                )
                page.locator("#chat-tag-editor-popover .chat-tag-input").press("Escape")
                self.assertEqual(page.locator("#chat-tag-editor-popover").count(), 0)
                fallback_focus_id = page.evaluate(
                    "() => document.activeElement?.id || ''"
                )
                self.assertIn(
                    fallback_focus_id,
                    {"btn-chat-header-tags", "chat-history-search"},
                )

                context.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
