#!/usr/bin/env python3
"""Unit tests (including negative controls) for validate_csharp_helpers.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from desktop.scripts.validate_csharp_helpers import (
    ALLOWED_UNUSED_UIA_FLAGS,
    validate_csharp_helpers,
)


def _make_valid_fixture(root: Path) -> tuple[Path, Path, Path, Path]:
    desktop_control_py = root / "desktop_control.py"
    desktop_control_py.write_text(
        """
class DesktopController:
    def _run_helper(self, args):
        data = {}
        if data.get("failsafe"):
            raise RuntimeError(data.get("error"))
        if not data.get("ok"):
            raise RuntimeError(data.get("error"))
        return data

    def _raw_state(self, hwnd=0, max_nodes=120):
        args = ["state", "--max-nodes", str(max_nodes)]
        if hwnd:
            args.extend(["--hwnd", str(hwnd)])
        return self._run_helper(args)

    def _raw_mouse_move(self, x, y):
        return self._run_helper(["mouse_move", str(x), str(y)])
""",
        encoding="utf-8",
    )

    ui_agent_cs = root / "pai_ui_agent.cs"
    ui_agent_cs.write_text(
        r"""
namespace PaiDesktopControl {
    internal static class Program {
        public static int Main(string[] args) {
            for (int i = 0; i < args.Length; i++) {
                if (args[i] == "--no-failsafe") {}
            }
            if (cmd == "state") return CmdState(args);
            if (true) {
                Console.WriteLine("{\"ok\":false,\"failsafe\":true,\"error\":\"failsafe\"}");
                return 2;
            }
            if (cmd == "mouse_move") return CmdMouseMove(args);
            return 1;
        }
        private static int CmdState(string[] args) {
            int h = GetIntArg(args, "--hwnd", 0);
            int n = GetIntArg(args, "--max-nodes", 120);
            int d = GetIntArg(args, "--max-depth", 8);
            Console.WriteLine("{\"ok\":true}");
            return 0;
        }
        private static int CmdMouseMove(string[] args) {
            if (args.Length < 3) { PrintError("Usage"); return 1; }
            int x, y;
            if (!int.TryParse(args[1], out x) || !int.TryParse(args[2], out y)) {
                PrintError("Invalid integer");
                return 1;
            }
            Console.WriteLine("{\"ok\":true}");
            return 0;
        }
    }
}
""",
        encoding="utf-8",
    )

    platform_ops_py = root / "platform_ops.py"
    platform_ops_py.write_text(
        """
import os, subprocess

def _open_windows_folder_dialog(title, initial_path="", picker_exe_resolver=None):
    picker_exe = picker_exe_resolver() if picker_exe_resolver else None
    if picker_exe and os.path.isfile(picker_exe):
        out_txt = "out.txt"
        cmd = [picker_exe, title, out_txt]
        if initial_path:
            cmd.append(initial_path)
        proc = subprocess.run(cmd)
        err_txt = out_txt + ".err"
        if proc.returncode == 0:
            return out_txt
        elif proc.returncode == 2:
            return None
        elif proc.returncode == 1:
            return err_txt
    return None
""",
        encoding="utf-8",
    )

    folder_picker_cs = root / "pai_folder_picker.cs"
    folder_picker_cs.write_text(
        r"""
