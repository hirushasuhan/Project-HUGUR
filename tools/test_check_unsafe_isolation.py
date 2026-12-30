#!/usr/bin/env python3
"""Unit tests for tools/check_unsafe_isolation.py (ADR-009 unsafe isolation gate)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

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
        passed, violations, scanned = cui.audit_unsafe_isolation(REPO_ROOT)
        self.assertGreater(scanned, 0)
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
                    "#![deny(unsafe_code)]\nfn bad() {\n    unsafe { let _ = 1; }\n}\n"
                ),
                "desktop/src-tauri/src/platform_win32.rs": (
                    "#![allow(unsafe_code)]\nfn ok() { unsafe {} }\n"
                ),
            }
        ) as tmp:
            passed, violations, scanned = cui.audit_unsafe_isolation(Path(tmp))
            self.assertEqual(scanned, 2)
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
            passed, violations, scanned = cui.audit_unsafe_isolation(Path(tmp))
            self.assertEqual(scanned, 2)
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
                    '#![allow(unsafe_code)]\npub unsafe extern "C" fn ok() {}\n'
                ),
                "core/pai_core_ext/src/helper.rs": (
                    "fn sneak() {\n    unsafe { let _ = 42; }\n}\n"
                ),
            }
        ) as tmp:
            passed, violations, scanned = cui.audit_unsafe_isolation(Path(tmp))
            self.assertEqual(scanned, 2)
            self.assertFalse(passed)
            self.assertTrue(
                all(
                    v.rel_path == "core/pai_core_ext/src/helper.rs" for v in violations
                ),
                violations,
            )
            self.assertTrue(
                any(v.kind == "unsafe block" and v.line == 2 for v in violations),
                violations,
            )

    def test_catches_decoy_nested_desktop_platform_win32_rs(self) -> None:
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
            kinds = {v.kind for v in violations}
            self.assertIn("unsafe fn", kinds)
            self.assertIn("unsafe_code lint override", kinds)

    def test_excludes_target_build_directories(self) -> None:
        with self._make_repo(
            {
                "core/src/lib.rs": "#![deny(unsafe_code)]\n",
                "core/pai_core_ext/src/lib.rs": "#![allow(unsafe_code)]\nfn ok() { unsafe {} }\n",
                "core/pai_core_ext/target/debug/build/gen.rs": "fn gen() { unsafe {} }\n",
                "desktop/src-tauri/src/main.rs": "#![deny(unsafe_code)]\nfn main() {}\n",
                "desktop/src-tauri/target/debug/build/out.rs": "fn out() { unsafe {} }\n",
            }
        ) as tmp:
            passed, violations, scanned = cui.audit_unsafe_isolation(Path(tmp))
            self.assertEqual(scanned, 3)
            self.assertTrue(
                passed, f"Expected target/ files to be excluded: {violations}"
            )
            self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
