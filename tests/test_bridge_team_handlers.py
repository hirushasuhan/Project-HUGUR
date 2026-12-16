"""Unit tests for PAIBridgeHandler team explore and debug async dispatchers."""

from __future__ import annotations

import builtins
import sys
import tempfile
import threading
import types
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server  # noqa: E402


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
        self.responses: List[Tuple[int, Dict[str, Any]]] = []

    def _send_json(self, data: Any, status: int = 200) -> None:
        self.responses.append((status, data))


class _FakeMultiAgentTeam:
    """Configurable MultiAgentTeam stub for sync and async dispatch tests."""

    instances: List["_FakeMultiAgentTeam"] = []
    explore_fn: Optional[
        Callable[["_FakeMultiAgentTeam", str, Optional[Path]], Dict[str, Any]]
    ] = None
    debug_fn: Optional[
        Callable[
            ["_FakeMultiAgentTeam", str, Optional[Path], Optional[str]], Dict[str, Any]
        ]
    ] = None

    def __init__(
        self,
        output_fn: Optional[Callable[[Any], None]] = None,
        event_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.output_fn = output_fn
        self.event_callback = event_callback
        self.cancel_event = cancel_event
        self.conversation_log: List[_FakeMessage] = []
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.__class__.instances.append(self)

    def get_office_snapshot(self) -> Dict[str, Any]:
        return {
            "active_role": "qa_engineer",
            "current_handoff": "dev->qa",
            "roles": {"qa_engineer": {"status": "done"}},
        }

    def run_code_exploration(
        self, query: str, project_dir: Optional[Path] = None
    ) -> Dict[str, Any]:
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
        project_dir: Optional[Path] = None,
        test_cmd: Optional[str] = None,
    ) -> Dict[str, Any]:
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
        created_threads: List[threading.Thread] = []
        real_thread = threading.Thread

        def _capture_thread(*args: Any, **kwargs: Any) -> threading.Thread:
            thread = real_thread(*args, **kwargs)
            created_threads.append(thread)
            return thread

        def _explore_impl(
            team: _FakeMultiAgentTeam, query: str, project_dir: Optional[Path]
        ) -> Dict[str, Any]:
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
        created_threads: List[threading.Thread] = []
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
                created_threads: List[threading.Thread] = []
                real_thread = threading.Thread

                def _capture_thread(
                    *args: Any,
                    _real_thread: Any = real_thread,
                    _threads: List[threading.Thread] = created_threads,
                    **kwargs: Any,
                ) -> threading.Thread:
                    thread = _real_thread(*args, **kwargs)
                    _threads.append(thread)
                    return thread

                def _cancel_explore(
                    team: _FakeMultiAgentTeam, query: str, project_dir: Optional[Path]
                ) -> Dict[str, Any]:
                    assert team.cancel_event is not None
                    team.cancel_event.set()
                    return {"findings": "partial", "citations": [], "scanned_files": []}

                def _cancel_debug(
                    team: _FakeMultiAgentTeam,
                    bug_description: str,
                    project_dir: Optional[Path],
                    test_cmd: Optional[str],
                ) -> Dict[str, Any]:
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
                created_threads: List[threading.Thread] = []
                real_thread = threading.Thread

                def _capture_thread(
                    *args: Any,
                    _real_thread: Any = real_thread,
                    _threads: List[threading.Thread] = created_threads,
                    **kwargs: Any,
                ) -> threading.Thread:
                    thread = _real_thread(*args, **kwargs)
                    _threads.append(thread)
                    return thread

                def _fail_explore(*args: Any, **kwargs: Any) -> Dict[str, Any]:
                    raise RuntimeError("scout boom")

                def _fail_debug(*args: Any, **kwargs: Any) -> Dict[str, Any]:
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


if __name__ == "__main__":
    unittest.main()
