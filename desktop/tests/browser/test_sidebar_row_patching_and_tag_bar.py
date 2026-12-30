"""Automated live Chromium regression tests for targeted sidebar row patching and dirty-checked tag filter bar.

Verifies:
1. `switchChatSession` patches `.active` and `aria-current` on only the previous and next
   `.chat-history-item` rows with 0 added/removed row nodes and 0 tag filter bar mutations.
2. `toggleSessionSelected`, `selectSessionRange`, and `toggleSelectAllVisibleSessions` in
   active selection mode patch only affected rows in place, preserve keyboard focus, keep
   `syncBulkSelectionUi` accurate, and record 0 recreated `.chat-history-item` nodes.
3. Automatic fallback to `renderChatHistorySidebar` when transitioning `chatSelectionMode`
   from false to true or when an expected row is absent from `#chat-history-list`.
4. `patchSidebarGeneratingState` inserts/removes `.chat-generating-spinner` inside only the
   target row's `.chat-history-item-actions` without rebuilding `#chat-history-list`.
5. `getAllSavedChatTags` caching and `renderChatTagFilterBar` dirty checking skip rescans
   and `bar.textContent = ""` clears when unchanged, toggle `.is-active`/`aria-pressed` in
   place when only active filters change, and invalidate properly on tag/session mutations.
6. Negative control: proves the MutationObserver assertions fail closed if a full rebuild occurs.
"""

from __future__ import annotations

import os
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from desktop.tests.browser.test_sidebar_bulk_selection import _MockBulkSidebarHandler

REPO_ROOT = Path(__file__).resolve().parents[3]
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


