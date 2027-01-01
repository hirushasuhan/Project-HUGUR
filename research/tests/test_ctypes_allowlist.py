"""
Policy Test: Ctypes Import Allow-List Enforcement (ADR-011 / Safety Policy)

Enforces that arbitrary Python modules across the repository cannot import
the low-level 'ctypes' module without an explicit architecture review and inclusion
in the approved allow-list.

Approved production modules:
1. hardware_telemetry.py  (Win32 GlobalMemoryStatusEx, GetSystemPowerStatus)
2. memory_probe.py        (Win32 VirtualQueryEx, ProcessMemoryCounters)
3. secure_buffer.py       (C-runtime memset memory zeroization)
4. sandbox_win32.py       (Win32 AppContainer & Job Object restricted runner)
5. shell.py               (Win32 console mode query and Virtual Terminal Processing enablement/restoration per Finding EY, ADR-014)
6. credential_store.py    (Win32 DPAPI CryptProtectData/CryptUnprotectData + LocalFree per FINDING-11, ADR-011)
7. hardware_deep_probe.py (System32-pinned Win32 kernel32/psapi & NVML GPU telemetry per T53, ADR-011)
8. pai_core_ext.py        (SHA-256-pinned in-process Rust core C-ABI shared library loader per T57, ADR-009 Amendment)
"""

import ast
import os
import tempfile
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

APPROVED_CTYPES_MODULES = {
    "hardware_telemetry.py",
    "hardware_deep_probe.py",
    "memory_probe.py",
    "secure_buffer.py",
    "sandbox_win32.py",
    "shell.py",
    "_shell_pkg/terminal.py",
    "credential_store.py",
    "pai_core_ext.py",
}


def _scan_ctypes_imports(root_dir: str) -> tuple[list[str], list[str]]:
    """Scans Python files under root_dir for unapproved ctypes imports.

    Fails closed by recording OSError, UnicodeDecodeError, and SyntaxError
    alongside each offending relative file path.
    """
    offending_modules: list[str] = []
    scan_errors: list[str] = []

    for root, _dirs, files in os.walk(root_dir):
        # Skip test directory, caches, and build artifacts
        rel_root = os.path.relpath(root, root_dir)
        rel_parts = () if rel_root == "." else rel_root.replace("\\", "/").split("/")
        if "tests" in rel_parts:
            continue
        if "__pycache__" in rel_parts or ".git" in rel_parts:
            continue

        for fname in sorted(files):
            if not fname.endswith(".py"):
                continue

            fpath = os.path.join(root, fname)
            rel_path = os.path.relpath(fpath, root_dir)
            try:
                with open(fpath, encoding="utf-8") as f:
                    tree = ast.parse(f.read(), filename=fname)
            except (OSError, UnicodeDecodeError, SyntaxError) as exc:
                scan_errors.append(f"{rel_path}: {type(exc).__name__}: {exc}")
                continue

            has_ctypes = False
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "ctypes" or alias.name.startswith("ctypes."):
                            has_ctypes = True
                            break
                elif isinstance(node, ast.ImportFrom):
                    if node.module == "ctypes" or (
                        node.module and node.module.startswith("ctypes.")
                    ):
                        has_ctypes = True
                        break

            rel_norm = rel_path.replace("\\", "/")
            if (
                has_ctypes
                and rel_norm not in APPROVED_CTYPES_MODULES
                and fname not in APPROVED_CTYPES_MODULES
            ):
                offending_modules.append(rel_path)

    return offending_modules, scan_errors


