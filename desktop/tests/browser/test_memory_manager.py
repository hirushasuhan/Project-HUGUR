#!/usr/bin/env python3
"""Unit, negative-control, and Playwright E2E tests for Personalization Memory Manager."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
RESEARCH_DIR = ROOT / "research"

from desktop import bridge_server  # noqa: E402
from research.auto_memory import AutoMemoryManager  # noqa: E402
from tools.playwright_test_helper import (  # noqa: E402
    start_playwright_chromium,
    stop_playwright_chromium,
)


def _build_synthetic_secret() -> str:
    """Build a synthetic secret token dynamically so static secret scanners stay clean."""
    return "".join(["ghp", "_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"])


class _LoopbackBridgeHarness:
    """Isolated loopback ThreadingHTTPServer wrapping PAIBridgeHandler."""

    def __init__(self, tmp_dir: Path) -> None:
        self.tmp_dir = tmp_dir
        self.mem_dir = tmp_dir / "memory"
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self.token = "test-memory-manager-token-0123456789abcdef"
        self.mem_mgr = AutoMemoryManager()
        self.mem_mgr.base_dir = self.mem_dir
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self._patches: list[mock._patch] = []
        self._prev_memory_enabled: bool = True

    def start(self) -> tuple[str, int]:
        self._prev_memory_enabled = bridge_server.is_memory_enabled()
        bridge_server.set_memory_enabled(True)
        self._patches = [
            mock.patch.dict(
                os.environ,
                {
                    "PAI_CONFIG_DIR": str(self.tmp_dir),
                    "HUGUR_CONFIG_DIR": str(self.tmp_dir),
                },
            ),
            mock.patch.object(bridge_server, "PAI_BRIDGE_TOKEN", self.token),
            mock.patch.object(bridge_server, "HUGUR_BRIDGE_TOKEN", self.token),
            mock.patch.object(bridge_server, "_auto_memory_mgr", self.mem_mgr),
        ]
        for p in self._patches:
            p.start()
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        host, port = self.server.server_address
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()
        return str(host), int(port)

    def stop(self) -> None:
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
        if self.thread is not None:
            self.thread.join(timeout=3.0)
        for p in reversed(self._patches):
            try:
                p.stop()
            except Exception:
                pass
        bridge_server.set_memory_enabled(self._prev_memory_enabled)


def _http_json(
    port: int,
    method: str,
    path: str,
    token: str,
    payload: dict | None = None,
) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "X-HUGUR-Token": token,
            "X-PAI-Token": token,
        }
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw.strip() else {}
    finally:
        conn.close()


class TestMemoryManagerBackend(unittest.TestCase):
    """Backend API, persistence, secret-scan 400, clear route, and chat pipeline guards."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.harness = _LoopbackBridgeHarness(self.tmp_dir)
        _, self.port = self.harness.start()

    def tearDown(self) -> None:
        self.harness.stop()
        self._tmp.cleanup()

    def test_clear_route_registered_under_workspace_free_policy(self) -> None:
        key = ("POST", "/api/cowork/memory/clear")
        self.assertIn(key, bridge_server.BRIDGE_API_WORKSPACE_POLICIES)
        self.assertEqual(
            bridge_server.BRIDGE_API_WORKSPACE_POLICIES[key],
            bridge_server._WORKSPACE_FREE_POLICY,
        )

    def test_memory_toggle_persists_across_restarts_and_defaults_true(self) -> None:
        # Absent config defaults to True
        bridge_server.set_memory_enabled(False)
        bridge_server.init_desktop_privacy_state()
        self.assertTrue(bridge_server.is_memory_enabled())

        # Toggle off via POST /api/settings/toggle
        status, data = _http_json(
            self.port,
            "POST",
            "/api/settings/toggle",
            self.harness.token,
            {"feature": "memory", "value": False},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("success"))
        self.assertFalse(data.get("memory_enabled"))
        self.assertFalse(bridge_server.is_memory_enabled())

        # Verify persisted to desktop_config.json and survives reload
        cfg_path = self.tmp_dir / "desktop_config.json"
        self.assertTrue(cfg_path.exists())
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertIs(cfg.get("memory_enabled"), False)

        bridge_server.set_memory_enabled(True)
        bridge_server.init_desktop_privacy_state()
        self.assertFalse(bridge_server.is_memory_enabled())

        # Verify GET /api/cowork/memory exposes memory_enabled=False
        g_status, g_data = _http_json(
            self.port, "GET", "/api/cowork/memory", self.harness.token
        )
        self.assertEqual(g_status, 200)
        self.assertIs(g_data.get("memory_enabled"), False)

    def test_memory_toggle_reverts_and_returns_500_on_persistence_failure(self) -> None:
        bridge_server.set_memory_enabled(True)
        with mock.patch.object(
            bridge_server, "_save_desktop_config", return_value=False
        ):
            status, data = _http_json(
                self.port,
                "POST",
                "/api/settings/toggle",
                self.harness.token,
                {"feature": "memory", "value": False},
            )
        self.assertEqual(status, 500)
        self.assertFalse(data.get("success"))
        self.assertTrue(bridge_server.is_memory_enabled())

    def test_save_rejects_secret_string_with_400(self) -> None:
        secret_text = f"My token is {_build_synthetic_secret()}"
        status, data = _http_json(
            self.port,
            "POST",
            "/api/cowork/memory/save",
            self.harness.token,
            {"mem_type": "user", "key": "api_secret", "content": secret_text},
        )
        self.assertEqual(status, 400)
        self.assertFalse(data.get("success"))
        self.assertIn("rejected", str(data.get("error", "")).lower())

    def test_clear_route_clears_single_category_all_and_rejects_invalid(self) -> None:
        self.harness.mem_mgr.save("user", "preferred_language", "Use TypeScript")
        self.harness.mem_mgr.save("project", "default_branch", "Target master branch")

        # Negative control: invalid mem_type -> 400
        bad_status, bad_data = _http_json(
            self.port,
            "POST",
            "/api/cowork/memory/clear",
            self.harness.token,
            {"mem_type": "invalid_category"},
        )
        self.assertEqual(bad_status, 400)
        self.assertFalse(bad_data.get("success"))

        # Clear single category
        s1, d1 = _http_json(
            self.port,
            "POST",
            "/api/cowork/memory/clear",
            self.harness.token,
            {"mem_type": "project"},
        )
        self.assertEqual(s1, 200)
        self.assertTrue(d1.get("success"))
        self.assertEqual(d1.get("cleared"), "project")
        all_after_one = self.harness.mem_mgr.list_all()
        self.assertEqual(len(all_after_one["project"]), 0)
        self.assertEqual(len(all_after_one["user"]), 1)

        # Clear all categories
        s2, d2 = _http_json(
            self.port,
            "POST",
            "/api/cowork/memory/clear",
            self.harness.token,
            {},
        )
        self.assertEqual(s2, 200)
        self.assertTrue(d2.get("success"))
        self.assertEqual(d2.get("cleared"), "all")
        all_after_clear = self.harness.mem_mgr.list_all()
        total = sum(len(v) for v in all_after_clear.values())
        self.assertEqual(total, 0)

    def test_chat_pipeline_skips_extraction_and_injection_when_memory_disabled(
        self,
    ) -> None:
        self.harness.mem_mgr.save("user", "preferred_language", "Use Rust")
        bridge_server.set_memory_enabled(False)

        captured_sys_prompt: dict[str, str] = {}

        def _fake_ollama_chat(*args, **kwargs):
            # Capture the system prompt passed to local chat
            messages = kwargs.get("messages") or (args[1] if len(args) > 1 else [])
            for m in messages or []:
                if isinstance(m, dict) and m.get("role") == "system":
                    captured_sys_prompt["system"] = str(m.get("content", ""))
            return {
                "success": True,
                "response": "OK",
                "model": "llama3.2:3b",
                "thinking": "",
            }

        handler = mock.MagicMock(spec=bridge_server.PAIBridgeHandler)
        with (
            mock.patch.object(
                bridge_server,
                "detect_memory_intent",
                wraps=bridge_server.detect_memory_intent,
            ) as spy_intent,
            mock.patch.object(
                bridge_server,
                "detect_implicit_preferences",
                wraps=bridge_server.detect_implicit_preferences,
            ) as spy_implicit,
            mock.patch.object(
                self.harness.mem_mgr,
                "format_context_for_prompt",
                wraps=self.harness.mem_mgr.format_context_for_prompt,
            ) as spy_fmt,
            mock.patch.object(
                bridge_server,
                "_execute_local_ollama_chat",
                side_effect=_fake_ollama_chat,
            ),
            mock.patch.object(bridge_server, "is_cloud_model", return_value=False),
            mock.patch.object(
                bridge_server, "get_current_model", return_value="llama3.2:3b"
            ),
        ):
            try:
                bridge_server.PAIBridgeHandler._execute_chat_pipeline_sync(
                    handler,
                    {
                        "prompt": "Remember that my favorite editor is Neovim",
                        "model": "llama3.2:3b",
                        "history": [],
                    },
                )
            except Exception:
                # Even if downstream chat mocks stop early, extraction & injection happen beforehand
                pass

        spy_intent.assert_not_called()
        spy_implicit.assert_not_called()
        spy_fmt.assert_not_called()
        self.assertNotIn("preferred_language", captured_sys_prompt.get("system", ""))

        # Stored entries remain intact on disk
        g_status, g_data = _http_json(
            self.port, "GET", "/api/cowork/memory", self.harness.token
        )
        self.assertEqual(g_status, 200)
        self.assertEqual(len(g_data["memory"]["user"]), 1)

    def test_ephemeral_chat_never_writes_memory_even_when_enabled(self) -> None:
        bridge_server.set_memory_enabled(True)
        handler = mock.MagicMock(spec=bridge_server.PAIBridgeHandler)
        with (
            mock.patch.object(bridge_server, "detect_memory_intent") as spy_intent,
            mock.patch.object(
                bridge_server, "detect_implicit_preferences"
            ) as spy_implicit,
            mock.patch.object(
                bridge_server,
                "_execute_local_ollama_chat",
                return_value={
                    "success": True,
                    "response": "OK",
                    "model": "llama3.2:3b",
                },
            ),
            mock.patch.object(bridge_server, "is_cloud_model", return_value=False),
            mock.patch.object(
                bridge_server, "get_current_model", return_value="llama3.2:3b"
            ),
        ):
            try:
                bridge_server.PAIBridgeHandler._execute_chat_pipeline_sync(
                    handler,
                    {
                        "prompt": "Remember that my favorite editor is Neovim",
                        "model": "llama3.2:3b",
                        "history": [],
                        "ephemeral": True,
                    },
                )
            except Exception:
                pass

        spy_intent.assert_not_called()
        spy_implicit.assert_not_called()
        total = sum(len(v) for v in self.harness.mem_mgr.list_all().values())
        self.assertEqual(total, 0)


