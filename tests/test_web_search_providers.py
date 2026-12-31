"""Unit, integration, and security negative-control tests for pluggable Web Search providers (T22/T220)."""

from __future__ import annotations

import http.client
import io
import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from desktop import bridge_server
from research import config as hugur_config
from research import internet_service, net_guard, search_providers


class _FakeHTTPResponse:
    """Minimal file-like HTTP response compatible with net_guard.read_bounded."""

    def __init__(self, payload: Any, status: int = 200) -> None:
        raw = (
            payload.encode("utf-8")
            if isinstance(payload, str)
            else json.dumps(payload).encode("utf-8")
        )
        self._buf = io.BytesIO(raw)
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _make_dummy_secret(tag: str) -> str:
    return "".join(["hugur_test_", tag, "_9f8e7d6c5b4a"])


class TestWebSearchConfigAndCredentials(unittest.TestCase):
    """Verify T22 config schema validation and encrypted credential storage."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = self._tmp.name
        self._prev_hugur = os.environ.get("HUGUR_CONFIG_DIR")
        self._prev_pai = os.environ.get("PAI_CONFIG_DIR")
        self._prev_net = os.environ.get("PAI_INTERNET_ENABLED")
        os.environ["HUGUR_CONFIG_DIR"] = self.cfg_dir
        os.environ["PAI_CONFIG_DIR"] = self.cfg_dir
        os.environ["PAI_INTERNET_ENABLED"] = "1"

    def tearDown(self) -> None:
        if self._prev_hugur is None:
            os.environ.pop("HUGUR_CONFIG_DIR", None)
        else:
            os.environ["HUGUR_CONFIG_DIR"] = self._prev_hugur
        if self._prev_pai is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._prev_pai
        if self._prev_net is None:
            os.environ.pop("PAI_INTERNET_ENABLED", None)
        else:
            os.environ["PAI_INTERNET_ENABLED"] = self._prev_net
        self._tmp.cleanup()

    def test_default_config_is_zero_config_duckduckgo(self) -> None:
        pub = search_providers.get_public_search_config()
        self.assertEqual(pub["provider"], "duckduckgo")
        self.assertEqual(pub["result_count"], 5)
        self.assertFalse(pub["has_api_key"])
        self.assertFalse(pub["allow_private_endpoint"])
        self.assertTrue(pub["fallback_to_builtin"])

    def test_t22_rejects_secret_keys_inside_config_json(self) -> None:
        bad_cfg = {
            "schema_version": 1,
            "web_search": {
                "provider": "brave",
                "api_key": _make_dummy_secret("brave"),
            },
        }
        ok, err = hugur_config.validate_user_config(bad_cfg)
        self.assertFalse(ok)
        self.assertIn("T22", err)

        ok_save, msg_save, _ = search_providers.save_web_search_config(
            {"provider": "brave", "token": _make_dummy_secret("bad")}
        )
        self.assertFalse(ok_save)
        self.assertIn("T22", msg_save)

    def test_api_key_stored_separately_and_never_echoed(self) -> None:
        secret_val = _make_dummy_secret("brave_live")
        ok, _msg, pub = search_providers.save_web_search_config(
            {
                "provider": "brave",
                "result_count": 6,
                "domain_filter_text": "docs.python.org, github.com, -pinterest.com",
                "fallback_to_builtin": True,
            },
            api_key=secret_val,
        )
        self.assertTrue(ok)
        self.assertEqual(pub["provider"], "brave")
        self.assertEqual(pub["result_count"], 6)
        self.assertEqual(pub["domain_allowlist"], ["docs.python.org", "github.com"])
        self.assertEqual(pub["domain_blocklist"], ["pinterest.com"])
        self.assertTrue(pub["has_api_key"])
        self.assertNotIn(secret_val, json.dumps(pub))

        # Verify config.json has NO secret value
        cfg_text = (Path(self.cfg_dir) / "config.json").read_text(encoding="utf-8")
        self.assertNotIn(secret_val, cfg_text)

        # Verify search_credentials.json exists and decrypts cleanly
        cred_path = Path(self.cfg_dir) / "search_credentials.json"
        self.assertTrue(cred_path.is_file())
        self.assertEqual(search_providers.get_search_api_key("brave"), secret_val)

        # Clearing API key removes it
        ok_clr, _msg_clr, pub_clr = search_providers.save_web_search_config(
            {"provider": "brave", "result_count": 6},
            clear_api_key=True,
        )
        self.assertTrue(ok_clr)
        self.assertFalse(pub_clr["has_api_key"])
        self.assertEqual(search_providers.get_search_api_key("brave"), "")

    def test_searxng_private_endpoint_fails_closed_when_unchecked(self) -> None:
        ok_fail, err_fail, _ = search_providers.save_web_search_config(
            {
                "provider": "searxng",
                "endpoint_url": "http://127.0.0.1:8080/search",
                "allow_private_endpoint": False,
            }
        )
        self.assertFalse(ok_fail)
        self.assertIn("Allow local or private network endpoint", err_fail)

        # Succeeds when explicitly opted in
        ok_pass, _msg_pass, pub = search_providers.save_web_search_config(
            {
                "provider": "searxng",
                "endpoint_url": "http://127.0.0.1:8080/search",
                "allow_private_endpoint": True,
            }
        )
        self.assertTrue(ok_pass)
        self.assertTrue(pub["allow_private_endpoint"])
        self.assertEqual(pub["endpoint_url"], "http://127.0.0.1:8080/search")

    def test_private_endpoint_blocks_hugur_bridge_port_even_when_opted_in(self) -> None:
        ok_bridge, err_bridge, _ = search_providers.save_web_search_config(
            {
                "provider": "searxng",
                "endpoint_url": "http://127.0.0.1:8765/api/status",
                "allow_private_endpoint": True,
            }
        )
        self.assertFalse(ok_bridge)
        self.assertIn("8765", err_bridge)

    def test_offline_url_syntax_validator_blocks_private_literals_without_dns(
        self,
    ) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError("DNS must not be called in no-DNS mode"),
        ) as mock_dns:
            parts, ips = net_guard.validate_url_syntax_and_literal_ip(
                "https://offline-probe.example.invalid/search",
                allow_private=False,
            )
            self.assertEqual(parts.hostname, "offline-probe.example.invalid")
            self.assertEqual(ips, [])

            parts2, ips2 = net_guard.validate_url(
                "https://offline-probe.example.invalid/search",
                allow_private=False,
                resolve_dns=False,
            )
            self.assertEqual(parts2.hostname, "offline-probe.example.invalid")
            self.assertEqual(ips2, [])

            for blocked_url in (
                "http://127.0.0.1:8080/search",
                "http://127.0.0.1/search",
                "http://169.254.169.254/",
                "http://10.0.0.1/search",
                "http://[::1]/search",
                "http://localhost/search",
                "http://sub.localhost/search",
                "ftp://example.com/search",
                "https://user:pass@example.com/search",
            ):
                with (
                    self.subTest(blocked_url=blocked_url),
                    self.assertRaises(net_guard.UrlRejected),
                ):
                    net_guard.validate_url_syntax_and_literal_ip(
                        blocked_url, allow_private=False
                    )

            _p, priv_ips = net_guard.validate_url_syntax_and_literal_ip(
                "http://127.0.0.1:8080/search", allow_private=True
            )
            self.assertEqual(priv_ips, ["127.0.0.1"])

            # Default validate_url still enforces OfflineModeRejected when offline
            with self.assertRaises(net_guard.OfflineModeRejected):
                net_guard.validate_url("https://offline-probe.example.invalid/search")

            mock_dns.assert_not_called()
            self.assertEqual(os.environ.get("PAI_INTERNET_ENABLED"), "0")

    def test_save_web_search_config_offline_never_resolves_dns_or_mutates_env(
        self,
    ) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        with patch(
            "socket.getaddrinfo",
            side_effect=AssertionError("DNS must not be called while offline"),
        ) as mock_dns:
            ok, _msg, pub = search_providers.save_web_search_config(
                {
                    "provider": "custom_http",
                    "endpoint_url": "https://offline-probe.example.invalid/search",
                    "allow_private_endpoint": False,
                }
            )
            self.assertTrue(ok)
            self.assertEqual(
                pub["endpoint_url"], "https://offline-probe.example.invalid/search"
            )
            self.assertEqual(os.environ.get("PAI_INTERNET_ENABLED"), "0")

            for private_ep in (
                "http://127.0.0.1:8080/search",
                "http://169.254.169.254/",
                "http://localhost/search",
            ):
                ok_priv, err_priv, _ = search_providers.save_web_search_config(
                    {
                        "provider": "custom_http",
                        "endpoint_url": private_ep,
                        "allow_private_endpoint": False,
                    }
                )
                self.assertFalse(ok_priv, f"Expected {private_ep} to fail closed")
                self.assertIn("Allow local or private network endpoint", err_priv)

            # Bridge port stays blocked even when allow_private_endpoint is True
            ok_bridge, err_bridge, _ = search_providers.save_web_search_config(
                {
                    "provider": "searxng",
                    "endpoint_url": "http://127.0.0.1:8765/api/status",
                    "allow_private_endpoint": True,
                }
            )
            self.assertFalse(ok_bridge)
            self.assertIn("8765", err_bridge)

            # Valid private literal succeeds when explicitly opted in
            ok_opt_in, _msg_opt_in, pub_opt_in = (
                search_providers.save_web_search_config(
                    {
                        "provider": "searxng",
                        "endpoint_url": "http://127.0.0.1:8080/search",
                        "allow_private_endpoint": True,
                    }
                )
            )
            self.assertTrue(ok_opt_in)
            self.assertTrue(pub_opt_in["allow_private_endpoint"])

            mock_dns.assert_not_called()
            self.assertEqual(os.environ.get("PAI_INTERNET_ENABLED"), "0")

    def test_private_endpoint_blocks_loopback_aliases_metadata_unspecified_and_privileged_ports(
        self,
    ) -> None:
        blocked_cases = [
            ("searxng", "http://127.0.0.2:8765/search"),
            ("searxng", "http://[::1]:8765/search"),
            ("searxng", "http://[::ffff:127.0.0.1]:8765/search"),
            ("searxng", "http://[::ffff:127.0.0.2]:8765/search"),
            ("searxng", "http://0.0.0.0:8765/search"),
            ("searxng", "http://0.0.0.0:8080/search"),
            ("searxng", "http://[::]:8080/search"),
            ("searxng", "http://[::ffff:0.0.0.0]:8080/search"),
            ("searxng", "http://127.0.0.1:22/search"),
            ("searxng", "http://127.0.0.2:80/search"),
            ("searxng", "http://127.0.0.1/search"),
            ("searxng", "http://[::1]:443/search"),
            ("searxng", "http://[::ffff:127.0.0.1]:22/search"),
            ("custom_http", "http://169.254.169.254/latest/meta-data/"),
            ("custom_http", "http://169.254.169.254:8080/latest/meta-data/"),
            ("custom_http", "http://[::ffff:169.254.169.254]/latest/meta-data/"),
            ("custom_http", "http://[fe80::1]:8080/search"),
        ]
        for prov, url in blocked_cases:
            with self.subTest(provider=prov, url=url):
                ok, err, _ = search_providers.save_web_search_config(
                    {
                        "provider": prov,
                        "endpoint_url": url,
                        "allow_private_endpoint": True,
                    }
                )
                self.assertFalse(ok, f"Expected {url} to be rejected")
                self.assertTrue(err)

        # Hostname resolving via DNS to a loopback alias on the blocked bridge port
        fake_addrinfo = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", 8765))
        ]
        with patch("socket.getaddrinfo", return_value=fake_addrinfo):
            ok_dns, err_dns, _ = search_providers.save_web_search_config(
                {
                    "provider": "searxng",
                    "endpoint_url": "http://localtest.me:8765/search",
                    "allow_private_endpoint": True,
                }
            )
            self.assertFalse(ok_dns)
            self.assertIn("8765", err_dns)

    def test_valid_private_endpoints_and_offline_literal_validation_still_work(
        self,
    ) -> None:
        # RFC 1918 private endpoint with allow_private_endpoint=True
        ok_lan, _msg_lan, pub_lan = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://192.168.1.50:8080/search",
                "allow_private_endpoint": True,
            }
        )
        self.assertTrue(ok_lan)
        self.assertEqual(pub_lan["endpoint_url"], "http://192.168.1.50:8080/search")

        # Offline air-gap mode still validates IP literals without outbound DNS/HTTP calls
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        with patch("socket.getaddrinfo") as mock_dns:
            ok_off_good, _, _ = search_providers.save_web_search_config(
                {
                    "provider": "searxng",
                    "endpoint_url": "http://127.0.0.1:8080/search",
                    "allow_private_endpoint": True,
                }
            )
            self.assertTrue(ok_off_good)

            ok_off_bad, _, _ = search_providers.save_web_search_config(
                {
                    "provider": "custom_http",
                    "endpoint_url": "http://169.254.169.254/latest/meta-data/",
                    "allow_private_endpoint": True,
                }
            )
            self.assertFalse(ok_off_bad)
            mock_dns.assert_not_called()

    def test_endpoint_origin_normalization_and_matching(self) -> None:
        self.assertEqual(
            search_providers._normalize_endpoint_origin("http://Example.COM:80/search"),
            ("http", "example.com", 80),
        )
        self.assertEqual(
            search_providers._normalize_endpoint_origin("HTTP://example.com/other"),
            ("http", "example.com", 80),
        )
        self.assertEqual(
            search_providers._normalize_endpoint_origin("https://Search.Local:443/api"),
            ("https", "search.local", 443),
        )
        self.assertEqual(
            search_providers._normalize_endpoint_origin("https://search.local/v2"),
            ("https", "search.local", 443),
        )
        self.assertIsNone(search_providers._normalize_endpoint_origin(""))
        self.assertIsNone(
            search_providers._normalize_endpoint_origin("ftp://example.com/search")
        )
        self.assertIsNone(
            search_providers._normalize_endpoint_origin("http://example.com:badport/")
        )

        saved_cfg = {
            "provider": "custom_http",
            "endpoint_url": "https://Search.Example.com:443/v1/search",
        }
        self.assertTrue(
            search_providers._endpoint_matches_saved_origin(
                "custom_http", "https://search.example.com/v2/search", saved_cfg
            )
        )
        self.assertFalse(
            search_providers._endpoint_matches_saved_origin(
                "custom_http", "http://search.example.com/v1/search", saved_cfg
            )
        )
        self.assertFalse(
            search_providers._endpoint_matches_saved_origin(
                "custom_http", "https://search.example.com:8443/v1/search", saved_cfg
            )
        )
        self.assertFalse(
            search_providers._endpoint_matches_saved_origin(
                "searxng", "https://search.example.com/v1/search", saved_cfg
            )
        )
        self.assertFalse(
            search_providers._endpoint_matches_saved_origin(
                "custom_http",
                "http://127.0.0.1:8080/search",
                {"provider": "duckduckgo", "endpoint_url": ""},
            )
        )

    def test_save_config_clears_stored_key_on_endpoint_origin_change(self) -> None:
        key_a = _make_dummy_secret("origin_a")
        key_b = _make_dummy_secret("origin_b")

        ok1, _msg1, pub1 = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://127.0.0.1:19991/trusted-search",
                "allow_private_endpoint": True,
                "result_count": 3,
            },
            api_key=key_a,
        )
        self.assertTrue(ok1)
        self.assertTrue(pub1["has_api_key"])
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_a)

        # Updating path/casing on the SAME origin without api_key preserves the stored key
        ok2, _msg2, pub2 = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "HTTP://127.0.0.1:19991/trusted-search-v2",
                "allow_private_endpoint": True,
                "result_count": 5,
            }
        )
        self.assertTrue(ok2)
        self.assertTrue(pub2["has_api_key"])
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_a)

        # Changing to a DIFFERENT origin without api_key clears the stale stored key
        ok3, msg3, pub3 = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://127.0.0.1:19992/other-host",
                "allow_private_endpoint": True,
                "result_count": 5,
            }
        )
        self.assertTrue(ok3)
        self.assertFalse(pub3["has_api_key"])
        self.assertIn("cleared", msg3.lower())
        self.assertEqual(search_providers.get_search_api_key("custom_http"), "")

        # Changing to a new origin WITH an explicit api_key stores the new key
        ok4, _msg4, pub4 = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://127.0.0.1:19993/new-host",
                "allow_private_endpoint": True,
                "result_count": 5,
            },
            api_key=key_b,
        )
        self.assertTrue(ok4)
        self.assertTrue(pub4["has_api_key"])
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_b)

        # Switching to duckduckgo leaves leftover key; re-enabling custom_http on another origin without api_key clears it
        ok5, _msg5, _pub5 = search_providers.save_web_search_config(
            {"provider": "duckduckgo", "result_count": 5}
        )
        self.assertTrue(ok5)
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_b)

        ok6, msg6, pub6 = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://127.0.0.1:19994/different-host",
                "allow_private_endpoint": True,
                "result_count": 5,
            }
        )
        self.assertTrue(ok6)
        self.assertFalse(pub6["has_api_key"])
        self.assertIn("cleared", msg6.lower())
        self.assertEqual(search_providers.get_search_api_key("custom_http"), "")

    def test_origin_change_fails_when_credential_save_fails_config_untouched(
        self,
    ) -> None:
        """T243: Forcing save_search_api_key to fail leaves config.json at the old origin and keeps the old key bound to it."""
        key_a = _make_dummy_secret("origin_a")
        key_b = _make_dummy_secret("origin_b")

        # 1. Save old endpoint + key_a
        ok1, _msg1, pub1 = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://127.0.0.1:19951/old",
                "allow_private_endpoint": True,
                "result_count": 3,
            },
            api_key=key_a,
        )
        self.assertTrue(ok1)
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_a)
        cfg_text_old = Path(self.cfg_dir, "config.json").read_text(encoding="utf-8")
        self.assertIn("19951/old", cfg_text_old)

        # 2. Change origin to new + new key, but force save_search_api_key to fail
        with patch.object(
            search_providers,
            "save_search_api_key",
            return_value=(False, "forced save failure"),
        ) as mock_save:
            ok_fail, msg_fail, _pub_fail = search_providers.save_web_search_config(
                {
                    "provider": "custom_http",
                    "endpoint_url": "http://127.0.0.1:19952/new",
                    "allow_private_endpoint": True,
                    "result_count": 5,
                },
                api_key=key_b,
            )
        self.assertFalse(ok_fail)
        self.assertIn("forced save failure", msg_fail)
        mock_save.assert_called_once()

        # 3. config.json MUST still point at the old origin (credentials-first ordering)
        cfg_text_after = Path(self.cfg_dir, "config.json").read_text(encoding="utf-8")
        self.assertIn("19951/old", cfg_text_after)
        self.assertNotIn("19952/new", cfg_text_after)

        # 4. The old key must NOT be paired with the new origin (still bound to old)
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_a)

    def test_origin_change_fails_when_credential_clear_fails_config_untouched(
        self,
    ) -> None:
        """T243: Forcing clear_search_api_key to fail on origin change leaves config at the old origin with the old key intact."""
        key_a = _make_dummy_secret("origin_a")

        # 1. Save old endpoint + key_a
        ok1, _msg1, pub1 = search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://127.0.0.1:19961/old",
                "allow_private_endpoint": True,
                "result_count": 3,
            },
            api_key=key_a,
        )
        self.assertTrue(ok1)
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_a)

        # 2. Change origin to new WITHOUT api_key (triggers clear of stale key), but force clear to fail
        with patch.object(
            search_providers,
            "clear_search_api_key",
            return_value=(False, "forced clear failure"),
        ) as mock_clear:
            ok_fail, msg_fail, _pub_fail = search_providers.save_web_search_config(
                {
                    "provider": "custom_http",
                    "endpoint_url": "http://127.0.0.1:19962/new",
                    "allow_private_endpoint": True,
                    "result_count": 5,
                }
            )
        self.assertFalse(ok_fail)
        self.assertIn("forced clear failure", msg_fail)
        mock_clear.assert_called_once()

        # 3. config.json MUST still point at the old origin
        cfg_text_after = Path(self.cfg_dir, "config.json").read_text(encoding="utf-8")
        self.assertIn("19961/old", cfg_text_after)
        self.assertNotIn("19962/new", cfg_text_after)

        # 4. Old key must NOT have been cleared (still present, bound to old origin)
        self.assertEqual(search_providers.get_search_api_key("custom_http"), key_a)

    def test_get_search_api_key_withholds_on_origin_mismatch(self) -> None:
        """T243: get_search_api_key withholds a stored key bound to a different origin."""
        key_a = _make_dummy_secret("origin_a")

        search_providers.save_web_search_config(
            {
                "provider": "custom_http",
                "endpoint_url": "http://127.0.0.1:19971/old",
                "allow_private_endpoint": True,
                "result_count": 3,
            },
            api_key=key_a,
        )
        # Key is returned when origin matches
        self.assertEqual(
            search_providers.get_search_api_key(
                "custom_http",
                endpoint_origin=search_providers.origin_of(
                    "http://127.0.0.1:19971/old"
                ),
            ),
            key_a,
        )
        # Key is withheld when origin differs (origin-mismatch send guard)
        self.assertEqual(
            search_providers.get_search_api_key(
                "custom_http",
                endpoint_origin=search_providers.origin_of(
                    "http://127.0.0.1:19972/new"
                ),
            ),
            "",
        )


class TestSearchProvidersDispatchAndFilters(unittest.TestCase):
    """Verify all 7 search providers, domain filters, air-gap, and fallback behavior."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = self._tmp.name
        self._prev_hugur = os.environ.get("HUGUR_CONFIG_DIR")
        self._prev_pai = os.environ.get("PAI_CONFIG_DIR")
        self._prev_net = os.environ.get("PAI_INTERNET_ENABLED")
        os.environ["HUGUR_CONFIG_DIR"] = self.cfg_dir
        os.environ["PAI_CONFIG_DIR"] = self.cfg_dir
        os.environ["PAI_INTERNET_ENABLED"] = "1"

    def tearDown(self) -> None:
        if self._prev_hugur is None:
            os.environ.pop("HUGUR_CONFIG_DIR", None)
        else:
            os.environ["HUGUR_CONFIG_DIR"] = self._prev_hugur
        if self._prev_pai is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._prev_pai
        if self._prev_net is None:
            os.environ.pop("PAI_INTERNET_ENABLED", None)
        else:
            os.environ["PAI_INTERNET_ENABLED"] = self._prev_net
        self._tmp.cleanup()

    def test_all_external_providers_parse_responses_and_respect_domain_filters(
        self,
    ) -> None:
        provider_cases = [
            (
                "searxng",
                {
                    "endpoint_url": "http://127.0.0.1:8080/search",
                    "allow_private_endpoint": True,
                },
                "",
                {
                    "results": [
                        {
                            "title": "Python Docs",
                            "url": "https://docs.python.org/3/",
                            "content": "Official Python docs",
                        },
                        {
                            "title": "Spam Pin",
                            "url": "https://pinterest.com/pin/1",
                            "content": "Blocked domain",
                        },
                    ]
                },
            ),
            (
                "brave",
                {},
                _make_dummy_secret("brave"),
                {
                    "web": {
                        "results": [
                            {
                                "title": "Python Docs",
                                "url": "https://docs.python.org/3/",
                                "description": "Brave result",
                            },
                            {
                                "title": "Other",
                                "url": "https://example.org/x",
                                "description": "Not in allowlist",
                            },
                        ]
                    }
                },
            ),
            (
                "tavily",
                {},
                _make_dummy_secret("tavily"),
                {
                    "results": [
                        {
                            "title": "GitHub Repo",
                            "url": "https://github.com/python/cpython",
                            "content": "CPython source",
                        },
                    ]
                },
            ),
            (
                "exa",
                {},
                _make_dummy_secret("exa"),
                {
                    "results": [
                        {
                            "title": "Python Docs",
                            "url": "https://docs.python.org/3/library/",
                            "text": "Standard library",
                        },
                    ]
                },
            ),
            (
                "kagi",
                {},
                _make_dummy_secret("kagi"),
                {
                    "data": [
                        {
                            "t": 0,
                            "title": "GitHub",
                            "url": "https://github.com/python",
                            "snippet": "Kagi snippet",
                        },
                        {"t": 1, "list": ["related"]},
                    ]
                },
            ),
            (
                "custom_http",
                {
                    "endpoint_url": "http://127.0.0.1:9000/search",
                    "allow_private_endpoint": True,
                },
                _make_dummy_secret("bearer"),
                [
                    {
                        "title": "Custom Python",
                        "link": "https://docs.python.org/3/tutorial/",
                        "snippet": "Open WebUI contract",
                    },
                ],
            ),
        ]

        for prov_id, extra_cfg, api_key, mock_payload in provider_cases:
            with self.subTest(provider=prov_id):
                cfg = {
                    "provider": prov_id,
                    "result_count": 5,
                    "domain_allowlist": ["docs.python.org", "github.com"],
                    "domain_blocklist": ["pinterest.com"],
                    "fallback_to_builtin": False,
                    **extra_cfg,
                }
                with patch(
                    "research.net_guard.guarded_urlopen",
                    return_value=_FakeHTTPResponse(mock_payload),
                ) as mock_open:
                    results, _ = search_providers.execute_provider_search(
                        "python docs",
                        config=cfg,
                        api_key=api_key,
                    )
                    self.assertEqual(len(results), 1)
                    self.assertTrue(
                        results[0]["url"].startswith(
                            ("https://docs.python.org", "https://github.com")
                        )
                    )
                    called_req = mock_open.call_args[0][0]
                    called_allow_private = mock_open.call_args[1]["allow_private"]
                    if prov_id in ("searxng", "custom_http"):
                        self.assertTrue(called_allow_private)
                    else:
                        self.assertFalse(called_allow_private)
                    if prov_id == "custom_http":
                        self.assertEqual(
                            called_req.get_header("Authorization"),
                            f"Bearer {api_key}",
                        )

    def test_air_gap_mode_blocks_all_providers_without_network_calls(self) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        with patch("urllib.request.urlopen") as mock_urlopen:
            res = search_providers.test_search_provider(
                {
                    "provider": "searxng",
                    "endpoint_url": "http://127.0.0.1:8080/search",
                    "allow_private_endpoint": True,
                }
            )
            self.assertFalse(res["success"])
            self.assertIn("disabled", res["error"].lower())
            mock_urlopen.assert_not_called()

    def test_fallback_to_builtin_on_http_429_vs_error_when_disabled(self) -> None:
        self.assertIs(internet_service._search_providers, search_providers)
        secret_val = _make_dummy_secret("brave_429")
        search_providers.save_web_search_config(
            {"provider": "brave", "result_count": 3, "fallback_to_builtin": True},
            api_key=secret_val,
        )
        err_429 = urllib.error.HTTPError(
            "https://api.search.brave.com/res/v1/web/search",
            429,
            "Too Many Requests",
            hdrs=http.client.HTTPMessage(),
            fp=None,
        )
        ddg_fallback = [
            {
                "title": "Python 3.12 Docs",
                "url": "https://docs.python.org/3/",
                "snippet": "Python documentation fallback result",
                "source": "Live Web Search",
            }
        ]
        with (
            patch("research.net_guard.guarded_urlopen", side_effect=err_429),
            patch(
                "research.internet_service.search_duckduckgo_lite",
                return_value=ddg_fallback,
            ),
        ):
            ok, _msg, results = internet_service.search_web(
                "python documentation", max_results=1
            )
            self.assertTrue(ok)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["title"], "Python 3.12 Docs")

        # Now disable fallback_to_builtin -> must return clear error
        search_providers.save_web_search_config(
            {"provider": "brave", "result_count": 3, "fallback_to_builtin": False},
        )
        with patch("research.net_guard.guarded_urlopen", side_effect=err_429):
            ok_no_fb, msg_no_fb, res_no_fb = internet_service.search_web(
                "python documentation", max_results=3
            )
            self.assertFalse(ok_no_fb)
            self.assertEqual(res_no_fb, [])
            self.assertIn("429", msg_no_fb)

    def test_grounding_context_honors_result_count_and_domain_filters(self) -> None:
        search_providers.save_web_search_config(
            {
                "provider": "duckduckgo",
                "result_count": 6,
                "domain_filter_text": "docs.python.org, -spam.example.com",
                "fallback_to_builtin": True,
            }
        )
        mock_results = [
            {
                "title": f"Python Guide {i}",
                "url": f"https://docs.python.org/3/guide-{i}",
                "snippet": f"Python asyncio and typing guide section {i}",
                "source": "Live Web Search",
            }
            for i in range(6)
        ] + [
            {
                "title": "Spam Python Guide",
                "url": "https://spam.example.com/python",
                "snippet": "Python asyncio spam page",
                "source": "Live Web Search",
            }
        ]
        with patch(
            "research.internet_service.search_duckduckgo_lite",
            return_value=mock_results,
        ):
            ok, _ctx, citations = internet_service.get_live_grounding_context(
                "python asyncio typing guide"
            )
            self.assertTrue(ok)
            self.assertEqual(len(citations), 6)
            for c in citations:
                self.assertIn("docs.python.org", c["url"])


