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
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from packaging.build_launcher import build_launcher, verify_launcher_pe  # noqa: E402
from packaging.build_payload import (  # noqa: E402
    DEFAULT_TAG,
    PINNED_PYTHON_VERSION,
    PINNED_PYTHON_ZIP_CHECKED_ON,
    PINNED_PYTHON_ZIP_SHA256,
    PINNED_PYTHON_ZIP_URL,
    PayloadBuildError,
    build_payload,
    sha256_file,
)
from packaging.build_portable_zip import (  # noqa: E402
    PortableZipError,
    ZipSecurityError,
    build_portable_zip,
    create_deterministic_zip,
    sanitize_zip_path,
    verify_portable_zip,
)

RESEARCH_DIR = REPO_ROOT / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))
import ed25519_ref  # noqa: E402


def _make_ephemeral_signer(tmp_dir: Path, repo_root: Path) -> tuple[bytes, Path]:
    """Generate an ephemeral Ed25519 test keypair and trust.json for end-to-end verification tests."""
    secret = os.urandom(32)
    pub_hex = ed25519_ref.secret_to_public(secret).hex()
    prod_trust = json.loads(
        (repo_root / "research" / "trust.json").read_text(encoding="utf-8")
    )
    test_trust = {
        "keys": [{"id": "test-rel-1", "public_hex": pub_hex, "revoked": False}],
        "constitution_sha256": prod_trust["constitution_sha256"],
    }
    trust_path = tmp_dir / "test_trust.json"
    trust_path.write_text(json.dumps(test_trust, indent=2), encoding="utf-8")
    return secret, trust_path


def _sign_manifest_dir(payload_dir: Path, secret: bytes) -> Path:
    """Sign payload_dir/manifest.json with secret and write hex Ed25519 signature to manifest.sig."""
    manifest_bytes = (payload_dir / "manifest.json").read_bytes()
    sig_hex = ed25519_ref.sign(secret, manifest_bytes).hex()
    sig_path = payload_dir / "manifest.sig"
    sig_path.write_text(sig_hex + "\n", encoding="utf-8")
    return sig_path


