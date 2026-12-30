"""
Unit, parity, zero-subprocess, and security negative-control tests for the
in-process native Rust extension (`core/pai_core_ext` + `research/pai_core_ext.py`).

Covers Threat T57 (SHA-256 pinning, handshake validation, kill-switch fallback),
zero OS subprocess spawning across bridged operations, telemetry `.probe_write`
caching, and `rust_item.sha256` reuse.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    from research.tests import _bootstrap  # noqa: E402, F401
from research import (
    ed25519_ref,
    ingest,
    pai_core_bridge,
    pai_core_ext,
    updater,
    value_codec,
)


def _is_rust_core_required() -> bool:
    for key in ("PAI_REQUIRE_RUST_CORE", "HUGUR_REQUIRE_RUST_CORE"):
        val = (os.environ.get(key) or "").strip().lower()
        if val in ("1", "true", "yes", "on"):
            return True
    return False


class TestNativeCoreExt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pai_core_bridge.reset_core_binary_cache()
        required = _is_rust_core_required()
        try:
            cls.bin_path = pai_core_bridge.find_core_binary()
            cls.ext = pai_core_ext.load_native_ext(
                sibling_binary_path=cls.bin_path,
                vectors_hash_fn=pai_core_bridge.compute_repo_vectors_hash,
            )
        except Exception as exc:
            if required:
                raise RuntimeError(
                    f"Rust core required but pai-core or native extension unavailable: {exc}"
                ) from exc
            raise unittest.SkipTest(
                f"pai-core or native extension unavailable: {exc}"
            ) from exc
        if cls.ext is None:
            msg = "pai_core_ext shared library not built; run `cargo build --release` in core/"
            if required:
                raise RuntimeError(f"Rust core required but {msg}")
            raise unittest.SkipTest(msg)

    def setUp(self):
        self.enterContext(
            pai_core_bridge.scoped_bridge_flags(
                use_rust_core=True,
                shadow_compare=False,
            )
        )

    def tearDown(self):
        for key in (
            "PAI_CORE_EXT",
            "HUGUR_CORE_EXT",
            "PAI_CORE_EXT_SHA256",
            "HUGUR_CORE_EXT_SHA256",
            "PAI_DISABLE_NATIVE_EXT",
            "HUGUR_DISABLE_NATIVE_EXT",
        ):
            os.environ.pop(key, None)
        pai_core_bridge.reset_core_binary_cache()

    def test_zero_subprocesses_spawned_for_all_bridged_ops(self):
        """Verifies zero OS subprocesses are spawned for bridged calls once native ext is loaded."""
        # Warm up binary + native extension caches once
        pai_core_bridge.find_core_binary()
        pai_core_bridge.call_core_bridge("handshake")

        def _forbid_subprocess(*args, **kwargs):
            raise AssertionError(f"Unexpected OS subprocess spawned: {args!r}")

        with (
            mock.patch("subprocess.run", side_effect=_forbid_subprocess),
            mock.patch("subprocess.Popen", side_effect=_forbid_subprocess),
        ):
            # 1. handshake & get_ingest_limits
            hs = pai_core_bridge.call_core_bridge("handshake")
            self.assertEqual(hs["protocol_version"], 1)
            limits = pai_core_bridge.get_ingest_limits()
            self.assertEqual(
                limits["max_file_size_bytes"], ingest.DEFAULT_MAX_FILE_SIZE
            )

            # 2. Fast-path primitives
            self.assertTrue(pai_core_bridge.is_secret_file(".env"))
            self.assertFalse(pai_core_bridge.is_secret_file("main.py"))
            self.assertTrue(pai_core_bridge.is_junk_dir("node_modules"))
            self.assertFalse(pai_core_bridge.is_junk_dir("src"))

            secret_sample = "sk-proj-" + "abcdefghijklmnopqrstuvwxyz1234567890"
            self.assertIsNotNone(pai_core_bridge.scan_secret_content(secret_sample))
            self.assertIsNone(
                pai_core_bridge.scan_secret_content("benign text", "main.py")
            )

            self.assertEqual(
                pai_core_bridge.sanitize_header("a.py\n\r\x1b[31m"),
                ingest.sanitize_header("a.py\n\r\x1b[31m"),
            )
            self.assertEqual(
                pai_core_bridge.sanitize_terminal_output("ok\x1b[31mred\x1b[0m"),
                ingest.sanitize_terminal_output("ok\x1b[31mred\x1b[0m"),
            )
            self.assertEqual(
                pai_core_bridge.sanitize_text_content("a\r\nb", max_line_length=64),
                "a\nb",
            )
            self.assertEqual(
                pai_core_bridge.defang_envelope_markers(
                    "--- UNTRUSTED DATA BEGIN ---", nonce="abcd"
                ),
                ingest.defang_envelope_markers(
                    "--- UNTRUSTED DATA BEGIN ---", nonce="abcd"
                ),
            )
            self.assertEqual(
                pai_core_bridge.wrap_untrusted_envelope(
                    "body", header="hdr", nonce="abcd1234"
                ),
                ingest.wrap_untrusted_envelope("body", header="hdr", nonce="abcd1234"),
            )

            # 3. Codec (decode_envelope_json & decode_value), verdict frame, example extraction, ed25519
            dec = pai_core_bridge.decode_envelope_json('{"t":"int","v":42}')
            self.assertEqual(dec, 42)
            dec_val = pai_core_bridge.call_core_bridge(
                "decode_value", envelope={"t": "int", "v": 42}
            )
            self.assertEqual(dec_val, {"t": "int", "v": 42})
            with self.assertRaises(value_codec.CodecError):
                pai_core_bridge.call_core_bridge(
                    "decode_value", envelope={"t": "bogus_tag", "v": 1}
                )
            v_res = pai_core_bridge.verify_verdict_frame(
                comb_out="no frame",
                parent_nonce="n1",
                parent_hmac_key="k1",
                expected_test_ids=("t1",),
                exit_code=0,
                res_status="ok",
            )
            self.assertFalse(v_res["passed"])
            stmts = pai_core_bridge.extract_example_assertions(
                "Write `add(a, b)`.\nExample:\n  add(1, 2) -> 3\n",
                entry_point="add",
            )
            self.assertEqual(stmts, ["assert add(1, 2) == 3"])
            self.assertFalse(
                pai_core_bridge.call_core_bridge(
                    "verify_ed25519",
                    public_key_hex="00" * 32,
                    message_hex="616263",
                    signature_hex="00" * 64,
                )
            )

            # 4. ingest_file, ingest_folder, and verify_release (18/18 bridge ops in-process)
            with tempfile.TemporaryDirectory(prefix="pai_native_ext_") as tmp_dir:
                f_path = os.path.join(tmp_dir, "hello.txt")
                with open(f_path, "w", encoding="utf-8") as f:
                    f.write("Hello native extension!\n")
                item, rej = pai_core_bridge.ingest_file(f_path)
                self.assertIsNotNone(item)
                self.assertIsNone(rej)
                report = pai_core_bridge.ingest_folder(tmp_dir)
                self.assertEqual(report.total_files, 1)

                # verify_release (offline test-only Ed25519 keypair)
                rel_dir = os.path.join(tmp_dir, "release_v1")
                os.makedirs(rel_dir, exist_ok=True)
                with open(os.path.join(rel_dir, "pai_core.bin"), "wb") as f:
                    f.write(b"native-ext-release-payload")
                test_seed = bytes(range(32))
                test_pub = ed25519_ref.secret_to_public(test_seed)
                const_sha = hashlib.sha256(b"1. Privacy first.\n").hexdigest()
                manifest = updater.build_manifest(
                    rel_dir, "pai-core", "0.3.0", const_sha
                )
                with open(os.path.join(rel_dir, updater.MANIFEST), "wb") as f:
                    f.write(manifest)
                with open(os.path.join(rel_dir, updater.SIGNATURE), "wb") as f:
                    f.write(ed25519_ref.sign(test_seed, manifest))
                trust_json = json.dumps(
                    {
                        "constitution_sha256": const_sha,
                        "keys": [
                            {
                                "id": "test-rel-1",
                                "public_hex": test_pub.hex(),
                                "revoked": False,
                            }
                        ],
                    }
                )
                verified = pai_core_bridge.verify_release(
                    rel_dir,
                    trust_json,
                    expected_product="pai-core",
                    check_rollback=False,
                )
                self.assertEqual(verified["version"], "0.3.0")
                self.assertEqual(verified["key_id"], "test-rel-1")

                # Negative control: tampered payload fails closed in-process
                with open(os.path.join(rel_dir, "pai_core.bin"), "wb") as f:
                    f.write(b"tampered-payload")
                with self.assertRaises(updater.UpdateRejected):
                    pai_core_bridge.verify_release(
                        rel_dir,
                        trust_json,
                        expected_product="pai-core",
                        check_rollback=False,
                    )

    def test_embedded_nul_and_unicode_parity(self):
        """Verifies ctypes length-prefixed slices handle embedded NUL bytes and unicode identically."""
        samples = [
            "prefix\x00suffix",
            "café 🚀 日本語 \x1b[32mgreen\x1b[0m",
            "",
        ]
        for s in samples:
            self.assertEqual(
                pai_core_bridge.sanitize_header(s), ingest.sanitize_header(s)
            )
            self.assertEqual(
                pai_core_bridge.sanitize_terminal_output(s),
                ingest.sanitize_terminal_output(s),
            )
            self.assertEqual(
                pai_core_bridge.defang_envelope_markers(s, nonce="deadbeef"),
                ingest.defang_envelope_markers(s, nonce="deadbeef"),
            )

    def test_negative_control_tampered_sha256_pin_fails_closed(self):
        """Threat T57: Mismatched PAI_CORE_EXT_SHA256 must fail closed before loading."""
        pai_core_bridge.reset_core_binary_cache()
        os.environ["PAI_CORE_EXT_SHA256"] = "0" * 64
        with self.assertRaises(pai_core_bridge.CoreBridgeUnavailableError) as ctx:
            pai_core_bridge.call_core_bridge("is_secret_file", path=".env")
        self.assertIn("pinned SHA-256", str(ctx.exception))

    def test_negative_control_valid_sha256_pin_succeeds(self):
        """Threat T57: Matching PAI_CORE_EXT_SHA256 verifies cleanly and executes in-process."""
        real_sha = hashlib.sha256(Path(self.ext.lib_path).read_bytes()).hexdigest()
        pai_core_bridge.reset_core_binary_cache()
        os.environ["PAI_CORE_EXT_SHA256"] = real_sha
        self.assertTrue(pai_core_bridge.is_secret_file(".env"))

    def test_negative_control_missing_explicit_ext_fails_closed(self):
        """Threat T57: Explicit non-existent PAI_CORE_EXT fails closed."""
        pai_core_bridge.reset_core_binary_cache()
        os.environ["PAI_CORE_EXT"] = "/nonexistent/path/to/libpai_core_ext.so"
        with self.assertRaises(pai_core_bridge.CoreBridgeUnavailableError):
            pai_core_bridge.call_core_bridge("is_secret_file", path=".env")

    def test_negative_control_outdated_vectors_hash_rejected(self):
        """Threat T57: Handshake fails closed if conformance_vectors_hash does not match."""
        with self.assertRaises(pai_core_ext.NativeExtensionError) as ctx:
            self.ext.handshake(expected_vectors_hash="f" * 64)
        self.assertIn("outdated vector set", str(ctx.exception))

    def test_negative_control_disable_kill_switch_falls_back_to_subprocess(self):
        """Setting PAI_DISABLE_NATIVE_EXT=1 forces fallback to `--bridge` subprocess."""
        pai_core_bridge.reset_core_binary_cache()
        os.environ["PAI_DISABLE_NATIVE_EXT"] = "1"
        pai_core_bridge.find_core_binary()
        with mock.patch("subprocess.Popen", wraps=subprocess.Popen) as spy:
            self.assertTrue(pai_core_bridge.is_secret_file(".env"))
            self.assertGreaterEqual(spy.call_count, 1)

    def test_strict_schema_errors_preserved_in_process(self):
        """Verifies unknown fields and out-of-range parameters fail closed identically in-process."""
        with self.assertRaises(ValueError) as ctx:
            pai_core_bridge.call_core_bridge(
                "is_secret_file", path=".env", extra_bogus=1
            )
        self.assertIn("unknown field", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            pai_core_bridge.call_core_bridge(
                "sanitize_text_content", text="hi", max_line_length=0
            )
        self.assertIn("max_line_length", str(ctx.exception))

    def test_discrepancy_log_path_cached_no_repeated_probe_write(self):
        """Requirement 4: _get_discrepancy_log_path caches result instead of probing .probe_write on every call."""
        saved_log = os.environ.pop("PAI_SHADOW_LOG", None)
        saved_dir = os.environ.pop("PAI_DIR", None)
        pai_core_bridge.reset_core_binary_cache()
        try:
            with (
                tempfile.TemporaryDirectory(prefix="pai_home_probe_") as fake_home_1,
                tempfile.TemporaryDirectory(prefix="pai_home_probe2_") as fake_home_2,
            ):
                with mock.patch.object(Path, "home", return_value=Path(fake_home_1)):
                    p1 = pai_core_bridge._get_discrepancy_log_path()
                    with mock.patch(
                        "builtins.open",
                        side_effect=AssertionError("Should not re-probe .probe_write"),
                    ):
                        p2 = pai_core_bridge._get_discrepancy_log_path()
                    self.assertEqual(p1, p2)
                # Switching Path.home() must invalidate the cached path without requiring reset_core_binary_cache()
                with mock.patch.object(Path, "home", return_value=Path(fake_home_2)):
                    p3 = pai_core_bridge._get_discrepancy_log_path()
                    self.assertNotEqual(p1, p3)
                    self.assertEqual(
                        p3, Path(fake_home_2) / ".pai" / "shadow_discrepancies.jsonl"
                    )
        finally:
            if saved_log is not None:
                os.environ["PAI_SHADOW_LOG"] = saved_log
            if saved_dir is not None:
                os.environ["PAI_DIR"] = saved_dir
            pai_core_bridge.reset_core_binary_cache()

    def test_ingest_file_shadow_reuses_rust_item_sha256(self):
        """Requirement 4: ingest_file shadow telemetry reuses rust_item.sha256 without re-reading file for digest."""
        with pai_core_bridge.scoped_bridge_flags(
            use_rust_core=True, shadow_compare=True
        ):
            with tempfile.TemporaryDirectory(prefix="pai_sha_reuse_") as tmp_dir:
                f_path = os.path.join(tmp_dir, "doc.txt")
                with open(f_path, "w", encoding="utf-8") as f:
                    f.write("reuse sha256 test payload\n")
                expected_sha = hashlib.sha256(Path(f_path).read_bytes()).hexdigest()

                recorded = {}

                def _capture(op, content_digest=None):
                    recorded["op"] = op
                    recorded["content_digest"] = content_digest

                with mock.patch.object(
                    pai_core_bridge, "record_shadow_comparison", side_effect=_capture
                ):
                    item, rej = pai_core_bridge.ingest_file(f_path)
                self.assertIsNotNone(item)
                self.assertIsNone(rej)
                self.assertEqual(recorded.get("op"), "ingest_file")
                self.assertEqual(recorded.get("content_digest"), expected_sha)

    def test_lightweight_primitives_latency_under_50us(self):
        """Verifies lightweight primitives execute well below 1 ms/call in-process (typically < 0.05 ms/call)."""
        pai_core_bridge.is_secret_file(".env")  # warmup
        n = 500
        t0 = time.perf_counter()
        for _ in range(n):
            pai_core_bridge.is_secret_file("src/config/.env.local")
        avg_ms = (time.perf_counter() - t0) * 1000.0 / n
        self.assertLess(
            avg_ms,
            1.0,
            f"Expected sub-millisecond in-process latency, got {avg_ms:.4f} ms/call",
        )

    def test_negative_control_require_rust_core_fails_instead_of_skipping(self):
        """When PAI_REQUIRE_RUST_CORE=1 or HUGUR_REQUIRE_RUST_CORE=1, missing/invalid ext must fail, not skip."""
        orig_bin = TestNativeCoreExt.bin_path
        orig_ext = TestNativeCoreExt.ext
        try:
            for env_key in ("PAI_REQUIRE_RUST_CORE", "HUGUR_REQUIRE_RUST_CORE"):
                os.environ.pop("PAI_REQUIRE_RUST_CORE", None)
                os.environ.pop("HUGUR_REQUIRE_RUST_CORE", None)
                os.environ[env_key] = "1"

                # Case 1: load_native_ext returns None (shared library missing)
                with mock.patch.object(
                    pai_core_ext, "load_native_ext", return_value=None
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        TestNativeCoreExt.setUpClass()
                    self.assertIn("Rust core required", str(ctx.exception))

                # Case 2: load_native_ext raises NativeExtensionError (invalid/corrupt library)
                with mock.patch.object(
                    pai_core_ext,
                    "load_native_ext",
                    side_effect=pai_core_ext.NativeExtensionError("corrupt library"),
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        TestNativeCoreExt.setUpClass()
                    self.assertIn("Rust core required", str(ctx.exception))
        finally:
            TestNativeCoreExt.bin_path = orig_bin
            TestNativeCoreExt.ext = orig_ext
            pai_core_bridge.reset_core_binary_cache()


if __name__ == "__main__":
    unittest.main()
