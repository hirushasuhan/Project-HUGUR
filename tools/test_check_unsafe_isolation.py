#!/usr/bin/env python3
"""Unit and negative-control tests for tools/check_unsafe_isolation.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.check_unsafe_isolation import audit_unsafe_isolation, main


class UnsafeIsolationScannerTests(unittest.TestCase):
    def _write(self, root: Path, rel: str, content: str) -> None:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def test_live_repository_passes(self) -> None:
        passed, violations, count = audit_unsafe_isolation(REPO_ROOT)
        self.assertTrue(passed, f"Unexpected violations in repo: {violations}")
        self.assertGreaterEqual(count, 10)

    def test_win32_is_sole_exempt_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(
                root,
                "core/src/win32.rs",
                "#![allow(unsafe_code)]\npub fn ok() { unsafe { std::mem::zeroed() } }\n",
            )
            self._write(root, "core/src/lib.rs", "#![deny(unsafe_code)]\npub mod win32;\n")
            passed, violations, count = audit_unsafe_isolation(root)
            self.assertTrue(passed, violations)
            self.assertEqual(count, 2)

    def test_detects_all_required_unsafe_forms_recursively(self) -> None:
        cases = [
            ("core/src/other.rs", "fn f() { unsafe { } }\n", "unsafe {"),
            ("core/src/sub/deep.rs", "pub unsafe fn f() {}\n", "unsafe fn"),
            ("core/benches/bench.rs", "unsafe trait Foo {}\n", "unsafe trait"),
            ("core/tests/integration.rs", "unsafe impl Send for Bar {}\n", "unsafe impl"),
            ("core/build.rs", 'unsafe extern "C" { fn foo(); }\n', "unsafe extern"),
            ("core/src/nested/mod.rs", "#[allow(unsafe_code)]\nfn f() {}\n", "allow(unsafe_code)"),
            ("core/src/nested/inner.rs", "#![allow(dead_code, unsafe_code)]\n", "allow(unsafe_code)"),
            ("core/src/multiline.rs", "fn f() {\n    unsafe\n    {\n    }\n}\n", "unsafe {"),
        ]
        for rel_path, snippet, expected_label in cases:
            with self.subTest(rel_path=rel_path, expected=expected_label):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    self._write(root, "core/src/win32.rs", "#![allow(unsafe_code)]\n")
                    self._write(root, rel_path, snippet)
                    passed, violations, _ = audit_unsafe_isolation(root)
                    self.assertFalse(passed, f"Expected failure for {rel_path}")
                    self.assertTrue(
                        any(rel_path in v and expected_label in v for v in violations),
                        f"Expected {rel_path} / {expected_label} in {violations}",
                    )
                    self.assertEqual(main(["--root", str(root)]), 1)

    def test_ignores_comments_and_string_literals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(
                root,
                "core/src/safe.rs",
                (
                    "// unsafe { } unsafe fn foo() #[allow(unsafe_code)]\n"
                    "/* nested /* unsafe impl Foo {} */ unsafe extern \"C\" {} */\n"
                    "pub const MSG: &str = \"unsafe { } unsafe fn allow(unsafe_code)\";\n"
                    "pub const RAW: &str = r#\"unsafe trait T {}\"#;\n"
                    "pub fn ok<'a>(s: &'a str) -> char { let _ = s; 'a' }\n"
                ),
            )
            passed, violations, _ = audit_unsafe_isolation(root)
            self.assertTrue(passed, f"False positive in comments/strings: {violations}")

    def test_skips_core_target_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "core/src/lib.rs", "#![deny(unsafe_code)]\n")
            self._write(root, "core/target/debug/build/generated.rs", "unsafe fn generated() {}\n")
            passed, violations, count = audit_unsafe_isolation(root)
            self.assertTrue(passed, violations)
            self.assertEqual(count, 1)

    def test_fails_closed_when_core_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            passed, violations, count = audit_unsafe_isolation(Path(tmp))
            self.assertFalse(passed)
            self.assertEqual(count, 0)
            self.assertTrue(violations)


if __name__ == "__main__":
    unittest.main()
