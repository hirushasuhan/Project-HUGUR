"""Unit, security, and live Chromium E2E tests for sidebar multi-select and batch vault cleanup.

Verifies:
1. Backend ``POST /api/chat/attachments/delete`` batch ``session_ids`` contract:
   - Missing/non-boolean ``confirm`` returns HTTP 403 (``needs_confirmation: True``) and preserves vaults.
   - Empty, non-list, or oversized (>500) ``session_ids`` returns HTTP 400.
   - Path-traversal/invalid IDs are reported in ``failed_session_ids`` without aborting valid sibling deletions.
   - Partial ``OSError`` failure reports ``failed_session_ids`` while preserving ``removed_sessions``.
   - Full batch deletion with ``confirm: true`` removes all target vaults and preserves unselected sessions.
2. Live Chromium sidebar selection mode & bulk workflows:
   - Entering selection mode via ``#btn-select-chat-history`` and via ``Shift``-click on a chat row.
   - ``role="checkbox"`` controls appear, single-row hover buttons hide, and docked bulk bar appears in 228px sidebar.
   - ``Shift``-click range selection across pinned, expanded folders, and ungrouped rows.
   - Keyboard navigation (``Space``, ``Shift+ArrowDown``/``Shift+ArrowUp``, ``Ctrl+A``, ``Escape``) with focus preservation and ``HugurA11y.announceStatus`` announcements.
   - Bulk Move updates ``folderId`` in a single IndexedDB readwrite transaction via ``openMoveToFolderMenu``.
   - Bulk Pin updates ``pinned`` in a single IndexedDB readwrite transaction.
   - Bulk Export downloads valid HUGUR JSON containing only selected non-ephemeral sessions and referenced folders.
   - Bulk Delete requires confirmation modal, deletes in one IndexedDB transaction, switches ``activeSessionId`` if deleted, sends one ``POST /api/chat/attachments/delete`` with ``session_ids`` and ``confirm: true``, and surfaces/clears Retry banner on partial failure.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "research") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "research"))

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def _http_post_json(
    url: str, payload: dict[str, Any], token: str
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    parsed_origin = url.split("/api/", 1)[0]
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-PAI-Token": token,
            "Origin": parsed_origin,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body}
        return exc.code, parsed


class TestBatchVaultDeleteEndpoint(unittest.TestCase):
    """Backend tests for POST /api/chat/attachments/delete with session_ids."""

    def setUp(self) -> None:
        from desktop import attachment_vault, bridge_server

        self._bridge = bridge_server
        self._tmp = tempfile.TemporaryDirectory()
        self._vault_root = Path(self._tmp.name) / "vault"
        self._vault = attachment_vault.AttachmentVault(root_dir=self._vault_root)
        self._vault_patcher = patch.object(
            bridge_server, "get_attachment_vault", return_value=self._vault
        )
        self._vault_patcher.start()

        self._server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self._port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self._base_url = f"http://127.0.0.1:{self._port}"
        self._token = bridge_server.PAI_BRIDGE_TOKEN or "test-bulk-vault-token"
        self._token_patcher = patch.object(
            bridge_server, "PAI_BRIDGE_TOKEN", self._token
        )
        self._token_patcher.start()

    def tearDown(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        self._token_patcher.stop()
        self._vault_patcher.stop()
        self._tmp.cleanup()

    def _seed_session_vault(self, session_id: str) -> Path:
        ses_dir = self._vault._safe_session_dir(session_id, create=True)
        att_dir = ses_dir / "att_0001"
        att_dir.mkdir(parents=True, exist_ok=True)
        (att_dir / "meta.json").write_text('{"ok": true}', encoding="utf-8")
        return ses_dir

    def test_negative_control_batch_delete_requires_explicit_confirm(self) -> None:
        s1 = self._seed_session_vault("batch_sess_1")
        s2 = self._seed_session_vault("batch_sess_2")

        for bad_payload in (
            {"session_ids": ["batch_sess_1", "batch_sess_2"]},
            {"session_ids": ["batch_sess_1", "batch_sess_2"], "confirm": False},
            {"session_ids": ["batch_sess_1", "batch_sess_2"], "confirm": "true"},
        ):
            status, body = _http_post_json(
                f"{self._base_url}/api/chat/attachments/delete",
                bad_payload,
                self._token,
            )
            self.assertEqual(status, 403, f"Expected 403 for {bad_payload}")
            self.assertFalse(body.get("success"))
            self.assertTrue(body.get("needs_confirmation"))

        self.assertTrue(s1.is_dir())
        self.assertTrue(s2.is_dir())

    def test_negative_control_invalid_and_oversized_session_ids_rejected(self) -> None:
        for bad_payload in (
            {"session_ids": [], "confirm": True},
            {"session_ids": "not-a-list", "confirm": True},
            {"session_ids": [f"s_{i}" for i in range(501)], "confirm": True},
        ):
            status, body = _http_post_json(
                f"{self._base_url}/api/chat/attachments/delete",
                bad_payload,
                self._token,
            )
            self.assertEqual(status, 400, f"Expected 400 for {bad_payload}")
            self.assertFalse(body.get("success"))

    def test_batch_delete_success_preserves_unselected_sessions(self) -> None:
        s1 = self._seed_session_vault("keep_me")
        s2 = self._seed_session_vault("del_1")
        s3 = self._seed_session_vault("del_2")

        status, body = _http_post_json(
            f"{self._base_url}/api/chat/attachments/delete",
            {"session_ids": ["del_1", "del_2", "del_1"], "confirm": True},
            self._token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(body.get("success"))
        self.assertEqual(body.get("removed_sessions"), 2)
        self.assertEqual(body.get("failed_session_ids"), [])
        self.assertTrue(s1.is_dir())
        self.assertFalse(s2.exists())
        self.assertFalse(s3.exists())

    def test_batch_delete_partial_failure_and_traversal_isolation(self) -> None:
        s_ok = self._seed_session_vault("del_ok")
        s_fail = self._seed_session_vault("del_fail")

        orig_delete = self._vault.delete_session

        def flaky_delete(sid: str) -> int:
            if sid == "del_fail":
                raise OSError("simulated locked file")
            return orig_delete(sid)

        with patch.object(self._vault, "delete_session", side_effect=flaky_delete):
            status, body = _http_post_json(
                f"{self._base_url}/api/chat/attachments/delete",
                {
                    "session_ids": ["del_ok", "del_fail", "../escape_attempt"],
                    "confirm": True,
                },
                self._token,
            )

        self.assertEqual(status, 200)
        self.assertFalse(body.get("success"))
        self.assertEqual(body.get("removed_sessions"), 1)
        self.assertEqual(
            body.get("failed_session_ids"),
            ["del_fail", "../escape_attempt"],
        )
        self.assertFalse(s_ok.exists())
        self.assertTrue(s_fail.is_dir())


class _MockBulkSidebarHandler(SimpleHTTPRequestHandler):
    """Serves desktop/ui static files and records /api/chat/attachments/delete calls."""

    delete_requests: list[dict[str, Any]] = []
    fail_once_ids: set[str] = set()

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
        if path == "/api/health":
            self._send_json({"status": "ok", "version": "1.5.2"})
        elif path == "/api/system/preflight":
            self._send_json(
                {
                    "ready": True,
                    "ollama_running": True,
                    "models": ["qwen2.5:7b"],
                    "active_model": "qwen2.5:7b",
                }
            )
        elif path == "/api/models":
            self._send_json({"models": [{"name": "qwen2.5:7b", "size": 4_000_000_000}]})
        elif path == "/api/cloud/config":
            self._send_json({"providers": {}, "configured_models": []})
        elif path == "/api/presets":
            self._send_json({"presets": []})
        elif path == "/api/rag/collections":
            self._send_json({"collections": []})
        elif path == "/api/projects":
            self._send_json({"projects": []})
        elif path == "/api/skills":
            self._send_json({"skills": []})
        elif path == "/api/mcp/servers":
            self._send_json({"servers": []})
        elif path == "/api/prompts":
            self._send_json({"prompts": []})
        elif path.startswith("/api/"):
            self._send_json({"ok": True})
        else:
            super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if path == "/api/chat/attachments/delete":
            type(self).delete_requests.append(body)
            if body.get("confirm") is not True:
                self._send_json(
                    {
                        "success": False,
                        "needs_confirmation": True,
                        "error": "Explicit confirmation required",
                    },
                    status=403,
                )
                return
            sids = body.get("session_ids")
            if isinstance(sids, list):
                failed = [sid for sid in sids if sid in type(self).fail_once_ids]
                for sid in failed:
                    type(self).fail_once_ids.discard(sid)
                removed = len(sids) - len(failed)
                self._send_json(
                    {
                        "success": len(failed) == 0,
                        "removed_sessions": removed,
                        "failed_session_ids": failed,
                    }
                )
                return
            self._send_json({"success": True, "removed_attachments": 1})
            return

        self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is required for browser tests",
)
class TestSidebarBulkSelectionBrowser(unittest.TestCase):
    """Live Chromium E2E tests for sidebar selection mode and bulk operations."""

    @classmethod
    def setUpClass(cls) -> None:
        if not HAS_PLAYWRIGHT:
            raise RuntimeError(
                "HUGUR_REQUIRE_BROWSER_TESTS=1 but playwright is not installed"
            )
        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), _MockBulkSidebarHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()
        cls._base_url = f"http://127.0.0.1:{cls._port}"

        cls._pw = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-gpu"],
        }
        chrome_path = Path("/usr/bin/google-chrome")
        if chrome_path.exists():
            launch_kwargs["executable_path"] = str(chrome_path)
        cls._browser = cls._pw.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_browser"):
            cls._browser.close()
        if hasattr(cls, "_pw"):
            cls._pw.stop()
        if hasattr(cls, "_server"):
            cls._server.shutdown()
            cls._server.server_close()
            cls._thread.join(timeout=5)

    def _open_seeded_page(self) -> tuple[Any, Any]:
        _MockBulkSidebarHandler.delete_requests.clear()
        _MockBulkSidebarHandler.fail_once_ids.clear()
        context = self._browser.new_context(
            viewport={"width": 1440, "height": 900},
            bypass_csp=True,
        )
        page = context.new_page()
        page.goto(f"{self._base_url}/index.html", wait_until="load")
        page.wait_for_selector("#chat-history-sidebar", state="visible", timeout=15000)

        # Dismiss any first-run overlays/modals and seed 5 saved sessions + 2 folders + 1 ephemeral session
        page.evaluate(
            """async () => {
                document.querySelectorAll('.modal-backdrop, #onboarding-modal, #first-run-modal').forEach((el) => {
                    el.classList.add('hidden');
                });
                document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));

                await ensureChatHistoryReady();
                const now = Date.now();
                chatFolders = [
                    { id: 'folder_proj', name: 'Project Alpha', parentId: null, isExpanded: true, createdAt: new Date(now - 50000).toISOString(), updatedAt: new Date(now - 50000).toISOString() },
                    { id: 'folder_arch', name: 'Archive', parentId: null, isExpanded: false, createdAt: new Date(now - 40000).toISOString(), updatedAt: new Date(now - 40000).toISOString() },
                ];
                await chatHistoryStore.saveFolders(chatFolders);

                chatSessions = [
                    { id: 'sess_1', title: 'Pinned Architecture Plan', folderId: null, pinned: true, messages: [{ role: 'user', content: 'Plan' }], _messagesLoaded: true, createdAt: new Date(now - 5000).toISOString(), updatedAt: new Date(now - 1000).toISOString() },
                    { id: 'sess_2', title: 'Folder Alpha Notes', folderId: 'folder_proj', pinned: false, messages: [{ role: 'user', content: 'Notes' }], _messagesLoaded: true, createdAt: new Date(now - 4000).toISOString(), updatedAt: new Date(now - 2000).toISOString() },
                    { id: 'sess_3', title: 'Release Checklist', folderId: null, pinned: false, messages: [{ role: 'user', content: 'Checklist' }], _messagesLoaded: true, createdAt: new Date(now - 3000).toISOString(), updatedAt: new Date(now - 3000).toISOString() },
                    { id: 'sess_4', title: 'Performance Profiling', folderId: null, pinned: false, messages: [{ role: 'user', content: 'Perf' }], _messagesLoaded: true, createdAt: new Date(now - 2000).toISOString(), updatedAt: new Date(now - 4000).toISOString() },
                    { id: 'sess_5', title: 'Old Scratchpad', folderId: null, pinned: false, messages: [{ role: 'user', content: 'Old' }], _messagesLoaded: true, createdAt: new Date(now - 1000).toISOString(), updatedAt: new Date(now - 5000).toISOString() },
                    { id: 'sess_hidden', title: 'Collapsed Archive Item', folderId: 'folder_arch', pinned: false, messages: [{ role: 'user', content: 'Hidden' }], _messagesLoaded: true, createdAt: new Date(now - 6000).toISOString(), updatedAt: new Date(now - 6000).toISOString() },
                    { id: 'sess_temp', title: 'Temp Chat', folderId: null, pinned: false, ephemeral: true, messages: [{ role: 'user', content: 'Secret temp' }], _messagesLoaded: true, createdAt: new Date(now).toISOString(), updatedAt: new Date(now).toISOString() },
                ];
                activeSessionId = 'sess_3';
                await chatHistoryStore.saveSessionsBatch(chatSessions.filter((s) => !s.ephemeral));
                renderChatHistorySidebar();

                // Hook HugurA11y.announceStatus to capture announcements
                window.__recordedAnnouncements = [];
                if (window.HugurA11y && typeof window.HugurA11y.announceStatus === 'function') {
                    const orig = window.HugurA11y.announceStatus.bind(window.HugurA11y);
                    window.HugurA11y.announceStatus = (msg) => {
                        window.__recordedAnnouncements.push(String(msg));
                        return orig(msg);
                    };
                }

                // Track IndexedDB readwrite transaction counts for batch verification
                window.__idbReadwriteTxCount = 0;
                const origTx = IDBDatabase.prototype.transaction;
                IDBDatabase.prototype.transaction = function(storeNames, mode, ...rest) {
                    if (mode === 'readwrite') {
                        window.__idbReadwriteTxCount += 1;
                    }
                    return origTx.call(this, storeNames, mode, ...rest);
                };
            }"""
        )
        return context, page

    def test_selection_mode_shift_range_keyboard_and_screenshots(self) -> None:
        context, page = self._open_seeded_page()
        try:
            # 1. Verify sidebar width stays 228px
            sidebar_box = page.locator("#chat-history-sidebar").bounding_box()
            self.assertIsNotNone(sidebar_box)
            self.assertAlmostEqual(sidebar_box["width"], 228.0, delta=1.0)

            # 2. Shift-click enters selection mode on sess_1 and shows checkboxes + docked bar
            row1_btn = page.locator(
                '.chat-history-item[data-session-id="sess_1"] .chat-history-select-btn'
            )
            row1_btn.click(modifiers=["Shift"])

            self.assertTrue(
                page.locator("#chat-history-sidebar").evaluate(
                    "el => el.classList.contains('selection-mode')"
                )
            )
            self.assertEqual(
                page.locator("#btn-select-chat-history").get_attribute("aria-pressed"),
                "true",
            )
            self.assertTrue(page.locator("#chat-bulk-action-bar").is_visible())
            self.assertEqual(
                page.locator("#chat-bulk-count").inner_text(), "1 selected"
            )
            # Single-row hover buttons are hidden in selection mode
            self.assertFalse(
                page.locator(
                    '.chat-history-item[data-session-id="sess_1"] .chat-history-row-buttons'
                ).is_visible()
            )
            # Checkboxes rendered with role="checkbox"
            self.assertEqual(
                page.locator(
                    '.chat-history-item[data-session-id="sess_1"] [role="checkbox"]'
                ).get_attribute("aria-checked"),
                "true",
            )

            # 3. Shift-click sess_3 selects contiguous range across pinned -> expanded folder -> ungrouped (sess_1, sess_2, sess_3)
            page.locator(
                '.chat-history-item[data-session-id="sess_3"] .chat-history-select-btn'
            ).click(modifiers=["Shift"])
            self.assertEqual(
                page.locator("#chat-bulk-count").inner_text(), "3 selected"
            )
            selected_ids = page.evaluate("() => Array.from(selectedSessionIds).sort()")
            self.assertEqual(selected_ids, ["sess_1", "sess_2", "sess_3"])

            # Capture dark theme screenshot of active selection mode (3 of 5 rows checked)
            page.screenshot(path="/tmp/sidebar_bulk_selection_dark.png")
            # Switch to light theme, flush styles & animations, and capture light theme screenshot
            page.evaluate(
                """() => {
                    document.documentElement.setAttribute('data-theme', 'light');
                    void document.documentElement.offsetHeight;
                    document.getAnimations().forEach((a) => a.finish());
                }"""
            )
            page.screenshot(path="/tmp/sidebar_bulk_selection_light.png")
            page.evaluate(
                """() => {
                    document.documentElement.setAttribute('data-theme', 'dark');
                    void document.documentElement.offsetHeight;
                    document.getAnimations().forEach((a) => a.finish());
                }"""
            )

            # 4. Keyboard navigation: Space toggles, Shift+ArrowDown extends, Ctrl+A selects visible, Escape exits
            page.locator(
                '.chat-history-item[data-session-id="sess_3"] .chat-history-select-btn'
            ).focus()
            page.keyboard.press("Space")
            self.assertEqual(
                page.locator("#chat-bulk-count").inner_text(), "2 selected"
            )
            focused_id = page.evaluate(
                "() => document.activeElement?.dataset?.treeId || ''"
            )
            self.assertEqual(focused_id, "sess_3")

            page.keyboard.press("Shift+ArrowDown")
            self.assertEqual(
                page.locator("#chat-bulk-count").inner_text(), "4 selected"
            )
            focused_id = page.evaluate(
                "() => document.activeElement?.dataset?.treeId || ''"
            )
            self.assertEqual(focused_id, "sess_4")

            page.keyboard.press("Control+a")
            # Visible rows are sess_1..sess_5 (sess_hidden is inside collapsed folder_arch, sess_temp is ephemeral)
            self.assertEqual(
                page.locator("#chat-bulk-count").inner_text(), "5 selected"
            )

            page.keyboard.press("Escape")
            self.assertFalse(page.locator("#chat-bulk-action-bar").is_visible())
            self.assertEqual(
                page.locator("#btn-select-chat-history").get_attribute("aria-pressed"),
                "false",
            )
            focused_after_escape = page.evaluate(
                "() => document.activeElement?.dataset?.treeId || ''"
            )
            self.assertEqual(focused_after_escape, "sess_4")

            announcements = page.evaluate("() => window.__recordedAnnouncements")
            self.assertTrue(any("selected" in msg.lower() for msg in announcements))
            self.assertTrue(any("cancelled" in msg.lower() for msg in announcements))
        finally:
            context.close()

    def test_bulk_move_pin_export_and_delete_with_partial_retry(self) -> None:
        context, page = self._open_seeded_page()
        try:
            # --- Bulk Move (single IDB readwrite transaction) ---
            page.locator("#btn-select-chat-history").click()
            page.locator(
                '.chat-history-item[data-session-id="sess_3"] [role="checkbox"]'
            ).click()
            page.locator(
                '.chat-history-item[data-session-id="sess_4"] [role="checkbox"]'
            ).click()
            self.assertEqual(
                page.locator("#chat-bulk-count").inner_text(), "2 selected"
            )

            page.evaluate("() => { window.__idbReadwriteTxCount = 0; }")
            page.locator("#btn-bulk-move").click()
            page.wait_for_selector(".chat-move-folder-menu", state="visible")
            page.locator(
                '.chat-move-folder-menu [data-target-folder-id="folder_proj"]'
            ).click()

            page.wait_for_function(
                "() => chatSessions.find(s => s.id === 'sess_3')?.folderId === 'folder_proj' && chatSessions.find(s => s.id === 'sess_4')?.folderId === 'folder_proj'"
            )
            move_tx_count = page.evaluate("() => window.__idbReadwriteTxCount")
            self.assertEqual(
                move_tx_count,
                1,
                "Bulk move should use one IndexedDB readwrite transaction",
            )

            # --- Bulk Pin (single IDB readwrite transaction) ---
            page.locator("#btn-select-chat-history").click()
            page.locator(
                '.chat-history-item[data-session-id="sess_3"] [role="checkbox"]'
            ).click()
            page.locator(
                '.chat-history-item[data-session-id="sess_4"] [role="checkbox"]'
            ).click()

            page.evaluate("() => { window.__idbReadwriteTxCount = 0; }")
            page.locator("#btn-bulk-pin").click()
            page.wait_for_function(
                "() => chatSessions.find(s => s.id === 'sess_3')?.pinned === true && chatSessions.find(s => s.id === 'sess_4')?.pinned === true"
            )
            pin_tx_count = page.evaluate("() => window.__idbReadwriteTxCount")
            self.assertEqual(
                pin_tx_count,
                1,
                "Bulk pin should use one IndexedDB readwrite transaction",
            )

            # --- Bulk Export (only selected non-ephemeral sessions + referenced folders) ---
            exported = page.evaluate(
                """async () => {
                    let captured = null;
                    const orig = triggerBlobDownload;
                    triggerBlobDownload = (content, filename, mime) => {
                        captured = { content, filename, mime };
                    };
                    try {
                        await exportSelectedChatSessions();
                    } finally {
                        triggerBlobDownload = orig;
                    }
                    return captured;
                }"""
            )
            self.assertIsNotNone(exported)
            parsed_export = json.loads(exported["content"])
            self.assertEqual(parsed_export["version"], 2)
            exported_ids = sorted(s["id"] for s in parsed_export["sessions"])
            self.assertEqual(exported_ids, ["sess_3", "sess_4"])
            exported_folder_ids = [f["id"] for f in parsed_export["folders"]]
            self.assertEqual(exported_folder_ids, ["folder_proj"])

            # --- Bulk Delete with partial backend vault failure + Retry ---
            _MockBulkSidebarHandler.delete_requests.clear()
            _MockBulkSidebarHandler.fail_once_ids.add("sess_4")

            page.evaluate("() => { window.__idbReadwriteTxCount = 0; }")
            page.locator("#btn-bulk-delete").click()
            # Confirmation modal must appear
            page.wait_for_selector("#pai-dialog-modal:not(.hidden)", state="visible")
            page.locator("#pai-dialog-confirm").click()

            # Wait for sessions to be removed and retry banner to appear
            page.wait_for_selector(
                "#chat-bulk-retry-banner:not(.hidden)", state="visible"
            )
            remaining_ids = page.evaluate(
                "() => chatSessions.filter(s => !s.ephemeral).map(s => s.id)"
            )
            self.assertNotIn("sess_3", remaining_ids)
            self.assertNotIn("sess_4", remaining_ids)
            # Active session (was sess_3) switched cleanly to another remaining session
            new_active = page.evaluate("() => activeSessionId")
            self.assertNotEqual(new_active, "sess_3")
            self.assertIn(new_active, remaining_ids)

            delete_tx_count = page.evaluate("() => window.__idbReadwriteTxCount")
            self.assertEqual(
                delete_tx_count,
                1,
                "Bulk delete should use one IndexedDB readwrite transaction",
            )

            # Exactly one batch request sent with confirm: true
            self.assertEqual(len(_MockBulkSidebarHandler.delete_requests), 1)
            req_body = _MockBulkSidebarHandler.delete_requests[0]
            self.assertTrue(req_body.get("confirm") is True)
            self.assertEqual(
                sorted(req_body.get("session_ids", [])), ["sess_3", "sess_4"]
            )

            # Retry banner mentions sess_4 and clicking Retry succeeds and hides banner
            self.assertIn("sess_4", page.locator("#chat-bulk-retry-text").inner_text())
            page.locator("#btn-bulk-vault-retry").click()
            page.wait_for_selector("#chat-bulk-retry-banner.hidden", state="attached")
            self.assertEqual(len(_MockBulkSidebarHandler.delete_requests), 2)
            self.assertEqual(
                _MockBulkSidebarHandler.delete_requests[1],
                {"session_ids": ["sess_4"], "confirm": True},
            )
        finally:
            context.close()

    def test_keyboard_focus_restoration_and_bulk_link_contrast(self) -> None:
        context, page = self._open_seeded_page()
        try:
            # 1. Shift-click entry via enterChatSelectionMode preserves focus on row button
            page.locator(
                '.chat-history-item[data-session-id="sess_1"] .chat-history-select-btn'
            ).click(modifiers=["Shift"])
            active_info = page.evaluate(
                """() => {
                    const el = document.activeElement;
                    return {
                        tag: el?.tagName || '',
                        className: el?.className || '',
                        treeId: el?.dataset?.treeId || '',
                        sessionId: el?.closest('.chat-history-item')?.dataset?.sessionId || '',
                    };
                }"""
            )
            self.assertEqual(active_info["tag"], "BUTTON")
            self.assertEqual(active_info["treeId"], "sess_1")

            # 2. Shift-click range selection via selectSessionRange preserves focus on target row button
            page.locator(
                '.chat-history-item[data-session-id="sess_3"] .chat-history-select-btn'
            ).click(modifiers=["Shift"])
            active_tree_id = page.evaluate(
                "() => document.activeElement?.dataset?.treeId || ''"
            )
            self.assertEqual(active_tree_id, "sess_3")

            # 3. Pressing Enter on .chat-history-select-btn in selection mode keeps focus on row button (not BODY)
            page.keyboard.press("Enter")
            self.assertEqual(
                page.locator("#chat-bulk-count").inner_text(), "2 selected"
            )
            active_after_enter = page.evaluate(
                """() => ({
                    tag: document.activeElement?.tagName || '',
                    treeId: document.activeElement?.dataset?.treeId || '',
                })"""
            )
            self.assertEqual(active_after_enter["tag"], "BUTTON")
            self.assertEqual(active_after_enter["treeId"], "sess_3")

            # 4. Pressing Space on .chat-history-select-checkbox keeps focus on checkbox (not BODY)
            cb_sess2 = page.locator(
                '.chat-history-item[data-session-id="sess_2"] .chat-history-select-checkbox'
            )
            cb_sess2.focus()
            page.keyboard.press("Space")
            self.assertEqual(
                page.locator(
                    '.chat-history-item[data-session-id="sess_2"] .chat-history-select-checkbox'
                ).get_attribute("aria-checked"),
                "false",
            )
            active_after_cb_space = page.evaluate(
                """() => {
                    const el = document.activeElement;
                    return {
                        tag: el?.tagName || '',
                        isCheckbox: Boolean(el?.classList?.contains('chat-history-select-checkbox')),
                        sessionId: el?.closest('.chat-history-item')?.dataset?.sessionId || '',
                    };
                }"""
            )
            self.assertEqual(active_after_cb_space["tag"], "BUTTON")
            self.assertTrue(active_after_cb_space["isCheckbox"])
            self.assertEqual(active_after_cb_space["sessionId"], "sess_2")

            # 5. Shift-clicking a checkbox keeps focus on that checkbox
            page.locator(
                '.chat-history-item[data-session-id="sess_4"] .chat-history-select-checkbox'
            ).click(modifiers=["Shift"])
            active_after_cb_shift = page.evaluate(
                """() => {
                    const el = document.activeElement;
                    return {
                        isCheckbox: Boolean(el?.classList?.contains('chat-history-select-checkbox')),
                        sessionId: el?.closest('.chat-history-item')?.dataset?.sessionId || '',
                    };
                }"""
            )
            self.assertTrue(active_after_cb_shift["isCheckbox"])
            self.assertEqual(active_after_cb_shift["sessionId"], "sess_4")

            # 6. Special-character session ID works via CSS.escape without throwing
            special_id = 'sess:special."quote"[1]'
            page.evaluate(
                """(sid) => {
                    const now = new Date().toISOString();
                    chatSessions.push({
                        id: sid,
                        title: 'Special Selector Session',
                        folderId: null,
                        pinned: false,
                        messages: [{ role: 'user', content: 'Special' }],
                        _messagesLoaded: true,
                        createdAt: now,
                        updatedAt: now,
                    });
                    renderChatHistorySidebar();
                }""",
                special_id,
            )
            page.evaluate(
                """(sid) => {
                    const cb = document.querySelector(
                        `[data-session-id="${CSS.escape(sid)}"] .chat-history-select-checkbox`
                    );
                    cb?.focus();
                }""",
                special_id,
            )
            page.keyboard.press("Space")
            active_special = page.evaluate(
                """() => {
                    const el = document.activeElement;
                    return {
                        isCheckbox: Boolean(el?.classList?.contains('chat-history-select-checkbox')),
                        sessionId: el?.closest('.chat-history-item')?.dataset?.sessionId || '',
                    };
                }"""
            )
            self.assertTrue(active_special["isCheckbox"])
            self.assertEqual(active_special["sessionId"], special_id)

            # 7. Verify WCAG 2.2 SC 1.4.11 non-text contrast (>= 3.0:1) for .chat-bulk-link-btn in dark & light themes
            contrast_script = """() => {
                function parseRgb(str) {
                    const m = String(str).match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                    if (!m) return null;
                    return [Number(m[1]), Number(m[2]), Number(m[3])];
                }
                function luminance(rgb) {
                    const [r, g, b] = rgb.map((v) => {
                        const s = v / 255;
                        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                    });
                    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
                }
                function contrastRatio(c1, c2) {
                    const l1 = luminance(c1);
                    const l2 = luminance(c2);
                    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
                }
                const bar = document.getElementById('chat-bulk-action-bar');
                const barBg = parseRgb(getComputedStyle(bar).backgroundColor);
                const results = {};
                for (const id of ['btn-bulk-select-all', 'btn-bulk-cancel']) {
                    const btn = document.getElementById(id);
                    const borderRgb = parseRgb(getComputedStyle(btn).borderTopColor);
                    results[id] = {
                        borderRgb,
                        barBg,
                        ratio: Number(contrastRatio(borderRgb, barBg).toFixed(2)),
                    };
                }
                return results;
            }"""
            dark_contrast = page.evaluate(contrast_script)
            for btn_id, info in dark_contrast.items():
                self.assertGreaterEqual(
                    info["ratio"],
                    3.0,
                    f"Dark mode contrast for #{btn_id} below 3.0:1: {info}",
                )
            page.locator("#chat-history-sidebar").screenshot(
                path="/tmp/sidebar_bulk_contrast_dark.png"
            )

            page.evaluate(
                """() => {
                    document.documentElement.setAttribute('data-theme', 'light');
                    void document.documentElement.offsetHeight;
                    document.getAnimations().forEach((a) => a.finish());
                }"""
            )
            light_contrast = page.evaluate(contrast_script)
            for btn_id, info in light_contrast.items():
                self.assertGreaterEqual(
                    info["ratio"],
                    3.0,
                    f"Light mode contrast for #{btn_id} below 3.0:1: {info}",
                )
            page.locator("#chat-history-sidebar").screenshot(
                path="/tmp/sidebar_bulk_contrast_light.png"
            )
            page.evaluate(
                """() => {
                    document.documentElement.setAttribute('data-theme', 'dark');
                    void document.documentElement.offsetHeight;
                    document.getAnimations().forEach((a) => a.finish());
                }"""
            )

            # 8. Exiting selection mode preserves normal single-click session switching
            page.locator("#btn-bulk-cancel").click()
            self.assertFalse(page.locator("#chat-bulk-action-bar").is_visible())
            page.locator(
                '.chat-history-item[data-session-id="sess_4"] .chat-history-select-btn'
            ).click()
            self.assertEqual(page.evaluate("() => activeSessionId"), "sess_4")
            self.assertFalse(page.evaluate("() => chatSelectionMode"))
        finally:
            context.close()


class TestSidebarSelectionFocusAndContrastUnit(unittest.TestCase):
    """Unit tests for sidebar selection focus restoration and bulk link contrast."""

    def test_selection_functions_restore_focus_in_node_vm(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed in this environment")
        harness = r"""
