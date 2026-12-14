import http.server
import json
import os
import socketserver
import threading
import unittest
from unittest.mock import patch

import _bootstrap  # noqa: F401
import http_guard
from http_guard import GuardedRedirect
from net_guard import UrlRejected, validate_url
from network_pipeline import NetworkPipeline
from outbound_policy import OutboundPolicy
from raw_http import RawHttpClient

PROSE = ("A pure reasoning engine is a stateless cognitive architecture that avoids storing gigabytes of "
         "factual weights and instead relies on real-time ingestion of verified information. " * 2)


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/html":
            body = f"<html><body><p>{PROSE}</p><script>evil()</script></body></html>".encode()
            self._send(200, "text/html; charset=utf-8", body)
        elif self.path == "/json":
            self._send(200, "application/json", json.dumps({"a": 1}).encode())
        elif self.path == "/binary":
            self._send(200, "application/octet-stream", b"\x00\x01" * 100)
        elif self.path == "/big":
            self._send(200, "text/plain", (PROSE.encode()) * 200)
        elif self.path == "/chunked":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            data = PROSE.encode()
            for i in range(0, len(data), 50):
                part = data[i:i + 50]
                self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/html")
            self.end_headers()
        elif self.path == "/404":
            self._send(404, "text/plain", b"nope")
        else:
            self._send(404, "text/plain", b"nope")

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server:
    def __enter__(self):
        class Quiet(socketserver.ThreadingTCPServer):
            def handle_error(self, request, client_address):  # clients that hit the byte cap hang up early
                pass

        self.srv = Quiet(("127.0.0.1", 0), _Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()


class UrlPolicy(unittest.TestCase):
    def test_rejected_urls(self):
        for url in ("file:///etc/passwd", "ftp://example.com/x", "gopher://x/", "http://127.0.0.1/",
                    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://10.0.0.5/",
                    "https://user:pw@example.com/", "http://127.0.0.1:8080/", "", "javascript:alert(1)"):
            with self.assertRaises(UrlRejected, msg=url):
                validate_url(url)

    def test_private_allowed_only_when_explicit(self):
        validate_url("http://127.0.0.1:8080/", allow_private=True)

    def test_redirect_into_private_space_is_blocked(self):
        h = GuardedRedirect(allow_private=False)
        with self.assertRaises(UrlRejected):
            h.redirect_request(None, None, 302, "Found", {}, "http://169.254.169.254/")

    def test_pipeline_strips_sensitive_headers_and_validates_before_policy_on_redirect(self):
        received_headers = {}

        class _DestHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                for k, v in self.headers.items():
                    received_headers[k.lower()] = v
                body = PROSE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class _Quiet(socketserver.ThreadingTCPServer):
            allow_reuse_address = os.name != "nt"

        with _Quiet(("127.0.0.1", 0), _DestHandler) as dest_srv:
            dest_port = dest_srv.server_address[1]
            threading.Thread(target=dest_srv.serve_forever, daemon=True).start()
            dest_url = f"http://127.0.0.1:{dest_port}/target"

            class _SrcHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def do_GET(self):
                    self.send_response(302)
                    if self.path == "/cross":
                        self.send_header("Location", dest_url)
                    else:
                        self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                    self.end_headers()

            with _Quiet(("127.0.0.1", 0), _SrcHandler) as src_srv:
                src_port = src_srv.server_address[1]
                threading.Thread(target=src_srv.serve_forever, daemon=True).start()
                src_base = f"http://127.0.0.1:{src_port}"

                try:
                    # 1. Cross-origin redirect (different port) strips all sensitive headers and calls validate_url before policy.check
                    events = []
                    policy = OutboundPolicy(allowed_domains=None)
                    orig_policy_check = policy.check
                    orig_validate = http_guard.validate_url

                    def _spy_policy(target, purpose=""):
                        if purpose == "redirect":
                            events.append(("policy.check", target))
                        return orig_policy_check(target, purpose)

                    def _spy_validate(target, allow_private=False):
                        if target == dest_url:
                            events.append(("validate_url", target))
                        return orig_validate(target, allow_private=allow_private)

                    net = NetworkPipeline(allow_private=True, timeout_sec=3, policy=policy)
                    net.default_headers.update({
                        "Authorization": "Bearer top-secret",
                        "Cookie": "session=xyz",
                        "x-goog-api-key": "test-goog-key",
                        "x-api-key": "test-api-key",
                    })

                    with patch.object(policy, "check", side_effect=_spy_policy), \
                         patch.object(http_guard, "validate_url", side_effect=_spy_validate):
                        res = net.fetch_url(src_base + "/cross")

                    self.assertTrue(res.is_valid, res.rejection_reason)
                    self.assertEqual(
                        events,
                        [("validate_url", dest_url), ("policy.check", dest_url)],
                    )
                    for hdr in ("authorization", "cookie", "x-goog-api-key", "x-api-key"):
                        self.assertNotIn(hdr, received_headers)
                    self.assertIn("user-agent", received_headers)

                    # 2. Negative control: when validate_url rejects a redirect target, OutboundPolicy.check is NOT called for redirect
                    redirect_policy_calls = []

                    def _spy_policy_blocked(target, purpose=""):
                        if purpose == "redirect":
                            redirect_policy_calls.append(target)
                        return orig_policy_check(target, purpose)

                    def _reject_metadata(target, allow_private=False):
                        if "169.254.169.254" in target:
                            return orig_validate(target, allow_private=False)
                        return orig_validate(target, allow_private=allow_private)

                    with patch.object(policy, "check", side_effect=_spy_policy_blocked), \
                         patch.object(http_guard, "validate_url", side_effect=_reject_metadata):
                        blocked = net.fetch_url(src_base + "/evil")

                    self.assertFalse(blocked.is_valid)
                    self.assertIn("outbound policy", blocked.rejection_reason)
                    self.assertEqual(redirect_policy_calls, [])
                finally:
                    src_srv.shutdown()
                    dest_srv.shutdown()

    def test_http_guard_package_and_flat_url_rejected_identity(self):
        import importlib
        import sys
        from pathlib import Path
        import net_guard as flat_net_guard

        self.assertIs(http_guard.UrlRejected, flat_net_guard.UrlRejected)
        repo_root = str(Path(__file__).resolve().parents[2])
        added = repo_root not in sys.path
        if added:
            sys.path.insert(0, repo_root)
        try:
            pkg_http_guard = importlib.import_module("research.http_guard")
            pkg_net_guard = importlib.import_module("research.net_guard")
            self.assertIs(pkg_http_guard.UrlRejected, pkg_net_guard.UrlRejected)
        finally:
            if added and repo_root in sys.path:
                sys.path.remove(repo_root)

    def test_pipeline_surfaces_policy_error_instead_of_fake_content(self):
        r = NetworkPipeline().fetch_url("file:///etc/hostname")
        self.assertFalse(r.is_valid)
        self.assertIn("outbound policy", r.rejection_reason)

    def test_bad_language_code_rejected(self):
        r = NetworkPipeline().query_live_knowledge("rust", lang="evil.com/x")
        self.assertFalse(r.is_valid)
        self.assertIn("Invalid language", r.rejection_reason)


class Transports(unittest.TestCase):
    def check_transport(self, transport):
        with Server() as s:
            net = NetworkPipeline(transport=transport, allow_private=True, timeout_sec=3, policy=OutboundPolicy(allowed_domains=None))
            ok = net.fetch_url(s.base + "/html")
            self.assertTrue(ok.is_valid, ok.rejection_reason)
            self.assertIn("stateless cognitive architecture", ok.sanitized_text)
            self.assertNotIn("evil()", ok.sanitized_text)
            self.assertTrue(net.fetch_url(s.base + "/redirect").is_valid)  # redirect followed
            self.assertIn("content type", net.fetch_url(s.base + "/binary").rejection_reason)
            self.assertIn("404", net.fetch_url(s.base + "/404").rejection_reason)
            big = net.fetch_url(s.base + "/big", max_bytes=2000)
            self.assertTrue(big.truncated)
            self.assertLessEqual(big.cleaned_size_bytes, 2000)

    def test_urllib_transport(self):
        self.check_transport("urllib")

    def test_raw_socket_transport(self):
        self.check_transport("raw")

    def test_raw_chunked_decoding(self):
        with Server() as s:
            r = RawHttpClient(allow_private=True, timeout=3).get(s.base + "/chunked")
            self.assertEqual(r.status, 200)
            self.assertEqual(r.body, PROSE.encode())

    def test_raw_cap_is_enforced_on_chunked_and_length(self):
        with Server() as s:
            c = RawHttpClient(allow_private=True, timeout=3)
            for path in ("/chunked", "/big"):
                r = c.get(s.base + path, max_bytes=100)
                self.assertTrue(r.truncated, path)
                self.assertLessEqual(len(r.body), 100, path)

    def test_connection_refused_is_a_clean_error(self):
        r = NetworkPipeline(allow_private=True, timeout_sec=1, policy=OutboundPolicy(allowed_domains=None)).fetch_url("http://127.0.0.1:9/")
        self.assertFalse(r.is_valid)
        self.assertIn("Network error", r.rejection_reason)


if __name__ == "__main__":
    unittest.main()
