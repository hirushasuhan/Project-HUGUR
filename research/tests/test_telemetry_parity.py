"""
Telemetry Parity Test (VS3)
Part of Personal Agentic AI (PAI).

Validates parity between Python HardwareTelemetry and Rust pai-core --telemetry:
- Available RAM within ±5%
- Memory load percentage within ±3 points
- Identical tier assignment
- Schema v1 field matching
"""

import json
import os
import subprocess
import sys
import unittest

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    try:
        from research.tests import _bootstrap  # noqa: E402, F401
    except ImportError:
        from research.tests import _bootstrap  # noqa: E402, F401

from research.hardware_telemetry import HardwareTelemetry  # noqa: E402


def _is_rust_core_required() -> bool:
    for var in ("HUGUR_REQUIRE_RUST_CORE", "PAI_REQUIRE_RUST_CORE"):
        val = os.environ.get(var)
        if val is not None and val.strip().lower() in ("1", "true", "yes"):
            return True
    return False


class TestTelemetryParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Locate hugur-core.exe or pai-core.exe executable
        repo_root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        candidates = [
            os.path.join(repo_root, "core", "target", "debug", "hugur-core.exe"),
            os.path.join(repo_root, "core", "target", "debug", "pai-core.exe"),
            os.path.join(repo_root, "core", "target", "release", "hugur-core.exe"),
            os.path.join(repo_root, "core", "target", "release", "pai-core.exe"),
        ]
        cls.exe_path = next((p for p in candidates if os.path.exists(p)), candidates[0])

    def test_rust_binary_exists(self):
        if sys.platform != "win32":
            self.skipTest("Win32 telemetry parity is Windows-specific")
        if not os.path.exists(self.exe_path):
            if _is_rust_core_required():
                self.fail(
                    f"pai-core executable not found at {self.exe_path}. Run `cargo build` first."
                )
            self.skipTest(
                f"pai-core executable not found at {self.exe_path}. Run `cargo build` first."
            )
        self.assertTrue(
            os.path.exists(self.exe_path),
            f"pai-core executable not found at {self.exe_path}. Run `cargo build` first.",
        )

    def test_telemetry_parity_live(self):
        if sys.platform != "win32":
            self.skipTest("Win32 telemetry parity is Windows-specific")
        if not os.path.exists(self.exe_path):
            if _is_rust_core_required():
                self.fail(
                    f"pai-core executable not found at {self.exe_path} while Rust core is required. Run `cargo build` first."
                )
            self.skipTest("pai-core binary not built")

        # 1. Run Python telemetry
        py_telem = HardwareTelemetry(cpu_sample_ms=50)
        py_snap = py_telem.get_system_snapshot()

        # 2. Run Rust pai-core telemetry
        proc = subprocess.run(
            [self.exe_path, "--telemetry", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"pai-core failed: {proc.stderr}")
        rust_snap = json.loads(proc.stdout)

        # 3. Schema validation
        self.assertEqual(rust_snap.get("schema_version"), 1)
        self.assertEqual(rust_snap.get("platform"), "win32")
        self.assertEqual(rust_snap.get("source"), "win32-kernel32")
        self.assertEqual(rust_snap.get("cpu_cores"), py_snap.get("cpu_cores"))

        # 4. Total RAM parity (should be virtually identical)
        py_tot = py_snap.get("total_ram_gb")
        rust_tot = rust_snap.get("total_ram_gb")
        self.assertIsNotNone(py_tot)
        self.assertIsNotNone(rust_tot)
        self.assertAlmostEqual(py_tot, rust_tot, delta=0.1)

        # 5. Available RAM parity (within ±5%)
        py_avail = py_snap.get("avail_ram_mb")
        rust_avail = rust_snap.get("avail_ram_mb")
        self.assertIsNotNone(py_avail)
        self.assertIsNotNone(rust_avail)
        margin_mb = py_avail * 0.05
        diff_mb = abs(py_avail - rust_avail)
        self.assertLessEqual(
            diff_mb,
            margin_mb,
            f"Available RAM drifted beyond ±5%: Python={py_avail}MB, Rust={rust_avail}MB (diff={diff_mb:.1f}MB, limit={margin_mb:.1f}MB)",
        )

        # 6. Memory load percent (within ±3 points)
        py_load = py_snap.get("memory_load_pct")
        rust_load = rust_snap.get("memory_load_pct")
        self.assertIsNotNone(py_load)
        self.assertIsNotNone(rust_load)
        self.assertLessEqual(
            abs(py_load - rust_load),
            3.0,
            f"Memory load drifted: Python={py_load}%, Rust={rust_load}%",
        )

        # 7. Battery parity
        py_batt = py_snap.get("battery")
        rust_batt = rust_snap.get("battery")
        if py_batt is not None and rust_batt is not None:
            if (
                py_batt.get("percent") is not None
                and rust_batt.get("percent") is not None
            ):
                self.assertLessEqual(
                    abs(py_batt["percent"] - rust_batt["percent"]),
                    1.0,
                )
            self.assertEqual(py_batt.get("on_ac"), rust_batt.get("on_ac"))

        # 8. Budget Tier parity
        py_tier = (
            py_snap["budget"].compute_tier
            if hasattr(py_snap["budget"], "compute_tier")
            else py_snap["budget"]["compute_tier"]
        )
        self.assertEqual(
            py_tier,
            rust_snap["budget"]["compute_tier"],
            "Compute tier mismatch between Python and Rust live telemetry",
        )


class TestTelemetryParityStrictGuard(unittest.TestCase):
    """Cross-platform negative controls for fail-closed telemetry parity when Rust core is required."""

    def test_live_parity_fails_closed_when_required_and_binary_missing(self):
        from unittest import mock

        for strict_var in ("PAI_REQUIRE_RUST_CORE", "HUGUR_REQUIRE_RUST_CORE"):
            with self.subTest(strict_var=strict_var):
                case = TestTelemetryParity("test_telemetry_parity_live")
                case.exe_path = "/nonexistent/path/to/pai-core.exe"
                env = {
                    k: v
                    for k, v in os.environ.items()
                    if k not in ("PAI_REQUIRE_RUST_CORE", "HUGUR_REQUIRE_RUST_CORE")
                }
                env[strict_var] = "1"
                with (
                    mock.patch.object(sys, "platform", "win32"),
                    mock.patch.dict(os.environ, env, clear=True),
                ):
                    with self.assertRaises(AssertionError):
                        case.test_telemetry_parity_live()

    def test_live_parity_skips_when_not_required_and_binary_missing(self):
        from unittest import mock

        case = TestTelemetryParity("test_telemetry_parity_live")
        case.exe_path = "/nonexistent/path/to/pai-core.exe"
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("PAI_REQUIRE_RUST_CORE", "HUGUR_REQUIRE_RUST_CORE")
        }
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.dict(os.environ, env, clear=True),
        ):
            with self.assertRaises(unittest.SkipTest):
                case.test_telemetry_parity_live()


if __name__ == "__main__":
    unittest.main()
