"""Unit and negative-control tests for runtime logging, SSE streaming, and redacted diagnostics bundle (T64)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        import tests._bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    _LOG_RING_BUFFER_MAX,
    _MAX_LOG_STREAM_CLIENTS,
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
    _bridge_log_store,
    append_log,
    redact_diagnostics_text,
    redact_diagnostics_value,
)


class TestLogsAndDiagnosticsBundle(unittest.TestCase):
    """Verifies structured log persistence, SSE stream bounds, auth, and diagnostics redaction."""

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_log_file = _bridge_log_store.log_file
        cls._test_log_file = Path(cls._tmpdir.name) / "bridge.log"
        _bridge_log_store.configure_log_file(cls._test_log_file)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        _bridge_log_store.configure_log_file(cls._orig_log_file)
        cls._tmpdir.cleanup()

    def _auth_headers(self):
        return {"X-PAI-Token": PAI_BRIDGE_TOKEN}

    # --- Negative-control auth tests ---

    def test_unauthenticated_requests_rejected_403(self):
        for route in ("/api/logs", "/api/logs/stream", "/api/diagnostics/bundle"):
            req = urllib.request.Request(f"{self.base_url}{route}")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(
                ctx.exception.code, 403, f"Expected 403 for unauthenticated {route}"
            )

    def test_invalid_token_rejected_403(self):
        for route in ("/api/logs", "/api/logs/stream", "/api/diagnostics/bundle"):
            req = urllib.request.Request(
                f"{self.base_url}{route}",
                headers={"X-PAI-Token": "invalid-token-negative-control"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(
                ctx.exception.code, 403, f"Expected 403 for invalid token on {route}"
            )

    # --- Persistence when stdout/stderr are None (pythonw.exe simulation) ---

    def test_append_log_and_logger_persist_when_stdio_none(self):
        marker = f"pythonw-headless-check-{time.time_ns()}"
        log_marker = f"logger-headless-warn-{time.time_ns()}"
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
            append_log(f"[llama-sidecar] {marker}", level="INFO")
            bridge_server._log.warning(log_marker)

        # Verify file persistence on disk
        self.assertTrue(self._test_log_file.is_file())
        disk_text = self._test_log_file.read_text(encoding="utf-8")
        self.assertIn(marker, disk_text)
        self.assertIn(log_marker, disk_text)

        # Verify served via GET /api/logs
        req = urllib.request.Request(
            f"{self.base_url}/api/logs?q={urllib.parse.quote(marker)}",
            headers=self._auth_headers(),
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(data["success"])
        self.assertEqual(data["log_file"], "~/.pai/logs/bridge.log")
        self.assertTrue(
            any(
                marker in e["message"] and e["source"] == "llama-sidecar"
                for e in data["entries"]
            )
        )

    def test_logs_query_filters_by_level_source_q_and_limit(self):
        tag = f"filter-tag-{time.time_ns()}"
        append_log(f"ok info {tag}", level="INFO", source="mcp-server")
        append_log(f"warn hit {tag}", level="WARN", source="llama-sidecar")
        append_log(f"error hit {tag}", level="ERROR", source="mcp-server")

        url = f"{self.base_url}/api/logs?level=ERROR&source=mcp-server&q={urllib.parse.quote(tag)}&limit=10"
        req = urllib.request.Request(url, headers=self._auth_headers())
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(len(data["entries"]), 1)
        self.assertEqual(data["entries"][0]["level"], "ERROR")
        self.assertEqual(data["entries"][0]["source"], "mcp-server")
        self.assertIn(tag, data["entries"][0]["message"])

    def test_ring_buffer_is_bounded(self):
        store = bridge_server._BridgeLogStore(
            log_file=Path(self._tmpdir.name) / "bounded.log",
            max_entries=20,
        )
        try:
            for i in range(35):
                store.record(f"msg-{i}", level="INFO", source="test")
            entries, total = store.query(limit=100)
            self.assertEqual(total, 20)
            self.assertEqual(len(entries), 20)
            self.assertEqual(entries[0]["message"], "msg-15")
            self.assertEqual(entries[-1]["message"], "msg-34")
            self.assertEqual(_LOG_RING_BUFFER_MAX, 2000)
        finally:
            if store._file_handler is not None:
                store._file_handler.close()

    # --- Live SSE stream & concurrent client cap ---

    def test_sse_log_stream_delivers_live_entry_and_cleans_up(self):
        live_tag = f"live-sse-event-{time.time_ns()}"
        received = []
        connected_evt = threading.Event()

        def _reader():
            req = urllib.request.Request(
                f"{self.base_url}/api/logs/stream?tail=0",
                headers={**self._auth_headers(), "Accept": "text/event-stream"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                connected_evt.set()
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line.startswith("data:"):
                        obj = json.loads(line[5:].strip())
                        received.append(obj)
                        if live_tag in obj.get("message", ""):
                            break

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        self.assertTrue(
            connected_evt.wait(timeout=3.0), "SSE stream did not connect in time"
        )
        time.sleep(0.05)
        append_log(f"streaming live {live_tag}", level="ERROR", source="mcp-server")
        t.join(timeout=3.0)
        self.assertFalse(
            t.is_alive(),
            "SSE reader thread did not terminate after receiving live event",
        )
        self.assertTrue(any(live_tag in e.get("message", "") for e in received))

        # Wait briefly for server handler finally block to unsubscribe
        deadline = time.monotonic() + 2.0
        while (
            _bridge_log_store.active_subscriber_count() > 0
            and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        self.assertEqual(_bridge_log_store.active_subscriber_count(), 0)

    def test_sse_stream_enforces_concurrent_client_cap(self):
        held_queues = []
        try:
            for _ in range(_MAX_LOG_STREAM_CLIENTS):
                q = _bridge_log_store.subscribe()
                self.assertIsNotNone(q)
                held_queues.append(q)

            req = urllib.request.Request(
                f"{self.base_url}/api/logs/stream",
                headers=self._auth_headers(),
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 429)
        finally:
            for q in held_queues:
                _bridge_log_store.unsubscribe(q)

    # --- Redacted diagnostics ZIP bundle ---

    def test_diagnostics_bundle_contains_required_files_and_redacts_secrets(self):
        # Construct dummy secrets dynamically at runtime so repo secret scanner stays clean at rest
        fake_openai = "".join(["sk", "-", "live", "SecretKeyValue1234567890"])
        fake_hf = "".join(["hf", "_", "AbCdEfGhIjKlMnOpQrStUvWx"])
        fake_bearer = "".join(
            ["Bearer ", "eyJhbGciOiJIUzI1NiJ9.dummyPayloadTokenValue"]
        )
        home_sample = str(Path.home() / "Documents" / "private_project")

        append_log(
            f"Auth failed token={PAI_BRIDGE_TOKEN} key={fake_openai} hf={fake_hf} hdr={fake_bearer} path={home_sample}",
            level="ERROR",
            source="cloud-ai",
        )

        # Also verify value redactor strips chat prompt keys
        scrubbed_obj = redact_diagnostics_value(
            {
                "api_key": fake_openai,
                "prompt": "Secret user chat prompt contents",
                "messages": [{"role": "user", "content": "Private message"}],
                "nested_path": home_sample,
            }
        )
        self.assertEqual(scrubbed_obj["api_key"], "[REDACTED]")
        self.assertEqual(scrubbed_obj["prompt"], "[REDACTED]")
        self.assertEqual(scrubbed_obj["messages"], "[REDACTED]")
        self.assertNotIn(str(Path.home()), scrubbed_obj["nested_path"])
        self.assertTrue(scrubbed_obj["nested_path"].startswith("~"))

        req = urllib.request.Request(
            f"{self.base_url}/api/diagnostics/bundle",
            headers=self._auth_headers(),
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "application/zip")
            self.assertIn(
                "hugur-diagnostics-", resp.headers.get("Content-Disposition", "")
            )
            zip_bytes = resp.read()

        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertTrue(
                {
                    "doctor.json",
                    "sidecars.json",
                    "traces.json",
                    "bridge.log",
                    "metadata.json",
                }.issubset(names)
            )

            for member in (
                "doctor.json",
                "sidecars.json",
                "traces.json",
                "bridge.log",
                "metadata.json",
            ):
                content = zf.read(member).decode("utf-8")
                self.assertNotIn(
                    PAI_BRIDGE_TOKEN, content, f"Bridge token leaked in {member}"
                )
                self.assertNotIn(fake_openai, content, f"OpenAI key leaked in {member}")
                self.assertNotIn(fake_hf, content, f"HF token leaked in {member}")
                self.assertNotIn(
                    "dummyPayloadTokenValue",
                    content,
                    f"Bearer token leaked in {member}",
                )
                self.assertNotIn(
                    str(Path.home()), content, f"OS home path leaked in {member}"
                )

            # Ensure valid JSON payloads
            doctor_json = json.loads(zf.read("doctor.json").decode("utf-8"))
            sidecars_json = json.loads(zf.read("sidecars.json").decode("utf-8"))
            traces_json = json.loads(zf.read("traces.json").decode("utf-8"))
            self.assertIn("platform", doctor_json)
            self.assertIn("llama_cpp_available", sidecars_json)
            self.assertIn("spans", traces_json)

    def test_redact_diagnostics_text_strips_windows_and_posix_home_paths(self):
        win_path = "".join(["C:", "\\Users\\", "alice_dev", "\\.pai\\logs\\bridge.log"])
        win_escaped = "".join(
            ["C:", "\\\\Users\\\\", "dave_dev", "\\\\.pai\\\\logs\\\\bridge.log"]
        )
        mac_path = "".join(["/Users/", "bob_dev", "/workspace/app.py"])
        lin_path = "".join(["/home/", "carol_dev", "/.pai/config.json"])
        out = redact_diagnostics_text(
            f"{win_path} | {win_escaped} | {mac_path} | {lin_path}"
        )
        self.assertNotIn("alice_dev", out)
        self.assertNotIn("dave_dev", out)
        self.assertNotIn("bob_dev", out)
        self.assertNotIn("carol_dev", out)
        self.assertIn("~", out)


if __name__ == "__main__":
    unittest.main()
