"""Unit and integration tests for Settings-scoped Runtime Logs & Diagnostics Export.

Verifies:
1. Thread-safe ring buffer capped at 2,000 entries and rotating log file (5 MB, 3 backups).
2. Persistence of append_log() and _log records even when sys.stdout / sys.stderr are None.
3. GET /api/logs authentication (negative controls) and level/source/q/since_seq/limit filtering.
4. GET /api/diagnostics/export authentication (negative controls), combined payload schema,
   500-entry log cap, and redaction of API keys, Bearer tokens, PAI_BRIDGE_TOKEN,
   OS home directory paths, and omission of user chat history.
"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    _BRIDGE_LOG_STORE,
    _LOG_FILE_BACKUP_COUNT,
    _LOG_FILE_MAX_BYTES,
    _LOG_RING_MAX_ENTRIES,
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
    _redact_diagnostics_obj,
    append_log,
)


class TestBridgeLogStoreAndRotation(unittest.TestCase):
    """Ring buffer bounds, rotating file persistence, and None stdio resilience."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_log_path = _BRIDGE_LOG_STORE._log_path
        self._test_log_path = Path(self._tmp.name) / "logs" / "bridge.log"
        _BRIDGE_LOG_STORE.configure_file(self._test_log_path)
        _BRIDGE_LOG_STORE.clear()

    def tearDown(self):
        _BRIDGE_LOG_STORE.configure_file(self._orig_log_path)
        self._tmp.cleanup()

    def test_constants_match_guardrails(self):
        self.assertEqual(_LOG_RING_MAX_ENTRIES, 2000)
        self.assertEqual(_LOG_FILE_MAX_BYTES, 5 * 1024 * 1024)
        self.assertEqual(_LOG_FILE_BACKUP_COUNT, 3)
        self.assertIsNotNone(_BRIDGE_LOG_STORE._file_handler)
        self.assertEqual(_BRIDGE_LOG_STORE._file_handler.maxBytes, 5 * 1024 * 1024)
        self.assertEqual(_BRIDGE_LOG_STORE._file_handler.backupCount, 3)

    def test_persists_append_log_and_stdlib_log_with_none_stdio(self):
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
            append_log("[Sidecar] llama-server worker #1 initialized")
            bridge_server._log.warning(
                "MCP stdio transport timeout for filesystem-local"
            )

        logs, total = _BRIDGE_LOG_STORE.query(limit=50)
        latest_seq = _BRIDGE_LOG_STORE.latest_seq
        self.assertGreaterEqual(total, 2)
        self.assertGreater(latest_seq, 0)
        messages = [entry["message"] for entry in logs]
        self.assertTrue(
            any("llama-server worker #1 initialized" in m for m in messages)
        )
        self.assertTrue(any("MCP stdio transport timeout" in m for m in messages))

        self.assertTrue(self._test_log_path.is_file())
        disk_text = self._test_log_path.read_text(encoding="utf-8")
        self.assertIn("llama-server worker #1 initialized", disk_text)
        self.assertIn("MCP stdio transport timeout", disk_text)

    def test_ring_buffer_caps_at_2000_entries_thread_safely(self):
        def _worker(tid: int) -> None:
            for i in range(600):
                _BRIDGE_LOG_STORE.record(
                    f"worker-{tid}-msg-{i}", level="INFO", source="bridge"
                )

        threads = [threading.Thread(target=_worker, args=(t,)) for t in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        logs, total = _BRIDGE_LOG_STORE.query(limit=2500)
        self.assertEqual(total, 2000)
        self.assertEqual(len(logs), 2000)
        seqs = [entry["seq"] for entry in logs]
        self.assertEqual(seqs, sorted(seqs))

    def test_ingest_redacts_secrets_from_disk_stderr_and_memory_with_0600_mode(self):
        # Construct inert canary secret dynamically so tools/check_secrets.py stays clean at rest.
        canary_secret = "".join(["sk-", "proj-", "CanaryOracle9876543210"])
        match_prefix = canary_secret[:18]
        captured_stderr = io.StringIO()

        with patch.object(sys, "stderr", captured_stderr):
            append_log(
                f"[Cloud] Provider request failed for key {canary_secret}",
                level="ERROR",
                source=f"cloud-{canary_secret}",
            )

        # Memory ring buffer must not store the unredacted secret
        logs, _ = _BRIDGE_LOG_STORE.query(limit=50)
        self.assertTrue(len(logs) >= 1)
        for entry in logs:
            self.assertNotIn(canary_secret, entry["message"])
            self.assertNotIn(match_prefix, entry["message"])
            self.assertNotIn(canary_secret, entry["source"])
            self.assertNotIn(match_prefix, entry["source"])

        # stderr must not receive the unredacted secret
        stderr_text = captured_stderr.getvalue()
        self.assertNotIn(canary_secret, stderr_text)
        self.assertNotIn(match_prefix, stderr_text)

        # bridge.log on disk must not contain the unredacted secret
        self.assertTrue(self._test_log_path.is_file())
        disk_text = self._test_log_path.read_text(encoding="utf-8")
        self.assertNotIn(canary_secret, disk_text)
        self.assertNotIn(match_prefix, disk_text)
        self.assertIn("[REDACTED_API_KEY]", disk_text)

        # On POSIX, bridge.log must be 0o600, parent log dir 0o700, and rotated backups 0o600
        if os.name != "nt":
            self.assertEqual(
                stat.S_IMODE(self._test_log_path.stat().st_mode) & 0o077, 0
            )
            self.assertEqual(
                stat.S_IMODE(self._test_log_path.parent.stat().st_mode) & 0o077, 0
            )
            # Trigger rollover and verify active log + backup both keep 0o600 permissions
            handler = _BRIDGE_LOG_STORE._file_handler
            self.assertIsNotNone(handler)
            handler.doRollover()
            append_log("[Cloud] Post-rollover entry", level="INFO", source="cloud-ai")
            backup_path = Path(f"{self._test_log_path}.1")
            self.assertTrue(backup_path.is_file())
            self.assertEqual(stat.S_IMODE(backup_path.stat().st_mode) & 0o077, 0)
            self.assertEqual(
                stat.S_IMODE(self._test_log_path.stat().st_mode) & 0o077, 0
            )


class TestLogsAndDiagnosticsEndpoints(unittest.TestCase):
    """HTTP integration tests for /api/logs and /api/diagnostics/export."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._orig_log_path = _BRIDGE_LOG_STORE._log_path
        _BRIDGE_LOG_STORE.configure_file(Path(cls._tmp.name) / "logs" / "bridge.log")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        _BRIDGE_LOG_STORE.configure_file(cls._orig_log_path)
        cls._tmp.cleanup()

    def setUp(self):
        _BRIDGE_LOG_STORE.clear()

    def _get_json(self, path: str, token: str = PAI_BRIDGE_TOKEN):
        headers = {}
        if token is not None:
            headers["X-PAI-Token"] = token
        req = urllib.request.Request(f"{self.base_url}{path}", headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_logs_endpoint_rejects_missing_and_invalid_token(self):
        for bad_token in (None, "invalid_token_xyz"):
            headers = {} if bad_token is None else {"X-PAI-Token": bad_token}
            req = urllib.request.Request(f"{self.base_url}/api/logs", headers=headers)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)

    def test_diagnostics_export_rejects_missing_and_invalid_token(self):
        for bad_token in (None, "invalid_token_xyz"):
            headers = {} if bad_token is None else {"X-PAI-Token": bad_token}
            req = urllib.request.Request(
                f"{self.base_url}/api/diagnostics/export", headers=headers
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)

    def test_logs_endpoint_filters_by_level_source_q_since_seq_and_limit(self):
        append_log("[Bridge] IPC pipe established", level="INFO")
        append_log("[MCP] Connection refused on stdio transport", level="ERROR")
        append_log("[Sidecar] Heartbeat nominal", level="INFO")
        append_log("[MCP] Tool schema validation slow warning", level="WARN")

        status, all_data = self._get_json("/api/logs?limit=10")
        self.assertEqual(status, 200)
        self.assertTrue(all_data["success"])
        self.assertEqual(len(all_data["logs"]), 4)
        first_seq = all_data["logs"][0]["seq"]

        _, err_data = self._get_json("/api/logs?level=ERROR")
        self.assertEqual(len(err_data["logs"]), 1)
        self.assertEqual(err_data["logs"][0]["level"], "ERROR")
        self.assertEqual(err_data["logs"][0]["source"], "mcp")

        _, src_data = self._get_json("/api/logs?source=sidecar")
        self.assertEqual(len(src_data["logs"]), 1)
        self.assertIn("Heartbeat nominal", src_data["logs"][0]["message"])

        _, q_data = self._get_json("/api/logs?q=schema")
        self.assertEqual(len(q_data["logs"]), 1)
        self.assertEqual(q_data["logs"][0]["level"], "WARN")

        _, seq_data = self._get_json(f"/api/logs?since_seq={first_seq}&limit=2")
        self.assertEqual(len(seq_data["logs"]), 2)
        self.assertTrue(all(item["seq"] > first_seq for item in seq_data["logs"]))

    def test_diagnostics_export_combines_sections_and_redacts_secrets_and_home_paths(
        self,
    ):
        # Construct test secret strings dynamically so tools/check_secrets.py stays clean at rest.
        fake_openai_key = "".join(["sk-", "proj-", "AbCdEfGh1234567890XyZ"])
        fake_bearer = "".join(["eyJ", "hbGciOiJIUzI1NiJ9.", "fakePayload12345"])
        home_path = str(Path.home())
        fake_win_home = "".join(["C:\\", "Users\\", "TestAlice\\Documents\\secret.txt"])
        fake_win_home_fwd = "".join(["C:/", "Users/", "TestBob/Documents/notes.txt"])

        append_log(f"[Bridge] Request failed with Bearer {fake_bearer}", level="ERROR")
        append_log(f"[Cloud] Provider error for key {fake_openai_key}", level="ERROR")
        append_log(
            f"[Bridge] Bridge token leak check: {PAI_BRIDGE_TOKEN}", level="WARN"
        )
        append_log(
            f"[Bridge] Reading config from {home_path}/config.json, {fake_win_home}, and {fake_win_home_fwd}",
            level="INFO",
        )

        # Also test direct redaction of sensitive keys & chat history
        raw_obj = {
            "api_key": fake_openai_key,
            "chat_history": [{"role": "user", "text": "private user chat"}],
            "messages": ["secret conversation"],
            "nested": {
                "path": f"{home_path}/notes.txt",
                "auth": f"Bearer {fake_bearer}",
            },
        }
        redacted_obj = _redact_diagnostics_obj(raw_obj)
        self.assertNotIn("api_key", redacted_obj)
        self.assertNotIn("chat_history", redacted_obj)
        self.assertNotIn("messages", redacted_obj)
        self.assertNotIn(home_path, redacted_obj["nested"]["path"])
        self.assertNotIn(fake_bearer, redacted_obj["nested"]["auth"])

        status, exported = self._get_json("/api/diagnostics/export")
        self.assertEqual(status, 200)
        self.assertIn("doctor", exported)
        self.assertIn("sidecars", exported)
        self.assertIn("llama_cpp_available", exported["sidecars"])
        self.assertIn("traces", exported)
        self.assertIn("logs", exported)
        self.assertLessEqual(len(exported["logs"]), 500)

        sc_status, sc_data = self._get_json("/api/system/sidecars")
        self.assertEqual(sc_status, 200)
        self.assertTrue(sc_data["success"])
        self.assertIn("llama_cpp_available", sc_data)

        serialized = json.dumps(exported)
        self.assertNotIn(fake_openai_key, serialized)
        self.assertNotIn(fake_bearer, serialized)
        self.assertNotIn(PAI_BRIDGE_TOKEN, serialized)
        self.assertNotIn(home_path, serialized)
        self.assertNotIn("TestAlice", serialized)
        self.assertNotIn("TestBob", serialized)
        self.assertIn("[REDACTED_TOKEN]", serialized)
        self.assertIn("[REDACTED_SECRET]", serialized)

    def test_diagnostics_export_redacts_unprefixed_runtime_and_provider_secrets(self):
        # Construct inert unprefixed secrets dynamically so check_secrets.py stays clean.
        env_secret = "".join(["hugur_inert_", "env_secret_", "9876543210"])
        provider_secret = "".join(["hugur_inert_", "provider_key_", "1122334455"])
        short_env_val = "abcde"  # < 6 chars must not corrupt normal log text

        append_log(
            f"[Bridge] diag-export-proof-entry-{env_secret} and provider={provider_secret} keep={short_env_val}",
            level="INFO",
        )

        with (
            patch.dict(
                os.environ,
                {"MISTRAL_API_KEY": env_secret, "GROQ_API_KEY": short_env_val},
                clear=False,
            ),
            patch.object(
                bridge_server, "CLOUD_PROVIDERS", {"mistral": {}, "custom": {}}
            ),
            patch.object(
                bridge_server,
                "get_provider_keys",
                side_effect=lambda pid: [provider_secret] if pid == "custom" else [],
            ),
        ):
            status, exported = self._get_json("/api/diagnostics/export")

        self.assertEqual(status, 200)
        serialized = json.dumps(exported)
        self.assertIn("diag-export-proof-entry-", serialized)
        self.assertIn(f"keep={short_env_val}", serialized)
        self.assertNotIn(env_secret, serialized)
        self.assertNotIn(provider_secret, serialized)
        self.assertIn("[REDACTED_TOKEN]", serialized)

    def test_diagnostics_redaction_strips_prompt_keys_and_scrubs_extra_secrets(self):
        unprefixed_secret = "".join(["hugur_inert_", "extra_secret_", "5566778899"])
        raw_obj = {
            "prompt": "private top-level prompt",
            "prompts": ["private prompt 1", "private prompt 2"],
            "system_prompt": "hidden system instructions",
            "user_prompt": "hidden user message",
            "nested": {
                "Prompt": "mixed-case prompt",
                "SYSTEM_PROMPT": "upper-case system prompt",
                "USER_PROMPT": "upper-case user prompt",
                "safe_note": f"marker-{unprefixed_secret}-end",
                f"key-{unprefixed_secret}": "value",
            },
        }
        redacted = _redact_diagnostics_obj(raw_obj, extra_secrets=[unprefixed_secret])
        self.assertNotIn("prompt", redacted)
        self.assertNotIn("prompts", redacted)
        self.assertNotIn("system_prompt", redacted)
        self.assertNotIn("user_prompt", redacted)
        self.assertNotIn("Prompt", redacted["nested"])
        self.assertNotIn("SYSTEM_PROMPT", redacted["nested"])
        self.assertNotIn("USER_PROMPT", redacted["nested"])
        self.assertEqual(redacted["nested"]["safe_note"], "marker-[REDACTED_TOKEN]-end")
        self.assertIn("key-[REDACTED_TOKEN]", redacted["nested"])
        serialized = json.dumps(redacted)
        self.assertNotIn(unprefixed_secret, serialized)
        self.assertNotIn("private top-level prompt", serialized)
        self.assertNotIn("hidden system instructions", serialized)
        self.assertNotIn("hidden user message", serialized)

        # Also verify GET /api/diagnostics/export strips prompt keys if present in doctor payload
        fake_doctor = {
            "ok": True,
            "prompt": "leaked doctor prompt",
            "prompts": ["leaked doctor prompts"],
            "system_prompt": "leaked system prompt",
            "user_prompt": "leaked user prompt",
        }
        with patch.object(
            PAIBridgeHandler, "_collect_doctor_payload", return_value=fake_doctor
        ):
            status, exported = self._get_json("/api/diagnostics/export")
        self.assertEqual(status, 200)
        self.assertTrue(exported["doctor"].get("ok"))
        for key in ("prompt", "prompts", "system_prompt", "user_prompt"):
            self.assertNotIn(key, exported["doctor"])

    def _read_sse_tail(self, query_string: str, timeout_s: float = 0.6):
        """Read initial SSE tail events from /api/logs/stream within a short window."""
        events = []
        req = urllib.request.Request(
            f"{self.base_url}/api/logs/stream?{query_string}",
            headers={
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
                "Accept": "text/event-stream",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            sock = resp.fp.raw._sock
            sock.settimeout(timeout_s)
            try:
                while True:
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line.startswith("data:"):
                        events.append(json.loads(line[5:].strip()))
            except TimeoutError:
                pass
        return events

    def test_logs_query_and_stream_filter_after_redaction_no_secret_oracle(self):
        # Construct inert canary secret dynamically so tools/check_secrets.py stays clean at rest.
        canary_secret = "".join(["sk-", "proj-", "CanaryOracle9876543210"])
        match_prefix = canary_secret[:18]
        non_secret_tag = f"oracle-control-{time.time_ns()}"

        append_log(
            f"[Cloud] Provider request failed for key {canary_secret} {non_secret_tag}",
            level="ERROR",
            source="cloud-ai",
        )

        # Positive control: non-secret tag is returned (redacted) on /api/logs and /api/logs/stream
        _, control_data = self._get_json(
            f"/api/logs?q={urllib.parse.quote(non_secret_tag)}"
        )
        self.assertEqual(len(control_data["logs"]), 1)
        self.assertNotIn(canary_secret, control_data["logs"][0]["message"])
        self.assertNotIn(match_prefix, control_data["logs"][0]["message"])

        control_sse = self._read_sse_tail(
            f"q={urllib.parse.quote(non_secret_tag)}&tail=20"
        )
        self.assertEqual(len(control_sse), 1)
        self.assertNotIn(canary_secret, control_sse[0]["message"])

        # Negative control: querying by secret prefix must return 0 matches on both routes
        _, probe_data = self._get_json(
            f"/api/logs?q={urllib.parse.quote(match_prefix)}"
        )
        self.assertEqual(len(probe_data["logs"]), 0)

        probe_sse = self._read_sse_tail(f"q={urllib.parse.quote(match_prefix)}&tail=20")
        self.assertEqual(len(probe_sse), 0)

        # Late-added runtime secret negative control: simulate an early-startup entry
        # recorded before a custom secret was registered in _collect_known_runtime_secrets.
        late_secret = "".join(["custom-", "runtime-", "LateSecret9876543210"])
        late_prefix = late_secret[:18]
        with _BRIDGE_LOG_STORE._lock:
            _BRIDGE_LOG_STORE._next_id += 1
            seq = _BRIDGE_LOG_STORE._next_id
            _BRIDGE_LOG_STORE._entries.append(
                {
                    "id": seq,
                    "seq": seq,
                    "ts": "00:00:00.000",
                    "time": "00:00:00.000",
                    "ts_iso": "2026-12-21T00:00:00.000",
                    "epoch": 0.0,
                    "level": "ERROR",
                    "source": f"src-{late_secret}",
                    "message": f"early startup failure {late_secret}",
                }
            )

        with patch.object(
            bridge_server,
            "_collect_known_runtime_secrets",
            return_value=[late_secret],
        ):
            _, late_q = self._get_json(f"/api/logs?q={urllib.parse.quote(late_prefix)}")
            self.assertEqual(len(late_q["logs"]), 0)

            _, late_src = self._get_json(
                f"/api/logs?source={urllib.parse.quote(late_prefix)}"
            )
            self.assertEqual(len(late_src["logs"]), 0)

            late_sse = self._read_sse_tail(
                f"q={urllib.parse.quote(late_prefix)}&tail=20"
            )
            self.assertEqual(len(late_sse), 0)


if __name__ == "__main__":
    unittest.main()
