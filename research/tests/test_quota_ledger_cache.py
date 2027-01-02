"""Unit tests for QuotaLedger stat-keyed snapshot caching and PID liveness TTL caching."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from research import quota_engine
from research.quota_engine import QuotaLedger

PROVIDERS_22 = [f"provider_{i:02d}" for i in range(22)]


class TestQuotaLedgerCache(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"PAI_CONFIG_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.dir = Path(tmp.name)
        self.path = self.dir / "quota_ledger.json"

    def test_22_provider_sweep_hits_cache_and_reloads_on_external_write(self) -> None:
        writer = QuotaLedger()
        for idx, prov in enumerate(PROVIDERS_22):
            lease = writer.acquire_lease(prov, f"key-{idx}", estimated_tokens=10)
            writer.release_lease(lease, success=True, actual_tokens=10)

        reader = QuotaLedger()
        # Reset loaded signature to measure both cold (1 read) and warm (0 reads) sweeps.
        reader._loaded_sig = None

        real_read_bytes = Path.read_bytes
        real_json_loads = json.loads
        read_calls = 0
        loads_calls = 0

        def counting_read_bytes(self_path: Path) -> bytes:
            nonlocal read_calls
            if self_path == self.path:
                read_calls += 1
            return real_read_bytes(self_path)

        def counting_json_loads(
            s: bytes | str, *args: object, **kwargs: object
        ) -> object:
            nonlocal loads_calls
            loads_calls += 1
            return real_json_loads(s, *args, **kwargs)

        with (
            patch.object(
                Path, "read_bytes", autospec=True, side_effect=counting_read_bytes
            ),
            patch.object(quota_engine.json, "loads", side_effect=counting_json_loads),
            patch.object(Path, "mkdir", autospec=True) as mock_mkdir,
        ):
            # Cold 22-provider sweep: at most 1 disk read and 1 json.loads, 0 mkdir calls.
            for idx, prov in enumerate(PROVIDERS_22):
                status = reader.get_provider_status(prov, [f"key-{idx}"])
                self.assertEqual(status["daily_requests"], 1)
                self.assertEqual(status["status"], "READY")

            self.assertEqual(read_calls, 1)
            self.assertEqual(loads_calls, 1)
            mock_mkdir.assert_not_called()

            # Warm 22-provider sweep: 0 additional disk reads and 0 json.loads.
            for idx, prov in enumerate(PROVIDERS_22):
                status = reader.get_provider_status(prov, [f"key-{idx}"])
                self.assertEqual(status["daily_requests"], 1)

            self.assertEqual(read_calls, 1)
            self.assertEqual(loads_calls, 1)
            mock_mkdir.assert_not_called()

            # External write invalidates cache immediately on the next read.
            other = QuotaLedger()
            other.record_failure(
                PROVIDERS_22[0], "key-0", status_code=429, retry_after=120.0
            )

            read_calls = 0
            loads_calls = 0
            status0 = reader.get_provider_status(PROVIDERS_22[0], ["key-0"])
            self.assertEqual(status0["status"], "ALL_KEYS_COOLED_DOWN")
            self.assertEqual(read_calls, 1)
            self.assertEqual(loads_calls, 1)

    def test_same_process_save_updates_cache_signature(self) -> None:
        ledger = QuotaLedger()
        lease = ledger.acquire_lease("groq", "k1", estimated_tokens=20)
        ledger.release_lease(lease, success=True, actual_tokens=25)

        with (
            patch.object(Path, "read_bytes", autospec=True) as mock_read,
            patch.object(quota_engine.json, "loads", wraps=json.loads) as mock_loads,
        ):
            status = ledger.get_provider_status("groq", ["k1"])
            self.assertEqual(status["daily_requests"], 1)
            self.assertEqual(status["daily_tokens"], 25)
            mock_read.assert_not_called()
            mock_loads.assert_not_called()

    def test_missing_file_signature_invalidates_on_create_and_delete(self) -> None:
        self.assertFalse(self.path.exists())
        ledger = QuotaLedger()

        with patch.object(quota_engine.json, "loads", wraps=json.loads) as mock_loads:
            self.assertEqual(
                ledger.get_provider_status("groq", ["k1"])["daily_requests"], 0
            )
            self.assertEqual(
                ledger.get_provider_status("groq", ["k1"])["daily_requests"], 0
            )
            mock_loads.assert_not_called()

        # Creating the file externally invalidates the missing-file signature.
        other = QuotaLedger()
        lease = other.acquire_lease("groq", "k1", estimated_tokens=15)
        other.release_lease(lease, success=True, actual_tokens=15)
        self.assertTrue(self.path.exists())
        self.assertEqual(
            ledger.get_provider_status("groq", ["k1"])["daily_requests"], 1
        )

        # Deleting the file invalidates the cached file signature.
        self.path.unlink()
        self.assertEqual(
            ledger.get_provider_status("groq", ["k1"])["daily_requests"], 0
        )

    def test_pai_config_dir_change_and_corrupt_bytes_invalidate_cache(self) -> None:
        ledger = QuotaLedger()
        lease = ledger.acquire_lease("groq", "k1", estimated_tokens=10)
        ledger.release_lease(lease, success=True, actual_tokens=10)
        self.assertEqual(
            ledger.get_provider_status("groq", ["k1"])["daily_requests"], 1
        )

        # Changing PAI_CONFIG_DIR must invalidate the cache immediately.
        with tempfile.TemporaryDirectory() as other_dir:
            with patch.dict(os.environ, {"PAI_CONFIG_DIR": other_dir}):
                status_other = ledger.get_provider_status("groq", ["k1"])
                self.assertEqual(status_other["daily_requests"], 0)

                other_ledger = QuotaLedger()
                other_lease = other_ledger.acquire_lease(
                    "groq", "k1", estimated_tokens=50
                )
                other_ledger.release_lease(other_lease, success=True, actual_tokens=50)
                self.assertEqual(
                    ledger.get_provider_status("groq", ["k1"])["daily_tokens"], 50
                )

        # Switching back reloads original directory.
        self.assertEqual(
            ledger.get_provider_status("groq", ["k1"])["daily_requests"], 1
        )

        # Replacing quota_ledger.json with corrupt bytes invalidates cache and triggers recovery.
        self.path.write_text("{corrupt-json", encoding="utf-8")
        ok, reason = ledger.is_available("groq", "k1")
        self.assertFalse(ok)
        self.assertIn("unreadable", reason)
        # Prior counts from _last_good are preserved across recovery.
        self.assertEqual(
            ledger.get_provider_status("groq", ["k1"])["daily_requests"], 1
        )

    def test_cache_miss_hardens_loose_posix_permissions(self) -> None:
        self.path.write_text("{}", encoding="utf-8")
        if os.name == "nt":
            real_stat_sig = QuotaLedger._stat_signature

            class _LooseStat:
                def __init__(self, st: os.stat_result) -> None:
                    self.st_mtime_ns = st.st_mtime_ns
                    self.st_size = st.st_size
                    self.st_ino = st.st_ino
                    self.st_mode = 0o100644

            def fake_stat_sig(path: Path) -> tuple[object, object]:
                sig, st = real_stat_sig(path)
                if path == self.path and st is not None:
                    return sig, _LooseStat(st)
                return sig, st

            with (
                patch.object(quota_engine, "_IS_WINDOWS", False),
                patch.object(
                    QuotaLedger, "_stat_signature", staticmethod(fake_stat_sig)
                ),
                patch.object(quota_engine, "harden_secret_file") as mock_harden,
            ):
                ledger = QuotaLedger()
                mock_harden.assert_called_once_with(self.path)
                # Warm read hits cache without calling harden_secret_file again.
                ledger.get_provider_status("groq", ["k1"])
                self.assertEqual(mock_harden.call_count, 1)
            return

        os.chmod(self.path, 0o644)
        ledger = QuotaLedger()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        # Warm read hits cache without calling harden_secret_file again.
        with patch.object(quota_engine, "harden_secret_file") as mock_harden:
            ledger.get_provider_status("groq", ["k1"])
            mock_harden.assert_not_called()

    def test_pid_liveness_cache_skips_repeat_os_kill_within_ttl_and_drops_dead_owner(
        self,
    ) -> None:
        ledger = QuotaLedger()
        lease_id = ledger.acquire_lease("groq", "k-live", estimated_tokens=10)
        self.assertIn(lease_id, ledger._leases)

        # Reset liveness cache to observe exact liveness check call counts.
        ledger._alive_pid_cache.clear()
        fake_mono = 1000.0

        if os.name == "nt":
            # On Windows, _is_lease_owner_alive returns True without touching _alive_pid_cache.
            self.assertTrue(ledger._is_lease_owner_alive(os.getpid(), fake_mono))
            self.assertEqual(ledger._alive_pid_cache, {})

            # Exercise the POSIX TTL caching and dead-owner eviction paths deterministically.
            alive_state = {"alive": True}

            def fake_owner_alive(pid: object) -> bool:
                return alive_state["alive"]

            with (
                patch.object(quota_engine, "_IS_WINDOWS", False),
                patch.object(
                    quota_engine.time, "monotonic", side_effect=lambda: fake_mono
                ),
                patch.object(
                    quota_engine, "_is_owner_alive", side_effect=fake_owner_alive
                ) as mock_alive,
            ):
                # First read checks _is_owner_alive once and caches positive liveness.
                self.assertFalse(ledger.is_available("groq", "k-live", rpm_cap=1)[0])
                self.assertEqual(mock_alive.call_count, 1)
                self.assertIn(os.getpid(), ledger._alive_pid_cache)

                # Subsequent reads within the 0.5s TTL window skip _is_owner_alive.
                fake_mono = 1000.25
                for _ in range(5):
                    self.assertFalse(
                        ledger.is_available("groq", "k-live", rpm_cap=1)[0]
                    )
                self.assertEqual(mock_alive.call_count, 1)

                # After TTL expires, _is_owner_alive is invoked again.
                fake_mono = 1000.6
                self.assertFalse(ledger.is_available("groq", "k-live", rpm_cap=1)[0])
                self.assertEqual(mock_alive.call_count, 2)

                # Once owner dies and TTL expires, dead PID is evicted and lease is dropped.
                alive_state["alive"] = False
                fake_mono = 1001.2
                self.assertTrue(ledger.is_available("groq", "k-live", rpm_cap=1)[0])
                self.assertEqual(mock_alive.call_count, 3)
                self.assertNotIn(os.getpid(), ledger._alive_pid_cache)
                self.assertNotIn(lease_id, ledger._leases)
            return

        with (
            patch.object(quota_engine.time, "monotonic", side_effect=lambda: fake_mono),
            patch.object(quota_engine.os, "kill", wraps=os.kill) as mock_kill,
        ):
            # First read checks os.kill once and caches positive liveness.
            self.assertFalse(ledger.is_available("groq", "k-live", rpm_cap=1)[0])
            self.assertEqual(mock_kill.call_count, 1)

            # Subsequent reads within the 0.5s TTL window skip os.kill.
            fake_mono = 1000.25
            for _ in range(5):
                self.assertFalse(ledger.is_available("groq", "k-live", rpm_cap=1)[0])
            self.assertEqual(mock_kill.call_count, 1)

            # After TTL expires, os.kill is invoked again.
            fake_mono = 1000.6
            self.assertFalse(ledger.is_available("groq", "k-live", rpm_cap=1)[0])
            self.assertEqual(mock_kill.call_count, 2)

        # Dead PID is never cached as alive and its lease is dropped once gone.
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["leases"][lease_id]["pid"] = gone.pid
        self.path.write_text(json.dumps(data), encoding="utf-8")

        self.assertTrue(ledger.is_available("groq", "k-live", rpm_cap=1)[0])
        self.assertNotIn(gone.pid, ledger._alive_pid_cache)
        self.assertNotIn(lease_id, ledger._leases)

        # Also verify a previously cached live PID is dropped once it dies and TTL expires.
        lease_id2 = ledger.acquire_lease("groq", "k-dies", estimated_tokens=10)
        ledger._alive_pid_cache.clear()
        fake_mono = 2000.0
        alive_state = {"alive": True}

        def fake_kill(pid: int, sig: int) -> None:
            if not alive_state["alive"]:
                raise ProcessLookupError(pid)

        with (
            patch.object(quota_engine.time, "monotonic", side_effect=lambda: fake_mono),
            patch.object(quota_engine.os, "kill", side_effect=fake_kill) as mock_kill,
        ):
            self.assertFalse(ledger.is_available("groq", "k-dies", rpm_cap=1)[0])
            self.assertEqual(mock_kill.call_count, 1)
            self.assertIn(os.getpid(), ledger._alive_pid_cache)

            # PID dies; once TTL expires, lease is dropped and PID is evicted from cache.
            alive_state["alive"] = False
            fake_mono = 2000.6
            self.assertTrue(ledger.is_available("groq", "k-dies", rpm_cap=1)[0])
            self.assertEqual(mock_kill.call_count, 2)
            self.assertNotIn(os.getpid(), ledger._alive_pid_cache)
            self.assertNotIn(lease_id2, ledger._leases)

    def test_time_based_pruning_still_runs_on_cache_hit(self) -> None:
        ledger = QuotaLedger()
        ledger.record_failure("groq", "k-cool", status_code=429, retry_after=30.0)
        self.assertGreater(ledger.get_cooldown_remaining("groq", "k-cool"), 0.0)

        later = time.time() + 35.0
        with (
            patch.object(quota_engine.time, "time", return_value=later),
            patch.object(Path, "read_bytes", autospec=True) as mock_read,
        ):
            self.assertEqual(ledger.get_cooldown_remaining("groq", "k-cool"), 0.0)
            ok, _ = ledger.is_available("groq", "k-cool")
            self.assertTrue(ok)
            mock_read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
