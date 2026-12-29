"""
Unit tests for timeout guard behavior in tools/ci_gate_runner.py.

Kept under tools/ (outside research/) to preserve research/ tree hashes checked
by tools/check_pins.py.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ci_gate_runner  # noqa: E402


def _make_result(tests_run: int = 100) -> unittest.TestResult:
    res = unittest.TestResult()
    res.testsRun = tests_run
    return res


class TestCIGateRunnerTimeoutGuard(unittest.TestCase):
    def test_default_timeout_constants(self) -> None:
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["sandbox-suite"], 600)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["full-suite"], 1200)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["differential"], 600)
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["root-js-suite"], 600)
        self.assertEqual(
            ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["terminal-security-suite"], 600
        )
        self.assertEqual(
            ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["tooling-security-suite"], 600
        )
        self.assertEqual(ci_gate_runner.DEFAULT_TIMEOUT_SECONDS["packaging-suite"], 600)

    def test_sandbox_suite_uses_default_timeout_and_cancels(self) -> None:
        fake_res = _make_result(
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["sandbox-suite"]["linux"]
        )
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=unittest.TestSuite(),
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
        fake_res = _make_result(
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"]
        )
        with (
            mock.patch.object(
                unittest.TestLoader, "discover", return_value=unittest.TestSuite()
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
        fake_res = _make_result(
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["differential"]["linux"]
        )
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=unittest.TestSuite(),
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
        fake_res = _make_result(
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["sandbox-suite"]["linux"]
        )
        with (
            mock.patch.object(
                unittest.TestLoader,
                "loadTestsFromName",
                return_value=unittest.TestSuite(),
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
        fake_res = _make_result(
            tests_run=ci_gate_runner.DEFAULT_MIN_TESTS["full-suite"]["linux"]
        )
        with (
            mock.patch.object(
                unittest.TestLoader, "discover", return_value=unittest.TestSuite()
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
        mock_arm.assert_not_called()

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

    def test_new_unittest_modes_arm_and_cancel_timeout_guard(self) -> None:
        fake_res = _make_result(tests_run=5)
        cases = (
            (["terminal-security-suite", "--verbosity", "0"], 600),
            (
                [
                    "tooling-security-suite",
                    "--verbosity",
                    "0",
                    "--timeout-seconds",
                    "90",
                ],
                90,
            ),
            (
                [
                    "packaging-suite",
                    "--module",
                    "test_build_payload",
                    "--verbosity",
                    "0",
                    "--timeout-seconds",
                    "75",
                ],
                75,
            ),
        )
        for argv, expected_timeout in cases:
            with (
                self.subTest(argv=argv),
                mock.patch.object(
                    unittest.TestLoader,
                    "loadTestsFromName",
                    return_value=unittest.TestSuite(),
                ),
                mock.patch.object(
                    unittest.TextTestRunner, "run", return_value=fake_res
                ),
                mock.patch.object(
                    ci_gate_runner.faulthandler, "dump_traceback_later"
                ) as mock_arm,
                mock.patch.object(
                    ci_gate_runner.faulthandler, "cancel_dump_traceback_later"
                ) as mock_cancel,
            ):
                rc = ci_gate_runner.main(argv)
            self.assertEqual(rc, 0)
            mock_arm.assert_called_once_with(expected_timeout, exit=True)
            mock_cancel.assert_called_once_with()

    def test_root_js_suite_passes_timeout_to_subprocess(self) -> None:
        fake_files = [ci_gate_runner.REPO_ROOT / "tests" / "test_demo.mjs"]
        ok_proc = subprocess.CompletedProcess(args=["node"], returncode=0)
        with (
            mock.patch.object(
                ci_gate_runner, "discover_root_js_test_files", return_value=fake_files
            ),
            mock.patch.object(
                ci_gate_runner.shutil, "which", return_value="/usr/bin/node"
            ),
            mock.patch.object(
                ci_gate_runner.subprocess, "run", return_value=ok_proc
            ) as mock_run,
        ):
            self.assertEqual(ci_gate_runner.main(["root-js-suite"]), 0)
            self.assertEqual(mock_run.call_args.kwargs["timeout"], 600)
            self.assertEqual(
                ci_gate_runner.main(["root-js-suite", "--timeout-seconds", "0"]), 0
            )
            self.assertIsNone(mock_run.call_args.kwargs["timeout"])

    def test_new_modes_reject_negative_timeout(self) -> None:
        self.assertEqual(ci_gate_runner.run_root_js_suite(timeout_seconds=-1), 1)
        self.assertEqual(
            ci_gate_runner.run_terminal_security_suite(timeout_seconds=-2), 1
        )
        self.assertEqual(
            ci_gate_runner.run_tooling_security_suite(timeout_seconds=-3), 1
        )
        self.assertEqual(
            ci_gate_runner.run_packaging_suite(
                module_name="test_build_payload", timeout_seconds=-4
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
