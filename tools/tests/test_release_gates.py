#!/usr/bin/env python3
"""
Unit and negative-control tests for release gating, version alignment,
archive smoke tests, and local preflight checks.

Covers:
  - tools/check_release_version.py (6 canonical files incl. pyproject.toml + opt-in core/Cargo.toml)
  - tools/package_release.py (version mismatch rejection + post-packaging smoke test)
  - tools/publish_release.py (fail-closed dirty tree, version mismatch, secret scan)
  - .github/workflows/windows-ci.yml (workflow_call + preserved triggers/jobs)
  - .github/workflows/release.yml (3 jobs, needs graph, least-privilege permissions,
    distinct artifact names)
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401
TOOLS_DIR = REPO_ROOT / "tools"

from check_release_version import main as check_version_main  # noqa: E402
from check_release_version import (  # noqa: E402
    semver_to_pep440,
    verify_release_versions,
)
from package_release import main as package_main  # noqa: E402
from package_release import package_release, smoke_test_release  # noqa: E402


def _create_mock_repo(
    root: Path,
    version: str = "1.5.4-beta.1",
    core_version: str = "0.1.0",
    pyproject_version: str | None = None,
) -> None:
    """Populate a minimal mock repository with canonical version files and dummy binaries."""
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    py_ver = (
        pyproject_version
        if pyproject_version is not None
        else semver_to_pep440(version)
    )
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "hugur-ai"\nversion = "{py_ver}"\n',
        encoding="utf-8",
    )

    ui_dir = root / "desktop" / "ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    (ui_dir / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (ui_dir / "index.html").write_text(
        f'<html><body><strong id="update-status-title">HUGUR Studio is Up to Date (v{version})</strong></body></html>\n',
        encoding="utf-8",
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
        "attachment_vault.py",
        "bridge_server.py",
        "apply_pending_update.py",
        "desktop_launcher.py",
        "launch_desktop.bat",
    ):
        (root / "desktop" / fname).write_text(f"# {fname}\n", encoding="utf-8")
    for bfile in (
        "__init__.py",
        "router.py",
        "handler.py",
        "routes/__init__.py",
    ):
        bpath = root / "desktop" / "bridge" / bfile
        bpath.parent.mkdir(parents=True, exist_ok=True)
        bpath.write_text(f"# bridge/{bfile}\n", encoding="utf-8")

    (ui_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (ui_dir / "modules" / "compat").mkdir(parents=True, exist_ok=True)
    (ui_dir / "modules" / "main.js").write_text(
        "export const LOADED_UI_MODULES = [];\n", encoding="utf-8"
    )
    (ui_dir / "modules" / "compat" / "globals.js").write_text(
        "export function registerCompatGlobals() {}\n", encoding="utf-8"
    )
    (ui_dir / "styles" / "views").mkdir(parents=True, exist_ok=True)
    (ui_dir / "styles" / "views" / "chat.css").write_text(
        "@layer views { .chat-view { display: flex; } }\n", encoding="utf-8"
    )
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
    vendor_dir = ui_dir / "assets" / "vendor"
    vendor_dir.mkdir(parents=True, exist_ok=True)
    (vendor_dir / "hljs.min.js").write_text("window.hljs={};", encoding="utf-8")
    (vendor_dir / "katex.min.js").write_text("window.katex={};", encoding="utf-8")
    (vendor_dir / "katex.min.css").write_text(".katex{}", encoding="utf-8")
    (vendor_dir / "mermaid.min.js").write_text("window.mermaid={};", encoding="utf-8")

    research_dir = root / "research"
    research_dir.mkdir(parents=True, exist_ok=True)
    (research_dir / "hugur.py").write_text("print('hugur')\n", encoding="utf-8")
    (research_dir / "pai.py").write_text("print('pai')\n", encoding="utf-8")
    manifest = json.loads(
        (root / "packaging" / "release_artifacts.json").read_text(encoding="utf-8")
    )
    for fname in manifest["research_data_files"]:
        target = research_dir / fname
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"file": fname}), encoding="utf-8")
    shutil.copy2(REPO_ROOT / "research" / "trust.json", research_dir / "trust.json")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        REPO_ROOT / "docs" / "CONSTITUTION.md", root / "docs" / "CONSTITUTION.md"
    )


def _write_mock_pins(root: Path, core_tree: str, research_tree: str) -> None:
    """Write consistent pin fixtures for tools/check_pins.py inside a mock repository."""
    bin_path = root / "core" / "target" / "release" / "pai-core.exe"
    if bin_path.is_file():
        binary_sha256 = hashlib.sha256(bin_path.read_bytes()).hexdigest()
    else:
        binary_sha256 = hashlib.sha256(b"MZ-DUMMY-PAI-CORE-BIN").hexdigest()

    (root / "packaging").mkdir(parents=True, exist_ok=True)
    (root / "packaging" / "__init__.py").write_text("", encoding="utf-8")
    (root / "packaging" / "build_payload.py").write_text(
        "import hashlib\n"
        "from pathlib import Path\n\n"
        f'EXPECTED_CORE_TREE = "{core_tree}"\n'
        f'EXPECTED_RESEARCH_TREE = "{research_tree}"\n'
        f'EXPECTED_BINARY_SHA256 = "{binary_sha256}"\n\n'
        "def sha256_file(path: Path) -> str:\n"
        "    return hashlib.sha256(Path(path).read_bytes()).hexdigest()\n",
        encoding="utf-8",
    )

    (root / "tools").mkdir(parents=True, exist_ok=True)
    (root / "tools" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tools" / "check_n_plus_1.py").write_text(
        f'PINNED_CORE_TREE = "{core_tree}"\n'
        f'PINNED_RESEARCH_TREE = "{research_tree}"\n'
        f'PINNED_BINARY_SHA256 = "{binary_sha256}"\n',
        encoding="utf-8",
    )
    shutil.copy2(
        REPO_ROOT / "tools" / "check_pins.py", root / "tools" / "check_pins.py"
    )
    for rel_pin_file in (
        Path(".github") / "workflows" / "windows-ci.yml",
        Path(".pre-commit-config.yaml"),
        Path("tools") / "requirements-ruff.txt",
        Path("tools") / "requirements-mypy.txt",
        Path("tools") / "mypy_baseline.json",
    ):
        src_pin = REPO_ROOT / rel_pin_file
        if src_pin.is_file():
            dst_pin = root / rel_pin_file
            dst_pin.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_pin, dst_pin)

    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "FREEZE_CHECKLIST.md").write_text(
        "# Mock Freeze Checklist\n\n"
        f"- `core/` tree ID: `{core_tree}`\n"
        f"- `research/` tree ID: `{research_tree}`\n"
        f"- `pai-core.exe` SHA-256: `{binary_sha256}`\n",
        encoding="utf-8",
    )


def _init_clean_git_repo(root: Path, *, with_pins: bool = True) -> None:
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
    if with_pins:
        core_tree = subprocess.run(
            ["git", "rev-parse", "HEAD:core"],
            cwd=str(root),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        research_tree = subprocess.run(
            ["git", "rev-parse", "HEAD:research"],
            cwd=str(root),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        _write_mock_pins(root, core_tree, research_tree)
        subprocess.run(
            ["git", "add", "."], cwd=str(root), check=True, capture_output=True
        )
        subprocess.run(
            ["git", "commit", "-m", "add mock release pins"],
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
                "desktop/ui/index.html",
                "desktop/src-tauri/Cargo.toml",
                "desktop/src-tauri/tauri.conf.json",
                "pyproject.toml",
            },
        )
        self.assertTrue(target)
        self.assertEqual(versions["pyproject.toml"], semver_to_pep440(target))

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

    def test_negative_control_ui_html_stale_version_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.9")
            (root / "desktop" / "ui" / "index.html").write_text(
                '<html><body><strong id="update-status-title">HUGUR Studio is Up to Date (v1.5.4-beta.8)</strong></body></html>\n',
                encoding="utf-8",
            )

            passed, _, _, errors = verify_release_versions(
                "1.5.4-beta.9", repo_root=root
            )
            self.assertFalse(passed)
            self.assertTrue(any("desktop/ui/index.html" in e for e in errors))

            rc = check_version_main(
                ["--version", "1.5.4-beta.9", "--repo-root", str(root)]
            )
            self.assertEqual(rc, 1)

    def test_negative_control_ui_html_missing_title_element_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.9")
            (root / "desktop" / "ui" / "index.html").write_text(
                "<html><body>HUGUR Studio</body></html>\n", encoding="utf-8"
            )

            passed, _, _, errors = verify_release_versions(
                "1.5.4-beta.9", repo_root=root
            )
            self.assertFalse(passed)
            self.assertTrue(any("desktop/ui/index.html" in e for e in errors))

            rc = check_version_main(
                ["--version", "1.5.4-beta.9", "--repo-root", str(root)]
            )
            self.assertEqual(rc, 1)

    def test_negative_control_ui_html_missing_file_and_unparseable_text_fail(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.9")
            index_html = root / "desktop" / "ui" / "index.html"

            # Unparseable text inside #update-status-title
            index_html.write_text(
                '<html><body><strong id="update-status-title">HUGUR Studio is Up to Date</strong></body></html>\n',
                encoding="utf-8",
            )
            self.assertEqual(
                check_version_main(
                    ["--version", "1.5.4-beta.9", "--repo-root", str(root)]
                ),
                1,
            )

            # Missing desktop/ui/index.html file
            index_html.unlink()
            self.assertEqual(
                check_version_main(
                    ["--version", "1.5.4-beta.9", "--repo-root", str(root)]
                ),
                1,
            )

    def test_ui_html_accepts_optional_v_prefix_and_prerelease(self) -> None:
        for label in ("V1.5.4-beta.9", "1.5.4-beta.9"):
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _create_mock_repo(root, version="1.5.4-beta.9")
                    (root / "desktop" / "ui" / "index.html").write_text(
                        f'<html><body><strong id="update-status-title">HUGUR Studio is Up to Date ({label})</strong></body></html>\n',
                        encoding="utf-8",
                    )

                    passed, _, versions, errors = verify_release_versions(
                        "1.5.4-beta.9", repo_root=root
                    )
                    self.assertTrue(passed, f"Unexpected errors: {errors}")
                    self.assertEqual(versions["desktop/ui/index.html"], "1.5.4-beta.9")

    def test_semver_to_pep440_supported_mappings(self) -> None:
        cases = [
            ("1.6.0", "1.6.0"),
            ("v1.6.0", "1.6.0"),
            ("1.5.4-alpha.1", "1.5.4a1"),
            ("1.5.4-beta.9", "1.5.4b9"),
            ("1.5.4-beta.10", "1.5.4b10"),
            ("1.5.4-rc.2", "1.5.4rc2"),
            ("1.5.4-dev.0", "1.5.4.dev0"),
        ]
        for semver, expected_pep440 in cases:
            with self.subTest(semver=semver):
                self.assertEqual(semver_to_pep440(semver), expected_pep440)

    def test_semver_to_pep440_rejects_ambiguous_or_unsupported_prereleases(
        self,
    ) -> None:
        invalid = [
            "1.5.4-preview.1",
            "1.5.4-beta",
            "1.5.4-beta.01",
            "1.5.4-BETA.1",
            "1.5.4-rc.1.2",
            "01.5.4",
        ]
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    semver_to_pep440(raw)

    def test_pyproject_aligned_stable_and_prerelease_versions_pass(self) -> None:
        for version, expected_pep440 in (
            ("1.6.0", "1.6.0"),
            ("1.5.4-beta.10", "1.5.4b10"),
            ("1.5.4-alpha.2", "1.5.4a2"),
            ("1.5.4-rc.1", "1.5.4rc1"),
            ("1.5.4-dev.3", "1.5.4.dev3"),
        ):
            with self.subTest(version=version):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _create_mock_repo(root, version=version)

                    passed, target, versions, errors = verify_release_versions(
                        version, repo_root=root
                    )
                    self.assertTrue(passed, f"Unexpected errors: {errors}")
                    self.assertEqual(target, version)
                    self.assertEqual(versions["pyproject.toml"], expected_pep440)
                    self.assertEqual(
                        check_version_main(
                            ["--version", version, "--repo-root", str(root)]
                        ),
                        0,
                    )

    def test_negative_control_stale_pyproject_version_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(
                root, version="1.5.4-beta.10", pyproject_version="1.5.4b9"
            )

            passed, _, versions, errors = verify_release_versions(
                "1.5.4-beta.10", repo_root=root
            )
            self.assertFalse(passed)
            self.assertEqual(versions["pyproject.toml"], "1.5.4b9")
            self.assertTrue(
                any(
                    "pyproject.toml" in e and "1.5.4b10" in e and "1.5.4b9" in e
                    for e in errors
                ),
                f"Expected pyproject.toml PEP 440 mismatch error, got: {errors}",
            )
            self.assertEqual(
                check_version_main(
                    ["--version", "1.5.4-beta.10", "--repo-root", str(root)]
                ),
                1,
            )

    def test_negative_control_raw_semver_and_non_canonical_pep440_in_pyproject_fail(
        self,
    ) -> None:
        for bad_py_ver in ("1.5.4-beta.10", "1.5.4b010", "v1.5.4b10", " 1.5.4b10 "):
            with self.subTest(bad_py_ver=bad_py_ver):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _create_mock_repo(
                        root, version="1.5.4-beta.10", pyproject_version=bad_py_ver
                    )

                    passed, _, _, errors = verify_release_versions(
                        "1.5.4-beta.10", repo_root=root
                    )
                    self.assertFalse(passed)
                    self.assertTrue(
                        any(
                            "pyproject.toml" in e and "non-canonical PEP 440" in e
                            for e in errors
                        ),
                        f"Expected non-canonical PEP 440 error, got: {errors}",
                    )
                    self.assertEqual(
                        check_version_main(
                            ["--version", "1.5.4-beta.10", "--repo-root", str(root)]
                        ),
                        1,
                    )

    def test_negative_control_missing_pyproject_file_and_missing_version_fail(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.10")
            pyproject = root / "pyproject.toml"

            # Missing [project].version
            pyproject.write_text('[project]\nname = "hugur-ai"\n', encoding="utf-8")
            passed, _, _, errors = verify_release_versions(
                "1.5.4-beta.10", repo_root=root
            )
            self.assertFalse(passed)
            self.assertTrue(
                any("pyproject.toml" in e and "[project].version" in e for e in errors),
                f"Expected missing [project].version error, got: {errors}",
            )
            self.assertEqual(
                check_version_main(
                    ["--version", "1.5.4-beta.10", "--repo-root", str(root)]
                ),
                1,
            )

            # Missing pyproject.toml file
            pyproject.unlink()
            passed_missing, _, _, errors_missing = verify_release_versions(
                "1.5.4-beta.10", repo_root=root
            )
            self.assertFalse(passed_missing)
            self.assertTrue(
                any("pyproject.toml" in e for e in errors_missing),
                f"Expected missing pyproject.toml error, got: {errors_missing}",
            )
            self.assertEqual(
                check_version_main(
                    ["--version", "1.5.4-beta.10", "--repo-root", str(root)]
                ),
                1,
            )

    def test_negative_control_unsupported_target_prerelease_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(
                root, version="1.5.4-preview.1", pyproject_version="1.5.4b1"
            )

            passed, _, _, errors = verify_release_versions(
                "1.5.4-preview.1", repo_root=root
            )
            self.assertFalse(passed)
            self.assertTrue(
                any("pyproject.toml" in e and "-beta.N" in e for e in errors),
                f"Expected PEP 440 remediation guidance, got: {errors}",
            )
            self.assertEqual(
                check_version_main(
                    ["--version", "1.5.4-preview.1", "--repo-root", str(root)]
                ),
                1,
            )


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

    def test_negative_control_stale_pyproject_version_blocks_packaging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(
                root, version="1.5.4-beta.10", pyproject_version="1.5.4b9"
            )
            out_dir = root / "dist"

            rc = package_main(
                [
                    "--version",
                    "1.5.4-beta.10",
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
                (out_dir / "pai-payload-1.5.4-beta.10-win-x64.zip").exists()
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
    def _run_publish(
        self, root: Path, version: str, *extra_args: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(TOOLS_DIR / "publish_release.py"),
                "--version",
                version,
                "--repo-root",
                str(root),
                *extra_args,
            ],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def _run_publish_dry_run(
        self, root: Path, version: str
    ) -> subprocess.CompletedProcess[str]:
        return self._run_publish(root, version, "--dry-run")

    def _commit_all(self, root: Path, message: str) -> None:
        subprocess.run(
            ["git", "add", "-A"], cwd=str(root), check=True, capture_output=True
        )
        subprocess.run(
            ["git", "commit", "-m", message],
            cwd=str(root),
            check=True,
            capture_output=True,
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
            self.assertIn("trust root, pins", res.stdout)

    def test_dry_run_passes_without_local_pai_core_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            (root / "core" / "target" / "release" / "pai-core.exe").unlink()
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

    def test_negative_control_pyproject_drift_fails_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(
                root, version="1.5.4-beta.10", pyproject_version="1.5.4b9"
            )
            _init_clean_git_repo(root)

            res = self._run_publish_dry_run(root, "1.5.4-beta.10")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("pyproject.toml", res.stderr)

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

    def test_negative_control_trust_root_mismatch_fails_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)
            (root / "docs" / "CONSTITUTION.md").write_text(
                "# Tampered Constitution\n", encoding="utf-8"
            )
            self._commit_all(root, "tamper constitution")

            res = self._run_publish_dry_run(root, "1.5.4-beta.1")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("trust-root check", res.stderr.lower())

    def test_negative_control_pin_drift_fails_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)
            (root / "core" / "drift.rs").write_text("// drifted\n", encoding="utf-8")
            self._commit_all(root, "drift core tree")

            res = self._run_publish_dry_run(root, "1.5.4-beta.1")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("pin audit", res.stderr.lower())

    def test_negative_control_missing_check_pins_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)
            (root / "tools" / "check_pins.py").unlink()
            self._commit_all(root, "remove check_pins")

            res = self._run_publish_dry_run(root, "1.5.4-beta.1")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("pin audit script not found", res.stderr.lower())

    def test_tag_persists_multiline_markdown_notes_including_headings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)
            notes = "### Highlights\n\n- Hardened preflight\n- Preserved tag notes"

            res = self._run_publish(
                root,
                "1.5.4-beta.1",
                "--title",
                "HUGUR Studio v1.5.4-beta.1 Custom",
                "--notes",
                notes,
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )

            tag_body = subprocess.run(
                ["git", "tag", "-l", "--format=%(contents)", "v1.5.4-beta.1"],
                cwd=str(root),
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            ).stdout
            self.assertIn("HUGUR Studio v1.5.4-beta.1 Custom", tag_body)
            self.assertIn("### Highlights", tag_body)
            self.assertIn("- Hardened preflight", tag_body)
            self.assertIn("- Preserved tag notes", tag_body)

    def test_tag_persists_notes_from_markdown_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            root.mkdir()
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)

            notes_file = tmp_path / "release_notes.md"
            notes_file.write_text(
                "## File Release Notes\n\n- Loaded from markdown file\n",
                encoding="utf-8",
            )

            res = self._run_publish(root, "1.5.4-beta.1", "--notes", str(notes_file))
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )

            tag_body = subprocess.run(
                ["git", "tag", "-l", "--format=%(contents)", "v1.5.4-beta.1"],
                cwd=str(root),
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            ).stdout
            self.assertIn("HUGUR Studio v1.5.4-beta.1 (Beta)", tag_body)
            self.assertIn("## File Release Notes", tag_body)
            self.assertIn("- Loaded from markdown file", tag_body)

    def test_whitespace_only_notes_falls_back_to_default_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)

            res = self._run_publish(root, "1.5.4-beta.1", "--notes", "   \n\t  ")
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )

            tag_body = subprocess.run(
                ["git", "tag", "-l", "--format=%(contents)", "v1.5.4-beta.1"],
                cwd=str(root),
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            ).stdout
            self.assertIn("### HUGUR AI Beta Release v1.5.4-beta.1", tag_body)
            self.assertIn(
                "ADR-005 compliant cryptographic release manifests.", tag_body
            )

    def test_push_succeeds_against_local_bare_remote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote = tmp_path / "origin.git"
            subprocess.run(
                ["git", "init", "--bare", str(remote)],
                check=True,
                capture_output=True,
            )

            root = tmp_path / "repo"
            root.mkdir()
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)
            subprocess.run(
                ["git", "remote", "add", "origin", str(remote)],
                cwd=str(root),
                check=True,
                capture_output=True,
            )

            res = self._run_publish(root, "1.5.4-beta.1", "--push")
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )

            remote_tags = subprocess.run(
                ["git", "tag", "-l", "v1.5.4-beta.1"],
                cwd=str(remote),
                check=True,
                capture_output=True,
                text=True,
            ).stdout.split()
            self.assertIn("v1.5.4-beta.1", remote_tags)

    def test_negative_control_failed_push_exits_nonzero_with_stderr_guidance(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            root.mkdir()
            _create_mock_repo(root, version="1.5.4-beta.1")
            _init_clean_git_repo(root)
            missing_remote = tmp_path / "nonexistent-origin.git"
            subprocess.run(
                ["git", "remote", "add", "origin", str(missing_remote)],
                cwd=str(root),
                check=True,
                capture_output=True,
            )

            res = self._run_publish(root, "1.5.4-beta.1", "--push")
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("error pushing tag", res.stderr.lower())
            self.assertIn("git push origin v1.5.4-beta.1", res.stderr)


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

    @staticmethod
    def _validate_release_verify_core_rust_gates(verify_section: str) -> list[str]:
        """Validate strict core/ cargo fmt and cargo clippy gates before cargo test."""
        violations: list[str] = []
        step_blocks = re.split(r"(?m)(?=^      - )", verify_section)
        steps = [b for b in step_blocks if re.match(r"^      - ", b)]

        expected_fmt = "cargo fmt --all --check"
        expected_clippy = "cargo clippy --all-targets -- -D warnings -D clippy::undocumented_unsafe_blocks"

        fmt_pos: tuple[int, int] | None = None
        clippy_pos: tuple[int, int] | None = None
        test_pos: tuple[int, int] | None = None
        build_pos: tuple[int, int] | None = None

        for step_idx, block in enumerate(steps):
            wd_match = re.search(r"(?m)^        working-directory:\s*(\S+)\s*$", block)
            if not wd_match or wd_match.group(1) != "core":
                continue

            coe_match = re.search(r"(?m)^        continue-on-error:\s*(.+?)\s*$", block)
            has_continue_on_error = (
                coe_match is not None and coe_match.group(1).strip().lower() != "false"
            )

            run_lines: list[str] = []
            lines = block.splitlines()
            for idx, line in enumerate(lines):
                inline_match = re.match(r"^        run:\s*(.+?)\s*$", line)
                if not inline_match:
                    continue
                val = inline_match.group(1)
                if val in {"|", "|-", "|+", ">", ">-", ">+"}:
                    for sub in lines[idx + 1 :]:
                        if not sub.strip():
                            continue
                        if len(sub) - len(sub.lstrip(" ")) <= 8:
                            break
                        run_lines.append(sub.strip())
                else:
                    run_lines.append(val)
                break

            for cmd_idx, cmd in enumerate(run_lines):
                if cmd == expected_fmt:
                    if has_continue_on_error:
                        violations.append(
                            "core/ cargo fmt step must not set continue-on-error"
                        )
                    elif fmt_pos is None:
                        fmt_pos = (step_idx, cmd_idx)
                elif cmd == expected_clippy:
                    if has_continue_on_error:
                        violations.append(
                            "core/ cargo clippy step must not set continue-on-error"
                        )
                    elif clippy_pos is None:
                        clippy_pos = (step_idx, cmd_idx)
                elif cmd == "cargo test":
                    if test_pos is None:
                        test_pos = (step_idx, cmd_idx)
                elif cmd == "cargo build --release":
                    if build_pos is None:
                        build_pos = (step_idx, cmd_idx)

        if fmt_pos is None:
            violations.append(
                f"missing strict core/ format gate ({expected_fmt!r}) in verify job"
            )
        if clippy_pos is None:
            violations.append(
                f"missing strict core/ clippy gate ({expected_clippy!r}) in verify job"
            )
        if test_pos is None:
            violations.append("missing core/ cargo test step in verify job")
        if build_pos is None:
            violations.append("missing core/ cargo build --release step in verify job")

        if fmt_pos is not None and test_pos is not None and fmt_pos >= test_pos:
            violations.append("core/ cargo fmt must run before core/ cargo test")
        if clippy_pos is not None and test_pos is not None and clippy_pos >= test_pos:
            violations.append("core/ cargo clippy must run before core/ cargo test")
        if fmt_pos is not None and build_pos is not None and fmt_pos >= build_pos:
            violations.append(
                "core/ cargo fmt must run before core/ cargo build --release"
            )
        if clippy_pos is not None and build_pos is not None and clippy_pos >= build_pos:
            violations.append(
                "core/ cargo clippy must run before core/ cargo build --release"
            )

        return violations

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

        # Pre-release verify job must install rustfmt/clippy and run core + desktop gates
        self.assertIn("components: rustfmt, clippy", verify_section)
        core_lint_violations = self._validate_release_verify_core_rust_gates(
            verify_section
        )
        self.assertEqual(
            core_lint_violations,
            [],
            f"core/ Rust lint gate violations in release.yml verify: {core_lint_violations}",
        )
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
            "python tools/ci_gate_runner.py desktop-scripts",
            verify_section,
        )
        self.assertIn("VALID_CHANNELS = {'stable', 'beta'}", release_section)
        self.assertIn("cannot be published on the 'stable' channel", release_section)

    def test_negative_control_release_verify_core_lint_gates_fail_when_removed_or_weakened(
        self,
    ) -> None:
        text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
        jobs_block = text.split("\njobs:\n", 1)[1]
        verify_section = jobs_block.split("\n  verify:\n", 1)[1].split(
            "\n  build-and-release:\n", 1
        )[0]

        # Positive control: real release.yml verify section passes
        self.assertEqual(
            self._validate_release_verify_core_rust_gates(verify_section), []
        )

        # Removing core/ cargo fmt step must fail
        missing_fmt = re.sub(
            r"      - name: Core Rust Format Check \(core\)\n"
            r"        working-directory: core\n"
            r"        run: cargo fmt --all --check\n\n",
            "",
            verify_section,
        )
        self.assertNotEqual(missing_fmt, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(missing_fmt))

        # Removing core/ cargo clippy step must fail
        missing_clippy = re.sub(
            r"      - name: Core Rust Clippy \(core\)\n"
            r"        working-directory: core\n"
            r"        run: cargo clippy --all-targets -- -D warnings -D clippy::undocumented_unsafe_blocks\n\n",
            "",
            verify_section,
        )
        self.assertNotEqual(missing_clippy, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(missing_clippy))

        # Weakening core/ cargo fmt by dropping --check must fail
        weak_fmt = verify_section.replace(
            "        working-directory: core\n        run: cargo fmt --all --check",
            "        working-directory: core\n        run: cargo fmt --all",
            1,
        )
        self.assertNotEqual(weak_fmt, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(weak_fmt))

        # Weakening core/ cargo clippy by dropping -D warnings must fail
        weak_clippy = verify_section.replace(
            "cargo clippy --all-targets -- -D warnings -D clippy::undocumented_unsafe_blocks",
            "cargo clippy --all-targets",
            1,
        )
        self.assertNotEqual(weak_clippy, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(weak_clippy))

        # Weakening core/ cargo fmt with continue-on-error: true must fail
        coe_fmt = verify_section.replace(
            "      - name: Core Rust Format Check (core)\n"
            "        working-directory: core",
            "      - name: Core Rust Format Check (core)\n"
            "        continue-on-error: true\n"
            "        working-directory: core",
            1,
        )
        self.assertNotEqual(coe_fmt, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(coe_fmt))

        # Weakening core/ cargo clippy with continue-on-error: true must fail
        coe_clippy = verify_section.replace(
            "      - name: Core Rust Clippy (core)\n        working-directory: core",
            "      - name: Core Rust Clippy (core)\n"
            "        continue-on-error: true\n"
            "        working-directory: core",
            1,
        )
        self.assertNotEqual(coe_clippy, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(coe_clippy))

        # Weakening core/ cargo clippy with || true must fail
        swallowed_clippy = verify_section.replace(
            "run: cargo clippy --all-targets -- -D warnings -D clippy::undocumented_unsafe_blocks",
            "run: cargo clippy --all-targets -- -D warnings -D clippy::undocumented_unsafe_blocks || true",
            1,
        )
        self.assertNotEqual(swallowed_clippy, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(swallowed_clippy))

        # Moving core/ cargo fmt after cargo test must fail ordering check
        fmt_block = (
            "      - name: Core Rust Format Check (core)\n"
            "        working-directory: core\n"
            "        run: cargo fmt --all --check\n\n"
        )
        reordered_fmt = verify_section.replace(fmt_block, "", 1).replace(
            "      - name: Desktop Rust Format Check (desktop/src-tauri)",
            fmt_block + "      - name: Desktop Rust Format Check (desktop/src-tauri)",
            1,
        )
        self.assertNotEqual(reordered_fmt, verify_section)
        self.assertTrue(self._validate_release_verify_core_rust_gates(reordered_fmt))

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