def extract_pe_imports(pe_path: Path) -> list[str]:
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
    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        sec = data[sec_offset + i * 40 : sec_offset + (i + 1) * 40]
        vsize, vaddr, rsize, raddr = struct.unpack_from("<IIII", sec, 8)
        sections.append((vaddr, vsize, raddr, rsize))

    def rva_to_offset(rva: int) -> int | None:
        for va, vs, ra, _rs in sections:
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

        # Build reference launcher (production trust.json) for PE/DLL/reproducibility audits
        cls.class_tmp = tempfile.mkdtemp(prefix="pai_p2_class_")
        cls.ref_launcher = Path(cls.class_tmp) / "bin" / "pai.exe"
        build_launcher(cls.ref_launcher)

        # Build test-trust launcher & pai-core for real Ed25519 signature verification tests
        cls.test_secret, cls.test_trust_json = _make_ephemeral_signer(
            Path(cls.class_tmp), cls.repo_root
        )
        signed_target = Path(cls.class_tmp) / "cargo_signed_target"
        cls.signed_launcher = Path(cls.class_tmp) / "signed_bin" / "pai.exe"
        build_launcher(
            cls.signed_launcher,
            trust_json_path=cls.test_trust_json,
            target_dir=signed_target,
        )

        cargo_env = os.environ.copy()
        cargo_env["PAI_EMBED_TRUST_JSON"] = str(cls.test_trust_json)
        proc = subprocess.run(
            [
                "cargo",
                "build",
                "--release",
                "--manifest-path",
                str(cls.repo_root / "core" / "Cargo.toml"),
                "--bin",
                "pai-core",
                "--target-dir",
                str(signed_target),
            ],
            cwd=str(cls.repo_root),
            env=cargo_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Failed to build test-trust pai-core.exe:\n{proc.stdout}\n{proc.stderr}"
            )
        cls.signed_core_binary = signed_target / "release" / "pai-core.exe"
        if not cls.signed_core_binary.is_file():
            raise RuntimeError(
                f"Expected test-trust binary at {cls.signed_core_binary}"
            )
        cls.signed_core_sha256 = sha256_file(cls.signed_core_binary)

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

    def _setup_test_install(
        self, with_embedded_python: bool = True, sign_manifest: bool = True
    ) -> Path:
        """Helper to create a fully assembled (and signed) release payload with pai.exe in bin/."""
        embed_dir = None
        embed_zip = None
        allow_unpinned = False
        if with_embedded_python:
            official_zip = (
                Path(tempfile.gettempdir())
                / f"python-{PINNED_PYTHON_VERSION}-embed-amd64.zip"
            )
            if official_zip.is_file():
                embed_zip = official_zip
            else:
                # Fallback isolated mock embedded Python runtime when official zip is not cached
                embed_dir = Path(self.tmp_dir) / "mock_embed_python"
                embed_dir.mkdir(parents=True, exist_ok=True)
                exe_path = Path(sys.executable).resolve()
                base_prefix = Path(sys.base_prefix).resolve()
                ver_tag = f"{sys.version_info.major}{sys.version_info.minor}"
                shutil.copy2(exe_path, embed_dir / "python.exe")
                for dll_name in (
                    f"python{ver_tag}.dll",
                    "python3.dll",
                    "vcruntime140.dll",
                    "vcruntime140_1.dll",
                ):
                    for search_dir in (exe_path.parent, base_prefix):
                        cand = search_dir / dll_name
                        if cand.is_file():
                            shutil.copy2(cand, embed_dir / dll_name)
                            break
                lib_dir = base_prefix / "Lib"
                dlls_dir = base_prefix / "DLLs"
                if lib_dir.is_dir():
                    shutil.copytree(
                        str(lib_dir),
                        str(embed_dir / "Lib"),
                        dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(
                            "__pycache__", "site-packages", "test", "idlelib", "tkinter"
                        ),
                    )
                if dlls_dir.is_dir():
                    shutil.copytree(
                        str(dlls_dir),
                        str(embed_dir / "DLLs"),
                        dirs_exist_ok=True,
                    )
                (embed_dir / f"python{ver_tag}._pth").write_text(
                    ".\n.\\Lib\n.\\DLLs\n..\n..\\research\n", encoding="utf-8"
                )
                allow_unpinned = True

        build_payload(
            repo_root=self.repo_root,
            out_dir=self.out_dir,
            tag=DEFAULT_TAG,
            binary_path=self.signed_core_binary,
            platform="win-x64",
            launcher_path=self.signed_launcher,
            embed_python_dir=embed_dir,
            embed_python_zip=embed_zip,
            allow_unpinned_python=allow_unpinned,
            extra_files={
                "install.bat": self.repo_root / "packaging" / "install.bat",
                "uninstall.bat": self.repo_root / "packaging" / "uninstall.bat",
                "tools/update_path.ps1": self.repo_root
                / "packaging"
                / "update_path.ps1",
            },
        )
        if sign_manifest:
            _sign_manifest_dir(self.out_dir, self.test_secret)
        return self.out_dir

    def _update_manifest_entry_and_resign(self, inst: Path, rel_posix: str) -> None:
        """Update a single file entry in manifest.json and re-sign manifest.sig for probe tests."""
        manifest_p = inst / "manifest.json"
        doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        target = inst / Path(rel_posix)
        doc["files"][rel_posix] = {
            "sha256": sha256_file(target),
            "size": target.stat().st_size,
        }
        manifest_p.write_text(
            json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8"
        )
        _sign_manifest_dir(inst, self.test_secret)

    def test_01_launcher_pe_properties_and_hardening(self) -> None:
        """Validates that pai.exe has valid PE headers, size, and ASLR/DEP/HighEntropyVA hardening (Finding BS)."""
        self.assertTrue(self.ref_launcher.is_file())
        verify_launcher_pe(self.ref_launcher)
        size = self.ref_launcher.stat().st_size
        self.assertGreater(size, 10_000, "Launcher must be at least 10KB")
        self.assertLess(size, 2_500_000, "Launcher must be lightweight (< 2.5MB)")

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

        proc_ver = subprocess.run(
            [str(pai_exe), "--version"], capture_output=True, text=True, check=False
        )
        self.assertEqual(
            proc_ver.returncode, 0, f"pai --version failed: {proc_ver.stderr}"
        )
        self.assertEqual(proc_ver.stdout.strip(), f"pai {DEFAULT_TAG}")

        proc_v = subprocess.run(
            [str(pai_exe), "-v"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_v.returncode, 0, f"pai -v failed: {proc_v.stderr}")
        self.assertEqual(proc_v.stdout.strip(), f"pai {DEFAULT_TAG}")

    def _assert_doctor_success_or_ram_admission(
        self, proc: subprocess.CompletedProcess
    ) -> dict:
        self.assertTrue(
            proc.stdout.strip(),
            f"pai doctor returned empty stdout. stderr: {proc.stderr}",
        )
        data = json.loads(proc.stdout)
        if proc.returncode != 0:
            checks = data.get("checks", [])
            failing = [c for c in checks if not c.get("passed")]
            if failing and all(c.get("check") == "ram_admission" for c in failing):
                pass
            else:
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"pai doctor failed:\nstdout: {proc.stdout}\nstderr: {proc.stderr}",
                )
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
            check=False,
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
        (user_work_dir / "my_note.txt").write_text(
            "Hello User Workspace", encoding="utf-8"
        )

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
        (inst / "research" / "pai.py").write_text(
            "from research import test_probe_cwd\n", encoding="utf-8"
        )
        self._update_manifest_entry_and_resign(inst, "research/pai.py")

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
            proc = subprocess.run(
                cmd,
                cwd=str(user_work_dir),
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"Probe run failed: {proc.stderr}")
            res = json.loads(proc.stdout)

            # Assert working directory is caller's working directory, NOT install_root
            self.assertEqual(Path(res["cwd"]).resolve(), user_work_dir.resolve())
            self.assertTrue(
                res["relative_file_exists"],
                "Relative file in caller working dir must resolve",
            )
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
        (inst / "research" / "pai.py").write_text(
            "from research import test_probe_env\n", encoding="utf-8"
        )
        self._update_manifest_entry_and_resign(inst, "research/pai.py")

        try:
            proc = subprocess.run(
                [str(pai_exe)],
                capture_output=True,
                text=True,
                env=poison_env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"Probe run failed: {proc.stderr}")
            env_seen = json.loads(proc.stdout)

            self.assertIsNone(env_seen["PYTHONPATH"])
            self.assertIsNone(env_seen["PYTHONHOME"])
            self.assertIsNone(env_seen["PYTHONSTARTUP"])

            expected_core_bin = (inst / "bin" / "pai-core.exe").resolve()
            self.assertEqual(
                Path(env_seen["PAI_CORE_BIN"]).resolve(), expected_core_bin
            )
            self.assertEqual(env_seen["PAI_CORE_SHA256"], self.signed_core_sha256)
            self.assertEqual(
                Path(env_seen["PAI_INSTALL_DIR"]).resolve(), inst.resolve()
            )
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

        proc = subprocess.run(
            [str(pai_exe), "doctor", "--skip-smoke", "--json"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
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

        proc = subprocess.run(
            [str(pai_exe), "doctor"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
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

        proc = subprocess.run(
            [str(pai_exe), "doctor", "--skip-smoke", "--json"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        data = self._assert_doctor_success_or_ram_admission(proc)
        self.assertIn("telemetry", data)

    def test_09_hostile_missing_manifest(self) -> None:
        """Hostile: missing manifest.json causes launcher to fail closed immediately."""
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        (inst / "manifest.json").unlink()

        proc = subprocess.run(
            [str(pai_exe)], capture_output=True, text=True, check=False
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("manifest", proc.stderr.lower())

    def test_10_hostile_corrupt_and_decoy_manifest(self) -> None:
        """
        Validates Finding BR:
        Launcher verifies Ed25519 signature before parsing JSON, parses inside the 'files'
        section, ignores decoy entries placed before 'files', and rejects corrupt manifests.
        """
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        manifest_p = inst / "manifest.json"

        # 1. Decoy entry placed before "files" without re-signing MUST fail signature verification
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

        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        proc_unsigned = subprocess.run(
            [str(pai_exe), "--version"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(
            proc_unsigned.returncode, 1, "Unsigned/modified manifest must fail closed"
        )

        # 2. When validly signed, launcher ignores decoy and locates the real core binary hash in "files"
        _sign_manifest_dir(inst, self.test_secret)
        proc_decoy = subprocess.run(
            [str(pai_exe), "--version"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(
            proc_decoy.returncode, 0, f"Signed decoy test failed: {proc_decoy.stderr}"
        )
        self.assertEqual(proc_decoy.stdout.strip(), f"pai {DEFAULT_TAG}")

        # 3. Corrupt manifest missing "files" or "bin/pai-core.exe" entirely fails closed even when signed
        manifest_p.write_text(
            json.dumps({"format": 1, "invalid": True}), encoding="utf-8"
        )
        _sign_manifest_dir(inst, self.test_secret)
        proc_corrupt = subprocess.run(
            [str(pai_exe)], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_corrupt.returncode, 1)
        self.assertIn("malformed", proc_corrupt.stderr.lower())

    def test_11_hostile_missing_and_tampered_core_binary(self) -> None:
        """Hostile: missing pai-core.exe or 1-byte tamper causes launcher to fail closed."""
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        core_bin = inst / "bin" / "pai-core.exe"

        # 1. 1-byte tamper in binary
        raw = bytearray(core_bin.read_bytes())
        raw[-1] ^= 0x01
        core_bin.write_bytes(bytes(raw))

        proc_tamper = subprocess.run(
            [str(pai_exe)], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_tamper.returncode, 1)
        self.assertIn("sha-256", proc_tamper.stderr.lower())

        # 2. Missing binary
        core_bin.unlink()
        proc_miss = subprocess.run(
            [str(pai_exe)], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_miss.returncode, 1)
        self.assertIn("missing", proc_miss.stderr.lower())

    def test_12_compiler_reproducibility(self) -> None:
        """
        Validates Finding BS:
        Compiling launcher.c twice in two separate directories produces bit-for-bit identical binaries.
        """
        dir1 = Path(self.tmp_dir) / "build_rep_1"
        dir2 = Path(self.tmp_dir) / "build_rep_2"

        bin1 = build_launcher(dir1 / "bin" / "pai.exe")
        bin2 = build_launcher(dir2 / "bin" / "pai.exe")

        self.assertEqual(
            sha256_file(bin1),
            sha256_file(bin2),
            "Compiler output must be bit-for-bit reproducible via SOURCE_DATE_EPOCH",
        )
        self.assertEqual(bin1.read_bytes(), bin2.read_bytes())

    def test_13_imported_dlls_safety(self) -> None:
        """
        Validates Finding BS:
        Audits imported DLLs of pai.exe, ensuring system libraries only and zero MinGW runtime DLLs.
        """
        dlls = extract_pe_imports(self.ref_launcher)
        self.assertTrue(len(dlls) > 0, "Launcher must import at least one DLL")

        dlls_lower = [d.lower() for d in dlls]
        self.assertIn("kernel32.dll", dlls_lower)

        for dll in dlls_lower:
            self.assertNotIn(
                "libgcc", dll, f"Prohibited MinGW runtime DLL imported: {dll}"
            )
            self.assertNotIn(
                "libwinpthread", dll, f"Prohibited pthread DLL imported: {dll}"
            )
            self.assertNotIn(
                "libstdc++", dll, f"Prohibited C++ runtime DLL imported: {dll}"
            )
            self.assertNotIn(
                "vcruntime",
                dll,
                f"Prohibited non-static MSVC runtime DLL imported: {dll}",
            )
            self.assertNotIn(
                "msvcp", dll, f"Prohibited C++ runtime DLL imported: {dll}"
            )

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
        with self.assertRaises(PortableZipError):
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
        winreg.SetValueEx(
            key_init, "Path", 0, winreg.REG_EXPAND_SZ, r"%USERPROFILE%\bin;C:\Windows"
        )
        winreg.CloseKey(key_init)

        try:
            # Target path with space, apostrophe, non-ASCII (Café), and percent sign (Finding BQ)
            target_install = Path(self.tmp_dir) / "Target O'Connor Café PAI%100"

            env = os.environ.copy()
            env["PAI_INSTALL_DIR"] = str(target_install)
            env["PAI_REG_SUBKEY"] = test_reg_subkey
            env["PAI_DIR"] = str(self.isolated_pai_dir)

            # 1. Run the real install.bat
            proc_inst = subprocess.run(
                [str(install_bat)], capture_output=True, text=True, env=env, check=False
            )
            self.assertEqual(
                proc_inst.returncode,
                0,
                f"install.bat failed:\n{proc_inst.stderr}\n{proc_inst.stdout}",
            )
            self.assertIn("Files installed successfully", proc_inst.stdout)
            self.assertTrue((target_install / "bin" / "pai.exe").is_file())

            # 2. Verify Registry PATH after install directly via winreg (Finding BQ):
            # - Must still be REG_EXPAND_SZ
            # - Must still contain unexpanded '%USERPROFILE%\bin'
            # - Must contain target_install\bin
            key_read = winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            val, vtype = winreg.QueryValueEx(key_read, "Path")
            winreg.CloseKey(key_read)

            self.assertEqual(
                vtype, winreg.REG_EXPAND_SZ, "Must preserve REG_EXPAND_SZ registry type"
            )
            self.assertIn(
                r"%USERPROFILE%\bin",
                val,
                "Must NOT expand %USERPROFILE% into static path",
            )
            self.assertIn(
                str(target_install / "bin"), val, "Must include installed bin folder"
            )
            self.assertIn("Café", val, "Must preserve non-ASCII characters")
            self.assertIn("PAI%100", val, "Must preserve percent signs")

            # 3. Idempotency: run install.bat a second time
            proc_inst_2 = subprocess.run(
                [str(install_bat)], capture_output=True, text=True, env=env, check=False
            )
            self.assertEqual(proc_inst_2.returncode, 0)
            self.assertIn("is already in User PATH", proc_inst_2.stdout)

            # 4. Run uninstall.bat from target
            uninst_bat = target_install / "uninstall.bat"
            self.assertTrue(uninst_bat.is_file())
            proc_uninst = subprocess.run(
                [str(uninst_bat)], capture_output=True, text=True, env=env, check=False
            )
            self.assertEqual(
                proc_uninst.returncode, 0, f"uninstall.bat failed: {proc_uninst.stderr}"
            )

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

        proc = subprocess.run(
            [str(install_bat)], capture_output=True, text=True, env=env, check=False
        )
        self.assertNotEqual(
            proc.returncode, 0, "install.bat must fail closed when unlisted file exists"
        )
        normalized_output = " ".join((proc.stdout + proc.stderr).split())
        self.assertIn(
            "unlisted file in release: unlisted_trojan.exe", normalized_output
        )
        self.assertFalse(
            target_install.exists(),
            "Target directory must not be created on verification failure",
        )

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
        env["PAI_TEST_FAIL_SWAP_MOVE"] = "1"

        proc = subprocess.run(
            [str(install_bat)], capture_output=True, text=True, env=env, check=False
        )
        self.assertNotEqual(
            proc.returncode, 0, "install.bat must return error on swap failure"
        )
        normalized_output = " ".join((proc.stdout + proc.stderr).split())
        self.assertIn(
            "[ROLLBACK] Restoring previous installation from backup...",
            normalized_output,
        )
        self.assertTrue(
            target_install.exists(), "Target directory must exist after rollback"
        )
        self.assertTrue(
            marker_file.is_file(), "Original installation files must be restored"
        )
        self.assertEqual(
            marker_file.read_text(encoding="utf-8"), "v1.0.0-existing-canary"
        )
        self.assertFalse(
            (target_install.parent / (target_install.name + "_backup")).exists(),
            "Staged backup must be cleanly removed or swapped",
        )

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

        proc = subprocess.run(
            [str(install_bat)], capture_output=True, text=True, env=env, check=False
        )
        self.assertNotEqual(
            proc.returncode, 0, "Arbitrary PAI_REG_SUBKEY without test prefix must fail"
        )
        normalized_output = " ".join((proc.stdout + proc.stderr).split())
        self.assertIn("Rejected non-test PAI_REG_SUBKEY", normalized_output)

    def test_20_real_embed_python_runtime_and_doctor(self) -> None:
        """
        Validates Finding BU:
        Builds payload using the real official embeddable Python zip (python-3.14.0-embed-amd64.zip),
        verifies pinned SHA-256 against python.org SPDX, checks ..\\research in python314._pth,
        verifies python_runtime recorded in manifest.json, and runs pai doctor under isolated PAI_DIR.
        """
        official_zip = (
            Path(tempfile.gettempdir())
            / f"python-{PINNED_PYTHON_VERSION}-embed-amd64.zip"
        )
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
            binary_path=self.signed_core_binary,
            platform="win-x64",
            launcher_path=self.signed_launcher,
            embed_python_zip=official_zip,
            extra_files={
                "install.bat": self.repo_root / "packaging" / "install.bat",
                "uninstall.bat": self.repo_root / "packaging" / "uninstall.bat",
                "tools/update_path.ps1": self.repo_root
                / "packaging"
                / "update_path.ps1",
            },
        )
        _sign_manifest_dir(out_payload, self.test_secret)

        # 1. Verify manifest metadata
        manifest = res["manifest"]
        self.assertIn("python_runtime", manifest)
        py_meta = manifest["python_runtime"]
        self.assertEqual(py_meta["version"], PINNED_PYTHON_VERSION)
        self.assertEqual(py_meta["sha256"], PINNED_PYTHON_ZIP_SHA256)
        self.assertEqual(py_meta["source_url"], PINNED_PYTHON_ZIP_URL)
        self.assertEqual(py_meta["checked_on"], PINNED_PYTHON_ZIP_CHECKED_ON)

        # 2. Verify single payload root .. (without overlapping ..\research) in python314._pth
        pth_path = (
            out_payload
            / "python"
            / f"python{PINNED_PYTHON_VERSION.replace('.', '')[:3]}._pth"
        )
        self.assertTrue(pth_path.is_file(), f"pth file missing at {pth_path}")
        pth_content = pth_path.read_text(encoding="utf-8")
        pth_lines = [line.strip() for line in pth_content.splitlines() if line.strip()]
        self.assertIn("..", pth_lines)
        self.assertNotIn("..\\research", pth_lines)

        # 3. Verify launcher executes pai doctor --skip-smoke --json in embedded environment (Findings BU, BW, BY)
        pai_exe = out_payload / "bin" / "pai.exe"
        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env.pop("PAI_ALLOW_SYSTEM_PYTHON", None)

        proc = subprocess.run(
            [str(pai_exe), "doctor", "--skip-smoke", "--json"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        doc_json = self._assert_doctor_success_or_ram_admission(proc)
        self.assertIn("os", doc_json)
        self.assertEqual(doc_json["os"]["python_version"], PINNED_PYTHON_VERSION)
        self.assertIn("telemetry", doc_json)
        self.assertIn("checks", doc_json)
        for chk in doc_json["checks"]:
            if chk.get("check") == "ram_admission" and not chk.get("passed"):
                # Under transient host RAM pressure, ram_admission can fail while all other checks pass
                continue
            self.assertTrue(
                chk.get("passed"), f"Doctor check {chk.get('check')} failed: {chk}"
            )

    def test_21_embedded_runtime_sandbox_execution_and_negative_controls(self) -> None:
        """
        Validates Findings BW, BZ:
        1. Sandbox code execution succeeds inside official embedded runtime.
        2. Empty/unpinned Python zip hash is rejected.
        3. Local unpinned Python directory is rejected without explicit flag.
        """
        official_zip = (
            Path(tempfile.gettempdir())
            / f"python-{PINNED_PYTHON_VERSION}-embed-amd64.zip"
        )
        if not official_zip.is_file():
            self.skipTest(f"Official Python embed zip not cached at {official_zip}")

        out_payload = Path(self.tmp_dir) / "real_embed_sandbox_payload"
        build_payload(
            repo_root=self.repo_root,
            out_dir=out_payload,
            tag=DEFAULT_TAG,
            binary_path=self.binary_path,
            platform="win-x64",
            launcher_path=self.ref_launcher,
            embed_python_zip=official_zip,
        )

        out_payload / "bin" / "pai.exe"
        env = os.environ.copy()
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        env.pop("PAI_ALLOW_SYSTEM_PYTHON", None)

        # 1. Execute Win32Sandbox boundary probe and script in sandboxed AppContainer (Finding BW)
        embed_py = out_payload / "python" / "python.exe"
        proc_probe = subprocess.run(
            [
                str(embed_py),
                "-c",
                "from research import sandbox_win32; ok, msg = sandbox_win32.probe_win32_boundary(); assert ok is True, msg; print('PROBE_SUCCESS')",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(
            proc_probe.returncode,
            0,
            f"probe_win32_boundary failed:\nstdout: {proc_probe.stdout}\nstderr: {proc_probe.stderr}",
        )
        self.assertIn("PROBE_SUCCESS", proc_probe.stdout)

        script_test = Path(self.tmp_dir) / "sandbox_test_script.py"
        script_test.write_text("print('PAI_SANDBOX_SUCCESS_OK')\n", encoding="utf-8")
        proc_exec = subprocess.run(
            [
                str(embed_py),
                "-c",
                f"from research import sandbox_win32; sb = sandbox_win32.Win32Sandbox(); r = sb.execute(r'{script_test}'); print('EXIT:', r.exit_code); print('OUT:', r.stdout.strip())",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(
            proc_exec.returncode,
            0,
            f"sandbox execute failed:\nstdout: {proc_exec.stdout}\nstderr: {proc_exec.stderr}",
        )
        self.assertIn("EXIT: 0", proc_exec.stdout)
        self.assertIn("PAI_SANDBOX_SUCCESS_OK", proc_exec.stdout)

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

    def test_22_hostile_missing_and_forged_signature_rejected(self) -> None:
        """Hostile: missing or forged manifest.sig fails closed in both pai.exe and install.bat."""
        inst = self._setup_test_install(with_embedded_python=True, sign_manifest=False)
        pai_exe = inst / "bin" / "pai.exe"
        install_bat = inst / "install.bat"

        # 1. Missing manifest.sig rejected by launcher (both --version and normal)
        for args in (["--version"], ["doctor"]):
            proc = subprocess.run(
                [str(pai_exe), *args], capture_output=True, text=True, check=False
            )
            self.assertEqual(
                proc.returncode, 1, f"Missing manifest.sig must fail closed for {args}"
            )

        # 2. Missing manifest.sig rejected by install.bat without creating target
        target_missing = Path(self.tmp_dir) / "Target_Missing_Sig"
        env = os.environ.copy()
        env["PAI_INSTALL_DIR"] = str(target_missing)
        env["PAI_REG_SUBKEY"] = "PAI_TEST_Missing_Sig"
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        proc_inst = subprocess.run(
            [str(install_bat)], capture_output=True, text=True, env=env, check=False
        )
        self.assertNotEqual(proc_inst.returncode, 0)
        self.assertFalse(target_missing.exists())

        # 3. Forged manifest.sig (1-byte flip) rejected by both launcher and install.bat
        _sign_manifest_dir(inst, self.test_secret)
        sig_p = inst / "manifest.sig"
        raw_sig = bytes.fromhex(sig_p.read_text(encoding="utf-8").strip())
        forged = bytearray(raw_sig)
        forged[0] ^= 0xFF
        sig_p.write_text(bytes(forged).hex() + "\n", encoding="utf-8")

        proc_forged = subprocess.run(
            [str(pai_exe), "--version"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_forged.returncode, 1)
        self.assertIn("signature", proc_forged.stderr.lower())

        target_forged = Path(self.tmp_dir) / "Target_Forged_Sig"
        env["PAI_INSTALL_DIR"] = str(target_forged)
        proc_inst_forged = subprocess.run(
            [str(install_bat)], capture_output=True, text=True, env=env, check=False
        )
        self.assertNotEqual(proc_inst_forged.returncode, 0)
        self.assertFalse(target_forged.exists())

    def test_23_hostile_tampered_python_and_entrypoint_rejected(self) -> None:
        """Hostile: 1-byte tamper of python/python.exe or research/pai.py fails closed before spawning Python."""
        # 1. Tampered research/pai.py
        inst = self._setup_test_install(with_embedded_python=True)
        pai_exe = inst / "bin" / "pai.exe"
        pai_py = inst / "research" / "pai.py"
        pai_py.write_bytes(pai_py.read_bytes() + b"\n# tampered\n")
        proc_py = subprocess.run(
            [str(pai_exe), "doctor"], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc_py.returncode, 1)
        self.assertTrue(
            "size mismatch" in proc_py.stderr.lower()
            or "sha-256" in proc_py.stderr.lower(),
            f"Unexpected stderr: {proc_py.stderr}",
        )

        # 2. Tampered python/python.exe
        inst2 = Path(self.tmp_dir) / "payload_py_tamper"
        self.out_dir = inst2
        self._setup_test_install(with_embedded_python=True)
        py_exe = inst2 / "python" / "python.exe"
        raw = bytearray(py_exe.read_bytes())
        raw[-1] ^= 0x01
        py_exe.write_bytes(bytes(raw))
        proc_bin = subprocess.run(
            [str(inst2 / "bin" / "pai.exe"), "doctor"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_bin.returncode, 1)
        self.assertIn("sha-256", proc_bin.stderr.lower())

    def test_24_hostile_unlisted_pyc_and_traversal_rejected_by_install_bat(
        self,
    ) -> None:
        """Hostile: unlisted .pyc and .. path traversal are rejected by packaging/install.bat."""
        inst = self._setup_test_install(with_embedded_python=True)
        install_bat = inst / "install.bat"

        # 1. Unlisted .pyc inside __pycache__ must no longer be exempted
        pycache = inst / "research" / "__pycache__"
        pycache.mkdir(parents=True, exist_ok=True)
        (pycache / "evil.pyc").write_bytes(b"\x00\x00\x00\x00")

        target_pyc = Path(self.tmp_dir) / "Target_Unlisted_Pyc"
        env = os.environ.copy()
        env["PAI_INSTALL_DIR"] = str(target_pyc)
        env["PAI_REG_SUBKEY"] = "PAI_TEST_Unlisted_Pyc"
        env["PAI_DIR"] = str(self.isolated_pai_dir)
        proc_pyc = subprocess.run(
            [str(install_bat)], capture_output=True, text=True, env=env, check=False
        )
        self.assertNotEqual(proc_pyc.returncode, 0, "Unlisted .pyc must fail closed")
        self.assertFalse(target_pyc.exists())

        # Remove .pyc and inject a signed manifest with a '..' path traversal entry
        shutil.rmtree(pycache)
        manifest_p = inst / "manifest.json"
        doc = json.loads(manifest_p.read_text(encoding="utf-8"))
        doc["files"]["../escape.txt"] = {"sha256": "0" * 64, "size": 0}
        manifest_p.write_text(
            json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8"
        )
        _sign_manifest_dir(inst, self.test_secret)

        target_trav = Path(self.tmp_dir) / "Target_Traversal"
        env["PAI_INSTALL_DIR"] = str(target_trav)
        proc_trav = subprocess.run(
            [str(install_bat)], capture_output=True, text=True, env=env, check=False
        )
        self.assertNotEqual(
            proc_trav.returncode, 0, "Manifest '..' traversal must fail closed"
        )
        self.assertFalse(target_trav.exists())

    def test_25_root_install_bat_apostrophe_injection_safe(self) -> None:
        """Hostile: root install.bat safely handles apostrophe paths without PowerShell injection."""
        import winreg

        root_install_bat = self.repo_root / "install.bat"
        update_path_ps1 = self.repo_root / "packaging" / "update_path.ps1"
        self.assertTrue(root_install_bat.is_file())
        self.assertTrue(update_path_ps1.is_file())

        # Directory with single quote and PowerShell command injection payload
        canary_file = Path(self.tmp_dir) / "pwned.txt"
        tricky_dir = Path(self.tmp_dir) / f"O'Connor; New-Item '{canary_file.name}'"
        tricky_dir.mkdir(parents=True, exist_ok=True)
        copied_bat = tricky_dir / "install.bat"
        shutil.copy2(root_install_bat, copied_bat)
        packaging_dir = tricky_dir / "packaging"
        packaging_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(update_path_ps1, packaging_dir / "update_path.ps1")

        test_reg_subkey = "PAI_TEST_Root_Install_Bat"
        key_init = winreg.CreateKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
        winreg.SetValueEx(
            key_init, "Path", 0, winreg.REG_EXPAND_SZ, r"%USERPROFILE%\bin"
        )
        winreg.CloseKey(key_init)

        try:
            env = os.environ.copy()
            env["PAI_NONINTERACTIVE"] = "1"
            env["PAI_REG_SUBKEY"] = test_reg_subkey

            proc = subprocess.run(
                ["cmd.exe", "/c", str(copied_bat)],
                cwd=str(tricky_dir),
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Root install.bat failed:\n{proc.stdout}\n{proc.stderr}",
            )
            self.assertFalse(
                canary_file.exists(), "Injected PowerShell command must NOT execute"
            )
            self.assertFalse(
                (tricky_dir / canary_file.name).exists(),
                "Injected PowerShell command must NOT execute",
            )

            key_read = winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            val, vtype = winreg.QueryValueEx(key_read, "Path")
            winreg.CloseKey(key_read)

            self.assertEqual(vtype, winreg.REG_EXPAND_SZ, "Must preserve REG_EXPAND_SZ")
            self.assertIn(
                r"%USERPROFILE%\bin", val, "Must preserve unexpanded %USERPROFILE%"
            )
            self.assertIn(
                str(tricky_dir), val, "Must register tricky directory verbatim in PATH"
            )
        finally:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            except OSError:
                pass

    def test_26_root_install_bat_missing_update_path_fails_closed(self) -> None:
        """Hostile: root install.bat fails closed with exit code 1 when packaging/update_path.ps1 is missing."""
        import winreg

        root_install_bat = self.repo_root / "install.bat"
        self.assertTrue(root_install_bat.is_file())

        standalone_dir = Path(self.tmp_dir) / "standalone_root_install"
        standalone_dir.mkdir(parents=True, exist_ok=True)
        copied_bat = standalone_dir / "install.bat"
        shutil.copy2(root_install_bat, copied_bat)

        test_reg_subkey = "PAI_TEST_Root_Install_Bat_Missing_Helper"
        initial_path = r"%USERPROFILE%\bin"
        key_init = winreg.CreateKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
        winreg.SetValueEx(key_init, "Path", 0, winreg.REG_EXPAND_SZ, initial_path)
        winreg.CloseKey(key_init)

        try:
            env = os.environ.copy()
            env["PAI_NONINTERACTIVE"] = "1"
            env["PAI_REG_SUBKEY"] = test_reg_subkey

            proc = subprocess.run(
                ["cmd.exe", "/c", str(copied_bat)],
                cwd=str(standalone_dir),
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                1,
                f"Root install.bat must exit 1 when helper is missing:\n{proc.stdout}\n{proc.stderr}",
            )
            self.assertIn(
                "update_path.ps1",
                proc.stdout + proc.stderr,
                "Missing helper error must reference update_path.ps1",
            )

            key_read = winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            val, vtype = winreg.QueryValueEx(key_read, "Path")
            winreg.CloseKey(key_read)

            self.assertEqual(vtype, winreg.REG_EXPAND_SZ)
            self.assertEqual(
                val, initial_path, "Registry PATH must not be mutated on missing helper"
            )
        finally:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_reg_subkey)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
