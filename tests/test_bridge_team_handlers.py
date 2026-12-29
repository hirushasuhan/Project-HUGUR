"""Unit tests for PAIBridgeHandler team explore and debug async dispatchers."""

from __future__ import annotations

import ast
import builtins
import json
import os
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server  # noqa: E402
import desktop.workspace_guard as workspace_guard  # noqa: E402


@dataclass
class _FakeMessage:
    msg_id: str
    sender_role: str
    sender_model: str
    recipient_role: str
    performative: str
    content: str
    timestamp: str


class _RecordingHandler(bridge_server.PAIBridgeHandler):
    """Minimal PAIBridgeHandler test double that records JSON responses."""

    def __init__(self) -> None:
        self.responses: list[tuple[int, dict[str, Any]]] = []

    def _send_json(self, data: Any, status: int = 200) -> None:
        self.responses.append((status, data))


class _FakeMultiAgentTeam:
    """Configurable MultiAgentTeam stub for sync and async dispatch tests."""

    instances: list[_FakeMultiAgentTeam] = []
    explore_fn: (
        Callable[[_FakeMultiAgentTeam, str, Path | None], dict[str, Any]] | None
    ) = None
    debug_fn: (
        Callable[[_FakeMultiAgentTeam, str, Path | None, str | None], dict[str, Any]]
        | None
    ) = None

    def __init__(
        self,
        output_fn: Callable[[Any], None] | None = None,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.output_fn = output_fn
        self.event_callback = event_callback
        self.cancel_event = cancel_event
        self.conversation_log: list[_FakeMessage] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.__class__.instances.append(self)

    def get_office_snapshot(self) -> dict[str, Any]:
        return {
            "active_role": "qa_engineer",
            "current_handoff": "dev->qa",
            "roles": {"qa_engineer": {"status": "done"}},
        }

    def run_code_exploration(
        self, query: str, project_dir: Path | None = None
    ) -> dict[str, Any]:
        self.calls.append(("explore", {"query": query, "project_dir": project_dir}))
        if self.__class__.explore_fn is not None:
            return self.__class__.explore_fn(self, query, project_dir)
        return {
            "findings": f"Findings for {query}",
            "citations": ["desktop/bridge_server.py:7199"],
            "scanned_files": ["desktop/bridge_server.py"],
        }

    def run_debug_workflow(
        self,
        bug_description: str,
        project_dir: Path | None = None,
        test_cmd: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "debug",
                {
                    "bug_description": bug_description,
                    "project_dir": project_dir,
                    "test_cmd": test_cmd,
                },
            )
        )
        if self.__class__.debug_fn is not None:
            return self.__class__.debug_fn(self, bug_description, project_dir, test_cmd)
        return {
            "summary": f"Fixed {bug_description}",
            "code_updates": {"app.py": "print('fixed')"},
            "qa_verdict": "PASS",
        }


