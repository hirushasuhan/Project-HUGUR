"""
Negative-control and positive-control unit tests for tools/package_release.py
and .github/workflows/release.yml.

Verifies fail-closed release packaging guarantees:
  1. Complete release inputs produce valid zip archives, dist manifest.json,
     SHA256SUMS.txt, and staging manifest.json containing all required binaries,
     Win32 helpers, native CLI launchers, OpenUI bundle assets, and all 7
     research/*.json metadata files (including openui_spec.json).
  2. Missing hugur-core.exe or pai-core.exe aborts packaging with FileNotFoundError.
  3. Missing pai_folder_picker.exe or pai_ui_agent.exe aborts packaging with FileNotFoundError.
  4. Missing OpenUI bundle JS or CSS asset aborts packaging with FileNotFoundError.
  5. Missing any of the 7 research/*.json files (including openui_spec.json) aborts packaging.
  6. Multiple missing inputs are reported together in one error without creating zip archives.
  7. Native CLI launcher build failure aborts packaging and writes no .cmd fallback shims.
  8. Staging manifest validation rejects zero-byte required files or missing entries before zipping.
  9. CLI invocation exits non-zero when required inputs are absent.
 10. .github/workflows/release.yml builds desktop/openui_bundle, fails closed on missing
     csc.exe / .cs sources / output .exe helpers, verifies a C compiler on PATH, and
     retains minimal contents: write permissions.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from packaging.build_launcher import CompilerNotFoundError, LauncherBuildError
from tools import package_release as pr


FAKE_PE_BYTES = b"MZ" + b"\x00" * 1024


def _fake_build_launcher(out_path: Path, **_kwargs) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(FAKE_PE_BYTES)
    return out_path


def _create_complete_repo_fixture(root: Path) -> None:
    """Populate a minimal but complete fake repository tree for package_release()."""
    # Desktop binary
    desktop_bin = root / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe"
    desktop_bin.parent.mkdir(parents=True, exist_ok=True)
    desktop_bin.write_bytes(FAKE_PE_BYTES)

    # Core dual binaries
    core_release = root / "core" / "target" / "release"
    core_release.mkdir(parents=True, exist_ok=True)
    (core_release / "hugur-core.exe").write_bytes(FAKE_PE_BYTES + b"hugur-core")
    (core_release / "pai-core.exe").write_bytes(FAKE_PE_BYTES + b"pai-core")

    # Canonical UI + OpenUI bundle assets
    ui_dir = root / "desktop" / "ui"
    openui_dir = ui_dir / "assets" / "openui"
    openui_dir.mkdir(parents=True, exist_ok=True)
    (ui_dir / "index.html").write_text("<html></html>", encoding="utf-8")
    (ui_dir / "VERSION").write_text("1.3.0\n", encoding="utf-8")
    (openui_dir / "openui-bundle.min.js").write_text("console.log('openui');", encoding="utf-8")
    (openui_dir / "openui-styles.css").write_text(".openui { display: block; }", encoding="utf-8")

    # Desktop scripts & Win32 helpers
    (root / "desktop" / "bridge_server.py").write_text("# bridge\n", encoding="utf-8")
    (root / "desktop" / "apply_pending_update.py").write_text("# updater\n", encoding="utf-8")
    bin_dir = root / "desktop" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for helper in pr.REQUIRED_WIN32_HELPERS:
        (bin_dir / helper).write_bytes(FAKE_PE_BYTES + helper.encode("ascii"))

    # Packaging helper
    packaging_dir = root / "packaging"
    packaging_dir.mkdir(parents=True, exist_ok=True)
    (packaging_dir / "update_path.ps1").write_text("# path helper\n", encoding="utf-8")

    # Research Python modules & all 7 required JSON files
    research_dir = root / "research"
    research_dir.mkdir(parents=True, exist_ok=True)
    (research_dir / "hugur.py").write_text("# hugur cli\n", encoding="utf-8")
    (research_dir / "pai.py").write_text("# pai cli\n", encoding="utf-8")
    for json_name in pr.REQUIRED_RESEARCH_JSON_FILES:
        (research_dir / json_name).write_text(
            json.dumps({"file": json_name, "ok": True}),
            encoding="utf-8",
        )

    # Constitution
    docs_dir = root / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "CONSTITUTION.md").write_text("# Safety Constitution\n", encoding="utf-8")


class TestPackageReleaseFailClosed(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hugur_pkg_test_")
        self.tmp_root = Path(self._tmp.name)
        self.fake_repo = self.tmp_root / "repo"
        self.out_dir = self.tmp_root / "dist"
        _create_complete_repo_fixture(self.fake_repo)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_complete_fixture_packages_all_required_artifacts(self) -> None:
        with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
            pr.package_release("1.3.0", "stable", self.out_dir, repo_root=self.fake_repo)

        payload_zip = self.out_dir / "pai-payload-1.3.0-win-x64.zip"
        desktop_zip = self.out_dir / "pai-desktop-1.3.0-win-x64.zip"
        dist_manifest_path = self.out_dir / "manifest.json"
        checksums_path = self.out_dir / "SHA256SUMS.txt"

        self.assertTrue(payload_zip.is_file())
        self.assertTrue(desktop_zip.is_file())
        self.assertTrue(dist_manifest_path.is_file())
        self.assertTrue(checksums_path.is_file())

        # Verify zip contents include all required artifacts and no .cmd shims
        with zipfile.ZipFile(payload_zip, "r") as zf:
            names = set(zf.namelist())
            for req in pr.REQUIRED_RUNTIME_MANIFEST_PATHS:
                self.assertIn(req, names, f"Archive missing required runtime file: {req}")
            self.assertIn("manifest.json", names)
            for forbidden in pr.FORBIDDEN_FALLBACK_SHIMS:
                self.assertNotIn(forbidden, names, f"Archive must not contain fallback shim: {forbidden}")

            staging_manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            self.assertEqual(staging_manifest["format"], 1)
            self.assertEqual(staging_manifest["product"], "hugur")
            self.assertEqual(staging_manifest["version"], "1.3.0")
            self.assertEqual(staging_manifest["tag"], "v1.3.0")
            self.assertEqual(staging_manifest["platform"], "win-x64")
            for req in pr.REQUIRED_RUNTIME_MANIFEST_PATHS:
                self.assertIn(req, staging_manifest["files"])
                self.assertGreater(staging_manifest["files"][req]["size"], 0)

        # Verify dist manifest.json and SHA256SUMS.txt format
        dist_manifest = json.loads(dist_manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(dist_manifest["format"], 1)
        self.assertEqual(dist_manifest["product"], "pai-desktop")
        self.assertEqual(dist_manifest["version"], "1.3.0")
        self.assertEqual(dist_manifest["channel"], "stable")
        expected_sha = hashlib.sha256(payload_zip.read_bytes()).hexdigest().lower()
        self.assertEqual(dist_manifest["files"]["pai-payload-1.3.0-win-x64.zip"]["sha256"], expected_sha)
        self.assertEqual(dist_manifest["files"]["pai-desktop-1.3.0-win-x64.zip"]["sha256"], expected_sha)

        checksums_lines = checksums_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            checksums_lines,
            [
                f"{expected_sha}  pai-payload-1.3.0-win-x64.zip",
                f"{expected_sha}  pai-desktop-1.3.0-win-x64.zip",
            ],
        )

    def test_missing_hugur_core_binary_fails_closed(self) -> None:
        (self.fake_repo / "core" / "target" / "release" / "hugur-core.exe").unlink()
        with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
            with self.assertRaises(FileNotFoundError) as ctx:
                pr.package_release("1.3.0", "stable", self.out_dir, repo_root=self.fake_repo)
        self.assertIn("hugur-core.exe", str(ctx.exception))
        self.assertFalse((self.out_dir / "pai-payload-1.3.0-win-x64.zip").exists())

    def test_missing_pai_core_binary_fails_closed(self) -> None:
        (self.fake_repo / "core" / "target" / "release" / "pai-core.exe").unlink()
        with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
            with self.assertRaises(FileNotFoundError) as ctx:
                pr.package_release("1.3.0", "stable", self.out_dir, repo_root=self.fake_repo)
        self.assertIn("pai-core.exe", str(ctx.exception))
        self.assertFalse((self.out_dir / "pai-payload-1.3.0-win-x64.zip").exists())

    def test_missing_win32_helpers_fail_closed(self) -> None:
        for helper in pr.REQUIRED_WIN32_HELPERS:
            with self.subTest(helper=helper):
                fixture = self.tmp_root / f"repo_missing_{helper}"
                out = self.tmp_root / f"dist_missing_{helper}"
                _create_complete_repo_fixture(fixture)
                (fixture / "desktop" / "bin" / helper).unlink()
                with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
                    with self.assertRaises(FileNotFoundError) as ctx:
                        pr.package_release("1.3.0", "stable", out, repo_root=fixture)
                self.assertIn(helper, str(ctx.exception))
                self.assertFalse((out / "pai-payload-1.3.0-win-x64.zip").exists())

    def test_missing_openui_assets_fail_closed(self) -> None:
        for rel_asset in pr.REQUIRED_OPENUI_ASSETS:
            with self.subTest(asset=rel_asset):
                fixture = self.tmp_root / f"repo_missing_{Path(rel_asset).name}"
                out = self.tmp_root / f"dist_missing_{Path(rel_asset).name}"
                _create_complete_repo_fixture(fixture)
                (fixture / "desktop" / "ui" / rel_asset).unlink()
                with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
                    with self.assertRaises(FileNotFoundError) as ctx:
                        pr.package_release("1.3.0", "stable", out, repo_root=fixture)
                self.assertIn(Path(rel_asset).name, str(ctx.exception))
                self.assertFalse((out / "pai-payload-1.3.0-win-x64.zip").exists())

    def test_missing_each_required_research_json_fails_closed(self) -> None:
        for json_name in pr.REQUIRED_RESEARCH_JSON_FILES:
            with self.subTest(json_name=json_name):
                fixture = self.tmp_root / f"repo_missing_{json_name}"
                out = self.tmp_root / f"dist_missing_{json_name}"
                _create_complete_repo_fixture(fixture)
                (fixture / "research" / json_name).unlink()
                with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
                    with self.assertRaises(FileNotFoundError) as ctx:
                        pr.package_release("1.3.0", "stable", out, repo_root=fixture)
                self.assertIn(json_name, str(ctx.exception))
                self.assertFalse((out / "pai-payload-1.3.0-win-x64.zip").exists())

    def test_multiple_missing_inputs_are_all_listed(self) -> None:
        (self.fake_repo / "core" / "target" / "release" / "pai-core.exe").unlink()
        (self.fake_repo / "desktop" / "bin" / "pai_ui_agent.exe").unlink()
        (self.fake_repo / "desktop" / "ui" / "assets" / "openui" / "openui-styles.css").unlink()
        (self.fake_repo / "research" / "openui_spec.json").unlink()

        with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
            with self.assertRaises(FileNotFoundError) as ctx:
                pr.package_release("1.3.0", "stable", self.out_dir, repo_root=self.fake_repo)

        err_msg = str(ctx.exception)
        self.assertIn("pai-core.exe", err_msg)
        self.assertIn("pai_ui_agent.exe", err_msg)
        self.assertIn("openui-styles.css", err_msg)
        self.assertIn("openui_spec.json", err_msg)

    def test_launcher_build_failure_aborts_without_cmd_shims(self) -> None:
        with patch(
            "packaging.build_launcher.build_launcher",
            side_effect=CompilerNotFoundError("No compatible C compiler found"),
        ):
            with self.assertRaises(LauncherBuildError):
                pr.package_release("1.3.0", "stable", self.out_dir, repo_root=self.fake_repo)

        staging_bin = self.out_dir / "pai-desktop-v1.3.0-win-x64" / "bin"
        self.assertFalse((staging_bin / "hugur.cmd").exists(), "hugur.cmd fallback shim must not be created")
        self.assertFalse((staging_bin / "pai.cmd").exists(), "pai.cmd fallback shim must not be created")
        self.assertFalse((self.out_dir / "pai-payload-1.3.0-win-x64.zip").exists())
        self.assertFalse((self.out_dir / "pai-desktop-1.3.0-win-x64.zip").exists())

    def test_zero_byte_required_file_fails_manifest_validation_before_zipping(self) -> None:
        (self.fake_repo / "research" / "openui_spec.json").write_bytes(b"")
        with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
            with self.assertRaises(ValueError) as ctx:
                pr.package_release("1.3.0", "stable", self.out_dir, repo_root=self.fake_repo)
        self.assertIn("research/openui_spec.json", str(ctx.exception))
        self.assertFalse((self.out_dir / "pai-payload-1.3.0-win-x64.zip").exists())

    def test_validate_staging_manifest_rejects_missing_entry_and_forbidden_shim(self) -> None:
        with patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher):
            pr.package_release("1.3.0", "stable", self.out_dir, repo_root=self.fake_repo)

        staging_dir = self.out_dir / "pai-desktop-v1.3.0-win-x64"
        manifest_path = staging_dir / "manifest.json"
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        del data["files"]["research/openui_spec.json"]
        manifest_path.write_text(json.dumps(data), encoding="utf-8")
        (staging_dir / "bin" / "hugur.cmd").write_text("@echo off\r\n", encoding="utf-8")

        with self.assertRaises(ValueError) as ctx:
            pr.validate_staging_manifest(staging_dir)
        msg = str(ctx.exception)
        self.assertIn("research/openui_spec.json", msg)
        self.assertIn("bin/hugur.cmd", msg)

    def test_cli_exits_nonzero_when_required_artifacts_missing(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "tools" / "package_release.py"),
                "--version",
                "0.0.0-test",
                "--channel",
                "beta",
                "--output-dir",
                str(self.out_dir),
            ],
            capture_output=True,
            text=True,
            cwd=str(REPO_ROOT),
        )
        self.assertNotEqual(proc.returncode, 0, "CLI must exit non-zero when build binaries are absent")


class TestReleaseWorkflowContract(unittest.TestCase):
    def test_release_workflow_enforces_openui_win32_and_c_compiler_checks(self) -> None:
        wf_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        text = wf_path.read_text(encoding="utf-8")

        # Node.js setup and OpenUI bundle build
        self.assertIn("actions/setup-node@v4", text)
        self.assertIn("working-directory: desktop/openui_bundle", text)
        self.assertIn("npm ci", text)
        self.assertIn("npm run build", text)

        # Fail-closed Win32 helper compilation
        self.assertIn("if (-not (Test-Path $csc))", text)
        self.assertIn("pai_folder_picker.cs", text)
        self.assertIn("pai_ui_agent.cs", text)
        self.assertIn("pai_folder_picker.exe", text)
        self.assertIn("pai_ui_agent.exe", text)
        self.assertIn("exit 1", text)

        # Pre-package C compiler toolchain check
        self.assertIn('"gcc", "clang", "cl"', text)
        self.assertIn("packaging/build_launcher.py", text)

        # Preserve minimal permissions
        self.assertIn("permissions:\n  contents: write", text)


if __name__ == "__main__":
    unittest.main()
