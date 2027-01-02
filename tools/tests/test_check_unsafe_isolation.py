#!/usr/bin/env python3
"""Unit tests for tools/check_unsafe_isolation.py (ADR-009 unsafe isolation gate)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401
REPO_ROOT = TOOLS_DIR.parent

import check_unsafe_isolation as cui  # noqa: E402


class TestCheckUnsafeIsolation(unittest.TestCase):
    def _make_repo(self, files: dict[str, str]) -> tempfile.TemporaryDirectory[str]:
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        for rel, content in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return tmp

    def test_head_repository_passes(self) -> None:
        targets = {
            p.relative_to(REPO_ROOT).as_posix()
            for p in cui.collect_rust_targets(REPO_ROOT)
        }
        self.assertIn("core/src/win32.rs", targets)
        self.assertIn("core/pai_core_ext/src/lib.rs", targets)
        self.assertIn("desktop/src-tauri/src/main.rs", targets)
        self.assertIn("desktop/src-tauri/src/platform_win32.rs", targets)
        self.assertIn("desktop/src-tauri/build.rs", targets)
        passed, violations, scanned = cui.audit_unsafe_isolation(REPO_ROOT)
        self.assertGreaterEqual(scanned, 21)
        self.assertTrue(passed, f"Expected HEAD to pass, got violations: {violations}")
        self.assertEqual(violations, [])

    def test_catches_unsafe_extern(self) -> None:
        with self._make_repo(
            {
                "core/src/lib.rs": "#![deny(unsafe_code)]\npub mod ffi;\n",
                "core/src/ffi.rs": 'unsafe extern "C" {\n    fn foo();\n}\n',
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                any(
                    v.rel_path == "core/src/ffi.rs" and v.kind == "unsafe extern"
                    for v in violations
                ),
                violations,
            )

    def test_catches_allow_unsafe_code_attribute(self) -> None:
        with self._make_repo(
            {
                "core/src/mod_a.rs": "#[allow(unsafe_code)]\nfn f() {}\n",
                "core/src/mod_b.rs": "#![allow(dead_code, unsafe_code)]\nfn g() {}\n",
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            paths = {
                v.rel_path for v in violations if v.kind == "unsafe_code lint override"
            }
            self.assertEqual(paths, {"core/src/mod_a.rs", "core/src/mod_b.rs"})

    def test_catches_unsafe_in_build_rs(self) -> None:
        with self._make_repo(
            {
                "core/build.rs": "fn main() {\n    unsafe { let _ = 1; }\n}\n",
                "core/src/lib.rs": "#![deny(unsafe_code)]\n",
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                any(
                    v.rel_path == "core/build.rs"
                    and v.kind == "unsafe block"
                    and v.line == 2
                    for v in violations
                ),
                violations,
            )

    def test_catches_decoy_nested_win32_rs(self) -> None:
        with self._make_repo(
            {
                "core/src/win32.rs": "#![allow(unsafe_code)]\nfn ok() { unsafe {} }\n",
                "core/src/sub/win32.rs": "#![allow(unsafe_code)]\nunsafe fn decoy() {}\n",
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                all(v.rel_path == "core/src/sub/win32.rs" for v in violations)
            )
            kinds = {v.kind for v in violations}
            self.assertIn("unsafe fn", kinds)
            self.assertIn("unsafe_code lint override", kinds)

    def test_catches_unsafe_fn_trait_impl_and_block(self) -> None:
        with self._make_repo(
            {
                "core/src/bad.rs": (
                    "unsafe trait BadTrait {}\n"
                    "unsafe impl BadTrait for () {}\n"
                    "pub const unsafe fn bad_fn() {}\n"
                    "fn call() { unsafe { bad_fn() } }\n"
                )
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            kinds = {v.kind for v in violations}
            self.assertEqual(
                kinds, {"unsafe trait", "unsafe impl", "unsafe fn", "unsafe block"}
            )

    def test_ignores_comments_and_string_literals(self) -> None:
        with self._make_repo(
            {
                "core/src/clean.rs": (
                    '// unsafe { foo() } unsafe extern "C" #[allow(unsafe_code)]\n'
                    "/* outer /* nested unsafe fn bar() */ unsafe impl Foo for Bar {} */\n"
                    'const A: &str = "unsafe { } unsafe extern #[allow(unsafe_code)]";\n'
                    'const B: &str = r#"unsafe trait X {} allow(unsafe_code)"#;\n'
                    'const C: &[u8] = br##"unsafe fn z() {}"##;\n'
                    "const D: char = '\\'';\n"
                    "fn ok<'a>(s: &'a str) -> &'a str { s }\n"
                )
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertTrue(passed, f"Unexpected false positives: {violations}")

    def test_lifetime_does_not_mask_following_unsafe(self) -> None:
        with self._make_repo(
            {
                "core/src/lifetime_trick.rs": (
                    "fn sneaky<'a>(x: &'a u8) -> &'a u8 {\n    unsafe { x }\n}\n"
                )
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                any(v.kind == "unsafe block" and v.line == 2 for v in violations),
                violations,
            )

    def test_catches_unsafe_in_desktop_main_rs(self) -> None:
        with self._make_repo(
            {
                "desktop/src-tauri/src/main.rs": (
                    "#![deny(unsafe_code)]\nfn main() {\n    unsafe { let _ = 1; }\n}\n"
                ),
                "desktop/src-tauri/src/platform_win32.rs": (
                    "#![allow(unsafe_code)]\nfn ok() { unsafe {} }\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                any(
                    v.rel_path == "desktop/src-tauri/src/main.rs"
                    and v.kind == "unsafe block"
                    and v.line == 3
                    for v in violations
                ),
                violations,
            )

    def test_catches_unsafe_in_desktop_build_rs(self) -> None:
        with self._make_repo(
            {
                "desktop/src-tauri/build.rs": (
                    "fn main() {\n    unsafe { let _ = 1; }\n}\n"
                ),
                "desktop/src-tauri/src/main.rs": "#![deny(unsafe_code)]\nfn main() {}\n",
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                any(
                    v.rel_path == "desktop/src-tauri/build.rs"
                    and v.kind == "unsafe block"
                    and v.line == 2
                    for v in violations
                ),
                violations,
            )

    def test_catches_unsafe_in_non_allowlisted_pai_core_ext_file(self) -> None:
        with self._make_repo(
            {
                "core/pai_core_ext/src/lib.rs": (
                    'pub unsafe extern "C" fn ok() { unsafe {} }\n'
                ),
                "core/pai_core_ext/src/helper.rs": (
                    "pub unsafe fn bad_helper() {}\n"
                    "fn call() { unsafe { bad_helper(); } }\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                all(
                    v.rel_path == "core/pai_core_ext/src/helper.rs" for v in violations
                ),
                violations,
            )
            kinds = {v.kind for v in violations}
            self.assertEqual(kinds, {"unsafe fn", "unsafe block"})

    def test_allows_exact_allowlist_and_excludes_target_directories(self) -> None:
        with self._make_repo(
            {
                "core/src/win32.rs": "#![allow(unsafe_code)]\nfn a() { unsafe {} }\n",
                "core/pai_core_ext/src/lib.rs": (
                    'pub unsafe extern "C" fn b() { unsafe {} }\n'
                ),
                "desktop/src-tauri/src/platform_win32.rs": (
                    "#![allow(unsafe_code)]\nfn c() { unsafe {} }\n"
                ),
                "core/pai_core_ext/target/debug/build/generated.rs": (
                    "fn gen() { unsafe {} }\n"
                ),
                "desktop/src-tauri/target/debug/build/generated.rs": (
                    "fn gen() { unsafe {} }\n"
                ),
            }
        ) as tmp:
            passed, violations, scanned = cui.audit_unsafe_isolation(Path(tmp))
            self.assertTrue(passed, f"Expected allowlisted files to pass: {violations}")
            self.assertEqual(scanned, 3)

    def test_catches_decoy_nested_platform_win32_rs(self) -> None:
        with self._make_repo(
            {
                "desktop/src-tauri/src/platform_win32.rs": (
                    "#![allow(unsafe_code)]\nfn ok() { unsafe {} }\n"
                ),
                "desktop/src-tauri/src/sub/platform_win32.rs": (
                    "#![allow(unsafe_code)]\nunsafe fn decoy() {}\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = cui.audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertTrue(
                all(
                    v.rel_path == "desktop/src-tauri/src/sub/platform_win32.rs"
                    for v in violations
                ),
                violations,
            )


if __name__ == "__main__":
    unittest.main()
