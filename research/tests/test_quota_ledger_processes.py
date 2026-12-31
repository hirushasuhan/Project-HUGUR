"""Contention, stale-lease and recovery tests for the quota ledger file shared between processes."""

import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from research import quota_engine
from research.atomic_io import interprocess_lock
from research.quota_engine import QuotaLedger

PROVIDER = "groq"
KEY = "contention-test-key"
ROUNDS = 10


def _record_requests(cfg_dir: str) -> None:
    os.environ["PAI_CONFIG_DIR"] = cfg_dir
    ledger = QuotaLedger()
    for _ in range(ROUNDS):
        ledger.release_lease(ledger.acquire_lease(PROVIDER, KEY, estimated_tokens=5))


class TestQuotaLedgerProcesses(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"PAI_CONFIG_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.dir = Path(tmp.name)
        self.path = self.dir / "quota_ledger.json"
        self.lock_path = self.dir / ".quota_ledger.json.lock"

    def _disk(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _edit_lease(self, lease_id: str, **values: object) -> None:
        data = self._disk()
        data["leases"][lease_id].update(values)
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def _available(self, ledger: QuotaLedger, **caps: int) -> bool:
        return ledger.is_available(PROVIDER, KEY, **caps)[0]

    def test_no_request_is_lost_under_contention(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        workers = [
            ctx.Process(target=_record_requests, args=(str(self.dir),))
            for _ in range(4)
        ]
        for w in workers:
            w.start()
        for w in workers:
            w.join(60)
            self.assertEqual(w.exitcode, 0)

        status = QuotaLedger().get_provider_status(PROVIDER, [KEY])
        self.assertEqual(status["daily_requests"], 4 * ROUNDS)
        self.assertEqual(status["daily_tokens"], 4 * ROUNDS * 5)
        self.assertEqual(self._disk()["leases"], {})

    def test_lease_and_cooldown_count_in_other_ledgers(self) -> None:
        first, second = QuotaLedger(), QuotaLedger()
        lease = first.acquire_lease(PROVIDER, KEY)
        self.assertFalse(self._available(second, rpm_cap=1))
        self.assertNotIn(KEY, self.path.read_text(encoding="utf-8"))

        first.release_lease(lease, success=False, status_code=429)
        second.release_lease(second.acquire_lease("other", KEY))
        self.assertGreater(second.get_cooldown_remaining(PROVIDER, KEY), 25.0)
        self.assertGreater(first.get_cooldown_remaining(PROVIDER, KEY), 25.0)

    def test_lease_of_a_dead_or_silent_owner_is_dropped(self) -> None:
        ledger = QuotaLedger()
        lease = ledger.acquire_lease(PROVIDER, KEY)
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        self._edit_lease(lease, pid=gone.pid)
        # Windows has no harmless liveness check, so the lease stays until it expires.
        self.assertEqual(self._available(QuotaLedger(), rpm_cap=1), os.name != "nt")

        lease = ledger.acquire_lease(PROVIDER, "second-key")
        too_old = time.time() - quota_engine.MAX_LEASE_AGE_SECONDS - 1
        self._edit_lease(lease, created_at=too_old)
        self.assertTrue(QuotaLedger().is_available(PROVIDER, "second-key", 1)[0])

    def test_request_that_outlives_its_lease_is_counted(self) -> None:
        ledger = QuotaLedger()
        lease = ledger.acquire_lease(PROVIDER, KEY)
        self._edit_lease(lease, created_at=0.0)
        self.assertTrue(self._available(ledger, rpm_cap=1))
        ledger.release_lease(lease)
        self.assertFalse(self._available(ledger, rpm_cap=1))

    def test_unreadable_ledger_blocks_for_one_rate_window(self) -> None:
        QuotaLedger().acquire_lease(PROVIDER, KEY)
        whole = self.path.read_text(encoding="utf-8")
        broken = {
            "truncated": whole[: len(whole) // 2],
            "empty": "",
            "not a map": "[]",
            "not a number": whole.replace('"estimated_tokens": 500', '"estimated_tokens": NaN'),
            "wrong type": '{"usage": {"groq::anonymous": {"req_minute": ["x"]}}}',
        }  # fmt: skip
        for name, text in broken.items():
            with self.subTest(name):
                self.path.write_text(text, encoding="utf-8")
                ok, reason = QuotaLedger().is_available(PROVIDER, KEY)
                self.assertFalse(ok)
                self.assertIn("unreadable", reason)
                # The file is whole again, and other processes wait as well.
                self.assertEqual(self._disk()["usage"], {})
                self.assertFalse(self._available(QuotaLedger()))
                if os.name != "nt":
                    self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
                later = time.time() + quota_engine.RATE_WINDOW_SECONDS + 1
                with patch.object(quota_engine.time, "time", return_value=later):
                    self.assertTrue(self._available(QuotaLedger()))

    def test_running_process_keeps_its_counts_when_the_file_breaks(self) -> None:
        ledger = QuotaLedger()
        ledger.release_lease(ledger.acquire_lease(PROVIDER, KEY))
        self.path.write_text("{", encoding="utf-8")
        self.assertFalse(self._available(ledger))
        status = QuotaLedger().get_provider_status(PROVIDER, [KEY])
        self.assertEqual(status["daily_requests"], 1)

    def test_held_lock_blocks_requests_and_loses_nothing(self) -> None:
        ledger = QuotaLedger()
        lease = ledger.acquire_lease(PROVIDER, KEY)
        with patch.object(quota_engine, "LOCK_TIMEOUT_SECONDS", 0.05):
            with interprocess_lock(self.lock_path, timeout=1):
                ledger.release_lease(lease)
                self.assertFalse(self._available(ledger))
                self.assertFalse(self._available(ledger))
        self.assertTrue(self._available(ledger))
        status = QuotaLedger().get_provider_status(PROVIDER, [KEY])
        self.assertEqual(status["daily_requests"], 1)

    def test_lock_file_content_does_not_matter_but_its_kind_does(self) -> None:
        self.lock_path.write_bytes(b"\x00garbage")
        ledger = QuotaLedger()
        self.assertTrue(self._available(ledger))

        self.lock_path.unlink()
        self.lock_path.mkdir()
        lease = ledger.acquire_lease(PROVIDER, KEY)
        self.assertFalse(self._available(ledger))
        self.lock_path.rmdir()
        ledger.release_lease(lease)
        self.assertTrue(self._available(ledger))

    def test_lock_excludes_threads_of_one_process(self) -> None:
        entered = []

        def enter() -> None:
            with interprocess_lock(self.lock_path, timeout=5):
                entered.append(time.monotonic())

        with interprocess_lock(self.lock_path, timeout=1):
            t = threading.Thread(target=enter)
            t.start()
            time.sleep(0.1)
            released = time.monotonic()
        t.join(5)
        self.assertGreaterEqual(entered[0], released)


if __name__ == "__main__":
    unittest.main()
