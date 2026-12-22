"""Tests for inline /models discovery, expanded local loopback allowlist, and custom port trust."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import _bootstrap  # noqa: F401
import cloud_ai
from net_guard import UrlRejected


class _FakeHTTPResponse:
    def __init__(self, payload: bytes, content_type: str = "application/json"):
        self._buf = io.BytesIO(payload)
        self.headers = {"Content-Type": content_type}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestCloudModelDiscoveryAndLoopbackAllowlist(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._cfg_path = Path(self._tmp.name) / "cloud_ai.json"
        self._p_cfg = patch.object(
            cloud_ai, "get_cloud_credentials_path", return_value=self._cfg_path
        )
        self._p_cfg.start()
        cloud_ai._invalidate_cloud_config_cache()
        self._orig_internet = os.environ.get("PAI_INTERNET_ENABLED")
        self._orig_hport = os.environ.get("HUGUR_BRIDGE_PORT")
        self._orig_pport = os.environ.get("PAI_BRIDGE_PORT")

    def tearDown(self) -> None:
        self._p_cfg.stop()
        cloud_ai._invalidate_cloud_config_cache()
        self._tmp.cleanup()
        for key, val in (
            ("PAI_INTERNET_ENABLED", self._orig_internet),
            ("HUGUR_BRIDGE_PORT", self._orig_hport),
            ("PAI_BRIDGE_PORT", self._orig_pport),
        ):
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def test_standard_local_ports_allowed_offline_and_online(self) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        expected = (11434, 3001, 1234, 1337, 8000, 8080, 10000)
        self.assertEqual(cloud_ai.DEFAULT_VETTED_LOOPBACK_PORTS, expected)
        for port in expected:
            url = f"http://127.0.0.1:{port}/v1"
            self.assertTrue(cloud_ai._is_vetted_loopback_candidate(url))
            self.assertTrue(cloud_ai._is_vetted_loopback_url(url))
            self.assertEqual(cloud_ai._validate_cloud_endpoint_url(url), url)

    def test_bridge_port_and_privileged_ports_always_denied(self) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "1"
        os.environ.pop("HUGUR_BRIDGE_PORT", None)
        os.environ.pop("PAI_BRIDGE_PORT", None)

        # Default bridge port 8765 and privileged ports (< 1024) must be rejected even with trust_loopback_port=True
        for port in (8765, 80, 443, 22, 0):
            forbid, reason = cloud_ai.is_forbidden_loopback_port(port)
            self.assertTrue(forbid, f"Port {port} should be forbidden")
            self.assertTrue(reason)
            with self.assertRaises(UrlRejected):
                cloud_ai.add_trusted_loopback_port(port)

        res_bridge = cloud_ai.discover_provider_models(
            "http://127.0.0.1:8765/v1", trust_loopback_port=True
        )
        self.assertFalse(res_bridge["success"])
        self.assertEqual(res_bridge.get("code"), "forbidden_port")
        self.assertIn("bridge", res_bridge["error"].lower())

        # Custom HUGUR_BRIDGE_PORT override is also dynamically blocked
        os.environ["HUGUR_BRIDGE_PORT"] = "9123"
        res_custom_bridge = cloud_ai.discover_provider_models(
            "http://127.0.0.1:9123/v1", trust_loopback_port=True
        )
        self.assertFalse(res_custom_bridge["success"])
        self.assertEqual(res_custom_bridge.get("code"), "forbidden_port")

        with self.assertRaises(UrlRejected):
            cloud_ai._validate_cloud_endpoint_url(
                "http://127.0.0.1:9123/v1", trust_loopback_port=True
            )

    def test_discover_provider_models_openai_and_gemini_parsing(self) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        openai_body = json.dumps(
            {
                "object": "list",
                "data": [
                    {"id": "qwen2.5-coder-32b-instruct"},
                    {"id": "llama-3.3-70b-instruct"},
                    {"id": "deepseek-r1-distill-qwen-14b"},
                    {"id": "qwen2.5-coder-32b-instruct"},
                ],
            }
        ).encode("utf-8")

        with patch.object(
            cloud_ai, "_guarded_urlopen", return_value=_FakeHTTPResponse(openai_body)
        ) as mock_open:
            res = cloud_ai.discover_provider_models(
                "http://127.0.0.1:1234/v1/chat/completions"
            )
            self.assertTrue(res["success"], res)
            self.assertEqual(
                res["models"],
                [
                    "deepseek-r1-distill-qwen-14b",
                    "llama-3.3-70b-instruct",
                    "qwen2.5-coder-32b-instruct",
                ],
            )
            self.assertEqual(res["count"], 3)
            self.assertEqual(res["models_url"], "http://127.0.0.1:1234/v1/models")
            req_arg, kwargs = mock_open.call_args[0][0], mock_open.call_args[1]
            self.assertEqual(req_arg.full_url, "http://127.0.0.1:1234/v1/models")
            self.assertEqual(kwargs.get("timeout"), 12.0)
            self.assertFalse(kwargs.get("redirect_allow_private"))
            self.assertTrue(kwargs.get("allow_loopback"))
            self.assertIn(1234, kwargs.get("allowed_loopback_ports"))

        # Gemini format: models[].name with models/ prefix stripped
        os.environ["PAI_INTERNET_ENABLED"] = "1"
        gemini_body = json.dumps(
            {
                "models": [
                    {"name": "models/gemini-2.5-flash"},
                    {"name": "models/gemini-2.0-flash"},
                ]
            }
        ).encode("utf-8")
        with (
            patch.object(
                cloud_ai,
                "_validate_cloud_endpoint_url",
                return_value="https://generativelanguage.googleapis.com/v1beta/models",
            ),
            patch.object(
                cloud_ai,
                "_guarded_urlopen",
                return_value=_FakeHTTPResponse(gemini_body),
            ),
        ):
            res_g = cloud_ai.discover_provider_models(
                "https://generativelanguage.googleapis.com/v1beta",
                api_key="".join(["AIza", "test-key-0001"]),
            )
            self.assertTrue(res_g["success"], res_g)
            self.assertEqual(res_g["models"], ["gemini-2.0-flash", "gemini-2.5-flash"])

    def test_custom_loopback_port_requires_trust_then_persists(self) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        custom_url = "http://127.0.0.1:9090/v1"

        # Without explicit trust, discovery prompts for trust
        res_untrusted = cloud_ai.discover_provider_models(custom_url)
        self.assertFalse(res_untrusted["success"])
        self.assertTrue(res_untrusted.get("needs_loopback_trust"))
        self.assertEqual(res_untrusted.get("loopback_port"), 9090)

        # With explicit trust, port is persisted in cloud_ai.json and discovery succeeds
        body = json.dumps({"data": [{"id": "local-custom-model"}]}).encode("utf-8")
        with patch.object(
            cloud_ai, "_guarded_urlopen", return_value=_FakeHTTPResponse(body)
        ):
            res_trusted = cloud_ai.discover_provider_models(
                custom_url, trust_loopback_port=True
            )
            self.assertTrue(res_trusted["success"], res_trusted)
            self.assertEqual(res_trusted["models"], ["local-custom-model"])
            self.assertEqual(res_trusted.get("trusted_port"), 9090)

        # Persisted across reloads, validation, and model saving
        cloud_ai._invalidate_cloud_config_cache()
        self.assertIn(9090, cloud_ai.get_trusted_loopback_ports())
        self.assertIn(9090, cloud_ai.get_allowed_loopback_ports())
        self.assertTrue(cloud_ai._is_vetted_loopback_url(custom_url))

        saved = cloud_ai.add_configured_model(
            "local-custom-model", custom_url, "zero-key-open", "chat", "custom"
        )
        self.assertEqual(saved["model_name"], "local-custom-model")

    def test_discover_models_unsupported_404_graceful_notice(self) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        err_404 = urllib.error.HTTPError(
            "http://127.0.0.1:8080/v1/models", 404, "Not Found", {}, None
        )
        with patch.object(cloud_ai, "_guarded_urlopen", side_effect=err_404):
            res = cloud_ai.discover_provider_models("http://127.0.0.1:8080/v1")
            self.assertFalse(res["success"])
            self.assertTrue(res.get("unsupported"))
            self.assertIn("manually", res["error"].lower())

    def test_test_provider_connection_empty_model_probes_models_endpoint(self) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        models_body = json.dumps({"data": [{"id": "llama-3.2"}]}).encode("utf-8")
        with patch.object(
            cloud_ai, "_guarded_urlopen", return_value=_FakeHTTPResponse(models_body)
        ) as mock_open:
            ok, msg, _lat = cloud_ai.test_provider_connection(
                provider="custom",
                provider_url="http://127.0.0.1:8000/v1",
                model_name="",
                model_type="chat",
            )
            self.assertTrue(ok, msg)
            self.assertIn("models reachable", msg.lower())
            req_arg = mock_open.call_args[0][0]
            self.assertEqual(req_arg.full_url, "http://127.0.0.1:8000/v1/models")
            self.assertEqual(req_arg.get_method(), "GET")


class TestBridgeCloudDiscoveryEndpoints(unittest.TestCase):
    """Verify bridge_server policy registration and HTTP handlers for cloud model discovery."""

    def test_bridge_policy_and_handlers(self) -> None:
        import sys

        repo_root = str(Path(__file__).resolve().parents[2])
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from desktop import bridge_server

        self.assertIn(
            ("POST", "/api/cloud/discover_models"),
            bridge_server.BRIDGE_API_WORKSPACE_POLICIES,
        )

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "cloud_ai.json"
            with (
                patch.object(
                    cloud_ai, "get_cloud_credentials_path", return_value=cfg_path
                ),
                patch.dict(os.environ, {"PAI_INTERNET_ENABLED": "0"}),
            ):
                cloud_ai._invalidate_cloud_config_cache()
                try:
                    # Test keyless save on LM Studio (:1234)
                    saved = cloud_ai.add_configured_model(
                        "qwen2.5-coder",
                        "http://127.0.0.1:1234/v1",
                        "zero-key-open",
                        "chat",
                        "custom",
                    )
                    self.assertEqual(saved["provider_url"], "http://127.0.0.1:1234/v1")

                    # Verify bridge_server exposes lazy proxy for discover_provider_models
                    disc_res = bridge_server.discover_provider_models(
                        provider_url="http://127.0.0.1:8765/v1",
                        trust_loopback_port=True,
                    )
                    self.assertFalse(disc_res["success"])
                    self.assertEqual(disc_res.get("code"), "forbidden_port")

                    # Verify oversized (> 1 MiB) /models payload is rejected cleanly
                    oversized = (
                        b'{"data":[{"id":"' + (b"a" * (1024 * 1024 + 64)) + b'"}]}'
                    )
                    with patch.object(
                        cloud_ai,
                        "_guarded_urlopen",
                        return_value=_FakeHTTPResponse(oversized),
                    ):
                        res_big = cloud_ai.discover_provider_models(
                            "http://127.0.0.1:1234/v1"
                        )
                        self.assertFalse(res_big["success"])
                        self.assertIn("1 MiB", res_big["error"])
                finally:
                    cloud_ai._invalidate_cloud_config_cache()


if __name__ == "__main__":
    unittest.main()