def assert_no_row_or_tag_recreation(metrics: dict[str, Any], label: str) -> None:
    """Fail closed if any `.chat-history-item` or tag chip node was added or removed."""
    if metrics.get("rowAdded", 0) != 0 or metrics.get("rowRemoved", 0) != 0:
        raise AssertionError(
            f"{label} recreated sidebar row nodes: "
            f"rowAdded={metrics.get('rowAdded')}, rowRemoved={metrics.get('rowRemoved')}"
        )
    if metrics.get("tagAdded", 0) != 0 or metrics.get("tagRemoved", 0) != 0:
        raise AssertionError(
            f"{label} recreated tag filter bar nodes: "
            f"tagAdded={metrics.get('tagAdded')}, tagRemoved={metrics.get('tagRemoved')}"
        )


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is required for browser tests",
)
class TestSidebarRowPatchingAndTagFilterBar(unittest.TestCase):
    """Live Chromium regression tests for targeted sidebar patching and tag bar caching."""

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

    def _open_seeded_page(self, session_count: int = 24) -> tuple[Any, Any]:
        context = self._browser.new_context(
            viewport={"width": 1440, "height": 900},
            bypass_csp=True,
        )
        page = context.new_page()
        page.goto(f"{self._base_url}/index.html", wait_until="load")
        page.wait_for_selector("#chat-history-sidebar", state="visible", timeout=15000)

        page.evaluate(
            """async (count) => {
                document.querySelectorAll('.modal-backdrop, #onboarding-modal, #first-run-modal').forEach((el) => {
                    el.classList.add('hidden');
                });
                document.querySelectorAll('[inert]').forEach((el) => el.removeAttribute('inert'));
                await ensureChatHistoryReady();

                const now = Date.now();
                const tagPool = ['work', 'research', 'rust', 'ui', 'perf'];
                chatFolders = [];
                chatSessions = [];
                activeChatTagFilters.clear();
                chatSelectionMode = false;
                selectedSessionIds.clear();
                selectionAnchorId = null;

                for (let i = 0; i < count; i++) {
                    chatSessions.push({
                        id: `sess_${i}`,
                        title: `Conversation ${i}`,
                        folderId: null,
                        pinned: i < 2,
                        tags: [tagPool[i % tagPool.length]],
                        messages: [{ role: 'user', text: `Message ${i}` }],
                        _messagesLoaded: true,
                        createdAt: new Date(now - (count - i) * 1000).toISOString(),
                        updatedAt: new Date(now - (count - i) * 1000).toISOString(),
                    });
                }
                activeSessionId = 'sess_0';
                if (typeof invalidateSavedChatTagsCache === 'function') {
                    invalidateSavedChatTagsCache();
                }
                renderChatHistorySidebar();

                window.__observeSidebar = async (fn) => {
                    const listEl = document.getElementById('chat-history-list');
                    const tagBarEl = document.getElementById('chat-history-tag-filter-bar');
                    let rowAdded = 0, rowRemoved = 0, tagAdded = 0, tagRemoved = 0;
                    let attrTargets = new Set();

                    const countRows = (nodes) => {
                        let c = 0;
                        for (const n of nodes) {
                            if (n.nodeType === 1 && n.classList && n.classList.contains('chat-history-item')) {
                                c += 1;
                            }
                        }
                        return c;
                    };

                    const obsList = new MutationObserver((muts) => {
                        for (const m of muts) {
                            if (m.type === 'childList') {
                                rowAdded += countRows(m.addedNodes);
                                rowRemoved += countRows(m.removedNodes);
                            } else if (m.type === 'attributes') {
                                const row = m.target.closest ? m.target.closest('.chat-history-item') : null;
                                if (row && row.dataset && row.dataset.sessionId) {
                                    attrTargets.add(row.dataset.sessionId);
                                }
                            }
                        }
                    });
                    const obsTag = new MutationObserver((muts) => {
                        for (const m of muts) {
                            if (m.type === 'childList') {
                                tagAdded += m.addedNodes.length;
                                tagRemoved += m.removedNodes.length;
                            }
                        }
                    });

                    obsList.observe(listEl, { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'aria-current', 'aria-checked', 'aria-label'] });
                    obsTag.observe(tagBarEl, { childList: true, subtree: true });
                    try {
                        await fn();
                    } finally {
                        for (const m of obsList.takeRecords()) {
                            if (m.type === 'childList') {
                                rowAdded += countRows(m.addedNodes);
                                rowRemoved += countRows(m.removedNodes);
                            } else if (m.type === 'attributes') {
                                const row = m.target.closest ? m.target.closest('.chat-history-item') : null;
                                if (row && row.dataset && row.dataset.sessionId) {
                                    attrTargets.add(row.dataset.sessionId);
                                }
                            }
                        }
                        for (const m of obsTag.takeRecords()) {
                            if (m.type === 'childList') {
                                tagAdded += m.addedNodes.length;
                                tagRemoved += m.removedNodes.length;
                            }
                        }
                        obsList.disconnect();
                        obsTag.disconnect();
                    }
                    return {
                        rowAdded,
                        rowRemoved,
                        tagAdded,
                        tagRemoved,
                        modifiedSessionIds: Array.from(attrTargets).sort(),
                    };
                };
            }""",
            session_count,
        )
        return context, page

    def test_switch_chat_session_patches_only_prev_and_next_rows(self) -> None:
        context, page = self._open_seeded_page()
        try:
            result = page.evaluate(
                """async () => {
                    const row0Before = document.querySelector('.chat-history-item[data-session-id="sess_0"]');
                    const row5Before = document.querySelector('.chat-history-item[data-session-id="sess_5"]');
                    const metrics = await window.__observeSidebar(async () => {
                        await switchChatSession('sess_5');
                    });
                    const row0After = document.querySelector('.chat-history-item[data-session-id="sess_0"]');
                    const row5After = document.querySelector('.chat-history-item[data-session-id="sess_5"]');
                    return {
                        metrics,
                        sameRow0: row0Before === row0After,
                        sameRow5: row5Before === row5After,
                        row0Active: row0After.classList.contains('active'),
                        row5Active: row5After.classList.contains('active'),
                        row0AriaCurrent: row0After.querySelector('.chat-history-select-btn').getAttribute('aria-current'),
                        row5AriaCurrent: row5After.querySelector('.chat-history-select-btn').getAttribute('aria-current'),
                        activeCount: document.querySelectorAll('#chat-history-list .chat-history-item.active').length,
                    };
                }"""
            )
            assert_no_row_or_tag_recreation(result["metrics"], "switchChatSession")
            self.assertEqual(
                result["metrics"]["modifiedSessionIds"], ["sess_0", "sess_5"]
            )
            self.assertTrue(result["sameRow0"])
            self.assertTrue(result["sameRow5"])
            self.assertFalse(result["row0Active"])
            self.assertTrue(result["row5Active"])
            self.assertEqual(result["row0AriaCurrent"], "false")
            self.assertEqual(result["row5AriaCurrent"], "true")
            self.assertEqual(result["activeCount"], 1)
        finally:
            context.close()

    def test_bulk_selection_patching_preserves_rows_focus_and_ui_sync(self) -> None:
        context, page = self._open_seeded_page()
        try:
            result = page.evaluate(
                """async () => {
                    // Transition false -> true must fall back to full render so checkboxes appear
                    toggleSessionSelected('sess_0', { announce: false });
                    const hasCheckboxAfterEnter = Boolean(
                        document.querySelector('.chat-history-item[data-session-id="sess_0"] .chat-history-select-checkbox')
                    );

                    // Focus sess_2 select button and toggle it in active selection mode
                    const row2Before = document.querySelector('.chat-history-item[data-session-id="sess_2"]');
                    const btn2 = row2Before.querySelector('.chat-history-select-btn');
                    btn2.focus();

                    const toggleMetrics = await window.__observeSidebar(() => {
                        toggleSessionSelected('sess_2', { announce: false });
                    });

                    const row2After = document.querySelector('.chat-history-item[data-session-id="sess_2"]');
                    const cb2 = row2After.querySelector('.chat-history-select-checkbox');
                    const toggleState = {
                        sameRow2: row2Before === row2After,
                        focusPreserved: document.activeElement === btn2,
                        isSelected: row2After.classList.contains('is-selected'),
                        ariaChecked: cb2.getAttribute('aria-checked'),
                        ariaLabel: cb2.getAttribute('aria-label'),
                        hasSvg: Boolean(cb2.querySelector('.chat-history-checkbox-box svg')),
                        bulkCountText: document.getElementById('chat-bulk-count').textContent,
                    };

                    // Range select sess_2 -> sess_5
                    const rangeMetrics = await window.__observeSidebar(() => {
                        selectSessionRange('sess_5', { announce: false });
                    });
                    const rangeBulkCount = document.getElementById('chat-bulk-count').textContent;

                    // Toggle select all visible sessions (select all, then deselect all)
                    const selectAllMetrics = await window.__observeSidebar(() => {
                        toggleSelectAllVisibleSessions({ announce: false });
                    });
                    const allSelectedText = document.getElementById('chat-bulk-count').textContent;

                    const deselectAllMetrics = await window.__observeSidebar(() => {
                        toggleSelectAllVisibleSessions({ announce: false });
                    });
                    const deselectedText = document.getElementById('chat-bulk-count').textContent;
                    const deleteBtnDisabled = document.getElementById('btn-bulk-delete').disabled;

                    return {
                        hasCheckboxAfterEnter,
                        toggleMetrics,
                        toggleState,
                        rangeMetrics,
                        rangeBulkCount,
                        selectAllMetrics,
                        allSelectedText,
                        deselectAllMetrics,
                        deselectedText,
                        deleteBtnDisabled,
                    };
                }"""
            )
            self.assertTrue(result["hasCheckboxAfterEnter"])
            assert_no_row_or_tag_recreation(
                result["toggleMetrics"], "toggleSessionSelected"
            )
            self.assertEqual(result["toggleMetrics"]["modifiedSessionIds"], ["sess_2"])
            self.assertTrue(result["toggleState"]["sameRow2"])
            self.assertTrue(result["toggleState"]["focusPreserved"])
            self.assertTrue(result["toggleState"]["isSelected"])
            self.assertEqual(result["toggleState"]["ariaChecked"], "true")
            self.assertIn(
                "Deselect conversation: Conversation 2",
                result["toggleState"]["ariaLabel"],
            )
            self.assertTrue(result["toggleState"]["hasSvg"])
            self.assertEqual(result["toggleState"]["bulkCountText"], "2 selected")

            assert_no_row_or_tag_recreation(
                result["rangeMetrics"], "selectSessionRange"
            )
            self.assertEqual(result["rangeBulkCount"], "5 selected")

            assert_no_row_or_tag_recreation(
                result["selectAllMetrics"], "toggleSelectAllVisibleSessions (all)"
            )
            self.assertEqual(result["allSelectedText"], "24 selected")

            assert_no_row_or_tag_recreation(
                result["deselectAllMetrics"], "toggleSelectAllVisibleSessions (none)"
            )
            self.assertEqual(result["deselectedText"], "0 selected")
            self.assertTrue(result["deleteBtnDisabled"])

            # Capture dark and light screenshots for visual verification
            page.evaluate(
                """() => {
                    toggleSessionSelected('sess_0', { announce: false });
                    toggleSessionSelected('sess_2', { announce: false });
                    document.documentElement.setAttribute('data-theme', 'dark');
                    void document.documentElement.offsetHeight;
                    document.getAnimations().forEach((a) => a.finish());
                }"""
            )
            page.screenshot(path="/tmp/sidebar_row_patching_dark.png")
            page.evaluate(
                """() => {
                    document.documentElement.setAttribute('data-theme', 'light');
                    void document.documentElement.offsetHeight;
                    document.getAnimations().forEach((a) => a.finish());
                }"""
            )
            page.screenshot(path="/tmp/sidebar_row_patching_light.png")
        finally:
            context.close()

    def test_generating_spinner_patching_and_fallback(self) -> None:
        context, page = self._open_seeded_page()
        try:
            result = page.evaluate(
                """async () => {
                    const row3Before = document.querySelector('.chat-history-item[data-session-id="sess_3"]');
                    const btn0 = document.querySelector('.chat-history-item[data-session-id="sess_0"] .chat-history-select-btn');
                    btn0.focus();

                    const startMetrics = await window.__observeSidebar(() => {
                        patchSidebarGeneratingState('sess_3', true);
                    });
                    const hasSpinnerAfterStart = Boolean(
                        row3Before.querySelector('.chat-history-item-actions .chat-generating-spinner')
                    );
                    const totalSpinnersAfterStart = document.querySelectorAll('#chat-history-list .chat-generating-spinner').length;

                    const stopMetrics = await window.__observeSidebar(() => {
                        patchSidebarGeneratingState('sess_3', false);
                    });
                    const hasSpinnerAfterStop = Boolean(
                        row3Before.querySelector('.chat-history-item-actions .chat-generating-spinner')
                    );
                    const focusPreserved = document.activeElement === btn0;
                    const row3After = document.querySelector('.chat-history-item[data-session-id="sess_3"]');

                    // Missing row triggers fallback to renderChatHistorySidebar
                    const fallbackMetrics = await window.__observeSidebar(() => {
                        patchSidebarGeneratingState('nonexistent_session_id', true);
                    });

                    return {
                        startMetrics,
                        stopMetrics,
                        hasSpinnerAfterStart,
                        totalSpinnersAfterStart,
                        hasSpinnerAfterStop,
                        focusPreserved,
                        sameRow3: row3Before === row3After,
                        fallbackRecreatedRows: fallbackMetrics.rowAdded > 0 && fallbackMetrics.rowRemoved > 0,
                    };
                }"""
            )
            assert_no_row_or_tag_recreation(
                result["startMetrics"], "patchSidebarGeneratingState(true)"
            )
            assert_no_row_or_tag_recreation(
                result["stopMetrics"], "patchSidebarGeneratingState(false)"
            )
            self.assertTrue(result["hasSpinnerAfterStart"])
            self.assertEqual(result["totalSpinnersAfterStart"], 1)
            self.assertFalse(result["hasSpinnerAfterStop"])
            self.assertTrue(result["focusPreserved"])
            self.assertTrue(result["sameRow3"])
            self.assertTrue(result["fallbackRecreatedRows"])
        finally:
            context.close()

    def test_tag_filter_bar_dirty_check_cache_and_invalidation(self) -> None:
        context, page = self._open_seeded_page()
        try:
            result = page.evaluate(
                """async () => {
                    const bar = document.getElementById('chat-history-tag-filter-bar');
                    const firstChipBefore = bar.querySelector('.chat-tag-filter-chip[data-tag-filter="work"]');

                    // Spy on getAllSavedChatTags to verify warm cache skips scanning
                    let tagScanCalls = 0;
                    const origGetAllTags = getAllSavedChatTags;
                    getAllSavedChatTags = () => {
                        tagScanCalls += 1;
                        return origGetAllTags();
                    };

                    // 1. Re-rendering sidebar with unchanged tags/filters skips tag bar rebuild & getAllSavedChatTags
                    let tagAddedUnchanged = 0, tagRemovedUnchanged = 0;
                    const obs = new MutationObserver((muts) => {
                        for (const m of muts) {
                            tagAddedUnchanged += m.addedNodes.length;
                            tagRemovedUnchanged += m.removedNodes.length;
                        }
                    });
                    obs.observe(bar, { childList: true, subtree: true });
                    renderChatHistorySidebar();
                    renderChatHistorySidebar();
                    for (const m of obs.takeRecords()) {
                        tagAddedUnchanged += m.addedNodes.length;
                        tagRemovedUnchanged += m.removedNodes.length;
                    }
                    obs.disconnect();

                    const scansDuringUnchanged = tagScanCalls;
                    const sameChipAfterUnchanged =
                        bar.querySelector('.chat-tag-filter-chip[data-tag-filter="work"]') === firstChipBefore;

                    // 2. Changing only active filter keys toggles .is-active & aria-pressed in place
                    let tagAddedFilterToggle = 0, tagRemovedFilterToggle = 0;
                    const obsToggle = new MutationObserver((muts) => {
                        for (const m of muts) {
                            tagAddedFilterToggle += m.addedNodes.length;
                            tagRemovedFilterToggle += m.removedNodes.length;
                        }
                    });
                    obsToggle.observe(bar, { childList: true, subtree: true });
                    activeChatTagFilters.add('work');
                    renderChatTagFilterBar();
                    for (const m of obsToggle.takeRecords()) {
                        tagAddedFilterToggle += m.addedNodes.length;
                        tagRemovedFilterToggle += m.removedNodes.length;
                    }
                    obsToggle.disconnect();

                    const workChipAfterToggle = bar.querySelector('.chat-tag-filter-chip[data-tag-filter="work"]');
                    const allChipAfterToggle = bar.querySelector('.chat-tag-filter-chip[data-tag-filter="__all__"]');
                    const sameChipAfterFilterToggle = workChipAfterToggle === firstChipBefore;
                    const workActive = workChipAfterToggle.classList.contains('is-active');
                    const workAriaPressed = workChipAfterToggle.getAttribute('aria-pressed');
                    const allAriaPressed = allChipAfterToggle.getAttribute('aria-pressed');

                    // 3. Adding a new tag invalidates cache and renders new chip
                    addTagToChatSession('sess_0', 'zebra-new');
                    const hasZebraChip = Boolean(
                        bar.querySelector('.chat-tag-filter-chip[data-tag-filter="zebra-new"]')
                    );

                    // 4. Removing that tag invalidates cache and removes chip
                    removeTagFromChatSession('sess_0', 'zebra-new');
                    const hasZebraAfterRemove = Boolean(
                        bar.querySelector('.chat-tag-filter-chip[data-tag-filter="zebra-new"]')
                    );

                    getAllSavedChatTags = origGetAllTags;

                    return {
                        tagAddedUnchanged,
                        tagRemovedUnchanged,
                        scansDuringUnchanged,
                        sameChipAfterUnchanged,
                        tagAddedFilterToggle,
                        tagRemovedFilterToggle,
                        sameChipAfterFilterToggle,
                        workActive,
                        workAriaPressed,
                        allAriaPressed,
                        hasZebraChip,
                        hasZebraAfterRemove,
                    };
                }"""
            )
            self.assertEqual(result["tagAddedUnchanged"], 0)
            self.assertEqual(result["tagRemovedUnchanged"], 0)
            self.assertEqual(result["scansDuringUnchanged"], 0)
            self.assertTrue(result["sameChipAfterUnchanged"])

            self.assertEqual(result["tagAddedFilterToggle"], 0)
            self.assertEqual(result["tagRemovedFilterToggle"], 0)
            self.assertTrue(result["sameChipAfterFilterToggle"])
            self.assertTrue(result["workActive"])
            self.assertEqual(result["workAriaPressed"], "true")
            self.assertEqual(result["allAriaPressed"], "false")

            self.assertTrue(result["hasZebraChip"])
            self.assertFalse(result["hasZebraAfterRemove"])
        finally:
            context.close()

    def test_negative_control_mutation_observer_catches_full_rebuild(self) -> None:
        context, page = self._open_seeded_page()
        try:
            metrics = page.evaluate(
                """async () => {
                    return await window.__observeSidebar(() => {
                        renderChatHistorySidebar();
                    });
                }"""
            )
            with self.assertRaises(AssertionError):
                assert_no_row_or_tag_recreation(
                    metrics, "full rebuild negative control"
                )
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
