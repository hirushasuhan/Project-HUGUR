"""Offline unit tests for research/sign_release.py."""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import io
import json
import os
import secrets
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from research.tests import _bootstrap  # noqa: F401

from research import ed25519_ref, sign_release
from research.updater import MANIFEST, SIGNATURE, Updater


def _make_stdlib_crypto_backend():
    """Return a test-only (serialization, Ed25519PrivateKey) pair backed by ed25519_ref."""
    serialization = types.SimpleNamespace(
        Encoding=types.SimpleNamespace(Raw="raw"),
        PrivateFormat=types.SimpleNamespace(Raw="raw"),
        PublicFormat=types.SimpleNamespace(Raw="raw"),
        NoEncryption=lambda: None,
    )

    class _FakePublicKey:
        def __init__(self, pub: bytes) -> None:
            self._pub = pub

        def public_bytes(self, _enc, _fmt) -> bytes:
            return self._pub

    class _FakePrivateKey:
        def __init__(self, seed: bytes) -> None:
            self._seed = seed

        @classmethod
        def generate(cls) -> _FakePrivateKey:
            return cls(secrets.token_bytes(32))

        @classmethod
        def from_private_bytes(cls, data: bytes) -> _FakePrivateKey:
            if len(data) != 32:
                raise ValueError("Ed25519 private seed must be 32 bytes")
            return cls(data)

        def private_bytes(self, _enc, _fmt, _alg) -> bytes:
            return self._seed

        def public_key(self) -> _FakePublicKey:
            return _FakePublicKey(ed25519_ref.secret_to_public(self._seed))

        def sign(self, data: bytes) -> bytes:
            return ed25519_ref.sign(self._seed, data)

    return serialization, _FakePrivateKey


class TestSignRelease(unittest.TestCase):
    def _crypto_patch(self):
        return mock.patch.object(
            sign_release, "_crypto", return_value=_make_stdlib_crypto_backend()
        )

    def test_gen_key_creates_seed_file_and_prints_matching_public_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self._crypto_patch():
            key_path = Path(tmp) / "nested" / "test_release.key"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sign_release.main(["--gen-key", str(key_path)])

            self.assertEqual(rc, 0)
            self.assertTrue(key_path.is_file())
            seed_hex = key_path.read_text(encoding="ascii").strip()
            self.assertEqual(len(seed_hex), 64)
            seed_bytes = bytes.fromhex(seed_hex)
            self.assertEqual(len(seed_bytes), 32)

            if os.name != "nt":
                mode = stat.S_IMODE(os.stat(key_path).st_mode)
                self.assertEqual(mode, 0o600)

            out = buf.getvalue().strip()
            self.assertIn("PUBLIC KEY (put in trust.json):", out)
            printed_pub = out.split(":", 1)[1].strip()
            expected_pub = ed25519_ref.secret_to_public(seed_bytes).hex()
            self.assertEqual(printed_pub, expected_pub)

    def test_gen_key_refuses_to_overwrite_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self._crypto_patch():
            key_path = Path(tmp) / "existing.key"
            key_path.write_text("00" * 32, encoding="ascii")
            with self.assertRaises(SystemExit) as ctx:
                sign_release.main(["--gen-key", str(key_path)])
            self.assertIn("already exists", str(ctx.exception))
            self.assertEqual(key_path.read_text(encoding="ascii"), "00" * 32)

    def test_sign_build_produces_verifiable_manifest_and_signature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self._crypto_patch():
            root = Path(tmp)
            key_path = root / "offline_test.key"
            const_path = root / "CONSTITUTION.md"
            build_dir = root / "build"
            trust_dir = root / "trust"
            install_dir = root / "install"
            build_dir.mkdir()
            trust_dir.mkdir()
            install_dir.mkdir()

            const_bytes = b"1. Privacy first.\n2. Verify offline signatures.\n"
            const_path.write_bytes(const_bytes)
            const_sha = hashlib.sha256(const_bytes).hexdigest()

            (build_dir / "pai_core.bin").write_bytes(b"binary-payload-v1")
            (build_dir / "cfg").mkdir()
            (build_dir / "cfg" / "settings.json").write_text(
                '{"ok": true}\n', encoding="utf-8"
            )

            gen_out = io.StringIO()
            with contextlib.redirect_stdout(gen_out):
                self.assertEqual(sign_release.main(["--gen-key", str(key_path)]), 0)
            pub_hex = gen_out.getvalue().strip().split(":", 1)[1].strip()

            sign_out = io.StringIO()
            with contextlib.redirect_stdout(sign_out):
                rc = sign_release.main(
                    [
                        "--dir",
                        str(build_dir),
                        "--version",
                        "1.2.3",
                        "--product",
                        "pai-core",
                        "--constitution",
                        str(const_path),
                        "--key",
                        str(key_path),
                    ]
                )

            self.assertEqual(rc, 0)
            self.assertIn("signed pai-core 1.2.3", sign_out.getvalue())
            self.assertIn(const_sha, sign_out.getvalue())

            manifest_bytes = (build_dir / MANIFEST).read_bytes()
            sig_bytes = (build_dir / SIGNATURE).read_bytes()
            self.assertEqual(len(sig_bytes), 64)
            self.assertTrue(
                ed25519_ref.verify(bytes.fromhex(pub_hex), manifest_bytes, sig_bytes)
            )

            manifest_obj = json.loads(manifest_bytes.decode("utf-8"))
            self.assertEqual(manifest_obj["product"], "pai-core")
            self.assertEqual(manifest_obj["version"], "1.2.3")
            self.assertEqual(manifest_obj["constitution_sha256"], const_sha)
            self.assertIn("pai_core.bin", manifest_obj["files"])

            (trust_dir / "trust.json").write_text(
                json.dumps(
                    {
                        "constitution_sha256": const_sha,
                        "keys": [
                            {"id": "test-k1", "public_hex": pub_hex, "revoked": False}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            updater = Updater(trust_root=str(trust_dir), install_root=str(install_dir))
            updater.install(str(build_dir))
            self.assertEqual(updater.current_version(), "1.2.3")

    def test_missing_required_signing_arguments_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self._crypto_patch():
            err_buf = io.StringIO()
            with (
                contextlib.redirect_stderr(err_buf),
                self.assertRaises(SystemExit) as ctx,
            ):
                sign_release.main(["--dir", tmp, "--version", "1.0.0"])
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("--constitution", err_buf.getvalue())

    def test_crypto_helper_exits_cleanly_when_cryptography_missing(self) -> None:
        real_import = builtins.__import__

        def _fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name.startswith("cryptography"):
                raise ImportError("simulated missing cryptography")
            return real_import(name, globals, locals, fromlist, level)

        with (
            mock.patch.object(builtins, "__import__", side_effect=_fake_import),
            mock.patch.dict(
                sys.modules,
                {
                    k: None
                    for k in list(sys.modules)
                    if k == "cryptography" or k.startswith("cryptography.")
                },
            ),
            self.assertRaises(SystemExit) as ctx,
        ):
            sign_release._crypto()
        self.assertIn("cryptography", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
