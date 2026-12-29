"""Tests for POST /api/chat/attach_url endpoint (air-gap, SSRF, vault persistence, auto-RAG)."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
RESEARCH_DIR = ROOT / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.attachment_vault import AttachmentVault  # noqa: E402
from research import ephemeral_policy  # noqa: E402

APP_JS = ROOT / "desktop" / "ui" / "modules" / "chat" / "followups.js"


class TestChatAttachUrlEndpoint(unittest.TestCase):
    """End-to-end loopback HTTP tests for POST /api/chat/attach_url."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._orig_token = bridge_server.PAI_BRIDGE_TOKEN
        cls._token = "test-attach-url-token-0123456789abcdef"
        bridge_server.PAI_BRIDGE_TOKEN = cls._token
        cls._server = bridge_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._server.shutdown()
        cls._server.server_close()
        cls._thread.join(timeout=3.0)
        bridge_server.PAI_BRIDGE_TOKEN = cls._orig_token

    def _post_json(
        self, path: str, payload: dict, *, include_token: bool = True
    ) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        try:
            headers = {
                "Content-Type": "application/json",
                "Host": f"127.0.0.1:{self._port}",
            }
            if include_token:
                headers["X-PAI-Token"] = self._token
            conn.request("POST", path, body=json.dumps(payload), headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(raw)
            except Exception:
                data = {"raw": raw}
            return resp.status, data
        finally:
            conn.close()

    def test_route_registered_as_workspace_free(self) -> None:
        policy = bridge_server.BRIDGE_API_WORKSPACE_POLICIES.get(
            ("POST", "/api/chat/attach_url")
        )
        self.assertIsNotNone(policy)
        self.assertEqual(policy.mode, "workspace_free")

    def test_unauthenticated_request_rejected_403(self) -> None:
        status, _ = self._post_json(
            "/api/chat/attach_url",
            {"url": "https://example.com"},
            include_token=False,
        )
        self.assertEqual(status, 403)

    def test_offline_airgap_fails_closed_403(self) -> None:
        with (
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=False),
            mock.patch.object(
                bridge_server,
                "fetch_url_text",
                side_effect=AssertionError("fetch_url_text must not run offline"),
            ),
        ):
            status, data = self._post_json(
                "/api/chat/attach_url",
                {"url": "https://example.com/docs", "session_id": "sess_offline"},
            )
        self.assertEqual(status, 403)
        self.assertFalse(data.get("success"))
        self.assertEqual(data.get("code"), "INTERNET_DISABLED")
        self.assertIn("Internet access is disabled", data.get("error", ""))

    def test_invalid_or_empty_urls_rejected_400(self) -> None:
        with mock.patch.object(bridge_server, "is_internet_enabled", return_value=True):
            for bad_url in (
                "",
                "   ",
                "file:///etc/passwd",
                "javascript:alert(1)",
                "ftp://example.com",
            ):
                status, data = self._post_json(
                    "/api/chat/attach_url",
                    {"url": bad_url, "session_id": "sess_bad"},
                )
                self.assertEqual(
                    status, 400, f"Expected 400 for {bad_url!r}, got {status}: {data}"
                )
                self.assertFalse(data.get("success"))
                self.assertEqual(data.get("code"), "INVALID_URL")

    def test_private_and_loopback_urls_rejected_ssrf(self) -> None:
        """Negative control: real fetch_url_text + _guarded_urlopen(..., allow_private=False) blocks SSRF."""
        import research.internet_service as inet_mod

        with (
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch.object(inet_mod, "is_internet_enabled", return_value=True),
            mock.patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "1"}, clear=False),
        ):
            for ssrf_url in (
                "http://127.0.0.1:8080/secret",
                "http://169.254.169.254/latest/meta-data/",
                "http://10.0.0.1/internal",
            ):
                status, data = self._post_json(
                    "/api/chat/attach_url",
                    {"url": ssrf_url, "session_id": "sess_ssrf"},
                )
                self.assertIn(
                    status,
                    (400, 403),
                    f"Expected 400/403 for {ssrf_url}, got {status}: {data}",
                )
                self.assertFalse(data.get("success"))
                self.assertEqual(data.get("code"), "URL_POLICY_REJECTED")
                self.assertNotIn("Traceback", data.get("error", ""))

    def test_valid_public_url_saved_to_vault_and_normalizes_www(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            vault = AttachmentVault(root_dir=Path(tmpdir) / "vault")
            sample_text = "Python http.client provides persistent HTTPSConnection pooling and timeout controls."
            with (
                mock.patch.object(
                    bridge_server, "is_internet_enabled", return_value=True
                ),
                mock.patch.object(
                    bridge_server,
                    "fetch_url_text",
                    return_value=(True, sample_text),
                ) as mock_fetch,
                mock.patch.object(
                    bridge_server, "get_attachment_vault", return_value=vault
                ),
                mock.patch.object(
                    bridge_server, "get_rag_char_budget", return_value=50000
                ),
            ):
                status, data = self._post_json(
                    "/api/chat/attach_url",
                    {"url": "www.example.com/docs/http", "session_id": "sess_ok"},
                )

            self.assertEqual(status, 200, data)
            self.assertTrue(data.get("success"))
            self.assertEqual(data.get("url"), "https://www.example.com/docs/http")
            self.assertEqual(data.get("display_name"), "www.example.com/docs/http")
            self.assertEqual(data.get("source"), "url")
            self.assertTrue(data.get("vault_saved"))
            self.assertGreater(int(data.get("token_estimate") or 0), 0)
            self.assertIn(data.get("fit_mode"), ("inline", "auto_chunk"))
            mock_fetch.assert_called_once_with(
                "https://www.example.com/docs/http",
                max_chars=256 * 1024,
                timeout=8.0,
            )
            saved_text = vault.load_document_text(
                data["session_id"], data["attachment_id"]
            )
            self.assertIn(sample_text, saved_text or "")

    def test_large_webpage_triggers_auto_rag_indexing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            vault = AttachmentVault(root_dir=Path(tmpdir) / "vault")
            large_text = "Detailed API specification section. " * 200
            fake_rag_store = mock.MagicMock()
            fake_rag_store.index_document.return_value = {
                "id": "rag-doc-url-1",
                "chunk_count": 4,
                "retrieval_mode": "keyword",
                "embedding_model": "",
            }
            with (
                mock.patch.object(
                    bridge_server, "is_internet_enabled", return_value=True
                ),
                mock.patch.object(
                    bridge_server,
                    "fetch_url_text",
                    return_value=(True, large_text),
                ),
                mock.patch.object(
                    bridge_server, "get_attachment_vault", return_value=vault
                ),
                mock.patch.object(
                    bridge_server, "get_rag_char_budget", return_value=500
                ),
                mock.patch.object(bridge_server, "_local_rag_store", fake_rag_store),
            ):
                status, data = self._post_json(
                    "/api/chat/attach_url",
                    {
                        "url": "https://docs.python.org/3/library/http.client.html",
                        "session_id": "sess_rag",
                    },
                )

            self.assertEqual(status, 200, data)
            self.assertTrue(data.get("success"))
            self.assertTrue(data.get("auto_rag"))
            self.assertEqual(data.get("rag_doc_id"), "rag-doc-url-1")
            self.assertGreaterEqual(int(data.get("chunk_count") or 0), 4)
            self.assertTrue(data.get("vault_saved"))
            self.assertFalse(data.get("ephemeral"))
            self.assertEqual(data.get("storage"), "disk")
            fake_rag_store.index_document.assert_called_once()

    def test_ephemeral_unregistered_session_writes_zero_disk_files(self) -> None:
        """Negative control: ephemeral URL attach on an unregistered session must not touch disk."""
        sid = "sess_eph_unreg_url_1"
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                vault_dir = Path(tmpdir) / "vault"
                vault = AttachmentVault(root_dir=vault_dir)
                sample_text = "Confidential temporary webpage snippet."
                with (
                    mock.patch.object(
                        bridge_server, "is_internet_enabled", return_value=True
                    ),
                    mock.patch.object(
                        bridge_server,
                        "fetch_url_text",
                        return_value=(True, sample_text),
                    ),
                    mock.patch.object(
                        bridge_server, "get_attachment_vault", return_value=vault
                    ),
                    mock.patch.object(
                        bridge_server, "get_rag_char_budget", return_value=50000
                    ),
                ):
                    status, data = self._post_json(
                        "/api/chat/attach_url",
                        {
                            "url": "https://example.com/private-note",
                            "session_id": sid,
                            "ephemeral": True,
                        },
                    )

                self.assertEqual(status, 200, data)
                self.assertTrue(data.get("success"))
                self.assertFalse(data.get("vault_saved"))
                self.assertTrue(data.get("ephemeral"))
                self.assertEqual(data.get("storage"), "memory")
                self.assertTrue(ephemeral_policy.is_ephemeral_active(sid))
                disk_entries = list(vault_dir.rglob("*")) if vault_dir.exists() else []
                self.assertEqual(
                    disk_entries,
                    [],
                    f"Expected zero files written to vault dir, found: {disk_entries}",
                )
                mem_text = vault.load_document_text(
                    data["session_id"], data["attachment_id"]
                )
                self.assertIn(sample_text, mem_text or "")
        finally:
            ephemeral_policy.unregister_ephemeral_session(sid)

    def test_ephemeral_large_webpage_skips_auto_rag_for_unregistered_session(
        self,
    ) -> None:
        """Negative control: large webpage in unregistered ephemeral session skips SQLite RAG and disk."""
        sid = "sess_eph_unreg_large_1"
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                vault_dir = Path(tmpdir) / "vault"
                vault = AttachmentVault(root_dir=vault_dir)
                large_text = "Temporary large article content. " * 200
                fake_rag_store = mock.MagicMock()
                with (
                    mock.patch.object(
                        bridge_server, "is_internet_enabled", return_value=True
                    ),
                    mock.patch.object(
                        bridge_server,
                        "fetch_url_text",
                        return_value=(True, large_text),
                    ),
                    mock.patch.object(
                        bridge_server, "get_attachment_vault", return_value=vault
                    ),
                    mock.patch.object(
                        bridge_server, "get_rag_char_budget", return_value=500
                    ),
                    mock.patch.object(
                        bridge_server, "_local_rag_store", fake_rag_store
                    ),
                ):
                    status, data = self._post_json(
                        "/api/chat/attach_url",
                        {
                            "url": "https://example.com/long-article",
                            "session_id": sid,
                            "ephemeral": True,
                        },
                    )

                self.assertEqual(status, 200, data)
                self.assertTrue(data.get("success"))
                self.assertFalse(data.get("vault_saved"))
                self.assertTrue(data.get("ephemeral"))
                self.assertEqual(data.get("storage"), "memory")
                self.assertFalse(data.get("auto_rag"))
                self.assertNotIn("rag_doc_id", data)
                fake_rag_store.index_document.assert_not_called()
                disk_entries = list(vault_dir.rglob("*")) if vault_dir.exists() else []
                self.assertEqual(disk_entries, [])
        finally:
            ephemeral_policy.unregister_ephemeral_session(sid)

    def test_ephemeral_large_webpage_skips_auto_rag_for_preregistered_session(
        self,
    ) -> None:
        """Negative control: pre-registered ephemeral session stays isolated even when ephemeral flag is omitted."""
        sid = "sess_eph_prereg_large_1"
        ephemeral_policy.register_ephemeral_session(sid)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                vault_dir = Path(tmpdir) / "vault"
                vault = AttachmentVault(root_dir=vault_dir)
                large_text = "Pre-registered temporary session webpage text. " * 200
                fake_rag_store = mock.MagicMock()
                with (
                    mock.patch.object(
                        bridge_server, "is_internet_enabled", return_value=True
                    ),
                    mock.patch.object(
                        bridge_server,
                        "fetch_url_text",
                        return_value=(True, large_text),
                    ),
                    mock.patch.object(
                        bridge_server, "get_attachment_vault", return_value=vault
                    ),
                    mock.patch.object(
                        bridge_server, "get_rag_char_budget", return_value=500
                    ),
                    mock.patch.object(
                        bridge_server, "_local_rag_store", fake_rag_store
                    ),
                ):
                    status, data = self._post_json(
                        "/api/chat/attach_url",
                        {
                            "url": "https://example.com/prereg-article",
                            "session_id": sid,
                        },
                    )

                self.assertEqual(status, 200, data)
                self.assertTrue(data.get("success"))
                self.assertFalse(data.get("vault_saved"))
                self.assertTrue(data.get("ephemeral"))
                self.assertEqual(data.get("storage"), "memory")
                self.assertFalse(data.get("auto_rag"))
                self.assertNotIn("rag_doc_id", data)
                fake_rag_store.index_document.assert_not_called()
                disk_entries = list(vault_dir.rglob("*")) if vault_dir.exists() else []
                self.assertEqual(disk_entries, [])
        finally:
            ephemeral_policy.unregister_ephemeral_session(sid)

    def test_frontend_attach_url_propagates_ephemeral_flag(self) -> None:
        """Verify attachUrlToChat sends ephemeral=true for temporary sessions and false for normal sessions."""
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const appJs = fs
  .readFileSync(process.argv[2], 'utf8')
  .replace(/^export\s+(?=(?:async\s+)?function\b|class\b|const\b|let\b|var\b)/gm, '');
const startIdx = appJs.indexOf('function normalizeContextUrl(');
const endIdx = appJs.indexOf('function setupContextAutocomplete(');
assert(startIdx !== -1 && endIdx > startIdx, 'Could not locate attachUrlToChat slice');
const slice = appJs.slice(startIdx, endIdx);

const fetchCalls = [];
let tempSessions = new Set(['temp_sess_1']);

const sandbox = {
  console,
  Date,
  Math,
  Set,
  AbortController,
  API_BASE: 'http://127.0.0.1:8765',
  MAX_ATTACHMENTS_PER_MESSAGE: 8,
  pendingAttachmentSeq: 0,
  pendingAttachmentParses: [],
  currentChatAttachments: [],
  attachmentInspectorCollapsed: true,
  serverContextWindow: 16384,
  activeSessionId: 'temp_sess_1',
  activeModel: 'llama3.2',
  isTemporarySession: (sid) => tempSessions.has(sid),
  formatBytes: (n) => `${n} B`,
  formatTokenCount: (n) => String(n),
  getActiveModelContextWindow: () => 16384,
  renderChatAttachmentsTray: () => {},
  syncAttachmentSendGuardState: () => {},
  savePinnedChatAttachments: () => {},
  showToast: () => {},
  fetch: async (url, opts) => {
    const parsed = JSON.parse(opts.body);
    fetchCalls.push({ url, body: parsed });
    return {
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        attachment_id: `att-${fetchCalls.length}`,
        session_id: parsed.session_id,
        display_name: 'example.com/page',
        url: parsed.url,
        type: 'txt',
        mime_type: 'text/plain',
        size: 120,
        char_count: 120,
        token_estimate: 30,
        vault_saved: !parsed.ephemeral,
        ephemeral: Boolean(parsed.ephemeral),
        storage: parsed.ephemeral ? 'memory' : 'disk',
      }),
    };
  },
};
vm.createContext(sandbox);
vm.runInContext(slice, sandbox);

(async () => {
  const okTemp = await sandbox.attachUrlToChat('https://example.com/temp-page');
  assert.strictEqual(okTemp, true);
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].url, 'http://127.0.0.1:8765/api/chat/attach_url');
  assert.strictEqual(fetchCalls[0].body.session_id, 'temp_sess_1');
  assert.strictEqual(fetchCalls[0].body.ephemeral, true);

  sandbox.activeSessionId = 'normal_sess_1';
  const okNormal = await sandbox.attachUrlToChat('https://example.com/normal-page');
  assert.strictEqual(okNormal, true);
  assert.strictEqual(fetchCalls.length, 2);
  assert.strictEqual(fetchCalls[1].body.session_id, 'normal_sess_1');
  assert.strictEqual(fetchCalls[1].body.ephemeral, false);

  console.log(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-", str(APP_JS)],
            input=script,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node VM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(data.get("ok"))


if __name__ == "__main__":
    unittest.main()
