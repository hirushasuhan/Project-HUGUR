"""Comprehensive negative-control test suite for complete offline air-gap enforcement.

Verifies:
1. Cloud AI functions (query_cloud_ai, generate_image_cloud, run_model_fusion,
   test_provider_connection) immediately fail closed when PAI_INTERNET_ENABLED=0.
2. Web knowledge functions (search_web, fetch_live_weather, geocode_location,
   get_live_grounding_context, fetch_url_text) immediately fail closed when PAI_INTERNET_ENABLED=0.
3. Fact checking engine returns empty claims immediately when PAI_INTERNET_ENABLED=0.
4. Bridge server settings toggle disables fact-checking and switches cloud models to local
   models when internet is toggled off.
5. Factcheck enable requests are rejected with HTTP 400 while offline.
6. /api/factcheck and update checks/downloads fail closed without network calls while offline.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from research.cloud_ai import (
    generate_image_cloud,
    query_cloud_ai,
    run_model_fusion,
    test_provider_connection,
)
from research.fact_checker import verify_text_claims
from research.graphql_agent import (
    GraphQLClient,
    execute_graphql_tool,
    introspect_graphql_tool,
)
from research.internet_service import (
    fetch_live_weather,
    fetch_url_text,
    geocode_location,
    get_live_grounding_context,
    is_internet_enabled,
    search_duckduckgo_lite,
    search_openalex_works,
    search_web,
    search_wikidata_entities,
    set_internet_enabled,
)
from net_guard import (
    GuardedRedirect,
    OfflineModeRejected,
    UrlRejected,
    guarded_urlopen,
    validate_url,
)
from outbound_policy import OutboundPolicy
import main as research_main
import desktop.bridge_server as bridge_server
from desktop.bridge_server import (
    PAIBridgeHandler,
    PAI_BRIDGE_TOKEN,
    _run_cowork_step_llm,
    _update_manager,
    get_current_model,
    set_current_model,
)


class TestOfflineAirGapDirect(unittest.TestCase):
    """Direct negative-control unit tests for all network-bound research modules."""

    def setUp(self):
        self._orig_env = os.environ.get("PAI_INTERNET_ENABLED")
        set_internet_enabled(False)

    def tearDown(self):
        if self._orig_env is not None:
            os.environ["PAI_INTERNET_ENABLED"] = self._orig_env
        else:
            set_internet_enabled(True)

    def test_internet_enabled_flag_reflects_disabled_state(self):
        self.assertFalse(is_internet_enabled())

    def test_query_cloud_ai_fails_closed_when_offline(self):
        ok, res = query_cloud_ai("What is the capital of France?", model="gemini-2.0-flash")
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", res)

    def test_generate_image_cloud_fails_closed_when_offline(self):
        ok, res, fpath, fname = generate_image_cloud("A blue ocean wave", model="imagen-3.0-generate-002")
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", res)
        self.assertIsNone(fpath)
        self.assertIsNone(fname)

    def test_run_model_fusion_fails_closed_when_offline(self):
        ok, res = run_model_fusion("Explain quantum physics")
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", res)

    def test_test_provider_connection_fails_closed_when_offline(self):
        ok, msg, latency = test_provider_connection("gemini")
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", msg)
        self.assertEqual(latency, 0.0)

    def test_search_web_fails_closed_when_offline(self):
        ok, msg, results = search_web("Latest technology news")
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", msg)
        self.assertEqual(results, [])

    def test_fetch_live_weather_fails_closed_when_offline(self):
        ok, msg, data = fetch_live_weather("Colombo")
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", msg)
        self.assertEqual(data, {})

    def test_geocode_location_fails_closed_when_offline(self):
        res = geocode_location("Tokyo")
        self.assertIsNone(res)

    def test_get_live_grounding_context_fails_closed_when_offline(self):
        has_ground, ctx, cites = get_live_grounding_context("Who won the 2024 election?")
        self.assertFalse(has_ground)
        self.assertEqual(ctx, "")
        self.assertEqual(cites, [])

    def test_fetch_url_text_fails_closed_when_offline(self):
        ok, msg = fetch_url_text("https://example.com/article")
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", msg)

    def test_verify_text_claims_returns_empty_when_offline(self):
        claims = verify_text_claims("The earth revolves around the sun in 365 days.")
        self.assertEqual(claims, [])

    def test_net_guard_validate_url_and_guarded_urlopen_block_offline_without_dns(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not be called offline")) as mock_dns, \
             patch("urllib.request.urlopen", side_effect=AssertionError("urlopen must not be called offline")) as mock_open:
            with self.assertRaises(OfflineModeRejected) as ctx1:
                validate_url("https://example.com/resource")
            self.assertIsInstance(ctx1.exception, UrlRejected)

            with self.assertRaises(OfflineModeRejected):
                validate_url("https://93.184.216.34/resource")

            with self.assertRaises(OfflineModeRejected):
                guarded_urlopen("https://example.com/resource")

            handler = GuardedRedirect(allow_private=False)
            req = urllib.request.Request("https://example.com/start")
            with self.assertRaises(OfflineModeRejected):
                handler.redirect_request(req, None, 302, "Found", {}, "https://other.example/next")

            mock_dns.assert_not_called()
            mock_open.assert_not_called()

    def test_net_guard_allows_explicit_loopback_offline_without_dns(self):
        class _DummyResp:
            def read(self, n=-1):
                return b'{"response":"local-ok"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not be called offline")) as mock_dns:
            _, ips_v4 = validate_url("http://127.0.0.1:11434/api/generate", allow_loopback=True)
            self.assertEqual(ips_v4, ["127.0.0.1"])

            _, ips_v6 = validate_url("http://[::1]:11434/api/generate", allow_loopback=True)
            self.assertEqual(ips_v6, ["::1"])

            _, ips_lh = validate_url("http://localhost:11434/api/generate", allow_loopback=True)
            self.assertEqual(ips_lh, ["127.0.0.1"])

            # Non-loopback URLs still fail closed even when allow_loopback=True
            with self.assertRaises(OfflineModeRejected):
                validate_url("https://example.com/api", allow_loopback=True)
            with self.assertRaises(UrlRejected):
                validate_url("http://169.254.169.254/latest/meta-data/", allow_loopback=True)

            with patch("urllib.request.urlopen", return_value=_DummyResp()) as mock_open:
                with guarded_urlopen("http://127.0.0.1:11434/api/generate", allow_loopback=True) as resp:
                    self.assertIn(b"local-ok", resp.read())
                mock_open.assert_called_once()

            mock_dns.assert_not_called()

    def test_graphql_client_and_tools_fail_closed_offline_without_network(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not be called offline")) as mock_dns, \
             patch("urllib.request.urlopen", side_effect=AssertionError("urlopen must not be called offline")) as mock_open:
            r_exec = GraphQLClient("https://api.example.com/graphql").execute("{ viewer { id } }")
            r_tool = json.loads(execute_graphql_tool("{ viewer { id } }", endpoint="https://api.example.com/graphql"))
            r_intro = introspect_graphql_tool(endpoint="https://api.example.com/graphql")

            mock_dns.assert_not_called()
            mock_open.assert_not_called()

        self.assertIn("URL rejected by outbound policy", r_exec["errors"][0]["message"])
        self.assertIn("Internet access is disabled", r_exec["errors"][0]["message"])
        self.assertIn("URL rejected by outbound policy", r_tool["errors"][0]["message"])
        self.assertIn("Internet access is disabled", r_tool["errors"][0]["message"])
        self.assertIn("Internet access is disabled", r_intro)

    def test_direct_search_helpers_return_empty_offline_without_network(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not be called offline")) as mock_dns, \
             patch("urllib.request.urlopen", side_effect=AssertionError("urlopen must not be called offline")) as mock_open:
            self.assertEqual(search_duckduckgo_lite("Python 3.12"), [])
            self.assertEqual(search_wikidata_entities("Python"), [])
            self.assertEqual(search_openalex_works("quantum computing"), [])
            mock_dns.assert_not_called()
            mock_open.assert_not_called()

    def test_outbound_policy_and_main_cli_block_offline_without_flag(self):
        pol = OutboundPolicy(offline=False)
        with self.assertRaises(OfflineModeRejected) as ctx:
            pol.check("https://en.wikipedia.org/api/rest_v1/page/summary/Rust", purpose="test")
        self.assertIn("offline mode", str(ctx.exception))
        self.assertEqual(len(pol.log), 1)
        self.assertFalse(pol.log[0].allowed)

        import contextlib
        import io

        buf = io.StringIO()
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not be called offline")) as mock_dns, \
             patch("urllib.request.urlopen", side_effect=AssertionError("urlopen must not be called offline")) as mock_open, \
             contextlib.redirect_stdout(buf):
            rc = research_main.main(["--ask", "Summarize Rust", "--topic", "Rust", "--json"])
            mock_dns.assert_not_called()
            mock_open.assert_not_called()

        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload.get("status"), "DEGRADED")
        self.assertIn("offline mode: all network access is disabled", payload.get("ingestion_note", ""))


class TestBridgeServerOfflineAirGap(unittest.TestCase):
    """End-to-end HTTP tests against local bridge server verifying offline enforcement."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._orig_env = os.environ.get("PAI_INTERNET_ENABLED")
        self._orig_model = get_current_model()
        set_internet_enabled(True)

    def tearDown(self):
        if self._orig_env is not None:
            os.environ["PAI_INTERNET_ENABLED"] = self._orig_env
        else:
            set_internet_enabled(True)
        set_current_model(self._orig_model)

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={
                "Content-Type": "application/json",
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _get(self, path: str) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_toggle_internet_off_disables_factcheck_and_switches_cloud_model(self):
        set_current_model("gemini-2.0-flash")
        status, body = self._post("/api/settings/toggle", {"feature": "internet", "value": False})
        self.assertEqual(status, 200)
        self.assertTrue(body.get("success"))
        self.assertFalse(body.get("internet_enabled"))
        self.assertFalse(body.get("factcheck_enabled"))
        self.assertTrue(body.get("switched_to_local"))
        self.assertNotEqual(body.get("active_model"), "gemini-2.0-flash")

    def test_factcheck_enable_rejected_when_offline(self):
        set_internet_enabled(False)
        status, body = self._post("/api/settings/toggle", {"feature": "factcheck", "value": True})
        self.assertEqual(status, 400)
        self.assertFalse(body.get("success"))
        self.assertIn("disabled", body.get("error", "").lower())

    def test_factcheck_route_fails_closed_when_offline(self):
        set_internet_enabled(False)
        status, body = self._post("/api/factcheck", {"text": "Water boils at 100 degrees Celsius."})
        self.assertEqual(status, 200)
        self.assertFalse(body.get("success"))
        self.assertEqual(body.get("claims"), [])
        self.assertIn("requires internet access", body.get("error", ""))

    def test_update_manager_offline_airgap(self):
        set_internet_enabled(False)
        check_res = _update_manager.check_for_updates()
        self.assertFalse(check_res.get("success"))
        self.assertTrue(check_res.get("offline"))
        self.assertIn("disabled", check_res.get("error", "").lower())

        dl_res = _update_manager.start_download(download_url="https://example.com/file.zip")
        self.assertFalse(dl_res.get("success"))
        self.assertEqual(dl_res.get("status"), "error")
        self.assertIn("disabled", dl_res.get("error", "").lower())

    def test_cloud_test_connection_route_offline(self):
        set_internet_enabled(False)
        status, body = self._post("/api/cloud/test_connection", {"provider": "gemini"})
        self.assertEqual(status, 200)
        self.assertFalse(body.get("success"))
        self.assertIn("disabled", body.get("message", "").lower())

    def test_search_api_route_offline(self):
        set_internet_enabled(False)
        status, body = self._get("/api/search?q=Python+programming")
        self.assertEqual(status, 200)
        self.assertFalse(body.get("success"))
        self.assertEqual(body.get("results"), [])
        self.assertIn("disabled", body.get("message", "").lower())

    def test_weather_api_route_offline(self):
        set_internet_enabled(False)
        status, body = self._get("/api/weather?city=London")
        self.assertEqual(status, 200)
        self.assertFalse(body.get("success"))
        self.assertEqual(body.get("data"), {})
        self.assertIn("disabled", body.get("message", "").lower())

    def test_image_generate_api_route_offline(self):
        set_internet_enabled(False)
        status, body = self._post("/api/image/generate", {"prompt": "A sunset on a lake"})
        self.assertEqual(status, 400)
        self.assertFalse(body.get("success"))
        self.assertIn("disabled", body.get("error", "").lower())

    def test_models_pull_ollama_branch_fails_closed_offline_via_sse(self):
        set_internet_enabled(False)
        req = urllib.request.Request(
            f"{self.base_url}/api/models/pull",
            data=json.dumps({"model": "llama3.2:3b"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
            },
        )
        orig_urlopen = urllib.request.urlopen
        ollama_calls = []

        def _guard_urlopen(r, *args, **kwargs):
            u = r.full_url if isinstance(r, urllib.request.Request) else str(r)
            if "11434" in u:
                ollama_calls.append(u)
                raise AssertionError(f"Offline pull must not contact Ollama: {u}")
            return orig_urlopen(r, *args, **kwargs)

        with patch.object(bridge_server, "ensure_ollama_server", side_effect=AssertionError("Must not start Ollama offline")) as mock_ensure, \
             patch("urllib.request.urlopen", side_effect=_guard_urlopen):
            with orig_urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                raw = resp.read().decode("utf-8")

        mock_ensure.assert_not_called()
        self.assertEqual(ollama_calls, [])
        self.assertIn("data:", raw)
        events = [
            json.loads(line[len("data:"):].strip())
            for line in raw.splitlines()
            if line.startswith("data:")
        ]
        self.assertTrue(any(ev.get("status") == "error" and "disabled" in ev.get("error", "").lower() for ev in events), raw)

    def test_cowork_step_llm_rechecks_internet_live_on_mid_request_toggle(self):
        set_internet_enabled(True)

        def _local_fails_and_toggles_offline(*args, **kwargs):
            set_internet_enabled(False)
            return False, ""

        with patch.object(bridge_server, "_can_route_model_via_cloud", return_value=True), \
             patch.object(bridge_server, "query_cloud_ai", return_value=(False, "temporary error")), \
             patch.object(bridge_server, "get_all_installed_local_models", return_value=([{"name": "llama3.2:3b", "model_type": "text"}], "ok")), \
             patch.object(bridge_server, "_execute_local_ollama_query", side_effect=_local_fails_and_toggles_offline), \
             patch.object(bridge_server, "has_usable_cloud_keys", return_value=True), \
             patch.object(bridge_server, "_call_cloud_chat_with_fallback", create=True) as mock_fallback:
            ok, reply = _run_cowork_step_llm("plan step", "sys", num_ctx=2048, max_tokens=128, target_model="gemini-2.0-flash")

        self.assertFalse(ok)
        self.assertEqual(reply, "")
        mock_fallback.assert_not_called()

    def test_humanizer_llm_rechecks_internet_live_on_mid_request_toggle(self):
        set_internet_enabled(True)
        handler = object.__new__(PAIBridgeHandler)

        def _local_fails_and_toggles_offline(*args, **kwargs):
            set_internet_enabled(False)
            return False, ""

        with patch.object(bridge_server, "get_current_model", return_value="gemini-2.0-flash"), \
             patch.object(bridge_server, "_can_route_model_via_cloud", return_value=True), \
             patch.object(bridge_server, "query_cloud_ai", return_value=(False, "temporary error")), \
             patch.object(handler, "_pick_humanizer_local_model", return_value=("llama3.2:3b", True)), \
             patch.object(bridge_server, "_execute_local_ollama_query", side_effect=_local_fails_and_toggles_offline), \
             patch.object(bridge_server, "has_usable_cloud_keys", return_value=True), \
             patch.object(bridge_server, "_call_cloud_chat_with_fallback", create=True) as mock_fallback:
            ok, reply = handler._run_humanizer_llm("sys", "rewrite this text")

        self.assertFalse(ok)
        self.assertEqual(reply, "")
        mock_fallback.assert_not_called()


class TestDesktopLocalFirstDefaultsAndPersistence(unittest.TestCase):
    """Verify fail-closed desktop startup defaults, atomic persistence, and UI privacy controls."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        import tempfile
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_config_dir = os.environ.get("PAI_CONFIG_DIR")
        self._orig_internet_env = os.environ.get("PAI_INTERNET_ENABLED")
        self._orig_factcheck = bridge_server.is_factcheck_enabled()
        self._orig_model = get_current_model()
        os.environ["PAI_CONFIG_DIR"] = self._tmpdir.name

    def tearDown(self):
        if self._orig_config_dir is not None:
            os.environ["PAI_CONFIG_DIR"] = self._orig_config_dir
        else:
            os.environ.pop("PAI_CONFIG_DIR", None)
        if self._orig_internet_env is not None:
            os.environ["PAI_INTERNET_ENABLED"] = self._orig_internet_env
        else:
            os.environ.pop("PAI_INTERNET_ENABLED", None)
        bridge_server.set_factcheck_enabled(self._orig_factcheck)
        set_current_model(self._orig_model)
        self._tmpdir.cleanup()

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={
                "Content-Type": "application/json",
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _get(self, path: str) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            headers={"X-PAI-Token": PAI_BRIDGE_TOKEN},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_fresh_startup_fails_closed_when_env_and_config_absent(self):
        os.environ.pop("PAI_INTERNET_ENABLED", None)
        bridge_server.set_factcheck_enabled(True)
        internet_on, factcheck_on = bridge_server.init_desktop_privacy_state()
        self.assertFalse(internet_on)
        self.assertFalse(factcheck_on)
        status, body = self._get("/api/status")
        self.assertEqual(status, 200)
        self.assertFalse(body.get("internet_enabled"))
        self.assertFalse(body.get("factcheck_enabled"))

    def test_explicit_env_override_takes_precedence_on_startup(self):
        os.environ["PAI_INTERNET_ENABLED"] = "1"
        internet_on, factcheck_on = bridge_server.init_desktop_privacy_state()
        self.assertTrue(internet_on)
        self.assertFalse(factcheck_on)

        os.environ["PAI_INTERNET_ENABLED"] = "0"
        internet_on, factcheck_on = bridge_server.init_desktop_privacy_state()
        self.assertFalse(internet_on)
        self.assertFalse(factcheck_on)

    def test_settings_toggle_persists_atomically_and_survives_restart(self):
        os.environ.pop("PAI_INTERNET_ENABLED", None)
        cfg_path = bridge_server.get_pai_config_path()
        cfg_path.write_text(json.dumps({"models_path": "/tmp/example-models"}), encoding="utf-8")

        bridge_server.init_desktop_privacy_state()
        # Enable internet then factcheck
        with patch("os.replace", wraps=os.replace) as mock_replace:
            st1, b1 = self._post("/api/settings/toggle", {"feature": "internet", "value": True})
            self.assertEqual(st1, 200)
            self.assertTrue(b1.get("internet_enabled"))
            self.assertGreaterEqual(mock_replace.call_count, 1)

        st2, b2 = self._post("/api/settings/toggle", {"feature": "factcheck", "value": True})
        self.assertEqual(st2, 200)
        self.assertTrue(b2.get("factcheck_enabled"))

        # Disable factcheck while online and verify restart preserves online=True, factcheck=False
        st3, b3 = self._post("/api/settings/toggle", {"feature": "factcheck", "value": False})
        self.assertEqual(st3, 200)
        self.assertFalse(b3.get("factcheck_enabled"))

        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(saved.get("models_path"), "/tmp/example-models")
        self.assertTrue(saved.get("internet_enabled"))
        self.assertFalse(saved.get("factcheck_enabled"))

        # Simulate bridge restart with no env override
        os.environ.pop("PAI_INTERNET_ENABLED", None)
        bridge_server.set_factcheck_enabled(True)
        internet_on, factcheck_on = bridge_server.init_desktop_privacy_state()
        self.assertTrue(internet_on)
        self.assertFalse(factcheck_on)
        st_status, body_status = self._get("/api/status")
        self.assertEqual(st_status, 200)
        self.assertTrue(body_status.get("internet_enabled"))
        self.assertFalse(body_status.get("factcheck_enabled"))

        # Toggle internet off -> writes both false and survives restart
        st4, b4 = self._post("/api/settings/toggle", {"feature": "internet", "value": False})
        self.assertEqual(st4, 200)
        self.assertFalse(b4.get("internet_enabled"))
        self.assertFalse(b4.get("factcheck_enabled"))

        os.environ.pop("PAI_INTERNET_ENABLED", None)
        bridge_server.set_factcheck_enabled(True)
        internet_on, factcheck_on = bridge_server.init_desktop_privacy_state()
        self.assertFalse(internet_on)
        self.assertFalse(factcheck_on)

    def test_skills_toggle_persists_privacy_preferences(self):
        os.environ.pop("PAI_INTERNET_ENABLED", None)
        bridge_server.init_desktop_privacy_state()

        st1, b1 = self._post("/api/skills/toggle", {"skill": "internet", "enabled": True})
        self.assertEqual(st1, 200)
        self.assertTrue(b1.get("success"))

        st2, b2 = self._post("/api/skills/toggle", {"skill": "factcheck", "enabled": True})
        self.assertEqual(st2, 200)
        self.assertTrue(b2.get("success"))

        saved = json.loads(bridge_server.get_pai_config_path().read_text(encoding="utf-8"))
        self.assertTrue(saved.get("internet_enabled"))
        self.assertTrue(saved.get("factcheck_enabled"))

        st3, b3 = self._post("/api/skills/toggle", {"skill": "internet", "enabled": False})
        self.assertEqual(st3, 200)
        self.assertTrue(b3.get("success"))

        saved_off = json.loads(bridge_server.get_pai_config_path().read_text(encoding="utf-8"))
        self.assertFalse(saved_off.get("internet_enabled"))
        self.assertFalse(saved_off.get("factcheck_enabled"))

    def test_ui_local_first_markup_and_consent_controls(self):
        ui_dir = REPO_ROOT / "desktop" / "ui"
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

        # Toggles ship unchecked by default
        self.assertIn('<input type="checkbox" id="toggle-internet" />', index_html)
        self.assertIn('<input type="checkbox" id="toggle-factcheck" />', index_html)
        self.assertNotIn('id="toggle-internet" checked', index_html)
        self.assertNotIn('id="toggle-factcheck" checked', index_html)

        # Blocking offline modal removed; opt-in online consent modal and composer bar present
        self.assertNotIn('id="offline-confirm-modal"', index_html)
        self.assertIn('id="online-consent-modal"', index_html)
        self.assertIn('Stay Offline', index_html)
        self.assertIn('Wikipedia, DuckDuckGo, Wikidata, OpenAlex, and arXiv', index_html)
        self.assertIn('id="composer-privacy-bar"', index_html)
        self.assertIn('Local-Only · Prompts stay on device', index_html)

        # Conflicting localStorage factcheck drift removed; composer states present
        self.assertNotIn("pai_factcheck_enabled", app_js)
        self.assertIn("Online · Prompts sent to web APIs", app_js)
        self.assertIn("Online + Fact-Check · Prompts and replies sent to web APIs", app_js)


if __name__ == "__main__":
    unittest.main()
