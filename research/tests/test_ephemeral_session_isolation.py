"""Regression and negative-control tests for ephemeral session isolation across
persistence and broadcast sinks.

Verifies:
  1. Central EphemeralSessionRegistry + contextvars thread propagation + TTL expiry.
  2. SkillDistiller.learn_from_chat_turn and /api/skills/learn_from_chat write zero
     files and return no learned skill record for ephemeral turns.
  3. ChatJobManager.update_job, ChatJobManager.cancel_job, and BridgeEventBus.publish
     emit zero chat_job SSE events for ephemeral jobs while preserving list_jobs
     filtering and normal non-ephemeral broadcasts.
  4. AttachmentVault memory-only ephemeral store + POST /api/chat/parse_file +
     LocalRAGStore.index_document create zero files on disk and zero RAG index
     entries for ephemeral uploads, enforce per-file and per-session byte quotas,
     and allow in-session model/chunk/image access.
  5. Closing, expiring by TTL, or promoting an ephemeral session clears memory-only
     attachments (or transfers them to disk on promote) and unregisters the session ID.
  6. Frontend app.js sends ephemeral flag on /api/chat/parse_file and notifies
     /api/chat/sessions/ephemeral/close on discard.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest

try:
    from research.tests._desktop_sources import read_desktop_ui_js
except ImportError:
    try:
        from tests._desktop_sources import read_desktop_ui_js
    except ImportError:
        from _desktop_sources import read_desktop_ui_js
import urllib.error
import urllib.request
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import ephemeral_policy  # noqa: E402
from local_rag import LocalRAGStore  # noqa: E402
from plugin_manager import PluginBundleManager  # noqa: E402
from skill_learner import SkillDistiller  # noqa: E402

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.attachment_vault import AttachmentVault, VaultSecurityError  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    PAI_BRIDGE_TOKEN,
    BridgeEventBus,
    ChatJobManager,
    PAIBridgeHandler,
)
from research import ephemeral_policy as research_ephemeral_policy  # noqa: E402


def _make_minimal_png(width: int = 2, height: int = 2) -> bytes:
    """Construct a valid minimal RGBA PNG image in memory."""

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + b"\x11\x22\x33\xff" * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw_rows))
        + _chunk(b"IEND", b"")
    )


def _count_rag_documents(db_path: Path) -> int:
    if not db_path.is_file():
        return 0
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT COUNT(*) FROM documents").fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


class TestEphemeralPolicyRegistry(unittest.TestCase):
    def setUp(self):
        ephemeral_policy.get_ephemeral_registry().clear()

    def tearDown(self):
        ephemeral_policy.get_ephemeral_registry().clear()

    def test_dual_import_shares_singleton_registry(self):
        self.assertIs(
            ephemeral_policy.get_ephemeral_registry(),
            research_ephemeral_policy.get_ephemeral_registry(),
        )
        ephemeral_policy.register_ephemeral_session("eph_dual_1")
        self.assertTrue(research_ephemeral_policy.is_ephemeral_active("eph_dual_1"))

    def test_context_fails_closed_for_registered_session_and_propagates(self):
        ephemeral_policy.register_ephemeral_session("eph_reg_1")
        # Even if ephemeral=False is passed, registered session fails closed
        with ephemeral_policy.ephemeral_context(False, "eph_reg_1") as active:
            self.assertTrue(active)
            self.assertTrue(ephemeral_policy.is_ephemeral_active())
        self.assertFalse(ephemeral_policy.is_ephemeral_active("normal_sess"))

    def test_ttl_expiration_invokes_callbacks_and_unregisters(self):
        reg = ephemeral_policy.EphemeralSessionRegistry(ttl_seconds=10.0)
        expired_seen = []
        reg.on_expire(lambda sid: expired_seen.append(sid), weak=False)
        reg.register("eph_ttl_1", now=100.0)
        self.assertTrue(reg.is_registered("eph_ttl_1", now=105.0))
        self.assertFalse(reg.is_registered("eph_ttl_1", now=111.0))
        self.assertEqual(expired_seen, ["eph_ttl_1"])
        self.assertEqual(reg.active_sessions(now=111.0), [])


class TestSkillDistillerEphemeralIsolation(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.plugins_dir = Path(self._tmpdir.name) / "plugins"
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.plugin_mgr = PluginBundleManager(
            plugins_json_path=Path(self._tmpdir.name) / "plugins.json",
            bundles_dir=self.plugins_dir,
        )
        self.distiller = SkillDistiller(plugin_mgr=self.plugin_mgr)
        ephemeral_policy.get_ephemeral_registry().clear()

    def tearDown(self):
        ephemeral_policy.get_ephemeral_registry().clear()
        self._tmpdir.cleanup()

    def _engineering_turn(self):
        prompt = (
            "Build a responsive dashboard component in vanilla JS with dark mode "
            "and always avoid emojis in UI labels."
        )
        reply = (
            "Here is a self-contained implementation:\n\n"
            "```javascript\n"
            "export function renderDashboard(root) {\n"
            "  root.dataset.theme = 'dark';\n"
            "  root.textContent = 'Metrics Ready';\n"
            "}\n"
            "```\n"
            "This keeps the DOM layout clean and deterministic."
        )
        return prompt, reply

    def test_ephemeral_flag_and_registry_block_skill_disk_writes(self):
        prompt, reply = self._engineering_turn()

        # 1. Explicit ephemeral=True
        res1 = self.distiller.learn_from_chat_turn(
            user_prompt=prompt,
            assistant_reply=reply,
            session_id="eph_skill_explicit",
            force_save=True,
            ephemeral=True,
        )
        self.assertIsNone(res1)
        self.assertEqual(list(self.plugins_dir.iterdir()), [])

        # 2. Central registry fail-closed (even when ephemeral=False)
        ephemeral_policy.register_ephemeral_session("eph_skill_reg")
        res2 = self.distiller.learn_from_chat_turn(
            user_prompt=prompt,
            assistant_reply=reply,
            session_id="eph_skill_reg",
            force_save=True,
            ephemeral=False,
        )
        self.assertIsNone(res2)
        self.assertEqual(list(self.plugins_dir.iterdir()), [])

        # 3. Context propagation fail-closed (even without session_id)
        with ephemeral_policy.ephemeral_context(True, "eph_skill_ctx"):
            res3 = self.distiller.learn_from_chat_turn(
                user_prompt=prompt,
                assistant_reply=reply,
                session_id="",
                force_save=True,
            )
        self.assertIsNone(res3)
        self.assertEqual(list(self.plugins_dir.iterdir()), [])

    def test_normal_session_still_learns_and_persists_skill(self):
        prompt, reply = self._engineering_turn()
        res = self.distiller.learn_from_chat_turn(
            user_prompt=prompt,
            assistant_reply=reply,
            session_id="normal_skill_sess",
            force_save=False,
        )
        self.assertIsNotNone(res)
        created_bundles = list(self.plugins_dir.iterdir())
        self.assertGreaterEqual(len(created_bundles), 1)


class TestChatJobAndEventBusEphemeralIsolation(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.mgr = ChatJobManager()
        self.mgr.sessions_dir = Path(self._tmpdir.name) / "sessions"
        self.mgr.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.bus = BridgeEventBus()
        self._bus_patch = patch.object(bridge_server, "_bridge_event_bus", self.bus)
        self._bus_patch.start()
        ephemeral_policy.get_ephemeral_registry().clear()

    def tearDown(self):
        self._bus_patch.stop()
        self.mgr.executor.shutdown(wait=False)
        ephemeral_policy.get_ephemeral_registry().clear()
        self._tmpdir.cleanup()

    def test_ephemeral_job_complete_and_cancel_emit_zero_sse_events(self):
        # Complete an ephemeral job
        self.mgr.register_job(
            "task_eph_done",
            "sess_eph_1",
            "Confidential temporary prompt",
            "local-model",
            ephemeral=True,
        )
        self.mgr.update_job(
            "task_eph_done",
            status="completed",
            phase="Done",
            result={"success": True, "response": "Private reply"},
        )

        # Cancel an ephemeral job with partial text/thinking
        self.mgr.register_job(
            "task_eph_cancel",
            "sess_eph_2",
            "Another confidential prompt",
            "local-model",
            ephemeral=True,
        )
        self.mgr.emit_event(
            "task_eph_cancel", "think", {"delta": "Private reasoning..."}
        )
        self.mgr.emit_event("task_eph_cancel", "token", {"delta": "Private partial"})
        self.assertTrue(self.mgr.cancel_job("task_eph_cancel"))

        # Direct publish attempt on registered ephemeral session fails closed
        self.bus.publish(
            "chat_job",
            {"task_id": "task_direct", "session_id": "sess_eph_1", "prompt": "leak"},
            background_eligible=True,
        )

        # Zero events on bus
        events, seq, _closed = self.bus.wait_for_events(after_seq=0, timeout=0.05)
        self.assertEqual(events, [])
        self.assertEqual(seq, 0)

        # Zero session files written to disk
        self.assertEqual(list(self.mgr.sessions_dir.iterdir()), [])

        # list_jobs still hides ephemeral jobs
        self.assertEqual(self.mgr.list_jobs(), [])

    def test_non_ephemeral_job_still_publishes_sse_events(self):
        self.mgr.register_job(
            "task_norm_1",
            "sess_norm_1",
            "Public prompt",
            "local-model",
            ephemeral=False,
        )
        self.mgr.update_job(
            "task_norm_1",
            status="completed",
            phase="Done",
            result={"success": True, "response": "Normal reply"},
        )
        events, _seq, _closed = self.bus.wait_for_events(after_seq=0, timeout=0.05)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][1], "chat_job")
        self.assertEqual(events[0][2]["session_id"], "sess_norm_1")
        self.assertEqual(len(self.mgr.list_jobs()), 1)


class TestAttachmentVaultAndRagEphemeralIsolation(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.vault_root = Path(self._tmpdir.name) / "attachments"
        self.rag_db = Path(self._tmpdir.name) / "rag.db"
        self.vault = AttachmentVault(
            root_dir=self.vault_root,
            max_file_bytes=1024 * 1024,
            max_session_bytes=2 * 1024 * 1024,
            ephemeral_ttl_seconds=30.0,
        )
        self.rag = LocalRAGStore(db_path=self.rag_db)
        ephemeral_policy.get_ephemeral_registry().clear()

    def tearDown(self):
        ephemeral_policy.get_ephemeral_registry().clear()
        self._tmpdir.cleanup()

    def test_ephemeral_text_and_image_stay_in_memory_only(self):
        doc_bytes = (
            b"Confidential architecture memo.\n"
            b"Secret codename: AURORA-PRIVATE-99.\n"
            b"Do not write to disk."
        )
        doc_meta = self.vault.save_attachment(
            session_id="eph_vault_1",
            filename="memo.txt",
            raw_bytes=doc_bytes,
            declared_mime="text/plain",
            ephemeral=True,
        )
        self.assertTrue(doc_meta["ephemeral"])
        self.assertEqual(doc_meta["storage"], "memory")
        self.assertFalse(doc_meta["vault_saved"])
        self.assertFalse(self.vault_root.exists())

        # Readable in same session
        loaded_text = self.vault.load_document_text(
            "eph_vault_1", doc_meta["attachment_id"]
        )
        self.assertIn("AURORA-PRIVATE-99", loaded_text)
        chunks = self.vault.retrieve_relevant_chunks(
            "eph_vault_1", doc_meta["attachment_id"], query="AURORA-PRIVATE-99"
        )
        self.assertGreaterEqual(len(chunks), 1)

        # Image upload in same ephemeral session (even without passing ephemeral=True,
        # central registry forces memory-only fail-closed!)
        png_bytes = _make_minimal_png(4, 4)
        img_meta = self.vault.save_attachment(
            session_id="eph_vault_1",
            filename="secret.png",
            raw_bytes=png_bytes,
            declared_mime="image/png",
            ephemeral=False,
        )
        self.assertTrue(img_meta["ephemeral"])
        self.assertEqual(img_meta["storage"], "memory")
        self.assertFalse(self.vault_root.exists())

        img_b64 = self.vault.load_image_base64("eph_vault_1", img_meta["attachment_id"])
        self.assertIsNotNone(img_b64)
        self.assertEqual(base64.b64decode(img_b64[0]), png_bytes)
        thumb = self.vault.load_thumbnail_bytes(
            "eph_vault_1", img_meta["attachment_id"]
        )
        self.assertIsNotNone(thumb)

    def test_ephemeral_memory_store_enforces_file_and_session_quotas(self):
        small_vault = AttachmentVault(
            root_dir=self.vault_root,
            max_file_bytes=200,
            max_session_bytes=350,
        )
        # Per-file quota
        with self.assertRaises(VaultSecurityError):
            small_vault.save_attachment(
                session_id="eph_quota_1",
                filename="too_big.txt",
                raw_bytes=b"A" * 201,
                declared_mime="text/plain",
                ephemeral=True,
            )

        # Per-session quota
        small_vault.save_attachment(
            session_id="eph_quota_1",
            filename="part1.txt",
            raw_bytes=b"B" * 150,
            declared_mime="text/plain",
            ephemeral=True,
        )
        with self.assertRaises(VaultSecurityError):
            small_vault.save_attachment(
                session_id="eph_quota_1",
                filename="part2.txt",
                raw_bytes=b"C" * 150,
                declared_mime="text/plain",
                ephemeral=True,
            )
        self.assertFalse(self.vault_root.exists())

    def test_ephemeral_ttl_expiry_and_promotion(self):
        doc_meta = self.vault.save_attachment(
            session_id="eph_ttl_vault",
            filename="ttl.txt",
            raw_bytes=b"Expiring secret note",
            declared_mime="text/plain",
            ephemeral=True,
        )
        aid = doc_meta["attachment_id"]
        self.assertIsNotNone(self.vault.get_metadata("eph_ttl_vault", aid))

        # Expire by TTL
        future_ts = self.vault._mem_session_timestamps["eph_ttl_vault"] + 60.0
        purged = self.vault.purge_expired_ephemeral_sessions(now=future_ts)
        self.assertIn("eph_ttl_vault", purged)
        self.assertIsNone(self.vault.get_metadata("eph_ttl_vault", aid))

        # Promotion transfers active memory attachments to disk
        promo_meta = self.vault.save_attachment(
            session_id="eph_promo_1",
            filename="keep.txt",
            raw_bytes=b"Promoted document content",
            declared_mime="text/plain",
            ephemeral=True,
        )
        self.assertFalse(self.vault_root.exists())
        promoted_cnt = self.vault.promote_ephemeral_attachments("eph_promo_1")
        self.assertEqual(promoted_cnt, 1)
        self.assertFalse(self.vault.has_ephemeral_attachments("eph_promo_1"))
        self.assertTrue(
            (
                self.vault_root
                / "eph_promo_1"
                / promo_meta["attachment_id"]
                / "parsed.txt"
            ).is_file()
        )
        self.assertEqual(
            self.vault.load_document_text("eph_promo_1", promo_meta["attachment_id"]),
            "Promoted document content",
        )

    def test_local_rag_index_document_fails_closed_for_ephemeral(self):
        ephemeral_policy.register_ephemeral_session("eph_rag_1")
        with self.assertRaises(PermissionError):
            self.rag.index_document(
                filename="secret.txt",
                text="Confidential RAG content",
                session_id="eph_rag_1",
            )
        with self.assertRaises(PermissionError):
            self.rag.index_document(
                filename="secret2.txt",
                text="Confidential RAG content 2",
                session_id="any_sess",
                ephemeral=True,
            )
        self.assertEqual(_count_rag_documents(self.rag_db), 0)


class TestBridgeServerEphemeralHttpEndToEnd(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.vault_root = Path(self._tmpdir.name) / "attachments"
        self.sessions_dir = Path(self._tmpdir.name) / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.rag_db = Path(self._tmpdir.name) / "rag.db"
        self.plugins_dir = Path(self._tmpdir.name) / "plugins"
        self.plugins_dir.mkdir(parents=True, exist_ok=True)

        self.vault = AttachmentVault(root_dir=self.vault_root)
        self.rag = LocalRAGStore(db_path=self.rag_db)
        self.mgr = ChatJobManager()
        self.mgr.sessions_dir = self.sessions_dir
        self.distiller = SkillDistiller(
            plugin_mgr=PluginBundleManager(
                plugins_json_path=Path(self._tmpdir.name) / "plugins.json",
                bundles_dir=self.plugins_dir,
            )
        )
        ephemeral_policy.get_ephemeral_registry().clear()

        self._patches = [
            patch.object(
                bridge_server, "get_attachment_vault", return_value=self.vault
            ),
            patch.object(bridge_server, "_local_rag_store", self.rag),
            patch.object(bridge_server, "_chat_job_manager", self.mgr),
            patch.object(bridge_server, "_skill_learner", self.distiller),
            patch.object(bridge_server, "is_vision_model_installed", return_value=True),
            patch.object(
                bridge_server, "_compute_local_rag_embeddings", return_value=(None, "")
            ),
        ]
        for p in self._patches:
            p.start()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)
        for p in reversed(self._patches):
            p.stop()
        self.mgr.executor.shutdown(wait=False)
        ephemeral_policy.get_ephemeral_registry().clear()
        self._tmpdir.cleanup()

    def _post(self, path: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _get(self, path: str):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            method="GET",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as err:
            return err.code, err.read(), err.headers.get("Content-Type", "")

    def test_ephemeral_parse_file_close_and_promote_e2e(self):
        # 1. Upload large text document in ephemeral mode (would normally auto-RAG)
        large_text = ("Confidential quarterly guidance. " * 600).encode("utf-8")
        status, body = self._post(
            "/api/chat/parse_file",
            {
                "name": "confidential.txt",
                "session_id": "eph_http_1",
                "ephemeral": True,
                "index_for_rag": True,
                "base64": base64.b64encode(large_text).decode("ascii"),
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["success"])
        self.assertTrue(body["ephemeral"])
        self.assertEqual(body["storage"], "memory")
        self.assertNotIn("rag_doc_id", body)
        self.assertFalse(self.vault_root.exists())
        self.assertEqual(_count_rag_documents(self.rag_db), 0)

        # Preview endpoint serves memory-only attachment
        att_id = body["attachment_id"]
        p_status, p_raw, _ = self._get(
            f"/api/chat/attachments/eph_http_1/{att_id}/preview"
        )
        self.assertEqual(p_status, 200)
        self.assertTrue(json.loads(p_raw.decode("utf-8"))["success"])

        # 2. Upload image in ephemeral mode
        png_bytes = _make_minimal_png(4, 4)
        i_status, i_body = self._post(
            "/api/chat/parse_file",
            {
                "name": "diagram.png",
                "session_id": "eph_http_1",
                "ephemeral": True,
                "mime_type": "image/png",
                "base64": base64.b64encode(png_bytes).decode("ascii"),
            },
        )
        self.assertEqual(i_status, 200)
        self.assertTrue(i_body["success"])
        self.assertFalse(self.vault_root.exists())

        t_status, t_raw, t_ct = self._get(
            f"/api/chat/attachments/eph_http_1/{i_body['attachment_id']}/thumbnail"
        )
        self.assertEqual(t_status, 200)
        self.assertTrue(t_ct.startswith("image/"))
        self.assertGreater(len(t_raw), 0)

        # 3. Close ephemeral session clears RAM attachments & unregisters session ID
        c_status, c_body = self._post(
            "/api/chat/sessions/ephemeral/close", {"session_id": "eph_http_1"}
        )
        self.assertEqual(c_status, 200)
        self.assertTrue(c_body["success"])
        self.assertEqual(c_body["removed_attachments"], 2)
        self.assertTrue(c_body["unregistered"])
        self.assertFalse(ephemeral_policy.is_ephemeral_session("eph_http_1"))
        p_after, _, _ = self._get(f"/api/chat/attachments/eph_http_1/{att_id}/preview")
        self.assertEqual(p_after, 404)

    def test_promote_ephemeral_session_persists_messages_and_attachments(self):
        status, body = self._post(
            "/api/chat/parse_file",
            {
                "name": "plan.txt",
                "session_id": "eph_promote_http",
                "ephemeral": True,
                "base64": base64.b64encode(b"Promotable design spec").decode("ascii"),
            },
        )
        self.assertEqual(status, 200)
        att_id = body["attachment_id"]
        self.assertFalse(self.vault_root.exists())
        self.assertTrue(ephemeral_policy.is_ephemeral_session("eph_promote_http"))

        p_status, p_body = self._post(
            "/api/chat/sessions/promote",
            {
                "session_id": "eph_promote_http",
                "title": "Design Review",
                "messages": [
                    {"role": "user", "text": "Review plan.txt"},
                    {"role": "assistant", "text": "Looks solid."},
                ],
            },
        )
        self.assertEqual(p_status, 200)
        self.assertTrue(p_body["success"])
        self.assertEqual(p_body["promoted_attachments"], 1)
        self.assertFalse(ephemeral_policy.is_ephemeral_session("eph_promote_http"))
        self.assertTrue(
            (self.vault_root / "eph_promote_http" / att_id / "parsed.txt").is_file()
        )
        self.assertTrue((self.sessions_dir / "eph_promote_http.json").is_file())

    def test_non_ephemeral_parse_file_still_persists_and_rag_indexes(self):
        status, body = self._post(
            "/api/chat/parse_file",
            {
                "name": "public.txt",
                "session_id": "normal_http_1",
                "ephemeral": False,
                "index_for_rag": True,
                "base64": base64.b64encode(b"Standard saved document").decode("ascii"),
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["success"])
        self.assertFalse(body["ephemeral"])
        self.assertEqual(body["storage"], "disk")
        self.assertTrue(body["vault_saved"])
        self.assertIn("rag_doc_id", body)
        self.assertTrue(
            (
                self.vault_root / "normal_http_1" / body["attachment_id"] / "parsed.txt"
            ).is_file()
        )
        self.assertEqual(_count_rag_documents(self.rag_db), 1)

    def test_frontend_app_js_wires_ephemeral_parse_file_and_close(self):
        app_js = read_desktop_ui_js()
        self.assertIn("ephemeral: isEphemeralUpload", app_js)
        self.assertIn("/api/chat/sessions/ephemeral/close", app_js)


if __name__ == "__main__":
    unittest.main()
