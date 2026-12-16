"""Regression tests for incremental DAG reconciliation and batched DOM rendering in desktop/ui/app.js."""

from __future__ import annotations

import http.server
import json
import re
import socketserver
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
UI_DIR = REPO_ROOT / "desktop" / "ui"
APP_JS_PATH = UI_DIR / "app.js"


def _make_exchanges(count: int, prefix: str):
    msgs = []
    dag_path = []
    prev_id = None
    for i in range(count):
        uid = f"{prefix}_u_{i}"
        aid = f"{prefix}_a_{i}"
        u_text = f"User prompt #{i} in {prefix}: explain concept {i} with code."
        a_text = (
            f"Assistant answer #{i} in {prefix}:\n\n"
            f"Here is an explanation of concept **{i}** with `inline_code_{i}`."
        )
        msgs.append(
            {
                "role": "user",
                "text": u_text,
                "turn_id": uid,
                "parent_turn_id": prev_id,
                "topic_id": "t_main",
                "sibling_index": 0,
                "sibling_count": 1,
                "sibling_ids": [uid],
                "timestamp": "10:00",
            }
        )
        msgs.append(
            {
                "role": "assistant",
                "text": a_text,
                "turn_id": aid,
                "parent_turn_id": uid,
                "topic_id": "t_main",
                "sibling_index": 0,
                "sibling_count": 1,
                "sibling_ids": [aid],
                "userPrompt": u_text,
                "timestamp": "10:00",
            }
        )
        dag_path.append(
            {
                "turn_id": uid,
                "parent_turn_id": prev_id,
                "role": "user",
                "content": u_text,
                "topic_id": "t_main",
                "edited": False,
                "sibling_index": 0,
                "sibling_count": 1,
                "sibling_ids": [uid],
            }
        )
        dag_path.append(
            {
                "turn_id": aid,
                "parent_turn_id": uid,
                "role": "assistant",
                "content": a_text,
                "topic_id": "t_main",
                "edited": False,
                "sibling_index": 0,
                "sibling_count": 1,
                "sibling_ids": [aid],
            }
        )
        prev_id = aid
    return msgs, dag_path


class TestDesktopDagReconciliationStatic(unittest.TestCase):
    """Static invariants that run everywhere without browser dependencies."""

    def setUp(self):
        self.app_js = APP_JS_PATH.read_text(encoding="utf-8")

    def test_no_broken_messages_scroll_lookup(self):
        self.assertNotIn(
            'getElementById("messages-scroll")',
            self.app_js,
            "Broken #messages-scroll lookup should be replaced with messagesList",
        )
        self.assertNotIn(
            "getElementById('messages-scroll')",
            self.app_js,
        )

    def test_batch_mode_guards_scroll_height_reads(self):
        for fn_name in (
            "appendUserMessage",
            "appendAssistantPlaceholder",
            "updateAssistantMessage",
            "updateAssistantTeamMessage",
            "updateAssistantMessageImage",
        ):
            match = re.search(rf"function {fn_name}\([^)]*\)\s*\{{", self.app_js)
            self.assertIsNotNone(
                match, f"Expected function {fn_name} in desktop/ui/app.js"
            )

        # Ensure batching helpers and DocumentFragment usage exist in applyDagTreeToUi and loadSessionMessages
        self.assertIn("document.createDocumentFragment()", self.app_js)
        self.assertIn("skipScroll: true", self.app_js)
        self.assertIn("patchMessageNodeTurnMeta", self.app_js)
        self.assertIn("applyTurnMetaAttributes", self.app_js)

    def test_finalize_completed_chat_job_deduplicates_save_and_sidebar(self):
        start = self.app_js.index("function finalizeCompletedChatJob(")
        end = self.app_js.index("async function streamChatJobUntilComplete(", start)
        body = self.app_js[start:end]

        self.assertIn("skipSave: willSyncDag", body)
        self.assertIn("forceSave: willSyncDag", body)
        self.assertNotIn(
            "renderChatHistorySidebar();",
            body,
            "finalizeCompletedChatJob must not call renderChatHistorySidebar() a second time after saveTurnToSessionById",
        )

    def test_apply_dag_tree_does_not_unconditionally_wipe_messages_list(self):
        start = self.app_js.index("function applyDagTreeToUi(")
        end = self.app_js.index("async function fetchAndHydrateSessionDag(", start)
        body = self.app_js[start:end]

        self.assertNotIn(
            'messagesList.innerHTML = "";',
            body,
            "applyDagTreeToUi must reconcile in place instead of wiping messagesList.innerHTML",
        )
        self.assertIn("window.HugurOpenUIHost.unmountContainer(removedEl)", body)