const fs = require("fs");
const vm = require("vm");

const src = fs
  .readFileSync(process.env.APP_JS, "utf8")
  .replace(/^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)/gm, "");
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
  "enterChatSelectionMode",
  "toggleSessionSelected",
  "selectSessionRange",
].map((n) => extractFunction(src, n)).join("\n\n");

const events = [];
const knownTargets = new Set([
  '[data-tree-type="chat"][data-tree-id="s1"]',
  '[data-session-id="s2"] .chat-history-select-checkbox',
  '[data-tree-type="chat"][data-tree-id="s3"]',
]);

const ctx = vm.createContext({
  Set,
  Array,
  Math,
  chatSelectionMode: false,
  selectedSessionIds: new Set(),
  selectionAnchorId: null,
  editingSessionId: null,
  closeAllChatExportMenus: () => {},
  announceSelectionCount: () => events.push("announceSelectionCount"),
  announceChatHistorySearchStatus: (msg) => events.push(`status:${msg}`),
  getVisibleSidebarSessionIds: () => ["s1", "s2", "s3"],
  renderChatHistorySidebar: () => events.push("render"),
  chatHistoryList: {
    querySelector: (sel) => {
      events.push(`query:${sel}`);
      if (!knownTargets.has(sel)) return null;
      return { focus: () => events.push(`focus:${sel}`) };
    },
  },
});
vm.runInContext(bundle, ctx);

