"""Regression tests for sentinel JSON body guard and aligned Cowork sprint completion.

Verifies:
1. Oversized POST (/api/chat/abort) and PATCH (/api/sessions/test/turns/t1)
   requests with Content-Length > _MAX_REQUEST_BODY return exactly one HTTP 413
   response on the socket with zero route side effects.
2. Malformed JSON, non-object JSON ([1, 2, 3], "hello", 42), invalid UTF-8,
   and invalid/negative Content-Length return HTTP 400 with a JSON error body
   and zero unhandled AttributeError tracebacks.
3. Valid POST /api/chat/abort with Content-Length: 0 or omitted Content-Length
   returns HTTP 200 and preserves empty-body semantics.
4. Team-mode Cowork sprints (_handle_team_run) in both sync and async modes
   complete without TypeError, transition task.status from RUNNING to COMPLETED,
   populate task.result_summary with artifact count and QA status, and store
   structured List[Dict[str, str]] entries in task.deliverables.
5. Unexpected orchestrator errors during post-sprint Cowork completion are
   logged and do not abort the sync HTTP response or kill the async worker.
"""

from __future__ import annotations

import contextlib
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        from . import _bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

from desktop import bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    _MAX_REQUEST_BODY,
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
)
from research.cowork import CoworkOrchestrator  # noqa: E402


def _raw_http_exchange(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes = b"",
    timeout: float = 5.0,
) -> bytes:
    """Send a raw HTTP/1.0 request over a loopback TCP socket and read all bytes."""
    lines = [
        f"{method} {path} HTTP/1.0",
        f"Host: 127.0.0.1:{port}",
        "Connection: close",
    ]
    for k, v in headers.items():
        lines.append(f"{k}: {v}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body

    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(raw_req)
        chunks: list[bytes] = []
        while True:
            try:
                data = sock.recv(65536)
            except (ConnectionResetError, ConnectionAbortedError, TimeoutError):
                break
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks)


def _parse_raw_http_response(raw: bytes) -> tuple[int, dict[str, str], bytes, int]:
    """Parse status code, headers, body, and count of HTTP/1.x status lines."""
    http_line_count = raw.count(b"HTTP/1.")
    head, _, body = raw.partition(b"\r\n\r\n")
    header_lines = head.decode("iso-8859-1", errors="replace").split("\r\n")
    status_code = int(header_lines[0].split(" ", 2)[1])
    hdrs: dict[str, str] = {}
    for line in header_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    return status_code, hdrs, body, http_line_count