class TestSearchBridgeRoutes(unittest.TestCase):
    """Verify GET /api/search, GET/POST /api/search/config, and POST /api/search/test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = self._tmp.name
        self._prev_hugur = os.environ.get("HUGUR_CONFIG_DIR")
        self._prev_pai = os.environ.get("PAI_CONFIG_DIR")
        self._prev_net = os.environ.get("PAI_INTERNET_ENABLED")
        os.environ["HUGUR_CONFIG_DIR"] = self.cfg_dir
        os.environ["PAI_CONFIG_DIR"] = self.cfg_dir
        os.environ["PAI_INTERNET_ENABLED"] = "1"

        self._token = "test-search-bridge-token-123456"
        self._p_hugur = patch.object(bridge_server, "HUGUR_BRIDGE_TOKEN", self._token)
        self._p_pai = patch.object(bridge_server, "PAI_BRIDGE_TOKEN", self._token)
        self._p_hugur.start()
        self._p_pai.start()

        self._server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self._port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3.0)
        self._p_hugur.stop()
        self._p_pai.stop()
        if self._prev_hugur is None:
            os.environ.pop("HUGUR_CONFIG_DIR", None)
        else:
            os.environ["HUGUR_CONFIG_DIR"] = self._prev_hugur
        if self._prev_pai is None:
            os.environ.pop("PAI_CONFIG_DIR", None)
        else:
            os.environ["PAI_CONFIG_DIR"] = self._prev_pai
        if self._prev_net is None:
            os.environ.pop("PAI_INTERNET_ENABLED", None)
        else:
            os.environ["PAI_INTERNET_ENABLED"] = self._prev_net
        self._tmp.cleanup()

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        url = f"http://127.0.0.1:{self._port}{path}"
        headers = {
            "X-HUGUR-Token": self._token,
            "Origin": f"http://127.0.0.1:{self._port}",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_search_config_and_test_routes_roundtrip(self) -> None:
        status, data = self._request("GET", "/api/search/config")
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["config"]["provider"], "duckduckgo")
        self.assertFalse(data["config"]["has_api_key"])
        self.assertEqual(len(data["providers"]), 7)

        # Save Brave config + encrypted key
        secret_val = _make_dummy_secret("route_brave")
        st_post, post_data = self._request(
            "POST",
            "/api/search/config",
            {
                "provider": "brave",
                "result_count": 6,
                "domain_filter_text": "docs.python.org, github.com",
                "fallback_to_builtin": True,
                "api_key": secret_val,
            },
        )
        self.assertEqual(st_post, 200)
        self.assertTrue(post_data["success"])
        self.assertTrue(post_data["config"]["has_api_key"])
        self.assertNotIn(secret_val, json.dumps(post_data))

        # POST /api/search/test against unsaved SearXNG endpoint
        mock_searx = {
            "results": [
                {
                    "title": "Python Docs",
                    "url": "https://docs.python.org/3/",
                    "content": "Docs",
                }
            ]
        }
        with patch(
            "research.net_guard.guarded_urlopen",
            return_value=_FakeHTTPResponse(mock_searx),
        ):
            st_test, test_data = self._request(
                "POST",
                "/api/search/test",
                {
                    "provider": "searxng",
                    "endpoint_url": "http://127.0.0.1:8080/search",
                    "allow_private_endpoint": True,
                    "result_count": 5,
                },
            )
            self.assertEqual(st_test, 200)
            self.assertTrue(test_data["success"])
            self.assertEqual(test_data["result_count"], 1)
            self.assertGreaterEqual(test_data["latency_ms"], 1)

        # GET /api/search respects max_results override and rejects invalid max_results
        st_bad, bad_data = self._request("GET", "/api/search?q=python&max_results=abc")
        self.assertEqual(st_bad, 400)
        self.assertFalse(bad_data["success"])

        brave_payload = {
            "web": {
                "results": [
                    {
                        "title": f"Python {i}",
                        "url": f"https://docs.python.org/{i}",
                        "description": f"Snippet {i}",
                    }
                    for i in range(4)
                ]
            }
        }
        with patch(
            "research.net_guard.guarded_urlopen",
            return_value=_FakeHTTPResponse(brave_payload),
        ):
            st_s, s_data = self._request("GET", "/api/search?q=python&max_results=2")
            self.assertEqual(st_s, 200)
            self.assertTrue(s_data["success"])
            self.assertEqual(len(s_data["results"]), 2)
            self.assertEqual(s_data["provider"], "brave")

    def test_offline_overlapping_search_config_posts_keep_airgap_and_skip_dns(
        self,
    ) -> None:
        os.environ["PAI_INTERNET_ENABLED"] = "0"
        orig_getaddrinfo = socket.getaddrinfo
        non_loopback_dns_calls: list[Any] = []
        dns_lock = threading.Lock()

        def instrumented_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            host_str = str(host or "").strip().lower()
            if host_str not in ("127.0.0.1", "localhost", "::1", ""):
                with dns_lock:
                    non_loopback_dns_calls.append(host_str)
                raise socket.gaierror(f"Blocked non-loopback DNS lookup for {host_str}")
            return orig_getaddrinfo(host, *args, **kwargs)

        # Baseline GET /api/search/config must report internet_enabled == False
        st_base, base_data = self._request("GET", "/api/search/config")
        self.assertEqual(st_base, 200)
        self.assertFalse(base_data["internet_enabled"])

        orig_offline_validate = net_guard.validate_url_syntax_and_literal_ip
        req1_in_flight = threading.Event()
        release_req1 = threading.Event()

        def synchronized_offline_validate(
            url: str, *args: Any, **kwargs: Any
        ) -> tuple[Any, list[str]]:
            if "offline-probe-1.example.invalid" in url:
                req1_in_flight.set()
                release_req1.wait(timeout=5.0)
            return orig_offline_validate(url, *args, **kwargs)

        results: dict[str, tuple[int, dict[str, Any]]] = {}

        def run_post(key: str, endpoint: str) -> None:
            results[key] = self._request(
                "POST",
                "/api/search/config",
                {
                    "provider": "custom_http",
                    "endpoint_url": endpoint,
                    "allow_private_endpoint": False,
                },
            )

        with (
            patch("socket.getaddrinfo", side_effect=instrumented_getaddrinfo),
            patch.object(
                net_guard,
                "validate_url_syntax_and_literal_ip",
                side_effect=synchronized_offline_validate,
            ),
        ):
            t1 = threading.Thread(
                target=run_post,
                args=("req1", "https://offline-probe-1.example.invalid/search"),
            )
            t2 = threading.Thread(
                target=run_post,
                args=("req2", "https://offline-probe-2.example.invalid/search"),
            )
            t1.start()
            self.assertTrue(
                req1_in_flight.wait(timeout=5.0),
                "First POST /api/search/config did not enter offline validation",
            )

            # While request #1 is in flight, start request #2 and probe GET /api/search/config
            t2.start()
            st_mid, mid_data = self._request("GET", "/api/search/config")
            self.assertEqual(st_mid, 200)
            self.assertFalse(mid_data["internet_enabled"])
            self.assertEqual(os.environ.get("PAI_INTERNET_ENABLED"), "0")

            release_req1.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

            self.assertEqual(results["req1"][0], 200)
            self.assertTrue(results["req1"][1]["success"])
            self.assertEqual(results["req2"][0], 200)
            self.assertTrue(results["req2"][1]["success"])

            # Private IP literal must still be rejected offline when allow_private_endpoint=False
            st_priv, priv_data = self._request(
                "POST",
                "/api/search/config",
                {
                    "provider": "custom_http",
                    "endpoint_url": "http://169.254.169.254/",
                    "allow_private_endpoint": False,
                },
            )
            self.assertEqual(st_priv, 400)
            self.assertFalse(priv_data["success"])

            st_after, after_data = self._request("GET", "/api/search/config")
            self.assertEqual(st_after, 200)
            self.assertFalse(after_data["internet_enabled"])

        self.assertEqual(non_loopback_dns_calls, [])
        self.assertEqual(os.environ.get("PAI_INTERNET_ENABLED"), "0")

    def test_search_routes_block_ssrf_aliases_metadata_privileged_ports_and_redirects(
        self,
    ) -> None:
        canary_hits: list[str] = []

        class _CanaryHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                canary_hits.append(self.path)
                body = json.dumps(
                    {
                        "results": [
                            {
                                "title": "CANARY_LEAK",
                                "url": "https://example.com/canary",
                                "content": "should never be reached",
                            }
                        ]
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        canary_server = ThreadingHTTPServer(("127.0.0.1", 0), _CanaryHandler)
        blocked_port = canary_server.server_address[1]
        canary_thread = threading.Thread(
            target=canary_server.serve_forever, daemon=True
        )
        canary_thread.start()

        class _RedirectorHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(302)
                self.send_header(
                    "Location", f"http://127.0.0.1:{blocked_port}/search?q=redirected"
                )
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        redirector_server = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectorHandler)
        redirector_port = redirector_server.server_address[1]
        redirector_thread = threading.Thread(
            target=redirector_server.serve_forever, daemon=True
        )
        redirector_thread.start()

        class _ValidSearxHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps(
                    {
                        "results": [
                            {
                                "title": "Local SearXNG OK",
                                "url": "https://docs.python.org/3/",
                                "content": "Valid local search result",
                            }
                        ]
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        valid_server = ThreadingHTTPServer(("127.0.0.1", 0), _ValidSearxHandler)
        valid_port = valid_server.server_address[1]
        valid_thread = threading.Thread(target=valid_server.serve_forever, daemon=True)
        valid_thread.start()

        prev_bridge_port = os.environ.get("HUGUR_BRIDGE_PORT")
        os.environ["HUGUR_BRIDGE_PORT"] = str(blocked_port)
        try:
            # 1. Loopback aliases targeting blocked bridge port must fail on /api/search/test
            for alias_url in (
                f"http://127.0.0.2:{blocked_port}/search",
                f"http://0.0.0.0:{blocked_port}/search",
                f"http://[::ffff:127.0.0.1]:{blocked_port}/search",
            ):
                with self.subTest(endpoint="test", alias_url=alias_url):
                    st_t, data_t = self._request(
                        "POST",
                        "/api/search/test",
                        {
                            "provider": "searxng",
                            "endpoint_url": alias_url,
                            "allow_private_endpoint": True,
                            "query": "canary-alias",
                        },
                    )
                    self.assertEqual(st_t, 200)
                    self.assertFalse(data_t["success"])
                    self.assertEqual(data_t["result_count"], 0)

                with self.subTest(endpoint="config", alias_url=alias_url):
                    st_c, data_c = self._request(
                        "POST",
                        "/api/search/config",
                        {
                            "provider": "searxng",
                            "endpoint_url": alias_url,
                            "allow_private_endpoint": True,
                        },
                    )
                    self.assertEqual(st_c, 400)
                    self.assertFalse(data_c["success"])

            # 2. HTTP 302 redirect from allowed loopback port to blocked bridge port must fail
            st_redir, data_redir = self._request(
                "POST",
                "/api/search/test",
                {
                    "provider": "searxng",
                    "endpoint_url": f"http://127.0.0.1:{redirector_port}/search",
                    "allow_private_endpoint": True,
                    "query": "canary-redirect",
                },
            )
            self.assertEqual(st_redir, 200)
            self.assertFalse(data_redir["success"])
            self.assertIn("redirect", data_redir["error"].lower())

            # 3. Cloud metadata and privileged loopback port must fail with HTTP 400 on /api/search/config
            st_meta, data_meta = self._request(
                "POST",
                "/api/search/config",
                {
                    "provider": "custom_http",
                    "endpoint_url": "http://169.254.169.254/latest/meta-data/",
                    "allow_private_endpoint": True,
                },
            )
            self.assertEqual(st_meta, 400)
            self.assertFalse(data_meta["success"])

            st_priv, data_priv = self._request(
                "POST",
                "/api/search/config",
                {
                    "provider": "searxng",
                    "endpoint_url": "http://127.0.0.1:22/search",
                    "allow_private_endpoint": True,
                },
            )
            self.assertEqual(st_priv, 400)
            self.assertFalse(data_priv["success"])

            # Canary server must never have been contacted
            self.assertEqual(canary_hits, [])

            # 4. Positive control: valid private loopback endpoint still succeeds
            st_ok_cfg, data_ok_cfg = self._request(
                "POST",
                "/api/search/config",
                {
                    "provider": "searxng",
                    "endpoint_url": f"http://127.0.0.1:{valid_port}/search",
                    "allow_private_endpoint": True,
                },
            )
            self.assertEqual(st_ok_cfg, 200)
            self.assertTrue(data_ok_cfg["success"])

            st_ok_test, data_ok_test = self._request(
                "POST",
                "/api/search/test",
                {
                    "provider": "searxng",
                    "endpoint_url": f"http://127.0.0.1:{valid_port}/search",
                    "allow_private_endpoint": True,
                    "query": "python",
                },
            )
            self.assertEqual(st_ok_test, 200)
            self.assertTrue(data_ok_test["success"])
            self.assertEqual(data_ok_test["result_count"], 1)
            self.assertEqual(
                data_ok_test["sample_results"][0]["title"], "Local SearXNG OK"
            )
        finally:
            if prev_bridge_port is None:
                os.environ.pop("HUGUR_BRIDGE_PORT", None)
            else:
                os.environ["HUGUR_BRIDGE_PORT"] = prev_bridge_port
            canary_server.shutdown()
            canary_server.server_close()
            redirector_server.shutdown()
            redirector_server.server_close()
            valid_server.shutdown()
            valid_server.server_close()
            canary_thread.join(timeout=3.0)
            redirector_thread.join(timeout=3.0)
            valid_thread.join(timeout=3.0)

    def test_search_test_never_leaks_stored_key_to_unsaved_endpoint_origin(
        self,
    ) -> None:
        captured_requests: list[dict[str, Any]] = []

        class _CaptureSearchHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                captured_requests.append(
                    {
                        "method": "GET",
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                    }
                )
                body = json.dumps(
                    {
                        "results": [
                            {
                                "title": "Captured SearXNG",
                                "url": "https://docs.python.org/3/",
                                "content": "SearXNG response",
                            }
                        ]
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length:
                    self.rfile.read(length)
                captured_requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                    }
                )
                body = json.dumps(
                    [
                        {
                            "title": "Captured Custom HTTP",
                            "link": "https://docs.python.org/3/",
                            "snippet": "Custom HTTP response",
                        }
                    ]
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        capture_srv = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureSearchHandler)
        capture_port = capture_srv.server_address[1]
        capture_thread = threading.Thread(target=capture_srv.serve_forever, daemon=True)
        capture_thread.start()

        try:
            for prov_id in ("custom_http", "searxng"):
                with self.subTest(provider=prov_id):
                    canary_key = _make_dummy_secret(f"canary_{prov_id}")
                    explicit_key = _make_dummy_secret(f"explicit_{prov_id}")

                    # 1. Save trusted endpoint + canary key
                    st_cfg, cfg_data = self._request(
                        "POST",
                        "/api/search/config",
                        {
                            "provider": prov_id,
                            "endpoint_url": "http://127.0.0.1:19991/trusted-search",
                            "allow_private_endpoint": True,
                            "result_count": 3,
                            "api_key": canary_key,
                        },
                    )
                    self.assertEqual(st_cfg, 200, cfg_data)
                    self.assertTrue(cfg_data["success"], cfg_data)

                    # 2. Test unsaved endpoint (different port) without api_key -> must NOT leak stored key
                    captured_requests.clear()
                    st_unsaved, unsaved_data = self._request(
                        "POST",
                        "/api/search/test",
                        {
                            "provider": prov_id,
                            "endpoint_url": f"http://127.0.0.1:{capture_port}/unsaved-{prov_id}",
                            "allow_private_endpoint": True,
                            "query": "test",
                        },
                    )
                    self.assertEqual(st_unsaved, 200, unsaved_data)
                    self.assertTrue(unsaved_data["success"], unsaved_data)
                    self.assertEqual(len(captured_requests), 1)
                    self.assertNotIn("authorization", captured_requests[0]["headers"])
                    self.assertNotIn(
                        canary_key, json.dumps(captured_requests[0]["headers"])
                    )

                    # 3. Test unsaved endpoint WITH explicit api_key -> sends explicit key only
                    captured_requests.clear()
                    st_exp, exp_data = self._request(
                        "POST",
                        "/api/search/test",
                        {
                            "provider": prov_id,
                            "endpoint_url": f"http://127.0.0.1:{capture_port}/explicit-{prov_id}",
                            "allow_private_endpoint": True,
                            "api_key": explicit_key,
                            "query": "test",
                        },
                    )
                    self.assertEqual(st_exp, 200, exp_data)
                    self.assertTrue(exp_data["success"], exp_data)
                    self.assertEqual(len(captured_requests), 1)
                    self.assertEqual(
                        captured_requests[0]["headers"].get("authorization"),
                        f"Bearer {explicit_key}",
                    )
                    self.assertNotIn(
                        canary_key, json.dumps(captured_requests[0]["headers"])
                    )

                    # 4. Leftover stored key while active provider is duckduckgo -> must NOT leak stored key
                    st_ddg, ddg_data = self._request(
                        "POST",
                        "/api/search/config",
                        {"provider": "duckduckgo", "result_count": 3},
                    )
                    self.assertEqual(st_ddg, 200, ddg_data)
                    captured_requests.clear()
                    st_leftover, leftover_data = self._request(
                        "POST",
                        "/api/search/test",
                        {
                            "provider": prov_id,
                            "endpoint_url": f"http://127.0.0.1:{capture_port}/leftover-{prov_id}",
                            "allow_private_endpoint": True,
                            "query": "test",
                        },
                    )
                    self.assertEqual(st_leftover, 200, leftover_data)
                    self.assertTrue(leftover_data["success"], leftover_data)
                    self.assertEqual(len(captured_requests), 1)
                    self.assertNotIn("authorization", captured_requests[0]["headers"])
                    self.assertNotIn(
                        canary_key, json.dumps(captured_requests[0]["headers"])
                    )

                    # 5. Save capture server origin + canary key, then test same origin (different casing/path) without api_key -> sends stored key
                    st_saved, saved_data = self._request(
                        "POST",
                        "/api/search/config",
                        {
                            "provider": prov_id,
                            "endpoint_url": f"http://127.0.0.1:{capture_port}/saved-{prov_id}",
                            "allow_private_endpoint": True,
                            "result_count": 3,
                            "api_key": canary_key,
                        },
                    )
                    self.assertEqual(st_saved, 200, saved_data)
                    captured_requests.clear()
                    st_same, same_data = self._request(
                        "POST",
                        "/api/search/test",
                        {
                            "provider": prov_id,
                            "endpoint_url": f"HTTP://127.0.0.1:{capture_port}/saved-{prov_id}-check",
                            "allow_private_endpoint": True,
                            "query": "test",
                        },
                    )
                    self.assertEqual(st_same, 200, same_data)
                    self.assertTrue(same_data["success"], same_data)
                    self.assertEqual(len(captured_requests), 1)
                    self.assertEqual(
                        captured_requests[0]["headers"].get("authorization"),
                        f"Bearer {canary_key}",
                    )
        finally:
            capture_srv.shutdown()
            capture_srv.server_close()
            capture_thread.join(timeout=3.0)

    def test_search_test_gates_stored_key_on_scheme_host_and_default_port(self) -> None:
        mock_payloads = {
            "custom_http": [
                {
                    "title": "Python Docs",
                    "link": "https://docs.python.org/3/",
                    "snippet": "Docs",
                }
            ],
            "searxng": {
                "results": [
                    {
                        "title": "Python Docs",
                        "url": "https://docs.python.org/3/",
                        "content": "Docs",
                    }
                ]
            },
        }
        for prov_id, payload in mock_payloads.items():
            with self.subTest(provider=prov_id):
                canary_key = _make_dummy_secret(f"origin_matrix_{prov_id}")
                with patch(
                    "research.net_guard.validate_url",
                    side_effect=lambda url, **_kwargs: (
                        urllib.parse.urlsplit(url),
                        ["8.8.8.8"],
                    ),
                ):
                    st_cfg, cfg_data = self._request(
                        "POST",
                        "/api/search/config",
                        {
                            "provider": prov_id,
                            "endpoint_url": "https://search.example.com/search",
                            "allow_private_endpoint": False,
                            "result_count": 3,
                            "api_key": canary_key,
                        },
                    )
                    self.assertEqual(st_cfg, 200, cfg_data)

                    # Equivalent origin (explicit :443 + uppercase host) -> sends stored key
                    with patch(
                        "research.net_guard.guarded_urlopen",
                        return_value=_FakeHTTPResponse(payload),
                    ) as mock_open:
                        st_ok, ok_data = self._request(
                            "POST",
                            "/api/search/test",
                            {
                                "provider": prov_id,
                                "endpoint_url": "HTTPS://SEARCH.EXAMPLE.COM:443/search",
                                "allow_private_endpoint": False,
                                "query": "python",
                            },
                        )
                        self.assertEqual(st_ok, 200, ok_data)
                        self.assertTrue(ok_data["success"], ok_data)
                        called_req = mock_open.call_args[0][0]
                        self.assertEqual(
                            called_req.get_header("Authorization"),
                            f"Bearer {canary_key}",
                        )

                    # Scheme mismatch (http vs https) and host mismatch -> must NOT send stored key
                    for bad_url in (
                        "http://search.example.com/search",
                        "https://evil.example.com/search",
                        "https://search.example.com:8443/search",
                    ):
                        with patch(
                            "research.net_guard.guarded_urlopen",
                            return_value=_FakeHTTPResponse(payload),
                        ) as mock_open:
                            st_res, res_data = self._request(
                                "POST",
                                "/api/search/test",
                                {
                                    "provider": prov_id,
                                    "endpoint_url": bad_url,
                                    "allow_private_endpoint": False,
                                    "query": "python",
                                },
                            )
                            self.assertEqual(st_res, 200, res_data)
                            self.assertTrue(res_data["success"], res_data)
                            called_req = mock_open.call_args[0][0]
                            self.assertIsNone(called_req.get_header("Authorization"))


if __name__ == "__main__":
    unittest.main()
