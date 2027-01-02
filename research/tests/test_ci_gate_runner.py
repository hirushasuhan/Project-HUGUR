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

import ast
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = REPO_ROOT / "tools"

import _bootstrap  # noqa: E402, F401

from tools import ci_gate_runner, detect_desktop_ci_changes  # noqa: E402


class _CountedSuite(unittest.TestSuite):
    def __init__(self, count: int) -> None:
        super().__init__()
        self._count = count

    def countTestCases(self) -> int:
        return self._count


def _counted_suite_loader(total: int):
    remaining = [total]

    def _load(*_args, **_kwargs) -> unittest.TestSuite:
        count = remaining[0]
        remaining[0] = 0
        return _CountedSuite(count)

    return _load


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
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["win32"] + 100,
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
                tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"][plat] + 100,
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

    def test_all_allowlisted_skips_with_zero_executed_fails_closed(self):
        floor = ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"]
        res = _make_result(
            tests_run=floor,
            skipped=[
                (f"test_skipped_{i}", "Win32 sandbox tests run only on Windows")
                for i in range(floor)
            ],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (linux)",
            min_tests=floor,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["linux"],
            allow_any_skips=True,
        )
        self.assertFalse(ok)
        self.assertIn("FATAL:", msg)
        self.assertIn("executed 0 test(s)", msg)
        self.assertIn(f"total={floor}", msg)
        self.assertIn(f"skipped={floor}", msg)
        self.assertIn(f"below required minimum floor of {floor}", msg)

    def test_allowlisted_skips_dropping_executed_below_floor_fails_closed(self):
        floor = ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"]
        res = _make_result(
            tests_run=floor,
            skipped=[("test_win_only", "Win32 sandbox tests run only on Windows")],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (linux)",
            min_tests=floor,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["linux"],
            allow_any_skips=True,
        )
        self.assertFalse(ok)
        self.assertIn(f"executed {floor - 1} test(s)", msg)
        self.assertIn(f"total={floor}", msg)
        self.assertIn("skipped=1", msg)

    def test_executed_count_meeting_floor_with_allowlisted_skips_reports_all_counts(
        self,
    ):
        floor = ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"]
        skip_count = 5
        res = _make_result(
            tests_run=floor + skip_count,
            skipped=[
                (f"test_win_only_{i}", "Win32 sandbox tests run only on Windows")
                for i in range(skip_count)
            ],
        )
        ok, msg = ci_gate_runner.validate_test_result(
            res,
            gate_label="Full test suite (linux)",
            min_tests=floor,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["linux"],
            allow_any_skips=True,
        )
        self.assertTrue(ok, msg)
        self.assertIn("SUCCESS:", msg)
        self.assertIn(f"{floor} executed", msg)
        self.assertIn(f"{floor + skip_count} total tests run", msg)
        self.assertIn(f"{skip_count} allowed skips", msg)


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
        fake_res = _make_result(
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["sandbox-suite"]["win32"] + 5,
            skipped=[("test_x", "skipped on host")],
        )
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
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"] + 50,
            skipped=[("test_x", "unexpected reason")],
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
            total = ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"][platform] + 50
            fake_res = _make_result(
                tests_run=total,
                skipped=[
                    ("test_browser", "playwright is not installed in this environment"),
                    ("test_chromium", "Chromium unavailable for Playwright"),
                ],
            )
            with (
                mock.patch.object(
                    unittest.TestLoader, "discover", return_value=_CountedSuite(total)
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
        total = ci_gate_runner.DEFAULT_MIN_TESTS["differential"]["linux"] + 10
        mod_count = len(ci_gate_runner.DIFFERENTIAL_MODULES)
        call_idx = [0]

        def _load_diff(_self, _name):
            idx = call_idx[0] % mod_count
            call_idx[0] += 1
            return _CountedSuite(total if idx == 0 else 0)

        def fake_run(_self, _suite):
            seen_flags.append(os.environ.get("PAI_USE_RUST_CORE"))
            return _make_result(
                tests_run=total,
                skipped=[("test_junction", "Directory junctions are Windows-specific")],
            )

        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                new=_load_diff,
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

        total = ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"] + 50

        def mutating_run(_self, _suite):
            pai_core_bridge.PAI_USE_RUST_CORE = False
            return _make_result(tests_run=total)

        stderr_buf = io.StringIO()
        with pai_core_bridge.scoped_bridge_flags(
            use_rust_core=True, require_rust_core=True
        ):
            with (
                mock.patch.object(
                    unittest.TestLoader, "discover", return_value=_CountedSuite(total)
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

        total = ci_gate_runner.DEFAULT_MIN_TESTS["differential"]["linux"] + 10
        mod_count = len(ci_gate_runner.DIFFERENTIAL_MODULES)
        call_idx = [0]

        def _load_diff(_self, _name):
            idx = call_idx[0] % mod_count
            call_idx[0] += 1
            return _CountedSuite(total if idx == 0 else 0)

        def mutating_run(_self, _suite):
            if os.environ.get("PAI_USE_RUST_CORE") == "1":
                pai_core_bridge.PAI_USE_RUST_CORE = False
            return _make_result(tests_run=total)

        stderr_buf = io.StringIO()
        with pai_core_bridge.scoped_bridge_flags(use_rust_core=True):
            with (
                mock.patch.object(
                    unittest.TestLoader,
                    "loadTestsFromName",
                    new=_load_diff,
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
        from research import pai_core_bridge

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


class TestBrowserSuiteAndPlaywrightHelper(unittest.TestCase):
    @staticmethod
    def _scan_playwright_imports(repo_root: Path) -> set[str]:
        """Independently scan test trees for AST imports of playwright or playwright_test_helper."""
        found: set[str] = set()
        for rel_dir in ("research/tests", "tests", "desktop/tests/browser"):
            base = repo_root / rel_dir
            if not base.is_dir():
                continue
            for candidate in sorted(base.rglob("test_*.py")):
                if not candidate.is_file() or "__pycache__" in candidate.parts:
                    continue
                tree = ast.parse(
                    candidate.read_text(encoding="utf-8"), filename=str(candidate)
                )
                imports_pw = False
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if (
                                alias.name == "playwright"
                                or alias.name.startswith("playwright.")
                                or alias.name
                                in (
                                    "playwright_test_helper",
                                    "tools.playwright_test_helper",
                                )
                            ):
                                imports_pw = True
                                break
                    elif isinstance(node, ast.ImportFrom):
                        mod = node.module or ""
                        if (
                            mod == "playwright"
                            or mod.startswith("playwright.")
                            or mod
                            in (
                                "playwright_test_helper",
                                "tools.playwright_test_helper",
                            )
                            or (
                                mod == "tools"
                                and any(
                                    alias.name == "playwright_test_helper"
                                    for alias in node.names
                                )
                            )
                        ):
                            imports_pw = True
                    if imports_pw:
                        found.add(candidate.relative_to(repo_root).as_posix())
                        break
        return found

    def test_discover_browser_test_files_finds_all_playwright_suites_only(self):
        discovered = ci_gate_runner.discover_browser_test_files()
        rel_paths = {
            p.relative_to(ci_gate_runner.REPO_ROOT).as_posix() for p in discovered
        }
        expected_from_ast = self._scan_playwright_imports(ci_gate_runner.REPO_ROOT)
        self.assertEqual(
            rel_paths,
            expected_from_ast,
            f"Browser discovery drift! Missing: {sorted(expected_from_ast - rel_paths)}, "
            f"Unexpected: {sorted(rel_paths - expected_from_ast)}",
        )
        self.assertIn("research/tests/test_chat_followups.py", rel_paths)
        # Non-browser suites that merely mention "playwright" in strings/mocks must not be discovered.
        for non_browser in (
            "research/tests/test_autonomy_and_skill_eval.py",
            "research/tests/test_ci_gate_runner.py",
            "research/tests/test_skill_learner_and_coref.py",
        ):
            self.assertNotIn(non_browser, rel_paths)

    def test_discover_browser_test_files_auto_discovers_new_playwright_module(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research" / "tests").mkdir(parents=True)
            (root / "desktop" / "tests" / "browser").mkdir(parents=True)
            pw_file = root / "research" / "tests" / "test_synthetic_pw_browser.py"
            pw_file.write_text(
                "from playwright.sync_api import sync_playwright\n",
                encoding="utf-8",
            )
            helper_file = root / "research" / "tests" / "test_synthetic_helper.py"
            helper_file.write_text(
                "from tools.playwright_test_helper import start_playwright_chromium\n",
                encoding="utf-8",
            )
            from_tools_file = (
                root / "research" / "tests" / "test_synthetic_tools_import.py"
            )
            from_tools_file.write_text(
                "from tools import playwright_test_helper\n",
                encoding="utf-8",
            )
            desktop_browser_file = (
                root / "desktop" / "tests" / "browser" / "test_dummy_helper_browser.py"
            )
            desktop_browser_file.write_text(
                "import unittest\n",
                encoding="utf-8",
            )
            plain_file = root / "research" / "tests" / "test_plain_unit.py"
            plain_file.write_text(
                "import sys\n"
                "from unittest import mock\n"
                "MSG = 'playwright is not installed'\n"
                "PATCH = mock.patch.dict(sys.modules, {'playwright': None})\n",
                encoding="utf-8",
            )
            discovered = ci_gate_runner.discover_browser_test_files(repo_root=root)
            self.assertEqual(
                discovered,
                [
                    helper_file,
                    pw_file,
                    from_tools_file,
                    desktop_browser_file,
                ],
            )

    def test_is_playwright_test_file_fails_closed_on_syntax_error(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "research" / "tests").mkdir(parents=True)
            broken = root / "research" / "tests" / "test_broken_syntax.py"
            broken.write_text("def broken(:\n    pass\n", encoding="utf-8")
            with self.assertRaises(SyntaxError):
                ci_gate_runner.is_playwright_test_file(broken)
            with self.assertRaises(SyntaxError):
                ci_gate_runner.discover_browser_test_files(repo_root=root)

    def test_detect_desktop_ci_changes_marks_chat_followups_desktop_true(self):
        result = detect_desktop_ci_changes.evaluate_changed_files(
            ["research/tests/test_chat_followups.py"]
        )
        self.assertTrue(result.desktop)
        self.assertFalse(result.fail_open)
        self.assertEqual(
            result.matches,
            (
                (
                    "research/tests/test_chat_followups.py",
                    "browser_suite:discover_browser_test_files",
                ),
            ),
        )

    def test_browser_suite_sets_require_env_and_enforces_zero_skips_and_floor(self):
        browser_floor = ci_gate_runner.DEFAULT_MIN_TESTS["browser-suite"]["linux"]
        passing_count = browser_floor + 5
        sub_floor_count = browser_floor - 1
        seen_env: list[str | None] = []

        def fake_run(_self, _suite):
            seen_env.append(os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS"))
            return _make_result(tests_run=passing_count)

        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_browser_test_module",
                return_value=types.ModuleType("dummy_browser"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(passing_count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", new=fake_run),
        ):
            rc = ci_gate_runner.main(
                ["browser-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(seen_env, ["1"])

        # Sub-floor (< browser_floor) fails closed.
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_browser_test_module",
                return_value=types.ModuleType("dummy_browser"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(sub_floor_count),
            ),
            mock.patch.object(
                unittest.TextTestRunner,
                "run",
                return_value=_make_result(tests_run=sub_floor_count),
            ),
        ):
            rc_floor = ci_gate_runner.main(
                ["browser-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_floor, 0)

        # Any skip fails closed even if the skip reason is allowlisted in full-suite.
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_browser_test_module",
                return_value=types.ModuleType("dummy_browser"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(passing_count),
            ),
            mock.patch.object(
                unittest.TextTestRunner,
                "run",
                return_value=_make_result(
                    tests_run=passing_count,
                    skipped=[
                        (
                            "test_browser",
                            "playwright is not installed in this environment",
                        )
                    ],
                ),
            ),
        ):
            rc_skip = ci_gate_runner.main(
                ["browser-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_skip, 0)

    def test_playwright_helper_fail_closed_and_canonical_skip_reasons(self):
        import importlib

        playwright_test_helper = importlib.import_module("tools.playwright_test_helper")

        orig_import = __import__

        def _block_playwright(name, *args, **kwargs):
            if name == "playwright" or name.startswith("playwright."):
                raise ImportError("blocked playwright")
            return orig_import(name, *args, **kwargs)

        # Missing playwright with HUGUR_REQUIRE_BROWSER_TESTS=1 -> AssertionError.
        with (
            mock.patch.dict(os.environ, {"HUGUR_REQUIRE_BROWSER_TESTS": "1"}),
            mock.patch("builtins.__import__", side_effect=_block_playwright),
        ):
            with self.assertRaises(AssertionError):
                playwright_test_helper.start_playwright_chromium()

        # Missing playwright without HUGUR_REQUIRE_BROWSER_TESTS -> canonical SkipTest.
        env_without = {
            k: v for k, v in os.environ.items() if k != "HUGUR_REQUIRE_BROWSER_TESTS"
        }
        with (
            mock.patch.dict(os.environ, env_without, clear=True),
            mock.patch("builtins.__import__", side_effect=_block_playwright),
        ):
            with self.assertRaises(unittest.SkipTest) as skip_ctx:
                playwright_test_helper.start_playwright_chromium()
            reason = str(skip_ctx.exception)
            for plat in ("win32", "linux"):
                self.assertTrue(
                    any(
                        allowed in reason
                        for allowed in ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS[plat]
                    ),
                    f"Skip reason {reason!r} not allowlisted on {plat}",
                )

        # Chromium launch failure cleans up pw.stop() and fails closed / skips cleanly.
        fake_pw = mock.MagicMock()
        fake_pw.chromium.launch.side_effect = RuntimeError("missing browser binary")
        fake_sync_pw = mock.MagicMock()
        fake_sync_pw.return_value.start.return_value = fake_pw

        with (
            mock.patch.dict(os.environ, {"HUGUR_REQUIRE_BROWSER_TESTS": "1"}),
            mock.patch.object(
                playwright_test_helper,
                "require_sync_playwright",
                return_value=fake_sync_pw,
            ),
        ):
            with self.assertRaises(AssertionError):
                playwright_test_helper.start_playwright_chromium()
            fake_pw.stop.assert_called_once()

        fake_pw.stop.reset_mock()
        with (
            mock.patch.dict(os.environ, env_without, clear=True),
            mock.patch.object(
                playwright_test_helper,
                "require_sync_playwright",
                return_value=fake_sync_pw,
            ),
        ):
            with self.assertRaises(unittest.SkipTest) as launch_skip_ctx:
                playwright_test_helper.start_playwright_chromium()
            fake_pw.stop.assert_called_once()
            launch_reason = str(launch_skip_ctx.exception)
            for plat in ("win32", "linux"):
                self.assertTrue(
                    any(
                        allowed in launch_reason
                        for allowed in ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS[plat]
                    ),
                    f"Launch skip reason {launch_reason!r} not allowlisted on {plat}",
                )


class TestCIGateRunnerFloorDrift(unittest.TestCase):
    def test_differential_modules_include_native_core_ext(self):
        self.assertEqual(
            ci_gate_runner.DIFFERENTIAL_MODULES,
            (
                "test_bridge_differential",
                "test_ingest_differential",
                "test_updater_differential",
                "test_native_core_ext",
            ),
        )

    def test_default_min_tests_tracks_discovered_suite_counts(self):
        ci_gate_runner.ensure_research_paths()
        orig_cwd = os.getcwd()
        orig_modules = dict(sys.modules)
        loader = unittest.TestLoader()
        try:
            os.chdir(str(ci_gate_runner.RESEARCH_DIR))
            full_count = loader.discover("tests").countTestCases()
            differential_count = unittest.TestSuite(
                [
                    loader.loadTestsFromName(mod)
                    for mod in ci_gate_runner.DIFFERENTIAL_MODULES
                ]
            ).countTestCases()
            sandbox_counts = {
                "win32": loader.loadTestsFromName(
                    "tests.test_sandbox_win32"
                ).countTestCases(),
                "linux": loader.loadTestsFromName(
                    "tests.test_sandbox_linux"
                ).countTestCases(),
            }

            os.chdir(str(ci_gate_runner.REPO_ROOT))
            browser_files = ci_gate_runner.discover_browser_test_files()
            research_browser_count = 0
            root_browser_count = 0
            for test_file in browser_files:
                mod = ci_gate_runner._load_browser_test_module(test_file)
                count = loader.loadTestsFromModule(mod).countTestCases()
                if ci_gate_runner.TESTS_DIR in test_file.parents:
                    research_browser_count += count
                elif ci_gate_runner.DESKTOP_BROWSER_TESTS_DIR in test_file.parents:
                    root_browser_count += count
                else:
                    self.fail(
                        f"Unexpected browser test location outside research/tests/ and desktop/tests/browser/: {test_file}"
                    )
            browser_total = research_browser_count + root_browser_count
            root_unit_files = ci_gate_runner.discover_root_unit_test_files()
            root_unit_count = 0
            for test_file in root_unit_files:
                mod = ci_gate_runner._load_root_unit_test_module(test_file)
                root_unit_count += loader.loadTestsFromModule(mod).countTestCases()
            desktop_scripts_files = ci_gate_runner.discover_desktop_scripts_test_files()
            desktop_scripts_count = 0
            for test_file in desktop_scripts_files:
                mod = ci_gate_runner._load_desktop_scripts_test_module(test_file)
                desktop_scripts_count += loader.loadTestsFromModule(
                    mod
                ).countTestCases()
            desktop_unit_files = ci_gate_runner.discover_desktop_unit_test_files()
            desktop_unit_count = 0
            for test_file in desktop_unit_files:
                mod = ci_gate_runner._load_desktop_unit_test_module(test_file)
                desktop_unit_count += loader.loadTestsFromModule(mod).countTestCases()
            tools_unit_files = ci_gate_runner.discover_tools_unit_test_files()
            tools_unit_count = 0
            for test_file in tools_unit_files:
                mod = ci_gate_runner._load_root_unit_test_module(test_file)
                tools_unit_count += loader.loadTestsFromModule(mod).countTestCases()
        finally:
            os.chdir(orig_cwd)
            for mod_name in list(sys.modules):
                if mod_name not in orig_modules:
                    sys.modules.pop(mod_name, None)
            for mod_name, mod_obj in orig_modules.items():
                if sys.modules.get(mod_name) is not mod_obj:
                    sys.modules[mod_name] = mod_obj

        js_suite_count = len(ci_gate_runner.discover_js_test_files())

        discovered_by_mode: dict[str, dict[str, int]] = {
            "sandbox-suite": sandbox_counts,
            "full-suite": {
                "win32": full_count,
                "linux": full_count,
            },
            "differential": {
                "win32": differential_count,
                "linux": differential_count,
            },
            "browser-suite": {
                "win32": browser_total,
                "linux": browser_total,
            },
            "root-unit-suite": {
                "win32": root_unit_count,
                "linux": root_unit_count,
            },
            "desktop-scripts": {
                "win32": desktop_scripts_count,
                "linux": desktop_scripts_count,
            },
            "desktop-unit-suite": {
                "win32": desktop_unit_count,
                "linux": desktop_unit_count,
            },
            "tools-unit-suite": {
                "win32": tools_unit_count,
                "linux": tools_unit_count,
            },
            "js-suite": {
                "win32": js_suite_count,
                "linux": js_suite_count,
            },
        }

        self.assertEqual(
            set(ci_gate_runner.DEFAULT_MIN_TESTS.keys()),
            set(discovered_by_mode.keys()),
        )
        self.assertEqual(
            ci_gate_runner.DESKTOP_SCRIPTS_MIN_TESTS,
            ci_gate_runner.DEFAULT_MIN_TESTS["desktop-scripts"]["linux"],
        )

        for mode, platform_floors in ci_gate_runner.DEFAULT_MIN_TESTS.items():
            for platform, floor in platform_floors.items():
                discovered = discovered_by_mode[mode][platform]
                self.assertGreater(
                    discovered,
                    0,
                    f"{mode} ({platform}) discovered 0 tests",
                )
                ratio = floor / discovered
                self.assertGreaterEqual(
                    floor * 100,
                    discovered * 95,
                    f"DEFAULT_MIN_TESTS[{mode!r}][{platform!r}]={floor} drifted below 95% "
                    f"of discovered count {discovered} ({ratio:.1%})",
                )
                self.assertLessEqual(
                    floor,
                    discovered,
                    f"DEFAULT_MIN_TESTS[{mode!r}][{platform!r}]={floor} exceeds "
                    f"discovered count {discovered} ({ratio:.1%})",
                )

        self.assertGreater(
            research_browser_count,
            0,
            "Expected Playwright browser tests under research/tests/",
        )
        self.assertGreater(
            root_browser_count,
            0,
            "Expected Playwright browser tests under tests/",
        )
        for platform, floor in ci_gate_runner.DEFAULT_MIN_TESTS[
            "browser-suite"
        ].items():
            self.assertGreater(
                floor,
                research_browser_count,
                f"browser-suite ({platform}) floor {floor} must exceed research/tests/ count "
                f"({research_browser_count}) so losing tests/ fails CI",
            )
            self.assertGreater(
                floor,
                root_browser_count,
                f"browser-suite ({platform}) floor {floor} must exceed tests/ count "
                f"({root_browser_count}) so losing research/tests/ fails CI",
            )

    def test_docstring_has_no_hardcoded_floor_literals_and_references_manifest(self):
        import re

        doc = ci_gate_runner.__doc__ or ""
        self.assertIn("tools/ci_gate_floors.json", doc)
        hardcoded = re.findall(r">=\s*\d+", doc)
        self.assertEqual(
            hardcoded,
            [],
            f"tools/ci_gate_runner.py docstring must not hardcode floor literals: {hardcoded}",
        )
        runner_source = (TOOLS_DIR / "ci_gate_runner.py").read_text(encoding="utf-8")
        self.assertNotIn(
            'DEFAULT_MIN_TESTS["tools-unit-suite"].get(plat, 200)',
            runner_source,
            "Stale hardcoded 200 fallback must be removed from run_tools_unit_suite",
        )

    def test_execution_parity_enforced_and_fixture_skips_accounted(self):
        # 1. Exact execution parity passes.
        ok, msg = ci_gate_runner.validate_test_result(
            _make_result(tests_run=10),
            gate_label="Parity test",
            min_tests=10,
            allow_any_skips=False,
            discovered_tests=10,
        )
        self.assertTrue(ok, msg)

        # 2. Fewer tests executed than discovered fails closed.
        ok_short, msg_short = ci_gate_runner.validate_test_result(
            _make_result(tests_run=9),
            gate_label="Parity test",
            min_tests=8,
            allow_any_skips=False,
            discovered_tests=10,
        )
        self.assertFalse(ok_short)
        self.assertIn("execution parity mismatch", msg_short)

        # 3. Discovered count below floor fails closed.
        ok_floor, msg_floor = ci_gate_runner.validate_test_result(
            _make_result(tests_run=9),
            gate_label="Parity test",
            min_tests=10,
            allow_any_skips=False,
            discovered_tests=9,
        )
        self.assertFalse(ok_floor)
        self.assertIn("below required minimum floor of 10", msg_floor)

        # 4. Live setUpClass allowlisted skip accounts for all methods in that class.
        class _PassingCase(unittest.TestCase):
            def test_one(self):
                pass

            def test_two(self):
                pass

        class _SkippedClassCase(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                raise unittest.SkipTest(
                    "playwright is not installed in this environment"
                )

            def test_browser_a(self):
                pass

            def test_browser_b(self):
                pass

            def test_browser_c(self):
                pass

        loader = unittest.TestLoader()
        live_suite = unittest.TestSuite(
            [
                loader.loadTestsFromTestCase(_PassingCase),
                loader.loadTestsFromTestCase(_SkippedClassCase),
            ]
        )
        rc_live = ci_gate_runner._execute_and_validate_suite(
            live_suite,
            gate_label="Live fixture skip parity test",
            min_tests=5,
            verbosity=0,
            timeout_seconds=0,
            allowed_skips=ci_gate_runner.FULL_SUITE_ALLOWED_SKIPS["linux"],
            allow_any_skips=True,
        )
        self.assertEqual(rc_live, 0)

    def test_floor_manifest_refresh_and_min_tests_override(self):
        import json
        import tempfile

        self.assertEqual(
            ci_gate_runner.get_min_tests_floor(
                "tools-unit-suite", "linux", min_tests=7
            ),
            7,
        )
        self.assertEqual(
            ci_gate_runner.get_min_tests_floor("desktop-scripts", "win32"),
            ci_gate_runner.DEFAULT_MIN_TESTS["desktop-scripts"]["win32"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_manifest = Path(tmp) / "ci_gate_floors.json"
            fake_counts = {
                mode: {"win32": 10 + i, "linux": 10 + i}
                for i, mode in enumerate(ci_gate_runner.FLOORED_MODES)
            }
            with mock.patch.object(
                ci_gate_runner,
                "discover_all_floored_counts",
                return_value=fake_counts,
            ):
                written = ci_gate_runner.refresh_floors_manifest(
                    manifest_path=out_manifest
                )
            self.assertEqual(written, fake_counts)
            loaded = ci_gate_runner.load_gate_floors(out_manifest)
            self.assertEqual(loaded, fake_counts)
            raw = json.loads(out_manifest.read_text(encoding="utf-8"))
            self.assertEqual(
                raw["schema_version"], ci_gate_runner.FLOORS_SCHEMA_VERSION
            )


class TestRootUnitSuiteAndParityGuard(unittest.TestCase):
    @staticmethod
    def _uncovered_top_level_root_tests(
        repo_root: Path,
        *,
        browser_files: list[Path],
        root_unit_files: list[Path],
        root_js_files: list[Path],
    ) -> list[str]:
        root_tests_dir = repo_root / "tests"
        covered = {
            p.resolve() for p in (*browser_files, *root_unit_files, *root_js_files)
        }
        top_level_candidates = sorted(
            [
                *root_tests_dir.glob("test_*.py"),
                *root_tests_dir.glob("test_*.mjs"),
            ]
        )
        return [
            p.relative_to(repo_root).as_posix()
            for p in top_level_candidates
            if p.resolve() not in covered
        ]

    def test_discover_root_unit_and_js_test_files_finds_expected_suites(self):
        root_py = ci_gate_runner.discover_root_unit_test_files()
        root_py_rel = {
            p.relative_to(ci_gate_runner.REPO_ROOT).as_posix() for p in root_py
        }
        expected_py = {
            "tests/test_bridge_team_handlers.py",
            "tests/test_desktop_launcher.py",
            "tests/test_hub_queue_sse_cap.py",
            "tests/test_local_audio_voice.py",
            "tests/test_ollama_vision_probe_cache.py",
            "tests/test_prompt_templates_bridge.py",
        }
        self.assertTrue(
            expected_py.issubset(root_py_rel),
            f"Missing expected root unit Python suites: {expected_py - root_py_rel}",
        )
        # e2e_security and Playwright suites must be excluded from root unit discovery.
        self.assertNotIn("tests/e2e_security/test_harness_smoke.py", root_py_rel)
        self.assertNotIn(
            "desktop/tests/browser/test_desktop_modal_a11y.py", root_py_rel
        )

        root_js = ci_gate_runner.discover_root_js_test_files()
        root_js_rel = {
            p.relative_to(ci_gate_runner.REPO_ROOT).as_posix() for p in root_js
        }
        self.assertIn("tests/test_desktop_ui_poller.mjs", root_js_rel)

    def test_root_tests_completeness_parity_guard(self):
        browser_files = ci_gate_runner.discover_browser_test_files()
        root_unit_files = ci_gate_runner.discover_root_unit_test_files()
        root_js_files = ci_gate_runner.discover_root_js_test_files()

        # Browser discovery and root unit discovery must not overlap.
        overlap = {p.resolve() for p in browser_files} & {
            p.resolve() for p in root_unit_files
        }
        self.assertEqual(
            overlap,
            set(),
            f"Overlap between browser and root unit discovery: {overlap}",
        )

        # Every top-level tests/test_*.py and tests/test_*.mjs must be discovered.
        uncovered = self._uncovered_top_level_root_tests(
            ci_gate_runner.REPO_ROOT,
            browser_files=browser_files,
            root_unit_files=root_unit_files,
            root_js_files=root_js_files,
        )
        self.assertEqual(
            uncovered,
            [],
            f"Root test file(s) omitted from CI discovery: {uncovered}",
        )

    def test_root_tests_auto_discovery_and_parity_negative_control(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests" / "e2e_security").mkdir(parents=True)
            (root / "research" / "tests").mkdir(parents=True)

            orphan_py = root / "tests" / "test_orphan.py"
            orphan_py.write_text("import unittest\n", encoding="utf-8")
            orphan_mjs = root / "tests" / "test_orphan.mjs"
            orphan_mjs.write_text("import test from 'node:test';\n", encoding="utf-8")
            e2e_smoke = root / "tests" / "e2e_security" / "test_harness_smoke.py"
            e2e_smoke.write_text("import unittest\n", encoding="utf-8")

            browser_files = ci_gate_runner.discover_browser_test_files(repo_root=root)
            root_unit_files = ci_gate_runner.discover_root_unit_test_files(
                repo_root=root
            )
            root_js_files = ci_gate_runner.discover_root_js_test_files(repo_root=root)

            self.assertEqual(root_unit_files, [orphan_py])
            self.assertEqual(root_js_files, [orphan_mjs])
            self.assertEqual(
                self._uncovered_top_level_root_tests(
                    root,
                    browser_files=browser_files,
                    root_unit_files=root_unit_files,
                    root_js_files=root_js_files,
                ),
                [],
            )

            # Negative controls: omitting either file from discovery fails parity check.
            self.assertEqual(
                self._uncovered_top_level_root_tests(
                    root,
                    browser_files=browser_files,
                    root_unit_files=[],
                    root_js_files=root_js_files,
                ),
                ["tests/test_orphan.py"],
            )
            self.assertEqual(
                self._uncovered_top_level_root_tests(
                    root,
                    browser_files=browser_files,
                    root_unit_files=root_unit_files,
                    root_js_files=[],
                ),
                ["tests/test_orphan.mjs"],
            )

    def test_root_unit_suite_enforces_zero_skips_and_floor(self):
        root_floor = ci_gate_runner.DEFAULT_MIN_TESTS["root-unit-suite"]["linux"]
        sub_floor = root_floor - 1
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_root_unit_test_module",
                return_value=types.ModuleType("dummy_root_unit"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(root_floor),
            ),
            mock.patch.object(
                unittest.TextTestRunner,
                "run",
                return_value=_make_result(tests_run=root_floor),
            ),
        ):
            rc = ci_gate_runner.main(
                ["root-unit-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertEqual(rc, 0)

        # Sub-floor (< root_floor) fails closed.
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_root_unit_test_module",
                return_value=types.ModuleType("dummy_root_unit"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(sub_floor),
            ),
            mock.patch.object(
                unittest.TextTestRunner,
                "run",
                return_value=_make_result(tests_run=sub_floor),
            ),
        ):
            rc_floor = ci_gate_runner.main(
                ["root-unit-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_floor, 0)

        # Any skip fails closed.
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_root_unit_test_module",
                return_value=types.ModuleType("dummy_root_unit"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(root_floor),
            ),
            mock.patch.object(
                unittest.TextTestRunner,
                "run",
                return_value=_make_result(
                    tests_run=root_floor,
                    skipped=[("test_root_unit", "skipped unexpectedly")],
                ),
            ),
        ):
            rc_skip = ci_gate_runner.main(
                ["root-unit-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_skip, 0)

        # Zero discovered files fails closed.
        with mock.patch.object(
            ci_gate_runner,
            "discover_root_unit_test_files",
            return_value=[],
        ):
            rc_empty = ci_gate_runner.main(
                ["root-unit-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_empty, 0)


class TestJsSuiteDiscoveryAndParityGuard(unittest.TestCase):
    @staticmethod
    def _uncovered_js_tests(
        repo_root: Path,
        *,
        discovered_js_files: list[Path],
    ) -> list[str]:
        covered = {p.resolve() for p in discovered_js_files}
        candidates: list[Path] = []
        for rel_dir, pattern in (
            ("tests", "test_*.mjs"),
            ("research/tests", "test_*.mjs"),
            ("tests/ui", "test_*_js.js"),
        ):
            base = repo_root / rel_dir
            if not base.is_dir():
                continue
            for candidate in sorted(base.rglob(pattern)):
                rel_parts = candidate.relative_to(base).parts
                if (
                    "__pycache__" in rel_parts
                    or "node_modules" in rel_parts
                    or "e2e_security" in rel_parts
                ):
                    continue
                candidates.append(candidate)
        return sorted(
            p.relative_to(repo_root).as_posix()
            for p in candidates
            if p.resolve() not in covered
        )

    def test_discover_js_test_files_finds_all_expected_suites(self):
        mjs_files = ci_gate_runner.discover_mjs_test_files()
        tools_js_files = ci_gate_runner.discover_tools_js_test_files()
        all_js_files = ci_gate_runner.discover_js_test_files()

        mjs_rel = {
            p.relative_to(ci_gate_runner.REPO_ROOT).as_posix() for p in mjs_files
        }
        tools_rel = {
            p.relative_to(ci_gate_runner.REPO_ROOT).as_posix() for p in tools_js_files
        }
        all_rel = {
            p.relative_to(ci_gate_runner.REPO_ROOT).as_posix() for p in all_js_files
        }

        self.assertGreaterEqual(len(mjs_files), 5)
        self.assertGreaterEqual(len(tools_js_files), 13)
        self.assertGreaterEqual(len(all_js_files), 18)
        self.assertEqual(all_rel, mjs_rel | tools_rel)

        # Threat-model and previously unwired suites must all be discovered.
        for required_suite in (
            "research/tests/test_markdown_worker.mjs",
            "tests/test_desktop_ui_poller.mjs",
            "tests/ui/test_openui_host_js.js",
            "tests/ui/test_toast_timing_js.js",
            "tests/ui/test_compare_stream_js.js",
            "tests/ui/test_compare_streaming_js.js",
            "tests/ui/test_rich_render_js.js",
            "tests/ui/test_mcp_app_host_js.js",
        ):
            self.assertIn(required_suite, all_rel)

    def test_js_tests_completeness_parity_guard(self):
        discovered = ci_gate_runner.discover_js_test_files()
        uncovered = self._uncovered_js_tests(
            ci_gate_runner.REPO_ROOT,
            discovered_js_files=discovered,
        )
        self.assertEqual(
            uncovered,
            [],
            f"Node.js test file(s) omitted from CI discovery: {uncovered}",
        )

    def test_js_tests_auto_discovery_and_parity_negative_control(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests" / "ui").mkdir(parents=True)
            (root / "research" / "tests").mkdir(parents=True)
            (root / "tests" / "ui" / "node_modules").mkdir(parents=True)

            root_mjs = root / "tests" / "test_orphan_root.mjs"
            root_mjs.write_text("import test from 'node:test';\n", encoding="utf-8")
            research_mjs = root / "research" / "tests" / "test_orphan_worker.mjs"
            research_mjs.write_text("import test from 'node:test';\n", encoding="utf-8")
            tools_js = root / "tests" / "ui" / "test_orphan_widget_js.js"
            tools_js.write_text("console.log('ok');\n", encoding="utf-8")
            # Ignored file inside node_modules must not be discovered.
            ignored_nm = root / "tests" / "ui" / "node_modules" / "test_ignored_js.js"
            ignored_nm.write_text("console.log('ignored');\n", encoding="utf-8")

            discovered = ci_gate_runner.discover_js_test_files(repo_root=root)
            discovered_rel = {p.relative_to(root).as_posix() for p in discovered}
            self.assertEqual(
                discovered_rel,
                {
                    "tests/test_orphan_root.mjs",
                    "research/tests/test_orphan_worker.mjs",
                    "tests/ui/test_orphan_widget_js.js",
                },
            )
            self.assertEqual(
                self._uncovered_js_tests(root, discovered_js_files=discovered),
                [],
            )

            # Negative controls: omitting any of the three directories fails parity.
            for omitted_path in (root_mjs, research_mjs, tools_js):
                subset = [p for p in discovered if p != omitted_path]
                self.assertEqual(
                    self._uncovered_js_tests(root, discovered_js_files=subset),
                    [omitted_path.relative_to(root).as_posix()],
                )

    def test_parse_node_tap_summary(self):
        tap_ok = (
            "TAP version 13\n"
            "ok 1 - sample\n"
            "1..1\n"
            "# tests 59\n"
            "# suites 0\n"
            "# pass 59\n"
            "# fail 0\n"
            "# cancelled 0\n"
            "# skipped 0\n"
            "# todo 0\n"
        )
        parsed = ci_gate_runner.parse_node_tap_summary(tap_ok)
        self.assertEqual(parsed["tests"], 59)
        self.assertEqual(parsed["pass"], 59)
        self.assertEqual(parsed["skipped"], 0)
        self.assertEqual(parsed["todo"], 0)

    def test_js_suite_enforces_floor_zero_skips_and_failures(self):
        import subprocess

        js_floor = ci_gate_runner.DEFAULT_MIN_TESTS["js-suite"]["linux"]
        mjs_count = 6
        tools_count = max(1, js_floor - mjs_count)
        fake_mjs = [
            ci_gate_runner.REPO_ROOT / f"tests/test_m{i}.mjs" for i in range(mjs_count)
        ]
        fake_tools = [
            ci_gate_runner.REPO_ROOT / f"tests/ui/test_t{i}_js.js"
            for i in range(tools_count)
        ]
        ok_tap = (
            "# tests 10\n# pass 10\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"
        )
        skip_tap = (
            "# tests 10\n# pass 9\n# fail 0\n# cancelled 0\n# skipped 1\n# todo 0\n"
        )

        def _make_proc(rc: int = 0, stdout: str = "") -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(
                args=["node"], returncode=rc, stdout=stdout, stderr=""
            )

        # Passing run with exact floor (20 suites) succeeds.
        with (
            mock.patch.object(
                ci_gate_runner, "discover_mjs_test_files", return_value=fake_mjs
            ),
            mock.patch.object(
                ci_gate_runner, "discover_tools_js_test_files", return_value=fake_tools
            ),
            mock.patch.object(ci_gate_runner.shutil, "which", return_value="node"),
            mock.patch.object(
                ci_gate_runner.subprocess,
                "run",
                side_effect=[_make_proc(0, ok_tap)]
                + [_make_proc(0, "PASS\n") for _ in fake_tools],
            ),
        ):
            rc_ok = ci_gate_runner.main(
                ["js-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertEqual(rc_ok, 0)

        # Sub-floor (< 20 suites) fails closed.
        with (
            mock.patch.object(
                ci_gate_runner, "discover_mjs_test_files", return_value=fake_mjs
            ),
            mock.patch.object(
                ci_gate_runner,
                "discover_tools_js_test_files",
                return_value=fake_tools[:-1],
            ),
        ):
            rc_floor = ci_gate_runner.main(
                ["js-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_floor, 0)

        # Any skipped test in TAP output fails closed even with exit code 0.
        with (
            mock.patch.object(
                ci_gate_runner, "discover_mjs_test_files", return_value=fake_mjs
            ),
            mock.patch.object(
                ci_gate_runner, "discover_tools_js_test_files", return_value=fake_tools
            ),
            mock.patch.object(ci_gate_runner.shutil, "which", return_value="node"),
            mock.patch.object(
                ci_gate_runner.subprocess,
                "run",
                return_value=_make_proc(0, skip_tap),
            ),
        ):
            rc_skip = ci_gate_runner.main(
                ["js-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_skip, 0)

        # Failing standalone script fails closed.
        with (
            mock.patch.object(
                ci_gate_runner, "discover_mjs_test_files", return_value=fake_mjs
            ),
            mock.patch.object(
                ci_gate_runner, "discover_tools_js_test_files", return_value=fake_tools
            ),
            mock.patch.object(ci_gate_runner.shutil, "which", return_value="node"),
            mock.patch.object(
                ci_gate_runner.subprocess,
                "run",
                side_effect=[_make_proc(0, ok_tap), _make_proc(1, "FAIL\n")],
            ),
        ):
            rc_fail = ci_gate_runner.main(
                ["js-suite", "--platform", "linux", "--verbosity", "0"]
            )
        self.assertNotEqual(rc_fail, 0)

        # Timeout guard fails closed.
        with (
            mock.patch.object(
                ci_gate_runner, "discover_mjs_test_files", return_value=fake_mjs
            ),
            mock.patch.object(
                ci_gate_runner, "discover_tools_js_test_files", return_value=fake_tools
            ),
            mock.patch.object(ci_gate_runner.shutil, "which", return_value="node"),
            mock.patch.object(
                ci_gate_runner.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(cmd=["node"], timeout=1),
            ),
        ):
            rc_timeout = ci_gate_runner.main(
                [
                    "js-suite",
                    "--platform",
                    "linux",
                    "--verbosity",
                    "0",
                    "--timeout-seconds",
                    "1",
                ]
            )
        self.assertNotEqual(rc_timeout, 0)


if __name__ == "__main__":
    unittest.main()
