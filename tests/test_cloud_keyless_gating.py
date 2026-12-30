"""Unit and integration tests for keyless cloud model gating and custom model deletion errors.

Covers:
1. POST /api/models/switch rejects keyless non-zero-key cloud provider models
   with HTTP 400, success=False, needs_api_key=True, provider, and error,
   without mutating the active model.
2. POST /api/models/switch continues to allow zero-key public providers,
   dual-listed models with a zero-key provider, cloud models once a key is
   saved, local Ollama/GGUF tags, and virtual routing presets.
3. POST /api/cloud/delete_model returns explicit error messages and non-2xx
   status codes when model_name is empty or not found, and succeeds when
   deleting a configured custom model.
"""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

from desktop import bridge_server
from research import cloud_ai


class TestCloudKeylessModelGating(unittest.TestCase):
    """Backend gating for POST /api/models/switch and POST /api/cloud/delete_model."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_env = os.environ.copy()
        os.environ["PAI_CONFIG_DIR"] = self._tmpdir.name
        # Ensure ambient provider API key env vars do not pollute tests
        for meta in cloud_ai.CLOUD_PROVIDERS.values():
            env_var = meta.get("env_var")
            if env_var:
                os.environ.pop(env_var, None)
        os.environ.pop("GOOGLE_API_KEY", None)

        self._orig_token = bridge_server.PAI_BRIDGE_TOKEN
        self._orig_hugur_token = bridge_server.HUGUR_BRIDGE_TOKEN
        self.token = "test-cloud-keyless-gating-token-42"
        bridge_server.PAI_BRIDGE_TOKEN = self.token
        bridge_server.HUGUR_BRIDGE_TOKEN = self.token

        # Reset active model to a known local baseline
        bridge_server.set_current_model("llama3.2:3b")

        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5.0)
        bridge_server.PAI_BRIDGE_TOKEN = self._orig_token
        bridge_server.HUGUR_BRIDGE_TOKEN = self._orig_hugur_token
        os.environ.clear()
        os.environ.update(self._orig_env)
        self._tmpdir.cleanup()

    def _post(self, path: str, body: dict) -> tuple[int, dict]:
        raw_body = json.dumps(body).encode("utf-8")
        headers = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": f"http://127.0.0.1:{self.port}",
            "X-PAI-Token": self.token,
            "Content-Type": "application/json",
            "Content-Length": str(len(raw_body)),
        }
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", path, body=raw_body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_switch_rejects_keyless_cloud_provider_model_and_preserves_active_model(
        self,
    ) -> None:
        status, data = self._post(
            "/api/models/switch",
            {"model": "llama-3.3-70b-versatile", "preload": False},
        )
        self.assertEqual(status, 400)
        self.assertFalse(data.get("success"))
        self.assertTrue(data.get("needs_api_key"))
        self.assertEqual(data.get("provider"), "groq")
        self.assertIn("Groq", data.get("error", ""))
        self.assertIn("llama-3.3-70b-versatile", data.get("error", ""))
        # Active model must remain unchanged
        self.assertEqual(bridge_server.get_current_model(), "llama3.2:3b")

    def test_switch_allows_cloud_model_after_adding_provider_key(self) -> None:
        synthetic_key = "".join(["test_", "groq_", "pool_", "key_0001"])
        add_status, add_data = self._post(
            "/api/cloud/add_key",
            {"provider": "groq", "key": synthetic_key},
        )
        self.assertEqual(add_status, 200)
        self.assertTrue(add_data.get("success"))

        status, data = self._post(
            "/api/models/switch",
            {"model": "llama-3.3-70b-versatile", "preload": False},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("success"))
        self.assertEqual(data.get("active_model"), "llama-3.3-70b-versatile")
        self.assertEqual(bridge_server.get_current_model(), "llama-3.3-70b-versatile")

    def test_switch_allows_zero_key_provider_and_dual_listed_zero_key_model(
        self,
    ) -> None:
        zero_key_prov = None
        zero_key_model = None
        for pid, meta in cloud_ai.CLOUD_PROVIDERS.items():
            if meta.get("zero_key") and meta.get("models"):
                zero_key_prov = pid
                zero_key_model = meta["models"][0]
                break
        self.assertIsNotNone(zero_key_prov, "Expected at least one zero-key provider")
        assert zero_key_model is not None

        status, data = self._post(
            "/api/models/switch",
            {"model": zero_key_model, "preload": False},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data.get("success"))
        self.assertEqual(data.get("active_model"), zero_key_model)

        # Dual-listed model (openrouter non-zero-key + kilo zero-key) remains activatable
        dual_status, dual_data = self._post(
            "/api/models/switch",
            {"model": "nvidia/nemotron-3-super-120b-a12b:free", "preload": False},
        )
        self.assertEqual(dual_status, 200)
        self.assertTrue(dual_data.get("success"))

    def test_switch_allows_local_ollama_gguf_and_virtual_models(self) -> None:
        for model_name in (
            "auto",
            "auto:fast",
            "auto:smart",
            "fusion",
            "qwen2.5-coder:7b",
            "my-local-model.gguf",
        ):
            with self.subTest(model=model_name):
                status, data = self._post(
                    "/api/models/switch",
                    {"model": model_name, "preload": False},
                )
                self.assertEqual(status, 200)
                self.assertTrue(data.get("success"))
                self.assertEqual(data.get("active_model"), model_name)

    def test_delete_custom_model_returns_error_string_on_failure_and_succeeds_when_present(
        self,
    ) -> None:
        # 1. Negative control: empty model_name
        st_empty, body_empty = self._post("/api/cloud/delete_model", {"model_name": ""})
        self.assertEqual(st_empty, 400)
        self.assertFalse(body_empty.get("success"))
        self.assertTrue(body_empty.get("error"))

        # 2. Negative control: non-existent model
        st_missing, body_missing = self._post(
            "/api/cloud/delete_model", {"model_name": "nonexistent-custom-model"}
        )
        self.assertEqual(st_missing, 404)
        self.assertFalse(body_missing.get("success"))
        self.assertIn("nonexistent-custom-model", body_missing.get("error", ""))

        # 3. Positive control: create and delete a custom model
        synthetic_custom_key = "".join(["test_", "custom_", "endpoint_", "key_99"])
        cloud_ai.add_configured_model(
            "my-custom-endpoint",
            "http://127.0.0.1:11434/v1/chat/completions",
            synthetic_custom_key,
            "chat",
            "custom",
        )
        st_ok, body_ok = self._post(
            "/api/cloud/delete_model", {"model_name": "my-custom-endpoint"}
        )
        self.assertEqual(st_ok, 200)
        self.assertTrue(body_ok.get("success"))
        self.assertEqual(body_ok.get("model_name"), "my-custom-endpoint")


if __name__ == "__main__":
    unittest.main()
