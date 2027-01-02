#!/usr/bin/env python3
"""Playwright E2E tests for the unified Cowork Context Hub (Memory & Folders)."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from desktop import bridge_server
from desktop.bridge import lazy as bridge_lazy
from research.auto_memory import AutoMemoryManager
from research.cowork import ConnectedFoldersManager
from research.office_control_plane import OfficeControlPlane
from tools.playwright_test_helper import (
    start_playwright_chromium,
    stop_playwright_chromium,
)


class _CoworkContextHubHarness:
    """Isolated loopback bridge harness with real Personal, Team (PARA), and Cowork folder stores."""

    def __init__(self, tmp_dir: Path) -> None:
        self.tmp_dir = tmp_dir
        self.mem_dir = tmp_dir / "memory"
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_a = tmp_dir / "project-hugur"
        self.workspace_b = tmp_dir / "docs-repo"
        self.workspace_a.mkdir(parents=True, exist_ok=True)
        self.workspace_b.mkdir(parents=True, exist_ok=True)
        self.token = "test-cowork-context-hub-token-0123456789abcdef"

        self.mem_mgr = AutoMemoryManager()
        self.mem_mgr.base_dir = self.mem_dir
        self.office = OfficeControlPlane(office_dir=tmp_dir / "virtual_office")
        (tmp_dir / "cowork").mkdir(parents=True, exist_ok=True)
        self.cowork_folders = ConnectedFoldersManager(
            config_path=tmp_dir / "cowork" / "connected_folders.json"
        )

        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self._patches: list[mock._patch] = []
        self._prev_memory_enabled = True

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
            mock.patch.object(bridge_server, "_office_control", self.office),
            mock.patch.object(
                bridge_lazy, "_connected_folders_mgr", self.cowork_folders
            ),
            mock.patch.object(
                bridge_server, "_connected_folders_mgr", self.cowork_folders
            ),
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


class TestCoworkContextHubBrowserE2E(unittest.TestCase):
    """End-to-end Playwright verification for all 5 Cowork Context Hub acceptance criteria."""

    def test_cowork_context_hub_end_to_end_and_screenshots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            harness = _CoworkContextHubHarness(tmp_dir)
            # Seed Personal and Team (PARA) memories + 1 mounted folder
            harness.mem_mgr.save(
                "project", "test_runner", "Use python3 -m unittest for desktop suites."
            )
            harness.mem_mgr.save(
                "user", "code_style", "Prefer TypeScript strict mode and concise diffs."
            )
            harness.mem_mgr.save(
                "reference",
                "design_tokens",
                "All Studio UI surfaces must use tokens from tokens.css.",
            )
            harness.office.para.save_entry(
                "projects",
                "release-cadence",
                "Ship weekly on Thursdays after CI gates pass.",
                author_role="user",
            )
            harness.office.para.save_entry(
                "areas",
                "security-checklist",
                "Verify X-PAI-Token and symlink containment on all file routes.",
                author_role="user",
            )
            harness.cowork_folders.connect_folder(
                str(harness.workspace_a), "project-hugur"
            )

            host, port = harness.start()
            pw, browser = start_playwright_chromium()
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                bypass_csp=True,
                extra_http_headers={
                    "X-HUGUR-Token": harness.token,
                    "X-PAI-Token": harness.token,
                },
            )
            page = context.new_page()
            try:
                base_url = f"http://{host}:{port}/"
                page.goto(base_url, wait_until="load", timeout=20000)
                page.wait_for_function(
                    "() => typeof switchTab === 'function' && typeof loadCoworkData === 'function'",
                    timeout=15000,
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

                # Navigate to Cowork -> Memory & Folders
                page.evaluate("() => switchTab('cowork')")
                page.wait_for_selector("#cowork-tab-memory", timeout=5000)
                self.assertIn("Memory & Folders", page.inner_text("#cowork-tab-memory"))
                page.click("#cowork-tab-memory")
                page.wait_for_selector(".cowork-memory-row", timeout=5000)

                # Verify Personal tab loaded 3 entries and right rail shows mounted folder
                self.assertEqual(page.locator(".cowork-memory-row").count(), 3)
                self.assertEqual(
                    page.locator(
                        "#cowork-hub-folders-list .cowork-hub-folder-row"
                    ).count(),
                    1,
                )
                self.assertIn(
                    "Active Run Target",
                    page.inner_text("#cowork-hub-folders-list"),
                )

                # Capture primary Cowork Context Hub screenshot (Personal tab)
                page.screenshot(path="/tmp/cowork-context-hub.png")

                # AC 1: Switch to Team (PARA) tab, search, filter, add, edit, delete
                page.click('#cowork-memory-scope-tabs button[data-memory-scope="team"]')
                page.wait_for_selector(
                    '.cowork-memory-row[data-scope="team"]', timeout=5000
                )
                initial_team_count = page.locator(".cowork-memory-row").count()
                self.assertGreaterEqual(initial_team_count, 2)

                # Search in Team scope
                page.fill("#cowork-memory-search", "Thursdays")
                page.wait_for_function(
                    "() => document.querySelectorAll('.cowork-memory-row').length === 1",
                    timeout=5000,
                )
                self.assertEqual(page.locator(".cowork-memory-row").count(), 1)
                page.fill("#cowork-memory-search", "")

                # Category filter in Team scope
                page.click(
                    '#cowork-memory-category-filters button[data-memory-cat="areas"]'
                )
                self.assertEqual(page.locator(".cowork-memory-row").count(), 1)
                page.click('#cowork-memory-category-filters button[data-memory-cat=""]')
                self.assertEqual(
                    page.locator(".cowork-memory-row").count(), initial_team_count
                )

                # Add new Team memory inline
                page.click("#btn-cowork-add-memory")
                page.wait_for_selector("#cowork-memory-form-key-add", timeout=5000)
                page.fill("#cowork-memory-form-key-add", "deploy-window")
                page.select_option("#cowork-memory-form-cat-add", "projects")
                page.fill(
                    "#cowork-memory-form-content-add",
                    "Deploy only between 09:00 and 16:00 UTC.",
                )
                page.click(
                    '#cowork-memory-list form.memory-manager-inline-form button[type="submit"]'
                )
                page.wait_for_selector(
                    '.cowork-memory-row[data-key="deploy-window"]', timeout=5000
                )
                self.assertEqual(
                    page.locator(".cowork-memory-row").count(), initial_team_count + 1
                )

                # Edit the newly added Team memory inline
                page.click(
                    '.cowork-memory-row[data-key="deploy-window"] .btn-memory-edit'
                )
                page.wait_for_selector("#cowork-memory-form-key-edit", timeout=5000)
                page.fill(
                    "#cowork-memory-form-content-edit",
                    "Deploy only between 10:00 and 15:00 UTC with reviewer sign-off.",
                )
                page.click(
                    '#cowork-memory-list form.memory-manager-inline-form button[type="submit"]'
                )
                page.wait_for_selector(
                    '.cowork-memory-row[data-key="deploy-window"]', timeout=5000
                )
                self.assertIn(
                    "reviewer sign-off",
                    page.inner_text('.cowork-memory-row[data-key="deploy-window"]'),
                )

                # Verify global Memory Manager modal reflects the exact same Team entry immediately
                page.evaluate("() => openMemoryManagerModal({ scope: 'team' })")
                page.wait_for_selector(
                    "#memory-manager-modal:not(.hidden)", timeout=5000
                )
                page.wait_for_selector(
                    '.memory-manager-row[data-key="deploy-window"]', timeout=5000
                )
                self.assertIn(
                    "reviewer sign-off",
                    page.inner_text('.memory-manager-row[data-key="deploy-window"]'),
                )
                page.click("#btn-close-memory-manager-modal")
                page.wait_for_selector(
                    "#memory-manager-modal.hidden", state="attached", timeout=5000
                )

                # AC 2: Duplicate key collision warning (Overwrite / Rename)
                page.click("#btn-cowork-add-memory")
                page.wait_for_selector("#cowork-memory-form-key-add", timeout=5000)
                page.fill("#cowork-memory-form-key-add", "deploy-window")
                page.select_option("#cowork-memory-form-cat-add", "projects")
                page.fill(
                    "#cowork-memory-form-content-add",
                    "Updated deploy window after collision confirmation.",
                )
                page.click(
                    '#cowork-memory-list form.memory-manager-inline-form button[type="submit"]'
                )
                page.wait_for_selector(".memory-collision-banner", timeout=5000)
                self.assertIn(
                    "already exists",
                    page.inner_text(".memory-collision-banner"),
                )
                page.screenshot(path="/tmp/cowork-context-hub-collision.png")

                # Click Rename first -> clears warning and focuses key input
                page.click(".btn-memory-rename")
                self.assertEqual(page.locator(".memory-collision-banner").count(), 0)

                # Submit again and click Overwrite -> updates entry in place
                page.click(
                    '#cowork-memory-list form.memory-manager-inline-form button[type="submit"]'
                )
                page.wait_for_selector(".memory-collision-banner", timeout=5000)
                page.click(".btn-memory-overwrite")
                page.wait_for_function(
                    "() => document.querySelector('.cowork-memory-row[data-key=\"deploy-window\"]')?.textContent?.includes('collision confirmation')",
                    timeout=5000,
                )

                # Delete the Team memory and verify count returns to initial_team_count
                page.click(
                    '.cowork-memory-row[data-key="deploy-window"] .btn-memory-delete'
                )
                page.wait_for_selector("#pai-dialog-confirm:not(.hidden)", timeout=5000)
                page.click("#pai-dialog-confirm")
                page.wait_for_function(
                    f"() => document.querySelectorAll('.cowork-memory-row').length === {initial_team_count}",
                    timeout=5000,
                )

                # AC 3: Pause global memory toggle -> paused banner appears + automatic reads/writes blocked
                page.click("#btn-cowork-memory-toggle")
                page.wait_for_selector(
                    "#cowork-memory-paused-banner:not(.hidden)", timeout=5000
                )
                page.screenshot(path="/tmp/cowork-context-hub-paused.png")

                # Verify automatic Team PARA read & write are blocked on backend while paused
                paused_check = page.evaluate(
                    """async () => {
                        const r1 = await fetchBridgeJson('/api/team/para_memory', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ action: 'context', project_name: 'release-cadence' }),
                        });
                        const r2 = await fetchBridgeJson('/api/team/para_memory', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                action: 'save',
                                category: 'projects',
                                key: 'blocked-auto',
                                content: 'Should be blocked while paused',
                                automatic: true,
                            }),
                        });
                        return { r1, r2 };
                    }"""
                )
                self.assertTrue(paused_check["r1"]["data"]["paused"])
                self.assertEqual(paused_check["r1"]["data"]["context"], "")
                self.assertEqual(paused_check["r2"]["status"], 409)

                # Resume memory
                page.click("#btn-cowork-memory-toggle")
                page.wait_for_selector(
                    "#cowork-memory-paused-banner.hidden",
                    state="attached",
                    timeout=5000,
                )

                # AC 4: Mount and disconnect folder from right rail -> all lists + #cowork-run-folder stay in sync
                page.route(
                    "**/api/utils/select_folder",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=f'{{"success": true, "path": {str(harness.workspace_b)!r}}}'.replace(
                            "'", '"'
                        ),
                    ),
                )
                page.click("#btn-cowork-hub-mount-folder")
                page.wait_for_function(
                    "() => document.querySelectorAll('#cowork-hub-folders-list .cowork-hub-folder-row').length === 2",
                    timeout=5000,
                )
                # Verify #cowork-folders-list and #cowork-run-folder updated in the same cycle
                self.assertEqual(
                    page.locator("#cowork-folders-list .cowork-card-item").count(), 2
                )
                run_options = page.evaluate(
                    "() => Array.from(document.querySelectorAll('#cowork-run-folder option')).map(o => o.value)"
                )
                self.assertIn(str(harness.workspace_b), run_options)

                # Disconnect the second folder
                page.click(
                    '#cowork-hub-folders-list .cowork-hub-folder-row[data-folder-id="docs-repo"] .btn-disconnect-folder'
                )
                page.wait_for_selector("#pai-dialog-confirm:not(.hidden)", timeout=5000)
                page.click("#pai-dialog-confirm")
                page.wait_for_function(
                    "() => document.querySelectorAll('#cowork-hub-folders-list .cowork-hub-folder-row').length === 1",
                    timeout=5000,
                )
                run_options_after = page.evaluate(
                    "() => Array.from(document.querySelectorAll('#cowork-run-folder option')).map(o => o.value)"
                )
                self.assertNotIn(str(harness.workspace_b), run_options_after)

                # AC 5: Browse folder connect failure shows inline error + toast + reverts dropdown option
                page.click("#cowork-tab-sessions")
                page.evaluate(
                    "() => document.getElementById('cowork-advanced-panel')?.classList.remove('hidden')"
                )
                page.route(
                    "**/api/cowork/folders/connect",
                    lambda route: route.fulfill(
                        status=500,
                        content_type="application/json",
                        body='{"success": false, "error": "Simulated mount failure"}',
                    ),
                )
                before_val = page.eval_on_selector(
                    "#cowork-run-folder", "el => el.value"
                )
                page.click("#btn-cowork-browse-folder")
                page.wait_for_selector(
                    "#cowork-run-folder-error:not(.hidden)", timeout=5000
                )
                self.assertIn(
                    "Simulated mount failure",
                    page.inner_text("#cowork-run-folder-error"),
                )
                after_val = page.eval_on_selector(
                    "#cowork-run-folder", "el => el.value"
                )
                self.assertEqual(after_val, before_val)
                run_options_failed = page.evaluate(
                    "() => Array.from(document.querySelectorAll('#cowork-run-folder option')).map(o => o.value)"
                )
                self.assertNotIn(str(harness.workspace_b), run_options_failed)
                page.unroute("**/api/cowork/folders/connect")

                # Verify Office Control Drawer PARA summary links directly to Team Memory tab
                page.click("#cowork-tab-sessions")
                page.evaluate(
                    """() => {
                        const btn = document.getElementById('btn-open-team-memory-hub');
                        if (btn) btn.click();
                    }"""
                )
                page.wait_for_selector(
                    "#cowork-subview-memory:not(.hidden)", timeout=5000
                )
                self.assertEqual(
                    page.get_attribute(
                        '#cowork-memory-scope-tabs button[data-memory-scope="team"]',
                        "aria-selected",
                    ),
                    "true",
                )
            finally:
                stop_playwright_chromium(pw, browser)
                harness.stop()


if __name__ == "__main__":
    unittest.main()
