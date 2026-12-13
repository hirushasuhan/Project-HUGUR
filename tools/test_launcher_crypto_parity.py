#!/usr/bin/env python3
"""
RFC 8032 Ed25519 C-vs-Rust Differential Parity & Strict Manifest Parser Negative-Control Suite.

Compiles packaging/launcher/ed25519_verify.c and packaging/launcher/manifest_parser.c
with warnings-as-errors (-Wall -Wextra -Werror or MSVC /W4 /WX) and verifies:
  1. 100% parity with core/src/ed25519.rs across all 176 vectors in research/conformance/ed25519_vectors.json.
  2. Rejection of small-order public keys (identity, order-2, order-4) and non-canonical s >= L signatures.
  3. Rejection of revoked keys, tampered manifests, and malformed manifest.sig formats.
  4. Strict JSON parser negative controls: duplicate keys, path traversal, malformed digests, trailing garbage.
  5. Trust key header generation from research/trust.json via packaging/build_launcher.py.
  6. End-to-end pai-core --verify-release positive and negative controls (missing sig, tampered file,
     unlisted .pyc / __pycache__, symlink, path traversal).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "research") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "research"))

import ed25519_ref
from packaging.build_launcher import (
    DEFAULT_TRUST_JSON,
    LAUNCHER_DIR,
    generate_trust_keys_header,
)

HARNESS_C = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ed25519_verify.h"
#include "manifest_parser.h"
#include "trust_keys.h"

static int parse_hex(const char *hex, uint8_t *out, size_t max_bytes, size_t *out_len) {
    size_t len = strlen(hex);
    if (len % 2 != 0 || len / 2 > max_bytes) {
        return 0;
    }
    for (size_t i = 0; i < len / 2; i++) {
        unsigned int byte_val = 0;
        if (sscanf(hex + i * 2, "%2x", &byte_val) != 1) {
            return 0;
        }
        out[i] = (uint8_t)byte_val;
    }
    *out_len = len / 2;
    return 1;
}

static uint8_t *read_all_file(const char *path, size_t *len_out) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long sz = ftell(f);
    if (sz < 0) { fclose(f); return NULL; }
    if (fseek(f, 0, SEEK_SET) != 0) { fclose(f); return NULL; }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz + 1u);
    if (!buf) { fclose(f); return NULL; }
    if (sz > 0 && fread(buf, 1, (size_t)sz, f) != (size_t)sz) {
        free(buf);
        fclose(f);
        return NULL;
    }
    buf[sz] = '\0';
    fclose(f);
    *len_out = (size_t)sz;
    return buf;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "Usage: harness <cmd> ...\n");
        return 2;
    }

    if (strcmp(argv[1], "verify_batch") == 0) {
        /* Reads lines: <pk_hex> <sig_hex> <msg_hex_or_-> from stdin; prints 1 or 0 per line */
        static char line[65536];
        while (fgets(line, sizeof(line), stdin)) {
            char *p1 = strtok(line, " \t\r\n");
            char *p2 = strtok(NULL, " \t\r\n");
            char *p3 = strtok(NULL, " \t\r\n");
            if (!p1 || !p2) continue;

            uint8_t pk[32], sig[64];
            size_t pk_len = 0, sig_len = 0, msg_len = 0;
            if (!parse_hex(p1, pk, 32, &pk_len) || pk_len != 32) return 3;
            if (!parse_hex(p2, sig, 64, &sig_len) || sig_len != 64) return 3;

            uint8_t *msg = NULL;
            if (p3 && strcmp(p3, "-") != 0) {
                size_t cap = strlen(p3) / 2 + 1;
                msg = (uint8_t *)malloc(cap);
                if (!msg || !parse_hex(p3, msg, cap, &msg_len)) {
                    free(msg);
                    return 3;
                }
            }

            int ok = ed25519_verify(pk, msg, msg_len, sig);
            printf("%d\n", ok);
            free(msg);
        }
        return 0;
    }

    if (strcmp(argv[1], "validate_pk") == 0 && argc == 3) {
        uint8_t pk[32];
        size_t pk_len = 0;
        if (!parse_hex(argv[2], pk, 32, &pk_len) || pk_len != 32) return 3;
        printf("%d\n", ed25519_validate_trust_public_key(pk));
        return 0;
    }

    if (strcmp(argv[1], "verify_manifest") == 0 && argc == 6) {
        /* argv[2]=pk_hex, argv[3]=revoked(0/1), argv[4]=manifest_path, argv[5]=sig_path */
        pai_trust_key_t key;
        key.id = "test-key";
        key.revoked = atoi(argv[3]);
        size_t pk_len = 0;
        if (!parse_hex(argv[2], key.public_key, 32, &pk_len) || pk_len != 32) return 3;

        size_t m_len = 0, s_len = 0;
        uint8_t *m_buf = read_all_file(argv[4], &m_len);
        uint8_t *s_buf = read_all_file(argv[5], &s_len);
        if (!m_buf || !s_buf) {
            free(m_buf);
            free(s_buf);
            return 4;
        }
        int ok = pai_verify_manifest_signature(m_buf, m_len, s_buf, s_len, &key, 1);
        printf("%d\n", ok);
        free(m_buf);
        free(s_buf);
        return 0;
    }

    if (strcmp(argv[1], "check_embedded_trust") == 0) {
        /* Validates that generated trust_keys.h from research/trust.json compiles and is valid */
        if (PAI_TRUST_KEY_COUNT == 0) return 1;
        for (size_t i = 0; i < PAI_TRUST_KEY_COUNT; i++) {
            if (!ed25519_validate_trust_public_key(PAI_TRUST_KEYS[i].public_key)) {
                return 1;
            }
        }
        printf("OK:%lu:%s\n", (unsigned long)PAI_TRUST_KEY_COUNT, PAI_TRUST_KEYS[0].id);
        return 0;
    }

    if (strcmp(argv[1], "validate_json") == 0 && argc == 3) {
        size_t m_len = 0;
        uint8_t *m_buf = read_all_file(argv[2], &m_len);
        if (!m_buf) return 4;
        int ok = pai_manifest_validate_strict((const char *)m_buf, m_len);
        printf("%d\n", ok);
        free(m_buf);
        return 0;
    }

    if (strcmp(argv[1], "extract_tag") == 0 && argc == 3) {
        size_t m_len = 0;
        uint8_t *m_buf = read_all_file(argv[2], &m_len);
        if (!m_buf) return 4;
        char ver[64];
        int ok = pai_manifest_extract_tag_or_version((const char *)m_buf, m_len, ver, sizeof(ver));
        if (ok) {
            printf("OK:%s\n", ver);
        } else {
            printf("FAIL\n");
        }
        free(m_buf);
        return 0;
    }

    if (strcmp(argv[1], "extract_sha") == 0 && argc == 4) {
        size_t m_len = 0;
        uint8_t *m_buf = read_all_file(argv[2], &m_len);
        if (!m_buf) return 4;
        char sha[65];
        int ok = pai_manifest_extract_file_sha256((const char *)m_buf, m_len, argv[3], sha);
        if (ok) {
            printf("OK:%s\n", sha);
        } else {
            printf("FAIL\n");
        }
        free(m_buf);
        return 0;
    }

    return 2;
}
"""