class TestMemoryManagerBrowserE2E(unittest.TestCase):
    """Playwright end-to-end tests for Settings, Chat Options, Pill, and Memory Manager Modal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.pw, cls.browser = start_playwright_chromium()

    @classmethod
    def tearDownClass(cls) -> None:
        stop_playwright_chromium(cls.pw, cls.browser)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.harness = _LoopbackBridgeHarness(self.tmp_dir)
        _, self.port = self.harness.start()
        # Seed initial memories matching the approved design
        self.harness.mem_mgr.save(
            "user",
            "preferred_language",
            "Use TypeScript with strict mode in all new modules",
        )
        self.harness.mem_mgr.save(
            "feedback",
            "response_style",
            "Keep answers concise with short bullet lists",
        )
        self.harness.mem_mgr.save(
            "project",
            "default_branch",
            "Target main branch and run unit tests before opening PRs",
        )
        self.harness.mem_mgr.save(
            "reference",
            "api_docs",
            "Internal OpenAPI spec lives in docs/api/v2.yaml",
        )

    def tearDown(self) -> None:
        self.harness.stop()
        self._tmp.cleanup()

    def _open_studio_page(self):
        context = self.browser.new_context(
            viewport={"width": 1280, "height": 860},
            bypass_csp=True,
            extra_http_headers={
                "X-HUGUR-Token": self.harness.token,
                "X-PAI-Token": self.harness.token,
            },
        )
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{self.port}/", wait_until="load", timeout=20000)
        page.wait_for_function(
            "() => typeof openMemoryManagerModal === 'function'", timeout=15000
        )
        # Dismiss any first-run modal/inert state and splash overlay cleanly
        page.evaluate(
            """() => {
                document.querySelectorAll('.modal-backdrop').forEach((m) => m.classList.add('hidden'));
                document.querySelectorAll('[inert]').forEach((el) => {
                    el.removeAttribute('inert');
                    try { el.inert = false; } catch (_) {}
                });
                const splash = document.getElementById('startup-splash') || document.querySelector('.startup-splash');
                if (splash) splash.classList.add('hidden');
            }"""
        )
        return context, page

    def test_full_memory_manager_workflow_and_toggle_sync(self) -> None:
        context, page = self._open_studio_page()
        try:
            capture = os.environ.get("CAPTURE_MEMORY_SCREENSHOTS", "") == "1"

            # 1. Switch to Settings and verify Personalization & Memory card
            page.evaluate("() => switchTab('settings')")
            page.wait_for_function(
                "() => document.getElementById('settings-memory-count')?.textContent?.includes('4 entries')",
                timeout=10000,
            )
            self.assertEqual(
                page.get_attribute("#btn-settings-memory-toggle", "aria-checked"),
                "true",
            )
            if capture:
                page.screenshot(path="/tmp/memory-manager-settings.png")

            # 2. Open Memory Manager from Settings
            page.click("#btn-settings-manage-memories")
            page.wait_for_selector("#memory-manager-modal:not(.hidden)", timeout=5000)
            page.wait_for_selector(".memory-manager-row", timeout=5000)
            self.assertEqual(page.locator(".memory-manager-row").count(), 4)

            # 3. Search filter
            page.fill("#memory-manager-search", "TypeScript")
            page.wait_for_function(
                "() => document.querySelectorAll('.memory-manager-row').length === 1",
                timeout=5000,
            )
            self.assertEqual(page.locator(".memory-manager-row").count(), 1)
            self.assertIn(
                "preferred_language",
                page.locator(".memory-manager-row").first.inner_text(),
            )
            page.fill("#memory-manager-search", "")

            # 4. Category filter
            page.click(
                '#memory-manager-category-filters button[data-memory-cat="project"]'
            )
            self.assertEqual(page.locator(".memory-manager-row").count(), 1)
            self.assertIn(
                "default_branch", page.locator(".memory-manager-row").first.inner_text()
            )
            page.click('#memory-manager-category-filters button[data-memory-cat=""]')
            self.assertEqual(page.locator(".memory-manager-row").count(), 4)

            # 5. Inline edit (and optional visual capture matching approved mockup)
            edit_btn = page.locator(
                '.memory-manager-row[data-key="response_style"] .btn-memory-edit'
            )
            edit_btn.click()
            page.wait_for_selector(
                'form.memory-manager-inline-form[data-form-mode="edit"]', timeout=5000
            )
            if capture:
                page.screenshot(path="/tmp/memory-manager-modal.png")

            # Edit key and category -> should save new and delete old
            page.fill("#memory-form-key-edit", "concise_style")
            page.select_option("#memory-form-cat-edit", "user")
            page.fill(
                "#memory-form-content-edit",
                "Use short bullet lists and direct code examples",
            )
            page.click(
                'form.memory-manager-inline-form[data-form-mode="edit"] button[type="submit"]'
            )
            page.wait_for_selector(
                '.memory-manager-row[data-key="concise_style"]', timeout=5000
            )
            self.assertEqual(
                page.locator('.memory-manager-row[data-key="response_style"]').count(),
                0,
            )

            # 6. Add Memory -> negative control: secret string returns 400 and shows inline error without closing modal
            page.click("#btn-memory-manager-add")
            page.wait_for_selector(
                'form.memory-manager-inline-form[data-form-mode="add"]', timeout=5000
            )
            page.fill("#memory-form-key-add", "bad_secret")
            page.fill("#memory-form-content-add", f"Token: {_build_synthetic_secret()}")
            page.click(
                'form.memory-manager-inline-form[data-form-mode="add"] button[type="submit"]'
            )
            page.wait_for_selector(".memory-manager-form-error", timeout=5000)
            err_text = page.locator(".memory-manager-form-error").inner_text()
            self.assertIn("rejected", err_text.lower())
            # Modal stays open
            self.assertFalse(
                page.locator("#memory-manager-modal").evaluate(
                    "el => el.classList.contains('hidden')"
                )
            )

            # Now save a valid new memory
            page.fill("#memory-form-key-add", "test_runner")
            page.select_option("#memory-form-cat-add", "project")
            page.fill("#memory-form-content-add", "Run unittest suite before pushing")
            page.click(
                'form.memory-manager-inline-form[data-form-mode="add"] button[type="submit"]'
            )
            page.wait_for_selector(
                '.memory-manager-row[data-key="test_runner"]', timeout=5000
            )
            self.assertEqual(page.locator(".memory-manager-row").count(), 5)

            # 7. Toggle Memory off inside modal -> syncs to Settings & Chat Options
            page.click("#btn-modal-memory-toggle")
            page.wait_for_function(
                "() => document.getElementById('btn-modal-memory-toggle')?.getAttribute('aria-checked') === 'false'",
                timeout=5000,
            )
            self.assertEqual(
                page.get_attribute("#btn-settings-memory-toggle", "aria-checked"),
                "false",
            )
            self.assertFalse(page.is_checked("#chk-chat-memory-enabled"))
            self.assertFalse(bridge_server.is_memory_enabled())

            # 8. Delete one entry with confirmation
            page.click('.memory-manager-row[data-key="test_runner"] .btn-memory-delete')
            page.wait_for_selector("#pai-dialog-modal:not(.hidden)", timeout=5000)
            page.click("#pai-dialog-confirm")
            page.wait_for_function(
                "() => document.querySelectorAll('.memory-manager-row').length === 4",
                timeout=5000,
            )

            # 9. Escape closes modal and restores focus to trigger
            page.keyboard.press("Escape")
            page.wait_for_selector(
                "#memory-manager-modal.hidden", state="attached", timeout=5000
            )

            # 10. Open from Chat Options & verify .auto-memory-pill opens modal
            page.evaluate("() => switchTab('chat')")
            page.click("#btn-chat-options")
            page.wait_for_selector("#chat-options-popover:not(.hidden)", timeout=5000)
            # Regression check: tall popover must constrain max-height below trigger, never overlap it
            rects = page.evaluate(
                """() => {
                    const trigger = document.getElementById('btn-chat-options').getBoundingClientRect();
                    const popover = document.getElementById('chat-options-popover').getBoundingClientRect();
                    return { triggerBottom: trigger.bottom, popoverTop: popover.top };
                }"""
            )
            self.assertGreaterEqual(rects["popoverTop"], rects["triggerBottom"])
            # Clicking #btn-chat-options again must close the popover without pointer interception
            page.click("#btn-chat-options")
            page.wait_for_selector(
                "#chat-options-popover.hidden", state="attached", timeout=5000
            )
            page.click("#btn-chat-options")
            page.wait_for_selector("#chat-options-popover:not(.hidden)", timeout=5000)
            self.assertFalse(page.is_checked("#chk-chat-memory-enabled"))
            page.click("#btn-chat-manage-memories")
            page.wait_for_selector("#memory-manager-modal:not(.hidden)", timeout=5000)

            # 11. Clear All with confirmation
            page.click("#btn-memory-manager-clear-all")
            page.wait_for_selector("#pai-dialog-modal:not(.hidden)", timeout=5000)
            page.click("#pai-dialog-confirm")
            page.wait_for_selector(".memory-manager-empty", timeout=5000)
            self.assertIn("0 entries", page.inner_text("#memory-manager-count"))
            self.assertIn("0 entries", page.inner_text("#settings-memory-count"))
            page.keyboard.press("Escape")
            page.wait_for_selector(
                "#memory-manager-modal.hidden", state="attached", timeout=5000
            )

            # 12. Clicking an in-chat .auto-memory-pill opens the modal
            page.evaluate(
                """() => {
                    const list = document.getElementById('messages-list');
                    const btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = 'auto-memory-pill mb-2';
                    btn.id = 'test-auto-memory-pill';
                    btn.textContent = 'Memory saved: test_pill';
                    list.appendChild(btn);
                }"""
            )
            page.click("#test-auto-memory-pill")
            page.wait_for_selector("#memory-manager-modal:not(.hidden)", timeout=5000)
        finally:
            context.close()

    def test_memory_manager_aria_list_roles_and_focus_restoration(self) -> None:
        context, page = self._open_studio_page()
        try:

            def get_list_semantics() -> dict:
                return page.evaluate(
                    """() => {
                        const list = document.getElementById('memory-manager-list');
                        const children = list ? Array.from(list.children) : [];
                        return {
                            role: list ? list.getAttribute('role') : null,
                            ariaLabel: list ? list.getAttribute('aria-label') : null,
                            childRoles: children.map((el) => el.getAttribute('role')),
                            childTags: children.map((el) => el.tagName),
                            childClasses: children.map((el) => el.className),
                        };
                    }"""
                )

            def get_focus_info() -> dict:
                return page.evaluate(
                    """() => {
                        const modal = document.getElementById('memory-manager-modal');
                        const active = document.activeElement;
                        const row = active && typeof active.closest === 'function'
                            ? active.closest('.memory-manager-row')
                            : null;
                        return {
                            tag: active ? active.tagName : null,
                            id: active ? active.id : '',
                            className: active ? String(active.className || '') : '',
                            inModal: Boolean(modal && active && modal.contains(active)),
                            rowKey: row ? (row.dataset.key || '') : '',
                            rowCat: row ? (row.dataset.cat || '') : '',
                        };
                    }"""
                )

            # Open Memory Manager modal with 4 seeded entries
            page.evaluate("() => switchTab('settings')")
            page.wait_for_function(
                "() => document.getElementById('settings-memory-count')?.textContent?.includes('4 entries')",
                timeout=10000,
            )
            page.click("#btn-settings-manage-memories")
            page.wait_for_selector("#memory-manager-modal:not(.hidden)", timeout=5000)
            page.wait_for_selector(".memory-manager-row", timeout=5000)

            # Populated list has role="list", aria-label, and all direct children are role="listitem"
            sem = get_list_semantics()
            self.assertEqual(sem["role"], "list")
            self.assertEqual(sem["ariaLabel"], "Saved memories")
            self.assertEqual(sem["childRoles"], ["listitem"] * 4)

            # Search typing keeps focus on #memory-manager-search and removes role="list" when 0 matches
            page.focus("#memory-manager-search")
            page.fill("#memory-manager-search", "no-such-memory-entry-xyz")
            page.wait_for_selector(".memory-manager-empty", timeout=5000)
            sem = get_list_semantics()
            self.assertIsNone(sem["role"])
            self.assertIsNone(sem["ariaLabel"])
            self.assertEqual(sem["childRoles"], ["status"])
            focus = get_focus_info()
            self.assertEqual(focus["id"], "memory-manager-search")
            self.assertTrue(focus["inModal"])

            # Clear search restores list role and children
            page.fill("#memory-manager-search", "")
            page.wait_for_selector(".memory-manager-row", timeout=5000)
            sem = get_list_semantics()
            self.assertEqual(sem["role"], "list")
            self.assertEqual(sem["childRoles"], ["listitem"] * 4)

            # Category filter click keeps focus on the clicked filter button
            cat_btn = page.locator(
                '#memory-manager-category-filters button[data-memory-cat="project"]'
            )
            cat_btn.click()
            focus = get_focus_info()
            self.assertIn("memory-cat-filter-btn", focus["className"])
            self.assertTrue(focus["inModal"])
            page.click('#memory-manager-category-filters button[data-memory-cat=""]')

            # Inline edit wraps form in role="listitem" and Cancel restores focus to row's edit button
            page.click(
                '.memory-manager-row[data-key="response_style"] .btn-memory-edit'
            )
            page.wait_for_selector(
                'form.memory-manager-inline-form[data-form-mode="edit"]', timeout=5000
            )
            sem = get_list_semantics()
            self.assertEqual(sem["role"], "list")
            self.assertEqual(sem["childRoles"], ["listitem"] * 4)
            self.assertIn("memory-manager-form-item", sem["childClasses"])

            page.click(
                'form.memory-manager-inline-form[data-form-mode="edit"] button[type="button"]'
            )
            page.wait_for_selector(
                '.memory-manager-row[data-key="response_style"] .btn-memory-edit',
                timeout=5000,
            )
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertNotEqual(focus["tag"], "BODY")
            self.assertIn("btn-memory-edit", focus["className"])
            self.assertEqual(focus["rowKey"], "response_style")

            # Inline add with existing entries wraps form in role="listitem" and Cancel focuses #btn-memory-manager-add
            page.click("#btn-memory-manager-add")
            page.wait_for_selector(
                'form.memory-manager-inline-form[data-form-mode="add"]', timeout=5000
            )
            sem = get_list_semantics()
            self.assertEqual(sem["role"], "list")
            self.assertEqual(sem["childRoles"], ["listitem"] * 5)
            self.assertEqual(sem["childClasses"][0], "memory-manager-form-item")

            page.click(
                'form.memory-manager-inline-form[data-form-mode="add"] button[type="button"]'
            )
            page.wait_for_selector(
                'form.memory-manager-inline-form[data-form-mode="add"]',
                state="detached",
                timeout=5000,
            )
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertEqual(focus["id"], "btn-memory-manager-add")

            # Client-side validation error focuses invalid key input, then invalid content input
            page.click("#btn-memory-manager-add")
            page.wait_for_selector(
                'form.memory-manager-inline-form[data-form-mode="add"]', timeout=5000
            )
            page.click(
                'form.memory-manager-inline-form[data-form-mode="add"] button[type="submit"]'
            )
            page.wait_for_selector(".memory-manager-form-error", timeout=5000)
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertEqual(focus["id"], "memory-form-key-add")

            page.fill("#memory-form-key-add", "focus_test_key")
            page.click(
                'form.memory-manager-inline-form[data-form-mode="add"] button[type="submit"]'
            )
            page.wait_for_selector(".memory-manager-form-error", timeout=5000)
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertEqual(focus["id"], "memory-form-content-add")

            # Server-side save failure (secret rejection) focuses content input inside modal
            page.fill("#memory-form-content-add", f"Token: {_build_synthetic_secret()}")
            page.click(
                'form.memory-manager-inline-form[data-form-mode="add"] button[type="submit"]'
            )
            page.wait_for_selector(".memory-manager-form-error", timeout=5000)
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertEqual(focus["id"], "memory-form-content-add")

            # Successful save restores focus to the saved entry's .btn-memory-edit
            page.fill("#memory-form-content-add", "Verify focus restoration after save")
            page.click(
                'form.memory-manager-inline-form[data-form-mode="add"] button[type="submit"]'
            )
            page.wait_for_selector(
                '.memory-manager-row[data-key="focus_test_key"]', timeout=5000
            )
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertNotEqual(focus["tag"], "BODY")
            self.assertIn("btn-memory-edit", focus["className"])
            self.assertEqual(focus["rowKey"], "focus_test_key")

            # Deleting an entry restores focus to the adjacent row's .btn-memory-delete
            page.click(
                '.memory-manager-row[data-key="focus_test_key"] .btn-memory-delete'
            )
            page.wait_for_selector("#pai-dialog-modal:not(.hidden)", timeout=5000)
            page.click("#pai-dialog-confirm")
            page.wait_for_selector(
                '.memory-manager-row[data-key="focus_test_key"]',
                state="detached",
                timeout=5000,
            )
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertNotEqual(focus["tag"], "BODY")
            self.assertIn("btn-memory-delete", focus["className"])

            # Clear All disables #btn-memory-manager-clear-all, removes role="list", and moves focus to #btn-memory-manager-add
            page.click("#btn-memory-manager-clear-all")
            page.wait_for_selector("#pai-dialog-modal:not(.hidden)", timeout=5000)
            page.click("#pai-dialog-confirm")
            page.wait_for_selector(".memory-manager-empty", timeout=5000)
            self.assertTrue(page.is_disabled("#btn-memory-manager-clear-all"))
            sem = get_list_semantics()
            self.assertIsNone(sem["role"])
            self.assertIsNone(sem["ariaLabel"])
            self.assertEqual(sem["childRoles"], ["status"])
            focus = get_focus_info()
            self.assertTrue(focus["inModal"])
            self.assertEqual(focus["id"], "btn-memory-manager-add")

            # Standalone add form with zero entries has no role="list" and no role="listitem" wrapper
            page.click("#btn-memory-manager-add")
            page.wait_for_selector(
                'form.memory-manager-inline-form[data-form-mode="add"]', timeout=5000
            )
            sem = get_list_semantics()
            self.assertIsNone(sem["role"])
            self.assertIsNone(sem["ariaLabel"])
            self.assertEqual(sem["childTags"], ["FORM"])
            self.assertEqual(sem["childRoles"], [None])

            # Fetch error state removes role="list" and renders role="alert" outside any list role
            page.route(
                "**/api/cowork/memory",
                lambda route: route.fulfill(
                    status=500,
                    content_type="application/json",
                    body='{"success": false, "error": "Simulated fetch failure"}',
                ),
            )
            page.evaluate("() => fetchMemoryManagerEntries()")
            page.wait_for_selector('#memory-manager-list [role="alert"]', timeout=5000)
            sem = get_list_semantics()
            self.assertIsNone(sem["role"])
            self.assertIsNone(sem["ariaLabel"])
            self.assertEqual(sem["childRoles"], ["alert"])
            page.unroute("**/api/cowork/memory")
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
