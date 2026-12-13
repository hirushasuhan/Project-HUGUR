#!/usr/bin/env python3
"""Unit and negative-control tests for tools/check_unsafe_isolation.py."""

from __future__ import annotations

import shutil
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
    def _make_clean_core(self, root: Path) -> Path:
        core = root / "core"
        (core / "pai-core" / "src" / "bin").mkdir(parents=True)
        (core / "win32-telemetry" / "src").mkdir(parents=True)
        (core / "pai-core" / "Cargo.toml").write_text(
            '[package]\nname = "pai-core"\n\n[lints.rust]\nunsafe_code = "forbid"\n',
            encoding="utf-8",
        )
        (core / "pai-core" / "src" / "lib.rs").write_text(
            "#![forbid(unsafe_code)]\npub fn ok() -> u32 { 1 }\n",
            encoding="utf-8",
        )
        (core / "pai-core" / "src" / "bin" / "hugur-core.rs").write_text(
            "#![forbid(unsafe_code)]\nfn main() {}\n",
            encoding="utf-8",
        )
        (core / "pai-core" / "src" / "bin" / "pai-core.rs").write_text(
            "#![forbid(unsafe_code)]\nfn main() {}\n",
            encoding="utf-8",
        )
        (core / "pai-core" / "src" / "bin" / "pai_launcher.rs").write_text(
            "#![forbid(unsafe_code)]\nfn main() {}\n",
            encoding="utf-8",
        )
        (core / "pai-core" / "build.rs").write_text(
            "#![forbid(unsafe_code)]\nfn main() {}\n",
            encoding="utf-8",
        )
        (core / "win32-telemetry" / "src" / "lib.rs").write_text(
            "pub fn ffi() { unsafe { let _ = 1; } }\n",
            encoding="utf-8",
        )
        return core

    def test_real_repo_passes(self) -> None:
        ok, violations = cui.audit_core_unsafe_isolation(REPO_ROOT / "core")
        self.assertTrue(ok, msg=f"Unexpected violations: {violations}")

    def test_negative_control_nested_submodule_unsafe_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            core = self._make_clean_core(Path(td))
            sub = core / "pai-core" / "src" / "nested" / "deep"
            sub.mkdir(parents=True)
            (sub / "mod.rs").write_text("pub fn bad() { unsafe { let _ = 0; } }\n", encoding="utf-8")
            ok, violations = cui.audit_core_unsafe_isolation(core)
            self.assertFalse(ok)
            self.assertTrue(any("nested" in v for v in violations), violations)

    def test_negative_control_unsafe_extern_detected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            core = self._make_clean_core(Path(td))
            (core / "pai-core" / "src" / "ffi.rs").write_text(
                'unsafe extern "C" { fn exit(code: i32); }\n',
                encoding="utf-8",
            )
            ok, violations = cui.audit_core_unsafe_isolation(core)
            self.assertFalse(ok)
            self.assertTrue(any("ffi.rs" in v for v in violations), violations)

    def test_negative_control_allow_unsafe_code_detected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            core = self._make_clean_core(Path(td))
            (core / "pai-core" / "src" / "bypass.rs").write_text(
                "#[allow(unsafe_code)]\npub fn f() {}\n",
                encoding="utf-8",
            )
            ok, violations = cui.audit_core_unsafe_isolation(core)
            self.assertFalse(ok)
            self.assertTrue(any("bypass.rs" in v for v in violations), violations)

    def test_negative_control_build_rs_unsafe_detected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            core = self._make_clean_core(Path(td))
            (core / "pai-core" / "build.rs").write_text(
                "#![forbid(unsafe_code)]\nfn main() { unsafe { let _ = 1; } }\n",
                encoding="utf-8",
            )
            ok, violations = cui.audit_core_unsafe_isolation(core)
            self.assertFalse(ok)
            self.assertTrue(any("build.rs" in v for v in violations), violations)

    def test_negative_control_missing_cargo_forbid_lint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            core = self._make_clean_core(Path(td))
            (core / "pai-core" / "Cargo.toml").write_text(
                '[package]\nname = "pai-core"\n',
                encoding="utf-8",
            )
            ok, violations = cui.audit_core_unsafe_isolation(core)
            self.assertFalse(ok)
            self.assertTrue(any("Cargo.toml" in v for v in violations), violations)


if __name__ == "__main__":
    unittest.main()
