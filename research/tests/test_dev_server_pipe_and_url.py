"""Regression tests for continuous dev server pipe draining and eager URL capture."""

from __future__ import annotations

import http.client
import shlex
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from urllib.parse import urlparse

try:
    import _bootstrap  # noqa: F401
except ImportError:
    import tests._bootstrap  # noqa: F401

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import terminal_executor  # noqa: E402


def _quote_cmd(args: list[str]) -> str:
    if sys.platform == "win32":
        cmd = subprocess.list2cmdline(args)
        if cmd.startswith('"') and cmd.endswith('"'):
            return f'"{cmd}"'
        return cmd
    return " ".join(shlex.quote(a) for a in args)


class TestDevServerPipeDrainAndUrlCapture(unittest.TestCase):
    """Verify dev server stdout draining, eager URL capture, and process-tree teardown."""

    def setUp(self) -> None:
        self._server_ids: list[str] = []

    def tearDown(self) -> None:
        for sid in list(self._server_ids):
            try:
                terminal_executor.stop_dev_server(sid)
            except Exception:
                pass
        self._server_ids.clear()

    def _make_temp_dir(self) -> Path:
        td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        # Registered via addCleanup so cleanup runs AFTER tearDown() stops all dev servers.
        # On Windows, removing a directory while a child process still holds it as cwd raises WinError 32.
        self.addCleanup(td.cleanup)
        return Path(td.name)

    def _start_script_server(
        self,
        tmp_dir: Path,
        script_name: str,
        script_body: str,
        *,
        startup_wait: float = 3.5,
    ) -> dict:
        script_path = tmp_dir / script_name
        script_path.write_text(textwrap.dedent(script_body), encoding="utf-8")
        cmd = _quote_cmd([sys.executable, "-u", str(script_path)])
        res = terminal_executor.start_dev_server_task(
            command=cmd,
            shell_kind="cmd",
            cwd=str(tmp_dir),
            approved=True,
            startup_wait=startup_wait,
        )
        sid = res.get("server_id")
        if sid:
            self._server_ids.append(sid)
        return res

    def test_verbose_startup_url_preserved_and_continuous_logging_no_pipe_deadlock(
        self,
    ) -> None:
        script = """\
            import http.server
            import sys

            class VerboseHandler(http.server.BaseHTTPRequestHandler):
                req_count = 0

                def do_GET(self):
                    VerboseHandler.req_count += 1
                    # Emit >1 KiB per request to push total output well past 128 KiB.
                    payload = "X" * 1024
                    print(f"REQ #{VerboseHandler.req_count} {self.path} {payload}", flush=True)
                    body = b"<html><head><title>Pipe Drain Test</title></head><body>ok</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, fmt, *args):
                    return

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), VerboseHandler)
            port = srv.server_address[1]
            # Emit listening URL on line 1, then flood 120 startup banner lines.
            print(f"Local server ready at http://0.0.0.0:{port}/", flush=True)
            for i in range(1, 121):
                print(f"startup banner line {i:03d}: initializing module", flush=True)
            srv.serve_forever()
        """
        td_path = self._make_temp_dir()
        res = self._start_script_server(
            td_path, "verbose_server.py", script, startup_wait=3.5
        )
        self.assertTrue(res.get("success"), f"start_dev_server_task failed: {res}")
        sid = res["server_id"]
        url = res.get("url", "")
        self.assertTrue(
            url.startswith("http://127.0.0.1:"),
            f"Expected normalized loopback URL from line 1, got: {url!r}",
        )
        self.assertLessEqual(len((res.get("stdout") or "").splitlines()), 25)

        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port
        self.assertIsNotNone(port)

        # Send 160 requests (>160 KiB of stdout logging) to verify pipe never fills/deadlocks.
        for idx in range(160):
            conn = http.client.HTTPConnection(host, port, timeout=5.0)
            try:
                conn.request("GET", f"/ping/{idx}")
                resp = conn.getresponse()
                body = resp.read()
                self.assertEqual(
                    resp.status, 200, f"Request {idx} failed with status {resp.status}"
                )
                self.assertIn(b"Pipe Drain Test", body)
            finally:
                conn.close()

        status = terminal_executor.get_dev_server_status(sid)
        self.assertTrue(status.get("success"), status)
        self.assertTrue(status.get("running"), status)
        self.assertEqual(status.get("url"), url)
        self.assertTrue(status.get("preview", {}).get("ok"), status)
        self.assertLessEqual(len((status.get("stdout") or "").splitlines()), 25)
        self.assertIn("REQ #", status.get("stdout") or "")

        with terminal_executor._DEV_SERVER_LOCK:
            rec = terminal_executor._ACTIVE_DEV_SERVERS.get(sid)
        reader_thread = rec.get("reader_thread") if rec else None

        stop_res = terminal_executor.stop_dev_server(sid)
        self.assertTrue(stop_res.get("success"), stop_res)
        self._server_ids.remove(sid)
        if reader_thread is not None:
            reader_thread.join(timeout=2.0)
            self.assertFalse(
                reader_thread.is_alive(),
                "Reader thread should reach EOF after stop_dev_server",
            )

    def test_late_url_captured_after_startup_wait(self) -> None:
        script = """\
            import http.server
            import time
            from pathlib import Path

            class QuietHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    body = b"<html><head><title>Late URL</title></head><body>ok</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, fmt, *args):
                    return

            print("booting slow compiler...", flush=True)
            trigger = Path("emit_url.trigger")
            wait_deadline = time.monotonic() + 15.0
            while not trigger.exists() and time.monotonic() < wait_deadline:
                time.sleep(0.05)
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
            port = srv.server_address[1]
            bound_url = f"http://127.0.0.1:{port}"
            tmp_url_file = Path("bound_url.txt.tmp")
            tmp_url_file.write_text(bound_url, encoding="utf-8")
            tmp_url_file.replace(Path("bound_url.txt"))
            print(f"Ready on {bound_url}", flush=True)
            for i in range(40):
                print(f"post-ready log {i}", flush=True)
            srv.serve_forever()
        """
        td_path = self._make_temp_dir()
        res = self._start_script_server(
            td_path, "late_url_server.py", script, startup_wait=1.2
        )
        self.assertTrue(res.get("success"), res)
        sid = res["server_id"]
        self.assertEqual(res.get("url"), "")

        (td_path / "emit_url.trigger").write_text("ready", encoding="utf-8")

        deadline = time.monotonic() + 8.0
        found_url = ""
        while time.monotonic() < deadline:
            st = terminal_executor.get_dev_server_status(sid)
            self.assertTrue(st.get("success"), st)
            if st.get("url"):
                found_url = st["url"]
                break
            time.sleep(0.15)

        bound_url_path = td_path / "bound_url.txt"
        expected_url = (
            bound_url_path.read_text(encoding="utf-8").strip()
            if bound_url_path.exists()
            else ""
        )
        self.assertTrue(
            found_url.startswith("http://127.0.0.1:"),
            f"Expected late URL to be captured by live reader thread, got: {found_url!r}",
        )
        if expected_url:
            self.assertEqual(
                found_url,
                expected_url,
                f"Expected discovered URL to match fixture bound URL {expected_url!r}, got {found_url!r}",
            )
        listed = terminal_executor.list_dev_servers()
        matching = [s for s in listed if s.get("server_id") == sid]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0].get("url"), found_url)

        with terminal_executor._DEV_SERVER_LOCK:
            rec = terminal_executor._ACTIVE_DEV_SERVERS.get(sid)
        reader_thread = rec.get("reader_thread") if rec else None

        stop_res = terminal_executor.stop_dev_server(sid)
        self.assertTrue(stop_res.get("success"), stop_res)
        self._server_ids.remove(sid)
        if reader_thread is not None:
            reader_thread.join(timeout=2.0)
            self.assertFalse(
                reader_thread.is_alive(),
                "Reader thread should reach EOF after stop_dev_server",
            )

    def test_early_exit_before_url_breaks_startup_wait(self) -> None:
        script = """\
            import sys
            print("fatal: missing config file", flush=True)
            sys.exit(2)
        """
        td_path = self._make_temp_dir()
        t0 = time.monotonic()
        res = self._start_script_server(
            td_path, "failing_server.py", script, startup_wait=4.5
        )
        elapsed = time.monotonic() - t0
        self.assertFalse(res.get("success"), res)
        self.assertEqual(res.get("exit_code"), 2)
        self.assertIn("fatal: missing config file", res.get("stdout") or "")
        self.assertLess(
            elapsed,
            3.8,
            f"Startup wait should break promptly on done_evt; took {elapsed:.2f}s",
        )

    def test_stop_dev_server_terminates_process_tree_and_reaches_eof(self) -> None:
        script = """\
            import http.server
            import subprocess
            import sys

            # Spawn a descendant process that inherits stdout so an incomplete kill leaves the pipe open.
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

            class SimpleHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"ok")

                def log_message(self, fmt, *args):
                    return

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SimpleHandler)
            port = srv.server_address[1]
            print(f"Listening on http://127.0.0.1:{port} (child={child.pid})", flush=True)
            srv.serve_forever()
        """
        td_path = self._make_temp_dir()
        res = self._start_script_server(
            td_path, "tree_server.py", script, startup_wait=3.5
        )
        self.assertTrue(res.get("success"), res)
        sid = res["server_id"]
        self.assertTrue(res.get("url", "").startswith("http://127.0.0.1:"))

        with terminal_executor._DEV_SERVER_LOCK:
            rec = terminal_executor._ACTIVE_DEV_SERVERS.get(sid)
        reader_thread = rec.get("reader_thread") if rec else None
        self.assertIsNotNone(reader_thread)

        stop_res = terminal_executor.stop_dev_server(sid)
        self.assertTrue(stop_res.get("success"), stop_res)
        self._server_ids.remove(sid)
        reader_thread.join(timeout=3.0)
        self.assertFalse(
            reader_thread.is_alive(),
            "Reader thread remained blocked after stop_dev_server (descendant likely still holds stdout open)",
        )

    def test_early_exit_skips_pid_probe_and_respects_startup_budget(self) -> None:
        from unittest.mock import patch

        probe_calls: list[tuple[int, float]] = []
        orig_detect = terminal_executor._detect_descendant_listening_url

        def spy_detect(
            root_pid: int, raw_out: str, work_dir: Path, probe_timeout: float = 2.0
        ) -> str:
            probe_calls.append((root_pid, probe_timeout))
            return orig_detect(root_pid, raw_out, work_dir, probe_timeout=probe_timeout)

        script = """\
            import sys
            print("fatal: startup error", flush=True)
            sys.exit(3)
        """
        td_path = self._make_temp_dir()
        with patch.object(
            terminal_executor,
            "_detect_descendant_listening_url",
            side_effect=spy_detect,
        ):
            res = self._start_script_server(
                td_path, "early_exit_spy.py", script, startup_wait=4.5
            )
        self.assertFalse(res.get("success"), res)
        self.assertEqual(res.get("exit_code"), 3)
        self.assertTrue(
            len(probe_calls) >= 1,
            f"Expected at least one probe call, got: {probe_calls}",
        )
        self.assertEqual(
            probe_calls[-1],
            (0, 0.0),
            f"Expected post-exit probe to skip PID descendant scan (root_pid=0, timeout=0.0), got: {probe_calls}",
        )
        self.assertTrue(
            all(0.0 <= timeout <= 2.0 for _, timeout in probe_calls),
            f"Expected all probe timeouts to be bounded within [0.0, 2.0], got: {probe_calls}",
        )

    def test_win32_descendant_probe_filters_by_creation_date(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        captured_cmds: list[str] = []

        def fake_run(argv, **kwargs):
            captured_cmds.append(str(argv[-1]))
            return SimpleNamespace(returncode=0, stdout="54321\n")

        with (
            patch.object(terminal_executor.sys, "platform", "win32"),
            patch.object(terminal_executor.subprocess, "run", side_effect=fake_run),
            patch.object(terminal_executor, "_probe_tcp_open", return_value=True),
        ):
            url = terminal_executor._detect_descendant_listening_url(
                root_pid=4242,
                raw_out="booting...",
                work_dir=Path("."),
                probe_timeout=1.5,
            )

        self.assertEqual(url, "http://127.0.0.1:54321")
        self.assertEqual(len(captured_cmds), 1)
        ps_cmd = captured_cmds[0]
        self.assertIn("CreationDate", ps_cmd)
        self.assertIn("$p.CreationDate -ge $created[$ppid]", ps_cmd)
        self.assertIn("LocalAddress", ps_cmd)

    def test_get_dev_server_status_prefers_stdout_url_over_concurrent_probe(
        self,
    ) -> None:
        import threading
        from unittest.mock import patch

        class _FakeProc:
            pid = 99999

            def poll(self):
                return None

        sid = "srv_race_test"
        server_lock = threading.Lock()
        url_state = {"url": ""}

        def racing_probe(root_pid, raw_out, work_dir, probe_timeout=2.0):
            # Simulate stdout reader capturing canonical port while probe runs
            with server_lock:
                url_state["url"] = "http://127.0.0.1:62836"
            return "http://127.0.0.1:49683"

        with terminal_executor._DEV_SERVER_LOCK:
            terminal_executor._ACTIVE_DEV_SERVERS[sid] = {
                "server_id": sid,
                "pid": 99999,
                "proc": _FakeProc(),
                "command": "python late_url_server.py",
                "cwd": ".",
                "url": "",
                "url_state": url_state,
                "lock": server_lock,
                "lines": ["booting..."],
                "reader_thread": None,
                "started_at": time.time(),
            }
        try:
            with (
                patch.object(
                    terminal_executor,
                    "_detect_descendant_listening_url",
                    side_effect=racing_probe,
                ),
                patch.object(
                    terminal_executor,
                    "inspect_loopback_web_preview",
                    return_value={"ok": True, "status_code": 200, "title": "Late URL"},
                ),
            ):
                st = terminal_executor.get_dev_server_status(sid)
                listed = terminal_executor.list_dev_servers()

            self.assertTrue(st.get("success"), st)
            self.assertEqual(st.get("url"), "http://127.0.0.1:62836")
            matching = [s for s in listed if s.get("server_id") == sid]
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0].get("url"), "http://127.0.0.1:62836")
        finally:
            with terminal_executor._DEV_SERVER_LOCK:
                terminal_executor._ACTIVE_DEV_SERVERS.pop(sid, None)


if __name__ == "__main__":
    unittest.main()
