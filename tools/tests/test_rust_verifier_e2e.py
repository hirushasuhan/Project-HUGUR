#!/usr/bin/env python3
"""
Cross-Platform End-to-End Verification Suite for Rust pai-core --verify-release and pai-launcher.

Runs on both Linux and Windows (no Windows-only APIs required).
Builds an ephemeral test-trust pair of `pai-core` and `pai-launcher` using the compile-time-only
`PAI_EMBED_TRUST_JSON` hook and exercises:
  1. `pai-core --verify-release <dir>` on valid signed releases and all negative controls
     (missing/forged signature, tampered file, unlisted `.pyc`, `..` path traversal, symlinks).
  2. `pai-launcher` (as `pai` and `hugur`) on valid signed releases and all negative controls
     (missing/forged signature, tampered manifest, tampered core binary, tampered Python binary,
     tampered entrypoint, environment sanitization, CWD inheritance, and embedded-Python fail-closed).
  3. Production `pai-core` (embedded `research/trust.json`) rejecting test-signed manifests.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401
RESEARCH_DIR = REPO_ROOT / "research"
import ed25519_ref  # noqa: E402

IS_WINDOWS = sys.platform == "win32"
EXE_SUFFIX = ".exe" if IS_WINDOWS else ""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().lower()


def _populate_windows_mock_python(dest_py_dir: Path) -> None:
    """Populate a self-contained embedded Python directory on Windows.
    Prefers the cached official embeddable Python zip when available, falling back
    to a DLL-complete local copy with a version-matched ._pth file."""
    import zipfile

    dest_py_dir.mkdir(parents=True, exist_ok=True)
    pins_path = REPO_ROOT / "packaging" / "release_pins.json"
    if pins_path.is_file():
        try:
            py_pins = json.loads(pins_path.read_text(encoding="utf-8")).get(
                "python_embed", {}
            )
            ver = py_pins.get("version", "")
            expected_sha = py_pins.get("sha256", "").lower()
            cached_zip = Path(tempfile.gettempdir()) / f"python-{ver}-embed-amd64.zip"
            if (
                ver
                and cached_zip.is_file()
                and (not expected_sha or sha256_file(cached_zip) == expected_sha)
            ):
                with zipfile.ZipFile(cached_zip, "r") as zf:
                    zf.extractall(dest_py_dir)
                for pth in dest_py_dir.glob("*._pth"):
                    text = pth.read_text(encoding="utf-8")
                    if "..\\research" not in text:
                        pth.write_text(
                            text.rstrip() + "\n..\\research\n", encoding="utf-8"
                        )
                return
        except Exception:
            pass

    exe_path = Path(sys.executable).resolve()
    exe_dir = exe_path.parent
    base_prefix = Path(sys.base_prefix).resolve()
    prefix = Path(sys.prefix).resolve()
    ver_tag = f"{sys.version_info.major}{sys.version_info.minor}"

    shutil.copy2(exe_path, dest_py_dir / "python.exe")
    for dll_name in (
        f"python{ver_tag}.dll",
        "python3.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
    ):
        for search_dir in (exe_dir, base_prefix):
            cand = search_dir / dll_name
            if cand.is_file():
                shutil.copy2(cand, dest_py_dir / dll_name)
                break

    pth_lines = [
        ".",
        "..\\research",
        str(base_prefix / "Lib"),
        str(base_prefix / "DLLs"),
        str(base_prefix / "Lib" / "site-packages"),
    ]
    if prefix != base_prefix:
        venv_site = prefix / "Lib" / "site-packages"
        if venv_site.is_dir():
            pth_lines.append(str(venv_site))
    (dest_py_dir / f"python{ver_tag}._pth").write_text(
        "\n".join(pth_lines) + "\n", encoding="utf-8"
    )


def sign_manifest(payload_dir: Path, secret: bytes) -> Path:
    manifest_bytes = (payload_dir / "manifest.json").read_bytes()
    sig_hex = ed25519_ref.sign(secret, manifest_bytes).hex()
    sig_path = payload_dir / "manifest.sig"
    sig_path.write_text(sig_hex + "\n", encoding="utf-8")
    return sig_path


class TestRustVerifierAndLauncherE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.class_tmp = Path(tempfile.mkdtemp(prefix="pai_rust_e2e_"))
        cls.secret = os.urandom(32)
        pub_hex = ed25519_ref.secret_to_public(cls.secret).hex()

        prod_trust = json.loads(
            (RESEARCH_DIR / "trust.json").read_text(encoding="utf-8")
        )
        cls.constitution_sha256 = prod_trust["constitution_sha256"]
        cls.test_trust_path = cls.class_tmp / "test_trust.json"
        cls.test_trust_path.write_text(
            json.dumps(
                {
                    "keys": [
                        {"id": "e2e-test-1", "public_hex": pub_hex, "revoked": False}
                    ],
                    "constitution_sha256": cls.constitution_sha256,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # Build test-trust pai-core and pai-launcher into an isolated cargo target dir
        target_dir = cls.class_tmp / "cargo_target"
        env = os.environ.copy()
        env["PAI_EMBED_TRUST_JSON"] = str(cls.test_trust_path)
        proc = subprocess.run(
            [
                "cargo",
                "build",
                "--release",
                "--manifest-path",
                str(REPO_ROOT / "core" / "Cargo.toml"),
                "--bin",
                "pai-core",
                "--bin",
                "pai-launcher",
                "--target-dir",
                str(target_dir),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Failed to build test-trust Rust binaries:\n{proc.stdout}\n{proc.stderr}"
            )

        cls.core_bin = target_dir / "release" / f"pai-core{EXE_SUFFIX}"
        cls.launcher_bin = target_dir / "release" / f"pai-launcher{EXE_SUFFIX}"
        if not cls.core_bin.is_file() or not cls.launcher_bin.is_file():
            raise RuntimeError("Built test-trust binaries missing from target/release")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.class_tmp, ignore_errors=True)

    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="pai_e2e_case_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _create_signed_release(
        self,
        with_embedded_python: bool = True,
        sign: bool = True,
    ) -> tuple[Path, str]:
        """Assemble a minimal realistic release directory with manifest.json and optional manifest.sig."""
        rel_dir = self.tmp_dir / "release"
        (rel_dir / "bin").mkdir(parents=True, exist_ok=True)
        (rel_dir / "research").mkdir(parents=True, exist_ok=True)

        core_dst = rel_dir / "bin" / f"pai-core{EXE_SUFFIX}"
        pai_dst = rel_dir / "bin" / f"pai{EXE_SUFFIX}"
        hugur_dst = rel_dir / "bin" / f"hugur{EXE_SUFFIX}"
        shutil.copy2(self.core_bin, core_dst)
        shutil.copy2(self.launcher_bin, pai_dst)
        shutil.copy2(self.launcher_bin, hugur_dst)

        probe_script = (
            "import json, os, sys\n"
            "print(json.dumps({\n"
            "  'script': os.path.basename(__file__),\n"
            "  'cwd': os.getcwd(),\n"
            "  'argv': sys.argv[1:],\n"
            "  'PYTHONPATH': os.environ.get('PYTHONPATH'),\n"
            "  'PYTHONHOME': os.environ.get('PYTHONHOME'),\n"
            "  'PYTHONSTARTUP': os.environ.get('PYTHONSTARTUP'),\n"
            "  'PYTHONDONTWRITEBYTECODE': os.environ.get('PYTHONDONTWRITEBYTECODE'),\n"
            "  'PAI_CORE_BIN': os.environ.get('PAI_CORE_BIN'),\n"
            "  'PAI_CORE_SHA256': os.environ.get('PAI_CORE_SHA256'),\n"
            "  'PAI_INSTALL_DIR': os.environ.get('PAI_INSTALL_DIR'),\n"
            "  'dont_write_bytecode': sys.dont_write_bytecode,\n"
            "}))\n"
        )
        (rel_dir / "research" / "pai.py").write_text(probe_script, encoding="utf-8")
        (rel_dir / "research" / "hugur.py").write_text(probe_script, encoding="utf-8")

        if with_embedded_python:
            (rel_dir / "python").mkdir(parents=True, exist_ok=True)
            if IS_WINDOWS:
                _populate_windows_mock_python(rel_dir / "python")
            else:
                # Write a small regular executable wrapper so it is not a symlink and works on any Linux venv/sys python
                py_wrapper = rel_dir / "python" / "python3"
                py_wrapper.write_text(
                    f'#!/bin/sh\nexec "{sys.executable}" "$@"\n',
                    encoding="utf-8",
                )
                py_wrapper.chmod(
                    py_wrapper.stat().st_mode
                    | stat.S_IXUSR
                    | stat.S_IXGRP
                    | stat.S_IXOTH
                )

        files_map: dict[str, dict[str, object]] = {}
        for root, _, filenames in os.walk(rel_dir):
            for fname in sorted(filenames):
                full_p = Path(root) / fname
                rel_posix = full_p.relative_to(rel_dir).as_posix()
                files_map[rel_posix] = {
                    "sha256": sha256_file(full_p),
                    "size": full_p.stat().st_size,
                }

        manifest = {
            "format": 1,
            "product": "pai-core",
            "version": "1.0.0",
            "tag": "v1.0.0-rc1",
            "constitution_sha256": self.constitution_sha256,
            "files": files_map,
        }
        (rel_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        if sign:
            sign_manifest(rel_dir, self.secret)
        return rel_dir, sha256_file(core_dst)

    def test_01_verify_release_valid(self) -> None:
        rel_dir, _ = self._create_signed_release()
        proc_txt = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc_txt.returncode,
            0,
            f"--verify-release failed:\n{proc_txt.stdout}\n{proc_txt.stderr}",
        )
        self.assertIn("1.0.0", proc_txt.stdout)

        proc = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"--verify-release --json failed:\n{proc.stdout}\n{proc.stderr}",
        )
        out = json.loads(proc.stdout)
        self.assertEqual(out["version"], "1.0.0")
        self.assertEqual(out["key_id"], "e2e-test-1")
        self.assertIn(f"bin/pai-core{EXE_SUFFIX}", out["files"])

    def test_02_verify_release_missing_and_forged_sig(self) -> None:
        rel_dir, _ = self._create_signed_release(sign=False)
        proc_missing = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_missing.returncode, 0)

        # Forged 1-bit flipped signature
        sig_p = sign_manifest(rel_dir, self.secret)
        raw = bytearray(bytes.fromhex(sig_p.read_text(encoding="utf-8").strip()))
        raw[0] ^= 0x01
        sig_p.write_text(bytes(raw).hex() + "\n", encoding="utf-8")
        proc_forged = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_forged.returncode, 0)
        self.assertIn("signature", proc_forged.stderr.lower())

        # Wrong key signature
        wrong_secret = os.urandom(32)
        sign_manifest(rel_dir, wrong_secret)
        proc_wrong = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_wrong.returncode, 0)

    def test_03_verify_release_tampered_file_and_unlisted_pyc(self) -> None:
        rel_dir, _ = self._create_signed_release()
        # 1. Unlisted .pyc inside __pycache__ must be rejected
        pycache = rel_dir / "research" / "__pycache__"
        pycache.mkdir(parents=True, exist_ok=True)
        (pycache / "evil.pyc").write_bytes(b"\xde\xad\xbe\xef")
        proc_pyc = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_pyc.returncode, 0)
        self.assertIn("unlisted file in release", proc_pyc.stderr.lower())
        shutil.rmtree(pycache)

        # 2. Tampered listed file
        pai_py = rel_dir / "research" / "pai.py"
        orig = pai_py.read_bytes()
        tampered = bytearray(orig)
        tampered[0] ^= 0x01
        pai_py.write_bytes(bytes(tampered))
        proc_tamper = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_tamper.returncode, 0)
        self.assertIn("sha-256", proc_tamper.stderr.lower())

    def test_04_verify_release_path_traversal_and_symlink(self) -> None:
        rel_dir, _ = self._create_signed_release()
        # 1. Symlink inside release directory
        if not IS_WINDOWS:
            link_path = rel_dir / "evil_link"
            os.symlink("/etc/hosts", link_path)
            proc_sym = subprocess.run(
                [str(self.core_bin), "--verify-release", str(rel_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_sym.returncode, 0)
            self.assertIn("symlink", proc_sym.stderr.lower())
            link_path.unlink()

        # 2. Signed manifest containing '..' traversal path
        manifest_p = rel_dir / "manifest.json"
        doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        doc["files"]["../escape.txt"] = {"sha256": "0" * 64, "size": 0}
        manifest_p.write_text(
            json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8"
        )
        sign_manifest(rel_dir, self.secret)
        proc_trav = subprocess.run(
            [str(self.core_bin), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_trav.returncode, 0)
        self.assertIn("unsafe path", proc_trav.stderr.lower())

    def test_05_launcher_valid_version_and_exec(self) -> None:
        rel_dir, core_sha = self._create_signed_release()
        pai_bin = rel_dir / "bin" / f"pai{EXE_SUFFIX}"
        hugur_bin = rel_dir / "bin" / f"hugur{EXE_SUFFIX}"

        # --version for pai and hugur
        p_ver = subprocess.run(
            [str(pai_bin), "--version"], capture_output=True, text=True, check=False
        )
        self.assertEqual(p_ver.returncode, 0, p_ver.stderr)
        self.assertEqual(p_ver.stdout.strip(), "pai v1.0.0-rc1")

        h_ver = subprocess.run(
            [str(hugur_bin), "-v"], capture_output=True, text=True, check=False
        )
        self.assertEqual(h_ver.returncode, 0, h_ver.stderr)
        self.assertEqual(h_ver.stdout.strip(), "hugur v1.0.0-rc1")

        # Full execution with poisoned env and custom working directory
        caller_cwd = self.tmp_dir / "caller_workspace"
        caller_cwd.mkdir(parents=True, exist_ok=True)
        poison_env = os.environ.copy()
        poison_env["PYTHONPATH"] = "/adversary/injected"
        poison_env["PYTHONHOME"] = "/adversary/home"
        poison_env["PYTHONSTARTUP"] = "/adversary/startup.py"
        poison_env["PAI_CORE_BIN"] = "/adversary/fake_core"
        poison_env["PAI_CORE_SHA256"] = "0" * 64

        args = ["hello", "spaced arg", "quote'arg", 'double"quote']
        proc = subprocess.run(
            [str(pai_bin), *args],
            cwd=str(caller_cwd),
            env=poison_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode, 0, f"Launcher exec failed:\n{proc.stdout}\n{proc.stderr}"
        )
        res = json.loads(proc.stdout)
        self.assertEqual(res["script"], "pai.py")
        self.assertEqual(Path(res["cwd"]).resolve(), caller_cwd.resolve())
        self.assertEqual(res["argv"], args)
        self.assertIsNone(res["PYTHONPATH"])
        self.assertIsNone(res["PYTHONHOME"])
        self.assertIsNone(res["PYTHONSTARTUP"])
        self.assertEqual(res["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertTrue(res["dont_write_bytecode"])
        self.assertEqual(
            Path(res["PAI_CORE_BIN"]).resolve(),
            (rel_dir / "bin" / f"pai-core{EXE_SUFFIX}").resolve(),
        )
        self.assertEqual(res["PAI_CORE_SHA256"], core_sha)
        self.assertEqual(Path(res["PAI_INSTALL_DIR"]).resolve(), rel_dir.resolve())

        # Hugur binary routes to hugur.py
        proc_h = subprocess.run(
            [str(hugur_bin), "status"],
            cwd=str(caller_cwd),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_h.returncode, 0, proc_h.stderr)
        res_h = json.loads(proc_h.stdout)
        self.assertEqual(res_h["script"], "hugur.py")
        self.assertEqual(res_h["argv"], ["status"])

    def test_06_launcher_missing_forged_and_tampered_rejected(self) -> None:
        # 1. Missing manifest.sig
        rel_dir, _ = self._create_signed_release(sign=False)
        pai_bin = rel_dir / "bin" / f"pai{EXE_SUFFIX}"
        for args in (["--version"], ["status"]):
            proc = subprocess.run(
                [str(pai_bin), *args], capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 1)

        # 2. Forged manifest.sig
        sig_p = sign_manifest(rel_dir, self.secret)
        raw = bytearray(bytes.fromhex(sig_p.read_text(encoding="utf-8").strip()))
        raw[0] ^= 0xFF
        sig_p.write_text(bytes(raw).hex() + "\n", encoding="utf-8")
        proc_forged = subprocess.run(
            [str(pai_bin), "--version"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_forged.returncode, 1)

        # Restore valid signature, then tamper each protected artifact in turn
        sign_manifest(rel_dir, self.secret)

        # 3. Tampered core binary
        core_p = rel_dir / "bin" / f"pai-core{EXE_SUFFIX}"
        orig_core = core_p.read_bytes()
        tampered_core = bytearray(orig_core)
        tampered_core[-1] ^= 0x01
        core_p.write_bytes(bytes(tampered_core))
        proc_core = subprocess.run(
            [str(pai_bin), "status"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_core.returncode, 1)
        self.assertIn("sha-256", proc_core.stderr.lower())
        core_p.write_bytes(orig_core)

        # 4. Tampered research/pai.py
        entry_p = rel_dir / "research" / "pai.py"
        orig_entry = entry_p.read_bytes()
        entry_p.write_bytes(orig_entry + b"\n# evil\n")
        proc_entry = subprocess.run(
            [str(pai_bin), "status"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_entry.returncode, 1)
        entry_p.write_bytes(orig_entry)

        # 5. Tampered embedded Python binary
        py_p = rel_dir / "python" / ("python.exe" if IS_WINDOWS else "python3")
        orig_py = py_p.read_bytes()
        tampered_py = bytearray(orig_py)
        tampered_py[-1] ^= 0x01
        py_p.write_bytes(bytes(tampered_py))
        proc_py = subprocess.run(
            [str(pai_bin), "status"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_py.returncode, 1)
        self.assertIn("sha-256", proc_py.stderr.lower())

    def test_07_launcher_missing_embedded_python_fails_closed_and_opt_in(self) -> None:
        rel_dir, _ = self._create_signed_release(with_embedded_python=False)
        pai_bin = rel_dir / "bin" / f"pai{EXE_SUFFIX}"

        env_closed = os.environ.copy()
        env_closed.pop("PAI_ALLOW_SYSTEM_PYTHON", None)
        proc_closed = subprocess.run(
            [str(pai_bin), "status"],
            env=env_closed,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_closed.returncode, 1)
        self.assertIn("Embedded Python runtime not found", proc_closed.stderr)

        env_optin = os.environ.copy()
        env_optin["PAI_ALLOW_SYSTEM_PYTHON"] = "1"
        proc_optin = subprocess.run(
            [str(pai_bin), "status"],
            env=env_optin,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_optin.returncode, 0, proc_optin.stderr)
        res = json.loads(proc_optin.stdout)
        self.assertEqual(res["argv"], ["status"])

    def test_08_production_trust_rejects_test_signed_manifest(self) -> None:
        prod_core = REPO_ROOT / "core" / "target" / "release" / f"pai-core{EXE_SUFFIX}"
        if not prod_core.is_file():
            self.skipTest(f"Production pai-core not built at {prod_core}")
        rel_dir, _ = self._create_signed_release()
        proc = subprocess.run(
            [str(prod_core), "--verify-release", str(rel_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(
            proc.returncode,
            0,
            "Production pai-core must reject manifest signed by unknown test key",
        )
        self.assertIn("signature", proc.stderr.lower())


if __name__ == "__main__":
    unittest.main()