namespace Pai {
    public static class Program {
        public static int Main(string[] args) {
            string title = args.Length > 0 ? args[0] : "Select Folder";
            string outPath = args.Length > 1 ? args[1] : "";
            string initialPath = args.Length > 2 ? args[2] : "";
            try {
                if (title != "") return 0;
                return 2;
            } catch (Exception ex) {
                File.WriteAllText(outPath + ".err", ex.ToString());
                return 1;
            }
        }
    }
}
""",
        encoding="utf-8",
    )
    return desktop_control_py, ui_agent_cs, platform_ops_py, folder_picker_cs


class TestValidateCSharpHelpers(unittest.TestCase):
    def test_repo_contracts_pass_validation(self) -> None:
        errors, stats = validate_csharp_helpers()
        self.assertEqual(errors, [], f"Unexpected C# helper contract errors: {errors}")
        self.assertEqual(stats["uia_subcommands"], 12)
        self.assertEqual(stats["uia_python_calls"], 12)
        self.assertEqual(stats["uia_flags_used"], 6)
        self.assertEqual(stats["uia_flags_allowlisted"], len(ALLOWED_UNUSED_UIA_FLAGS))
        self.assertEqual(stats["uia_json_keys_checked"], 3)
        self.assertEqual(stats["folder_picker_args"], 3)
        self.assertEqual(stats["folder_picker_exit_codes"], 3)

    def test_valid_fixture_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test allowlist",
                    "--no-failsafe": "test allowlist",
                },
            )
            self.assertEqual(errors, [])

    def test_negative_control_unknown_uia_subcommand_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            dc.write_text(
                dc.read_text(encoding="utf-8").replace('"mouse_move"', '"mouse_warp"'),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(
                any("unknown UIA subcommand 'mouse_warp'" in e for e in errors), errors
            )
            self.assertTrue(
                any("UIA subcommand 'mouse_move'" in e for e in errors), errors
            )

    def test_negative_control_positional_arg_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            dc.write_text(
                dc.read_text(encoding="utf-8").replace(
                    '["mouse_move", str(x), str(y)]', '["mouse_move", str(x)]'
                ),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(
                any("passes 1 positional arg(s) to 'mouse_move'" in e for e in errors),
                errors,
            )

    def test_negative_control_unsupported_cli_flag_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            dc.write_text(
                dc.read_text(encoding="utf-8").replace('"--max-nodes"', '"--bogus"'),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(
                any("unsupported flag(s) --bogus" in e for e in errors), errors
            )

    def test_negative_control_unallowlisted_unused_csharp_flag_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={"--no-failsafe": "test"},
            )
            self.assertTrue(any("CLI flag '--max-depth'" in e for e in errors), errors)

    def test_negative_control_missing_json_envelope_key_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            ui_cs.write_text(
                ui_cs.read_text(encoding="utf-8").replace(r"\"failsafe\":true,", ""),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(
                any("expects JSON key(s) failsafe" in e for e in errors), errors
            )

    def test_negative_control_unguarded_int_parse_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            ui_cs.write_text(
                ui_cs.read_text(encoding="utf-8").replace(
                    "if (!int.TryParse(args[1], out x) || !int.TryParse(args[2], out y)) {",
                    "x = int.Parse(args[1]); y = int.Parse(args[2]); if (false) {",
                ),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(any("unguarded int.Parse" in e for e in errors), errors)

    def test_negative_control_folder_picker_unhandled_exit_code_1_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            po.write_text(
                po.read_text(encoding="utf-8").replace(
                    "elif proc.returncode == 1:\n            return err_txt", ""
                ),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(
                any("returns exit code(s) 1 not handled" in e for e in errors), errors
            )

    def test_negative_control_folder_picker_missing_err_sidecar_handling_fails(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            po.write_text(
                po.read_text(encoding="utf-8").replace('".err"', '".log"'),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(any("does not handle '.err'" in e for e in errors), errors)

    def test_negative_control_folder_picker_arg_count_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dc, ui_cs, po, fp_cs = _make_valid_fixture(Path(td))
            po.write_text(
                po.read_text(encoding="utf-8").replace(
                    "if initial_path:\n            cmd.append(initial_path)", ""
                ),
                encoding="utf-8",
            )
            errors, _ = validate_csharp_helpers(
                desktop_control_py=dc,
                ui_agent_cs=ui_cs,
                platform_ops_py=po,
                folder_picker_cs=fp_cs,
                allowed_unused_uia_flags={
                    "--max-depth": "test",
                    "--no-failsafe": "test",
                },
            )
            self.assertTrue(
                any("passes up to 2 positional arg(s)" in e for e in errors), errors
            )


if __name__ == "__main__":
    unittest.main()
