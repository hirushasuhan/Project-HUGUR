"""
Unit tests for tools/ci_gate_runner.py.

Verifies that:
- Unauthorized skips fail closed with non-zero exit codes in full-suite and differential modes.
- Any skip fails closed with a non-zero exit code in sandbox-suite mode.
- Sub-floor test counts (including 0 tests) fail closed with non-zero exit codes.
- Failed boundary probes on Windows and Linux fail closed with non-zero exit codes.
- Valid mocked passes return exit code 0.
"""

from __future__ import annotations

import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ci_gate_runner  # noqa: E402


def _make_result(
    *,
    tests_run: int = 10,
    failures: int = 0,
    errors: int = 0,
    skipped: list[tuple[str, str]] | None = None,
) -> unittest.TestResult:
    res = unittest.TestResult()
    res.testsRun = tests_run
    for i in range(failures):
        res.failures.append((f"test_fail_{i}", "AssertionError"))
    for i in range(errors):
        res.errors.append((f"test_err_{i}", "RuntimeError"))
    if skipped:
        res.skipped.extend(skipped)
    return res


class TestCIGateRunnerValidation(unittest.TestCase):
    def test_unauthorized_skip_fails(self):
        res = _make_result(
            tests_run=950,
            skipped=[("test_foo", "pai-core binary not built")],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (win32)",
            min_tests=900,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["win32"],
            allow_any_skips=True,
        )
        self.assertFalse(ok)
        self.assertIn("unauthorized skip", msg)
        self.assertIn("pai-core binary not built", msg)

    def test_allowed_skip_passes(self):
        res = _make_result(
            tests_run=950,
            skipped=[("test_sandbox_win32", "Win32 sandbox tests run only on Windows")],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (linux)",
            min_tests=900,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["linux"],
            allow_any_skips=True,
        )
        self.assertTrue(ok, msg)
        self.assertIn("SUCCESS", msg)

    def test_allowed_linux_sandbox_unit_skip_passes_on_win32(self):
        res = _make_result(
            tests_run=950,
            skipped=[
                ("test_sandbox_linux", "Linux sandbox tests run only on Linux"),
                (
                    "test_sandbox_linux_unit",
                    "Linux sandbox unit tests run only on Linux",
                ),
            ],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (win32)",
            min_tests=900,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["win32"],
            allow_any_skips=True,
        )
        self.assertTrue(ok, msg)
        self.assertIn("SUCCESS", msg)

    def test_linux_sandbox_unit_skip_allowed_on_win32_rejected_on_linux(self):
        res = _make_result(
            tests_run=950,
            skipped=[
                (
                    "test_sandbox_linux.TestLinuxSandboxUnit",
                    "Linux sandbox unit tests run only on Linux",
                )
            ],
        )
        ok_win, msg_win = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (win32)",
            min_tests=900,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["win32"],
            allow_any_skips=True,
        )
        self.assertTrue(ok_win, msg_win)
        ok_linux, msg_linux = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (linux)",
            min_tests=900,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["linux"],
            allow_any_skips=True,
        )
        self.assertFalse(ok_linux)
        self.assertIn("unauthorized skip", msg_linux)

    def test_allowed_playwright_browser_e2e_skips_pass_on_linux_and_win32(self):
        for plat in ("linux", "win32"):
            res = _make_result(
                tests_run=950,
                skipped=[
                    (
                        "test_desktop_command_palette",
                        "playwright is not installed in this environment",
                    ),
                    (
                        "test_desktop_command_palette",
                        "Chromium unavailable for Playwright: missing binary",
                    ),
                ],
            )
            ok, msg = ci_gate_runner.validate_test_result(
                res,
                gate_label=f"Full test suite ({plat})",
                min_tests=900,
                allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS[plat],
                allow_any_skips=True,
            )
            self.assertTrue(ok, msg)
            self.assertIn("SUCCESS", msg)

    def test_win32_allows_linux_integration_platform_skips(self):
        res = _make_result(
            tests_run=1096,
            skipped=[
                (
                    "test_sandbox_linux.TestLinuxSandboxUnit",
                    "Linux sandbox unit tests run only on Linux",
                ),
                (
                    "test_t53_rejects_symlink_escaping_trusted_roots",
                    "POSIX symlink test runs on Linux/POSIX",
                ),
                (
                    "test_posix_process_group_teardown",
                    "POSIX process-group teardown test requires POSIX",
                ),
                (
                    "test_detect_system_hardware_uses_root_drive_on_linux",
                    "Linux root drive check",
                ),
            ],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (win32)",
            min_tests=ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["win32"],
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["win32"],
            allow_any_skips=True,
        )
        self.assertTrue(ok, msg)
        self.assertIn("SUCCESS", msg)

    def test_full_suite_allows_optional_playwright_skips_on_linux_and_win32(self):
        for plat in ("linux", "win32"):
            res = _make_result(
                tests_run=1096,
                skipped=[
                    (
                        "test_desktop_accessibility.TestDesktopAccessibility.test_browser_keyboard_model_select_sessions_and_file_tree",
                        "playwright is not installed in this environment",
                    ),
                    (
                        "test_desktop_accessibility.TestDesktopAccessibility.test_browser_keyboard_model_select_sessions_and_file_tree",
                        "Chromium unavailable for Playwright",
                    ),
                ],
            )
            ok, msg = ci_gate_runner.validate_test_result(
                res,
                gate_label=f"Full test suite ({plat})",
                min_tests=ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"][plat],
                allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS[plat],
                allow_any_skips=True,
            )
            self.assertTrue(ok, f"{plat}: {msg}")
            self.assertIn("SUCCESS", msg)

    def test_sub_floor_test_count_fails(self):
        res = _make_result(tests_run=44)
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Differential suite (linux)",
            min_tests=45,
            allowed_skips=ci_gate_runner.DIFFERENTIAL_ALLOWED_SKIPS["linux"],
            allow_any_skips=True,
        )
        self.assertFalse(ok)
        self.assertIn("below required minimum floor of 45", msg)

    def test_zero_tests_fails_even_with_low_floor(self):
        res = _make_result(tests_run=0)
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Linux sandbox suite",
            min_tests=1,
            allow_any_skips=False,
        )
        self.assertFalse(ok)
        self.assertIn("executed 0 test(s)", msg)

    def test_sandbox_suite_forbids_any_skip(self):
        res = _make_result(
            tests_run=12,
            skipped=[("test_a1", "bwrap is not functional")],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Linux sandbox suite",
            min_tests=1,
            allow_any_skips=False,
        )
        self.assertFalse(ok)
        self.assertIn("zero skips are allowed", msg)


