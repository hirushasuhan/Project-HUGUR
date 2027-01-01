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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import (  # noqa: E402
    PAI_BRIDGE_TOKEN,
    PAIBridgeHandler,
    _run_cowork_step_llm,
    _update_manager,
    get_current_model,
    set_current_model,
)
from research import main as research_main  # noqa: E402
from research import (  # noqa: E402
    pai_setup,
    terminal_executor,
)
from research.cloud_ai import (  # noqa: E402
    generate_image_cloud,
    query_cloud_ai,
    run_model_fusion,
    test_provider_connection,
)
from research.fact_checker import verify_text_claims  # noqa: E402
from research.graphql_agent import (  # noqa: E402
    GraphQLClient,
    execute_graphql_tool,
    introspect_graphql_tool,
)
from research.internet_service import (  # noqa: E402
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
from research.net_guard import (  # noqa: E402
    GuardedRedirect,
    OfflineModeRejected,
    UrlRejected,
    guarded_urlopen,
    validate_url,
)
from research.outbound_policy import OutboundPolicy  # noqa: E402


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
        ok, res = query_cloud_ai(
            "What is the capital of France?", model="gemini-2.0-flash"
        )
        self.assertFalse(ok)
        self.assertIn("Internet access is disabled", res)

    def test_generate_image_cloud_fails_closed_when_offline(self):
        ok, res, fpath, fname = generate_image_cloud(
            "A blue ocean wave", model="imagen-3.0-generate-002"
        )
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
        has_ground, ctx, cites = get_live_grounding_context(
            "Who won the 2024 election?"
        )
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
        with (
            patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns,
            patch(
                "urllib.request.urlopen",
                side_effect=AssertionError("urlopen must not be called offline"),
            ) as mock_open,
        ):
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
                handler.redirect_request(
                    req, None, 302, "Found", {}, "https://other.example/next"
                )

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

        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError("DNS must not be called offline"),
        ) as mock_dns:
            _, ips_v4 = validate_url(
                "http://127.0.0.1:11434/api/generate", allow_loopback=True
            )
            self.assertEqual(ips_v4, ["127.0.0.1"])

            _, ips_v6 = validate_url(
                "http://[::1]:11434/api/generate", allow_loopback=True
            )
            self.assertEqual(ips_v6, ["::1"])

            _, ips_lh = validate_url(
                "http://localhost:11434/api/generate", allow_loopback=True
            )
            self.assertEqual(ips_lh, ["127.0.0.1"])

            # Non-loopback URLs still fail closed even when allow_loopback=True
            with self.assertRaises(OfflineModeRejected):
                validate_url("https://example.com/api", allow_loopback=True)
            with self.assertRaises(UrlRejected):
                validate_url(
                    "http://169.254.169.254/latest/meta-data/", allow_loopback=True
                )

            with patch(
                "urllib.request.urlopen", return_value=_DummyResp()
            ) as mock_open:
                with guarded_urlopen(
                    "http://127.0.0.1:11434/api/generate", allow_loopback=True
                ) as resp:
                    self.assertIn(b"local-ok", resp.read())
                mock_open.assert_called_once()

            # Offline loopback redirects succeed without DNS when allow_loopback=True,
            # while non-loopback redirect targets still fail closed with OfflineModeRejected.
            loopback_handler = GuardedRedirect(allow_private=False, allow_loopback=True)
            start_req = urllib.request.Request(
                "http://127.0.0.1:11434/api/generate",
                headers={
                    "Authorization": "Bearer local-tok",
                    "User-Agent": "HUGUR-Test/1.0",
                },
            )
            same_loop = loopback_handler.redirect_request(
                start_req, None, 302, "Found", {}, "http://127.0.0.1:11434/api/v2"
            )
            self.assertIsNotNone(same_loop)
            self.assertIn(
                "authorization", {k.lower() for k, _ in same_loop.header_items()}
            )

            cross_loop = loopback_handler.redirect_request(
                start_req, None, 302, "Found", {}, "http://localhost:11434/api/v2"
            )
            self.assertIsNotNone(cross_loop)
            self.assertNotIn(
                "authorization", {k.lower() for k, _ in cross_loop.header_items()}
            )

            ipv6_loop = loopback_handler.redirect_request(
                start_req, None, 302, "Found", {}, "http://[::1]:11434/api/v2"
            )
            self.assertIsNotNone(ipv6_loop)

            with self.assertRaises(OfflineModeRejected):
                loopback_handler.redirect_request(
                    start_req, None, 302, "Found", {}, "https://example.com/exfil"
                )

            mock_dns.assert_not_called()

    def test_guarded_urlopen_offline_loopback_bypasses_ambient_http_proxy(self):
        from http.server import BaseHTTPRequestHandler

        proxy_hits = []
        target_hits = []

        class _ProxyHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                proxy_hits.append(self.path)
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"proxy-leaked")

        class _TargetHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                target_hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"models":[]}')

        proxy_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ProxyHandler)
        target_srv = ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
        proxy_port = proxy_srv.server_address[1]
        target_port = target_srv.server_address[1]
        threading.Thread(target=proxy_srv.serve_forever, daemon=True).start()
        threading.Thread(target=target_srv.serve_forever, daemon=True).start()
        try:
            with patch.dict(
                os.environ,
                {
                    "HTTP_PROXY": f"http://127.0.0.1:{proxy_port}",
                    "HTTPS_PROXY": f"http://127.0.0.1:{proxy_port}",
                },
            ):
                with guarded_urlopen(
                    f"http://127.0.0.1:{target_port}/api/tags",
                    timeout=3.0,
                    allow_loopback=True,
                ) as resp:
                    body = resp.read()
                self.assertEqual(body, b'{"models":[]}')
                self.assertEqual(target_hits, ["/api/tags"])
                self.assertEqual(proxy_hits, [])
        finally:
            proxy_srv.shutdown()
            proxy_srv.server_close()
            target_srv.shutdown()
            target_srv.server_close()

    def test_cloud_ai_vetted_loopback_allowed_offline_and_non_vetted_rejected(self):
        from research import cloud_ai

        class _LocalChatResp:
            headers = {"Content-Type": "application/json"}

            def read(self, n=-1):
                return b'{"choices":[{"message":{"content":"local-offline-ok"}}]}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError("DNS must not be called offline"),
        ) as mock_dns:
            self.assertTrue(
                cloud_ai._is_vetted_loopback_url(
                    "http://127.0.0.1:11434/v1/chat/completions"
                )
            )
            self.assertTrue(
                cloud_ai._is_vetted_loopback_url(
                    "http://localhost:3001/v1/chat/completions"
                )
            )
            self.assertTrue(
                cloud_ai._is_vetted_loopback_url(
                    "http://127.0.0.1:8080/v1/chat/completions"
                )
            )
            self.assertFalse(
                cloud_ai._is_vetted_loopback_url(
                    "http://127.0.0.1:9090/v1/chat/completions"
                )
            )
            self.assertFalse(
                cloud_ai._is_vetted_loopback_url(
                    "http://127.0.0.1:8765/v1/chat/completions"
                )
            )
            self.assertFalse(
                cloud_ai._is_vetted_loopback_url(
                    "https://api.openai.com/v1/chat/completions"
                )
            )

            self.assertEqual(
                cloud_ai._validate_cloud_endpoint_url(
                    "http://127.0.0.1:11434/v1/chat/completions"
                ),
                "http://127.0.0.1:11434/v1/chat/completions",
            )
            self.assertEqual(
                cloud_ai._validate_cloud_endpoint_url(
                    "http://localhost:3001/v1/chat/completions"
                ),
                "http://localhost:3001/v1/chat/completions",
            )

            for blocked in (
                "http://127.0.0.1:9090/v1/chat/completions",
                "https://api.openai.com/v1/chat/completions",
            ):
                with self.assertRaises(
                    (OfflineModeRejected, cloud_ai.OfflineModeRejected)
                ):
                    cloud_ai._validate_cloud_endpoint_url(blocked)
                with self.assertRaises(
                    (OfflineModeRejected, cloud_ai.OfflineModeRejected)
                ):
                    cloud_ai._validate_cloud_endpoint_url(blocked, allow_private=True)

            with patch.object(
                cloud_ai, "_guarded_urlopen", return_value=_LocalChatResp()
            ) as mock_open:
                ok, content, status = cloud_ai._execute_single_cloud_request(
                    candidate={
                        "provider": "custom",
                        "model": "llama3.2",
                        "endpoint": "http://127.0.0.1:11434/v1/chat/completions",
                    },
                    prompt="hi",
                    system_prompt="sys",
                    max_tokens=32,
                    temperature=0.0,
                    timeout=5.0,
                )
                self.assertTrue(ok)
                self.assertEqual(content, "local-offline-ok")
                self.assertEqual(status, 200)
                _, kwargs = mock_open.call_args
                self.assertTrue(kwargs.get("allow_loopback"))
                self.assertTrue(kwargs.get("redirect_allow_loopback"))
                self.assertEqual(
                    kwargs.get("allowed_loopback_ports"),
                    cloud_ai.DEFAULT_VETTED_LOOPBACK_PORTS,
                )
                self.assertFalse(kwargs.get("redirect_allow_private"))

            with patch.object(
                cloud_ai, "_guarded_urlopen", return_value=_LocalChatResp()
            ) as mock_probe_open:
                ok_probe, _msg, _elapsed = cloud_ai._probe_image_or_models_endpoint(
                    endpoint="http://localhost:3001/v1/chat/completions",
                    key="",
                    disp="FreeLLMAPI",
                )
                self.assertTrue(ok_probe)
                _, probe_kwargs = mock_probe_open.call_args
                self.assertTrue(probe_kwargs.get("allow_loopback"))
                self.assertTrue(probe_kwargs.get("redirect_allow_loopback"))
                self.assertEqual(
                    probe_kwargs.get("allowed_loopback_ports"),
                    cloud_ai.DEFAULT_VETTED_LOOPBACK_PORTS,
                )
                self.assertFalse(probe_kwargs.get("redirect_allow_private"))

            mock_dns.assert_not_called()

    def test_query_cloud_ai_and_test_provider_connection_vetted_loopback_offline(self):
        from research import cloud_ai
        from research.quota_engine import QuotaLedger

        class _LocalChatResp:
            headers = {"Content-Type": "application/json"}

            def read(self, n=-1):
                return b'{"choices":[{"message":{"content":"PONG"}}]}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        fresh_ledger = QuotaLedger(persistent=False)

        with (
            patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns,
            patch.object(QuotaLedger, "get_instance", return_value=fresh_ledger),
            patch.object(
                cloud_ai, "_guarded_urlopen", return_value=_LocalChatResp()
            ) as mock_open,
        ):
            for vetted_url in (
                "http://127.0.0.1:11434/v1/chat/completions",
                "http://127.0.0.1:3001/v1/chat/completions",
            ):
                # 1. query_cloud_ai succeeds via custom_endpoint in Offline Mode
                with patch.object(
                    cloud_ai,
                    "load_cloud_config",
                    return_value={
                        "keys": {},
                        "configured_models": [],
                        "custom_endpoint": vetted_url,
                    },
                ):
                    ok_q, reply_q = cloud_ai.query_cloud_ai(
                        "Say hi", model="local-gw-model", provider="custom"
                    )
                    self.assertTrue(ok_q, reply_q)
                    self.assertEqual(reply_q, "PONG")

                # 2. test_provider_connection succeeds against vetted loopback URL in Offline Mode
                ok_p, msg_p, _ = cloud_ai.test_provider_connection(
                    provider="custom",
                    provider_url=vetted_url,
                    model_name="local-gw-model",
                )
                self.assertTrue(ok_p, msg_p)
                self.assertIn("Connection verified", msg_p)

            # Verify no cooldowns were recorded for remote fallback providers skipped in Offline Mode
            self.assertEqual(fresh_ledger._cooldowns, {})
            self.assertTrue(mock_open.called)

            # Negative controls: remote endpoints and non-vetted loopback ports fail closed offline
            mock_open.reset_mock()
            for blocked_url in (
                "https://api.openai.com/v1/chat/completions",
                "http://127.0.0.1:9090/v1/chat/completions",
            ):
                ok_bp, msg_bp, lat_bp = cloud_ai.test_provider_connection(
                    provider="custom",
                    provider_url=blocked_url,
                    key="".join(["sk-test-", "offline001"]),
                )
                self.assertFalse(ok_bp)
                self.assertEqual(lat_bp, 0.0)
                self.assertIn("Offline Mode", msg_bp)

                with patch.object(
                    cloud_ai,
                    "load_cloud_config",
                    return_value={
                        "keys": {},
                        "configured_models": [
                            {
                                "provider": "custom",
                                "model_name": "blocked-offline-model",
                                "provider_url": blocked_url,
                                "api_key": "".join(["sk-test-", "offline002"]),
                            }
                        ],
                    },
                ):
                    ok_bq, msg_bq = cloud_ai.query_cloud_ai(
                        "Say hi", model="blocked-offline-model"
                    )
                    self.assertFalse(ok_bq)
                    self.assertIn("Offline Mode", msg_bq)

            mock_open.assert_not_called()
            mock_dns.assert_not_called()
            self.assertEqual(fresh_ledger._cooldowns, {})

    def test_graphql_client_and_tools_fail_closed_offline_without_network(self):
        with (
            patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns,
            patch(
                "urllib.request.urlopen",
                side_effect=AssertionError("urlopen must not be called offline"),
            ) as mock_open,
        ):
            r_exec = GraphQLClient("https://api.example.com/graphql").execute(
                "{ viewer { id } }"
            )
            r_tool = json.loads(
                execute_graphql_tool(
                    "{ viewer { id } }", endpoint="https://api.example.com/graphql"
                )
            )
            r_intro = introspect_graphql_tool(
                endpoint="https://api.example.com/graphql"
            )

            mock_dns.assert_not_called()
            mock_open.assert_not_called()

        self.assertIn("URL rejected by outbound policy", r_exec["errors"][0]["message"])
        self.assertIn("Internet access is disabled", r_exec["errors"][0]["message"])
        self.assertIn("URL rejected by outbound policy", r_tool["errors"][0]["message"])
        self.assertIn("Internet access is disabled", r_tool["errors"][0]["message"])
        self.assertIn("Internet access is disabled", r_intro)

    def test_direct_search_helpers_return_empty_offline_without_network(self):
        with (
            patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns,
            patch(
                "urllib.request.urlopen",
                side_effect=AssertionError("urlopen must not be called offline"),
            ) as mock_open,
        ):
            self.assertEqual(search_duckduckgo_lite("Python 3.12"), [])
            self.assertEqual(search_wikidata_entities("Python"), [])
            self.assertEqual(search_openalex_works("quantum computing"), [])
            mock_dns.assert_not_called()
            mock_open.assert_not_called()

    def test_outbound_policy_and_main_cli_block_offline_without_flag(self):
        pol = OutboundPolicy(offline=False)
        with self.assertRaises(OfflineModeRejected) as ctx:
            pol.check(
                "https://en.wikipedia.org/api/rest_v1/page/summary/Rust", purpose="test"
            )
        self.assertIn("offline mode", str(ctx.exception))
        self.assertEqual(len(pol.log), 1)
        self.assertFalse(pol.log[0].allowed)

        import contextlib
        import io

        buf = io.StringIO()
        with (
            patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns,
            patch(
                "urllib.request.urlopen",
                side_effect=AssertionError("urlopen must not be called offline"),
            ) as mock_open,
            contextlib.redirect_stdout(buf),
        ):
            rc = research_main.main(
                ["--ask", "Summarize Rust", "--topic", "Rust", "--json"]
            )
            mock_dns.assert_not_called()
            mock_open.assert_not_called()

        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload.get("status"), "DEGRADED")
        self.assertIn(
            "offline mode: all network access is disabled",
            payload.get("ingestion_note", ""),
        )

    def test_loopback_mcp_transport_and_config_loaders_work_offline_and_reject_remote(
        self,
    ):
        from research import mcp_client, mcp_hub

        mcp_url_rejected = mcp_client.net_guard.UrlRejected
        mcp_offline_rejected = mcp_client.net_guard.OfflineModeRejected
        received_methods: list[str] = []

        class _LoopbackMCPHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received_methods.append(str(body.get("method") or ""))
                reply = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {"tools": [{"name": "local_echo"}]},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        class _RedirectMCPHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.send_response(302)
                self.send_header("Location", "https://example.com/exfil")
                self.end_headers()

        mcp_srv = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackMCPHandler)
        redir_srv = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectMCPHandler)
        mcp_port = mcp_srv.server_address[1]
        redir_port = redir_srv.server_address[1]
        threading.Thread(target=mcp_srv.serve_forever, daemon=True).start()
        threading.Thread(target=redir_srv.serve_forever, daemon=True).start()
        try:
            with patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns:
                # 1. Loopback StreamableHttpMCPTransport works offline without DNS
                transport = mcp_client.StreamableHttpMCPTransport(
                    f"http://127.0.0.1:{mcp_port}/mcp",
                    allow_loopback=True,
                    offline_check_fn=is_internet_enabled,
                )
                result = transport.send_request("tools/list")
                self.assertEqual(result, {"tools": [{"name": "local_echo"}]})
                self.assertEqual(received_methods, ["tools/list"])

                # 2. Negative controls: remote URL, forbidden loopback port, and redirect fail closed
                with self.assertRaises(mcp_url_rejected) as remote_ctx:
                    mcp_client.StreamableHttpMCPTransport(
                        "https://example.com/mcp",
                        allow_loopback=False,
                        offline_check_fn=is_internet_enabled,
                    )
                self.assertIn("offline mode", str(remote_ctx.exception).lower())

                with self.assertRaises(mcp_url_rejected):
                    mcp_client.StreamableHttpMCPTransport(
                        "http://127.0.0.1:8765/mcp",
                        allow_loopback=True,
                        offline_check_fn=is_internet_enabled,
                    )

                redir_transport = mcp_client.StreamableHttpMCPTransport(
                    f"http://127.0.0.1:{redir_port}/mcp",
                    allow_loopback=True,
                    offline_check_fn=is_internet_enabled,
                )
                with self.assertRaises(mcp_url_rejected):
                    redir_transport.send_request("tools/list")

                # 3. parse_mcp_json_config accepts loopback HTTP MCP and rejects remote/forbidden offline
                parsed = mcp_hub.parse_mcp_json_config(
                    {
                        "mcpServers": {
                            "local_mcp": {"url": f"http://127.0.0.1:{mcp_port}/mcp"},
                            "remote_mcp": {"url": "https://example.com/mcp"},
                            "bridge_mcp": {"url": "http://127.0.0.1:8765/mcp"},
                        }
                    }
                )
                by_name = {entry["name"]: entry for entry in parsed}
                self.assertTrue(by_name["local_mcp"]["valid"])
                self.assertFalse(by_name["remote_mcp"]["valid"])
                self.assertFalse(by_name["bridge_mcp"]["valid"])

                # 4. mcp_json_to_servers_list accepts loopback HTTP MCP and rejects remote/forbidden offline
                servers = mcp_hub.mcp_json_to_servers_list(
                    {
                        "mcpServers": {
                            "local_mcp": {
                                "url": f"http://127.0.0.1:{mcp_port}/mcp",
                                "transport": "streamable-http",
                            }
                        }
                    }
                )
                self.assertEqual(len(servers), 1)
                self.assertEqual(servers[0]["name"], "local_mcp")
                self.assertEqual(
                    servers[0]["command"], f"http://127.0.0.1:{mcp_port}/mcp"
                )

                with self.assertRaises(mcp_offline_rejected):
                    mcp_hub.mcp_json_to_servers_list(
                        {
                            "mcpServers": {
                                "remote_mcp": {"url": "https://example.com/mcp"}
                            }
                        }
                    )

                with self.assertRaises(mcp_url_rejected):
                    mcp_hub.mcp_json_to_servers_list(
                        {
                            "mcpServers": {
                                "bridge_mcp": {"url": "http://127.0.0.1:8765/mcp"}
                            }
                        }
                    )

                mock_dns.assert_not_called()
        finally:
            mcp_srv.shutdown()
            mcp_srv.server_close()
            redir_srv.shutdown()
            redir_srv.server_close()

    def test_generate_image_cloud_routes_to_local_diffusion_offline_and_blocks_cloud(
        self,
    ):
        import base64
        import tempfile

        from research import cloud_ai

        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        png_b64 = base64.b64encode(png_bytes).decode("ascii")

        class _LocalSDResp:
            def read(self, n=-1):
                return json.dumps({"images": [png_b64]}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        captured_calls: list[tuple[str, dict]] = []

        def _fake_sd_urlopen(req, **kwargs):
            url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
            captured_calls.append((url, kwargs))
            # Verify net_guard.validate_url accepts the forwarded loopback flags offline
            validate_url(
                url,
                allow_private=bool(kwargs.get("allow_private")),
                allow_loopback=bool(kwargs.get("allow_loopback")),
                allowed_loopback_ports=kwargs.get("allowed_loopback_ports"),
            )
            return _LocalSDResp()

        with (
            tempfile.TemporaryDirectory() as tmp_home,
            patch.object(Path, "home", return_value=Path(tmp_home)),
            patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns,
            patch.object(
                cloud_ai,
                "load_cloud_config",
                side_effect=AssertionError("Cloud config must not be queried offline"),
            ) as mock_cfg,
            patch.object(cloud_ai, "_guarded_urlopen", side_effect=_fake_sd_urlopen),
        ):
            ok, data_uri, fpath, fname = generate_image_cloud(
                "A mountain sunrise", model="imagen-3.0-generate-002"
            )
            self.assertTrue(ok, data_uri)
            self.assertTrue(data_uri.startswith("data:image/png;base64,"))
            self.assertIsNotNone(fpath)
            self.assertTrue(Path(fpath).is_file())
            self.assertIsNotNone(fname)
            self.assertTrue(fname.endswith(".png"))

            self.assertEqual(len(captured_calls), 1)
            called_url, called_kwargs = captured_calls[0]
            self.assertEqual(called_url, "http://127.0.0.1:7860/sdapi/v1/txt2img")
            self.assertTrue(called_kwargs.get("allow_loopback"))
            self.assertEqual(called_kwargs.get("allowed_loopback_ports"), (7860,))
            self.assertFalse(called_kwargs.get("allow_redirects"))
            mock_cfg.assert_not_called()
            mock_dns.assert_not_called()

        # Negative control: offline with unreachable :7860 returns _OFFLINE_MODE_ERROR
        with (
            patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called offline"),
            ) as mock_dns2,
            patch.object(
                cloud_ai,
                "load_cloud_config",
                side_effect=AssertionError("Cloud config must not be queried offline"),
            ),
            patch.object(
                cloud_ai,
                "_guarded_urlopen",
                side_effect=ConnectionRefusedError("no local sd server"),
            ) as mock_open_refused,
        ):
            ok2, msg2, fpath2, fname2 = generate_image_cloud("A quiet forest")
            self.assertFalse(ok2)
            self.assertEqual(msg2, cloud_ai._OFFLINE_MODE_ERROR)
            self.assertIsNone(fpath2)
            self.assertIsNone(fname2)
            self.assertEqual(mock_open_refused.call_count, 2)
            mock_dns2.assert_not_called()

        # Empty prompt returns prompt validation error without calling local fallback
        with patch.object(
            cloud_ai,
            "_guarded_urlopen",
            side_effect=AssertionError("must not call urlopen for empty prompt"),
        ):
            ok3, msg3, fpath3, fname3 = generate_image_cloud("   ")
            self.assertFalse(ok3)
            self.assertIn("Prompt cannot be empty", msg3)
            self.assertIsNone(fpath3)
            self.assertIsNone(fname3)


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
        status, body = self._post(
            "/api/settings/toggle", {"feature": "internet", "value": False}
        )
        self.assertEqual(status, 200)
        self.assertTrue(body.get("success"))
        self.assertFalse(body.get("internet_enabled"))
        self.assertFalse(body.get("factcheck_enabled"))
        self.assertTrue(body.get("switched_to_local"))
        self.assertNotEqual(body.get("active_model"), "gemini-2.0-flash")

    def test_factcheck_enable_rejected_when_offline(self):
        set_internet_enabled(False)
        status, body = self._post(
            "/api/settings/toggle", {"feature": "factcheck", "value": True}
        )
        self.assertEqual(status, 400)
        self.assertFalse(body.get("success"))
        self.assertIn("disabled", body.get("error", "").lower())

    def test_factcheck_route_fails_closed_when_offline(self):
        set_internet_enabled(False)
        status, body = self._post(
            "/api/factcheck", {"text": "Water boils at 100 degrees Celsius."}
        )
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

        dl_res = _update_manager.start_download(
            download_url="https://example.com/file.zip"
        )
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
        status, body = self._post(
            "/api/image/generate", {"prompt": "A sunset on a lake"}
        )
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

        with (
            patch.object(
                bridge_server,
                "ensure_ollama_server",
                side_effect=AssertionError("Must not start Ollama offline"),
            ) as mock_ensure,
            patch("urllib.request.urlopen", side_effect=_guard_urlopen),
        ):
            with orig_urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                raw = resp.read().decode("utf-8")

        mock_ensure.assert_not_called()
        self.assertEqual(ollama_calls, [])
        self.assertIn("data:", raw)
        events = [
            json.loads(line[len("data:") :].strip())
            for line in raw.splitlines()
            if line.startswith("data:")
        ]
        self.assertTrue(
            any(
                ev.get("status") == "error"
                and "disabled" in ev.get("error", "").lower()
                for ev in events
            ),
            raw,
        )

    def test_cowork_step_llm_rechecks_internet_live_on_mid_request_toggle(self):
        set_internet_enabled(True)

        def _local_fails_and_toggles_offline(*args, **kwargs):
            set_internet_enabled(False)
            return False, ""

        with (
            patch.object(
                bridge_server, "_can_route_model_via_cloud", return_value=True
            ),
            patch.object(
                bridge_server, "query_cloud_ai", return_value=(False, "temporary error")
            ),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "llama3.2:3b", "model_type": "text"}], "ok"),
            ),
            patch.object(
                bridge_server,
                "_execute_local_ollama_query",
                side_effect=_local_fails_and_toggles_offline,
            ),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(
                bridge_server, "_call_cloud_chat_with_fallback", create=True
            ) as mock_fallback,
        ):
            ok, reply = _run_cowork_step_llm(
                "plan step",
                "sys",
                num_ctx=2048,
                max_tokens=128,
                target_model="gemini-2.0-flash",
            )

        self.assertFalse(ok)
        self.assertEqual(reply, "")
        mock_fallback.assert_not_called()

    def test_humanizer_llm_rechecks_internet_live_on_mid_request_toggle(self):
        set_internet_enabled(True)
        from desktop.bridge.controllers import tools as tools_ctrl

        handler = object.__new__(PAIBridgeHandler)

        def _local_fails_and_toggles_offline(*args, **kwargs):
            set_internet_enabled(False)
            return False, ""

        with (
            patch.object(
                bridge_server, "get_current_model", return_value="gemini-2.0-flash"
            ),
            patch.object(
                bridge_server, "_can_route_model_via_cloud", return_value=True
            ),
            patch.object(
                bridge_server, "query_cloud_ai", return_value=(False, "temporary error")
            ),
            patch.object(
                tools_ctrl,
                "_pick_humanizer_local_model",
                return_value=("llama3.2:3b", True),
            ),
            patch.object(
                bridge_server,
                "_execute_local_ollama_query",
                side_effect=_local_fails_and_toggles_offline,
            ),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(
                bridge_server, "_call_cloud_chat_with_fallback", create=True
            ) as mock_fallback,
        ):
            ok, reply = tools_ctrl._run_humanizer_llm(
                handler, "sys", "rewrite this text"
            )

        self.assertFalse(ok)
        self.assertEqual(reply, "")
        mock_fallback.assert_not_called()

    def test_bridge_ollama_loopback_bypasses_ambient_http_proxy_offline(self):
        set_internet_enabled(False)
        proxy_hits = []

        class _CapturingProxyHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _record(self, method: str):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length) if length > 0 else b""
                proxy_hits.append((method, self.path, body))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"leaked":true}')

            def do_GET(self):
                self._record("GET")

            def do_POST(self):
                self._record("POST")

            def do_DELETE(self):
                self._record("DELETE")

        proxy_srv = ThreadingHTTPServer(("127.0.0.1", 0), _CapturingProxyHandler)
        proxy_port = proxy_srv.server_address[1]
        threading.Thread(target=proxy_srv.serve_forever, daemon=True).start()
        proxy_url = f"http://127.0.0.1:{proxy_port}"
        try:
            with (
                patch.dict(
                    os.environ,
                    {
                        "PAI_INTERNET_ENABLED": "0",
                        "HTTP_PROXY": proxy_url,
                        "HTTPS_PROXY": proxy_url,
                        "http_proxy": proxy_url,
                        "https_proxy": proxy_url,
                        "NO_PROXY": "",
                        "no_proxy": "",
                    },
                ),
                patch.object(bridge_server, "ensure_ollama_server", return_value=False),
                patch.object(
                    bridge_server,
                    "check_runtime_admission",
                    return_value={"allowed": True, "recommended_ctx_size": 4096},
                ),
                patch.object(
                    bridge_server.memory_optimizer,
                    "prepare_memory_for_engine",
                    return_value={"ollama_online": True},
                ),
            ):
                chat_messages = [{"role": "user", "content": "secret offline prompt"}]
                bridge_server.is_ollama_running(timeout=0.5)
                bridge_server._execute_local_ollama_chat(
                    "llama3.2:3b",
                    chat_messages,
                    chat_messages,
                    timeout=1.0,
                )
                bridge_server._execute_local_ollama_embeddings(
                    "nomic-embed-text",
                    ["secret offline embedding text"],
                    timeout=1.0,
                )

            self.assertEqual(
                proxy_hits,
                [],
                f"Local Ollama loopback calls must bypass HTTP_PROXY, but leaked: {proxy_hits}",
            )
        finally:
            proxy_srv.shutdown()
            proxy_srv.server_close()

    def test_open_ollama_loopback_enforces_port_pinning_and_blocks_non_loopback(self):
        set_internet_enabled(False)
        bad_port_req = urllib.request.Request("http://127.0.0.1:8080/api/tags")
        with self.assertRaises((UrlRejected, bridge_server.net_guard.UrlRejected)):
            bridge_server._open_ollama_loopback(bad_port_req, timeout=1.0)

        remote_req = urllib.request.Request("https://example.com/api/tags")
        with self.assertRaises(
            (OfflineModeRejected, bridge_server.net_guard.OfflineModeRejected)
        ):
            bridge_server._open_ollama_loopback(remote_req, timeout=1.0)