class TestCtypesAllowlist(unittest.TestCase):
    def test_ctypes_imports_restricted_to_allowlist(self):
        """Ensures only specifically reviewed and approved modules import ctypes."""
        offending_modules, scan_errors = _scan_ctypes_imports(ROOT_DIR)

        self.assertEqual(
            scan_errors,
            [],
            f"Failed to read or parse Python source file(s) during ctypes allow-list scan: {scan_errors}",
        )
        self.assertEqual(
            offending_modules,
            [],
            f"Unauthorized 'ctypes' imports detected outside policy allow-list: {offending_modules}. "
            f"Only {sorted(list(APPROVED_CTYPES_MODULES))} are permitted per ADR-011 and ADR-014.",
        )

    def test_ctypes_scan_fails_closed_on_unparseable_and_unreadable_files(self):
        """Negative control: SyntaxError, UnicodeDecodeError, and OSError must fail closed."""
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_syntax = os.path.join(tmpdir, "broken_syntax.py")
            with open(bad_syntax, "w", encoding="utf-8") as f:
                f.write("import ctypes\ndef broken(:\n")

            offending, errors = _scan_ctypes_imports(tmpdir)
            self.assertEqual(offending, [])
            self.assertEqual(len(errors), 1)
            self.assertIn("broken_syntax.py", errors[0])
            self.assertIn("SyntaxError", errors[0])

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_utf8 = os.path.join(tmpdir, "bad_encoding.py")
            with open(bad_utf8, "wb") as f:
                f.write(b"\xff\xfeimport ctypes\n")

            offending, errors = _scan_ctypes_imports(tmpdir)
            self.assertEqual(offending, [])
            self.assertEqual(len(errors), 1)
            self.assertIn("bad_encoding.py", errors[0])
            self.assertIn("UnicodeDecodeError", errors[0])

        with tempfile.TemporaryDirectory() as tmpdir:
            unreadable = os.path.join(tmpdir, "unreadable.py")
            with open(unreadable, "w", encoding="utf-8") as f:
                f.write("import ctypes\n")

            with mock.patch(
                "builtins.open", side_effect=OSError("simulated permission denied")
            ):
                offending, errors = _scan_ctypes_imports(tmpdir)
            self.assertEqual(offending, [])
            self.assertEqual(len(errors), 1)
            self.assertIn("unreadable.py", errors[0])
            self.assertIn("OSError", errors[0])

    def test_shell_ctypes_usage_restricted_to_approved_console_apis(self):
        """
        Finding FI: Ensures shell.py references NO ctypes or kernel32 attributes
        other than the three approved console mode functions and standard types.
        """
        shell_path = os.path.join(ROOT_DIR, "shell.py")
        self.assertTrue(
            os.path.isfile(shell_path), "shell.py must exist in research root"
        )

        with open(shell_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename="shell.py")

        ALLOWED_KERNEL32_FUNCS = {"GetStdHandle", "GetConsoleMode", "SetConsoleMode"}
        ALLOWED_CTYPES_ATTRS = {"windll", "c_ulong", "POINTER", "byref"}
        ALLOWED_WINTYPES_ATTRS = {"HANDLE", "DWORD", "BOOL"}

        unauthorized = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                if isinstance(node.value, ast.Name) and node.value.id == "kernel32":
                    if node.attr not in ALLOWED_KERNEL32_FUNCS:
                        unauthorized.append(f"kernel32.{node.attr}")
                elif isinstance(node.value, ast.Name) and node.value.id == "ctypes":
                    if node.attr not in ALLOWED_CTYPES_ATTRS:
                        unauthorized.append(f"ctypes.{node.attr}")
                elif isinstance(node.value, ast.Name) and node.value.id == "wintypes":
                    if node.attr not in ALLOWED_WINTYPES_ATTRS:
                        unauthorized.append(f"wintypes.{node.attr}")

        self.assertEqual(
            unauthorized,
            [],
            f"Unauthorized ctypes/kernel32 attribute usage detected in shell.py: {unauthorized}. "
            f"shell.py is restricted exclusively to {sorted(list(ALLOWED_KERNEL32_FUNCS))} per ADR-011 and ADR-014.",
        )

    def test_credential_store_ctypes_usage_restricted_to_approved_dpapi_apis(self):
        """
        FINDING-11: Ensures credential_store.py imports only ctypes and wintypes, and
        references NO crypt32, kernel32, ctypes, or wintypes attributes outside the
        approved DPAPI allow-list.
        """
        cred_path = os.path.join(ROOT_DIR, "credential_store.py")
        self.assertTrue(
            os.path.isfile(cred_path), "credential_store.py must exist in research root"
        )

        with open(cred_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename="credential_store.py")

        ALLOWED_CRYPT32_FUNCS = {"CryptProtectData", "CryptUnprotectData"}
        ALLOWED_KERNEL32_FUNCS = {"LocalFree"}
        ALLOWED_CTYPES_ATTRS = {
            "WinDLL",
            "Structure",
            "POINTER",
            "byref",
            "cast",
            "memset",
            "get_last_error",
        }
        ALLOWED_WINTYPES_ATTRS = {
            "DWORD",
            "PBYTE",
            "BYTE",
            "BOOL",
            "LPCWSTR",
            "LPWSTR",
            "LPVOID",
            "HLOCAL",
        }

        unauthorized = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "ctypes" or alias.name.startswith("ctypes."):
                        if alias.name != "ctypes":
                            unauthorized.append(f"import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module == "ctypes" or (
                    node.module and node.module.startswith("ctypes.")
                ):
                    if node.module != "ctypes" or [a.name for a in node.names] != [
                        "wintypes"
                    ]:
                        unauthorized.append(
                            f"from {node.module} import {[a.name for a in node.names]}"
                        )
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                target = node.value.id
                if target in ("crypt32", "_crypt32"):
                    if node.attr not in ALLOWED_CRYPT32_FUNCS:
                        unauthorized.append(f"{target}.{node.attr}")
                elif target in ("kernel32", "_kernel32"):
                    if node.attr not in ALLOWED_KERNEL32_FUNCS:
                        unauthorized.append(f"{target}.{node.attr}")
                elif target == "ctypes":
                    if node.attr not in ALLOWED_CTYPES_ATTRS:
                        unauthorized.append(f"ctypes.{node.attr}")
                elif target == "wintypes":
                    if node.attr not in ALLOWED_WINTYPES_ATTRS:
                        unauthorized.append(f"wintypes.{node.attr}")

        self.assertEqual(
            unauthorized,
            [],
            f"Unauthorized ctypes/DPAPI usage detected in credential_store.py: {unauthorized}. "
            f"Allowed crypt32={sorted(ALLOWED_CRYPT32_FUNCS)}, kernel32={sorted(ALLOWED_KERNEL32_FUNCS)} per ADR-011.",
        )

    def test_hardware_deep_probe_ctypes_usage_restricted_to_pinned_apis(self):
        """T53: Ensures hardware_deep_probe.py never uses unpinned ctypes.windll and uses only reviewed ctypes APIs."""
        probe_path = os.path.join(ROOT_DIR, "hardware_deep_probe.py")
        self.assertTrue(
            os.path.isfile(probe_path),
            "hardware_deep_probe.py must exist in research root",
        )

        with open(probe_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename="hardware_deep_probe.py")

        ALLOWED_CTYPES_ATTRS = {
            "WinDLL",
            "CDLL",
            "Structure",
            "POINTER",
            "byref",
            "sizeof",
            "create_string_buffer",
            "c_uint",
            "c_uint32",
            "c_int",
            "c_size_t",
            "c_ulonglong",
            "c_void_p",
        }
        unauthorized = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and "wintypes" in node.module
            ):
                unauthorized.append(f"from {node.module}")
            elif (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "ctypes"
            ):
                if node.attr not in ALLOWED_CTYPES_ATTRS:
                    unauthorized.append(f"ctypes.{node.attr}")

        self.assertEqual(
            unauthorized,
            [],
            f"Unauthorized ctypes usage in hardware_deep_probe.py: {unauthorized}",
        )

    def test_pai_core_ext_ctypes_usage_restricted_to_pinned_apis(self):
        """T57 / ADR-009 Amendment: Ensures pai_core_ext.py uses only reviewed ctypes.CDLL and C-ABI primitives."""
        ext_path = os.path.join(ROOT_DIR, "pai_core_ext.py")
        self.assertTrue(
            os.path.isfile(ext_path), "pai_core_ext.py must exist in research root"
        )

        with open(ext_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename="pai_core_ext.py")

        ALLOWED_CTYPES_ATTRS = {
            "CDLL",
            "POINTER",
            "byref",
            "string_at",
            "c_char_p",
            "c_void_p",
            "c_size_t",
            "c_int32",
        }
        unauthorized = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("ctypes."):
                        unauthorized.append(f"import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module == "ctypes" or (
                    node.module and node.module.startswith("ctypes.")
                ):
                    unauthorized.append(
                        f"from {node.module} import {[a.name for a in node.names]}"
                    )
            elif (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "ctypes"
            ):
                if node.attr not in ALLOWED_CTYPES_ATTRS:
                    unauthorized.append(f"ctypes.{node.attr}")

        self.assertEqual(
            unauthorized,
            [],
            f"Unauthorized ctypes usage in pai_core_ext.py: {unauthorized}",
        )


if __name__ == "__main__":
    unittest.main()