class TestBridgeTeamHandlers(unittest.TestCase):
    def setUp(self) -> None:
        _FakeMultiAgentTeam.instances = []
        _FakeMultiAgentTeam.explore_fn = None
        _FakeMultiAgentTeam.debug_fn = None
        with bridge_server._TEAM_RUNS_LOCK:
            self._orig_runs = dict(bridge_server._TEAM_RUNS)
            self._orig_cancels = dict(bridge_server._TEAM_CANCEL_EVENTS)
            self._orig_latest = bridge_server._TEAM_LATEST_RUN_ID
            bridge_server._TEAM_RUNS.clear()
            bridge_server._TEAM_CANCEL_EVENTS.clear()
            bridge_server._TEAM_LATEST_RUN_ID = ""

    def tearDown(self) -> None:
        with bridge_server._TEAM_RUNS_LOCK:
            bridge_server._TEAM_RUNS.clear()
            bridge_server._TEAM_RUNS.update(self._orig_runs)
            bridge_server._TEAM_CANCEL_EVENTS.clear()
            bridge_server._TEAM_CANCEL_EVENTS.update(self._orig_cancels)
            bridge_server._TEAM_LATEST_RUN_ID = self._orig_latest

    def _patch_multi_agent(self):
        fake_mod = types.ModuleType("research.multi_agent")
        fake_mod.MultiAgentTeam = _FakeMultiAgentTeam
        return mock.patch.dict(sys.modules, {"research.multi_agent": fake_mod})

    def test_validation_errors_return_400_without_starting_ollama(self) -> None:
        handler = _RecordingHandler()
        with mock.patch.object(bridge_server, "ensure_ollama_server") as mock_ollama:
            handler._handle_team_explore({"query": "   "})
            handler._handle_team_debug({"bug": ""})

        self.assertEqual(
            handler.responses,
            [
                (400, {"error": "Exploration query required."}),
                (400, {"error": "Bug description required for debugging."}),
            ],
        )
        mock_ollama.assert_not_called()

    def test_sync_explore_resolves_project_dir_and_returns_result(self) -> None:
        handler = _RecordingHandler()
        with (
            tempfile.TemporaryDirectory() as tmp_dir,
            self._patch_multi_agent(),
            mock.patch.object(bridge_server, "ensure_ollama_server") as mock_ollama,
        ):
            handler._handle_team_explore(
                {
                    "query": "  trace routing  ",
                    "project_dir": tmp_dir,
                    "async_mode": False,
                }
            )

            mock_ollama.assert_called_once()
            self.assertEqual(len(_FakeMultiAgentTeam.instances), 1)
            self.assertEqual(
                _FakeMultiAgentTeam.instances[0].calls,
                [
                    (
                        "explore",
                        {
                            "query": "trace routing",
                            "project_dir": Path(tmp_dir).resolve(),
                        },
                    )
                ],
            )
            self.assertEqual(len(handler.responses), 1)
            status, payload = handler.responses[0]
            self.assertEqual(status, 200)
            self.assertTrue(payload["success"])
            self.assertEqual(payload["findings"], "Findings for trace routing")
            self.assertEqual(payload["citations"], ["desktop/bridge_server.py:7199"])
            self.assertEqual(payload["scanned_files"], ["desktop/bridge_server.py"])

    def test_sync_debug_normalizes_empty_test_cmd_and_missing_dir(self) -> None:
        handler = _RecordingHandler()
        with (
            self._patch_multi_agent(),
            mock.patch.object(bridge_server, "ensure_ollama_server") as mock_ollama,
        ):
            handler._handle_team_debug(
                {
                    "bug": "crash on startup",
                    "project_dir": "/nonexistent/path/for/test",
                    "test_cmd": "   ",
                    "async_mode": False,
                }
            )
            handler._handle_team_debug(
                {
                    "bug": "timeout bug",
                    "test_cmd": " pytest -q ",
                    "async_mode": False,
                }
            )

        self.assertEqual(mock_ollama.call_count, 2)
        self.assertEqual(
            _FakeMultiAgentTeam.instances[0].calls,
            [
                (
                    "debug",
                    {
                        "bug_description": "crash on startup",
                        "project_dir": None,
                        "test_cmd": None,
                    },
                )
            ],
        )
        self.assertEqual(
            _FakeMultiAgentTeam.instances[1].calls,
            [
                (
                    "debug",
                    {
                        "bug_description": "timeout bug",
                        "project_dir": None,
                        "test_cmd": "pytest -q",
                    },
                )
            ],
        )
        status, payload = handler.responses[0]
        self.assertEqual(status, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["qa_verdict"], "PASS")

    def test_async_explore_lifecycle_events_and_snapshot_fields(self) -> None:
        handler = _RecordingHandler()
        created_threads: list[threading.Thread] = []
        real_thread = threading.Thread

        def _capture_thread(*args: Any, **kwargs: Any) -> threading.Thread:
            thread = real_thread(*args, **kwargs)
            created_threads.append(thread)
            return thread

        def _explore_impl(
            team: _FakeMultiAgentTeam, query: str, project_dir: Path | None
        ) -> dict[str, Any]:
            assert team.output_fn is not None
            assert team.event_callback is not None
            team.output_fn("scanning files")
            team.output_fn("done")
            team.event_callback(
                {
                    "status": "RUNNING",
                    "deliverables": {"interim_note": "found handler", "empty_val": ""},
                }
            )
            team.conversation_log.append(
                _FakeMessage(
                    msg_id="m1",
                    sender_role="explorer",
                    sender_model="qwen",
                    recipient_role="project_manager",
                    performative="INFORM",
                    content="Mapped routes",
                    timestamp="2026-01-01T00:00:00Z",
                )
            )
            return {
                "findings": "Detailed findings",
                "citations": ["a.py:1"],
                "scanned_files": ["a.py", "b.py"],
                "office_state": {
                    "active_role": "explorer",
                    "current_handoff": "pm->explorer",
                    "roles": {"explorer": {"status": "completed"}},
                },
            }

        _FakeMultiAgentTeam.explore_fn = _explore_impl

        with (
            self._patch_multi_agent(),
            mock.patch.object(bridge_server, "ensure_ollama_server"),
            mock.patch.object(
                bridge_server.threading, "Thread", side_effect=_capture_thread
            ),
        ):
            handler._handle_team_explore({"query": "map routes", "async_mode": True})

        self.assertEqual(len(created_threads), 1)
        thread = created_threads[0]
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(thread.daemon)

        status, resp = handler.responses[0]
        self.assertEqual(status, 200)
        self.assertTrue(resp["success"])
        self.assertTrue(resp["async"])
        run_id = resp["run_id"]
        self.assertTrue(run_id.startswith("explore_"))
        self.assertEqual(resp["task"], "Scout: map routes")
        self.assertEqual(resp["status"], "RUNNING")
        self.assertEqual(resp["overall_progress_pct"], 6)
        self.assertEqual(thread.name, f"HUGURScout-{run_id}")

        with bridge_server._TEAM_RUNS_LOCK:
            self.assertIn(run_id, bridge_server._TEAM_CANCEL_EVENTS)
            snap = dict(bridge_server._TEAM_RUNS[run_id])

        self.assertEqual(snap["status"], "COMPLETED")
        self.assertTrue(snap["success"])
        self.assertEqual(snap["overall_progress_pct"], 100)
        self.assertEqual(snap["task"], "Scout: map routes")
        self.assertEqual(snap["interim_note"], "found handler")
        self.assertNotIn("empty_val", snap)
        self.assertNotIn("deliverables", snap)
        self.assertEqual(snap["active_role"], "explorer")
        self.assertEqual(snap["current_handoff"], "pm->explorer")
        self.assertEqual(snap["roles"], {"explorer": {"status": "completed"}})
        self.assertEqual(snap["explorer_findings"], "Detailed findings")
        self.assertEqual(snap["citations"], ["a.py:1"])
        self.assertEqual(snap["scanned_files"], ["a.py", "b.py"])
        self.assertEqual(snap["raw_log"], "scanning files\ndone")
        self.assertEqual(
            snap["messages"],
            [
                {
                    "id": "m1",
                    "sender": "explorer",
                    "sender_model": "qwen",
                    "recipient": "project_manager",
                    "performative": "INFORM",
                    "content": "Mapped routes",
                    "timestamp": "2026-01-01T00:00:00Z",
                }
            ],
        )

    def test_async_debug_lifecycle_and_snapshot_fields(self) -> None:
        handler = _RecordingHandler()
        created_threads: list[threading.Thread] = []
        real_thread = threading.Thread

        def _capture_thread(*args: Any, **kwargs: Any) -> threading.Thread:
            thread = real_thread(*args, **kwargs)
            created_threads.append(thread)
            return thread

        with (
            self._patch_multi_agent(),
            mock.patch.object(bridge_server, "ensure_ollama_server"),
            mock.patch.object(
                bridge_server.threading, "Thread", side_effect=_capture_thread
            ),
        ):
            handler._handle_team_debug(
                {"bug": "null pointer", "test_cmd": "pytest", "async_mode": True}
            )

        self.assertEqual(len(created_threads), 1)
        thread = created_threads[0]
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(thread.daemon)

        status, resp = handler.responses[0]
        self.assertEqual(status, 200)
        run_id = resp["run_id"]
        self.assertTrue(run_id.startswith("debug_"))
        self.assertEqual(resp["task"], "Debug: null pointer")
        self.assertEqual(thread.name, f"HUGURDebug-{run_id}")

        with bridge_server._TEAM_RUNS_LOCK:
            snap = dict(bridge_server._TEAM_RUNS[run_id])

        self.assertEqual(snap["status"], "COMPLETED")
        self.assertTrue(snap["success"])
        # Falls back to team.get_office_snapshot() when office_state is absent.
        self.assertEqual(snap["active_role"], "qa_engineer")
        self.assertEqual(snap["current_handoff"], "dev->qa")
        self.assertEqual(snap["code_updates"], {"app.py": "print('fixed')"})
        self.assertEqual(snap["qa_verdict"], "PASS")
        self.assertEqual(snap["debug_report"]["summary"], "Fixed null pointer")

    def test_async_cancellation_marks_snapshot_cancelled(self) -> None:
        for mode in ("explore", "debug"):
            with self.subTest(mode=mode):
                handler = _RecordingHandler()
                created_threads: list[threading.Thread] = []
                real_thread = threading.Thread

                def _capture_thread(
                    *args: Any,
                    _real_thread: Any = real_thread,
                    _threads: list[threading.Thread] = created_threads,
                    **kwargs: Any,
                ) -> threading.Thread:
                    thread = _real_thread(*args, **kwargs)
                    _threads.append(thread)
                    return thread

                def _cancel_explore(
                    team: _FakeMultiAgentTeam, query: str, project_dir: Path | None
                ) -> dict[str, Any]:
                    assert team.cancel_event is not None
                    team.cancel_event.set()
                    return {"findings": "partial", "citations": [], "scanned_files": []}

                def _cancel_debug(
                    team: _FakeMultiAgentTeam,
                    bug_description: str,
                    project_dir: Path | None,
                    test_cmd: str | None,
                ) -> dict[str, Any]:
                    assert team.cancel_event is not None
                    team.cancel_event.set()
                    return {"code_updates": {}, "qa_verdict": "ABORTED"}

                _FakeMultiAgentTeam.explore_fn = _cancel_explore
                _FakeMultiAgentTeam.debug_fn = _cancel_debug

                with (
                    self._patch_multi_agent(),
                    mock.patch.object(bridge_server, "ensure_ollama_server"),
                    mock.patch.object(
                        bridge_server.threading, "Thread", side_effect=_capture_thread
                    ),
                ):
                    if mode == "explore":
                        handler._handle_team_explore(
                            {"query": "cancel me", "async_mode": True}
                        )
                    else:
                        handler._handle_team_debug(
                            {"bug": "cancel me", "async_mode": True}
                        )

                created_threads[0].join(timeout=5)
                run_id = handler.responses[0][1]["run_id"]
                with bridge_server._TEAM_RUNS_LOCK:
                    snap = dict(bridge_server._TEAM_RUNS[run_id])

                self.assertEqual(snap["status"], "CANCELLED")
                self.assertTrue(snap["success"])

    def test_async_exception_marks_snapshot_failed(self) -> None:
        for mode in ("explore", "debug"):
            with self.subTest(mode=mode):
                handler = _RecordingHandler()
                created_threads: list[threading.Thread] = []
                real_thread = threading.Thread

                def _capture_thread(
                    *args: Any,
                    _real_thread: Any = real_thread,
                    _threads: list[threading.Thread] = created_threads,
                    **kwargs: Any,
                ) -> threading.Thread:
                    thread = _real_thread(*args, **kwargs)
                    _threads.append(thread)
                    return thread

                def _fail_explore(*args: Any, **kwargs: Any) -> dict[str, Any]:
                    raise RuntimeError("scout boom")

                def _fail_debug(*args: Any, **kwargs: Any) -> dict[str, Any]:
                    raise ValueError("debug boom")

                _FakeMultiAgentTeam.explore_fn = _fail_explore
                _FakeMultiAgentTeam.debug_fn = _fail_debug

                with (
                    self._patch_multi_agent(),
                    mock.patch.object(bridge_server, "ensure_ollama_server"),
                    mock.patch.object(
                        bridge_server.threading, "Thread", side_effect=_capture_thread
                    ),
                ):
                    if mode == "explore":
                        handler._handle_team_explore(
                            {"query": "explode", "async_mode": True}
                        )
                    else:
                        handler._handle_team_debug(
                            {"bug": "explode", "async_mode": True}
                        )

                created_threads[0].join(timeout=5)
                run_id = handler.responses[0][1]["run_id"]
                with bridge_server._TEAM_RUNS_LOCK:
                    snap = dict(bridge_server._TEAM_RUNS[run_id])

                self.assertEqual(snap["status"], "FAILED")
                self.assertFalse(snap["success"])
                expected_err = (
                    "RuntimeError: scout boom"
                    if mode == "explore"
                    else "ValueError: debug boom"
                )
                self.assertEqual(snap["error"], expected_err)

    def test_multi_agent_import_error_fallback(self) -> None:
        handler = _RecordingHandler()
        fallback_mod = types.ModuleType("multi_agent")
        fallback_mod.MultiAgentTeam = _FakeMultiAgentTeam
        real_import = builtins.__import__

        def _failing_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "research.multi_agent":
                raise ImportError("simulated missing research package")
            return real_import(name, *args, **kwargs)

        with (
            mock.patch.dict(sys.modules, {"multi_agent": fallback_mod}),
            mock.patch.object(builtins, "__import__", side_effect=_failing_import),
            mock.patch.object(bridge_server, "ensure_ollama_server"),
        ):
            handler._handle_team_explore(
                {"query": "fallback check", "async_mode": False}
            )

        self.assertEqual(len(handler.responses), 1)
        status, payload = handler.responses[0]
        self.assertEqual(status, 200)
        self.assertEqual(payload["findings"], "Findings for fallback check")


