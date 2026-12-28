"""Concurrency regression tests for RuntimeTelemetryBroadcaster producer exit (T145)."""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
RESEARCH_DIR = REPO_ROOT / "research"
for _p in (str(REPO_ROOT), str(RESEARCH_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import desktop.bridge_server as bridge_server  # noqa: E402


class _PauseOnZeroSubExitLock:
    """Lock wrapper that pauses a target thread right after releasing the lock on exit.

    This deterministically opens the window between releasing ``self._lock`` on ``break``
    inside ``RuntimeTelemetryBroadcaster._producer_loop`` and entering its ``finally:``
    cleanup block.
    """

    def __init__(self, inner: threading.Lock) -> None:
        self._inner = inner
        self.arm_event = threading.Event()
        self.paused_event = threading.Event()
        self.release_event = threading.Event()
        self.target_thread: threading.Thread | None = None
        self._armed_once = False

    def acquire(self, *args, **kwargs):
        return self._inner.acquire(*args, **kwargs)

    def release(self):
        return self._inner.release()

    def locked(self):
        return self._inner.locked()

    def __enter__(self):
        self._inner.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        should_pause = (
            self.arm_event.is_set()
            and not self._armed_once
            and self.target_thread is not None
            and threading.current_thread() is self.target_thread
        )
        if should_pause:
            self._armed_once = True
        self._inner.release()
        if should_pause:
            self.paused_event.set()
            self.release_event.wait(timeout=5.0)
        return False


def _make_fake_snapshot(version: int = 1, state: str = "IDLE") -> dict:
    return {
        "version": version,
        "state": state,
        "active_model": None,
        "progress_pct": 0,
        "vram_used_mb": 1024,
        "vram_total_mb": 8192,
        "avail_ram_mb": 8192.0,
        "active_engines": [],
    }


class TestRuntimeTelemetryBroadcasterExitRace(unittest.TestCase):
    """Regression coverage for atomic worker clearing on producer exit (T145)."""

    def _make_broadcaster(self) -> bridge_server.RuntimeTelemetryBroadcaster:
        return bridge_server.RuntimeTelemetryBroadcaster(
            idle_interval_sec=0.05,
            transition_interval_sec=0.05,
            cache_max_age_sec=5.0,
            max_buffered_frames=16,
        )

    def test_subscribe_during_break_to_finally_window_spawns_replacement_producer(
        self,
    ) -> None:
        """Concurrent subscribe() between lock release on break and finally must not strand clients."""
        broadcaster = self._make_broadcaster()
        lock_wrapper = _PauseOnZeroSubExitLock(broadcaster._lock)
        broadcaster._lock = lock_wrapper
        broadcaster._cond = threading.Condition(lock_wrapper)

        snap_counter = {"n": 0}
        entered_wait = threading.Event()
        allow_wait_return = threading.Event()

        def fake_get_snapshot(sidecar_mgr=None):
            snap_counter["n"] += 1
            return _make_fake_snapshot(version=snap_counter["n"])

        def fake_wait_for_change(last_ver: int, timeout: float = 0.05) -> int:
            if not entered_wait.is_set():
                entered_wait.set()
                allow_wait_return.wait(timeout=5.0)
            return last_ver

        old_worker: threading.Thread | None = None
        new_worker: threading.Thread | None = None
        try:
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=None
                ),
                patch.object(bridge_server, "_get_loading_model", return_value=None),
                patch.object(bridge_server, "_get_preload_error", return_value=None),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "get_snapshot",
                    side_effect=fake_get_snapshot,
                ),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "wait_for_change",
                    side_effect=fake_wait_for_change,
                ),
            ):
                self.assertTrue(broadcaster.subscribe())
                old_worker = broadcaster._worker
                self.assertIsNotNone(old_worker)
                old_gen = broadcaster._worker_gen

                seq1, frame1, closed1 = broadcaster.wait_for_initial(timeout=2.0)
                self.assertFalse(closed1)
                self.assertIsNotNone(seq1)
                self.assertIsNotNone(frame1)

                # Wait until worker1 is parked in wait_for_change() before unsubscribing
                self.assertTrue(
                    entered_wait.wait(timeout=2.0),
                    "Producer did not reach wait_for_change()",
                )
                broadcaster.unsubscribe()
                self.assertEqual(broadcaster.active_subscriber_count(), 0)

                # Arm the lock wrapper to pause worker1 right after it releases self._lock on break
                lock_wrapper.target_thread = old_worker
                lock_wrapper.arm_event.set()
                allow_wait_return.set()

                self.assertTrue(
                    lock_wrapper.paused_event.wait(timeout=2.0),
                    "Exiting producer did not pause between lock release and finally",
                )

                # Concurrently attach a new subscriber while worker1 is still alive before finally
                self.assertTrue(broadcaster.subscribe())
                self.assertEqual(broadcaster.active_subscriber_count(), 1)
                new_worker = broadcaster._worker

                # Release worker1 so its finally block executes concurrently with worker2
                lock_wrapper.release_event.set()
                if old_worker is not None:
                    old_worker.join(timeout=2.0)

                self.assertIsNotNone(
                    new_worker,
                    "Expected replacement producer thread to be spawned for new subscriber",
                )
                self.assertIsNot(new_worker, old_worker)
                self.assertGreater(broadcaster._worker_gen, old_gen)
                self.assertIs(
                    broadcaster._worker,
                    new_worker,
                    "Exiting worker's finally block must not clear replacement worker",
                )
                self.assertTrue(broadcaster.is_running())

                # New subscriber must receive fresh telemetry frames from replacement producer
                seq2, frame2, closed2 = broadcaster.wait_for_initial(timeout=2.0)
                self.assertFalse(closed2)
                self.assertIsNotNone(seq2)
                self.assertIsNotNone(frame2)
                self.assertGreater(seq2, seq1)
        finally:
            allow_wait_return.set()
            lock_wrapper.release_event.set()
            broadcaster.shutdown(wait_timeout=2.0)
            if old_worker is not None and old_worker.is_alive():
                old_worker.join(timeout=2.0)
            if new_worker is not None and new_worker.is_alive():
                new_worker.join(timeout=2.0)

    def test_subscribe_before_stop_check_keeps_existing_producer(self) -> None:
        """If subscribe() increments subscribers before _should_stop_locked(), the same worker stays alive."""
        broadcaster = self._make_broadcaster()
        snap_counter = {"n": 0}
        entered_wait = threading.Event()
        allow_wait_return = threading.Event()
        second_snap = threading.Event()

        def fake_get_snapshot(sidecar_mgr=None):
            snap_counter["n"] += 1
            if snap_counter["n"] >= 2:
                second_snap.set()
            return _make_fake_snapshot(version=snap_counter["n"])

        def fake_wait_for_change(last_ver: int, timeout: float = 0.05) -> int:
            if not entered_wait.is_set():
                entered_wait.set()
                allow_wait_return.wait(timeout=5.0)
            return last_ver + 1

        try:
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=None
                ),
                patch.object(bridge_server, "_get_loading_model", return_value=None),
                patch.object(bridge_server, "_get_preload_error", return_value=None),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "get_snapshot",
                    side_effect=fake_get_snapshot,
                ),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "wait_for_change",
                    side_effect=fake_wait_for_change,
                ),
            ):
                self.assertTrue(broadcaster.subscribe())
                first_worker = broadcaster._worker
                first_gen = broadcaster._worker_gen

                seq1, frame1, closed1 = broadcaster.wait_for_initial(timeout=2.0)
                self.assertFalse(closed1)
                self.assertIsNotNone(seq1)
                self.assertIsNotNone(frame1)
                self.assertTrue(entered_wait.wait(timeout=2.0))

                # Unsubscribe then immediately re-subscribe before the worker checks _should_stop_locked
                broadcaster.unsubscribe()
                self.assertTrue(broadcaster.subscribe())
                allow_wait_return.set()

                self.assertTrue(second_snap.wait(timeout=2.0))
                self.assertIs(broadcaster._worker, first_worker)
                self.assertEqual(broadcaster._worker_gen, first_gen)
                self.assertTrue(broadcaster.is_running())
        finally:
            allow_wait_return.set()
            broadcaster.shutdown(wait_timeout=2.0)

    def test_shutdown_while_stopping_keeps_closed_and_rejects_subscribe(self) -> None:
        """shutdown() during producer exit leaves broadcaster closed and subscribe() returns False."""
        broadcaster = self._make_broadcaster()
        lock_wrapper = _PauseOnZeroSubExitLock(broadcaster._lock)
        broadcaster._lock = lock_wrapper
        broadcaster._cond = threading.Condition(lock_wrapper)

        entered_wait = threading.Event()
        allow_wait_return = threading.Event()

        def fake_wait_for_change(last_ver: int, timeout: float = 0.05) -> int:
            if not entered_wait.is_set():
                entered_wait.set()
                allow_wait_return.wait(timeout=5.0)
            return last_ver

        worker: threading.Thread | None = None
        try:
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=None
                ),
                patch.object(bridge_server, "_get_loading_model", return_value=None),
                patch.object(bridge_server, "_get_preload_error", return_value=None),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "get_snapshot",
                    return_value=_make_fake_snapshot(version=1),
                ),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "wait_for_change",
                    side_effect=fake_wait_for_change,
                ),
            ):
                self.assertTrue(broadcaster.subscribe())
                worker = broadcaster._worker
                broadcaster.wait_for_initial(timeout=2.0)
                self.assertTrue(entered_wait.wait(timeout=2.0))

                broadcaster.unsubscribe()
                lock_wrapper.target_thread = worker
                lock_wrapper.arm_event.set()
                allow_wait_return.set()
                self.assertTrue(lock_wrapper.paused_event.wait(timeout=2.0))

                # Shutdown while worker is paused before finally
                broadcaster.shutdown(wait_timeout=0.1)
                self.assertFalse(broadcaster.subscribe())

                lock_wrapper.release_event.set()
                if worker is not None:
                    worker.join(timeout=2.0)

                self.assertFalse(broadcaster.is_running())
                self.assertIsNone(broadcaster._worker)
                self.assertFalse(broadcaster.subscribe())
        finally:
            allow_wait_return.set()
            lock_wrapper.release_event.set()
            broadcaster.shutdown(wait_timeout=2.0)
            if worker is not None and worker.is_alive():
                worker.join(timeout=2.0)

    def test_subscribe_during_pre_publish_break_to_finally_spawns_replacement(
        self,
    ) -> None:
        """Concurrent subscribe() when producer breaks at the pre-publish check must spawn a replacement."""
        broadcaster = self._make_broadcaster()
        lock_wrapper = _PauseOnZeroSubExitLock(broadcaster._lock)
        broadcaster._lock = lock_wrapper
        broadcaster._cond = threading.Condition(lock_wrapper)

        snap_counter = {"n": 0}
        in_first_snap = threading.Event()
        allow_first_snap_return = threading.Event()

        def fake_get_snapshot(sidecar_mgr=None):
            snap_counter["n"] += 1
            if snap_counter["n"] == 1:
                in_first_snap.set()
                allow_first_snap_return.wait(timeout=5.0)
            return _make_fake_snapshot(version=snap_counter["n"])

        old_worker: threading.Thread | None = None
        new_worker: threading.Thread | None = None
        try:
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=None
                ),
                patch.object(bridge_server, "_get_loading_model", return_value=None),
                patch.object(bridge_server, "_get_preload_error", return_value=None),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "get_snapshot",
                    side_effect=fake_get_snapshot,
                ),
            ):
                self.assertTrue(broadcaster.subscribe())
                old_worker = broadcaster._worker
                self.assertIsNotNone(old_worker)
                old_gen = broadcaster._worker_gen

                self.assertTrue(
                    in_first_snap.wait(timeout=2.0),
                    "Producer did not enter get_snapshot()",
                )
                # Unsubscribe while snapshot probe is in flight so producer exits at pre-publish check
                broadcaster.unsubscribe()
                self.assertEqual(broadcaster.active_subscriber_count(), 0)

                lock_wrapper.target_thread = old_worker
                lock_wrapper.arm_event.set()
                allow_first_snap_return.set()

                self.assertTrue(
                    lock_wrapper.paused_event.wait(timeout=2.0),
                    "Exiting producer did not pause after pre-publish break lock release",
                )

                self.assertTrue(broadcaster.subscribe())
                new_worker = broadcaster._worker
                lock_wrapper.release_event.set()
                if old_worker is not None:
                    old_worker.join(timeout=2.0)

                self.assertIsNotNone(new_worker)
                self.assertIsNot(new_worker, old_worker)
                self.assertGreater(broadcaster._worker_gen, old_gen)
                self.assertIs(broadcaster._worker, new_worker)
                self.assertTrue(broadcaster.is_running())

                seq, frame, closed = broadcaster.wait_for_initial(timeout=2.0)
                self.assertFalse(closed)
                self.assertIsNotNone(seq)
                self.assertIsNotNone(frame)
        finally:
            allow_first_snap_return.set()
            lock_wrapper.release_event.set()
            broadcaster.shutdown(wait_timeout=2.0)
            if old_worker is not None and old_worker.is_alive():
                old_worker.join(timeout=2.0)
            if new_worker is not None and new_worker.is_alive():
                new_worker.join(timeout=2.0)

    def test_unexpected_exception_in_producer_still_clears_worker_in_finally(
        self,
    ) -> None:
        """Unexpected errors outside the snapshot try/except still clear self._worker in finally."""
        broadcaster = self._make_broadcaster()
        worker: threading.Thread | None = None
        captured_exc: list[BaseException] = []
        orig_excepthook = threading.excepthook
        threading.excepthook = lambda args: captured_exc.append(args.exc_value)
        try:
            with (
                patch.object(
                    bridge_server, "_get_active_sidecar_manager", return_value=None
                ),
                patch.object(
                    bridge_server,
                    "_get_loading_model",
                    side_effect=RuntimeError("boom"),
                ),
                patch.object(bridge_server, "_get_preload_error", return_value=None),
                patch.object(
                    bridge_server._runtime_lifecycle_mgr,
                    "get_snapshot",
                    return_value=_make_fake_snapshot(version=1),
                ),
            ):
                self.assertTrue(broadcaster.subscribe())
                worker = broadcaster._worker
                self.assertIsNotNone(worker)
                worker.join(timeout=2.0)
                self.assertFalse(worker.is_alive())
                self.assertEqual(len(captured_exc), 1)
                self.assertIsNone(broadcaster._worker)
                self.assertFalse(broadcaster.is_running())
        finally:
            threading.excepthook = orig_excepthook
            broadcaster.shutdown(wait_timeout=2.0)
            if worker is not None and worker.is_alive():
                worker.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
