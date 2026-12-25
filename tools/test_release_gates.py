#!/usr/bin/env python3
"""
Unit and negative-control tests for release gating, version alignment,
archive smoke tests, and local preflight checks.

Covers:
  - tools/check_release_version.py (4 canonical files + opt-in core/Cargo.toml)
  - tools/package_release.py (version mismatch rejection + post-packaging smoke test)
  - tools/publish_release.py (fail-closed dirty tree, version mismatch, secret scan)
  - .github/workflows/windows-ci.yml (workflow_call + preserved triggers/jobs)
  - .github/workflows/release.yml (3 jobs, needs graph, least-privilege permissions,
    distinct artifact names)
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from check_release_version import main as check_version_main  # noqa: E402
from check_release_version import verify_release_versions  # noqa: E402
from package_release import main as package_main  # noqa: E402
from package_release import package_release, smoke_test_release  # noqa: E402


def _create_mock_repo(
    root: Path, version: str = "1.5.4-beta.1", core_version: str = "0.1.0"
) -> None:
    """Populate a minimal mock repository with canonical version files and dummy binaries."""
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")

    ui_dir = root / "desktop" / "ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    (ui_dir / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (ui_dir / "index.html").write_text(
        "<html><body>HUGUR Studio</body></html>\n", encoding="utf-8"
    )

    tauri_dir = root / "desktop" / "src-tauri"
    tauri_dir.mkdir(parents=True, exist_ok=True)
    (tauri_dir / "Cargo.toml").write_text(
        f'[package]\nname = "hugur-desktop"\nversion = "{version}"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (tauri_dir / "tauri.conf.json").write_text(
        json.dumps({"productName": "HUGUR Studio", "version": version}, indent=2),
        encoding="utf-8",
    )

    core_dir = root / "core"
    core_dir.mkdir(parents=True, exist_ok=True)
    (core_dir / "Cargo.toml").write_text(
        f'[package]\nname = "pai-core"\nversion = "{core_version}"\nedition = "2021"\n',
        encoding="utf-8",
    )

    # Dummy release binaries for package_release smoke tests
    desktop_bin_dir = root / "desktop" / "src-tauri" / "target" / "release"
    desktop_bin_dir.mkdir(parents=True, exist_ok=True)
    (desktop_bin_dir / "hugur-desktop.exe").write_bytes(b"MZ-DUMMY-HUGUR-DESKTOP-BIN")

    core_bin_dir = root / "core" / "target" / "release"
    core_bin_dir.mkdir(parents=True, exist_ok=True)
    (core_bin_dir / "hugur-core.exe").write_bytes(b"MZ-DUMMY-HUGUR-CORE-BIN")
    (core_bin_dir / "pai-core.exe").write_bytes(b"MZ-DUMMY-PAI-CORE-BIN")

    # Shared artifact manifest & fail-closed required desktop/research assets
    import shutil

    (root / "packaging").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "packaging" / "release_artifacts.json",
        root / "packaging" / "release_artifacts.json",
    )
    (root / "packaging" / "update_path.ps1").write_text(
        "# path helper\n", encoding="utf-8"
    )

    bin_dir = root / "desktop" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "pai_folder_picker.exe").write_bytes(b"MZ-folder-picker")
    (bin_dir / "pai_ui_agent.exe").write_bytes(b"MZ-ui-agent")
    for fname in (
        "bridge_server.py",
        "apply_pending_update.py",
        "desktop_launcher.py",
        "launch_desktop.bat",
    ):
        (root / "desktop" / fname).write_text(f"# {fname}\n", encoding="utf-8")

    (ui_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (ui_dir / "style.css").write_text("body {}", encoding="utf-8")
    (ui_dir / "manifest.json").write_text('{"name":"HUGUR Studio"}', encoding="utf-8")
    (ui_dir / "assets" / "openui").mkdir(parents=True, exist_ok=True)
    (ui_dir / "assets" / "hugur.ico").write_bytes(b"ICO")
    (ui_dir / "assets" / "openui" / "openui-bundle.min.js").write_text(
        "window.OpenUI={};", encoding="utf-8"
    )
    (ui_dir / "assets" / "openui" / "openui-styles.css").write_text(
        ".openui{}", encoding="utf-8"
    )

    research_dir = root / "research"
    research_dir.mkdir(parents=True, exist_ok=True)
    (research_dir / "hugur.py").write_text("print('hugur')\n", encoding="utf-8")
    (research_dir / "pai.py").write_text("print('pai')\n", encoding="utf-8")
    manifest = json.loads(
        (root / "packaging" / "release_artifacts.json").read_text(encoding="utf-8")
    )
    for fname in manifest["research_data_files"]:
        (research_dir / fname).write_text(json.dumps({"file": fname}), encoding="utf-8")
    shutil.copy2(REPO_ROOT / "research" / "trust.json", research_dir / "trust.json")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "docs" / "CONSTITUTION.md", root / "docs" / "CONSTITUTION.md"
    )


def _init_clean_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test Maintainer"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "add", "."], cwd=str(root), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )


class TestReleaseVersionCheck(unittest.TestCase):
    def test_real_repo_versions_align(self) -> None:
        passed, target, versions, errors = verify_release_versions(repo_root=REPO_ROOT)
        self.assertTrue(passed, f"Real repo version check failed: {errors}")
        self.assertEqual(
            set(versions.keys()),
            {
                "VERSION",
                "desktop/ui/VERSION",
                "desktop/src-tauri/Cargo.toml",
                "desktop/src-tauri/tauri.conf.json",
            },
        )
        self.assertTrue(target)

    def test_core_cargo_toml_independent_by_default_and_checked_on_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="2.0.0", core_version="0.1.0")

            passed, _, _, errors = verify_release_versions(
                "2.0.0", repo_root=root, include_core_crate=False
            )
            self.assertTrue(
                passed, f"Expected pass when core/Cargo.toml is independent: {errors}"
            )

            passed_opt, _, _, errors_opt = verify_release_versions(
                "2.0.0", repo_root=root, include_core_crate=True
            )
            self.assertFalse(passed_opt)
            self.assertTrue(any("core/Cargo.toml" in e for e in errors_opt))

    def test_negative_control_ui_version_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            (root / "desktop" / "ui" / "VERSION").write_text(
                "1.5.3\n", encoding="utf-8"
            )

            rc = check_version_main(
                ["--version", "v1.5.4-beta.1", "--repo-root", str(root)]
            )
            self.assertEqual(rc, 1)


def _fake_build_launcher(out_path: Path, *args: object, **kwargs: object) -> Path:
    """Stub native launcher builder for mock-repo packaging tests."""
    _ = (args, kwargs)
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"MZ-DUMMY-PAI-LAUNCHER-BIN")
    return target


class TestPackageReleaseGates(unittest.TestCase):
    def setUp(self) -> None:
        self._launcher_patcher = mock.patch(
            "packaging.build_launcher.build_launcher",
            side_effect=_fake_build_launcher,
        )
        self._launcher_patcher.start()
        self.addCleanup(self._launcher_patcher.stop)

    def test_packaging_and_smoke_test_pass_on_aligned_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            out_dir = root / "dist"

            rc = package_main(
                [
                    "--version",
                    "1.5.4-beta.1",
                    "--channel",
                    "beta",
                    "--output-dir",
                    str(out_dir),
                    "--repo-root",
                    str(root),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(
                (out_dir / "pai-payload-1.5.4-beta.1-win-x64.zip").is_file()
            )
            self.assertTrue(
                (out_dir / "pai-desktop-1.5.4-beta.1-win-x64.zip").is_file()
            )
            self.assertTrue((out_dir / "SHA256SUMS.txt").is_file())
            self.assertTrue((out_dir / "manifest.json").is_file())

            # Standalone verify-only should also succeed
            rc_verify = package_main(
                [
                    "--version",
                    "1.5.4-beta.1",
                    "--output-dir",
                    str(out_dir),
                    "--repo-root",
                    str(root),
                    "--verify-only",
                ]
            )
            self.assertEqual(rc_verify, 0)

    def test_negative_control_mismatched_ui_version_blocks_packaging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            (root / "desktop" / "ui" / "VERSION").write_text(
                "1.0.0\n", encoding="utf-8"
            )
            out_dir = root / "dist"

            rc = package_main(
                [
                    "--version",
                    "1.5.4-beta.1",
                    "--channel",
                    "beta",
                    "--output-dir",
                    str(out_dir),
                    "--repo-root",
                    str(root),
                ]
            )
            self.assertEqual(rc, 1)
            self.assertFalse(
                (out_dir / "pai-payload-1.5.4-beta.1-win-x64.zip").exists()
            )

    def test_negative_control_corrupted_archive_fails_smoke_test(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            out_dir = root / "dist"
            package_release("1.5.4-beta.1", "beta", out_dir, repo_root=root)

            # Corrupt one archive after packaging
            payload_zip = out_dir / "pai-payload-1.5.4-beta.1-win-x64.zip"
            payload_zip.write_bytes(b"NOT-A-VALID-ZIP-ARCHIVE")

            rc_verify = package_main(
                [
                    "--version",
                    "1.5.4-beta.1",
                    "--output-dir",
                    str(out_dir),
                    "--repo-root",
                    str(root),
                    "--verify-only",
                ]
            )
            self.assertEqual(rc_verify, 1)

    def test_negative_control_missing_manifest_inside_zip_fails_smoke_test(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            out_dir = root / "dist"
            package_release("1.5.4-beta.1", "beta", out_dir, repo_root=root)

            # Rebuild desktop zip without manifest.json and update checksums to isolate inner zip check
            desktop_zip = out_dir / "pai-desktop-1.5.4-beta.1-win-x64.zip"
            tmp_zip = out_dir / "tmp_no_manifest.zip"
            with (
                zipfile.ZipFile(desktop_zip, "r") as zin,
                zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zout,
            ):
                for info in zin.infolist():
                    if info.filename.replace("\\", "/") == "manifest.json":
                        continue
                    zout.writestr(info, zin.read(info.filename))
            tmp_zip.replace(desktop_zip)

            from package_release import sha256_file

            payload_zip = out_dir / "pai-payload-1.5.4-beta.1-win-x64.zip"
            h_pay = sha256_file(payload_zip)
            h_desk = sha256_file(desktop_zip)
            (out_dir / "SHA256SUMS.txt").write_text(
                f"{h_pay}  {payload_zip.name}\n{h_desk}  {desktop_zip.name}\n",
                encoding="utf-8",
                newline="\n",
            )
            outer_manifest = json.loads(
                (out_dir / "manifest.json").read_text(encoding="utf-8")
            )
            outer_manifest["files"][desktop_zip.name]["sha256"] = h_desk
            outer_manifest["files"][desktop_zip.name]["size"] = (
                desktop_zip.stat().st_size
            )
            (out_dir / "manifest.json").write_text(
                json.dumps(outer_manifest, indent=2), encoding="utf-8"
            )

            with self.assertRaises(ValueError) as ctx:
                smoke_test_release("1.5.4-beta.1", out_dir)
            self.assertIn("manifest.json", str(ctx.exception))


class TestPublishReleasePreflight(unittest.TestCase):
    def _run_publish_dry_run(
        self, root: Path, version: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(TOOLS_DIR / "publish_release.py"),
                "--version",
                version,
                "--dry-run",
                "--repo-root",
                str(root),
            ],
            capture_output=True,
            check=False,
            text=True,
        )

    def test_dry_run_passes_on_clean_aligned_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)

            res = self._run_publish_dry_run(root, "1.5.4-beta.1")
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )

    def test_negative_control_dirty_working_tree_fails_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)
            (root / "uncommitted.txt").write_text("dirty\n", encoding="utf-8")

            res = self._run_publish_dry_run(root, "1.5.4-beta.1")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("uncommitted", res.stderr.lower())

    def test_negative_control_version_mismatch_fails_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)

            res = self._run_publish_dry_run(root, "2.0.0")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("does not match", res.stderr.lower())

    def test_negative_control_secret_leak_fails_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            # Construct test token dynamically at runtime per AGENTS.md secret hygiene rule
            synthetic_token = "".join(["ghp_", "A" * 36])
            (root / "leaked.txt").write_text(
                f"token={synthetic_token}\n", encoding="utf-8"
            )
            _init_clean_git_repo(root)

            res = self._run_publish_dry_run(root, "1.5.4-beta.1")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("secret scan", res.stderr.lower())


class TestWorkflowContracts(unittest.TestCase):
    def test_windows_ci_has_workflow_call_and_preserves_existing_jobs(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "windows-ci.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("workflow_call:", text)
        self.assertIn("branches: [ master, main, build-stage ]", text)
        self.assertIn("python-research:", text)
        self.assertIn("rust-core:", text)
        self.assertIn("linux-portability:", text)
        self.assertIn("tools/check_secrets.py", text)
        self.assertIn("tools/check_release_version.py", text)

    def test_release_workflow_structure_and_least_privilege(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
        # Workflow-level permissions must be contents: read
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read$")
        # Workflow-level concurrency must serialize runs without cancelling in-flight publishes
        header_block = text.split("\njobs:\n", 1)[0]
        self.assertRegex(
            header_block,
            r"(?m)^concurrency:\n  group: .+\n  cancel-in-progress: false$",
        )
        # Top-level jobs must be build-desktop, verify, build-and-release
        jobs_block = text.split("\njobs:\n", 1)[1]
        job_names = re.findall(r"(?m)^  ([a-z0-9-]+):$", jobs_block)
        self.assertEqual(job_names, ["build-desktop", "verify", "build-and-release"])

        self.assertIn("uses: ./.github/workflows/desktop-build-reusable.yml", text)
        self.assertIn("needs: [verify, build-desktop]", text)
        # contents: write only appears once (inside build-and-release job)
        self.assertEqual(text.count("contents: write"), 1)
        verify_section = jobs_block.split("\n  verify:\n", 1)[1].split(
            "\n  build-and-release:\n", 1
        )[0]
        release_section = jobs_block.split("\n  build-and-release:\n", 1)[1]
        self.assertIn("contents: write", release_section)
        self.assertIn("tools/check_release_version.py", text)
        self.assertIn("tools/verify_release_archive.py", text)

        # OpenUI bundle build must use Node 22 (not EOL Node 20)
        self.assertIn("node-version: '22'", release_section)
        self.assertNotIn("node-version: '20'", text)

        # Pre-release verify job must install rustfmt/clippy and run desktop gates
        self.assertIn("components: rustfmt, clippy", verify_section)
        self.assertRegex(
            verify_section,
            r"working-directory:\s*desktop/src-tauri\s+run:\s*cargo fmt --all --check",
        )
        self.assertRegex(
            verify_section,
            r"working-directory:\s*desktop/src-tauri\s+run:\s*cargo clippy --all-targets -- -D warnings",
        )
        self.assertRegex(
            verify_section,
            r"working-directory:\s*desktop/src-tauri\s+run:\s*cargo test",
        )
        self.assertIn("python desktop/scripts/validate_tauri_config.py", verify_section)
        self.assertIn(
            'python -m unittest discover -s desktop/scripts -p "test_*.py" -v',
            verify_section,
        )
        self.assertIn("VALID_CHANNELS = {'stable', 'beta'}", release_section)
        self.assertIn("cannot be published on the 'stable' channel", release_section)

    def test_release_workflow_determine_version_and_channel_behavior(self) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
        match = re.search(
            r"- name: Determine Version & Channel\n.*?run: \|\n(.*?)\n\n      - name: ",
            text,
            re.DOTALL,
        )
        self.assertIsNotNone(
            match, "Could not locate Determine Version & Channel script in release.yml"
        )
        assert match is not None
        script = textwrap.dedent(match.group(1))

        def _run_step(env_overrides: dict[str, str]) -> tuple[int, str, dict[str, str]]:
            with tempfile.TemporaryDirectory() as tmp:
                gh_out = Path(tmp) / "github_output.txt"
                env = {"GITHUB_OUTPUT": str(gh_out), **env_overrides}
                proc = subprocess.run(
                    [sys.executable, "-c", script],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                outputs: dict[str, str] = {}
                if gh_out.is_file():
                    for line in gh_out.read_text(encoding="utf-8").splitlines():
                        if "=" in line and "<<" not in line:
                            k, v = line.split("=", 1)
                            outputs[k] = v
                return proc.returncode, proc.stdout + proc.stderr, outputs

        # Negative control: manual dispatch of prerelease on stable channel must fail closed
        rc, out, _ = _run_step(
            {
                "EVENT_NAME": "workflow_dispatch",
                "INPUT_VERSION": "1.5.4-beta.9",
                "INPUT_CHANNEL": "stable",
            }
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("stable", out.lower())

        # Negative control: invalid channel must fail closed
        rc, out, _ = _run_step(
            {
                "EVENT_NAME": "workflow_dispatch",
                "INPUT_VERSION": "1.5.2",
                "INPUT_CHANNEL": "nightly",
            }
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("invalid release channel", out.lower())

        # Positive controls: valid beta prerelease, valid stable release, and tag pushes
        rc, out, outputs = _run_step(
            {
                "EVENT_NAME": "workflow_dispatch",
                "INPUT_VERSION": "1.5.4-beta.9",
                "INPUT_CHANNEL": "beta",
            }
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(outputs.get("VERSION"), "1.5.4-beta.9")
        self.assertEqual(outputs.get("CHANNEL"), "beta")
        self.assertEqual(outputs.get("IS_PRERELEASE"), "true")

        rc, out, outputs = _run_step(
            {
                "EVENT_NAME": "workflow_dispatch",
                "INPUT_VERSION": "1.5.2",
                "INPUT_CHANNEL": "stable",
            }
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(outputs.get("VERSION"), "1.5.2")
        self.assertEqual(outputs.get("CHANNEL"), "stable")
        self.assertEqual(outputs.get("IS_PRERELEASE"), "false")

        rc, out, outputs = _run_step(
            {"EVENT_NAME": "push", "REF_NAME": "v1.5.4-beta.9"}
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(outputs.get("VERSION"), "1.5.4-beta.9")
        self.assertEqual(outputs.get("CHANNEL"), "beta")
        self.assertEqual(outputs.get("IS_PRERELEASE"), "true")

        rc, out, outputs = _run_step({"EVENT_NAME": "push", "REF_NAME": "v1.5.2"})
        self.assertEqual(rc, 0, out)
        self.assertEqual(outputs.get("VERSION"), "1.5.2")
        self.assertEqual(outputs.get("CHANNEL"), "stable")
        self.assertEqual(outputs.get("IS_PRERELEASE"), "false")


if __name__ == "__main__":
    unittest.main()