ctx.enterChatSelectionMode({
  initialSessionId: "s1",
  restoreFocusSelector: '[data-tree-type="chat"][data-tree-id="s1"]',
});
ctx.toggleSessionSelected("s2", {
  restoreFocusSelector: '[data-session-id="s2"] .chat-history-select-checkbox',
});
ctx.selectSessionRange("s3", {
  restoreFocusSelector: '[data-tree-type="chat"][data-tree-id="s3"]',
});
// Negative control: filtered-out row does not throw
ctx.toggleSessionSelected("s_removed", {
  restoreFocusSelector: '[data-session-id="s_removed"] .chat-history-select-checkbox',
});
// Negative control: omitted selector does not query DOM
const beforeOmitLen = events.length;
ctx.enterChatSelectionMode({ initialSessionId: "s1", announce: false });
const omitSlice = events.slice(beforeOmitLen);

process.stdout.write(JSON.stringify({ events, omitSlice }));
"""
        env = os.environ.copy()
        env["APP_JS"] = str(UI_DIR / "modules" / "chat" / "bulk_select.js")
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
        events = out["events"]

        for selector in (
            '[data-tree-type="chat"][data-tree-id="s1"]',
            '[data-session-id="s2"] .chat-history-select-checkbox',
            '[data-tree-type="chat"][data-tree-id="s3"]',
        ):
            focus_idx = events.index(f"focus:{selector}")
            self.assertGreater(
                focus_idx,
                events.index("render"),
                f"Expected focus after render for {selector}",
            )

        self.assertIn(
            'query:[data-session-id="s_removed"] .chat-history-select-checkbox',
            events,
        )
        self.assertNotIn(
            'focus:[data-session-id="s_removed"] .chat-history-select-checkbox',
            events,
        )
        self.assertFalse(any(e.startswith("query:") for e in out["omitSlice"]))

    def test_bulk_link_btn_uses_border_control_token_and_preserves_focus_ring(
        self,
    ) -> None:
        from tests._ui_modules import read_all_views_css_source

        views_css = read_all_views_css_source()
        match = re.search(r"\.chat-bulk-link-btn\s*\{([^}]+)\}", views_css)
        self.assertIsNotNone(match, "Missing .chat-bulk-link-btn rule in views.css")
        block = match.group(1)
        self.assertIn("border: 1px solid var(--border-control);", block)
        self.assertNotIn("var(--border-subtle)", block)

        focus_match = re.search(
            r"\.chat-bulk-link-btn:focus-visible\s*\{([^}]+)\}", views_css
        )
        self.assertIsNotNone(
            focus_match, "Missing .chat-bulk-link-btn:focus-visible rule in views.css"
        )
        self.assertIn("var(--focus-ring-color)", focus_match.group(1))


if __name__ == "__main__":
    unittest.main()
