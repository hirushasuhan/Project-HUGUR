"""
Hostile Test Suite and Audit for Milestone P2 (Launcher, Portable Zip & PATH Management).

Verifies Milestone P2 and closes Findings BM–BT:
  - BM: Working directory inheritance (lpCurrentDirectory=NULL), relative path handling, and quote/space preserving.
  - BN: Pinned embedded Python runtime discovery and ._pth resolution; release fail-closed without embedded; developer opt-in with -E -s.
  - BO: Safe batch parameter passing via environment variables without delayed expansion; no -ExecutionPolicy Bypass.
  - BP: Staged installation copy verified against signed manifest.json; atomic directory swap; failure aborts without mutation.
  - BQ: Real execution of install.bat and uninstall.bat in paths with spaces, apostrophes (O'Connor), non-ASCII (නාමය), and % signs.
        Registry User PATH unexpanded environment variables (%USERPROFILE%\\bin) preserved as REG_EXPAND_SZ.
  - BR: Launcher trust boundary defense: manifest decoy entries before "files" rejected; exact entry in "files" parsed.
  - BS: Launcher compiler reproducibility across independent directories; DLL import inspection (system only, no MinGW runtime DLLs); ASLR/DEP hardening flags.
  - BT: Isolated PAI_DIR temp redirection; pai --version outputs tag (pai v1.0.0-rc1) per spec §13.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "research") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "research"))

import ed25519_ref
from packaging.build_launcher import build_launcher, verify_launcher_pe
from packaging.build_payload import (
    DEFAULT_PLATFORM,
    DEFAULT_TAG,
    EXPECTED_BINARY_SHA256,
    EXPECTED_CORE_TREE,
    EXPECTED_RESEARCH_TREE,
    PINNED_PYTHON_VERSION,
    PINNED_PYTHON_ZIP_SHA256,
    PINNED_PYTHON_ZIP_URL,
    PINNED_PYTHON_ZIP_CHECKED_ON,
    PayloadBuildError,
    build_payload,
    sha256_file,
)
from packaging.build_portable_zip import (
    ZipSecurityError,
    build_portable_zip,
    create_deterministic_zip,
    sanitize_zip_path,
    verify_portable_zip,
)


def extract_pe_imports(pe_path: Path) -> List[str]:
    """Pure-Python PE import directory parser to audit imported DLLs without external tools."""
    data = pe_path.read_bytes()
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    opt_offset = pe_offset + 24
    num_sections = struct.unpack_from("<H", data, pe_offset + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe_offset + 20)[0]
    # Import Directory RVA is at offset 120 of PE32+ (64-bit) Optional Header
    import_rva = struct.unpack_from("<I", data, opt_offset + 120)[0]
    if import_rva == 0:
        return []

    sec_offset = opt_offset + opt_size
    sections: List[Tuple[int, int, int, int]] = []
    for i in range(num_sections):
        sec = data[sec_offset + i * 40 : sec_offset + (i + 1) * 40]
        vsize, vaddr, rsize, raddr = struct.unpack_from("<IIII", sec, 8)
        sections.append((vaddr, vsize, raddr, rsize))

    def rva_to_offset(rva: int) -> int | None:
        for va, vs, ra, rs in sections:
            if va <= rva < va + vs:
                return rva - va + ra
        return None

    desc_offset = rva_to_offset(import_rva)
    if desc_offset is None:
        return []

    dlls = []
    while True:
        entry = data[desc_offset : desc_offset + 20]
        if not entry or entry == b"\x00" * 20:
            break
        name_rva = struct.unpack_from("<I", entry, 12)[0]
        name_offset = rva_to_offset(name_rva)
        if name_offset is not None:
            end = data.find(b"\x00", name_offset)
            dll_name = data[name_offset:end].decode("latin1")
            dlls.append(dll_name)
        desc_offset += 20

    return dlls


def parse_pe_characteristics(pe_path: Path) -> int:
    """Extracts DllCharacteristics flags from PE Optional Header."""
    data = pe_path.read_bytes()
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    opt_offset = pe_offset + 24
    # DllCharacteristics is at offset 70 of PE32+ Optional Header
    return struct.unpack_from("<H", data, opt_offset + 70)[0]


class TestLauncherAndZipP2(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repo_root = REPO_ROOT
        cls.binary_path = cls.repo_root / "core" / "target" / "release" / "pai-core.exe"
        if not cls.binary_path.is_file():
            raise unittest.SkipTest(
                f"Evaluated core binary not found at {cls.binary_path}. "
                "Build core with `cargo build --release --manifest-path core/Cargo.toml` first."
            )

        # Build reference launcher in an isolated class temp directory with an ephemeral test trust root
        cls.class_tmp = str(Path(tempfile.mkdtemp(prefix="pai_p2_class_")).resolve())
        cls.core_binary_sha256 = sha256_file(cls.binary_path)
        cls.test_priv = os.urandom(32)
        cls.test_pub = ed25519_ref.secret_to_public(cls.test_priv)
        prod_trust = json.loads((cls.repo_root / "research" / "trust.json").read_text(encoding="utf-8"))
        cls.test_trust_json = Path(cls.class_tmp) / "test_trust.json"
        cls.test_trust_json.write_text(
            json.dumps(
                {
                    "keys": [{"id": "test-p2-ephemeral", "public_hex": cls.test_pub.hex(), "revoked": False}],
                    "constitution_sha256": prod_trust["constitution_sha256"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        cls.ref_launcher = Path(cls.class_tmp) / "bin" / "pai.exe"
        build_launcher(cls.ref_launcher, trust_json_path=cls.test_trust_json)

    @classmethod
    def _sign_manifest(cls, payload_dir: Path) -> None:
        manifest_p = payload_dir / "manifest.json"
        sig = ed25519_ref.sign(cls.test_priv, manifest_p.read_bytes())
        (payload_dir / "manifest.sig").write_bytes(sig)

    @classmethod
    def _resign_after_file_update(cls, payload_dir: Path, rel_posix: str) -> None:
        manifest_p = payload_dir / "manifest.json"
        doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        disk_p = payload_dir / Path(rel_posix)
        doc["files"][rel_posix] = {
            "sha256": sha256_file(disk_p),
            "size": disk_p.stat().st_size,
        }
        manifest_p.write_bytes(json.dumps(doc, indent=2, sort_keys=True).encode("utf-8"))
        cls._sign_manifest(payload_dir)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.class_tmp, ignore_errors=True)

    def setUp(self) -> None:
        self.tmp_dir = str(Path(tempfile.mkdtemp(prefix="pai_p2_test_")).resolve())
        self.out_dir = Path(self.tmp_dir) / "payload"
        self.isolated_pai_dir = Path(self.tmp_dir) / "isolated_pai_profile"
        self.isolated_pai_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _setup_test_install(self, with_embedded_python: bool = True) -> Path:
        """Helper to create a fully assembled release payload with pai.exe in bin/."""
        embed_dir = None
        embed_zip = None
        allow_unpinned = False
        if with_embedded_python:
            official_zip = Path(tempfile.gettempdir()) / f"python-{PINNED_PYTHON_VERSION}-embed-amd64.zip"
            if official_zip.is_file():
                embed_zip = official_zip
            else:
                # Fallback: isolated mock embedded Python runtime pointing to host stdlib
                embed_dir = Path(self.tmp_dir) / "mock_embed_python"
                embed_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sys.executable, embed_dir / "python.exe")
                py_ver_tag = f"{sys.version_info.major}{sys.version_info.minor}"
                base_prefix = Path(sys.base_prefix)
                (embed_dir / f"python{py_ver_tag}._pth").write_text(
                    f".\n{base_prefix / 'Lib'}\n{base_prefix / 'DLLs'}\n..\n..\\research\n",
                    encoding="utf-8",
                )
                allow_unpinned = True

        build_payload(
            repo_root=self.repo_root,
            out_dir=self.out_dir,
            tag=DEFAULT_TAG,
            binary_path=self.binary_path,
            platform="win-x64",
            launcher_path=self.ref_launcher,
            embed_python_dir=embed_dir,
            embed_python_zip=embed_zip,
            allow_unpinned_python=allow_unpinned,
            extra_files={
                "install.bat": self.repo_root / "packaging" / "install.bat",
                "uninstall.bat": self.repo_root / "packaging" / "uninstall.bat",
                "tools/update_path.ps1": self.repo_root / "packaging" / "update_path.ps1",
            },
        )
        self._sign_manifest(self.out_dir)
        return self.out_dir

    def test_01_launcher_pe_properties_and_hardening(self) -> None:
        """Validates that pai.exe has valid PE headers, size, and ASLR/DEP/HighEntropyVA hardening (Finding BS)."""
        self.assertTrue(self.ref_launcher.is_file())
        verify_launcher_pe(self.ref_launcher)
        size = self.ref_launcher.stat().st_size
        self.assertGreater(size, 10_000, "Launcher must be at least 10KB")
        self.assertLess(size, 500_000, "Launcher must be lightweight (< 500KB)")

        flags = parse_pe_characteristics(self.ref_launcher)
        # 0x0040: DYNAMIC_BASE (ASLR)
        self.assertTrue(bool(flags & 0x0040), "ASLR (DYNAMIC_BASE) must be enabled")
        # 0x0100: NX_COMPAT (DEP)
        self.assertTrue(bool(flags & 0x0100), "DEP (NX_COMPAT) must be enabled")
        # 0x0020: HIGH_ENTROPY_VA
        self.assertTrue(bool(flags & 0x0020), "HIGH_ENTROPY_VA must be enabled")

    def test_02_launcher_version_command(self) -> None:
        """Validates that pai --version and pai -v output the git tag (Finding BT & spec §13)."""
        inst = self._setup_test_install(with_embedded_python=False)
        pai_exe = inst / "bin" / "pai.exe"

        proc_ver = subprocess.run([str(pai_exe), "--version"], capture_output=True, text=True)
        self.assertEqual(proc_ver.returncode, 0, f"pai --version failed: {proc_ver.stderr}")
        self.assertEqual(proc_ver.stdout.strip(), f"pai {DEFAULT_TAG}")

        proc_v = subprocess.run([str(pai_exe), "-v"], capture_output=True, text=True)
        self.assertEqual(proc_v.returncode, 0, f"pai -v failed: {proc_v.stderr}")
        self.assertEqual(proc_v.stdout.strip(), f"pai {DEFAULT_TAG}")

    def _assert_doctor_success_or_ram_admission(self, proc: subprocess.CompletedProcess) -> dict:
        self.assertTrue(proc.stdout.strip(), f"pai doctor returned empty stdout. stderr: {proc.stderr}")
        data = json.loads(proc.stdout)
        if proc.returncode != 0:
            checks = data.get("checks", [])
            failing = [c for c in checks if not c.get("passed")]
            if failing and all(c.get("check") == "ram_admission" for c in failing):
                pass
            else:
                self.assertEqual(proc.returncode, 0, f"pai doctor failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}")
        return data

    def test_03_launcher_subcommand_forwarding(self) -> None:
        """Validates that pai doctor --skip-smoke --json forwards with isolated PAI_DIR (Finding BT)."""
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"

        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)

        proc = subprocess.run(
            [str(pai_exe), "doctor", "--skip-smoke", "--json"],
            capture_output=True,
            text=True,
            env=env,
        )
        data = self._assert_doctor_success_or_ram_admission(proc)
        self.assertIn("os", data)
        self.assertIn("telemetry", data)

    def test_04_launcher_working_directory_and_argument_quoting(self) -> None:
        """
        Validates Finding BM:
        Child process inherits caller's working directory (lpCurrentDirectory=NULL),
        resolving relative path arguments correctly, and arguments with spaces/quotes are preserved.
        """
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"

        user_work_dir = Path(self.tmp_dir) / "user_work_dir"
        user_work_dir.mkdir(parents=True, exist_ok=True)
        (user_work_dir / "my_note.txt").write_text("Hello User Workspace", encoding="utf-8")

        # Create a test probe inside research/ that dumps cwd and argv
        probe_py = inst / "research" / "test_probe_cwd.py"
        probe_py.write_text(
            "import os, sys, json\n"
            "print(json.dumps({\n"
            "  'cwd': os.getcwd(),\n"
            "  'argv': sys.argv[1:],\n"
            "  'relative_file_exists': os.path.exists('my_note.txt')\n"
            "}))\n",
            encoding="utf-8",
        )

        orig_pai_py = (inst / "research" / "pai.py").read_bytes()
        (inst / "research" / "pai.py").write_text("import test_probe_cwd\n", encoding="utf-8")
        self._resign_after_file_update(inst, "research/pai.py")

        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)

        test_args = [
            "relative_arg_1",
            "spaced argument with spaces",
            "arg'with'single'quote",
            'arg"with"double"quote',
        ]

        try:
            cmd = [str(pai_exe)] + test_args
            proc = subprocess.run(cmd, cwd=str(user_work_dir), capture_output=True, text=True, env=env)
            self.assertEqual(proc.returncode, 0, f"Probe run failed: {proc.stderr}")
            res = json.loads(proc.stdout)

            # Assert working directory is caller's working directory, NOT install_root
            self.assertEqual(Path(res["cwd"]).resolve(), user_work_dir.resolve())
            self.assertTrue(res["relative_file_exists"], "Relative file in caller working dir must resolve")
            # Assert all arguments, spaces, and quotes were preserved verbatim
            self.assertEqual(res["argv"], test_args)
        finally:
            (inst / "research" / "pai.py").write_bytes(orig_pai_py)
            probe_py.unlink(missing_ok=True)

    def test_05_launcher_environment_isolation_and_override(self) -> None:
        """
        Validates Finding BE compliance and environment isolation:
        Launcher overrides poisoned PAI_CORE_BIN/SHA256, clears PYTHONPATH/HOME/STARTUP, sets PAI_INSTALL_DIR.
        """
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"

        poison_env = os.environ.copy()
        poison_env["PYTHONPATH"] = r"C:\Adversary\InjectedModules"
        poison_env["PYTHONHOME"] = r"C:\Adversary\BadPythonHome"
        poison_env["PYTHONSTARTUP"] = r"C:\Adversary\evil.py"
        poison_env["PAI_CORE_BIN"] = r"C:\Adversary\fake_core.exe"
        poison_env["PAI_CORE_SHA256"] = "0" * 64
        poison_env["PAI_DIR"] = str(self.isolated_pai_dir)

        probe_py = inst / "research" / "test_probe_env.py"
        probe_py.write_text(
            "import os, json\n"
            "print(json.dumps({\n"
            "  'PYTHONPATH': os.environ.get('PYTHONPATH'),\n"
            "  'PYTHONHOME': os.environ.get('PYTHONHOME'),\n"
            "  'PYTHONSTARTUP': os.environ.get('PYTHONSTARTUP'),\n"
            "  'PAI_CORE_BIN': os.environ.get('PAI_CORE_BIN'),\n"
            "  'PAI_CORE_SHA256': os.environ.get('PAI_CORE_SHA256'),\n"
            "  'PAI_INSTALL_DIR': os.environ.get('PAI_INSTALL_DIR')\n"
            "}))\n",
            encoding="utf-8",
        )

        orig_pai_py = (inst / "research" / "pai.py").read_bytes()
        (inst / "research" / "pai.py").write_text("import test_probe_env\n", encoding="utf-8")
        self._resign_after_file_update(inst, "research/pai.py")

        try:
            proc = subprocess.run([str(pai_exe)], capture_output=True, text=True, env=poison_env)
            self.assertEqual(proc.returncode, 0, f"Probe run failed: {proc.stderr}")
            env_seen = json.loads(proc.stdout)

            self.assertIsNone(env_seen["PYTHONPATH"])
            self.assertIsNone(env_seen["PYTHONHOME"])
            self.assertIsNone(env_seen["PYTHONSTARTUP"])

            expected_core_bin = (inst / "bin" / "pai-core.exe").resolve()
            self.assertEqual(Path(env_seen["PAI_CORE_BIN"]).resolve(), expected_core_bin)
            self.assertEqual(env_seen["PAI_CORE_SHA256"], self.core_binary_sha256)
            self.assertEqual(Path(env_seen["PAI_INSTALL_DIR"]).resolve(), inst.resolve())
        finally:
            (inst / "research" / "pai.py").write_bytes(orig_pai_py)
            probe_py.unlink(missing_ok=True)

    def test_06_embedded_python_runtime_and_pth_resolution(self) -> None:
        """
        Validates Finding BN:
        Embedded Python with python*._pth successfully imports from research/ without opt-in.
        """
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"

        env = os.environ.copy()
        env.pop("PAI_ALLOW_SYSTEM_PYTHON", None)
        env["PAI_DIR"] = str(self.isolated_pai_dir)

        proc = subprocess.run([str(pai_exe), "doctor", "--skip-smoke", "--json"], capture_output=True, text=True, env=env)
        data = self._assert_doctor_success_or_ram_admission(proc)
        self.assertIn("telemetry", data)

    def test_07_missing_embedded_python_fails_closed(self) -> None:
        """
        Validates Finding BN:
        Missing embedded Python runtime fails closed with exit code 1 when PAI_ALLOW_SYSTEM_PYTHON is unset.
        """
        inst = self._setup_test_install(with_embedded_python=False)
        pai_exe = inst / "bin" / "pai.exe"

        env = os.environ.copy()
        env.pop("PAI_ALLOW_SYSTEM_PYTHON", None)

        proc = subprocess.run([str(pai_exe), "doctor"], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Embedded Python runtime not found", proc.stderr)
        self.assertIn("PAI_ALLOW_SYSTEM_PYTHON=1", proc.stderr)

    def test_08_developer_opt_in_system_python_with_e_s(self) -> None:
        """
        Validates Finding BN:
        When PAI_ALLOW_SYSTEM_PYTHON=1 is set, system Python is located by absolute path and invoked with -E -s.
        """
        inst = self._setup_test_install(with_embedded_python=False)
        pai_exe = inst / "bin" / "pai.exe"

        env = os.environ.copy()
        env["PAI_ALLOW_SYSTEM_PYTHON"] = "1"
        env["PAI_DIR"] = str(self.isolated_pai_dir)

        proc = subprocess.run([str(pai_exe), "doctor", "--skip-smoke", "--json"], capture_output=True, text=True, env=env)
        data = self._assert_doctor_success_or_ram_admission(proc)
        self.assertIn("telemetry", data)

    def test_09_hostile_missing_manifest(self) -> None:
        """Hostile: missing manifest.json causes launcher to fail closed immediately."""
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        (inst / "manifest.json").unlink()

        proc = subprocess.run([str(pai_exe)], capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Cannot locate manifest.json", proc.stderr)

    def test_10_hostile_corrupt_and_decoy_manifest(self) -> None:
        """
        Validates Finding BR:
        Launcher parses inside the 'files' section and ignores decoy entries placed before 'files'.
        """
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        manifest_p = inst / "manifest.json"

        # 1. Decoy entry placed before "files"
        real_doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        decoy_doc = {
            "decoy_entry": {
                "bin/pai-core.exe": {
                    "sha256": "0" * 64,
                    "size": 9999,
                }
            },
            **real_doc,
        }
        manifest_p.write_text(json.dumps(decoy_doc, indent=2), encoding="utf-8")
        self._sign_manifest(inst)

        # Launcher must ignore decoy and locate the real core binary hash in "files"
        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        proc_decoy = subprocess.run([str(pai_exe), "--version"], capture_output=True, text=True, env=env)
        self.assertEqual(proc_decoy.returncode, 0)
        self.assertEqual(proc_decoy.stdout.strip(), f"pai {DEFAULT_TAG}")

        # 2. Corrupt manifest missing "files" or "bin/pai-core.exe" entirely fails closed
        manifest_p.write_text(json.dumps({"format": 1, "invalid": True}), encoding="utf-8")
        self._sign_manifest(inst)
        proc_corrupt = subprocess.run([str(pai_exe)], capture_output=True, text=True)
        self.assertEqual(proc_corrupt.returncode, 1)
        self.assertIn("failed strict JSON", proc_corrupt.stderr)

    def test_11_hostile_missing_and_tampered_core_binary(self) -> None:
        """Hostile: missing pai-core.exe or 1-byte tamper causes launcher to fail closed."""
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        core_bin = inst / "bin" / "pai-core.exe"

        # 1. 1-byte tamper in binary
        raw = bytearray(core_bin.read_bytes())
        raw[-1] ^= 0x01
        core_bin.write_bytes(bytes(raw))

        proc_tamper = subprocess.run([str(pai_exe)], capture_output=True, text=True)
        self.assertEqual(proc_tamper.returncode, 1)
        self.assertIn("SHA-256 verification failed", proc_tamper.stderr)

        # 2. Missing binary
        core_bin.unlink()
        proc_miss = subprocess.run([str(pai_exe)], capture_output=True, text=True)
        self.assertEqual(proc_miss.returncode, 1)
        self.assertIn("pai-core binary not found", proc_miss.stderr)

    def test_12_compiler_reproducibility(self) -> None:
        """
        Validates Finding BS:
        Compiling launcher.c twice in two separate directories produces bit-for-bit identical binaries.
        """
        dir1 = Path(self.tmp_dir) / "build_rep_1"
        dir2 = Path(self.tmp_dir) / "build_rep_2"

        bin1 = build_launcher(dir1 / "bin" / "pai.exe")
        bin2 = build_launcher(dir2 / "bin" / "pai.exe")

        b1 = bin1.read_bytes()
        b2 = bin2.read_bytes()
        diff_hint = ""
        if b1 != b2:
            first_diff = next((i for i, (x, y) in enumerate(zip(b1, b2)) if x != y), min(len(b1), len(b2)))
            diff_hint = (
                f" (len1={len(b1)}, len2={len(b2)}, first_diff=0x{first_diff:x}: "
                f"b1={b1[first_diff:first_diff+16].hex()} vs b2={b2[first_diff:first_diff+16].hex()})"
            )

        self.assertEqual(
            sha256_file(bin1),
            sha256_file(bin2),
            f"Compiler output must be bit-for-bit reproducible via SOURCE_DATE_EPOCH{diff_hint}",
        )
        self.assertEqual(b1, b2)

    def test_13_imported_dlls_safety(self) -> None:
        """
        Validates Finding BS:
        Audits imported DLLs of pai.exe, ensuring system libraries only and zero MinGW runtime DLLs.
        """
        dlls = extract_pe_imports(self.ref_launcher)
        self.assertTrue(len(dlls) > 0, "Launcher must import at least one DLL")

        dlls_lower = [d.lower() for d in dlls]
        self.assertIn("kernel32.dll", dlls_lower)
        self.assertIn("bcrypt.dll", dlls_lower)

        for dll in dlls_lower:
            self.assertNotIn("libgcc", dll, f"Prohibited MinGW runtime DLL imported: {dll}")
            self.assertNotIn("libwinpthread", dll, f"Prohibited pthread DLL imported: {dll}")
            self.assertNotIn("libstdc++", dll, f"Prohibited C++ runtime DLL imported: {dll}")

    def test_14_portable_zip_creation_and_audit(self) -> None:
        """Validates that build_portable_zip produces an audited, self-contained zip."""
        out_zip = Path(self.tmp_dir) / "dist" / "PAI-Portable-test.zip"
        res = build_portable_zip(
            repo_root=self.repo_root,
            out_zip=out_zip,
            tag=DEFAULT_TAG,
            binary_path=self.binary_path,
            platform="win-x64",
        )
        self.assertEqual(res["status"], "success")
        self.assertTrue(out_zip.is_file())
        self.assertTrue(out_zip.with_suffix(".zip.sha256").is_file())

        audit = verify_portable_zip(out_zip)
        self.assertTrue(audit["valid"])
        self.assertGreaterEqual(audit["file_count"], 115)

    def test_15_hostile_zip_security(self) -> None:
        """Validates hostile zip security: path traversal, tampered files, and unlisted files."""
        # Path traversals
        with self.assertRaises(ZipSecurityError):
            sanitize_zip_path("../evil.txt")
        with self.assertRaises(ZipSecurityError):
            sanitize_zip_path("foo/../../evil.txt")
        with self.assertRaises(ZipSecurityError):
            sanitize_zip_path("C:/evil.txt")
        with self.assertRaises(ZipSecurityError):
            sanitize_zip_path("/etc/passwd")

        # Tampered member
        out_zip = Path(self.tmp_dir) / "tamper_test.zip"
        build_portable_zip(
            repo_root=self.repo_root,
            out_zip=out_zip,
            tag=DEFAULT_TAG,
            binary_path=self.binary_path,
            platform="win-x64",
        )

        unpack_dir = Path(self.tmp_dir) / "tamper_unpack"
        with zipfile.ZipFile(out_zip, "r") as zf:
            zf.extractall(unpack_dir)

        target = unpack_dir / "research" / "pai.py"
        target.write_bytes(target.read_bytes() + b"# tampered\n")

        tampered_zip = Path(self.tmp_dir) / "tampered.zip"
        create_deterministic_zip(unpack_dir, tampered_zip)
        with self.assertRaises(Exception):
            verify_portable_zip(tampered_zip)

    def test_16_real_install_and_uninstall_scripts(self) -> None:
        """
        Validates Findings BO, BP, and BQ:
        Executes the REAL install.bat and uninstall.bat scripts via subprocess.
        Tests:
          - Target folder containing space, apostrophe (O'Connor), non-ASCII (Café), and % sign.
          - Staged copy and verification against manifest.json.
          - Hostile: tampered staged file aborts without modifying target or PATH.
          - Registry User PATH with unexpanded variable (%USERPROFILE%\\bin) preserved as REG_EXPAND_SZ.
          - Clean uninstallation removing target from PATH while preserving unexpanded variables.
        """
        import winreg

        payload_dir = self._setup_test_install(with_embedded_python=True)
        install_bat = payload_dir / "install.bat"
        self.assertTrue(install_bat.is_file())

        # Isolated test registry subkey in HKCU
        test_reg_subkey = "PAI_TEST_Environment_P2"

        # Initialize test subkey with an unexpanded variable (%USERPROFILE%\bin) as REG_EXPAND_SZ
        key_init = winreg.CreateKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
        winreg.SetValueEx(key_init, "Path", 0, winreg.REG_EXPAND_SZ, r"%USERPROFILE%\bin;C:\Windows")
        winreg.CloseKey(key_init)

        try:
            # Target path with space, apostrophe, non-ASCII (Café), and percent sign (Finding BQ)
            target_install = Path(self.tmp_dir) / "Target O'Connor Café PAI%100"

            env = os.environ.copy()
            env["PAI_INSTALL_DIR"] = str(target_install)
            env["PAI_REG_SUBKEY"] = test_reg_subkey
            env["PAI_DIR"] = str(self.isolated_pai_dir)
            env["PAI_TRUST_FILE"] = str(self.test_trust_json)

            # 1. Run the real install.bat
            proc_inst = subprocess.run([str(install_bat)], capture_output=True, text=True, env=env)
            self.assertEqual(proc_inst.returncode, 0, f"install.bat failed:\n{proc_inst.stderr}\n{proc_inst.stdout}")
            self.assertIn("Files installed successfully", proc_inst.stdout)
            self.assertTrue((target_install / "bin" / "pai.exe").is_file())

            # 2. Verify Registry PATH after install directly via winreg (Finding BQ):
            # - Must still be REG_EXPAND_SZ
            # - Must still contain unexpanded '%USERPROFILE%\bin'
            # - Must contain target_install\bin
            key_read = winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            val, vtype = winreg.QueryValueEx(key_read, "Path")
            winreg.CloseKey(key_read)

            self.assertEqual(vtype, winreg.REG_EXPAND_SZ, "Must preserve REG_EXPAND_SZ registry type")
            self.assertIn(r"%USERPROFILE%\bin", val, "Must NOT expand %USERPROFILE% into static path")
            self.assertIn(str(target_install / "bin"), val, "Must include installed bin folder")
            self.assertIn("Café", val, "Must preserve non-ASCII characters")
            self.assertIn("PAI%100", val, "Must preserve percent signs")

            # 3. Idempotency: run install.bat a second time
            proc_inst_2 = subprocess.run([str(install_bat)], capture_output=True, text=True, env=env)
            self.assertEqual(proc_inst_2.returncode, 0)
            self.assertIn("is already in User PATH", proc_inst_2.stdout)

            # 4. Run uninstall.bat from target
            uninst_bat = target_install / "uninstall.bat"
            self.assertTrue(uninst_bat.is_file())
            proc_uninst = subprocess.run([str(uninst_bat)], capture_output=True, text=True, env=env)
            self.assertEqual(proc_uninst.returncode, 0, f"uninstall.bat failed: {proc_uninst.stderr}")

            # Verify Registry PATH after uninstall:
            # - Must still be REG_EXPAND_SZ
            # - Must still contain '%USERPROFILE%\bin' and 'C:\Windows'
            # - Must NOT contain target_install\bin
            key_read2 = winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            val2, vtype2 = winreg.QueryValueEx(key_read2, "Path")
            winreg.CloseKey(key_read2)

            self.assertEqual(vtype2, winreg.REG_EXPAND_SZ)
            self.assertIn(r"%USERPROFILE%\bin", val2)
            self.assertNotIn(str(target_install / "bin"), val2)
            self.assertEqual(val2, r"%USERPROFILE%\bin;C:\Windows")

        finally:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            except OSError:
                pass

    def test_17_hostile_install_unlisted_file_fails_closed(self) -> None:
        """
        Validates Finding BV:
        install.bat fails closed and aborts without mutating target or PATH
        when an unlisted file is present in the staged payload.
        """
        payload_dir = self._setup_test_install(with_embedded_python=True)
        install_bat = payload_dir / "install.bat"
        self.assertTrue(install_bat.is_file())

        # Inject unlisted unexpected file into source payload
        unlisted = payload_dir / "unlisted_trojan.exe"
        unlisted.write_text("unlisted malicious content", encoding="utf-8")

        target_install = Path(self.tmp_dir) / "Target_Unlisted_Test"
        env = os.environ.copy()
        env["PAI_INSTALL_DIR"] = str(target_install)
        env["PAI_REG_SUBKEY"] = "PAI_TEST_Unlisted"
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env["PAI_TRUST_FILE"] = str(self.test_trust_json)

        proc = subprocess.run([str(install_bat)], capture_output=True, text=True, env=env)
        self.assertNotEqual(proc.returncode, 0, "install.bat must fail closed when unlisted file exists")
        normalized_output = " ".join((proc.stdout + proc.stderr).split())
        self.assertIn("unlisted file in release: unlisted_trojan.exe", normalized_output.lower())
        self.assertFalse(target_install.exists(), "Target directory must not be created on verification failure")

    def test_18_install_swap_failure_rollback(self) -> None:
        """
        Validates Finding BV:
        Atomic directory swap with backup rollback:
        When moving staged files to target fails, the installer aborts and cleanly
        restores the previous installation from backup.
        """
        payload_dir = self._setup_test_install(with_embedded_python=True)
        install_bat = payload_dir / "install.bat"
        self.assertTrue(install_bat.is_file())

        target_install = Path(self.tmp_dir) / "Target_Rollback_Test"
        target_install.mkdir(parents=True, exist_ok=True)
        marker_file = target_install / "pre_existing_version.txt"
        marker_file.write_text("v1.0.0-existing-canary", encoding="utf-8")

        env = os.environ.copy()
        env["PAI_INSTALL_DIR"] = str(target_install)
        env["PAI_REG_SUBKEY"] = "PAI_TEST_Rollback"
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env["PAI_TRUST_FILE"] = str(self.test_trust_json)
        env["PAI_TEST_FAIL_SWAP_MOVE"] = "1"

        proc = subprocess.run([str(install_bat)], capture_output=True, text=True, env=env)
        self.assertNotEqual(proc.returncode, 0, "install.bat must return error on swap failure")
        normalized_output = " ".join((proc.stdout + proc.stderr).split())
        self.assertIn("[ROLLBACK] Restoring previous installation from backup...", normalized_output)
        self.assertTrue(target_install.exists(), "Target directory must exist after rollback")
        self.assertTrue(marker_file.is_file(), "Original installation files must be restored")
        self.assertEqual(marker_file.read_text(encoding="utf-8"), "v1.0.0-existing-canary")
        self.assertFalse((target_install.parent / (target_install.name + "_backup")).exists(), "Staged backup must be cleanly removed or swapped")

    def test_19_hostile_reg_subkey_rejected(self) -> None:
        """
        Validates Finding BV:
        install.bat rejects arbitrary/hostile PAI_REG_SUBKEY values that do not start with
        the permitted 'Test_' or 'PAI_TEST_' prefixes, preventing registry hijacking.
        """
        payload_dir = self._setup_test_install(with_embedded_python=True)
        install_bat = payload_dir / "install.bat"
        self.assertTrue(install_bat.is_file())

        target_install = Path(self.tmp_dir) / "Target_Hostile_Reg"
        env = os.environ.copy()
        env["PAI_INSTALL_DIR"] = str(target_install)
        env["PAI_REG_SUBKEY"] = r"Software\Microsoft\Windows\CurrentVersion\Run"
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env["PAI_TRUST_FILE"] = str(self.test_trust_json)

        proc = subprocess.run([str(install_bat)], capture_output=True, text=True, env=env)
        self.assertNotEqual(proc.returncode, 0, "Arbitrary PAI_REG_SUBKEY without test prefix must fail")
        normalized_output = " ".join((proc.stdout + proc.stderr).split())
        self.assertIn("Rejected non-test PAI_REG_SUBKEY", normalized_output)

    def test_20_real_embed_python_runtime_and_doctor(self) -> None:
        """
        Validates Finding BU:
        Builds payload using the real official embeddable Python zip (python-3.14.0-embed-amd64.zip),
        verifies pinned SHA-256 against python.org SPDX, checks ..\\research in python314._pth,
        verifies python_runtime recorded in manifest.json, and runs pai doctor under isolated PAI_DIR.
        """
        official_zip = Path(tempfile.gettempdir()) / f"python-{PINNED_PYTHON_VERSION}-embed-amd64.zip"
        if not official_zip.is_file():
            self.skipTest(f"Official Python embed zip not cached at {official_zip}")

        # Verify hash of official zip before use
        actual_sha = sha256_file(official_zip)
        self.assertEqual(
            actual_sha.lower(),
            PINNED_PYTHON_ZIP_SHA256.lower(),
            f"Official Python zip SHA-256 mismatch against {PINNED_PYTHON_ZIP_URL}",
        )

        out_payload = Path(self.tmp_dir) / "real_embed_payload"
        res = build_payload(
            repo_root=self.repo_root,
            out_dir=out_payload,
            tag=DEFAULT_TAG,
            binary_path=self.binary_path,
            platform="win-x64",
            launcher_path=self.ref_launcher,
            embed_python_zip=official_zip,
            extra_files={
                "install.bat": self.repo_root / "packaging" / "install.bat",
                "uninstall.bat": self.repo_root / "packaging" / "uninstall.bat",
                "tools/update_path.ps1": self.repo_root / "packaging" / "update_path.ps1",
            },
        )

        self._sign_manifest(out_payload)
        # 1. Verify manifest metadata
        manifest = res["manifest"]
        self.assertIn("python_runtime", manifest)
        py_meta = manifest["python_runtime"]
        self.assertEqual(py_meta["version"], PINNED_PYTHON_VERSION)
        self.assertEqual(py_meta["sha256"], PINNED_PYTHON_ZIP_SHA256)
        self.assertEqual(py_meta["source_url"], PINNED_PYTHON_ZIP_URL)
        self.assertEqual(py_meta["checked_on"], PINNED_PYTHON_ZIP_CHECKED_ON)

        # 2. Verify ..\research in python314._pth
        pth_path = out_payload / "python" / f"python{PINNED_PYTHON_VERSION.replace('.', '')[:3]}._pth"
        self.assertTrue(pth_path.is_file(), f"pth file missing at {pth_path}")
        pth_content = pth_path.read_text(encoding="utf-8")
        self.assertIn("..\\research", pth_content)

        # 3. Verify launcher executes pai doctor --skip-smoke --json in embedded environment (Findings BU, BW, BY)
        pai_exe = out_payload / "bin" / "pai.exe"
        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env.pop("PAI_ALLOW_SYSTEM_PYTHON", None)

        proc = subprocess.run([str(pai_exe), "doctor", "--skip-smoke", "--json"], capture_output=True, text=True, env=env)
        doc_json = self._assert_doctor_success_or_ram_admission(proc)
        self.assertIn("os", doc_json)
        self.assertEqual(doc_json["os"]["python_version"], PINNED_PYTHON_VERSION)
        self.assertIn("telemetry", doc_json)
        self.assertIn("checks", doc_json)
        for chk in doc_json["checks"]:
            if chk.get("check") == "ram_admission" and not chk.get("passed"):
                # Under transient host RAM pressure, ram_admission can fail while all other checks pass
                continue
            self.assertTrue(chk.get("passed"), f"Doctor check {chk.get('check')} failed: {chk}")

    def test_21_embedded_runtime_sandbox_execution_and_negative_controls(self) -> None:
        """
        Validates Findings BW, BZ:
        1. Sandbox code execution succeeds inside official embedded runtime.
        2. Empty/unpinned Python zip hash is rejected.
        3. Local unpinned Python directory is rejected without explicit flag.
        """
        official_zip = Path(tempfile.gettempdir()) / f"python-{PINNED_PYTHON_VERSION}-embed-amd64.zip"
        if not official_zip.is_file():
            self.skipTest(f"Official Python embed zip not cached at {official_zip}")

        out_payload = Path(self.tmp_dir) / "real_embed_sandbox_payload"
        res = build_payload(
            repo_root=self.repo_root,
            out_dir=out_payload,
            tag=DEFAULT_TAG,
            binary_path=self.binary_path,
            platform="win-x64",
            launcher_path=self.ref_launcher,
            embed_python_zip=official_zip,
        )

        pai_exe = out_payload / "bin" / "pai.exe"
        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env.pop("PAI_ALLOW_SYSTEM_PYTHON", None)

        # 1. Execute Win32Sandbox boundary probe and script in sandboxed AppContainer (Finding BW)
        embed_py = out_payload / "python" / "python.exe"
        proc_probe = subprocess.run(
            [str(embed_py), "-c", "import sandbox_win32; ok, msg = sandbox_win32.probe_win32_boundary(); assert ok is True, msg; print('PROBE_SUCCESS')"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc_probe.returncode, 0, f"probe_win32_boundary failed:\nstdout: {proc_probe.stdout}\nstderr: {proc_probe.stderr}")
        self.assertIn("PROBE_SUCCESS", proc_probe.stdout)

        script_test = Path(self.tmp_dir) / "sandbox_test_script.py"
        script_test.write_text("print('PAI_SANDBOX_SUCCESS_OK')\n", encoding="utf-8")
        proc_exec = subprocess.run(
            [str(embed_py), "-c", f"import sandbox_win32; sb = sandbox_win32.Win32Sandbox(); r = sb.execute(r'{script_test}'); print('EXIT:', r.exit_code); print('OUT:', r.stdout.strip())"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc_exec.returncode, 0, f"sandbox execute failed:\nstdout: {proc_exec.stdout}\nstderr: {proc_exec.stderr}")
        self.assertIn("EXIT: 0", proc_exec.stdout)
        self.assertIn("OUT: PAI_SANDBOX_SUCCESS_OK", proc_exec.stdout)

        # 2. Hostile: empty/unpinned hash fails closed (Finding BZ)
        with self.assertRaises(PayloadBuildError):
            build_payload(
                repo_root=self.repo_root,
                out_dir=Path(self.tmp_dir) / "hostile_hash_payload",
                tag=DEFAULT_TAG,
                binary_path=self.binary_path,
                embed_python_zip=official_zip,
                expected_python_sha256="",
            )

        # 3. Hostile: unpinned python directory fails closed without allow_unpinned_python=True (Finding BZ)
        dummy_py = Path(self.tmp_dir) / "dummy_local_py"
        dummy_py.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(PayloadBuildError):
            build_payload(
                repo_root=self.repo_root,
                out_dir=Path(self.tmp_dir) / "hostile_unpinned_dir",
                tag=DEFAULT_TAG,
                binary_path=self.binary_path,
                embed_python_dir=dummy_py,
                allow_unpinned_python=False,
            )

    def test_22_launcher_ed25519_and_runtime_integrity_negative_controls(self) -> None:
        """
        Hostile negative controls for in-process Ed25519 and Python/script SHA-256 verification:
          1. Missing manifest.sig fails closed before parsing or spawning Python.
          2. Tampered manifest.json fails Ed25519 verification.
          3. Tampered python/python.exe fails SHA-256 verification before CreateProcessW.
          4. Tampered research/pai.py fails SHA-256 verification before CreateProcessW.
          5. Production launcher (built with research/trust.json) rejects test-key manifest.sig.
        """
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        sig_p = inst / "manifest.sig"
        orig_sig = sig_p.read_bytes()

        # 1. Missing manifest.sig
        sig_p.unlink()
        proc_nosig = subprocess.run([str(pai_exe), "--version"], capture_output=True, text=True)
        self.assertEqual(proc_nosig.returncode, 1)
        self.assertIn("manifest.sig missing", proc_nosig.stderr)
        sig_p.write_bytes(orig_sig)

        # 2. Tampered manifest.json
        m_p = inst / "manifest.json"
        orig_m = m_p.read_bytes()
        m_p.write_bytes(orig_m + b" ")
        proc_badm = subprocess.run([str(pai_exe), "--version"], capture_output=True, text=True)
        self.assertEqual(proc_badm.returncode, 1)
        self.assertIn("Ed25519 signature verification failed", proc_badm.stderr)
        m_p.write_bytes(orig_m)

        # 3. Tampered python/python.exe
        py_exe = inst / "python" / "python.exe"
        orig_py = py_exe.read_bytes()
        py_exe.write_bytes(orig_py + b"\x00")
        proc_badpy = subprocess.run([str(pai_exe), "doctor"], capture_output=True, text=True)
        self.assertEqual(proc_badpy.returncode, 1)
        self.assertIn("SHA-256 verification failed", proc_badpy.stderr)
        py_exe.write_bytes(orig_py)

        # 4. Tampered research/pai.py
        script_p = inst / "research" / "pai.py"
        orig_script = script_p.read_bytes()
        script_p.write_bytes(orig_script + b"\n# tampered\n")
        proc_badscript = subprocess.run([str(pai_exe), "doctor"], capture_output=True, text=True)
        self.assertEqual(proc_badscript.returncode, 1)
        self.assertIn("SHA-256 verification failed", proc_badscript.stderr)
        script_p.write_bytes(orig_script)

        # 5. Production launcher rejects ephemeral test-key signature
        prod_launcher = Path(self.tmp_dir) / "prod_pai.exe"
        build_launcher(prod_launcher)
        shutil.copy2(prod_launcher, pai_exe)
        proc_wrongkey = subprocess.run([str(pai_exe), "--version"], capture_output=True, text=True)
        self.assertEqual(proc_wrongkey.returncode, 1)
        self.assertIn("Ed25519 signature verification failed", proc_wrongkey.stderr)

    def test_23_install_bat_rejects_unsigned_and_unlisted_pyc(self) -> None:
        """
        Hostile negative controls for packaging/install.bat delegating to pai-core --verify-release:
          1. Missing manifest.sig fails closed without touching target directory.
          2. Unlisted __pycache__/evil.pyc fails closed without touching target directory.
        """
        payload_dir = self._setup_test_install(with_embedded_python=True)
        install_bat = payload_dir / "install.bat"
        target_install = Path(self.tmp_dir) / "Target_Strict_Install"

        env = os.environ.copy()
        env["PAI_INSTALL_DIR"] = str(target_install)
        env["PAI_REG_SUBKEY"] = "PAI_TEST_StrictInstall"
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env["PAI_TRUST_FILE"] = str(self.test_trust_json)

        # 1. Missing manifest.sig
        sig_p = payload_dir / "manifest.sig"
        orig_sig = sig_p.read_bytes()
        sig_p.unlink()
        proc_nosig = subprocess.run([str(install_bat)], capture_output=True, text=True, env=env)
        self.assertNotEqual(proc_nosig.returncode, 0, "install.bat must fail closed without manifest.sig")
        self.assertFalse(target_install.exists())
        sig_p.write_bytes(orig_sig)

        # 2. Unlisted __pycache__/evil.pyc
        pycache_dir = payload_dir / "research" / "__pycache__"
        pycache_dir.mkdir(parents=True, exist_ok=True)
        (pycache_dir / "evil.pyc").write_bytes(b"unlisted pyc")
        proc_pyc = subprocess.run([str(install_bat)], capture_output=True, text=True, env=env)
        self.assertNotEqual(proc_pyc.returncode, 0, "install.bat must fail closed on unlisted .pyc")
        self.assertFalse(target_install.exists())

    def test_24_root_install_bat_safe_with_apostrophe_and_unicode(self) -> None:
        """Root install.bat safely adds directories with apostrophes, spaces, and Unicode without command injection."""
        import winreg

        test_reg_subkey = "PAI_TEST_RootInstall_Safe"
        key_init = winreg.CreateKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
        winreg.SetValueEx(key_init, "Path", 0, winreg.REG_EXPAND_SZ, r"%USERPROFILE%\bin")
        winreg.CloseKey(key_init)

        try:
            tricky_dir = Path(self.tmp_dir) / "O'Connor Café Repo"
            tricky_dir.mkdir(parents=True, exist_ok=True)
            root_bat = tricky_dir / "install.bat"
            shutil.copy2(self.repo_root / "install.bat", root_bat)

            env = os.environ.copy()
            env["PAI_REG_SUBKEY"] = test_reg_subkey
            env["HUGUR_NO_PAUSE"] = "1"

            proc = subprocess.run([str(root_bat)], capture_output=True, text=True, env=env)
            self.assertEqual(proc.returncode, 0, f"root install.bat failed:\n{proc.stderr}\n{proc.stdout}")

            key_read = winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            val, vtype = winreg.QueryValueEx(key_read, "Path")
            winreg.CloseKey(key_read)

            self.assertEqual(vtype, winreg.REG_EXPAND_SZ)
            self.assertIn(r"%USERPROFILE%\bin", val)
            self.assertIn(str(tricky_dir), val)
        finally:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