class TestDesktopDagReconciliationBrowser(unittest.TestCase):
    """End-to-end headless Chromium Playwright regression tests when Playwright is available."""

    def _run_with_page(self, sessions_seed, api_handler, callback):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return None

        class _QuietHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(UI_DIR), **kwargs)

            def log_message(self, format, *args):
                pass

        server = socketserver.TCPServer(("127.0.0.1", 0), _QuietHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                ctx = browser.new_context(viewport={"width": 1280, "height": 800})
                page = ctx.new_page()
                page.route("**/api/**", api_handler)
                page.add_init_script(
                    f"""
                    localStorage.setItem('pai_chat_sessions', {json.dumps(json.dumps(sessions_seed))});
                    localStorage.setItem('pai_active_chat_session_id', {json.dumps(sessions_seed[0]["id"])});
                    """
                )
                page.goto(
                    f"http://127.0.0.1:{port}/index.html", wait_until="domcontentloaded"
                )
                result = callback(page)
                browser.close()
                return result
        finally:
            server.shutdown()
            server.server_close()

    def test_turn_completion_and_session_switch_at_150_exchanges(self):
        msgs1, dag1 = _make_exchanges(150, "s1")
        msgs2, dag2 = _make_exchanges(150, "s2")
        sessions_seed = [
            {
                "id": "session_1",
                "title": "Session 1",
                "createdAt": "2026-01-01T00:00:00Z",
                "updatedAt": "2026-01-01T00:00:00Z",
                "messages": msgs1,
            },
            {
                "id": "session_2",
                "title": "Session 2",
                "createdAt": "2026-01-01T00:00:00Z",
                "updatedAt": "2026-01-01T00:00:00Z",
                "messages": msgs2,
            },
        ]

        def handle_api(route):
            url = route.request.url
            if "/api/sessions/session_1/dag" in url:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "success": True,
                            "active_topic_id": "t_main",
                            "branches": [],
                            "active_path": dag1,
                        }
                    ),
                )
            elif "/api/sessions/session_2/dag" in url:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "success": True,
                            "active_topic_id": "t_main",
                            "branches": [],
                            "active_path": dag2,
                        }
                    ),
                )
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"success": True}),
                )

        def run_checks(page):
            page.wait_for_function(
                "() => typeof activeDagState !== 'undefined' && activeDagState.activePath.length === 300",
                timeout=15000,
            )
            return page.evaluate(
                """async () => {
                const ml = document.getElementById('messages-list');
                const chl = document.getElementById('chat-history-list');
                const stats = { innerHtmlWipes: 0, scrollHeightReads: 0, sessionWrites: 0, sidebarRenders: 0 };

                const origInnerHtml = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
                Object.defineProperty(ml, 'innerHTML', {
                    get() { return origInnerHtml.get.call(this); },
                    set(v) {
                        if (v === '') stats.innerHtmlWipes++;
                        return origInnerHtml.set.call(this, v);
                    },
                    configurable: true,
                });
                if (chl) {
                    Object.defineProperty(chl, 'innerHTML', {
                        get() { return origInnerHtml.get.call(this); },
                        set(v) {
                            if (v === '') stats.sidebarRenders++;
                            return origInnerHtml.set.call(this, v);
                        },
                        configurable: true,
                    });
                }
                const origScrollHeight = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollHeight');
                Object.defineProperty(ml, 'scrollHeight', {
                    get() {
                        stats.scrollHeightReads++;
                        return origScrollHeight.get.call(this);
                    },
                    configurable: true,
                });
                const origSetItem = Storage.prototype.setItem;
                Storage.prototype.setItem = function(k, v) {
                    if (k === 'pai_chat_sessions') stats.sessionWrites++;
                    return origSetItem.call(this, k, v);
                };

                const resetStats = () => {
                    stats.innerHtmlWipes = 0;
                    stats.scrollHeightReads = 0;
                    stats.sessionWrites = 0;
                    stats.sidebarRenders = 0;
                };

                // 1. Completed turn in 150-exchange thread
                const userPrompt = 'New turn 151 prompt';
                const botMsgId = 'msg-reg-151';
                const userEl = appendUserMessage(userPrompt, []);
                const botEl = appendAssistantPlaceholder(botMsgId, false);
                const userRec = { role: 'user', text: userPrompt, attachments: [], timestamp: '10:01' };
                const ses1 = chatSessions.find(s => s.id === 'session_1');
                ses1.messages.push(userRec);
                const newDagPath = activeDagState.activePath.concat([
                    {
                        turn_id: 's1_u_150', parent_turn_id: 's1_a_149', role: 'user',
                        content: userPrompt, topic_id: 't_main', edited: false,
                        sibling_index: 0, sibling_count: 1, sibling_ids: ['s1_u_150'],
                    },
                    {
                        turn_id: 's1_a_150', parent_turn_id: 's1_u_150', role: 'assistant',
                        content: 'New turn 151 answer.', topic_id: 't_main', edited: false,
                        sibling_index: 0, sibling_count: 1, sibling_ids: ['s1_a_150'],
                    },
                ]);
                const jobInfo = { targetSessionId: 'session_1', botMsgId, promptToSend: userPrompt, userMsgRecord: userRec, isTeam: false };
                activeChatJobs.set('reg_task_1', jobInfo);
                const firstNodeBefore = ml.querySelector('.message');

                resetStats();
                const t0 = performance.now();
                finalizeCompletedChatJob('reg_task_1', jobInfo, {
                    success: true,
                    response: 'New turn 151 answer.',
                    user_turn_id: 's1_u_150',
                    assistant_turn_id: 's1_a_150',
                    dag_active_path: newDagPath,
                    topic_routing: { topic_id: 't_main', branches: [] },
                });
                const turnMs = performance.now() - t0;
                const turnResult = {
                    ...stats,
                    ms: Number(turnMs.toFixed(2)),
                    firstNodePreserved: ml.querySelector('.message') === firstNodeBefore,
                    userPatchedInPlace: userEl.isConnected && userEl.getAttribute('data-turn-id') === 's1_u_150' && userEl.getAttribute('data-parent-turn-id') === 's1_a_149',
                    botPatchedInPlace: botEl.isConnected && botEl.getAttribute('data-turn-id') === 's1_a_150' && botEl.getAttribute('data-parent-turn-id') === 's1_u_150',
                    msgCount: ml.querySelectorAll('.message').length,
                    chatHistoryLen: chatHistory.length,
                };

                // 2. Session switch to 150-exchange session_2
                resetStats();
                const t1 = performance.now();
                switchChatSession('session_2');
                while (activeDagState.sessionId !== 'session_2' || activeDagState.activePath.length !== 300) {
                    await new Promise(r => setTimeout(r, 10));
                }
                const switchMs = performance.now() - t1;
                const switchResult = {
                    ...stats,
                    ms: Number(switchMs.toFixed(2)),
                    msgCount: ml.querySelectorAll('.message').length,
                    chatHistoryLen: chatHistory.length,
                };

                return { turnResult, switchResult };
                }"""
            )

        out = self._run_with_page(sessions_seed, handle_api, run_checks)
        if out is None:
            return

        turn = out["turnResult"]
        self.assertEqual(turn["innerHtmlWipes"], 0)
        self.assertLessEqual(turn["scrollHeightReads"], 1)
        self.assertEqual(turn["sessionWrites"], 1)
        self.assertEqual(turn["sidebarRenders"], 1)
        self.assertTrue(turn["firstNodePreserved"])
        self.assertTrue(turn["userPatchedInPlace"])
        self.assertTrue(turn["botPatchedInPlace"])
        self.assertEqual(turn["msgCount"], 302)
        self.assertEqual(turn["chatHistoryLen"], 302)
        self.assertLess(turn["ms"], 25.0)

        sw = out["switchResult"]
        self.assertLessEqual(sw["innerHtmlWipes"], 1)
        self.assertLessEqual(sw["scrollHeightReads"], 1)
        self.assertEqual(sw["msgCount"], 300)
        self.assertEqual(sw["chatHistoryLen"], 300)

    def test_branch_switch_edit_delete_fork_regenerate_and_openui_unmount(self):
        msgs, dag = _make_exchanges(3, "br")
        sessions_seed = [
            {
                "id": "session_br",
                "title": "Branch Test",
                "createdAt": "2026-01-01T00:00:00Z",
                "updatedAt": "2026-01-01T00:00:00Z",
                "messages": msgs,
            }
        ]

        # Build mutated DAG paths for branch switch, edit, delete, fork, regenerate
        switched_path = dag[:2] + [
            {
                "turn_id": "br_u_1_v2",
                "parent_turn_id": "br_a_0",
                "role": "user",
                "content": "Alternate branch prompt #1",
                "topic_id": "t_alt",
                "edited": False,
                "sibling_index": 1,
                "sibling_count": 2,
                "sibling_ids": ["br_u_1", "br_u_1_v2"],
            },
            {
                "turn_id": "br_a_1_v2",
                "parent_turn_id": "br_u_1_v2",
                "role": "assistant",
                "content": "Alternate branch answer #1",
                "topic_id": "t_alt",
                "edited": False,
                "sibling_index": 0,
                "sibling_count": 1,
                "sibling_ids": ["br_a_1_v2"],
            },
        ]

        edited_path = [dict(n) for n in switched_path]
        edited_path[3]["content"] = "Edited assistant answer #1"
        edited_path[3]["edited"] = True

        deleted_path = [dict(n) for n in edited_path[:3]]

        def handle_api(route):
            url = route.request.url
            method = route.request.method
            if "/api/sessions/session_br/dag" in url:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "success": True,
                            "active_topic_id": "t_main",
                            "branches": [],
                            "active_path": dag,
                        }
                    ),
                )
            elif "/api/sessions/session_br/branches/switch" in url and method == "POST":
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "success": True,
                            "active_topic_id": "t_alt",
                            "branches": [],
                            "active_path": switched_path,
                        }
                    ),
                )
            elif "/api/sessions/session_br/turns/" in url and method == "PATCH":
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "success": True,
                            "active_topic_id": "t_alt",
                            "branches": [],
                            "active_path": edited_path,
                        }
                    ),
                )
            elif "/api/sessions/session_br/turns/" in url and method == "DELETE":
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "success": True,
                            "active_topic_id": "t_alt",
                            "branches": [],
                            "active_path": deleted_path,
                        }
                    ),
                )
            elif "/api/sessions/session_br/branches/fork" in url and method == "POST":
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "success": True,
                            "branch": {"label": "Forked"},
                            "active_topic_id": "t_fork",
                            "branches": [],
                            "active_path": dag[:2],
                        }
                    ),
                )
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"success": True}),
                )

        def run_checks(page):
            page.wait_for_function(
                "() => typeof activeDagState !== 'undefined' && activeDagState.activePath.length === 6",
                timeout=15000,
            )
            return page.evaluate(
                """async () => {
                const ml = document.getElementById('messages-list');
                const unmountedTurnIds = [];
                window.HugurOpenUIHost = window.HugurOpenUIHost || {};
                const origUnmount = window.HugurOpenUIHost.unmountContainer;
                window.HugurOpenUIHost.unmountContainer = (el) => {
                    if (el && el.getAttribute && el.getAttribute('data-turn-id')) {
                        unmountedTurnIds.push(el.getAttribute('data-turn-id'));
                    }
                    if (typeof origUnmount === 'function') origUnmount(el);
                };

                let scrollReads = 0;
                const origScrollHeight = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollHeight');
                Object.defineProperty(ml, 'scrollHeight', {
                    get() {
                        scrollReads++;
                        return origScrollHeight.get.call(this);
                    },
                    configurable: true,
                });

                const prefix0 = ml.children[0];
                const prefix1 = ml.children[1];

                // 1. Branch switch: keeps prefix 0..1, unmounts removed suffix 2..5, batches new suffix
                scrollReads = 0;
                await switchDagBranch({ turn_id: 'br_u_1_v2' });
                const afterSwitch = {
                    prefixPreserved: ml.children[0] === prefix0 && ml.children[1] === prefix1,
                    unmountedCount: unmountedTurnIds.length,
                    unmountedTurnIds: [...unmountedTurnIds],
                    scrollReads,
                    msgCount: ml.querySelectorAll('.message').length,
                    hasSwitcher: !!ml.children[2].querySelector('.msg-version-switcher'),
                    switcherText: ml.children[2].querySelector('.msg-version-label')?.textContent?.trim(),
                    chatHistoryLen: chatHistory.length,
                    lastHistoryContent: chatHistory[chatHistory.length - 1]?.content,
                };

                // 2. Edit assistant message in place via PATCH -> updates node 3, keeps prefix 0..2
                const prefix2 = ml.children[2];
                unmountedTurnIds.length = 0;
                const editBtn = ml.children[3].querySelector('.btn-edit-assistant-msg');
                editBtn.click();
                const ta = ml.children[3].querySelector('.edit-msg-textarea');
                ta.value = 'Edited assistant answer #1';
                ml.children[3].querySelector('.btn-edit-submit').click();
                await new Promise(r => setTimeout(r, 80));
                const afterEdit = {
                    prefixPreserved: ml.children[0] === prefix0 && ml.children[1] === prefix1 && ml.children[2] === prefix2,
                    editedContent: ml.children[3].getAttribute('data-raw-content'),
                    editedAttr: ml.children[3].getAttribute('data-edited'),
                    chatHistoryLast: chatHistory[chatHistory.length - 1]?.content,
                    unmountedEditedNode: unmountedTurnIds.includes('br_a_1_v2'),
                };

                // 3. Delete turn 3 via API (bypass confirm modal by calling applyDagTreeToUi with deleted response)
                unmountedTurnIds.length = 0;
                const delRes = await fetch(`${API_BASE}/api/sessions/session_br/turns/br_a_1_v2`, { method: 'DELETE' });
                const delData = await delRes.json();
                applyDagTreeToUi('session_br', delData, { forceEmpty: true });
                const afterDelete = {
                    prefixPreserved: ml.children[0] === prefix0 && ml.children[1] === prefix1 && ml.children[2] === prefix2,
                    msgCount: ml.querySelectorAll('.message').length,
                    chatHistoryLen: chatHistory.length,
                    unmountedDeletedNode: unmountedTurnIds.includes('br_a_1_v2'),
                };

                // 4. Fork to prefix 0..1
                unmountedTurnIds.length = 0;
                const forkRes = await fetch(`${API_BASE}/api/sessions/session_br/branches/fork`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ turn_id: 'br_a_0', label: 'Forked' }),
                });
                const forkData = await forkRes.json();
                applyDagTreeToUi('session_br', forkData, { forceEmpty: true });
                const afterFork = {
                    prefixPreserved: ml.children[0] === prefix0 && ml.children[1] === prefix1,
                    msgCount: ml.querySelectorAll('.message').length,
                    chatHistoryLen: chatHistory.length,
                    unmountedForkSuffix: unmountedTurnIds.includes('br_u_1_v2'),
                };

                // 5. Regenerate sibling assistant reply -> patches version switcher in place without wiping prefix
                const regenBotId = 'msg-regen-test';
                const regenBotEl = appendAssistantPlaceholder(regenBotId, false);
                const regenJob = {
                    targetSessionId: 'session_br',
                    botMsgId: regenBotId,
                    promptToSend: chatHistory[0].content,
                    userMsgRecord: { role: 'user', text: chatHistory[0].content, turn_id: 'br_u_0' },
                    isTeam: false,
                };
                activeChatJobs.set('regen_task_1', regenJob);
                // Remove old assistant node br_a_0 like regenerateAssistantMessage does
                ml.children[1].remove();
                const regenPath = [
                    {
                        turn_id: 'br_u_0', parent_turn_id: null, role: 'user',
                        content: chatHistory[0].content, topic_id: 't_fork', edited: false,
                        sibling_index: 0, sibling_count: 1, sibling_ids: ['br_u_0'],
                    },
                    {
                        turn_id: 'br_a_0_v2', parent_turn_id: 'br_u_0', role: 'assistant',
                        content: 'Regenerated sibling answer', topic_id: 't_fork', edited: false,
                        sibling_index: 1, sibling_count: 2, sibling_ids: ['br_a_0', 'br_a_0_v2'],
                    },
                ];
                finalizeCompletedChatJob('regen_task_1', regenJob, {
                    success: true,
                    response: 'Regenerated sibling answer',
                    user_turn_id: 'br_u_0',
                    assistant_turn_id: 'br_a_0_v2',
                    dag_active_path: regenPath,
                });
                const afterRegen = {
                    prefix0Preserved: ml.children[0] === prefix0,
                    regenBotPreserved: regenBotEl.isConnected && regenBotEl.getAttribute('data-turn-id') === 'br_a_0_v2',
                    switcherText: regenBotEl.querySelector('.msg-version-label')?.textContent?.trim(),
                    chatHistoryLast: chatHistory[chatHistory.length - 1]?.content,
                };

                return { afterSwitch, afterEdit, afterDelete, afterFork, afterRegen };
                }"""
            )

        out = self._run_with_page(sessions_seed, handle_api, run_checks)
        if out is None:
            return

        sw = out["afterSwitch"]
        self.assertTrue(sw["prefixPreserved"])
        self.assertEqual(sw["unmountedCount"], 4)
        self.assertEqual(
            sw["unmountedTurnIds"], ["br_u_1", "br_a_1", "br_u_2", "br_a_2"]
        )
        self.assertLessEqual(sw["scrollReads"], 1)
        self.assertEqual(sw["msgCount"], 4)
        self.assertTrue(sw["hasSwitcher"])
        self.assertEqual(sw["switcherText"], "2 / 2")
        self.assertEqual(sw["chatHistoryLen"], 4)
        self.assertEqual(sw["lastHistoryContent"], "Alternate branch answer #1")

        ed = out["afterEdit"]
        self.assertTrue(ed["prefixPreserved"])
        self.assertEqual(ed["editedContent"], "Edited assistant answer #1")
        self.assertEqual(ed["editedAttr"], "true")
        self.assertEqual(ed["chatHistoryLast"], "Edited assistant answer #1")
        self.assertTrue(ed["unmountedEditedNode"])

        dl = out["afterDelete"]
        self.assertTrue(dl["prefixPreserved"])
        self.assertEqual(dl["msgCount"], 3)
        self.assertEqual(dl["chatHistoryLen"], 3)
        self.assertTrue(dl["unmountedDeletedNode"])

        fk = out["afterFork"]
        self.assertTrue(fk["prefixPreserved"])
        self.assertEqual(fk["msgCount"], 2)
        self.assertEqual(fk["chatHistoryLen"], 2)
        self.assertTrue(fk["unmountedForkSuffix"])

        rg = out["afterRegen"]
        self.assertTrue(rg["prefix0Preserved"])
        self.assertTrue(rg["regenBotPreserved"])
        self.assertEqual(rg["switcherText"], "2 / 2")
        self.assertEqual(rg["chatHistoryLast"], "Regenerated sibling answer")


if __name__ == "__main__":
    unittest.main()
