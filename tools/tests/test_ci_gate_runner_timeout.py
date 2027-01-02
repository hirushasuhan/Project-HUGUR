"""
Unit tests for timeout guard behavior in tools/ci_gate_runner.py.

Kept under tools/ (outside research/) to preserve research/ tree hashes checked
by tools/check_pins.py.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent.parent

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

import ci_gate_runner  # noqa: E402


def _make_result(tests_run: int = 100) -> unittest.TestResult:
    res = unittest.TestResult()
    res.testsRun = tests_run
    return res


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


class TestCIGateRunnerTimeoutGuard(unittest.TestCase):
    def test_default_timeout_constants(self) -> None:
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["sandbox-suite"], 600)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["full-suite"], 1200)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["differential"], 600)
        self.assertEqual(
            ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["tools-unit-suite"], 600
        )
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["js-suite"], 300)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["browser-suite"], 1500)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["root-unit-suite"], 600)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["desktop-scripts"], 300)
        self.assertEqual(
            ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["desktop-unit-suite"], 300
        )
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["tools-suite"], 600)

    def test_sandbox_suite_uses_default_timeout_and_cancels(self) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["sandbox-suite"]["linux"]
        fake_res = _make_result(tests_run=count)
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=_CountedSuite(count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                ["sandbox-suite", "--platform", "linux", "--verbosity", "0"]
            )

        self.assertEqual(rc, 0)
        mock_arm.assert_called_once_with(600, exit=True)
        mock_cancel.assert_called_once_with()

    def test_full_suite_uses_default_timeout_and_cancels(self) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"]
        fake_res = _make_result(tests_run=count)
        with (
            mock.patch.object(
                unittest.TestLoader, "discover", return_value=_CountedSuite(count)
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                ["full-suite", "--platform", "linux", "--verbosity", "0"]
            )

        self.assertEqual(rc, 0)
        mock_arm.assert_called_once_with(1200, exit=True)
        mock_cancel.assert_called_once_with()

    def test_differential_arms_and_cancels_each_pass_with_default_timeout(self) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["differential"]["linux"]
        fake_res = _make_result(tests_run=count)
        mod_count = len(ci_gate_runner.DIFFERENTIAL_MODULES)
        call_idx = [0]

        def _load_diff(_self, _name):
            idx = call_idx[0] % mod_count
            call_idx[0] += 1
            return _CountedSuite(count if idx == 0 else 0)

        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                new=_load_diff,
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                ["differential", "--platform", "linux", "--verbosity", "0"]
            )

        self.assertEqual(rc, 0)
        self.assertEqual(
            mock_arm.call_args_list,
            [mock.call(600, exit=True), mock.call(600, exit=True)],
        )
        self.assertEqual(mock_cancel.call_count, 2)

    def test_custom_timeout_override_is_passed_to_faulthandler(self) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["sandbox-suite"]["linux"]
        fake_res = _make_result(tests_run=count)
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=_CountedSuite(count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                [
                    "sandbox-suite",
                    "--platform",
                    "linux",
                    "--verbosity",
                    "0",
                    "--timeout-seconds",
                    "45",
                ]
            )

        self.assertEqual(rc, 0)
        mock_arm.assert_called_once_with(45, exit=True)
        mock_cancel.assert_called_once_with()

    def test_timeout_zero_disables_faulthandler_guard(self) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"]
        fake_res = _make_result(tests_run=count)
        with (
            mock.patch.object(
                unittest.TestLoader, "discover", return_value=_CountedSuite(count)
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                [
                    "full-suite",
                    "--platform",
                    "linux",
                    "--verbosity",
                    "0",
                    "--timeout-seconds",
                    "0",
                ]
            )

        self.assertEqual(rc, 0)
        mock_arm.assert_not_called()
        mock_cancel.assert_not_called()

    def test_negative_timeout_rejected_by_cli(self) -> None:
        parser = ci_gate_runner.build_arg_parser()
        with self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["sandbox-suite", "--timeout-seconds", "-5"])
        self.assertNotEqual(ctx.exception.code, 0)

    def test_negative_timeout_rejected_by_runner_functions(self) -> None:
        with mock.patch.object(
            ci_gate_runner.faulthandler, "dump_traceback_later"
        ) as mock_arm:
            self.assertEqual(
                ci_gate_runner.run_sandbox_suite(
                    platform_name="linux", timeout_seconds=-1
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_full_suite(
                    platform_name="linux", timeout_seconds=-10
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_differential(
                    platform_name="linux", timeout_seconds=-3
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_tools_unit_suite(
                    platform_name="linux", timeout_seconds=-2
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_js_suite(platform_name="linux", timeout_seconds=-4),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_browser_suite(
                    platform_name="linux", timeout_seconds=-2
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_root_unit_suite(
                    platform_name="linux", timeout_seconds=-4
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_desktop_scripts_suite(
                    platform_name="linux", timeout_seconds=-2
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_desktop_unit_suite(
                    platform_name="linux", timeout_seconds=-2
                ),
                1,
            )
            self.assertEqual(
                ci_gate_runner.run_tools_suite(
                    platform_name="linux", profile="core-tools", timeout_seconds=-2
                ),
                1,
            )
        mock_arm.assert_not_called()

    def test_browser_suite_uses_default_timeout_and_cancels(self) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["browser-suite"]["linux"]
        fake_res = _make_result(tests_run=count)
        orig_cwd = os.getcwd()
        orig_require = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS")
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_browser_test_module",
                return_value=types.ModuleType("dummy_browser"),
            ) as mock_loader,
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                ["browser-suite", "--platform", "linux", "--verbosity", "0"]
            )

        self.assertEqual(rc, 0)
        self.assertGreater(mock_loader.call_count, 0)
        mock_arm.assert_called_once_with(1500, exit=True)
        mock_cancel.assert_called_once_with()
        self.assertEqual(os.getcwd(), orig_cwd)
        self.assertEqual(os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS"), orig_require)

    def test_root_unit_suite_uses_default_timeout_and_cancels(self) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["root-unit-suite"]["linux"]
        fake_res = _make_result(tests_run=count)
        orig_cwd = os.getcwd()
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_root_unit_test_module",
                return_value=types.ModuleType("dummy_root_unit"),
            ) as mock_loader,
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                ["root-unit-suite", "--platform", "linux", "--verbosity", "0"]
            )

        self.assertEqual(rc, 0)
        self.assertGreater(mock_loader.call_count, 0)
        mock_arm.assert_called_once_with(600, exit=True)
        mock_cancel.assert_called_once_with()
        self.assertEqual(os.getcwd(), orig_cwd)

    def test_browser_suite_restores_env_and_cwd_on_loader_exception(self) -> None:
        orig_cwd = os.getcwd()
        orig_require = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS")
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_browser_test_module",
                side_effect=RuntimeError("boom browser"),
            ),
            redirect_stderr(stderr_buf),
        ):
            rc = ci_gate_runner.run_browser_suite(platform_name="linux", verbosity=0)

        self.assertEqual(rc, 1)
        self.assertIn(
            "FATAL: Failed to discover or execute browser test suite: boom browser",
            stderr_buf.getvalue(),
        )
        self.assertEqual(os.getcwd(), orig_cwd)
        self.assertEqual(os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS"), orig_require)

    def test_root_unit_suite_restores_cwd_on_loader_exception(self) -> None:
        orig_cwd = os.getcwd()
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_root_unit_test_module",
                side_effect=RuntimeError("boom root"),
            ),
            redirect_stderr(stderr_buf),
        ):
            rc = ci_gate_runner.run_root_unit_suite(platform_name="linux", verbosity=0)

        self.assertEqual(rc, 1)
        self.assertIn(
            "FATAL: Failed to discover or execute root unit test suite: boom root",
            stderr_buf.getvalue(),
        )
        self.assertEqual(os.getcwd(), orig_cwd)

    def test_resolve_timeout_seconds_helper(self) -> None:
        self.assertEqual(
            ci_gate_runner._resolve_timeout_seconds("browser-suite", None), 1500
        )
        self.assertEqual(
            ci_gate_runner._resolve_timeout_seconds("root-unit-suite", 0), 0
        )
        self.assertEqual(
            ci_gate_runner._resolve_timeout_seconds("full-suite", 123), 123
        )
        stderr_buf = io.StringIO()
        with redirect_stderr(stderr_buf):
            self.assertIsNone(
                ci_gate_runner._resolve_timeout_seconds("browser-suite", -7)
            )
        self.assertIn(
            "FATAL: timeout_seconds must be >= 0 (got -7)", stderr_buf.getvalue()
        )

    def test_load_test_module_from_file_helper_and_wrappers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            test_file = root / "tests" / "test_sample_loader_helper.py"
            test_file.parent.mkdir(parents=True)
            test_file.write_text("VALUE = 42\n", encoding="utf-8")
            mod_name = "tests.test_sample_loader_helper"
            orig_mod = sys.modules.pop(mod_name, None)
            try:
                loaded = ci_gate_runner._load_root_unit_test_module(
                    test_file, repo_root=root
                )
                self.assertEqual(getattr(loaded, "VALUE", None), 42)
                self.assertIs(sys.modules.get(mod_name), loaded)

                loaded_browser = ci_gate_runner._load_browser_test_module(
                    test_file, repo_root=root
                )
                self.assertEqual(getattr(loaded_browser, "VALUE", None), 42)
            finally:
                if orig_mod is not None:
                    sys.modules[mod_name] = orig_mod
                else:
                    sys.modules.pop(mod_name, None)

        with (
            mock.patch.object(
                ci_gate_runner.importlib.util,
                "spec_from_file_location",
                return_value=None,
            ),
            self.assertRaises(ImportError),
        ):
            ci_gate_runner._load_test_module_from_file(
                "tests.missing_spec", Path("missing.py")
            )

    def test_suite_timeout_guard_rejects_negative_value(self) -> None:
        with self.assertRaises(ValueError), ci_gate_runner._suite_timeout_guard(-1):
            pass

    def test_faulthandler_cancelled_in_finally_when_runner_raises(self) -> None:
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=unittest.TestSuite(),
            ),
            mock.patch.object(
                unittest.TextTestRunner,
                "run",
                side_effect=RuntimeError("simulated crash"),
            ),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                [
                    "sandbox-suite",
                    "--platform",
                    "linux",
                    "--verbosity",
                    "0",
                    "--timeout-seconds",
                    "30",
                ]
            )

        self.assertEqual(rc, 1)
        mock_arm.assert_called_once_with(30, exit=True)
        mock_cancel.assert_called_once_with()

    def test_execute_and_validate_suite_reports_bridge_drift(self) -> None:
        fake_res = _make_result(tests_run=5)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner,
                "snapshot_bridge_state",
                side_effect=[
                    {"env.PAI_USE_RUST_CORE": "1"},
                    {"env.PAI_USE_RUST_CORE": "0"},
                ],
            ),
            redirect_stdout(stdout_buf),
            redirect_stderr(stderr_buf),
        ):
            rc = ci_gate_runner._execute_and_validate_suite(
                _CountedSuite(5),
                gate_label="Helper drift test",
                min_tests=5,
                verbosity=0,
                timeout_seconds=0,
                allow_any_skips=False,
                check_bridge_drift=True,
            )

        self.assertEqual(rc, 1)
        self.assertIn("SUCCESS: Helper drift test passed", stdout_buf.getvalue())
        self.assertIn(
            "FATAL: Helper drift test detected bridge flag state drift",
            stderr_buf.getvalue(),
        )

    def test_desktop_scripts_suite_uses_default_timeout_floor_and_zero_skips(
        self,
    ) -> None:
        count = ci_gate_runner.DESKTOP_SCRIPTS_MIN_TESTS
        fake_res = _make_result(tests_run=count)
        orig_cwd = os.getcwd()
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_desktop_scripts_test_module",
                return_value=types.ModuleType("dummy_desktop_script"),
            ) as mock_loader,
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                ["desktop-scripts", "--platform", "linux", "--verbosity", "0"]
            )

        self.assertEqual(rc, 0)
        self.assertGreater(mock_loader.call_count, 0)
        mock_arm.assert_called_once_with(300, exit=True)
        mock_cancel.assert_called_once_with()
        self.assertEqual(os.getcwd(), orig_cwd)

        # Negative control: skipped test must fail closed.
        skipped_res = _make_result(tests_run=count)
        skipped_res.skipped.append((unittest.TestCase(), "unexpected skip"))
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_desktop_scripts_test_module",
                return_value=types.ModuleType("dummy_desktop_script"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=skipped_res),
            redirect_stderr(stderr_buf),
        ):
            rc_skip = ci_gate_runner.run_desktop_scripts_suite(
                platform_name="linux", verbosity=0, timeout_seconds=0
            )
        self.assertEqual(rc_skip, 1)
        self.assertIn("zero skips are allowed", stderr_buf.getvalue())

    def test_desktop_unit_suite_uses_default_timeout_floor_and_zero_skips(
        self,
    ) -> None:
        count = ci_gate_runner.DEFAULT_MIN_TESTS["desktop-unit-suite"]["linux"]
        fake_res = _make_result(tests_run=count)
        orig_cwd = os.getcwd()
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_desktop_unit_test_module",
                return_value=types.ModuleType("dummy_desktop_unit"),
            ) as mock_loader,
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(count),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=fake_res),
            mock.patch.object(
                ci_gate_runner.faulthandler, "dump_traceback_later"
            ) as mock_arm,
            mock.patch.object(
                ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
            ) as mock_cancel,
        ):
            rc = ci_gate_runner.main(
                ["desktop-unit-suite", "--platform", "linux", "--verbosity", "0"]
            )

        self.assertEqual(rc, 0)
        self.assertGreater(mock_loader.call_count, 0)
        mock_arm.assert_called_once_with(300, exit=True)
        mock_cancel.assert_called_once_with()
        self.assertEqual(os.getcwd(), orig_cwd)

        # Negative control: skipped test must fail closed.
        skipped_res = _make_result(tests_run=count + 1)
        skipped_res.skipped.append((unittest.TestCase(), "unexpected skip"))
        stderr_buf = io.StringIO()
        with (
            mock.patch.object(
                ci_gate_runner,
                "_load_desktop_unit_test_module",
                return_value=types.ModuleType("dummy_desktop_unit"),
            ),
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromModule",
                side_effect=_counted_suite_loader(count + 1),
            ),
            mock.patch.object(unittest.TextTestRunner, "run", return_value=skipped_res),
            redirect_stderr(stderr_buf),
        ):
            rc_skip = ci_gate_runner.run_desktop_unit_suite(
                platform_name="linux", verbosity=0, timeout_seconds=0
            )
        self.assertEqual(rc_skip, 1)
        self.assertIn("zero skips are allowed", stderr_buf.getvalue())

    def test_bridge_key_constants_declared_once(self) -> None:
        source = (TOOLS_DIR / "ci_gate_runner.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("BRIDGE_ENV_KEYS: tuple[str, ...] ="), 1)
        self.assertEqual(source.count("BRIDGE_ATTR_KEYS: tuple[str, ...] ="), 1)


if __name__ == "__main__":
    unittest.main()
