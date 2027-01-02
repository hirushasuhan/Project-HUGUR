"""Unit, integration, concurrency, and negative-control tests for the persistent
session metadata index (`.sessions_index.json`) and `GET /api/sessions` summary
projection + pagination.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from desktop import bridge_server
from desktop.bridge.chat_jobs import ChatJobManager
from desktop.bridge.handler import PAIBridgeHandler

PAI_BRIDGE_TOKEN = bridge_server.PAI_BRIDGE_TOKEN


class TestSessionsMetadataIndex(unittest.TestCase):
    """Tests `.sessions_index.json` lifecycle, reconciliation, projection, and pagination."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls._orig_sessions_dir = bridge_server._chat_job_manager.sessions_dir
        bridge_server._chat_job_manager.sessions_dir = Path(cls._tmp.name)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        bridge_server._chat_job_manager.sessions_dir = cls._orig_sessions_dir
        cls._tmp.cleanup()

    def setUp(self) -> None:
        self._case_tmp = tempfile.TemporaryDirectory()
        self.sessions_dir = Path(self._case_tmp.name)
        bridge_server._chat_job_manager.sessions_dir = self.sessions_dir
        bridge_server._chat_job_manager.invalidate_session_cache()

    def tearDown(self) -> None:
        self._case_tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        with_token: bool = True,
    ) -> tuple[int, dict]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if with_token:
            headers["X-PAI-Token"] = PAI_BRIDGE_TOKEN
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _write_flat_session(
        self,
        sid: str,
        title: str,
        *,
        archived: bool = False,
        archived_at: str | None = None,
        tags: list[str] | None = None,
        pinned: bool = False,
        title_edited: bool = False,
        num_messages: int = 2,
        mtime: float | None = None,
    ) -> Path:
        messages = [
            {
                "role": "user" if i % 2 == 0 else "assistant",
                "text": f"Message {i} for {sid}",
                "timestamp": "2027-01-02T10:00:00Z",
            }
            for i in range(num_messages)
        ]
        payload = {
            "id": sid,
            "title": title,
            "createdAt": "2027-01-01T00:00:00Z",
            "updatedAt": "2027-01-02T00:00:00Z",
            "archived": archived,
            "archivedAt": archived_at
            if archived_at is not None
            else ("2027-01-02T01:00:00Z" if archived else None),
            "tags": tags or [],
            "pinned": pinned,
            "titleEdited": title_edited,
            "messages": messages,
        }
        path = self.sessions_dir / f"{sid}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_warm_get_sessions_omits_messages_and_skips_load_flat_session(self) -> None:
        self._write_flat_session(
            "s_alpha",
            "Alpha Chat",
            tags=["Work", "Python"],
            pinned=True,
            title_edited=True,
            num_messages=6,
            mtime=1_700_000_100.0,
        )
        self._write_flat_session(
            "s_beta",
            "Beta Chat",
            num_messages=4,
            mtime=1_700_000_200.0,
        )

        # First call builds and persists `.sessions_index.json`
        status, body = self._request("GET", "/api/sessions")
        self.assertEqual(status, 200)
        self.assertTrue(body["success"])
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["limit"], ChatJobManager.DEFAULT_SESSIONS_LIMIT)
        self.assertEqual(body["offset"], 0)
        self.assertFalse(body["has_more"])
        self.assertEqual([s["id"] for s in body["sessions"]], ["s_beta", "s_alpha"])

        index_file = self.sessions_dir / ".sessions_index.json"
        self.assertTrue(index_file.is_file())
        # Ensure `.sessions_index.json` is ignored by disk scans
        self.assertNotIn(
            ".sessions_index",
            bridge_server._chat_job_manager._list_session_ids_on_disk(),
        )

        # Second call on warm index MUST NOT call load_flat_session
        with mock.patch.object(
            bridge_server._chat_job_manager,
            "load_flat_session",
            side_effect=AssertionError(
                "Warm GET /api/sessions must not call load_flat_session"
            ),
        ):
            status2, body2 = self._request("GET", "/api/sessions")

        self.assertEqual(status2, 200)
        self.assertEqual([s["id"] for s in body2["sessions"]], ["s_beta", "s_alpha"])
        alpha = body2["sessions"][1]
        self.assertNotIn("messages", alpha)
        self.assertNotIn("flat_stat", alpha)
        self.assertNotIn("wal_stat", alpha)
        self.assertEqual(alpha["title"], "Alpha Chat")
        self.assertEqual(alpha["messageCount"], 6)
        self.assertEqual(alpha["tags"], ["work", "python"])
        self.assertTrue(alpha["pinned"])
        self.assertTrue(alpha["titleEdited"])
        self.assertFalse(alpha["archived"])
        self.assertIsNone(alpha["archivedAt"])

    def test_include_messages_true_loads_only_requested_page(self) -> None:
        base_ts = 1_700_000_000.0
        for i in range(5):
            self._write_flat_session(
                f"s_{i}",
                f"Session {i}",
                num_messages=4,
                mtime=base_ts + i * 10,
            )

        # Warm index
        st, _ = self._request("GET", "/api/sessions")
        self.assertEqual(st, 200)

        loaded_ids: list[str] = []
        orig_load = bridge_server._chat_job_manager.load_flat_session

        def spy_load(sid: str):
            loaded_ids.append(sid)
            return orig_load(sid)

        with mock.patch.object(
            bridge_server._chat_job_manager,
            "load_flat_session",
            side_effect=spy_load,
        ):
            status, body = self._request(
                "GET", "/api/sessions?include_messages=true&limit=2&offset=1"
            )

        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 5)
        self.assertEqual(body["limit"], 2)
        self.assertEqual(body["offset"], 1)
        self.assertTrue(body["has_more"])
        # Sorted descending: s_4, s_3, s_2, s_1, s_0 -> page [1:3] is s_3, s_2
        self.assertEqual([s["id"] for s in body["sessions"]], ["s_3", "s_2"])
        self.assertEqual(loaded_ids, ["s_3", "s_2"])
        self.assertEqual(len(body["sessions"][0]["messages"]), 4)
        self.assertEqual(len(body["sessions"][1]["messages"]), 4)

    def test_pagination_and_validation_negative_controls(self) -> None:
        base_ts = 1_700_000_000.0
        for i in range(5):
            self._write_flat_session(
                f"p_{i}",
                f"Page Session {i}",
                archived=(i % 2 == 1),
                mtime=base_ts + i * 5,
            )

        # Page through status=all (5 total)
        st1, p1 = self._request("GET", "/api/sessions?status=all&limit=2&offset=0")
        self.assertEqual(st1, 200)
        self.assertEqual([s["id"] for s in p1["sessions"]], ["p_4", "p_3"])
        self.assertEqual(p1["total"], 5)
        self.assertTrue(p1["has_more"])

        st2, p2 = self._request("GET", "/api/sessions?status=all&limit=2&offset=4")
        self.assertEqual(st2, 200)
        self.assertEqual([s["id"] for s in p2["sessions"]], ["p_0"])
        self.assertEqual(p2["total"], 5)
        self.assertFalse(p2["has_more"])

        # limit=0 returns empty page with has_more=True when offset < total
        st0, p0 = self._request("GET", "/api/sessions?status=all&limit=0&offset=0")
        self.assertEqual(st0, 200)
        self.assertEqual(p0["sessions"], [])
        self.assertEqual(p0["limit"], 0)
        self.assertTrue(p0["has_more"])

        # limit > MAX_SESSIONS_LIMIT is clamped safely
        st_clamp, p_clamp = self._request("GET", "/api/sessions?status=all&limit=9999")
        self.assertEqual(st_clamp, 200)
        self.assertEqual(p_clamp["limit"], ChatJobManager.MAX_SESSIONS_LIMIT)

        # Negative controls: invalid limit/offset/status -> 400
        for bad_query in (
            "limit=-1",
            "limit=abc",
            "limit=1.5",
            "limit=%2B10",
            "offset=-1",
            "offset=xyz",
            "offset=2.5",
            "status=invalid",
        ):
            code, err = self._request("GET", f"/api/sessions?{bad_query}")
            self.assertEqual(code, 400, f"Expected 400 for {bad_query}, got {code}")
            self.assertFalse(err.get("success", True))

        # Negative control: missing auth token -> 403
        code_auth, _ = self._request("GET", "/api/sessions", with_token=False)
        self.assertEqual(code_auth, 403)

    def test_deleted_or_corrupted_index_rebuilds_automatically(self) -> None:
        self._write_flat_session("s_one", "First Session", num_messages=4)
        self._write_flat_session(
            "s_two", "Second Session", archived=True, num_messages=2
        )

        st, body = self._request("GET", "/api/sessions?status=all")
        self.assertEqual(st, 200)
        self.assertEqual(body["total"], 2)

        index_file = self.sessions_dir / ".sessions_index.json"
        self.assertTrue(index_file.is_file())

        # 1. Delete index file -> automatic rebuild with 200
        index_file.unlink()
        st_del, body_del = self._request("GET", "/api/sessions?status=all")
        self.assertEqual(st_del, 200)
        self.assertEqual(body_del["total"], 2)
        self.assertTrue(index_file.is_file())

        # 2. Corrupt index file with invalid JSON -> automatic rebuild with 200
        index_file.write_text("{corrupt json!!!", encoding="utf-8")
        st_corrupt, body_corrupt = self._request("GET", "/api/sessions?status=all")
        self.assertEqual(st_corrupt, 200)
        self.assertEqual(body_corrupt["total"], 2)
        repaired = json.loads(index_file.read_text(encoding="utf-8"))
        self.assertEqual(repaired["version"], 1)
        self.assertIn("s_one", repaired["sessions"])
        self.assertIn("s_two", repaired["sessions"])

        # 3. Corrupt index file with wrong schema -> automatic rebuild with 200
        index_file.write_text(
            json.dumps({"version": 999, "sessions": "bad"}), encoding="utf-8"
        )
        st_schema, body_schema = self._request("GET", "/api/sessions?status=all")
        self.assertEqual(st_schema, 200)
        self.assertEqual(body_schema["total"], 2)

    def test_reconciles_external_add_edit_delete_and_ignores_temp_and_dag_files(
        self,
    ) -> None:
        p1 = self._write_flat_session("ext_1", "Original Title", num_messages=2)
        (self.sessions_dir / "ext_1_dag.json").write_text("{}", encoding="utf-8")
        (self.sessions_dir / ".ext_1.json.tmp").write_text("{bad", encoding="utf-8")

        st, body = self._request("GET", "/api/sessions")
        self.assertEqual(st, 200)
        self.assertEqual([s["id"] for s in body["sessions"]], ["ext_1"])
        self.assertEqual(body["sessions"][0]["title"], "Original Title")

        # External edit changes file size & mtime -> stat mismatch detected
        self._write_flat_session(
            "ext_1",
            "Externally Edited Title",
            num_messages=6,
            mtime=time.time() + 10.0,
        )
        # External add
        self._write_flat_session(
            "ext_2",
            "Externally Added",
            num_messages=4,
            mtime=time.time() + 20.0,
        )
        st2, body2 = self._request("GET", "/api/sessions")
        self.assertEqual(st2, 200)
        self.assertEqual([s["id"] for s in body2["sessions"]], ["ext_2", "ext_1"])
        self.assertEqual(body2["sessions"][1]["title"], "Externally Edited Title")
        self.assertEqual(body2["sessions"][1]["messageCount"], 6)

        # External delete removes orphaned entry
        p1.unlink()
        st3, body3 = self._request("GET", "/api/sessions")
        self.assertEqual(st3, 200)
        self.assertEqual([s["id"] for s in body3["sessions"]], ["ext_2"])
        raw_index = json.loads(
            (self.sessions_dir / ".sessions_index.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("ext_1", raw_index["sessions"])

    def test_mutations_keep_index_synchronized_and_bulk_archive_skips_matching(
        self,
    ) -> None:
        mgr = bridge_server._chat_job_manager

        # 1. Turn save (initial compact + WAL append)
        meta1 = mgr.save_turn_to_session_disk(
            "mut_1",
            {"role": "user", "text": "Hello index world"},
            {"role": "assistant", "text": "Hi there!"},
        )
        self.assertTrue(meta1.get("assistant_turn_id"))
        mgr.save_turn_to_session_disk(
            "mut_1",
            {"role": "user", "text": "Second question"},
            {"role": "assistant", "text": "Second answer"},
            topic_id=meta1["topic_id"],
        )

        # 2. Title update
        res_title = mgr.update_session_title(
            "mut_1", "Renamed Indexed Chat", force=True, title_edited=True
        )
        self.assertTrue(res_title["updated"])

        # 3. Clone session
        cloned = mgr.clone_session("mut_1", title="Cloned Indexed Chat")
        self.assertIsNotNone(cloned)
        assert cloned is not None
        cloned_id = cloned["session"]["id"]

        # 4. Import session
        imp = mgr.import_sessions_batch(
            [
                {
                    "id": "imp_1",
                    "title": "Imported Indexed Chat",
                    "messages": [
                        {"role": "user", "text": "Imported Q"},
                        {"role": "assistant", "text": "Imported A"},
                    ],
                }
            ]
        )
        self.assertEqual(imp["imported_count"], 1)

        # 5. Promote ephemeral session
        promo = mgr.promote_ephemeral_session(
            "eph_1",
            [
                {"role": "user", "text": "Temp Q"},
                {"role": "assistant", "text": "Temp A"},
            ],
            title="Promoted Chat",
        )
        self.assertTrue(promo["success"])

        # Verify warm read hits index with zero load_flat_session calls
        with mock.patch.object(
            mgr,
            "load_flat_session",
            side_effect=AssertionError(
                "Mutations should keep index warm without needing load_flat_session"
            ),
        ):
            st, body = self._request("GET", "/api/sessions")
        self.assertEqual(st, 200)
        by_id = {s["id"]: s for s in body["sessions"]}
        self.assertEqual(set(by_id.keys()), {"mut_1", cloned_id, "imp_1", "eph_1"})
        self.assertEqual(by_id["mut_1"]["title"], "Renamed Indexed Chat")
        self.assertTrue(by_id["mut_1"]["titleEdited"])
        self.assertEqual(by_id["mut_1"]["messageCount"], 4)
        self.assertEqual(by_id[cloned_id]["title"], "Cloned Indexed Chat")
        self.assertEqual(by_id["imp_1"]["title"], "Imported Indexed Chat")
        self.assertEqual(by_id["eph_1"]["title"], "Promoted Chat")

        # 6. Archive one session, then verify archive_all_sessions skips it without loading
        mgr.set_session_archived("imp_1", archived=True)
        loaded_during_bulk: list[str] = []
        orig_load = mgr.load_flat_session

        def spy_load(sid: str):
            loaded_during_bulk.append(sid)
            return orig_load(sid)

        with mock.patch.object(mgr, "load_flat_session", side_effect=spy_load):
            archived_count, _ = mgr.archive_all_sessions()
        self.assertEqual(archived_count, 3)
        self.assertNotIn("imp_1", loaded_during_bulk)

        # 7. Unarchive one session, then verify unarchive_all_sessions skips it
        mgr.set_session_archived("eph_1", archived=False)
        loaded_during_unarchive: list[str] = []

        def spy_load_unarchive(sid: str):
            loaded_during_unarchive.append(sid)
            return orig_load(sid)

        with mock.patch.object(
            mgr, "load_flat_session", side_effect=spy_load_unarchive
        ):
            unarchived_count = mgr.unarchive_all_sessions()
        self.assertEqual(unarchived_count, 3)
        self.assertNotIn("eph_1", loaded_during_unarchive)

    def test_concurrent_mutations_and_get_sessions_no_deadlock_or_corruption(
        self,
    ) -> None:
        mgr = bridge_server._chat_job_manager
        for i in range(4):
            mgr.save_turn_to_session_disk(
                f"conc_{i}",
                {"role": "user", "text": f"Init {i}"},
                {"role": "assistant", "text": f"Reply {i}"},
            )

        errors: list[str] = []
        barrier = threading.Barrier(4)

        def writer_turns() -> None:
            try:
                barrier.wait(timeout=10)
                for step in range(5):
                    mgr.save_turn_to_session_disk(
                        f"conc_{step % 4}",
                        {"role": "user", "text": f"Turn {step}"},
                        {"role": "assistant", "text": f"Answer {step}"},
                    )
            except Exception as exc:
                errors.append(f"writer_turns: {exc!r}")

        def writer_archive() -> None:
            try:
                barrier.wait(timeout=10)
                for _ in range(4):
                    mgr.set_session_archived("conc_0", archived=True)
                    mgr.set_session_archived("conc_0", archived=False)
            except Exception as exc:
                errors.append(f"writer_archive: {exc!r}")

        def writer_compact() -> None:
            try:
                barrier.wait(timeout=10)
                for i in range(4):
                    mgr.compact_session(f"conc_{i}")
            except Exception as exc:
                errors.append(f"writer_compact: {exc!r}")

        def reader_get_sessions() -> None:
            try:
                barrier.wait(timeout=10)
                for _ in range(10):
                    code, payload = self._request("GET", "/api/sessions?status=all")
                    if code != 200 or not payload.get("success"):
                        errors.append(f"reader failed: {code} {payload}")
            except Exception as exc:
                errors.append(f"reader_get_sessions: {exc!r}")

        threads = [
            threading.Thread(target=writer_turns),
            threading.Thread(target=writer_archive),
            threading.Thread(target=writer_compact),
            threading.Thread(target=reader_get_sessions),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            self.assertFalse(t.is_alive(), "Concurrent thread deadlocked or timed out")

        self.assertEqual(errors, [])
        code, final_resp = self._request("GET", "/api/sessions?status=all")
        self.assertEqual(code, 200)
        self.assertEqual(final_resp["total"], 4)


if __name__ == "__main__":
    unittest.main()