class _FakePlanMultiAgentTeam(_FakeMultiAgentTeam):
    """MultiAgentTeam stub that also implements sprint and planning workflows."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(
            output_fn=kwargs.get("output_fn"),
            event_callback=kwargs.get("event_callback"),
            cancel_event=kwargs.get("cancel_event"),
        )

    def run_collaborative_workflow(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("run", kwargs))
        return {
            "plan": "ok",
            "code_updates": {},
            "qa_verdict": "PASS",
            "office_state": self.get_office_snapshot(),
        }

    def run_implementation_planning(
        self, task_prompt: str, project_dir: Path | None = None
    ) -> dict[str, Any]:
        self.calls.append(
            ("plan", {"task_prompt": task_prompt, "project_dir": project_dir})
        )
        return {"plan": f"Plan for {task_prompt}"}


class TestBridgeWorkspaceBoundaryEnforcement(unittest.TestCase):
    """End-to-end HTTP dispatch and AST policy coverage tests for bridge workspace guards."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _FakePlanMultiAgentTeam.instances = []
        _FakePlanMultiAgentTeam.explore_fn = None
        _FakePlanMultiAgentTeam.debug_fn = None

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        headers = {"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN}
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except Exception:
                body = {"error": raw}
            return err.code, body

    def _patch_multi_agent_full(self):
        class _FakeRoleRegistry:
            ROLE_TITLES: dict[str, str] = {}

            def __init__(self, model_override: str | None = None) -> None:
                self.model_override = model_override

        fake_mod = types.ModuleType("research.multi_agent")
        fake_mod.MultiAgentTeam = _FakePlanMultiAgentTeam
        fake_mod.TeamRoleModelRegistry = _FakeRoleRegistry
        fake_mod.assess_team_execution_policy = lambda *a, **kw: {}
        return mock.patch.dict(sys.modules, {"research.multi_agent": fake_mod})

    def test_stale_or_manually_edited_active_project_does_not_grant_access(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td_reg,
            tempfile.TemporaryDirectory() as td_stale,
        ):
            reg = Path(td_reg)
            stale = Path(td_stale)
            fake_projects = {
                "active_project": str(stale),
                "projects": [{"name": "RegApp", "path": str(reg)}],
            }
            fake_cf = mock.MagicMock()
            fake_cf.list_folders.return_value = []

            roots = workspace_guard.collect_registered_workspace_roots(
                lambda: fake_projects, fake_cf
            )
            self.assertEqual([r.resolve() for r in roots], [reg.resolve()])

            res_stale, status_stale, err_stale = (
                workspace_guard.resolve_registered_workspace(
                    str(stale),
                    load_projects_fn=lambda: fake_projects,
                    connected_folders_mgr=fake_cf,
                )
            )
            self.assertIsNone(res_stale)
            self.assertEqual(status_stale, 403)
            self.assertIsNotNone(err_stale)

            res_reg, status_reg, err_reg = workspace_guard.resolve_registered_workspace(
                str(reg),
                load_projects_fn=lambda: fake_projects,
                connected_folders_mgr=fake_cf,
            )
            self.assertEqual(res_reg, reg.resolve())
            self.assertEqual(status_reg, 200)
            self.assertIsNone(err_reg)

    def test_set_active_rejects_unregistered_without_mutating_projects_json(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td_reg,
            tempfile.TemporaryDirectory() as td_cf,
            tempfile.TemporaryDirectory() as td_unreg,
            tempfile.TemporaryDirectory() as td_cfg,
        ):
            reg = Path(td_reg)
            cf_dir = Path(td_cf)
            unreg = Path(td_unreg)
            projects_file = Path(td_cfg) / "projects.json"
            initial_data = {
                "active_project": str(reg),
                "projects": [{"name": "RegApp", "path": str(reg)}],
            }
            projects_file.write_text(json.dumps(initial_data), encoding="utf-8")

            fake_folder = mock.MagicMock()
            fake_folder.host_path = str(cf_dir)
            fake_cf = mock.MagicMock()
            fake_cf.list_folders.return_value = [fake_folder]

            with (
                mock.patch.object(
                    bridge_server,
                    "get_projects_config_path",
                    return_value=projects_file,
                ),
                mock.patch.object(bridge_server, "_connected_folders_mgr", fake_cf),
            ):
                # Unregistered directory must return 403 and leave projects.json untouched
                st_unreg, d_unreg = self._request_json(
                    "POST", "/api/projects/set_active", {"path": str(unreg)}
                )
                self.assertEqual(st_unreg, 403)
                self.assertFalse(d_unreg.get("success", True))
                self.assertNotIn(str(unreg), json.dumps(d_unreg))
                self.assertEqual(
                    json.loads(projects_file.read_text(encoding="utf-8")),
                    initial_data,
                )

                # Registered project path succeeds with 200
                st_reg, d_reg = self._request_json(
                    "POST", "/api/projects/set_active", {"path": str(reg)}
                )
                self.assertEqual(st_reg, 200)
                self.assertEqual(d_reg.get("active_project"), str(reg.resolve()))

                # Connected folder path succeeds with 200
                st_cf, d_cf = self._request_json(
                    "POST", "/api/projects/set_active", {"path": str(cf_dir)}
                )
                self.assertEqual(st_cf, 200)
                self.assertEqual(d_cf.get("active_project"), str(cf_dir.resolve()))

                # Empty path clears active_project
                st_clr, d_clr = self._request_json(
                    "POST", "/api/projects/set_active", {"path": ""}
                )
                self.assertEqual(st_clr, 200)
                self.assertEqual(d_clr.get("active_project"), "")

    def test_centralized_gate_blocks_unregistered_and_allows_registered_and_connected(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td_reg,
            tempfile.TemporaryDirectory() as td_cf,
            tempfile.TemporaryDirectory() as td_unreg,
        ):
            reg = Path(td_reg)
            cf_dir = Path(td_cf)
            unreg = Path(td_unreg)

            link_path = reg / "unreg_link"
            symlink_supported = True
            try:
                os.symlink(str(unreg), str(link_path), target_is_directory=True)
            except (OSError, NotImplementedError):
                symlink_supported = False

            fake_projects = {
                "active_project": str(reg),
                "projects": [{"name": "RegApp", "path": str(reg)}],
            }
            fake_folder = mock.MagicMock()
            fake_folder.host_path = str(cf_dir)
            fake_cf = mock.MagicMock()
            fake_cf.list_folders.return_value = [fake_folder]

            @dataclass
            class _FakeTask:
                task_id: str
                workspace_dir: str

            fake_orch = mock.MagicMock()
            fake_orch._tasks = {}
            fake_orch.start_task.side_effect = lambda **kw: _FakeTask(
                task_id="cw_1", workspace_dir=kw.get("workspace_dir", "")
            )

            with (
                self._patch_multi_agent_full(),
                mock.patch.object(
                    bridge_server, "load_projects_data", return_value=fake_projects
                ),
                mock.patch.object(bridge_server, "_connected_folders_mgr", fake_cf),
                mock.patch.object(bridge_server, "ensure_ollama_server"),
                mock.patch.object(bridge_server, "_cowork_orchestrator", fake_orch),
                mock.patch.object(
                    bridge_server._plugin_mgr,
                    "collect_plugin_slash_commands",
                    return_value=[],
                ) as mock_slash,
                mock.patch.object(
                    bridge_server._skill_learner,
                    "optimize_skill_with_autoresearch",
                    return_value={"success": True, "optimized": True},
                ) as mock_opt,
                mock.patch.object(
                    bridge_server._skill_learner,
                    "distill_workflow_draft",
                    return_value={"success": True, "name": "Draft", "skill_md": "# D"},
                ) as mock_distill,
                mock.patch.object(
                    bridge_server,
                    "load_plugins_list",
                    return_value=[],
                ) as mock_plugins_list,
                mock.patch.object(
                    bridge_server, "_can_route_model_via_cloud", return_value=False
                ),
                mock.patch.object(
                    bridge_server, "is_ollama_running", return_value=False
                ),
            ):
                bad_paths = [str(unreg)] + (
                    [str(link_path)] if symlink_supported else []
                )
                for bad_p in bad_paths:
                    # Team routes
                    for ep, body in (
                        (
                            "/api/team/run",
                            {
                                "task": "audit",
                                "project_dir": bad_p,
                                "async_mode": False,
                            },
                        ),
                        (
                            "/api/team/explore",
                            {
                                "query": "map",
                                "project_dir": bad_p,
                                "async_mode": False,
                            },
                        ),
                        (
                            "/api/team/debug",
                            {"bug": "crash", "project_dir": bad_p, "async_mode": False},
                        ),
                        ("/api/team/plan", {"task": "plan", "project_dir": bad_p}),
                    ):
                        st, resp = self._request_json("POST", ep, body)
                        self.assertEqual(st, 403, f"Expected 403 for {ep} with {bad_p}")
                        self.assertNotIn(bad_p, json.dumps(resp))

                    # Cowork task create (workspace_dir and folder aliases)
                    for key in ("workspace_dir", "folder"):
                        st, resp = self._request_json(
                            "POST",
                            "/api/cowork/tasks/create",
                            {"title": "T", "goal": "G", key: bad_p},
                        )
                        self.assertEqual(st, 403, f"Expected 403 for cowork {key}")
                        self.assertNotIn(bad_p, json.dumps(resp))

                    # GET /api/mcp/prompts & GET /api/skills
                    for ep in ("/api/mcp/prompts", "/api/skills"):
                        qs = urllib.parse.urlencode({"project_path": bad_p})
                        st, resp = self._request_json("GET", f"{ep}?{qs}")
                        self.assertEqual(st, 403, f"Expected 403 for {ep}")
                        self.assertNotIn(bad_p, json.dumps(resp))

                    # POST /api/skills/optimize & POST /api/skills/preview_distill
                    st_opt, d_opt = self._request_json(
                        "POST",
                        "/api/skills/optimize",
                        {"skill_id": "s1", "project_path": bad_p},
                    )
                    self.assertEqual(st_opt, 403)
                    self.assertNotIn(bad_p, json.dumps(d_opt))

                    st_dis, d_dis = self._request_json(
                        "POST",
                        "/api/skills/preview_distill",
                        {
                            "prompt": "p",
                            "response": "r",
                            "project_path": bad_p,
                            "use_llm": False,
                        },
                    )
                    self.assertEqual(st_dis, 403)
                    self.assertNotIn(bad_p, json.dumps(d_dis))

                # None of the downstream workflows/scanners were invoked on rejected requests
                self.assertEqual(len(_FakePlanMultiAgentTeam.instances), 0)
                fake_orch.start_task.assert_not_called()
                mock_slash.assert_not_called()
                mock_opt.assert_not_called()
                mock_distill.assert_not_called()
                mock_plugins_list.assert_not_called()

                # Syntax error -> HTTP 400, missing subdir inside registered workspace -> HTTP 404
                st_syn, _ = self._request_json(
                    "POST",
                    "/api/team/plan",
                    {"task": "plan", "project_dir": f"{reg}\x00bad"},
                )
                self.assertEqual(st_syn, 400)

                st_404, _ = self._request_json(
                    "POST",
                    "/api/team/plan",
                    {"task": "plan", "project_dir": str(reg / "does_not_exist")},
                )
                self.assertEqual(st_404, 404)

                # Empty-path semantics preserved for optional-workspace routes
                st_emp_sk, _ = self._request_json("GET", "/api/skills")
                self.assertEqual(st_emp_sk, 200)
                st_emp_mp, _ = self._request_json("GET", "/api/mcp/prompts")
                self.assertEqual(st_emp_mp, 200)
                st_emp_pd, _ = self._request_json(
                    "POST",
                    "/api/skills/preview_distill",
                    {"prompt": "p", "response": "r", "use_llm": False},
                )
                self.assertEqual(st_emp_pd, 200)

                # Positive controls: both registered project and connected folder succeed (200)
                for ok_ws in (reg, cf_dir):
                    ok_p = str(ok_ws)
                    st, _ = self._request_json(
                        "POST",
                        "/api/team/run",
                        {"task": "sprint", "project_dir": ok_p, "async_mode": False},
                    )
                    self.assertEqual(st, 200)
                    st, _ = self._request_json(
                        "POST",
                        "/api/team/explore",
                        {"query": "scan", "project_dir": ok_p, "async_mode": False},
                    )
                    self.assertEqual(st, 200)
                    st, _ = self._request_json(
                        "POST",
                        "/api/team/debug",
                        {"bug": "bug", "project_dir": ok_p, "async_mode": False},
                    )
                    self.assertEqual(st, 200)
                    st, _ = self._request_json(
                        "POST",
                        "/api/team/plan",
                        {"task": "plan", "project_dir": ok_p},
                    )
                    self.assertEqual(st, 200)
                    st, _ = self._request_json(
                        "POST",
                        "/api/cowork/tasks/create",
                        {"title": "T", "goal": "G", "workspace_dir": ok_p},
                    )
                    self.assertEqual(st, 200)
                    qs = urllib.parse.urlencode({"project_path": ok_p})
                    st, _ = self._request_json("GET", f"/api/mcp/prompts?{qs}")
                    self.assertEqual(st, 200)
                    st, _ = self._request_json("GET", f"/api/skills?{qs}")
                    self.assertEqual(st, 200)
                    st, _ = self._request_json(
                        "POST",
                        "/api/skills/optimize",
                        {"skill_id": "s1", "project_path": ok_p},
                    )
                    self.assertEqual(st, 200)
                    st, _ = self._request_json(
                        "POST",
                        "/api/skills/preview_distill",
                        {
                            "prompt": "p",
                            "response": "r",
                            "project_path": ok_p,
                            "use_llm": False,
                        },
                    )
                    self.assertEqual(st, 200)

    def test_registration_routes_accept_new_dirs_but_block_syntax_and_symlinks(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as td_base,
            tempfile.TemporaryDirectory() as td_target,
            tempfile.TemporaryDirectory() as td_cfg,
        ):
            base = Path(td_base)
            target = Path(td_target)
            new_proj = base / "brand_new_project"
            projects_file = Path(td_cfg) / "projects.json"
            projects_file.write_text(
                json.dumps({"active_project": "", "projects": []}), encoding="utf-8"
            )

            link_dir = base / "symlink_dir"
            symlink_supported = True
            try:
                os.symlink(str(target), str(link_dir), target_is_directory=True)
            except (OSError, NotImplementedError):
                symlink_supported = False

            @dataclass
            class _FakeCF:
                folder_id: str
                host_path: str
                name: str

            fake_cf = mock.MagicMock()
            fake_cf.connect_folder.side_effect = lambda p, name=None: _FakeCF(
                folder_id="cf1", host_path=p, name=name or "CF"
            )

            with (
                mock.patch.object(
                    bridge_server,
                    "get_projects_config_path",
                    return_value=projects_file,
                ),
                mock.patch.object(bridge_server, "_connected_folders_mgr", fake_cf),
            ):
                # Control character rejected (400)
                st_ctrl, _ = self._request_json(
                    "POST",
                    "/api/projects/save",
                    {"name": "Bad", "path": f"{base}\x01bad"},
                )
                self.assertEqual(st_ctrl, 400)

                # Reserved device name rejected (400)
                st_resv, _ = self._request_json(
                    "POST",
                    "/api/cowork/folders/connect",
                    {"path": str(base / "CON")},
                )
                self.assertEqual(st_resv, 400)

                # Symlink rejected (403) on both registration endpoints
                if symlink_supported:
                    st_sl1, _ = self._request_json(
                        "POST",
                        "/api/projects/save",
                        {"name": "Sym", "path": str(link_dir)},
                    )
                    self.assertEqual(st_sl1, 403)
                    st_sl2, _ = self._request_json(
                        "POST",
                        "/api/cowork/folders/connect",
                        {"path": str(link_dir)},
                    )
                    self.assertEqual(st_sl2, 403)

                # Valid new project directory succeeds (200)
                st_ok1, d_ok1 = self._request_json(
                    "POST",
                    "/api/projects/save",
                    {"name": "BrandNew", "path": str(new_proj)},
                )
                self.assertEqual(st_ok1, 200)
                self.assertTrue(d_ok1.get("success"))
                self.assertTrue(new_proj.is_dir())

                # Valid existing directory succeeds on connected-folder registration (200)
                st_ok2, d_ok2 = self._request_json(
                    "POST",
                    "/api/cowork/folders/connect",
                    {"path": str(target), "name": "Target"},
                )
                self.assertEqual(st_ok2, 200)
                self.assertTrue(d_ok2.get("success"))

    def test_every_bridge_api_route_has_explicit_workspace_policy(self) -> None:
        src_path = REPO_ROOT / "desktop" / "bridge_server.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))

        discovered_exact: set[tuple[str, str]] = set()
        discovered_prefixes: set[tuple[str, str]] = set()

        for node in tree.body:
            if not (isinstance(node, ast.ClassDef) and node.name == "PAIBridgeHandler"):
                continue
            for item in node.body:
                if not isinstance(item, ast.FunctionDef):
                    continue
                if item.name in ("do_GET", "_dispatch_registered_get_route"):
                    method = "GET"
                elif item.name in ("do_POST", "_dispatch_registered_post_route"):
                    method = "POST"
                else:
                    continue
                for sub in ast.walk(item):
                    if isinstance(sub, ast.Compare):
                        if isinstance(sub.left, ast.Name) and sub.left.id == "path":
                            for comp in sub.comparators:
                                if (
                                    isinstance(comp, ast.Constant)
                                    and isinstance(comp.value, str)
                                    and comp.value.startswith("/api/")
                                ):
                                    discovered_exact.add((method, comp.value))
                                elif isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                                    for elt in comp.elts:
                                        if (
                                            isinstance(elt, ast.Constant)
                                            and isinstance(elt.value, str)
                                            and elt.value.startswith("/api/")
                                        ):
                                            discovered_exact.add((method, elt.value))
                    elif (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "startswith"
                        and isinstance(sub.func.value, ast.Name)
                        and sub.func.value.id == "path"
                        and sub.args
                        and isinstance(sub.args[0], ast.Constant)
                        and isinstance(sub.args[0].value, str)
                        and sub.args[0].value.startswith("/api/")
                        and sub.args[0].value != "/api/"
                    ):
                        discovered_prefixes.add((method, sub.args[0].value))

        # Include exact and prefix routes registered for PUT/PATCH/DELETE in BRIDGE_API_ROUTE_REGISTRY
        registry = bridge_server.BRIDGE_API_ROUTE_REGISTRY
        for key in registry.exact_routes():
            if key[0] in ("PUT", "PATCH", "DELETE"):
                discovered_exact.add(key)
        for spec in registry.prefix_routes():
            if spec.method in ("PUT", "PATCH", "DELETE"):
                discovered_prefixes.add((spec.method, spec.path))

        registered_exact = set(bridge_server.BRIDGE_API_WORKSPACE_POLICIES.keys())
        registered_prefixes = {
            (m, p) for m, p, _ in bridge_server.BRIDGE_API_WORKSPACE_PREFIX_POLICIES
        }

        missing_exact = sorted(discovered_exact - registered_exact)
        stale_exact = sorted(registered_exact - discovered_exact)
        missing_prefixes = sorted(discovered_prefixes - registered_prefixes)
        stale_prefixes = sorted(registered_prefixes - discovered_prefixes)

        self.assertEqual(
            missing_exact,
            [],
            f"Bridge API routes missing explicit workspace policy: {missing_exact}",
        )
        self.assertEqual(
            stale_exact,
            [],
            f"Stale entries in BRIDGE_API_WORKSPACE_POLICIES: {stale_exact}",
        )
        self.assertEqual(
            missing_prefixes,
            [],
            f"Prefix routes missing explicit workspace policy: {missing_prefixes}",
        )
        self.assertEqual(
            stale_prefixes,
            [],
            f"Stale entries in BRIDGE_API_WORKSPACE_PREFIX_POLICIES: {stale_prefixes}",
        )

        # Verify every policy entry uses a valid mode
        valid_modes = {"workspace", "registration", "model_root", "workspace_free"}
        for key, policy in bridge_server.BRIDGE_API_WORKSPACE_POLICIES.items():
            self.assertIn(policy.mode, valid_modes, f"Invalid mode for {key}")
            if policy.mode in ("workspace", "registration", "model_root"):
                self.assertTrue(
                    bool(policy.param_names or policy.nested_param_paths),
                    f"Route {key} with mode={policy.mode} must declare parameter names",
                )


if __name__ == "__main__":
    unittest.main()