class TestCIGateRunnerModes(unittest.TestCase):
    def test_sandbox_probe_win32_failure_returns_nonzero(self):
        fake_mod = types.ModuleType("sandbox_win32")
        fake_mod.probe_win32_boundary = lambda: (False, "canary leaked")
        with mock.patch.dict(sys.modules, {"sandbox_win32": fake_mod}):
            rc = ci_gate_runner.main(["sandbox-probe", "--platform", "win32"])
        self.assertNotEqual(rc, 0)

    def test_sandbox_probe_win32_success_returns_zero(self):
        fake_mod = types.ModuleType("sandbox_win32")
        fake_mod.probe_win32_boundary = lambda: (True, "boundary verified")
        with mock.patch.dict(sys.modules, {"sandbox_win32": fake_mod}):
            rc = ci_gate_runner.main(["sandbox-probe", "--platform", "win32"])
        self.assertEqual(rc, 0)

    def test_sandbox_probe_linux_bwrap_unavailable_returns_nonzero(self):
        fake_mod = types.ModuleType("sandbox_linux")
        fake_mod.is_bwrap_available = lambda: False
        fake_mod.is_bwrap_functional = lambda: True
        fake_mod.probe_linux_boundary = lambda: (True, "ok")
        with mock.patch.dict(sys.modules, {"sandbox_linux": fake_mod}):
            rc = ci_gate_runner.main(["sandbox-probe", "--platform", "linux"])
        self.assertNotEqual(rc, 0)

    def test_sandbox_probe_linux_probe_failure_returns_nonzero(self):
        fake_mod = types.ModuleType("sandbox_linux")
        fake_mod.is_bwrap_available = lambda: True
        fake_mod.is_bwrap_functional = lambda: True
        fake_mod.probe_linux_boundary = lambda: (False, "network canary leaked")
        with mock.patch.dict(sys.modules, {"sandbox_linux": fake_mod}):
            rc = ci_gate_runner.main(["sandbox-probe", "--platform", "linux"])
        self.assertNotEqual(rc, 0)

    def test_sandbox_probe_linux_success_returns_zero(self):
        fake_mod = types.ModuleType("sandbox_linux")
        fake_mod.is_bwrap_available = lambda: True
        fake_mod.is_bwrap_functional = lambda: True
        fake_mod.probe_linux_boundary = lambda: (True, "boundary verified")
        with mock.patch.dict(sys.modules, {"sandbox_linux": fake_mod}):
            rc = ci_gate_runner.main(["sandbox-probe", "--platform", "linux"])
        self.assertEqual(rc, 0)

    def test_sandbox_suite_rejects_skip_with_nonzero_exit(self):
        fake_res = _make_result(tests_run=10, skipped=[("test_x", "skipped on host")])
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=unittest.TestSuite(),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
        ):
            rc = ci_gate_runner.main(
                ["sandbox-suite", "--platform", "win32", "--verbosity", "0"]
            )
        self.assertNotEqual(rc, 0)

    def test_full_suite_rejects_unauthorized_skip_with_nonzero_exit(self):
        fake_res = _make_result(
            tests_run=950, skipped=[("test_x", "unexpected reason")]
        )
        with (
            mock.patch.object(
                unittest.TestLoader, "discover", return_value=unittest.TestSuite()
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
        ):
            rc = ci_gate_runner.main(
                ["full-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc, 0)

    def test_full_suite_allows_playwright_unavailable_skip(self):
        for platform in ("win32", "linux"):
            fake_res = _make_result(
                tests_run=950,
                skipped=[
                    ("test_browser", "playwright is not installed in this environment"),
                    ("test_chromium", "Chromium unavailable for Playwright"),
                ],
            )
            with (
                mock.patch.object(
                    unittest.TestLoader, "discover", return_value=unittest.TestSuite()
                ),
                mock.patch.object(
                    unittest.TextTestRunner, "run", return_value=fake_res
                ),
            ):
                rc = ci_gate_runner.main(
                    ["full-suite", "--platform", platform, "--verbosity", "0"]
                )
            self.assertEqual(rc, 0)

    def test_full_suite_rejects_sub_floor_with_nonzero_exit(self):
        fake_res = _make_result(tests_run=50)
        with (
            mock.patch.object(
                unittest.TestLoader, "discover", return_value=unittest.TestSuite()
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
        ):
            rc = ci_gate_runner.main(
                ["full-suite", "--platform", "win32", "--verbosity", "0"]
            )
        self.assertNotEqual(rc, 0)

    def test_differential_rejects_sub_floor_with_nonzero_exit(self):
        fake_res = _make_result(tests_run=20)
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=unittest.TestSuite(),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
        ):
            rc = ci_gate_runner.main(
                ["differential", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc, 0)

    def test_differential_passes_both_flag_values_when_valid(self):
        seen_flags: list[str | None] = []

        def fake_run(_self, _suite):
            seen_flags.append(os.environ.get("PAI_USE_RUST_CORE"))
            return _make_result(
                tests_run=80,
                skipped=[("test_junction", "Directory junctions are Windows-specific")],
            )

        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=unittest.TestSuite(),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", new=fake_run),
        ):
            rc = ci_gate_runner.main(
                ["differential", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(seen_flags, ["0", "1"])

    def test_full_suite_fails_closed_on_bridge_flag_drift(self):
        import io
        from contextlib import redirect_stderr

        ci_gate_runner.ensure_research_paths()
        import pai_core_bridge

        def mutating_run(_self, _suite):
            pai_core_bridge.PAI_USE_RUST_CORE = False
            return _make_result(tests_run=950)

        stderr_buf = io.StringIO()
        with pai_core_bridge.scoped_bridge_flags(
            use_rust_core=True, require_rust_core=True
        ):
            with (
                mock.patch.object(
                    unittest.TestLoader, "discover", return_value=unittest.TestSuite()
                ),
                mock.patch.object(unittest.TextTestRunner, "run", new=mutating_run),
                redirect_stderr(stderr_buf),
            ):
                rc = ci_gate_runner.main(
                    ["full-suite", "--platform", "linux", "--verbosity", "0"]
                )

        self.assertEqual(rc, 1)
        self.assertIn("bridge flag state drift", stderr_buf.getvalue())
        self.assertIn("attr.PAI_USE_RUST_CORE", stderr_buf.getvalue())

    def test_differential_fails_closed_on_bridge_flag_drift(self):
        import io
        from contextlib import redirect_stderr

        ci_gate_runner.ensure_research_paths()
        import pai_core_bridge

        def mutating_run(_self, _suite):
            if os.environ.get("PAI_USE_RUST_CORE") == "1":
                pai_core_bridge.PAI_USE_RUST_CORE = False
            return _make_result(tests_run=80)

        stderr_buf = io.StringIO()
        with pai_core_bridge.scoped_bridge_flags(use_rust_core=True):
            with (
                mock.patch.object(
                    unittest.TestLoader,
                    "loadTestsFromName",
                    return_value=unittest.TestSuite(),
                ),
                mock.patch.object(unittest.TextTestRunner, "run", new=mutating_run),
                redirect_stderr(stderr_buf),
            ):
                rc = ci_gate_runner.main(
                    ["differential", "--platform", "linux", "--verbosity", "0"]
                )

        self.assertEqual(rc, 1)
        self.assertIn("bridge flag state drift", stderr_buf.getvalue())
        self.assertIn("attr.PAI_USE_RUST_CORE", stderr_buf.getvalue())

    def test_differential_restores_bridge_flags_after_early_failure(self):
        ci_gate_runner.ensure_research_paths()
        import pai_core_bridge

        fake_res = _make_result(tests_run=10)
        with pai_core_bridge.scoped_bridge_flags(use_rust_core=True):
            with (
                mock.patch.object(
                    unittest.TestLoader,
                    "loadTestsFromName",
                    return_value=unittest.TestSuite(),
                ),
                mock.patch.object(
                    unittest.TextTestRunner, "run", return_value=fake_res
                ),
            ):
                rc = ci_gate_runner.main(
                    ["differential", "--platform", "linux", "--verbosity", "0"]
                )
            self.assertEqual(rc, 1)
            self.assertTrue(pai_core_bridge.PAI_USE_RUST_CORE)
            self.assertTrue(pai_core_bridge.HUGUR_USE_RUST_CORE)


if __name__ == "__main__":
    unittest.main()