class TestBridgeSentinelBodyGuard(unittest.TestCase):
    """Verify _read_json_body None sentinel and early return in do_POST / do_PATCH."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        bridge_server._chat_abort_event.clear()

    def tearDown(self) -> None:
        bridge_server._chat_abort_event.clear()

    def test_oversized_post_abort_returns_single_413_and_no_side_effect(self) -> None:
        raw = _raw_http_exchange(
            self.port,
            "POST",
            "/api/chat/abort",
            {
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
                "Content-Type": "application/json",
                "Content-Length": str(_MAX_REQUEST_BODY + 1),
            },
        )
        status, _, body, response_count = _parse_raw_http_response(raw)
        self.assertEqual(status, 413)
        self.assertEqual(
            response_count,
            1,
            f"Expected single HTTP response, got {response_count}: {raw!r}",
        )
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("error", payload)
        self.assertFalse(
            bridge_server._chat_abort_event.is_set(),
            "_chat_abort_event must NOT be set when POST /api/chat/abort is rejected with 413",
        )

    def test_oversized_patch_returns_single_413_and_no_mutation(self) -> None:
        with patch.object(
            bridge_server._chat_job_manager,
            "load_or_migrate_session_dag",
            side_effect=AssertionError("Session DAG should not be touched on 413"),
        ) as mock_dag:
            raw = _raw_http_exchange(
                self.port,
                "PATCH",
                "/api/sessions/test/turns/t1",
                {
                    "X-PAI-Token": PAI_BRIDGE_TOKEN,
                    "Content-Type": "application/json",
                    "Content-Length": str(_MAX_REQUEST_BODY + 1024),
                },
            )
        status, _, body, response_count = _parse_raw_http_response(raw)
        self.assertEqual(status, 413)
        self.assertEqual(
            response_count,
            1,
            f"Expected single HTTP response, got {response_count}: {raw!r}",
        )
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("error", payload)
        mock_dag.assert_not_called()

    def test_non_object_and_malformed_json_rejected_with_400_on_post_and_patch(
        self,
    ) -> None:
        bad_payloads = [
            ("json_array", b"[1, 2, 3]"),
            ("json_string", b'"hello"'),
            ("json_int", b"42"),
            ("invalid_json", b"{not valid json"),
            ("invalid_utf8", b"\xff\xfe\xfd"),
        ]
        routes = [
            ("POST", "/api/chat/abort"),
            ("PATCH", "/api/sessions/test/turns/t1"),
        ]
        for method, path in routes:
            for label, payload_bytes in bad_payloads:
                with self.subTest(method=method, path=path, case=label):
                    bridge_server._chat_abort_event.clear()
                    raw = _raw_http_exchange(
                        self.port,
                        method,
                        path,
                        {
                            "X-PAI-Token": PAI_BRIDGE_TOKEN,
                            "Content-Type": "application/json",
                            "Content-Length": str(len(payload_bytes)),
                        },
                        body=payload_bytes,
                    )
                    status, _, body, response_count = _parse_raw_http_response(raw)
                    self.assertEqual(status, 400)
                    self.assertEqual(response_count, 1)
                    data = json.loads(body.decode("utf-8"))
                    self.assertIn("error", data)
                    self.assertFalse(bridge_server._chat_abort_event.is_set())

    def test_invalid_content_length_rejected_with_400(self) -> None:
        for bad_len in ("not-a-number", "-5", ""):
            with self.subTest(content_length=bad_len):
                bridge_server._chat_abort_event.clear()
                raw = _raw_http_exchange(
                    self.port,
                    "POST",
                    "/api/chat/abort",
                    {
                        "X-PAI-Token": PAI_BRIDGE_TOKEN,
                        "Content-Type": "application/json",
                        "Content-Length": bad_len,
                    },
                )
                status, _, body, response_count = _parse_raw_http_response(raw)
                self.assertEqual(status, 400)
                self.assertEqual(response_count, 1)
                data = json.loads(body.decode("utf-8"))
                self.assertIn("error", data)
                self.assertFalse(bridge_server._chat_abort_event.is_set())

    def test_empty_body_post_abort_succeeds_with_200(self) -> None:
        for label, extra_headers in (
            ("explicit_zero", {"Content-Length": "0"}),
            ("missing_header", {}),
        ):
            with self.subTest(case=label):
                bridge_server._chat_abort_event.clear()
                headers = {"X-PAI-Token": PAI_BRIDGE_TOKEN, **extra_headers}
                raw = _raw_http_exchange(self.port, "POST", "/api/chat/abort", headers)
                status, _, body, response_count = _parse_raw_http_response(raw)
                self.assertEqual(status, 200)
                self.assertEqual(response_count, 1)
                data = json.loads(body.decode("utf-8"))
                self.assertTrue(data.get("success"))
                self.assertTrue(data.get("aborted"))
                self.assertTrue(bridge_server._chat_abort_event.is_set())


class _FakeMultiAgentTeam:
    """Deterministic stub for MultiAgentTeam.run_collaborative_workflow."""

    write_artifacts = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.conversation_log: list[Any] = []

    def get_office_snapshot(self) -> dict[str, Any]:
        return {
            "overall_progress_pct": 100,
            "active_role": "qa_engineer",
            "roles": {},
            "execution_policy": {},
        }

    def run_collaborative_workflow(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if self.write_artifacts:
            workspace = Path(kwargs["active_project_dir"])
            for name in ("desktop/bridge_server.py", "research/tests/test_sample.py"):
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("# verified fixture artifact\n", encoding="utf-8")
        return {
            "plan": "1. Implement fix\n2. Verify",
            "specialist_assets": "",
            "code_updates": {
                "desktop/bridge_server.py": "# updated",
                "research/tests/test_sample.py": "# test",
            },
            "qa_verdict": "PASS: All architecture and regression checks passed.",
            "explorer_findings": "",
            "citations": [],
            "critical_files": ["desktop/bridge_server.py"],
            "debug_report": {},
            "office_state": self.get_office_snapshot(),
        }


class TestTeamSprintCoworkCompletion(unittest.TestCase):
    """Verify _execute_sprint calls CoworkOrchestrator.complete_task with valid args."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _make_isolated_orchestrator(self, tmpdir: str) -> CoworkOrchestrator:
        with patch.object(Path, "home", return_value=Path(tmpdir)):
            orch = CoworkOrchestrator(workspace_path=tmpdir)
        orch.storage_dir = Path(tmpdir) / "cowork_tasks"
        orch.storage_dir.mkdir(parents=True, exist_ok=True)
        orch._tasks = {}
        return orch

    @contextlib.contextmanager
    def _patch_team_sprint_env(
        self,
        orch: Any,
        *,
        warn_mock: bool = False,
        team_type: type = _FakeMultiAgentTeam,
    ):
        import research.multi_agent as research_ma

        with contextlib.ExitStack() as stack:
            ws_str = str(getattr(orch, "workspace_path", "") or "")
            if ws_str:
                stack.enter_context(
                    patch.object(
                        bridge_server,
                        "load_projects_data",
                        return_value={
                            "active_project": ws_str,
                            "projects": [{"name": "CoworkTestWS", "path": ws_str}],
                        },
                    )
                )
            stack.enter_context(
                patch.object(bridge_server, "_cowork_orchestrator", orch)
            )
            stack.enter_context(
                patch.object(bridge_server, "ensure_ollama_server", return_value=None)
            )
            for ma_mod in {
                research_ma,
                sys.modules.get("research.multi_agent"),
                sys.modules.get("multi_agent"),
            }:
                if ma_mod is not None:
                    stack.enter_context(
                        patch.object(
                            ma_mod, "discover_available_models", return_value=[]
                        )
                    )
                    stack.enter_context(
                        patch.object(ma_mod, "MultiAgentTeam", team_type)
                    )
            mock_warn = (
                stack.enter_context(patch.object(bridge_server._log, "warning"))
                if warn_mock
                else None
            )
            yield mock_warn

    def _post_team_run(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/team/run",
            data=data,
            method="POST",
            headers={
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_sync_team_sprint_completes_cowork_task_with_deliverables(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            orch = self._make_isolated_orchestrator(td)
            task = orch.start_task(
                title="Bridge Fix",
                goal="Verify Cowork sync completion",
                workspace_dir=td,
            )
            self.assertEqual(task.status, "RUNNING")

            with self._patch_team_sprint_env(orch):
                status, resp = self._post_team_run(
                    {
                        "task": "Verify Cowork sync completion",
                        "project_dir": td,
                        "async_mode": False,
                        "cowork_task_id": task.task_id,
                    }
                )

            self.assertEqual(status, 200)
            self.assertTrue(resp.get("success"))
            self.assertEqual(resp.get("status"), "COMPLETED")

            updated = orch.get_task(task.task_id)
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertEqual(updated.status, "COMPLETED")
            self.assertIn("2 file artifact(s)", updated.result_summary)
            self.assertIn(
                "PASS: All architecture and regression checks passed",
                updated.result_summary,
            )
            self.assertEqual(len(updated.deliverables), 2)
            for item in updated.deliverables:
                self.assertIsInstance(item, dict)
                self.assertEqual(item.get("type"), "file")
                self.assertIsInstance(item.get("name"), str)
                self.assertIsInstance(item.get("path"), str)
            paths = {d["path"] for d in updated.deliverables}
            self.assertEqual(
                paths, {"desktop/bridge_server.py", "research/tests/test_sample.py"}
            )

            # Confirm persisted JSON on disk reflects COMPLETED and deliverables
            disk_path = orch.storage_dir / f"task_{task.task_id}.json"
            self.assertTrue(disk_path.is_file())
            persisted = json.loads(disk_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["status"], "COMPLETED")
            self.assertEqual(len(persisted["deliverables"]), 2)

    def test_async_team_sprint_completes_cowork_task_with_deliverables(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            orch = self._make_isolated_orchestrator(td)
            task = orch.start_task(
                title="Async Fix",
                goal="Verify Cowork async completion",
                workspace_dir=td,
            )
            self.assertEqual(task.status, "RUNNING")

            with self._patch_team_sprint_env(orch):
                status, resp = self._post_team_run(
                    {
                        "task": "Verify Cowork async completion",
                        "project_dir": td,
                        "async_mode": True,
                        "cowork_task_id": task.task_id,
                    }
                )
                self.assertEqual(status, 200)
                self.assertTrue(resp.get("async"))
                self.assertEqual(resp.get("status"), "RUNNING")

                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    cur = orch.get_task(task.task_id)
                    if cur is not None and cur.status == "COMPLETED":
                        break
                    time.sleep(0.05)

            updated = orch.get_task(task.task_id)
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertEqual(updated.status, "COMPLETED")
            self.assertIn("2 file artifact(s)", updated.result_summary)
            self.assertEqual(len(updated.deliverables), 2)

    def test_sprint_cannot_complete_cowork_when_artifacts_were_not_written(
        self,
    ) -> None:
        class MissingArtifactsTeam(_FakeMultiAgentTeam):
            write_artifacts = False

        with tempfile.TemporaryDirectory() as td:
            orch = self._make_isolated_orchestrator(td)
            task = orch.start_task(
                title="Missing files", goal="Reject claims", workspace_dir=td
            )
            with self._patch_team_sprint_env(orch, team_type=MissingArtifactsTeam):
                status, _ = self._post_team_run(
                    {
                        "task": "Reject claimed files",
                        "project_dir": td,
                        "async_mode": False,
                        "cowork_task_id": task.task_id,
                    }
                )
            self.assertEqual(status, 200)
            self.assertEqual(orch.get_task(task.task_id).status, "RUNNING")
            saved = json.loads(
                (orch.storage_dir / f"task_{task.task_id}.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(saved["status"], "RUNNING")

    def test_orchestrator_exception_logged_and_does_not_abort_sync_response(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            orch = MagicMock()
            orch.workspace_path = td
            orch.complete_task.side_effect = RuntimeError("disk full")

            with self._patch_team_sprint_env(orch, warn_mock=True) as mock_warn:
                status, resp = self._post_team_run(
                    {
                        "task": "Verify orchestrator failure resilience",
                        "project_dir": td,
                        "async_mode": False,
                        "cowork_task_id": "task_err_1",
                    }
                )

            self.assertEqual(status, 200)
            self.assertTrue(resp.get("success"))
            self.assertEqual(resp.get("status"), "COMPLETED")
            orch.complete_task.assert_called_once()
            assert mock_warn is not None
            mock_warn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
