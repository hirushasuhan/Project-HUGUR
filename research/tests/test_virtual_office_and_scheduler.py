"""Tests for Virtual Software Office telemetry, RAM-aware sequential scheduler,
cloud fallback (with offline air-gap negative control), and Windows CREATE_NO_WINDOW helper.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

try:
    from research import multi_agent, subprocess_win32
except ImportError:
    import multi_agent
    import subprocess_win32


class TestSubprocessWin32NoFlash(unittest.TestCase):
    def test_injects_create_no_window_and_hidden_startupinfo_on_win32(self):
        with mock.patch.object(subprocess_win32.sys, "platform", "win32"):
            kw = subprocess_win32.no_window_kwargs({"capture_output": True})
            self.assertTrue(kw["creationflags"] & subprocess_win32.CREATE_NO_WINDOW)
            if hasattr(subprocess_win32.subprocess, "STARTUPINFO"):
                self.assertIn("startupinfo", kw)
                self.assertEqual(kw["startupinfo"].wShowWindow, 0)

    def test_negative_control_preserves_explicit_new_console(self):
        with mock.patch.object(subprocess_win32.sys, "platform", "win32"):
            new_console = 0x00000010
            kw = subprocess_win32.no_window_kwargs({"creationflags": new_console})
            self.assertEqual(kw["creationflags"], new_console)
            self.assertNotIn("startupinfo", kw)


class TestVirtualOfficeAndScheduler(unittest.TestCase):
    def test_policy_forces_sequential_when_ram_constrained(self):
        tight_ram = {
            "total_ram_mb": 16384.0,
            "avail_ram_mb": 3100.0,
            "memory_load_pct": 84.0,
            "page_avail_mb": 2048.0,
        }
        with (
            mock.patch(
                "research.memory_optimizer.get_host_ram_stats", return_value=tight_ram
            ),
            mock.patch.object(
                multi_agent, "_is_internet_allowed_safely", return_value=True
            ),
            mock.patch.object(
                multi_agent, "_has_usable_cloud_models", return_value=True
            ),
        ):
            pol = multi_agent.assess_team_execution_policy(prefer_parallel=True)
        self.assertEqual(pol["mode"], "sequential_local")
        self.assertTrue(pol["evict_between_roles"])
        self.assertTrue(pol["cloud_fallback_available"])

    def test_policy_allows_parallel_when_ram_ample_and_requested(self):
        ample_ram = {
            "total_ram_mb": 32768.0,
            "avail_ram_mb": 18000.0,
            "memory_load_pct": 35.0,
            "page_avail_mb": 8192.0,
        }
        with (
            mock.patch(
                "research.memory_optimizer.get_host_ram_stats", return_value=ample_ram
            ),
            mock.patch.object(
                multi_agent, "_is_internet_allowed_safely", return_value=False
            ),
        ):
            pol = multi_agent.assess_team_execution_policy(prefer_parallel=True)
        self.assertEqual(pol["mode"], "parallel_local")
        self.assertFalse(pol["evict_between_roles"])
        self.assertFalse(pol["cloud_fallback_available"])

    def test_live_office_telemetry_progress_handoffs_and_thoughts(self):
        snapshots = []

        def fake_exec(argv):
            prompt = argv[-1]
            if "Role: planner" in prompt:
                print(
                    "<thought>Breaking objective into modular HTML/JS deliverables.</thought>"
                )
                print(
                    "1. Build app.js\n### Critical Files for Implementation:\n- index.html\n- app.js"
                )
            elif "Role: specialist_developer" in prompt:
                print(
                    "<thought>Defining responsive controls and audio feedback contracts.</thought>"
                )
                print("Designed clean module interfaces and helper contracts cleanly.")
            elif "Role: senior_developer" in prompt:
                print(
                    "<thought>Synthesizing complete clean implementation files.</thought>"
                )
                print(
                    "### File: index.html\n```html\n<!doctype html><html><body><h1>Office Ready</h1></body></html>\n```"
                )
            elif "Role: qa_engineer" in prompt:
                print(
                    "<thought>Audited generated artifact for syntax and structure.</thought>"
                )
                print("VERDICT: PASS - Clean implementation verified.")
            else:
                print(
                    "<thought>Scanning repository baseline symbols.</thought>Checked workspace structure carefully."
                )
            return 0

        with tempfile.TemporaryDirectory() as td:
            team = multi_agent.MultiAgentTeam(
                model_name="llama3.2:3b",
                executor=fake_exec,
                output_fn=lambda _: None,
                event_callback=snapshots.append,
            )
            res = team.run_collaborative_workflow(
                task_prompt="Build a compact landing dashboard",
                active_project_dir=Path(td),
                deep_think=True,
                max_quality_rounds=1,
            )

        self.assertFalse(
            bool(res.get("error")), f"Unexpected error: {res.get('error')}"
        )
        self.assertIn("index.html", res.get("code_updates", {}))
        self.assertGreater(len(snapshots), 3)
        pcts = [int(s.get("overall_progress_pct", 0)) for s in snapshots]
        self.assertEqual(pcts[-1], 100)
        self.assertEqual(
            pcts, sorted(pcts), "Overall progress % must be monotonic non-decreasing"
        )

        office = res.get("office_state") or {}
        self.assertEqual(office.get("status"), "COMPLETED")
        roles = office.get("roles") or {}
        self.assertEqual(roles["project_manager"]["status"], "DONE")
        self.assertEqual(roles["planner"]["status"], "DONE")
        self.assertEqual(roles["senior_developer"]["status"], "DONE")
        self.assertEqual(roles["qa_engineer"]["status"], "DONE")
        self.assertTrue(
            any(
                "Synthesizing complete" in th
                for th in roles["senior_developer"]["thoughts"]
            )
        )
        self.assertIsNotNone(office.get("current_handoff"))

    def test_cloud_fallback_engages_online_and_blocks_offline(self):
        def failing_local_exec(_argv):
            return 1  # simulate local failure/OOM

        with (
            mock.patch.object(
                multi_agent, "_is_internet_allowed_safely", return_value=True
            ),
            mock.patch.object(
                multi_agent, "_has_usable_cloud_models", return_value=True
            ),
            mock.patch(
                "research.cloud_ai.query_cloud_ai",
                return_value=(
                    True,
                    "<thought>Cloud fallback succeeded.</thought>Final cloud engineering output ready.",
                ),
            ) as mock_cloud,
        ):
            team = multi_agent.MultiAgentTeam(
                model_name="llama3.2:3b",
                executor=failing_local_exec,
                output_fn=lambda _: None,
                allow_cloud_fallback=True,
            )
            out = team._call_agent_persona(
                role="senior_developer",
                system_role="Principal Software Engineer",
                instructions="Return complete result.",
                user_prompt="Create helper function",
            )
            self.assertIn("Final cloud engineering output", out)
            self.assertGreaterEqual(mock_cloud.call_count, 1)
            snap = team.get_office_snapshot()
            self.assertTrue(snap["roles"]["senior_developer"]["cloud_fallback_used"])
            self.assertTrue(
                any(m.performative == "FAILOVER" for m in team.conversation_log)
            )

        # Negative control: Offline Air-Gap active -> ZERO cloud calls even with allow_cloud_fallback=True
        with (
            mock.patch.object(
                multi_agent, "_is_internet_allowed_safely", return_value=False
            ),
            mock.patch("research.cloud_ai.query_cloud_ai") as mock_cloud_off,
        ):
            team_off = multi_agent.MultiAgentTeam(
                model_name="llama3.2:3b",
                executor=failing_local_exec,
                output_fn=lambda _: None,
                allow_cloud_fallback=True,
            )
            out_off = team_off._call_agent_persona(
                role="senior_developer",
                system_role="Principal Software Engineer",
                instructions="Return complete result.",
                user_prompt="Create helper function",
            )
            self.assertEqual(out_off, "")
            mock_cloud_off.assert_not_called()
            thoughts = team_off.get_office_snapshot()["roles"]["senior_developer"][
                "thoughts"
            ]
            self.assertTrue(any("Offline Air-Gap" in th for th in thoughts))

    def test_bridge_async_team_run_status_and_cancel_json_roundtrip(self):
        import contextlib
        import json
        import threading
        import time
        import urllib.request
        from http.server import ThreadingHTTPServer

        from desktop import bridge_server

        def slow_workflow(self_team, task_prompt, **kwargs):
            self_team._office_state["status"] = "RUNNING"
            self_team._set_role_state(
                "explorer",
                status="WORKING",
                progress_pct=40,
                current_task="Scanning",
                overall_pct=15,
            )
            # Hold deterministically until cancelled (or bounded safety timeout) so cancel never races completion
            for _ in range(250):
                if self_team._is_cancelled():
                    return {
                        "error": "Sprint cancelled by user.",
                        "office_state": self_team.get_office_snapshot(),
                    }
                time.sleep(0.02)
            return {
                "plan": "Plan ready",
                "code_updates": {"app.js": "console.log('ok');"},
                "office_state": self_team.get_office_snapshot(),
            }

        srv = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        hdrs = {
            "Content-Type": "application/json",
            "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
        }
        try:
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(bridge_server, "PORT", port))
                stack.enter_context(
                    mock.patch.object(
                        bridge_server, "ensure_ollama_server", return_value=True
                    )
                )
                for ma_mod in {
                    multi_agent,
                    sys.modules.get("multi_agent"),
                    sys.modules.get("research.multi_agent"),
                }:
                    if ma_mod is not None:
                        stack.enter_context(
                            mock.patch.object(
                                ma_mod, "discover_available_models", return_value=[]
                            )
                        )
                        stack.enter_context(
                            mock.patch.object(
                                ma_mod.MultiAgentTeam,
                                "run_collaborative_workflow",
                                slow_workflow,
                            )
                        )

                req_run = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/team/run",
                    data=json.dumps(
                        {"task": "Enhance game loop", "async_mode": True}
                    ).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req_run, timeout=5) as r1:
                    d1 = json.loads(r1.read().decode("utf-8"))
                self.assertTrue(d1["success"])
                run_id = d1["run_id"]

                d2 = {}
                for _ in range(80):
                    time.sleep(0.05)
                    req_st = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/team/status?run_id={run_id}",
                        headers={"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN},
                    )
                    with urllib.request.urlopen(req_st, timeout=5) as r2:
                        d2 = json.loads(r2.read().decode("utf-8"))
                    if int(d2.get("overall_progress_pct", 0)) >= 15:
                        break
                self.assertTrue(d2["success"])
                self.assertEqual(d2["run_id"], run_id)
                self.assertGreaterEqual(int(d2.get("overall_progress_pct", 0)), 15)

                req_can = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/team/cancel",
                    data=json.dumps({"run_id": run_id}).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req_can, timeout=5) as r3:
                    d3 = json.loads(r3.read().decode("utf-8"))
                self.assertTrue(d3["success"])
                self.assertTrue(d3["cancelled"])
                self.assertEqual(d3["status"], "CANCELLED")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_peer_to_peer_consult_and_debugger_escalation_to_specialist_and_qa(self):
        def peer_exec(argv):
            prompt = argv[-1]
            if "Role: debugger" in prompt:
                print(
                    "H1: Shader lighting uniforms drift on resize.\nESCALATE_TO: specialist_developer Fix canvas shader uniforms"
                )
            elif "Role: specialist_developer" in prompt:
                print(
                    "### File: game.js\n```javascript\nfunction resizeCanvas(c){ c.width = window.innerWidth; return true; }\n```"
                )
            elif "Role: qa_engineer" in prompt:
                print("VERDICT: PASS - Verified shader fix cleanly.")
            else:
                print("Acknowledged detailed peer request cleanly.")
            return 0

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            (proj / "game.js").write_text(
                "function resizeCanvas() { return false; }\n", encoding="utf-8"
            )
            team = multi_agent.MultiAgentTeam(
                model_name="llama3.2:3b", executor=peer_exec, output_fn=lambda _: None
            )
            dbg_res = team.run_debug_workflow(
                bug_description="Canvas lighting breaks on resize", project_dir=proj
            )

            self.assertEqual(len(dbg_res.get("consultations", [])), 1)
            self.assertEqual(dbg_res["consultations"][0]["to"], "specialist_developer")
            self.assertIn("game.js", dbg_res.get("code_updates", {}))
            office = dbg_res.get("office_state") or {}
            self.assertEqual(office.get("status"), "COMPLETED")
            self.assertEqual(office.get("overall_progress_pct"), 100)
            self.assertTrue(
                any(
                    m.sender_role == "debugger"
                    and m.recipient_role == "specialist_developer"
                    for m in team.conversation_log
                )
            )
            # Direct any-to-any consultation between QA -> Architect
            qa_to_arch = team.consult_teammate(
                "qa_engineer", "planner", "Confirm resize invariants match WBS"
            )
            self.assertIn("Acknowledged", qa_to_arch)
            self.assertTrue(
                any(
                    m.sender_role == "qa_engineer" and m.recipient_role == "planner"
                    for m in team.conversation_log
                )
            )

    def test_dev_server_port_detection_and_preview_loopback_policy(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        from research import terminal_executor

        class _MockPage(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"<!doctype html><html><head><title>Neon Arcade</title></head><body><canvas id='g'></canvas><script></script></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        httpd = HTTPServer(("127.0.0.1", 0), _MockPage)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            url = terminal_executor._detect_descendant_listening_url(
                0, f"Server listening on port {port}", Path(".")
            )
            self.assertEqual(url, f"http://127.0.0.1:{port}")
            self.assertEqual(
                terminal_executor._normalize_dev_url(f"http://0.0.0.0:{port}/"),
                f"http://127.0.0.1:{port}/",
            )

            prev = terminal_executor.inspect_loopback_web_preview(url)
            self.assertTrue(prev["ok"])
            self.assertEqual(prev["title"], "Neon Arcade")
            self.assertTrue(prev["has_canvas"])

            # Negative control: non-loopback target must fail closed
            bad_prev = terminal_executor.inspect_loopback_web_preview(
                "http://example.com:8080"
            )
            self.assertFalse(bad_prev["ok"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_greeting_boilerplate_avoidance_and_deep_reasoning_prompt(self):
        from research import thinking_engine

        sys_p = thinking_engine.format_cognitive_system_prompt(
            "2026-12-06", active_model="gemini-3-flash"
        )
        self.assertIn("Direct Answer Rule", sys_p)
        self.assertIn("Task Completion Discipline", sys_p)
        self.assertNotIn("Hey. I'm HUGUR AI", sys_p)

    def test_bridge_desktop_callbacks_and_slash_email_youtube_open(self):
        import contextlib
        import io
        import webbrowser
        from unittest.mock import patch

        from desktop import bridge_server
        from research import automation

        opened_urls = []
        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)

        with contextlib.ExitStack() as stack:
            stack.enter_context(
                patch.object(
                    bridge_server,
                    "get_all_installed_local_models",
                    return_value=([{"name": "llama3.2:3b"}], None),
                )
            )
            stack.enter_context(
                patch.object(
                    bridge_server,
                    "_execute_local_ollama_query",
                    return_value=(False, ""),
                )
            )
            stack.enter_context(
                patch.object(
                    webbrowser,
                    "open",
                    side_effect=lambda u, **kw: opened_urls.append(u) or True,
                )
            )
            for auto_mod in {automation, sys.modules.get("automation")}:
                if auto_mod is not None:
                    stack.enter_context(
                        patch.object(auto_mod, "copy_to_clipboard", return_value=True)
                    )

            # Regression test: _build_desktop_model_callbacks must not crash with NameError on local models
            plan_fn, _, mode, _ = bridge_server._build_desktop_model_callbacks(
                "llama3.2:3b"
            )
            self.assertTrue(callable(plan_fn))
            self.assertIn(mode, ("local", "none", "cloud"))

            # 1. /youtube open music
            yt_res = handler._execute_chat_pipeline_sync(
                {"prompt": "/youtube open music", "model": "llama3.2:3b"}
            )
            self.assertTrue(yt_res.get("is_automation"))
            self.assertEqual(yt_res.get("automation_kind"), "web_search")
            self.assertTrue(
                any("youtube.com/results?search_query=music" in u for u in opened_urls)
            )

            # 2. Bare /youtube (no args)
            opened_urls.clear()
            yt_bare = handler._execute_chat_pipeline_sync(
                {"prompt": "/youtube", "model": "llama3.2:3b"}
            )
            self.assertTrue(yt_bare.get("is_automation"))
            self.assertEqual(opened_urls, ["https://www.youtube.com/"])

            # 3. Natural Singlish mail request + /mail command
            opened_urls.clear()
            mail_nat = handler._execute_chat_pipeline_sync(
                {"prompt": "mama mail ekak yawanna hadanna", "model": "llama3.2:3b"}
            )
            self.assertTrue(mail_nat.get("is_automation"))
            self.assertEqual(mail_nat.get("automation_kind"), "email")
            self.assertTrue(any("mail.google.com/mail/" in u for u in opened_urls))

            opened_urls.clear()
            mail_slash = handler._execute_chat_pipeline_sync(
                {
                    "prompt": "/mail boss@example.com leave tomorrow",
                    "model": "llama3.2:3b",
                }
            )
            self.assertTrue(mail_slash.get("is_automation"))
            self.assertEqual(mail_slash.get("automation_kind"), "email")
            self.assertTrue(any("boss%40example.com" in u for u in opened_urls))

            # 4. /open Chrome and negative control for dangerous command
            chrome_intent = automation.parse_automation_intent(
                "chrome", sub_action="open"
            )
            self.assertIsNotNone(chrome_intent)
            self.assertEqual(chrome_intent.get("kind"), "open_app")

            ok_bad, _ = automation.execute_automation_task(
                "rm -rf /", sub_action="auto", stream=io.StringIO()
            )
            self.assertFalse(ok_bad)

    def test_static_preview_entry_discovery_security_and_negative_controls(self):
        import http.client
        import json
        import threading
        import urllib.error
        import urllib.parse
        import urllib.request
        import webbrowser
        from http.server import ThreadingHTTPServer
        from unittest.mock import MagicMock, patch

        from desktop import bridge_server

        with (
            tempfile.TemporaryDirectory() as td,
            tempfile.TemporaryDirectory() as td_unreg,
        ):
            root = Path(td)
            unreg = Path(td_unreg)
            (unreg / "index.html").write_text(
                "<html><body>Unregistered</body></html>", encoding="utf-8"
            )

            fake_projects = {
                "active_project": str(root),
                "projects": [{"name": "PreviewApp", "path": str(root)}],
            }
            fake_cf = MagicMock()
            fake_cf.list_folders.return_value = []

            with (
                patch.object(
                    bridge_server, "load_projects_data", return_value=fake_projects
                ),
                patch.object(bridge_server, "_connected_folders_mgr", fake_cf),
            ):
                # 0. Negative control: unregistered workspace rejected with 403
                unreg_res = bridge_server._start_or_reuse_static_preview(str(unreg))
                self.assertFalse(unreg_res["success"])
                self.assertEqual(unreg_res.get("status_code"), 403)

                # 1. Negative control: registered empty/non-web directory returns explicit helpful error
                no_html = bridge_server._start_or_reuse_static_preview(str(root))
                self.assertFalse(no_html["success"])
                self.assertIn("No HTML entry page", no_html["error"])

                # 2. Nested public/index.html + relative CSS asset + secret file guard
                pub = root / "public"
                pub.mkdir()
                (pub / "index.html").write_text(
                    "<!doctype html><html><head><title>Preview App</title><link rel='stylesheet' href='styles.css'></head><body><h1>Hi</h1></body></html>",
                    encoding="utf-8",
                )
                (pub / "styles.css").write_text(
                    "body { color: #222; }\n", encoding="utf-8"
                )
                (root / ".env").write_text("SECRET_KEY=topsecret\n", encoding="utf-8")

                res = bridge_server._start_or_reuse_static_preview(str(root))
                self.assertTrue(res["success"], res)
                self.assertEqual(res["entry_file"], "public/index.html")
                self.assertIn("/_preview/", res["url"])
                self.assertTrue(res["url"].endswith("/public/index.html"))
                self.assertTrue(res["preview"]["ok"])
                self.assertEqual(res["preview"]["title"], "Preview App")

                # Relative CSS asset resolves cleanly under the capability-scoped preview URL
                css_url = urllib.parse.urljoin(res["url"], "styles.css")
                with urllib.request.urlopen(css_url, timeout=5) as css_resp:
                    self.assertEqual(css_resp.status, 200)
                    self.assertIn("color: #222", css_resp.read().decode("utf-8"))

                # Secret file blocked even with valid capability token
                base_url = res["url"].rsplit("public/index.html", 1)[0]
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"{base_url}.env", timeout=5)
                self.assertEqual(ctx.exception.code, 404)
                ctx.exception.close()

                # Direct preview listener negative controls: missing token, wrong token, bad Host, bad Origin -> 403
                parsed_prev = urllib.parse.urlparse(res["url"])
                prev_port = parsed_prev.port
                assert prev_port is not None

                def raw_preview_get(req_path: str, hdrs: dict | None = None) -> int:
                    conn = http.client.HTTPConnection("127.0.0.1", prev_port, timeout=5)
                    conn.request("GET", req_path, headers=hdrs or {})
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    return resp.status

                self.assertEqual(raw_preview_get("/public/index.html"), 403)
                self.assertEqual(
                    raw_preview_get("/_preview/invalid-token/public/index.html"), 403
                )
                self.assertEqual(
                    raw_preview_get(parsed_prev.path, {"Host": "evil.example.com"}), 403
                )
                self.assertEqual(
                    raw_preview_get(
                        parsed_prev.path, {"Origin": "http://evil.example.com"}
                    ),
                    403,
                )

                # 3. /api/desktop/open_preview rejects external SSRF URL & unregistered project_dir with 403
                srv = ThreadingHTTPServer(
                    ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
                )
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    headers = {
                        "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                        "Content-Type": "application/json",
                    }

                    def post_preview(payload):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        conn.request(
                            "POST",
                            "/api/desktop/open_preview",
                            body=json.dumps(payload).encode("utf-8"),
                            headers=headers,
                        )
                        resp = conn.getresponse()
                        data = json.loads(resp.read().decode("utf-8"))
                        conn.close()
                        return resp.status, data

                    st_evil, d_evil = post_preview({"url": "https://evil.example.com/"})
                    self.assertEqual(st_evil, 403)
                    self.assertFalse(d_evil["success"])

                    st_unreg, d_unreg = post_preview(
                        {
                            "project_dir": str(unreg),
                            "open_browser": False,
                            "inspect": False,
                        }
                    )
                    self.assertEqual(st_unreg, 403)
                    self.assertFalse(d_unreg["success"])

                    started_urls = []
                    with (
                        patch.object(webbrowser, "open", return_value=False),
                        patch.object(bridge_server.sys, "platform", "win32"),
                        patch.object(
                            bridge_server.os,
                            "startfile",
                            side_effect=started_urls.append,
                            create=True,
                        ),
                    ):
                        st_ok, d_ok = post_preview(
                            {
                                "project_dir": str(root),
                                "open_browser": True,
                                "inspect": True,
                            }
                        )
                    self.assertEqual(st_ok, 200)
                    self.assertTrue(d_ok["success"])
                    self.assertTrue(d_ok["opened"])
                    self.assertEqual(started_urls, [res["url"]])
                    self.assertEqual(d_ok["entry_file"], "public/index.html")
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_team_status_releases_lock_before_idle_office_build(self):
        import threading
        import time

        from desktop import bridge_server

        entered = threading.Event()
        sent_payloads = []
        waiter_elapsed_ms = []

        def slow_idle_build():
            entered.set()
            time.sleep(0.15)
            return {
                "run_id": "",
                "status": "IDLE",
                "overall_progress_pct": 0,
                "active_role": "project_manager",
                "current_handoff": None,
                "execution_policy": {"mode": "sequential_local"},
                "roles": {},
                "tickets": {"tickets": [{"id": "T1"}]},
                "budget": {},
                "org_chart": {},
                "office_control": {
                    "org_chart": {},
                    "budget_config": {},
                    "routines": [],
                    "para": {},
                },
                "messages": [],
                "raw_log": "",
            }

        def run_status():
            handler = bridge_server.PAIBridgeHandler.__new__(
                bridge_server.PAIBridgeHandler
            )
            handler._send_json = lambda payload, status=200: sent_payloads.append(
                (status, payload)
            )
            from desktop.bridge.controllers.team import handle_team_status

            handle_team_status(handler, {"run_id": ["nonexistent_run_id"]})

        def acquire_lock_while_idle_building():
            self.assertTrue(entered.wait(timeout=3.0), "Idle builder was never entered")
            t0 = time.perf_counter()
            with bridge_server._TEAM_RUNS_LOCK:
                pass
            waiter_elapsed_ms.append((time.perf_counter() - t0) * 1000.0)

        with (
            mock.patch.object(bridge_server, "_TEAM_RUNS", {}),
            mock.patch.object(bridge_server, "_TEAM_LATEST_RUN_ID", ""),
            mock.patch.object(
                bridge_server, "_build_idle_office_state", side_effect=slow_idle_build
            ),
        ):
            t_status = threading.Thread(target=run_status)
            t_waiter = threading.Thread(target=acquire_lock_while_idle_building)
            t_status.start()
            t_waiter.start()
            t_status.join(timeout=5.0)
            t_waiter.join(timeout=5.0)

        self.assertEqual(len(waiter_elapsed_ms), 1)
        self.assertLess(
            waiter_elapsed_ms[0],
            20.0,
            f"Expected _TEAM_RUNS_LOCK acquisition under 20 ms during idle build, got {waiter_elapsed_ms[0]:.2f} ms",
        )
        self.assertEqual(len(sent_payloads), 1)
        self.assertEqual(sent_payloads[0][0], 200)
        self.assertTrue(sent_payloads[0][1]["success"])
        self.assertEqual(sent_payloads[0][1]["status"], "IDLE")

    def test_team_status_deduplicates_office_control_snapshot_on_idle_and_refreshes_on_active(
        self,
    ):
        from desktop import bridge_server

        fake_org = {
            "project_manager": {
                "title": "Project Manager",
                "badge": "Lead",
                "lifecycle_state": "active",
                "reports_to": None,
                "charter": "Coordinate delivery",
                "desired_skills": ["planning"],
            }
        }
        fake_budget_cfg = {"calls_limit": 24, "token_budget": 90_000}
        fake_ctrl_snap = {
            "org_chart": fake_org,
            "budget_config": fake_budget_cfg,
            "routines": [],
            "para": {"projects": 0},
        }
        fake_tickets = {"tickets": [{"id": "T-100", "title": "Verify office status"}]}
        expected_idle_keys = {
            "success",
            "run_id",
            "status",
            "overall_progress_pct",
            "active_role",
            "current_handoff",
            "execution_policy",
            "roles",
            "tickets",
            "budget",
            "org_chart",
            "office_control",
            "messages",
            "raw_log",
        }

        idle_payloads = []
        with (
            mock.patch.object(bridge_server, "_TEAM_RUNS", {}),
            mock.patch.object(bridge_server, "_TEAM_LATEST_RUN_ID", ""),
            mock.patch.object(
                bridge_server._office_control, "snapshot", return_value=fake_ctrl_snap
            ) as mock_snap,
            mock.patch.object(
                bridge_server._office_control,
                "load_org_roster",
                side_effect=AssertionError("redundant load_org_roster call"),
            ),
            mock.patch.object(
                bridge_server._office_control,
                "load_budget_config",
                side_effect=AssertionError("redundant load_budget_config call"),
            ),
            mock.patch.object(
                bridge_server._backlog_ticket_board,
                "snapshot",
                return_value=fake_tickets,
            ),
            mock.patch.object(
                multi_agent, "discover_available_models", return_value=[]
            ),
        ):
            handler = bridge_server.PAIBridgeHandler.__new__(
                bridge_server.PAIBridgeHandler
            )
            handler._send_json = lambda payload, status=200: idle_payloads.append(
                (status, payload)
            )
            from desktop.bridge.controllers.team import handle_team_status

            handle_team_status(handler, {})

        self.assertEqual(mock_snap.call_count, 1)
        self.assertEqual(len(idle_payloads), 1)
        status_code, payload = idle_payloads[0]
        self.assertEqual(status_code, 200)
        self.assertEqual(set(payload.keys()), expected_idle_keys)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["status"], "IDLE")
        self.assertEqual(payload["org_chart"], fake_org)
        self.assertEqual(payload["office_control"], fake_ctrl_snap)
        self.assertEqual(payload["budget"]["calls_limit"], 24)
        self.assertEqual(payload["budget"]["token_budget"], 90_000)

        # Active run still refreshes office_control and only calls load_org_roster when org_chart is absent
        refreshed_ctrl = {**fake_ctrl_snap, "para": {"projects": 3}}
        active_runs = {
            "team_active_1": {
                "run_id": "team_active_1",
                "status": "RUNNING",
                "overall_progress_pct": 42,
                "tickets": fake_tickets,
                "office_control": fake_ctrl_snap,
                "_internal": "hidden",
            }
        }
        active_payloads = []
        with (
            mock.patch.object(bridge_server, "_TEAM_RUNS", active_runs),
            mock.patch.object(bridge_server, "_TEAM_LATEST_RUN_ID", "team_active_1"),
            mock.patch.object(
                bridge_server._office_control, "snapshot", return_value=refreshed_ctrl
            ) as mock_active_snap,
            mock.patch.object(
                bridge_server._office_control, "load_org_roster", return_value=fake_org
            ) as mock_active_roster,
        ):
            handler = bridge_server.PAIBridgeHandler.__new__(
                bridge_server.PAIBridgeHandler
            )
            handler._send_json = lambda payload, status=200: active_payloads.append(
                (status, payload)
            )
            from desktop.bridge.controllers.team import handle_team_status

            handle_team_status(handler, {"run_id": ["team_active_1"]})

        self.assertEqual(mock_active_snap.call_count, 1)
        self.assertEqual(mock_active_roster.call_count, 1)
        self.assertEqual(len(active_payloads), 1)
        act_payload = active_payloads[0][1]
        self.assertEqual(act_payload["office_control"], refreshed_ctrl)
        self.assertEqual(act_payload["org_chart"], fake_org)
        self.assertNotIn("_internal", act_payload)

    def test_loopback_preview_and_open_preview_block_disallowed_redirects(self):
        import json
        import os
        import threading
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from desktop import bridge_server
        from research import terminal_executor

        class _TestHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = os.name != "nt"

        canary_hits = []

        class _CanaryHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                canary_hits.append(self.path)
                body = b"<!doctype html><html><head><title>CanaryRedirectTarget</title></head><body>canary</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        target_srv = _TestHTTPServer(("127.0.0.2", 0), _CanaryHandler)
        target_port = target_srv.server_address[1]
        threading.Thread(target=target_srv.serve_forever, daemon=True).start()
        canary_url = f"http://127.0.0.2:{target_port}/canary"

        class _RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/to-canary":
                    self.send_response(302)
                    self.send_header("Location", canary_url)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/to-metadata":
                    self.send_response(302)
                    self.send_header(
                        "Location", "http://169.254.169.254/latest/meta-data/"
                    )
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/to-file":
                    self.send_response(302)
                    self.send_header("Location", "file:///etc/passwd")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/loop":
                    self.send_response(302)
                    self.send_header("Location", "/loop")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/relative":
                    self.send_response(302)
                    self.send_header("Location", "/login")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/login":
                    body = b"<!doctype html><html><head><title>Login Page</title></head><body>ok</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def log_message(self, *args):
                pass

        redir_srv = _TestHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redir_port = redir_srv.server_address[1]
        threading.Thread(target=redir_srv.serve_forever, daemon=True).start()

        bridge_srv = _TestHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        bridge_port = bridge_srv.server_address[1]
        threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()

        try:
            # 1. Direct inspect_loopback_web_preview blocks 302 -> 127.0.0.2 canary without contacting it
            res_canary = terminal_executor.inspect_loopback_web_preview(
                f"http://127.0.0.1:{redir_port}/to-canary"
            )
            self.assertFalse(res_canary["ok"])
            self.assertTrue(res_canary.get("blocked"))
            self.assertNotEqual(res_canary.get("title"), "CanaryRedirectTarget")

            # 2. Direct inspect_loopback_web_preview blocks 302 -> link-local metadata IP and file:// scheme
            res_meta = terminal_executor.inspect_loopback_web_preview(
                f"http://127.0.0.1:{redir_port}/to-metadata"
            )
            self.assertFalse(res_meta["ok"])
            self.assertTrue(res_meta.get("blocked"))

            res_file = terminal_executor.inspect_loopback_web_preview(
                f"http://127.0.0.1:{redir_port}/to-file"
            )
            self.assertFalse(res_file["ok"])
            self.assertTrue(res_file.get("blocked"))

            # 3. Redirect loops are capped cleanly as blocked without leaking tracebacks
            res_loop = terminal_executor.inspect_loopback_web_preview(
                f"http://127.0.0.1:{redir_port}/loop"
            )
            self.assertFalse(res_loop["ok"])
            self.assertTrue(res_loop.get("blocked"))
            self.assertNotIn("Traceback", str(res_loop.get("error") or ""))

            # 4. Same-host relative loopback redirect continues to work
            res_rel = terminal_executor.inspect_loopback_web_preview(
                f"http://127.0.0.1:{redir_port}/relative"
            )
            self.assertTrue(res_rel["ok"])
            self.assertEqual(res_rel["title"], "Login Page")

            # 5. POST /api/desktop/open_preview blocks redirect to disallowed host without hitting canary or opening browser
            req = urllib.request.Request(
                f"http://127.0.0.1:{bridge_port}/api/desktop/open_preview",
                data=json.dumps(
                    {
                        "url": f"http://127.0.0.1:{redir_port}/to-canary",
                        "open_browser": True,
                        "inspect": True,
                    }
                ).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                },
                method="POST",
            )
            no_proxy_opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({})
            )
            with (
                mock.patch.object(
                    bridge_server.webbrowser, "open", return_value=True
                ) as mock_browser_open,
                mock.patch.object(
                    bridge_server.os, "startfile", create=True
                ) as mock_startfile,
                no_proxy_opener.open(req, timeout=5) as resp,
            ):
                data = json.loads(resp.read().decode("utf-8"))
            self.assertFalse(data["preview"]["ok"])
            self.assertTrue(data["preview"].get("blocked"))
            self.assertFalse(data["opened"])
            mock_browser_open.assert_not_called()
            mock_startfile.assert_not_called()
            self.assertNotIn("CanaryRedirectTarget", json.dumps(data))
            self.assertEqual(canary_hits, [])
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            redir_srv.shutdown()
            redir_srv.server_close()
            target_srv.shutdown()
            target_srv.server_close()

    def test_preview_and_open_preview_block_forbidden_loopback_ports(self):
        import json
        import os
        import threading
        import urllib.error
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from desktop import bridge_server
        from research import terminal_executor

        # Privileged ports (explicit and implicit 80) raise _LoopbackRedirectBlocked
        for priv_url in (
            "http://127.0.0.1:80/",
            "http://127.0.0.1/",
            "http://localhost:443/",
            "http://127.0.0.1:22/",
        ):
            with self.assertRaises(terminal_executor._LoopbackRedirectBlocked):
                terminal_executor._validate_loopback_preview_url(priv_url)

        class _TestHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = os.name != "nt"

        bridge_get_hits = []

        class _CountingBridgeHandler(bridge_server.PAIBridgeHandler):
            def do_GET(self):
                bridge_get_hits.append(self.path)
                super().do_GET()

        class _DevHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"<!doctype html><html><head><title>PreviewDevOK</title></head><body>ok</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        bridge_srv = _TestHTTPServer(("127.0.0.1", 0), _CountingBridgeHandler)
        bridge_port = bridge_srv.server_address[1]
        threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()

        dev_srv = _TestHTTPServer(("127.0.0.1", 0), _DevHandler)
        dev_port = dev_srv.server_address[1]
        threading.Thread(target=dev_srv.serve_forever, daemon=True).start()

        no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _post_open_preview(payload: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"http://127.0.0.1:{bridge_port}/api/desktop/open_preview",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                },
                method="POST",
            )
            try:
                with no_proxy_opener.open(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        try:
            with (
                mock.patch.object(
                    bridge_server.webbrowser, "open", return_value=True
                ) as mock_browser_open,
                mock.patch.object(
                    bridge_server.os, "startfile", create=True
                ) as mock_startfile,
            ):
                # 1. With HUGUR_BRIDGE_PORT set: direct validator + endpoint (inspect=True & inspect=False) return 403
                with mock.patch.dict(
                    os.environ,
                    {
                        "HUGUR_BRIDGE_PORT": str(bridge_port),
                        "PAI_BRIDGE_PORT": str(bridge_port),
                    },
                ):
                    with self.assertRaises(terminal_executor._LoopbackRedirectBlocked):
                        terminal_executor._validate_loopback_preview_url(
                            f"http://127.0.0.1:{bridge_port}/"
                        )
                    code1, data1 = _post_open_preview(
                        {
                            "url": f"http://127.0.0.1:{bridge_port}/",
                            "open_browser": False,
                            "inspect": True,
                        }
                    )
                    self.assertEqual(code1, 403)
                    self.assertFalse(data1["success"])

                    code2, data2 = _post_open_preview(
                        {
                            "url": f"http://127.0.0.1:{bridge_port}/",
                            "open_browser": True,
                            "inspect": False,
                        }
                    )
                    self.assertEqual(code2, 403)
                    self.assertFalse(data2["success"])

                # 2. Even without HUGUR_BRIDGE_PORT env var, live bound server port is rejected with 403
                with mock.patch.dict(
                    os.environ, {"HUGUR_BRIDGE_PORT": "", "PAI_BRIDGE_PORT": ""}
                ):
                    code3, data3 = _post_open_preview(
                        {
                            "url": f"http://127.0.0.1:{bridge_port}/",
                            "open_browser": True,
                            "inspect": False,
                        }
                    )
                    self.assertEqual(code3, 403)
                    self.assertFalse(data3["success"])

                # 3. Privileged port 80 is rejected with 403 even when inspect=False
                code4, data4 = _post_open_preview(
                    {
                        "url": "http://127.0.0.1:80/",
                        "open_browser": True,
                        "inspect": False,
                    }
                )
                self.assertEqual(code4, 403)
                self.assertFalse(data4["success"])

                mock_browser_open.assert_not_called()
                mock_startfile.assert_not_called()
                self.assertEqual(bridge_get_hits, [])

                # 4. Legitimate unprivileged dev-server port continues to work
                code_ok, data_ok = _post_open_preview(
                    {
                        "url": f"http://127.0.0.1:{dev_port}/",
                        "open_browser": False,
                        "inspect": True,
                    }
                )
                self.assertEqual(code_ok, 200)
                self.assertTrue(data_ok["success"])
                self.assertTrue(data_ok["preview"]["ok"])
                self.assertEqual(data_ok["preview"]["title"], "PreviewDevOK")
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            dev_srv.shutdown()
            dev_srv.server_close()


if __name__ == "__main__":
    unittest.main()