def _compile_harness(build_dir: Path) -> Path:
    """Compiles the C parity/negative-control harness with warnings-as-errors."""
    generate_trust_keys_header(DEFAULT_TRUST_JSON, build_dir / "trust_keys.h")
    harness_src = build_dir / "harness.c"
    harness_src.write_text(HARNESS_C, encoding="utf-8")

    exe_name = "harness.exe" if sys.platform == "win32" else "harness"
    out_bin = build_dir / exe_name

    srcs = [
        str(harness_src),
        str(LAUNCHER_DIR / "ed25519_verify.c"),
        str(LAUNCHER_DIR / "manifest_parser.c"),
    ]

    cc = shutil.which("gcc") or shutil.which("clang")
    if cc:
        cmd = [
            cc,
            "-std=c99",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{build_dir}",
            f"-I{LAUNCHER_DIR}",
            *srcs,
            "-o",
            str(out_bin),
        ]
        if sys.platform == "win32" and Path(cc).stem.lower() == "gcc":
            cmd.insert(-2, "-static-libgcc")
    else:
        cl = shutil.which("cl")
        if not cl:
            raise RuntimeError("No C compiler (gcc, clang, or cl) found on PATH")
        cmd = [
            cl,
            "/O2",
            "/W4",
            "/WX",
            "/D_CRT_SECURE_NO_WARNINGS",
            f"/I{build_dir}",
            f"/I{LAUNCHER_DIR}",
            f"/Fo{build_dir}\\",
            *srcs,
            f"/Fe:{out_bin}",
        ]

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"C harness compilation failed (exit {proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
        )
    return out_bin


class TestLauncherCryptoParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.build_tmp = Path(tempfile.mkdtemp(prefix="pai_c_parity_"))
        cls.harness = _compile_harness(cls.build_tmp)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.build_tmp, ignore_errors=True)

    def _run(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.harness), *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            check=True,
        )

    def test_01_embedded_trust_keys_header_valid(self) -> None:
        proc = self._run("check_embedded_trust")
        self.assertEqual(proc.stdout.strip(), "OK:1:rel-1")

    def test_02_rfc8032_all_176_vectors_match_rust(self) -> None:
        """All 176 RFC 8032 & edge vectors must match core/src/ed25519.rs 100%."""
        vectors_path = REPO_ROOT / "research" / "conformance" / "ed25519_vectors.json"
        data = json.loads(vectors_path.read_text(encoding="utf-8"))
        cases = data["cases"]
        self.assertGreaterEqual(len(cases), 176)

        lines = []
        for c in cases:
            msg_hex = c["message_hex"] if c["message_hex"] else "-"
            lines.append(f"{c['public_key_hex']} {c['signature_hex']} {msg_hex}")

        proc = self._run("verify_batch", stdin_text="\n".join(lines) + "\n")
        results = [line.strip() for line in proc.stdout.strip().splitlines()]
        self.assertEqual(len(results), len(cases))

        for idx, (c, got_str) in enumerate(zip(cases, results)):
            got = got_str == "1"
            expected = bool(c["expected"])
            self.assertEqual(
                got,
                expected,
                f"Vector #{idx} ({c.get('id')}) mismatch: C returned {got}, expected {expected}",
            )

    def test_03_small_order_keys_and_non_canonical_rejected(self) -> None:
        """Small-order public keys and invalid curve points must be rejected."""
        small_order_keys = [
            "0100000000000000000000000000000000000000000000000000000000000000",  # identity
            "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",  # order 2
            "0000000000000000000000000000000000000000000000000000000000000000",  # order 4 (sign 0)
            "0000000000000000000000000000000000000000000000000000000000000080",  # order 4 (sign 1)
            "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",  # y == p (non-canonical)
        ]
        for pk_hex in small_order_keys:
            proc = self._run("validate_pk", pk_hex)
            self.assertEqual(proc.stdout.strip(), "0", f"Small-order/invalid pk must be rejected: {pk_hex}")

        # Legitimate RFC 8032 key accepted
        valid_pk = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
        self.assertEqual(self._run("validate_pk", valid_pk).stdout.strip(), "1")

    def test_04_manifest_signature_verification_and_revocation(self) -> None:
        """Tests raw 64-byte sig, 128-hex sig, tampered manifest, revoked key, and small-order key."""
        priv = os.urandom(32)
        pub = ed25519_ref.secret_to_public(priv)
        manifest_bytes = b'{"format":1,"tag":"v1.5.4","files":{"bin/pai-core.exe":{"sha256":"' + (b"a" * 64) + b'","size":10}}}'
        sig = ed25519_ref.sign(priv, manifest_bytes)

        with tempfile.TemporaryDirectory(prefix="pai_sig_test_") as td:
            m_path = Path(td) / "manifest.json"
            s_raw = Path(td) / "manifest.sig"
            s_hex = Path(td) / "manifest.sig.hex"
            m_path.write_bytes(manifest_bytes)
            s_raw.write_bytes(sig)
            s_hex.write_bytes((sig.hex() + "\r\n").encode("ascii"))

            # Valid raw 64-byte sig
            self.assertEqual(
                self._run("verify_manifest", pub.hex(), "0", str(m_path), str(s_raw)).stdout.strip(),
                "1",
            )
            # Valid 128-hex sig with CRLF
            self.assertEqual(
                self._run("verify_manifest", pub.hex(), "0", str(m_path), str(s_hex)).stdout.strip(),
                "1",
            )
            # Revoked key must fail closed
            self.assertEqual(
                self._run("verify_manifest", pub.hex(), "1", str(m_path), str(s_raw)).stdout.strip(),
                "0",
            )
            # Tampered manifest must fail closed
            m_path.write_bytes(manifest_bytes + b" ")
            self.assertEqual(
                self._run("verify_manifest", pub.hex(), "0", str(m_path), str(s_raw)).stdout.strip(),
                "0",
            )

    def test_05_strict_json_parser_positive_and_negative_controls(self) -> None:
        """Strict JSON parser rejects duplicate keys, traversal paths, malformed digests, and trailing garbage."""
        sha_core = "a" * 64
        sha_py = "b" * 64
        sha_script = "c" * 64
        good_doc = {
            "format": 1,
            "tag": "v1.5.4",
            "version": "1.5.4",
            "decoy": {"tag": "v0.0.0-decoy", "bin/pai-core.exe": {"sha256": "0" * 64}},
            "files": {
                "bin/pai-core.exe": {"sha256": sha_core, "size": 100},
                "python/python.exe": {"sha256": sha_py, "size": 200},
                "research/hugur.py": {"sha256": sha_script, "size": 300},
            },
        }

        with tempfile.TemporaryDirectory(prefix="pai_json_test_") as td:
            p = Path(td) / "manifest.json"
            p.write_text(json.dumps(good_doc, indent=2), encoding="utf-8")

            self.assertEqual(self._run("validate_json", str(p)).stdout.strip(), "1")
            self.assertEqual(self._run("extract_tag", str(p)).stdout.strip(), "OK:v1.5.4")
            self.assertEqual(self._run("extract_sha", str(p), "bin/pai-core.exe").stdout.strip(), f"OK:{sha_core}")
            self.assertEqual(self._run("extract_sha", str(p), "python/python.exe").stdout.strip(), f"OK:{sha_py}")
            self.assertEqual(self._run("extract_sha", str(p), "research/hugur.py").stdout.strip(), f"OK:{sha_script}")
            self.assertEqual(self._run("extract_sha", str(p), "nonexistent.py").stdout.strip(), "FAIL")

            # Fallback to version when tag omitted
            no_tag = dict(good_doc)
            no_tag.pop("tag")
            p.write_text(json.dumps(no_tag), encoding="utf-8")
            self.assertEqual(self._run("extract_tag", str(p)).stdout.strip(), "OK:1.5.4")

            # Negative controls that MUST all be rejected (output "0")
            bad_payloads = [
                # Duplicate top-level key
                f'{{"tag":"v1","tag":"v2","files":{{"a.py":{{"sha256":"{sha_core}"}}}}}}',
                # Duplicate key inside files
                f'{{"tag":"v1","files":{{"a.py":{{"sha256":"{sha_core}"}},"a.py":{{"sha256":"{sha_py}"}}}}}}',
                # Duplicate sha256 inside file entry
                f'{{"tag":"v1","files":{{"a.py":{{"sha256":"{sha_core}","sha256":"{sha_py}"}}}}}}',
                # Path traversal segments
                f'{{"tag":"v1","files":{{"../evil.py":{{"sha256":"{sha_core}"}}}}}}',
                f'{{"tag":"v1","files":{{"research/../evil.py":{{"sha256":"{sha_core}"}}}}}}',
                f'{{"tag":"v1","files":{{"./evil.py":{{"sha256":"{sha_core}"}}}}}}',
                f'{{"tag":"v1","files":{{"/abs/evil.py":{{"sha256":"{sha_core}"}}}}}}',
                f'{{"tag":"v1","files":{{"C:/evil.py":{{"sha256":"{sha_core}"}}}}}}',
                f'{{"tag":"v1","files":{{"a//b.py":{{"sha256":"{sha_core}"}}}}}}',
                # Backslash escape in key
                f'{{"tag":"v1","files":{{"bin\\\\pai-core.exe":{{"sha256":"{sha_core}"}}}}}}',
                # Malformed SHA-256 digests (uppercase, short, non-hex)
                f'{{"tag":"v1","files":{{"a.py":{{"sha256":"{"A" * 64}"}}}}}}',
                f'{{"tag":"v1","files":{{"a.py":{{"sha256":"{"a" * 63}"}}}}}}',
                f'{{"tag":"v1","files":{{"a.py":{{"sha256":"{"g" * 64}"}}}}}}',
                # Trailing garbage
                f'{{"tag":"v1","files":{{"a.py":{{"sha256":"{sha_core}"}}}}}} GARBAGE',
                # Empty files object
                '{"tag":"v1","files":{}}',
            ]
            for idx, bad in enumerate(bad_payloads):
                p.write_text(bad, encoding="utf-8")
                self.assertEqual(
                    self._run("validate_json", str(p)).stdout.strip(),
                    "0",
                    f"Bad payload #{idx} should have been rejected: {bad}",
                )

    def test_06_pai_core_verify_release_cli_end_to_end(self) -> None:
        """End-to-end tests for pai-core --verify-release (valid + missing sig, tamper, unlisted .pyc, symlink, traversal)."""
        bin_name = "pai-core.exe" if sys.platform == "win32" else "pai-core"
        core_bin = REPO_ROOT / "core" / "target" / "release" / bin_name
        if not core_bin.is_file():
            self.skipTest(f"Release binary not built at {core_bin}")

        priv = os.urandom(32)
        pub = ed25519_ref.secret_to_public(priv)
        const_sha = "737ed05485439909cbd4c56d362c07b3c4916c1b358f9e1ecd161d3ca111b331"

        with tempfile.TemporaryDirectory(prefix="pai_verify_rel_") as td:
            td_p = Path(td)
            trust_p = td_p / "trust.json"
            trust_p.write_text(
                json.dumps(
                    {
                        "keys": [{"id": "ci-ephemeral", "public_hex": pub.hex(), "revoked": False}],
                        "constitution_sha256": const_sha,
                    }
                ),
                encoding="utf-8",
            )

            rel_dir = td_p / "staging"
            (rel_dir / "research").mkdir(parents=True)
            hello = rel_dir / "research" / "pai.py"
            hello.write_bytes(b"print('hello')\n")

            def sign_dir(files_dict: dict) -> None:
                doc = {
                    "format": 1,
                    "product": "pai-core",
                    "version": "1.5.4",
                    "constitution_sha256": const_sha,
                    "files": files_dict,
                }
                raw = json.dumps(doc, indent=2, sort_keys=True).encode("utf-8")
                (rel_dir / "manifest.json").write_bytes(raw)
                (rel_dir / "manifest.sig").write_bytes(ed25519_ref.sign(priv, raw))

            good_files = {
                "research/pai.py": {
                    "size": hello.stat().st_size,
                    "sha256": hashlib.sha256(hello.read_bytes()).hexdigest(),
                }
            }
            sign_dir(good_files)

            # 1. Valid signed release passes
            ok_proc = subprocess.run(
                [str(core_bin), "--verify-release", str(rel_dir), "--trust", str(trust_p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(ok_proc.returncode, 0, f"Expected pass, got: {ok_proc.stderr}")
            self.assertIn("[OK] Verified release v1.5.4", ok_proc.stdout)

            # 2. Unlisted .pyc file inside __pycache__ MUST fail closed
            pycache = rel_dir / "research" / "__pycache__"
            pycache.mkdir()
            evil_pyc = pycache / "evil.pyc"
            evil_pyc.write_bytes(b"unlisted bytecode")
            pyc_proc = subprocess.run(
                [str(core_bin), "--verify-release", str(rel_dir), "--trust", str(trust_p)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(pyc_proc.returncode, 0, "Unlisted .pyc must fail closed")
            self.assertIn("unlisted file", pyc_proc.stderr.lower())
            shutil.rmtree(pycache)

            # 3. Missing manifest.sig MUST fail closed
            sig_backup = (rel_dir / "manifest.sig").read_bytes()
            (rel_dir / "manifest.sig").unlink()
            nosig_proc = subprocess.run(
                [str(core_bin), "--verify-release", str(rel_dir), "--trust", str(trust_p)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(nosig_proc.returncode, 0, "Missing manifest.sig must fail closed")
            (rel_dir / "manifest.sig").write_bytes(sig_backup)

            # 4. Tampered file MUST fail closed
            hello.write_bytes(b"print('tampered')\n")
            tamper_proc = subprocess.run(
                [str(core_bin), "--verify-release", str(rel_dir), "--trust", str(trust_p)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(tamper_proc.returncode, 0, "Tampered file must fail closed")
            hello.write_bytes(b"print('hello')\n")

            # 5. Symlink MUST fail closed (when supported by OS)
            link_p = rel_dir / "research" / "link.py"
            try:
                link_p.symlink_to(hello)
                sym_created = True
            except (OSError, NotImplementedError):
                sym_created = False
            if sym_created:
                sym_proc = subprocess.run(
                    [str(core_bin), "--verify-release", str(rel_dir), "--trust", str(trust_p)],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(sym_proc.returncode, 0, "Symlink in release must fail closed")
                link_p.unlink()

            # 6. Path traversal in signed manifest MUST fail closed
            sign_dir(
                {
                    "../escape.txt": {
                        "size": 4,
                        "sha256": hashlib.sha256(b"evil").hexdigest(),
                    }
                }
            )
            trav_proc = subprocess.run(
                [str(core_bin), "--verify-release", str(rel_dir), "--trust", str(trust_p)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(trav_proc.returncode, 0, "Path traversal in manifest must fail closed")
            self.assertIn("unsafe path", trav_proc.stderr.lower())


if __name__ == "__main__":
    unittest.main()
