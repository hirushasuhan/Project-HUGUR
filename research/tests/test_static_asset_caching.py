"""Unit tests for static asset gzip compression, ETag validation, and Cache-Control headers."""

from __future__ import annotations

import gzip
import http.client
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAIBridgeHandler  # noqa: E402


class TestStaticAssetCachingAndGzip(unittest.TestCase):
    """Verify mtime-keyed gzip, ETag 304, Cache-Control, and Vary headers on PAIBridgeHandler."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _get(
        self, path: str, headers: dict[str, str] | None = None
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, resp.headers, body
        finally:
            conn.close()

    def test_html_routes_gzip_etag_no_cache_csp_and_merged_vary(self) -> None:
        index_raw = (REPO_ROOT / "desktop" / "ui" / "index.html").read_bytes()
        for route in ("/", "/index.html", "/index.html?v=20261210"):
            status, headers, body = self._get(
                route,
                headers={
                    "Accept-Encoding": "gzip, deflate, br",
                    "Origin": f"http://127.0.0.1:{self.port}",
                },
            )
            self.assertEqual(status, 200, route)
            self.assertEqual(headers.get("Content-Encoding"), "gzip", route)
            self.assertEqual(headers.get("Content-Length"), str(len(body)), route)
            self.assertEqual(gzip.decompress(body), index_raw, route)
            self.assertLess(len(body), len(index_raw), route)
            self.assertTrue(headers.get("ETag"), route)
            self.assertEqual(headers.get("Cache-Control"), "no-cache", route)
            self.assertIsNone(headers.get("Pragma"), route)
            self.assertIsNone(headers.get("Expires"), route)
            self.assertEqual(headers.get("Vary"), "Origin, Accept-Encoding", route)
            self.assertEqual(
                headers.get("Content-Security-Policy"),
                PAIBridgeHandler.BROWSER_UI_CSP,
                route,
            )
            self.assertEqual(
                headers.get("Access-Control-Allow-Origin"),
                f"http://127.0.0.1:{self.port}",
                route,
            )

    def test_versioned_subresources_return_immutable_cache_control_and_gzip(
        self,
    ) -> None:
        cases = (
            ("/app.js?v=20261209b", REPO_ROOT / "desktop" / "ui" / "app.js"),
            ("/style.css?v=20261206", REPO_ROOT / "desktop" / "ui" / "style.css"),
            (
                "/styles/tokens.css?v=20261206",
                REPO_ROOT / "desktop" / "ui" / "styles" / "tokens.css",
            ),
            (
                "/assets/openui/openui-bundle.min.js?v=20261210",
                REPO_ROOT
                / "desktop"
                / "ui"
                / "assets"
                / "openui"
                / "openui-bundle.min.js",
            ),
            (
                "/assets/openui/openui-styles.css?v=20261210",
                REPO_ROOT
                / "desktop"
                / "ui"
                / "assets"
                / "openui"
                / "openui-styles.css",
            ),
        )
        for route, disk_path in cases:
            raw = disk_path.read_bytes()
            status, headers, body = self._get(
                route, headers={"Accept-Encoding": "gzip"}
            )
            self.assertEqual(status, 200, route)
            self.assertEqual(headers.get("Content-Encoding"), "gzip", route)
            self.assertEqual(
                headers.get("Cache-Control"),
                "public, max-age=31536000, immutable",
                route,
            )
            self.assertEqual(headers.get("Vary"), "Origin, Accept-Encoding", route)
            self.assertTrue(headers.get("ETag"), route)
            self.assertEqual(gzip.decompress(body), raw, route)
            self.assertLess(len(body), len(raw), route)

    def test_unversioned_and_empty_v_subresources_use_no_cache(self) -> None:
        for route in ("/app.js", "/app.js?v=", "/app.js?v=%20", "/manifest.json"):
            status, headers, _ = self._get(route, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(status, 200, route)
            self.assertEqual(headers.get("Cache-Control"), "no-cache", route)
            self.assertIsNone(headers.get("Pragma"), route)
            self.assertIsNone(headers.get("Expires"), route)

    def test_accept_encoding_negotiation_and_negative_controls(self) -> None:
        raw = (REPO_ROOT / "desktop" / "ui" / "openui_theme.css").read_bytes()
        for hdr in (
            {},
            {"Accept-Encoding": "identity"},
            {"Accept-Encoding": "deflate, br"},
            {"Accept-Encoding": "gzip;q=0"},
            {"Accept-Encoding": "gzip; q=0.0, br;q=1.0"},
            {"Accept-Encoding": "gzip;q=notanumber"},
        ):
            status, headers, body = self._get("/openui_theme.css", headers=hdr)
            self.assertEqual(status, 200, hdr)
            self.assertIsNone(headers.get("Content-Encoding"), hdr)
            self.assertEqual(headers.get("Content-Length"), str(len(raw)), hdr)
            self.assertEqual(body, raw, hdr)
            self.assertEqual(headers.get("Vary"), "Origin, Accept-Encoding", hdr)

        # Positive q-value accepts gzip
        status, headers, body = self._get(
            "/openui_theme.css", headers={"Accept-Encoding": "deflate, gzip;q=0.5"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(body), raw)

    def test_if_none_match_returns_304_with_zero_body(self) -> None:
        status, headers, body = self._get(
            "/index.html", headers={"Accept-Encoding": "gzip"}
        )
        self.assertEqual(status, 200)
        self.assertGreater(len(body), 0)
        etag = headers.get("ETag")
        self.assertTrue(etag)

        for inm in (etag, f"W/{etag}", f'"other", {etag}', "*"):
            s304, h304, b304 = self._get(
                "/index.html",
                headers={"Accept-Encoding": "gzip", "If-None-Match": inm},
            )
            self.assertEqual(s304, 304, inm)
            self.assertEqual(b304, b"", inm)
            self.assertEqual(h304.get("ETag"), etag, inm)
            self.assertEqual(h304.get("Cache-Control"), "no-cache", inm)
            self.assertEqual(h304.get("Vary"), "Origin, Accept-Encoding", inm)
            self.assertEqual(
                h304.get("Content-Security-Policy"),
                PAIBridgeHandler.BROWSER_UI_CSP,
                inm,
            )

        # Non-matching ETag returns 200 with payload
        s200, _, b200 = self._get(
            "/index.html",
            headers={"Accept-Encoding": "gzip", "If-None-Match": '"stale-etag"'},
        )
        self.assertEqual(s200, 200)
        self.assertGreater(len(b200), 0)

    def test_binary_assets_skip_gzip_but_send_etag_and_cache_control(self) -> None:
        status, headers, body = self._get(
            "/favicon.ico", headers={"Accept-Encoding": "gzip"}
        )
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("Content-Encoding"))
        self.assertEqual(headers.get("Content-Type"), "image/x-icon")
        self.assertEqual(headers.get("Cache-Control"), "no-cache")
        etag = headers.get("ETag")
        self.assertTrue(etag)
        self.assertGreater(len(body), 0)

        s304, _, b304 = self._get(
            "/favicon.ico",
            headers={"Accept-Encoding": "gzip", "If-None-Match": etag},
        )
        self.assertEqual(s304, 304)
        self.assertEqual(b304, b"")

        # Also verify .png under /assets/ skips gzip while .svg compresses
        with tempfile.TemporaryDirectory() as tmpdir:
            ui_dir = Path(tmpdir)
            assets_dir = ui_dir / "assets"
            assets_dir.mkdir(parents=True)
            png_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 64)
            svg_bytes = (
                b'<svg xmlns="http://www.w3.org/2000/svg">'
                + (b"<rect width='10' height='10'/>" * 20)
                + b"</svg>"
            )
            (assets_dir / "logo.png").write_bytes(png_bytes)
            (assets_dir / "icon.svg").write_bytes(svg_bytes)

            with mock.patch.object(
                bridge_server, "_resolve_ui_dir", return_value=ui_dir
            ):
                s_png, h_png, b_png = self._get(
                    "/assets/logo.png?v=1", headers={"Accept-Encoding": "gzip"}
                )
                self.assertEqual(s_png, 200)
                self.assertIsNone(h_png.get("Content-Encoding"))
                self.assertEqual(b_png, png_bytes)
                self.assertTrue(h_png.get("ETag"))
                self.assertEqual(
                    h_png.get("Cache-Control"),
                    "public, max-age=31536000, immutable",
                )

                s_svg, h_svg, b_svg = self._get(
                    "/assets/icon.svg?v=1", headers={"Accept-Encoding": "gzip"}
                )
                self.assertEqual(s_svg, 200)
                self.assertEqual(h_svg.get("Content-Encoding"), "gzip")
                self.assertEqual(gzip.decompress(b_svg), svg_bytes)
                self.assertLess(len(b_svg), len(svg_bytes))

    def test_mtime_invalidation_and_cache_reuse_without_recompression(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ui_dir = Path(tmpdir)
            app_js = ui_dir / "app.js"
            v1_content = b"console.log('version-one');" * 100
            v2_content = b"console.log('version-two-updated-payload');" * 120
            app_js.write_bytes(v1_content)

            with (
                mock.patch.object(
                    bridge_server, "_resolve_ui_dir", return_value=ui_dir
                ),
                mock.patch.object(
                    bridge_server.gzip, "compress", wraps=gzip.compress
                ) as compress_spy,
            ):
                s1, h1, b1 = self._get("/app.js", headers={"Accept-Encoding": "gzip"})
                self.assertEqual(s1, 200)
                self.assertEqual(gzip.decompress(b1), v1_content)
                etag1 = h1.get("ETag")
                self.assertTrue(etag1)
                self.assertEqual(compress_spy.call_count, 1)

                # Repeat request hits mtime-keyed cache without re-compressing
                s2, h2, b2 = self._get("/app.js", headers={"Accept-Encoding": "gzip"})
                self.assertEqual(s2, 200)
                self.assertEqual(h2.get("ETag"), etag1)
                self.assertEqual(b2, b1)
                self.assertEqual(compress_spy.call_count, 1)

                # Modify file on disk and advance mtime_ns
                app_js.write_bytes(v2_content)
                st_now = os.stat(app_js)
                os.utime(
                    app_js, ns=(st_now.st_atime_ns, st_now.st_mtime_ns + 5_000_000_000)
                )

                # Old ETag no longer returns 304; new ETag and new gzipped bytes returned
                s3, h3, b3 = self._get(
                    "/app.js",
                    headers={"Accept-Encoding": "gzip", "If-None-Match": etag1},
                )
                self.assertEqual(s3, 200)
                self.assertNotEqual(h3.get("ETag"), etag1)
                self.assertEqual(gzip.decompress(b3), v2_content)
                self.assertEqual(compress_spy.call_count, 2)

    def test_gzip_cache_respects_max_entry_bound(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            with (
                mock.patch.object(bridge_server, "_STATIC_GZIP_CACHE_MAX_ENTRIES", 3),
                bridge_server._STATIC_GZIP_CACHE_LOCK,
            ):
                bridge_server._STATIC_GZIP_CACHE.clear()

            with mock.patch.object(bridge_server, "_STATIC_GZIP_CACHE_MAX_ENTRIES", 3):
                for idx in range(5):
                    f = tmp_path / f"f_{idx}.js"
                    f.write_bytes(f"const x = {idx};\n".encode() * 20)
                    st = os.stat(f)
                    bridge_server._get_cached_gzip_bytes(
                        f.resolve(), st.st_mtime_ns, st.st_size
                    )
                with bridge_server._STATIC_GZIP_CACHE_LOCK:
                    self.assertLessEqual(len(bridge_server._STATIC_GZIP_CACHE), 3)

    def test_generated_images_remains_token_gated(self) -> None:
        status, _, _ = self._get(
            "/generated_images/example.png", headers={"Accept-Encoding": "gzip"}
        )
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
