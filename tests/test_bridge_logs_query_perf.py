"""Regression tests for /api/logs early slicing, redaction-signature skipping, and compact payloads."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import desktop.bridge_server as bridge_server
from desktop.bridge_server import _BRIDGE_LOG_STORE, PAIBridgeHandler


class TestBridgeLogsQueryPerfAndRedaction(unittest.TestCase):
    """HTTP integration tests for bounded /api/logs slicing, signature skip, and compact=1."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls._orig_log_path = _BRIDGE_LOG_STORE._log_path
        _BRIDGE_LOG_STORE.configure_file(Path(cls._tmp.name) / "logs" / "bridge.log")
        _BRIDGE_LOG_STORE.clear()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        _BRIDGE_LOG_STORE.configure_file(cls._orig_log_path)
        cls._tmp.cleanup()

    def setUp(self) -> None:
        _BRIDGE_LOG_STORE.clear()

    def _get_json(self, path: str) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            headers={"X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_logs_query_slices_before_redaction_and_skips_redundant_passes(
        self,
    ) -> None:
        """2,000-entry /api/logs?limit=300&compact=1 skips redundant redaction and omits duplicate logs."""
        for idx in range(2000):
            _BRIDGE_LOG_STORE.record(
                f"buffered-entry-{idx:04d} status=ok",
                level="INFO" if idx % 2 == 0 else "WARN",
                source="worker-a" if idx % 3 == 0 else "worker-b",
            )

        with patch.object(
            bridge_server,
            "redact_diagnostics_text",
            wraps=bridge_server.redact_diagnostics_text,
        ) as redact_spy:
            status, data = self._get_json("/api/logs?limit=300&compact=1")
            self.assertEqual(status, 200)
            self.assertTrue(data["success"])
            self.assertNotIn("logs", data)
            self.assertEqual(data["total_buffered"], 2000)
            self.assertEqual(len(data["entries"]), 300)
            self.assertEqual(
                data["entries"][0]["message"], "buffered-entry-1700 status=ok"
            )
            self.assertEqual(
                data["entries"][-1]["message"], "buffered-entry-1999 status=ok"
            )
            self.assertEqual(redact_spy.call_count, 0)

            # Default (without compact=1) preserves legacy "logs" alias while still
            # skipping redundant redaction passes.
            status_legacy, legacy_data = self._get_json("/api/logs?limit=5")
            self.assertEqual(status_legacy, 200)
            self.assertEqual(len(legacy_data["entries"]), 5)
            self.assertEqual(legacy_data["logs"], legacy_data["entries"])
            self.assertEqual(redact_spy.call_count, 0)

            # Filtered queries slice newest-first, restore chronological order,
            # omit "logs" when compact=1, and skip redundant redaction when secrets are unchanged.
            _, filtered = self._get_json(
                "/api/logs?source=worker-a&q=buffered-entry-19&limit=5&compact=1"
            )
            self.assertNotIn("logs", filtered)
            self.assertEqual(len(filtered["entries"]), 5)
            ids = [item["id"] for item in filtered["entries"]]
            self.assertEqual(ids, sorted(ids))
            self.assertTrue(
                all(item["source"] == "worker-a" for item in filtered["entries"])
            )
            self.assertEqual(redact_spy.call_count, 0)

    def test_logs_query_fails_closed_on_late_secret_reentrant_or_unsigned_entry(
        self,
    ) -> None:
        """Late-added runtime secrets, re-entrant records, and unsigned entries re-run redaction before filtering."""
        late_secret = "".join(["late-", "recorded-", "RuntimeSecret123456"])
        late_prefix = late_secret[:18]
        late_tag = f"late-sig-mismatch-{time.time_ns()}"
        _BRIDGE_LOG_STORE.record(
            f"{late_tag} leaked={late_secret}",
            level="ERROR",
            source=f"svc-{late_secret}",
        )

        reentrant_secret = "".join(["reentrant-", "runtime-", "Secret987654321"])
        reentrant_tag = f"reentrant-tag-{time.time_ns()}"
        _BRIDGE_LOG_STORE._tls.in_redact = True
        try:
            _BRIDGE_LOG_STORE.record(
                f"{reentrant_tag} tok={reentrant_secret}",
                level="ERROR",
                source="reentrant-src",
            )
        finally:
            _BRIDGE_LOG_STORE._tls.in_redact = False

        # Directly append an unsigned entry to the ring buffer (simulating an entry
        # without a recorded write-time signature).
        unsigned_secret = "".join(["unsigned-", "direct-", "Secret555666777"])
        unsigned_tag = f"unsigned-tag-{time.time_ns()}"
        with _BRIDGE_LOG_STORE._lock:
            _BRIDGE_LOG_STORE._next_id += 1
            entry_id = _BRIDGE_LOG_STORE._next_id
            _BRIDGE_LOG_STORE._entries.append(
                {
                    "id": entry_id,
                    "seq": entry_id,
                    "ts": "12:00:00",
                    "ts_iso": "2026-12-29T12:00:00Z",
                    "level": "ERROR",
                    "source": "unsigned-src",
                    "message": f"{unsigned_tag} val={unsigned_secret}",
                }
            )

        with patch.object(
            bridge_server,
            "_collect_known_runtime_secrets",
            return_value=[late_secret, reentrant_secret, unsigned_secret],
        ):
            _, late_q = self._get_json(
                f"/api/logs?q={urllib.parse.quote(late_prefix)}&compact=1"
            )
            self.assertNotIn("logs", late_q)
            self.assertEqual(len(late_q["entries"]), 0)

            _, late_src = self._get_json(
                f"/api/logs?source={urllib.parse.quote(late_prefix)}&compact=1"
            )
            self.assertNotIn("logs", late_src)
            self.assertEqual(len(late_src["entries"]), 0)

            _, late_pos = self._get_json(
                f"/api/logs?q={urllib.parse.quote(late_tag)}&compact=1"
            )
            self.assertEqual(len(late_pos["entries"]), 1)
            self.assertNotIn(late_secret, late_pos["entries"][0]["message"])
            self.assertNotIn(late_secret, late_pos["entries"][0]["source"])
            self.assertIn("[REDACTED_TOKEN]", late_pos["entries"][0]["message"])

            _, reentrant_pos = self._get_json(
                f"/api/logs?q={urllib.parse.quote(reentrant_tag)}&compact=1"
            )
            self.assertEqual(len(reentrant_pos["entries"]), 1)
            self.assertNotIn(reentrant_secret, reentrant_pos["entries"][0]["message"])
            self.assertIn("[REDACTED_TOKEN]", reentrant_pos["entries"][0]["message"])

            _, unsigned_pos = self._get_json(
                f"/api/logs?q={urllib.parse.quote(unsigned_tag)}&compact=1"
            )
            self.assertEqual(len(unsigned_pos["entries"]), 1)
            self.assertNotIn(unsigned_secret, unsigned_pos["entries"][0]["message"])
            self.assertIn("[REDACTED_TOKEN]", unsigned_pos["entries"][0]["message"])


if __name__ == "__main__":
    unittest.main()