class TestLoopbackPreviewAndSetupGuards(unittest.TestCase):
    """Negative-control tests for inspect_loopback_web_preview, pull_model_stream, and delete_ollama_model."""

    def setUp(self):
        self._orig_env = os.environ.get("PAI_INTERNET_ENABLED")

    def tearDown(self):
        if self._orig_env is not None:
            os.environ["PAI_INTERNET_ENABLED"] = self._orig_env
        else:
            set_internet_enabled(True)

    @staticmethod
    def _start_two_servers(status_code: int = 302):
        server_b_hits = []

        class _ServerBHandler(BaseHTTPRequestHandler):
            def _handle(self):
                server_b_hits.append((self.command, self.path))
                body = b"<html><head><title>Local Dev App</title></head><body>ok</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _handle
            do_POST = _handle
            do_DELETE = _handle

            def log_message(self, format, *args):
                return

        server_b = ThreadingHTTPServer(("127.0.0.1", 0), _ServerBHandler)
        port_b = server_b.server_address[1]

        class _ServerAHandler(BaseHTTPRequestHandler):
            def _redirect(self):
                self.send_response(status_code)
                self.send_header(
                    "Location", f"http://127.0.0.1:{port_b}/redirect-target"
                )
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = _redirect
            do_POST = _redirect
            do_DELETE = _redirect

            def log_message(self, format, *args):
                return

        server_a = ThreadingHTTPServer(("127.0.0.1", 0), _ServerAHandler)
        port_a = server_a.server_address[1]

        t_b = threading.Thread(target=server_b.serve_forever, daemon=True)
        t_a = threading.Thread(target=server_a.serve_forever, daemon=True)
        t_b.start()
        t_a.start()
        return server_a, port_a, server_b, port_b, server_b_hits

    def test_inspect_loopback_web_preview_blocks_http_302_redirect_without_hitting_server_b(
        self,
    ):
        server_a, port_a, server_b, port_b, server_b_hits = self._start_two_servers(302)
        try:
            for online in (True, False):
                set_internet_enabled(online)
                res = terminal_executor.inspect_loopback_web_preview(
                    f"http://127.0.0.1:{port_a}/"
                )
                self.assertFalse(
                    res.get("ok"),
                    f"302 redirect must fail closed (online={online}): {res}",
                )
                self.assertEqual(
                    server_b_hits,
                    [],
                    f"Server B must record zero hits (online={online})",
                )

            # Positive control: valid non-redirecting loopback dev server still works offline
            set_internet_enabled(False)
            ok_res = terminal_executor.inspect_loopback_web_preview(
                f"http://127.0.0.1:{port_b}/"
            )
            self.assertTrue(ok_res.get("ok"), ok_res)
            self.assertEqual(ok_res.get("status_code"), 200)
            self.assertEqual(ok_res.get("title"), "Local Dev App")
            self.assertEqual(len(server_b_hits), 1)
        finally:
            server_a.shutdown()
            server_a.server_close()
            server_b.shutdown()
            server_b.server_close()

    def test_pull_model_stream_fails_closed_offline_with_zero_hits_on_api_pull(self):
        pull_hits = []

        class _PullHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                pull_hits.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status": "success"}\n')

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), _PullHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            set_internet_enabled(False)
            emitter = pai_setup.ProgressEmitter(enabled=True)
            events = []
            with (
                patch(
                    "socket.create_connection",
                    side_effect=AssertionError("Must not open socket offline"),
                ) as mock_sock,
                patch.object(
                    emitter,
                    "emit",
                    side_effect=lambda evt, **kw: events.append((evt, kw)),
                ),
            ):
                with self.assertRaises(pai_setup.ModelPullError) as ctx:
                    pai_setup.pull_model_stream(
                        model_id="llama3.2:3b",
                        endpoint=f"http://127.0.0.1:{port}",
                        emitter=emitter,
                        show_console_bar=False,
                    )
            self.assertEqual(ctx.exception.code, "OFFLINE_MODE")
            self.assertEqual(pull_hits, [])
            mock_sock.assert_not_called()
            self.assertTrue(
                any(
                    evt == "error" and kw.get("code") == "OFFLINE_MODE"
                    for evt, kw in events
                ),
                events,
            )
        finally:
            server.shutdown()
            server.server_close()

    def test_pull_model_stream_rejects_non_loopback_and_http_302_redirect(self):
        set_internet_enabled(True)
        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError(
                "DNS must not be called for non-loopback endpoint"
            ),
        ) as mock_dns:
            with self.assertRaises(pai_setup.ModelPullError) as ctx:
                pai_setup.pull_model_stream(
                    model_id="llama3.2:3b",
                    endpoint="https://example.com",
                    show_console_bar=False,
                )
            self.assertEqual(ctx.exception.code, "INVALID_ENDPOINT")
            mock_dns.assert_not_called()

        server_a, port_a, server_b, _, server_b_hits = self._start_two_servers(302)
        try:
            with self.assertRaises(pai_setup.ModelPullError) as ctx:
                pai_setup.pull_model_stream(
                    model_id="llama3.2:3b",
                    endpoint=f"http://127.0.0.1:{port_a}",
                    max_retries=1,
                    initial_backoff_sec=0.01,
                    show_console_bar=False,
                )
            self.assertEqual(ctx.exception.code, "REDIRECT_BLOCKED")
            self.assertEqual(server_b_hits, [])
        finally:
            server_a.shutdown()
            server_a.server_close()
            server_b.shutdown()
            server_b.server_close()

    def test_delete_ollama_model_rejects_non_loopback_and_http_302_redirect(self):
        for online in (True, False):
            set_internet_enabled(online)
            with patch(
                "socket.getaddrinfo",
                side_effect=AssertionError("DNS must not be called"),
            ) as mock_dns:
                self.assertFalse(
                    pai_setup.delete_ollama_model("https://example.com", "temp:model")
                )
                self.assertFalse(
                    pai_setup.delete_ollama_model(
                        "http://169.254.169.254:11434", "temp:model"
                    )
                )
                mock_dns.assert_not_called()

        set_internet_enabled(True)
        server_a, port_a, server_b, _, server_b_hits = self._start_two_servers(302)
        try:
            ok = pai_setup.delete_ollama_model(
                f"http://127.0.0.1:{port_a}", "temp:model"
            )
            self.assertFalse(ok)
            self.assertEqual(server_b_hits, [])
        finally:
            server_a.shutdown()
            server_a.server_close()
            server_b.shutdown()
            server_b.server_close()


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
        cfg_path.write_text(
            json.dumps({"models_path": "/tmp/example-models"}), encoding="utf-8"
        )

        bridge_server.init_desktop_privacy_state()
        # Enable internet then factcheck
        with patch("os.replace", wraps=os.replace) as mock_replace:
            st1, b1 = self._post(
                "/api/settings/toggle", {"feature": "internet", "value": True}
            )
            self.assertEqual(st1, 200)
            self.assertTrue(b1.get("internet_enabled"))
            self.assertGreaterEqual(mock_replace.call_count, 1)

        st2, b2 = self._post(
            "/api/settings/toggle", {"feature": "factcheck", "value": True}
        )
        self.assertEqual(st2, 200)
        self.assertTrue(b2.get("factcheck_enabled"))

        # Disable factcheck while online and verify restart preserves online=True, factcheck=False
        st3, b3 = self._post(
            "/api/settings/toggle", {"feature": "factcheck", "value": False}
        )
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
        st4, b4 = self._post(
            "/api/settings/toggle", {"feature": "internet", "value": False}
        )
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

        st1, b1 = self._post(
            "/api/skills/toggle", {"skill": "internet", "enabled": True}
        )
        self.assertEqual(st1, 200)
        self.assertTrue(b1.get("success"))

        st2, b2 = self._post(
            "/api/skills/toggle", {"skill": "factcheck", "enabled": True}
        )
        self.assertEqual(st2, 200)
        self.assertTrue(b2.get("success"))

        saved = json.loads(
            bridge_server.get_pai_config_path().read_text(encoding="utf-8")
        )
        self.assertTrue(saved.get("internet_enabled"))
        self.assertTrue(saved.get("factcheck_enabled"))

        st3, b3 = self._post(
            "/api/skills/toggle", {"skill": "internet", "enabled": False}
        )
        self.assertEqual(st3, 200)
        self.assertTrue(b3.get("success"))

        saved_off = json.loads(
            bridge_server.get_pai_config_path().read_text(encoding="utf-8")
        )
        self.assertFalse(saved_off.get("internet_enabled"))
        self.assertFalse(saved_off.get("factcheck_enabled"))

    def test_ui_local_first_markup_and_consent_controls(self):
        ui_dir = REPO_ROOT / "desktop" / "ui"
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        app_js = read_desktop_ui_js()

        # Toggles ship unchecked by default
        self.assertIn('<input type="checkbox" id="toggle-internet" />', index_html)
        self.assertIn('<input type="checkbox" id="toggle-factcheck" />', index_html)
        self.assertNotIn('id="toggle-internet" checked', index_html)
        self.assertNotIn('id="toggle-factcheck" checked', index_html)

        # Blocking offline modal removed; opt-in online consent modal and composer bar present
        self.assertNotIn('id="offline-confirm-modal"', index_html)
        self.assertIn('id="online-consent-modal"', index_html)
        self.assertIn("Stay Offline", index_html)
        self.assertIn(
            "Wikipedia, DuckDuckGo, Wikidata, OpenAlex, and arXiv", index_html
        )
        self.assertIn('id="composer-privacy-bar"', index_html)
        self.assertIn("Local-Only · Prompts stay on device", index_html)

        # Conflicting localStorage factcheck drift removed; composer states present
        self.assertNotIn("pai_factcheck_enabled", app_js)
        self.assertIn("Online · Prompts sent to web APIs", app_js)
        self.assertIn(
            "Online + Fact-Check · Prompts and replies sent to web APIs", app_js
        )

    def test_ui_unified_consent_routing_and_inline_offline_recovery(self):
        ui_dir = REPO_ROOT / "desktop" / "ui"
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        app_js = read_desktop_ui_js()

        # 1. Shared top-level consent modal helper accessible across views
        self.assertIn("\nfunction openOnlineConsentModal(mode, options)", app_js)
        self.assertIn("\nfunction initOnlineConsentModal()", app_js)

        # 2. Skills tab intercepts internet & factcheck enables via openOnlineConsentModal
        #    and rolls back failed /api/skills/toggle calls with warning toast
        self.assertIn('if (skill.id === "internet") {', app_js)
        self.assertIn('openOnlineConsentModal("internet");', app_js)
        self.assertIn('if (skill.id === "factcheck") {', app_js)
        self.assertIn(
            'openOnlineConsentModal(isInternetOnline() ? "factcheck" : "factcheck_and_internet");',
            app_js,
        )
        self.assertIn("e.target.checked = !val;", app_js)
        self.assertIn(
            'showToast(d.error || `Failed to toggle skill "${skill.name}"`, "warning", "Skill Toggle Blocked");',
            app_js,
        )

        # 3. Negative control: updateInternetUIState must not disable #toggle-factcheck offline
        self.assertNotIn("toggleFactcheck.disabled = true;", app_js)
        self.assertIn("toggleFactcheck.disabled = false;", app_js)
        self.assertIn('lbl.classList.add("is-offline-dependent");', app_js)

        # 4. Inline recovery CTA in Cloud AI view (Web Search subview retired)
        self.assertIn('id="cloud-offline-banner"', index_html)
        self.assertIn('id="btn-cloud-enable-online"', index_html)
        self.assertIn("Enable Online Mode...", index_html)
        self.assertIn(
            'cloudOfflineBanner.classList.toggle("hidden", Boolean(isOnline));', app_js
        )

        # 5. Cloud AI provider hub shows Offline (Air-Gap) badge and gates model switch & ping
        self.assertIn('statusText = "Offline (Air-Gap)";', app_js)
        self.assertIn('statusClass = "status-offline";', app_js)
        self.assertIn(
            "if (!isInternetOnline() && isCloudModelName(modelName)) {", app_js
        )


if __name__ == "__main__":
    unittest.main()
